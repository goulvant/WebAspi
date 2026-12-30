"""Tests for presets CRUD, clip timestamps, metadata/cover postprocessors, rate limit, and SQLite migration."""
from __future__ import annotations

import sqlite3
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from backend.downloader import DownloadManager, parse_timestamp_seconds, validate_clip_range
from backend.ephemeral import EphemeralMemoryStore
from backend.presets import BUILTIN_PRESETS, DEFAULT_PRESET_ID, get_default_preset
from backend.server import create_app
from tests.conftest import TEST_BASE_URL
from backend.storage import SCHEMA_VERSION, Storage


def test_builtin_presets_and_crud_lifecycle(tmp_path: Path) -> None:
    app = create_app(db_path=tmp_path / "p.db", token_path=tmp_path / "tok.txt")
    with TestClient(app, base_url=TEST_BASE_URL) as client:
        headers = {"X-WebAspi-UI-Key": app.state.security.ui_session_key}

        # 5 built-in presets present by default
        resp = client.get("/api/presets", headers=headers)
        assert resp.status_code == 200
        data = resp.json()
        assert len(data["presets"]) == len(BUILTIN_PRESETS) == 5
        assert data["default_preset"]["id"] == DEFAULT_PRESET_ID

        # Built-in presets cannot be edited or deleted
        assert client.put(
            "/api/presets/video_1080_mp4",
            headers=headers,
            json={"name": "Hack", "format": "mp4", "quality": "720"},
        ).status_code == 400
        assert client.delete("/api/presets/music_mp3_320", headers=headers).status_code == 400

        # Create custom preset
        create_resp = client.post(
            "/api/presets",
            headers=headers,
            json={
                "name": "Podcast MP3 192k",
                "format": "mp3",
                "quality": "192",
                "subtitle_mode": "embed",  # must be normalized to "none" for audio
                "embed_metadata": True,
            },
        )
        assert create_resp.status_code == 200
        created = create_resp.json()["preset"]
        cid = created["id"]
        assert created["subtitle_mode"] == "none"
        assert created["embed_metadata"] is True
        assert created["built_in"] is False

        # Set custom preset as default
        def_resp = client.post(f"/api/presets/{cid}/default", headers=headers)
        assert def_resp.status_code == 200
        assert def_resp.json()["default_preset"]["id"] == cid
        assert def_resp.json()["settings"]["default_format"] == "mp3"
        assert def_resp.json()["settings"]["default_quality"] == "192"
        assert def_resp.json()["settings"]["default_embed_metadata"] is True

        # Update custom preset while it is default -> settings sync
        upd_resp = client.put(
            f"/api/presets/{cid}",
            headers=headers,
            json={
                "name": "Podcast MP3 320k",
                "format": "mp3",
                "quality": "320",
                "embed_metadata": True,
            },
        )
        assert upd_resp.status_code == 200
        assert upd_resp.json()["default_preset"]["quality"] == "320"
        assert client.get("/api/settings", headers=headers).json()["settings"]["default_quality"] == "320"

        # Delete active default custom preset -> falls back to video_1080_mp4
        del_resp = client.delete(f"/api/presets/{cid}", headers=headers)
        assert del_resp.status_code == 200
        assert del_resp.json()["default_preset"]["id"] == DEFAULT_PRESET_ID
        assert client.delete(f"/api/presets/{cid}", headers=headers).status_code == 404


def test_parse_timestamp_and_validate_clip_range() -> None:
    assert parse_timestamp_seconds("") is None
    assert parse_timestamp_seconds(None) is None
    assert parse_timestamp_seconds("00:01:15") == 75.0
    assert parse_timestamp_seconds("02:30") == 150.0
    assert parse_timestamp_seconds("01:02:03.5") == 3723.5

    assert validate_clip_range(None, None) == (None, None, None, None)
    assert validate_clip_range("00:00:00", "") == (None, None, None, None)
    assert validate_clip_range("01:15", "02:40") == ("00:01:15", "00:02:40", 75.0, 160.0)
    assert validate_clip_range("", "00:00:30") == ("00:00:00", "00:00:30", 0.0, 30.0)
    assert validate_clip_range("00:01:00", "") == ("00:01:00", None, 60.0, None)

    for bad_start, bad_end in [
        ("00:05:00", "00:02:00"),
        ("00:02:00", "00:02:00"),
        ("99:99", None),
        ("-00:05", "00:10"),
        ("abc", "00:10"),
    ]:
        with pytest.raises(ValueError):
            validate_clip_range(bad_start, bad_end)


def test_build_ydl_opts_metadata_clip_and_ratelimit(tmp_path: Path) -> None:
    eph = EphemeralMemoryStore()
    storage = Storage(db_path=tmp_path / "opts.db", ephemeral=eph)
    manager = DownloadManager(storage, eph)
    try:
        opts = manager._build_ydl_opts(
            outtmpl=str(tmp_path / "test.%(ext)s"),
            fmt="mp3",
            quality="320",
            format_spec=None,
            sub_mode="none",
            sub_lang="fr,en",
            embed_metadata=True,
            clip_start="00:00:05",
            clip_end="00:00:20",
            headers={},
            cookie_buf=None,
            pl_item=None,
            has_ffmpeg=True,
            ffmpeg_dir="C:/ffmpeg",
            rate_limit_mbps=3.5,
        )
        assert opts["ratelimit"] == 3670016
        assert opts["writethumbnail"] is True
        assert opts["force_keyframes_at_cuts"] is True
        assert callable(opts["download_ranges"])
        keys = [pp["key"] for pp in opts["postprocessors"]]
        assert keys == [
            "FFmpegExtractAudio",
            "FFmpegMetadata",
            "FFmpegThumbnailsConvertor",
            "EmbedThumbnail",
        ]
        assert opts["postprocessors"][2]["format"] == "jpg"
    finally:
        manager.shutdown()


def test_non_destructive_sqlite_migration_preserves_history(tmp_path: Path) -> None:
    db_file = tmp_path / "legacy_v2.db"
    conn = sqlite3.connect(str(db_file))
    conn.executescript(
        f"""
        CREATE TABLE settings (key TEXT PRIMARY KEY, value TEXT NOT NULL);
        CREATE TABLE downloads (
            id TEXT PRIMARY KEY,
            url TEXT NOT NULL,
            page_url TEXT,
            site_name TEXT,
            title TEXT NOT NULL,
            format TEXT NOT NULL,
            quality TEXT NOT NULL,
            format_spec TEXT,
            playlist_item INTEGER,
            subtitle_mode TEXT DEFAULT 'none',
            subtitle_lang TEXT,
            status TEXT NOT NULL,
            progress REAL NOT NULL DEFAULT 0,
            speed_bps REAL,
            eta_seconds REAL,
            downloaded_bytes INTEGER DEFAULT 0,
            total_bytes INTEGER,
            file_path TEXT,
            output_dir TEXT NOT NULL,
            error TEXT,
            thumbnail TEXT,
            source TEXT DEFAULT 'picker',
            headers_json TEXT,
            created_at REAL NOT NULL,
            updated_at REAL NOT NULL,
            completed_at REAL
        );
        INSERT INTO downloads (id, url, title, format, quality, status, output_dir, created_at, updated_at)
        VALUES ('old-1', 'https://example.com/v', 'Ancienne vidéo', 'mp4', '1080', 'completed', 'C:/dl', {time.time()}, {time.time()});
        PRAGMA user_version = {SCHEMA_VERSION};
        """
    )
    conn.commit()
    conn.close()

    storage = Storage(db_path=db_file, ephemeral=EphemeralMemoryStore())
    items = storage.list_downloads()
    assert len(items) == 1
    assert items[0]["id"] == "old-1"
    assert items[0]["title"] == "Ancienne vidéo"
    assert items[0]["embed_metadata"] is False
    assert items[0]["clip_start"] is None
    assert items[0]["clip_end"] is None
    assert get_default_preset(storage.get_settings())["id"] == DEFAULT_PRESET_ID

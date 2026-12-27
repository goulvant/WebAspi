"""Tests for duplicate numbering, site folders, discreet mode, and SQLite VACUUM purge."""
from __future__ import annotations

import sqlite3
from pathlib import Path

from backend.detector import extract_site_name
from backend.downloader import resolve_audio_bitrate, resolve_unique_stem, sanitize_filename
from backend.ephemeral import EphemeralMemoryStore
from backend.storage import Storage


def test_resolve_audio_bitrate() -> None:
    assert resolve_audio_bitrate("320") == "320"
    assert resolve_audio_bitrate("256") == "256"
    assert resolve_audio_bitrate("192") == "192"
    assert resolve_audio_bitrate("128") == "128"
    assert resolve_audio_bitrate("96") == "96"
    assert resolve_audio_bitrate("best") == "320"
    assert resolve_audio_bitrate("1080") == "192"
    assert resolve_audio_bitrate(None) == "192"


def test_duplicate_collision_numbering(tmp_path: Path) -> None:
    assert sanitize_filename('My:Bad*Video?"Name<>|') == "My Bad Video Name"
    assert resolve_unique_stem(tmp_path, "Video") == "Video"

    (tmp_path / "Video.mp4").write_bytes(b"1")
    assert resolve_unique_stem(tmp_path, "Video") == "Video (1)"

    (tmp_path / "Video (1).mkv").write_bytes(b"2")
    assert resolve_unique_stem(tmp_path, "Video") == "Video (2)"


def test_extract_site_name() -> None:
    assert extract_site_name("https://www.youtube.com/watch?v=dQw4w9WgXcQ") == "YouTube"
    assert extract_site_name("https://youtu.be/dQw4w9WgXcQ") == "YouTube"
    assert extract_site_name("https://fr.xhamster.com/videos/sample-123") == "xHamster"
    assert extract_site_name("https://vimeo.com/12345") == "Vimeo"
    assert extract_site_name("https://www.example.org/watch/1") == "example.org"


def test_discreet_mode_writes_zero_rows_to_sqlite(tmp_path: Path) -> None:
    db_file = tmp_path / "webaspi.db"
    eph = EphemeralMemoryStore()
    storage = Storage(db_path=db_file, ephemeral=eph)

    # Normal mode writes to SQLite
    normal = storage.create_download(
        {
            "url": "https://www.youtube.com/watch?v=1",
            "title": "Normal Video",
            "output_dir": str(tmp_path),
            "thumbnail": "https://img.example.com/1.jpg",
        }
    )
    assert normal["discreet"] is False

    # Enable discreet mode
    storage.update_settings({"discreet_mode": True})
    discreet = storage.create_download(
        {
            "url": "https://fr.xhamster.com/videos/secret-2",
            "title": "Secret Video",
            "output_dir": str(tmp_path),
            "thumbnail": "https://img.example.com/2.jpg",
        }
    )
    assert discreet["discreet"] is True
    assert discreet["thumbnail"] is None

    # Verify SQLite has ONLY the normal download
    conn = sqlite3.connect(str(db_file))
    rows = conn.execute("SELECT title FROM downloads").fetchall()
    conn.close()
    assert [r[0] for r in rows] == ["Normal Video"]

    # Unified listing shows both
    all_items = storage.list_downloads()
    assert {i["title"] for i in all_items} == {"Normal Video", "Secret Video"}

    # Purge clears SQLite, runs VACUUM, and wipes RAM store
    removed = storage.purge_history()
    assert removed == 1
    assert storage.list_downloads() == []
    assert eph.list_discreet_downloads() == []

    conn = sqlite3.connect(str(db_file))
    assert conn.execute("SELECT COUNT(*) FROM downloads").fetchone()[0] == 0
    conn.close()

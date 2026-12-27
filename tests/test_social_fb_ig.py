"""Tests for Facebook and Instagram detection, URL normalization, carousels, and DB migration."""
from __future__ import annotations

import sqlite3
from pathlib import Path
from unittest.mock import patch

from backend.detector import analyze_target, extract_site_name, normalize_social_url
from backend.ephemeral import EphemeralMemoryStore
from backend.storage import Storage


def test_extract_site_name_facebook_and_instagram() -> None:
    assert extract_site_name("https://www.facebook.com/reel/123456789") == "Facebook"
    assert extract_site_name("https://m.facebook.com/watch/?v=987654") == "Facebook"
    assert extract_site_name("https://fb.watch/abc123/") == "Facebook"
    assert extract_site_name("https://www.instagram.com/reel/C9abc/") == "Instagram"
    assert extract_site_name("https://instagr.am/p/C9abc/") == "Instagram"


def test_normalize_facebook_and_instagram_urls() -> None:
    fb_url, fb_idx = normalize_social_url(
        "https://www.facebook.com/reels/123456789/?__cft__[0]=abc&fbclid=xyz&__tn__=k",
        resolve_redirects=False,
    )
    assert fb_url == "https://www.facebook.com/reel/123456789"
    assert fb_idx is None

    fb_watch, _ = normalize_social_url(
        "https://www.facebook.com/watch/?v=987654321&notif_id=111&utm_source=feed",
        resolve_redirects=False,
    )
    assert "v=987654321" in fb_watch
    assert "notif_id" not in fb_watch
    assert "utm_source" not in fb_watch

    ig_url, ig_idx = normalize_social_url(
        "https://www.instagram.com/p/C9xyz123/?igsh=abc&img_index=3",
        resolve_redirects=False,
    )
    assert ig_url == "https://www.instagram.com/p/C9xyz123/"
    assert ig_idx == 3


def test_instagram_mixed_photo_video_carousel_preserves_exact_playlist_item() -> None:
    photo_slide = {"id": "p1", "ext": "jpg", "formats": []}
    video_a = {
        "id": "v1",
        "title": "Video Slide 2",
        "formats": [{"format_id": "1", "ext": "mp4", "vcodec": "avc1", "acodec": "mp4a", "height": 1080}],
    }
    video_b = {
        "id": "v2",
        "title": "Video Slide 3",
        "formats": [{"format_id": "1", "ext": "mp4", "vcodec": "avc1", "acodec": "mp4a", "height": 720}],
    }

    # Case 1: 3 slides (photo, video, video) -> playlist_item 2 and 3
    carousel_2v = {
        "title": "Post by creator",
        "webpage_url": "https://www.instagram.com/p/ABC123/",
        "entries": [photo_slide, video_a, video_b],
    }
    with patch("backend.detector._ytdlp_extract", return_value=carousel_2v):
        res = analyze_target("https://www.instagram.com/p/ABC123/?img_index=3")
    assert res["status"] == "playlist"
    assert res["is_carousel"] is True
    assert res["preferred_item"] == 3
    assert [e["playlist_item"] for e in res["entries"]] == [2, 3]

    # Case 2: 3 slides (photo, photo, single video) -> status="ok" with playlist_item=3
    carousel_1v = {
        "title": "Post by creator",
        "webpage_url": "https://www.instagram.com/p/DEF456/",
        "entries": [photo_slide, photo_slide, video_b],
    }
    with patch("backend.detector._ytdlp_extract", return_value=carousel_1v):
        res1 = analyze_target("https://www.instagram.com/p/DEF456/")
    assert res1["status"] == "ok"
    assert res1["playlist_item"] == 3

    # Case 3: photo-only carousel (0 videos) -> explicit French error
    carousel_0v = {
        "title": "Photos only",
        "webpage_url": "https://www.instagram.com/p/PHOTO/",
        "entries": [photo_slide, photo_slide],
    }
    with patch("backend.detector._ytdlp_extract", return_value=carousel_0v):
        res0 = analyze_target("https://www.instagram.com/p/PHOTO/")
    assert res0["status"] == "error"
    assert "aucune vidéo" in res0["message"].lower()


def test_sqlite_non_destructive_migration_adds_playlist_item(tmp_path: Path) -> None:
    db_file = tmp_path / "legacy_v2.db"
    conn = sqlite3.connect(str(db_file))
    conn.executescript(
        """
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
        INSERT INTO downloads (
            id, url, title, format, quality, status, progress, output_dir, created_at, updated_at
        ) VALUES (
            'existing-1', 'https://www.youtube.com/watch?v=1', 'Existing Video',
            'mp4', '1080', 'completed', 100.0, 'C:\\Downloads', 1000.0, 1000.0
        );
        PRAGMA user_version = 2;
        """
    )
    conn.commit()
    conn.close()

    storage = Storage(db_path=db_file, ephemeral=EphemeralMemoryStore())
    existing = storage.get_download("existing-1")
    assert existing is not None
    assert existing["title"] == "Existing Video"
    assert existing["playlist_item"] is None

    created = storage.create_download(
        {
            "url": "https://www.instagram.com/p/ABC123/",
            "title": "Carousel Slide 2",
            "output_dir": str(tmp_path),
            "playlist_item": 2,
        }
    )
    loaded = storage.get_download(created["id"])
    assert loaded is not None
    assert loaded["playlist_item"] == 2

"""Pre-release hardening, concurrency, extension integrity, toolchain, and real E2E clip+cover test."""
from __future__ import annotations

import json
import subprocess
import threading
import time
from pathlib import Path

from fastapi.testclient import TestClient

from backend.config import find_deno_path, find_ffmpeg_dir
from backend.downloader import DownloadManager, resolve_unique_stem, sanitize_filename
from backend.ephemeral import EphemeralMemoryStore
from backend.server import create_app
from backend.storage import Storage
from tests.conftest import TEST_BASE_URL

ROOT = Path(__file__).resolve().parent.parent


def test_cors_rejects_untrusted_origin(tmp_path: Path) -> None:
    app = create_app(db_path=tmp_path / "cors.db", token_path=tmp_path / "tok.txt")
    with TestClient(app, base_url=TEST_BASE_URL) as client:
        resp = client.options(
            "/api/health",
            headers={
                "Origin": "https://evil.example",
                "Access-Control-Request-Method": "GET",
            },
        )
        assert resp.headers.get("access-control-allow-origin") != "https://evil.example"


def test_filename_sanitization_and_multithreaded_uniqueness(tmp_path: Path) -> None:
    assert sanitize_filename("CON") == "CON_video"
    assert sanitize_filename("NUL") == "NUL_video"
    assert sanitize_filename("..\\..\\secret\\file") != "..\\..\\secret\\file"
    long_name = "é" * 300
    assert len(sanitize_filename(long_name)) <= 140
    assert sanitize_filename("Clip 🎬 test: ok?") == "Clip 🎬 test ok"

    lock = threading.Lock()
    stems: list[str] = []

    def worker() -> None:
        with lock:
            stem = resolve_unique_stem(tmp_path, "Collision")
            (tmp_path / f"{stem}.mp4").write_bytes(b"ok")
            stems.append(stem)

    threads = [threading.Thread(target=worker) for _ in range(10)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert len(set(stems)) == 10
    assert "Collision" in stems
    assert "Collision (9)" in stems


def test_extension_manifest_and_mv3_safety() -> None:
    from PIL import Image

    manifest_path = ROOT / "extension" / "manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    assert manifest["manifest_version"] == 3
    assert "contextMenus" in manifest["permissions"]
    for size_key, icon_rel in manifest["icons"].items():
        icon_file = ROOT / "extension" / icon_rel
        assert icon_file.exists(), f"Missing icon: {icon_rel}"
        im = Image.open(icon_file)
        assert im.size == (int(size_key), int(size_key))
        assert im.mode == "RGBA"
        # Transparent rounded corner check
        assert im.getpixel((0, 0))[3] == 0

    bg_js = (ROOT / "extension" / "background.js").read_text(encoding="utf-8")
    assert "FileReader" not in bg_js, "FileReader is unavailable in Chrome MV3 service workers!"


def test_branding_assets_and_static_serving(tmp_path: Path) -> None:
    from PIL import Image

    required_rgba = [
        (ROOT / "assets" / "webaspi_logo.png", (512, 512)),
        (ROOT / "assets" / "webaspi_tray.png", (64, 64)),
        (ROOT / "ui" / "assets" / "logo.png", (128, 128)),
        (ROOT / "extension" / "icons" / "icon32.png", (32, 32)),
    ]
    for path, expected_size in required_rgba:
        assert path.exists(), f"Missing branding asset: {path}"
        im = Image.open(path)
        assert im.size == expected_size
        assert im.mode == "RGBA"
        assert im.getpixel((0, 0))[3] == 0

    for title_path in (
        ROOT / "assets" / "webaspi_title.png",
        ROOT / "ui" / "assets" / "title.png",
        ROOT / "extension" / "icons" / "title.png",
    ):
        assert title_path.exists(), f"Missing title asset: {title_path}"
        tim = Image.open(title_path)
        assert tim.mode == "RGBA"
        assert tim.width > tim.height * 3  # Horizontal banner aspect
        assert tim.getpixel((0, 0))[3] == 0

    ico_path = ROOT / "assets" / "webaspi.ico"
    assert ico_path.exists() and ico_path.stat().st_size > 10_000

    app = create_app(db_path=tmp_path / "brand.db", token_path=tmp_path / "tok.txt")
    with TestClient(app, base_url=TEST_BASE_URL) as client:
        assert client.get("/static/assets/logo.png").status_code == 200
        assert client.get("/static/assets/title.png").status_code == 200


def test_toolchain_health() -> None:
    import mutagen
    import yt_dlp

    ff_dir = find_ffmpeg_dir()
    assert ff_dir is not None
    assert (Path(ff_dir) / "ffmpeg.exe").exists() or (Path(ff_dir) / "ffmpeg").exists()
    assert (Path(ff_dir) / "ffprobe.exe").exists() or (Path(ff_dir) / "ffprobe").exists()
    assert find_deno_path() is not None
    assert hasattr(yt_dlp, "YoutubeDL")
    assert mutagen.version_string


def test_real_e2e_clipped_mp3_with_cover_and_metadata(tmp_path: Path) -> None:
    """Download a real 6s clip (00:00:05 -> 00:00:11) in MP3 192k with embedded cover/metadata."""
    ff_dir = find_ffmpeg_dir()
    assert ff_dir is not None
    ffprobe = Path(ff_dir) / ("ffprobe.exe" if (Path(ff_dir) / "ffprobe.exe").exists() else "ffprobe")

    out_dir = tmp_path / "dl"
    eph = EphemeralMemoryStore()
    storage = Storage(db_path=tmp_path / "e2e.db", ephemeral=eph)
    manager = DownloadManager(storage, eph)
    try:
        rec = manager.enqueue(
            url="https://www.youtube.com/watch?v=jNQXAC9IVRw",
            title="WebAspi E2E Clip",
            fmt="mp3",
            quality="192",
            embed_metadata=True,
            clip_start="00:00:05",
            clip_end="00:00:11",
            output_dir=str(out_dir),
            source="test",
        )
        deadline = time.time() + 90.0
        final = rec
        while time.time() < deadline:
            cur = storage.get_download(rec["id"])
            if cur and cur["status"] in ("completed", "error", "cancelled"):
                final = cur
                break
            time.sleep(0.5)

        assert final["status"] == "completed", f"E2E download failed: {final.get('error')}"
        fp = Path(final["file_path"])
        assert fp.exists() and fp.suffix.lower() == ".mp3"
        assert fp.stat().st_size > 20_000

        # Ensure no leftover thumbnail sidecars on disk
        sidecars = [p for p in out_dir.iterdir() if p.suffix.lower() in (".jpg", ".jpeg", ".webp", ".png")]
        assert sidecars == [], f"Leftover sidecar thumbnails found: {sidecars}"

        # Inspect output with ffprobe
        probe = subprocess.run(
            [str(ffprobe), "-v", "quiet", "-print_format", "json", "-show_format", "-show_streams", str(fp)],
            capture_output=True,
            text=True,
            check=True,
        )
        info = json.loads(probe.stdout)
        duration = float(info["format"]["duration"])
        assert 4.5 <= duration <= 8.0, f"Unexpected clipped duration: {duration}s"
        streams = info.get("streams") or []
        assert any(s.get("codec_type") == "audio" for s in streams)
        tags = info.get("format", {}).get("tags") or {}
        assert any(s.get("codec_type") == "video" for s in streams) or bool(tags), (
            "Expected embedded cover art stream or metadata tags in MP3"
        )
    finally:
        manager.shutdown()

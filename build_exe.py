"""Build standalone Windows .exe (PyInstaller) and zipped browser extension."""
from __future__ import annotations

import shutil
import subprocess
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent
DIST_DIR = ROOT / "dist"
EXT_DIR = ROOT / "extension"


def find_static_ffmpeg_dir() -> Path | None:
    try:
        import static_ffmpeg

        ffmpeg_path, _ = static_ffmpeg.run.get_or_fetch_platform_executables_else_raise()
        if ffmpeg_path:
            return Path(ffmpeg_path).resolve().parent
    except Exception:
        pass
    return None


def zip_extension() -> Path:
    DIST_DIR.mkdir(parents=True, exist_ok=True)
    zip_path = DIST_DIR / "WebAspi-Extension.zip"
    if zip_path.exists():
        zip_path.unlink()
    with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as zf:
        for file in EXT_DIR.rglob("*"):
            if file.is_file():
                zf.write(file, file.relative_to(EXT_DIR))
    # Also copy unpacked extension beside dist output
    out_ext = DIST_DIR / "extension"
    if out_ext.exists():
        shutil.rmtree(out_ext)
    shutil.copytree(EXT_DIR, out_ext)
    print(f"Extension packaged: {zip_path}")
    return zip_path


def build_exe() -> None:
    # Ensure icons exist
    ico = ROOT / "assets" / "webaspi.ico"
    if not ico.exists():
        subprocess.run([sys.executable, str(ROOT / "assets" / "generate_assets.py")], check=True)

    cmd = [
        sys.executable,
        "-m",
        "PyInstaller",
        "--noconfirm",
        "--clean",
        "--windowed",
        "--name", "WebAspi",
        "--icon", str(ico),
        "--add-data", f"{ROOT / 'ui'};ui",
        "--add-data", f"{ROOT / 'assets'};assets",
        "--hidden-import", "pystray._win32",
        "--hidden-import", "mutagen",
        "--hidden-import", "uvicorn.logging",
        "--hidden-import", "uvicorn.loops.auto",
        "--hidden-import", "uvicorn.protocols.http.auto",
        "--hidden-import", "uvicorn.protocols.websockets.auto",
        "--hidden-import", "uvicorn.lifespan.on",
    ]

    ff_dir = find_static_ffmpeg_dir()
    if ff_dir and ff_dir.exists():
        cmd.extend(["--add-binary", f"{ff_dir / 'ffmpeg.exe'};ffmpeg"])
        ffprobe = ff_dir / "ffprobe.exe"
        if ffprobe.exists():
            cmd.extend(["--add-binary", f"{ffprobe};ffmpeg"])

    # Bundle deno.exe for yt-dlp EJS YouTube support
    try:
        from backend.config import find_deno_path

        deno_bin = find_deno_path()
        if deno_bin and Path(deno_bin).exists():
            cmd.extend(["--add-binary", f"{deno_bin};deno"])
    except Exception:
        pass

    cmd.append(str(ROOT / "app.py"))
    print("Running:", " ".join(cmd))
    subprocess.run(cmd, check=True, cwd=str(ROOT))
    zip_extension()
    print(f"Build terminé dans {DIST_DIR / 'WebAspi'}")


if __name__ == "__main__":
    build_exe()

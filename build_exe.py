"""Build standalone Windows bundle (PyInstaller --onedir) and Inno Setup installer."""
from __future__ import annotations

import argparse
import hashlib
import os
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
DIST_DIR = ROOT / "dist"
APP_DIST_DIR = DIST_DIR / "WebAspi"
EXT_DIR = ROOT / "extension"
INSTALLER_DIR = ROOT / "installer"
VERSION_FILE = INSTALLER_DIR / "version_info.txt"
GUIDE_FILE = INSTALLER_DIR / "GUIDE_INSTALLATION.txt"
GUIDE_PDF_FILE = INSTALLER_DIR / "GUIDE_INSTALLATION_WebAspi_v1.0.0.pdf"
SBOM_FILE = ROOT / "sbom.cdx.json"
ISS_FILE = INSTALLER_DIR / "webaspi.iss"
APP_VERSION = "1.0.2"

FINAL_ASSETS = (
    "webaspi.ico",
    "webaspi_logo.png",
    "webaspi_title.png",
    "webaspi_tray.png",
    "webaspi_anim.webp",
)

HIDDEN_IMPORTS = (
    "pystray._win32",
    "mutagen",
    "uvicorn.logging",
    "uvicorn.loops.auto",
    "uvicorn.protocols.http.auto",
    "uvicorn.protocols.websockets.auto",
    "uvicorn.lifespan.on",
    "webview.platforms.edgechromium",
    "clr_loader",
    "pythonnet",
)

EXCLUDED_MODULES = (
    "static_ffmpeg",
    "deno",
    "pytest",
    "_pytest",
    "httpx",
    "pygments",
    "rich",
    "docutils",
    "pip",
    "setuptools",
    "tkinter",
)


def _dir_size_mb(path: Path) -> float:
    if not path.exists():
        return 0.0
    total = sum(f.stat().st_size for f in path.rglob("*") if f.is_file())
    return total / (1024 * 1024)


def find_static_ffmpeg_dir() -> Path:
    import static_ffmpeg

    ffmpeg_path, ffprobe_path = static_ffmpeg.run.get_or_fetch_platform_executables_else_raise()
    ff_exe = Path(ffmpeg_path).resolve()
    fp_exe = Path(ffprobe_path).resolve()
    if not ff_exe.is_file():
        raise FileNotFoundError(f"ffmpeg.exe introuvable : {ff_exe}")
    if not fp_exe.is_file():
        raise FileNotFoundError(f"ffprobe.exe introuvable : {fp_exe}")
    return ff_exe.parent


def find_deno_binary() -> Path:
    sys.path.insert(0, str(ROOT))
    from backend.config import find_deno_path

    deno_bin = find_deno_path()
    if not deno_bin:
        raise FileNotFoundError("deno.exe introuvable (requis pour yt-dlp-ejs / YouTube).")
    deno_path = Path(deno_bin).resolve()
    if not deno_path.is_file():
        raise FileNotFoundError(f"deno.exe introuvable : {deno_path}")
    return deno_path


def find_iscc() -> Path | None:
    on_path = shutil.which("ISCC") or shutil.which("iscc")
    if on_path:
        return Path(on_path)
    candidates: list[Path] = []
    local_app_data = os.environ.get("LOCALAPPDATA")
    if local_app_data:
        candidates.append(Path(local_app_data) / "Programs" / "Inno Setup 6" / "ISCC.exe")
    candidates.extend(
        [
            Path(r"C:\Program Files (x86)\Inno Setup 6\ISCC.exe"),
            Path(r"C:\Program Files\Inno Setup 6\ISCC.exe"),
        ]
    )
    for cand in candidates:
        if cand.is_file():
            return cand
    return None


def copy_extension_and_guide() -> None:
    out_ext = APP_DIST_DIR / "extension"
    if out_ext.exists():
        shutil.rmtree(out_ext)
    shutil.copytree(
        EXT_DIR,
        out_ext,
        ignore=shutil.ignore_patterns("__pycache__", "*.pyc", ".DS_Store", "Thumbs.db"),
    )
    print(f"Extension copiée dans : {out_ext}")

    if GUIDE_FILE.is_file():
        dst_guide = APP_DIST_DIR / GUIDE_FILE.name
        shutil.copy2(GUIDE_FILE, dst_guide)
        print(f"Guide copié dans : {dst_guide}")


def build_bundle() -> None:
    ico = ROOT / "assets" / "webaspi.ico"
    if not ico.exists():
        subprocess.run([sys.executable, str(ROOT / "assets" / "generate_assets.py")], check=True)

    for asset_name in FINAL_ASSETS:
        asset_path = ROOT / "assets" / asset_name
        if not asset_path.is_file():
            raise FileNotFoundError(f"Ressource manquante : {asset_path}")

    ff_dir = find_static_ffmpeg_dir()
    deno_path = find_deno_binary()

    cmd = [
        sys.executable,
        "-m",
        "PyInstaller",
        "--onedir",
        "--windowed",
        "--noconfirm",
        "--clean",
        "--name",
        "WebAspi",
        "--icon",
        str(ico),
    ]

    if VERSION_FILE.is_file():
        cmd.extend(["--version-file", str(VERSION_FILE)])

    cmd.extend(["--add-data", f"{ROOT / 'ui'};ui"])
    for asset_name in FINAL_ASSETS:
        cmd.extend(["--add-data", f"{ROOT / 'assets' / asset_name};assets"])

    cmd.extend(["--collect-all", "yt_dlp_ejs"])
    cmd.extend(["--collect-data", "webview"])

    for mod in HIDDEN_IMPORTS:
        cmd.extend(["--hidden-import", mod])

    for mod in EXCLUDED_MODULES:
        cmd.extend(["--exclude-module", mod])

    cmd.extend(["--add-binary", f"{ff_dir / 'ffmpeg.exe'};ffmpeg"])
    cmd.extend(["--add-binary", f"{ff_dir / 'ffprobe.exe'};ffmpeg"])
    cmd.extend(["--add-binary", f"{deno_path};deno"])

    cmd.append(str(ROOT / "app.py"))

    print("Running PyInstaller:", " ".join(cmd))
    subprocess.run(cmd, check=True, cwd=str(ROOT))

    copy_extension_and_guide()

    print("\n--- Résumé du bundle ---")
    print(f"Bundle total        : {_dir_size_mb(APP_DIST_DIR):.1f} Mo ({APP_DIST_DIR})")
    print(f"_internal/ffmpeg    : {_dir_size_mb(APP_DIST_DIR / '_internal' / 'ffmpeg'):.1f} Mo")
    print(f"_internal/deno      : {_dir_size_mb(APP_DIST_DIR / '_internal' / 'deno'):.1f} Mo")


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest().lower()


def write_release_checksums(setup_exe: Path) -> Path:
    """Copy SBOM into dist/ and generate SHA256SUMS.txt for published release artifacts."""
    artifacts: list[Path] = [setup_exe]
    if GUIDE_PDF_FILE.is_file():
        artifacts.append(GUIDE_PDF_FILE)
    if SBOM_FILE.is_file():
        dst_sbom = DIST_DIR / SBOM_FILE.name
        shutil.copy2(SBOM_FILE, dst_sbom)
        artifacts.append(dst_sbom)

    lines = [f"{_sha256_file(p)}  {p.name}" for p in artifacts]
    sums_path = DIST_DIR / "SHA256SUMS.txt"
    sums_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"Sommes SHA-256 écrites dans : {sums_path}")
    for line in lines:
        print(f"  {line}")
    return sums_path


def build_installer() -> Path:
    if not ISS_FILE.is_file():
        raise FileNotFoundError(f"Script Inno Setup introuvable : {ISS_FILE}")
    iscc = find_iscc()
    if iscc is None:
        raise FileNotFoundError(
            "ISCC.exe (Inno Setup 6) introuvable. Installe-le avec : "
            "winget install --id JRSoftware.InnoSetup --scope user"
        )
    print(f"\nCompilation de l'installateur avec : {iscc}")
    subprocess.run([str(iscc), str(ISS_FILE)], check=True, cwd=str(ROOT))
    setup_exe = DIST_DIR / f"WebAspi-Setup-{APP_VERSION}.exe"
    if not setup_exe.is_file():
        raise FileNotFoundError(f"Installateur attendu introuvable : {setup_exe}")
    size_mb = setup_exe.stat().st_size / (1024 * 1024)
    print(f"Installateur généré : {setup_exe} ({size_mb:.1f} Mo)")
    write_release_checksums(setup_exe)
    return setup_exe


def main() -> int:
    parser = argparse.ArgumentParser(description="Build WebAspi Windows bundle and installer.")
    parser.add_argument(
        "--no-installer",
        action="store_true",
        help="Construire uniquement le dossier dist/WebAspi sans lancer Inno Setup.",
    )
    args = parser.parse_args()

    build_bundle()
    if not args.no_installer:
        build_installer()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

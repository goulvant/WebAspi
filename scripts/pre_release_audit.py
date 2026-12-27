"""Pre-release audit script for WebAspi v1.0."""
from __future__ import annotations

import json
import py_compile
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def check_python_syntax() -> list[str]:
    errors: list[str] = []
    for py_file in sorted(ROOT.rglob("*.py")):
        if ".venv" in py_file.parts or "dist" in py_file.parts or "build" in py_file.parts:
            continue
        try:
            py_compile.compile(str(py_file), doraise=True)
        except py_compile.PyCompileError as exc:
            errors.append(f"Python syntax error in {py_file}: {exc}")
    return errors


def check_json_files() -> list[str]:
    errors: list[str] = []
    for json_file in (ROOT / "extension" / "manifest.json",):
        try:
            json.loads(json_file.read_text(encoding="utf-8"))
        except Exception as exc:
            errors.append(f"JSON error in {json_file}: {exc}")
    return errors


def check_js_balance_and_mv3() -> list[str]:
    errors: list[str] = []
    js_files = [
        ROOT / "extension" / "background.js",
        ROOT / "extension" / "content.js",
        ROOT / "extension" / "popup.js",
        ROOT / "ui" / "app.js",
    ]
    for path in js_files:
        text = path.read_text(encoding="utf-8")
        if path.name == "background.js" and "FileReader" in text:
            errors.append(f"Forbidden FileReader found in MV3 service worker: {path}")
        if text.count("{") != text.count("}"):
            errors.append(f"Unbalanced braces in {path}: {{={text.count('{')} }}={text.count('}')}")
        if text.count("(") != text.count(")"):
            # Rough sanity warning only if large mismatch — ignore regex parens in comments/strings
            diff = abs(text.count("(") - text.count(")"))
            if diff > 10:
                errors.append(f"Large paren imbalance in {path}: diff={diff}")
    return errors


def check_dependencies() -> list[str]:
    errors: list[str] = []
    for mod in ("fastapi", "uvicorn", "yt_dlp", "mutagen", "pystray", "webview", "PyInstaller", "PIL"):
        try:
            __import__(mod)
        except Exception as exc:
            errors.append(f"Missing Python module {mod}: {exc}")

    sys.path.insert(0, str(ROOT))
    from backend.config import find_deno_path, find_ffmpeg_dir

    ff_dir = find_ffmpeg_dir()
    if not ff_dir:
        errors.append("FFmpeg executable not found")
    else:
        ffprobe = Path(ff_dir) / ("ffprobe.exe" if sys.platform == "win32" else "ffprobe")
        if not ffprobe.exists():
            errors.append(f"ffprobe not found in {ff_dir}")
    if not find_deno_path():
        errors.append("deno executable not found")
    return errors


def main() -> int:
    print("=== WebAspi v1.0 Pre-Release Audit ===")
    all_errors: list[str] = []

    for label, fn in (
        ("Python compilation", check_python_syntax),
        ("JSON manifests", check_json_files),
        ("JS balance & MV3 safety", check_js_balance_and_mv3),
        ("Dependencies & binaries", check_dependencies),
    ):
        errs = fn()
        status = "OK" if not errs else "FAIL"
        print(f"[{status}] {label}")
        for e in errs:
            print(f"  - {e}")
        all_errors.extend(errs)

    if all_errors:
        print(f"\nAudit FAILED with {len(all_errors)} error(s).")
        return 1

    print("\nRunning full pytest suite...")
    res = subprocess.run([sys.executable, "-m", "pytest", "-v"], cwd=str(ROOT))
    if res.returncode != 0:
        print("\nAudit FAILED: pytest returned non-zero exit code.")
        return res.returncode

    print("\n=== ALL PRE-RELEASE CHECKS PASSED ===")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

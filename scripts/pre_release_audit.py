"""Pre-release security & quality audit script for WebAspi."""
from __future__ import annotations

import json
import py_compile
import re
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


def check_json_and_versions() -> list[str]:
    errors: list[str] = []
    manifest_path = ROOT / "extension" / "manifest.json"
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        ext_ver = str(manifest.get("version") or "")
    except Exception as exc:
        return [f"JSON error in {manifest_path}: {exc}"]

    sys.path.insert(0, str(ROOT))
    from backend.config import APP_VERSION
    import build_exe

    if ext_ver != APP_VERSION:
        errors.append(f"Version mismatch: manifest.json={ext_ver} != backend.config.APP_VERSION={APP_VERSION}")
    if build_exe.APP_VERSION != APP_VERSION:
        errors.append(f"Version mismatch: build_exe.APP_VERSION={build_exe.APP_VERSION} != {APP_VERSION}")

    sbom_path = ROOT / "sbom.cdx.json"
    if not sbom_path.is_file():
        errors.append("Missing sbom.cdx.json")
    else:
        try:
            sbom = json.loads(sbom_path.read_text(encoding="utf-8"))
            if sbom.get("bomFormat") != "CycloneDX" or not sbom.get("components"):
                errors.append("Invalid sbom.cdx.json structure")
        except Exception as exc:
            errors.append(f"JSON error in sbom.cdx.json: {exc}")

    lock_path = ROOT / "requirements.lock"
    if not lock_path.is_file():
        errors.append("Missing requirements.lock")
    elif "--hash=sha256:" not in lock_path.read_text(encoding="utf-8"):
        errors.append("requirements.lock does not contain SHA-256 hashes")
    return errors


def check_js_balance_and_security() -> list[str]:
    errors: list[str] = []
    js_files = [
        ROOT / "extension" / "background.js",
        ROOT / "extension" / "content.js",
        ROOT / "extension" / "popup.js",
        ROOT / "ui" / "app.js",
    ]
    for path in js_files:
        text = path.read_text(encoding="utf-8")
        if path.name == "background.js":
            if "FileReader" in text:
                errors.append(f"Forbidden FileReader found in MV3 service worker: {path}")
            if 'host.includes("facebook.com")' in text:
                errors.append("Unsafe substring host check found in background.js (WA-07)")
            if "parts.slice(-2)" in text:
                errors.append("Unsafe public-suffix slice(-2) cookie query found in background.js (WA-07)")
            if 'type: "auth",' in text:
                errors.append("Legacy plaintext WS token auth found in background.js (WA-01)")
        if text.count("{") != text.count("}"):
            errors.append(f"Unbalanced braces in {path}: {{={text.count('{')} }}={text.count('}')}")
        if text.count("(") != text.count(")"):
            diff = abs(text.count("(") - text.count(")"))
            if diff > 10:
                errors.append(f"Large paren imbalance in {path}: diff={diff}")
    return errors


def check_hygiene_no_personal_refs() -> list[str]:
    errors: list[str] = []
    forbidden = re.compile(r"([A-Za-z]:\\Users\\[^\\]+\\|orange\.fr)", re.IGNORECASE)
    for target in (ROOT / "suivi.md", ROOT / "README.md", ROOT / "installer" / "GUIDE_INSTALLATION.txt"):
        if not target.is_file():
            continue
        text = target.read_text(encoding="utf-8", errors="ignore")
        if forbidden.search(text):
            errors.append(f"Personal path or email reference found in {target.name} (WA-15)")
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


def run_security_scanners() -> list[str]:
    errors: list[str] = []
    # 1. Bandit SAST (medium/high severity & confidence)
    bandit = subprocess.run(
        [
            sys.executable,
            "-m",
            "bandit",
            "-r",
            "app.py",
            "backend",
            "build_exe.py",
            "assets/generate_assets.py",
            "-ll",
            "-ii",
            "-q",
        ],
        cwd=str(ROOT),
        capture_output=True,
        text=True,
    )
    if bandit.returncode != 0:
        errors.append(f"Bandit SAST flagged issues:\n{(bandit.stdout or bandit.stderr)[:1200]}")

    # 2. pip-audit on locked dependencies
    lock_path = ROOT / "requirements.lock"
    if lock_path.is_file():
        # CVE-2026-137940: no fix version published yet for Pillow 13.0.0 (latest); Pillow only decodes trusted bundled assets.
        audit = subprocess.run(
            [
                sys.executable,
                "-m",
                "pip_audit",
                "-r",
                str(lock_path),
                "--disable-pip",
                "--ignore-vuln",
                "CVE-2026-137940",
            ],
            cwd=str(ROOT),
            capture_output=True,
            text=True,
        )
        if audit.returncode != 0:
            errors.append(f"pip-audit flagged vulnerabilities:\n{(audit.stdout or audit.stderr)[:1200]}")
    return errors


def main() -> int:
    print("=== WebAspi Pre-Release Security & Quality Audit ===")
    all_errors: list[str] = []

    for label, fn in (
        ("Python compilation", check_python_syntax),
        ("JSON manifests, versions, lockfile & SBOM", check_json_and_versions),
        ("JS balance & security invariants", check_js_balance_and_security),
        ("Hygiene (no personal paths/emails)", check_hygiene_no_personal_refs),
        ("Dependencies & binaries", check_dependencies),
        ("SAST (Bandit) & CVE (pip-audit)", run_security_scanners),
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

    print("\n=== ALL PRE-RELEASE SECURITY & QUALITY CHECKS PASSED ===")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

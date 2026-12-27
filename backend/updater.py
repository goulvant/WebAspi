"""Built-in yt-dlp version check and update helper."""
from __future__ import annotations

import hashlib
import importlib
import shutil
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path
from typing import Any

import requests
import yt_dlp

from .config import IS_FROZEN
from .py_overrides import get_overrides_dir


def get_ytdlp_version() -> str:
    try:
        import yt_dlp.version as yv

        return str(yv.__version__)
    except Exception:
        return "inconnue"


def check_ytdlp_update() -> dict[str, Any]:
    current = get_ytdlp_version()
    try:
        resp = requests.get("https://pypi.org/pypi/yt-dlp/json", timeout=8)
        resp.raise_for_status()
        latest = str(resp.json()["info"]["version"])
        return {
            "ok": True,
            "current": current,
            "latest": latest,
            "update_available": latest != current,
        }
    except Exception as exc:
        return {
            "ok": False,
            "current": current,
            "latest": None,
            "update_available": False,
            "error": str(exc)[:200],
        }


def _select_pure_wheel(urls: list[dict[str, Any]]) -> dict[str, Any]:
    """Pick the best pure-Python wheel entry from a PyPI release urls list."""
    wheels = [u for u in urls if u.get("packagetype") == "bdist_wheel"]
    for u in wheels:
        fn = str(u.get("filename") or "")
        if fn.endswith("-py3-none-any.whl"):
            return u
    for u in wheels:
        fn = str(u.get("filename") or "")
        if fn.endswith("none-any.whl"):
            return u
    raise RuntimeError("Aucune wheel pur-Python compatible trouvée sur PyPI.")


def _safe_extract_package_from_wheel(
    wheel_path: Path,
    top_dir: str,
    staging_dir: Path,
) -> Path:
    """Safely extract only ``top_dir/...`` entries from a wheel into ``staging_dir``."""
    prefix = f"{top_dir}/"
    staging_resolved = staging_dir.resolve()
    extracted = 0

    with zipfile.ZipFile(wheel_path, "r") as zf:
        for member in zf.infolist():
            name = member.filename.replace("\\", "/")
            if not name.startswith(prefix):
                continue
            if name.startswith("/") or (len(name) >= 2 and name[1] == ":"):
                raise ValueError(f"Chemin absolu interdit dans la wheel : {name}")
            parts = name.split("/")
            if any(p == ".." for p in parts):
                raise ValueError(f"Traversée de chemin interdite dans la wheel : {name}")

            dest = (staging_resolved / Path(*parts)).resolve()
            try:
                dest.relative_to(staging_resolved)
            except ValueError as exc:
                raise ValueError(f"Extraction hors dossier interdite : {name}") from exc

            if member.is_dir() or name.endswith("/"):
                dest.mkdir(parents=True, exist_ok=True)
                continue

            dest.parent.mkdir(parents=True, exist_ok=True)
            with zf.open(member, "r") as src, open(dest, "wb") as dst:
                shutil.copyfileobj(src, dst)
            extracted += 1

    pkg_dir = staging_resolved / top_dir
    if extracted == 0 or not (pkg_dir / "__init__.py").is_file():
        raise RuntimeError(f"Contenu invalide dans la wheel pour le module {top_dir}.")
    if top_dir == "yt_dlp" and not (pkg_dir / "version.py").is_file():
        raise RuntimeError("Fichier yt_dlp/version.py manquant dans la wheel.")
    if top_dir == "yt_dlp_ejs" and not (pkg_dir / "yt" / "solver" / "core.min.js").is_file():
        raise RuntimeError("Fichier yt_dlp_ejs/yt/solver/core.min.js manquant dans la wheel.")
    return pkg_dir


def _download_and_extract_pure_wheel(
    package_name: str,
    top_dir: str,
    overrides_dir: Path,
) -> tuple[str, Path]:
    """Download the latest pure-Python wheel from PyPI, verify SHA-256, and swap it in."""
    overrides_dir.mkdir(parents=True, exist_ok=True)
    resp = requests.get(f"https://pypi.org/pypi/{package_name}/json", timeout=15)
    resp.raise_for_status()
    payload = resp.json()
    latest_version = str(payload["info"]["version"])
    wheel_info = _select_pure_wheel(payload.get("urls") or [])

    wheel_url = str(wheel_info["url"])
    expected_sha256 = str((wheel_info.get("digests") or {}).get("sha256") or "").lower().strip()
    if not expected_sha256:
        raise RuntimeError(f"Empreinte SHA-256 absente pour {package_name} {latest_version}.")

    staging_dir = overrides_dir / f".staging_{top_dir}"
    backup_dir = overrides_dir / f"._old_{top_dir}"
    target_dir = overrides_dir / top_dir
    tmp_wheel_path: Path | None = None

    try:
        if staging_dir.exists():
            shutil.rmtree(staging_dir, ignore_errors=True)
        staging_dir.mkdir(parents=True, exist_ok=True)

        with tempfile.NamedTemporaryFile(
            mode="wb",
            dir=str(overrides_dir),
            prefix=f".{top_dir}_",
            suffix=".whl",
            delete=False,
        ) as tmp_file:
            tmp_wheel_path = Path(tmp_file.name)
            digest = hashlib.sha256()
            with requests.get(wheel_url, stream=True, timeout=30) as dl:
                dl.raise_for_status()
                for chunk in dl.iter_content(chunk_size=65536):
                    if chunk:
                        digest.update(chunk)
                        tmp_file.write(chunk)

        actual_sha256 = digest.hexdigest().lower()
        if actual_sha256 != expected_sha256:
            raise ValueError(
                f"Vérification SHA-256 échouée pour {package_name} "
                f"(attendu {expected_sha256[:12]}…, reçu {actual_sha256[:12]}…)."
            )

        staged_pkg = _safe_extract_package_from_wheel(tmp_wheel_path, top_dir, staging_dir)

        if backup_dir.exists():
            shutil.rmtree(backup_dir, ignore_errors=True)

        moved_old = False
        try:
            if target_dir.exists():
                target_dir.rename(backup_dir)
                moved_old = True
            staged_pkg.rename(target_dir)
        except Exception:
            if moved_old and backup_dir.exists() and not target_dir.exists():
                backup_dir.rename(target_dir)
            raise

        if backup_dir.exists():
            shutil.rmtree(backup_dir, ignore_errors=True)
        return latest_version, target_dir
    finally:
        if tmp_wheel_path and tmp_wheel_path.exists():
            try:
                tmp_wheel_path.unlink()
            except Exception:
                pass
        if staging_dir.exists():
            shutil.rmtree(staging_dir, ignore_errors=True)


def update_ytdlp() -> dict[str, Any]:
    before = get_ytdlp_version()
    if IS_FROZEN:
        overrides_dir = get_overrides_dir()
        try:
            latest_ver, _ = _download_and_extract_pure_wheel("yt-dlp", "yt_dlp", overrides_dir)
            ejs_note = ""
            try:
                ejs_ver, _ = _download_and_extract_pure_wheel(
                    "yt-dlp-ejs", "yt_dlp_ejs", overrides_dir
                )
                ejs_note = f" + yt-dlp-ejs v{ejs_ver}"
            except Exception:
                pass

            if latest_ver == before:
                return {
                    "ok": True,
                    "before": before,
                    "after": latest_ver,
                    "restart_required": False,
                    "message": f"yt-dlp est déjà à jour (v{latest_ver}){ejs_note}.",
                }
            return {
                "ok": True,
                "before": before,
                "after": latest_ver,
                "restart_required": True,
                "message": (
                    f"yt-dlp mis à jour : {before} → {latest_ver}{ejs_note} "
                    "(redémarre WebAspi pour activer la nouvelle version)."
                ),
            }
        except Exception as exc:
            return {"ok": False, "before": before, "after": before, "error": str(exc)[:300]}

    try:
        proc = subprocess.run(
            [sys.executable, "-m", "pip", "install", "--upgrade", "yt-dlp"],
            capture_output=True,
            text=True,
            timeout=120,
        )
        if proc.returncode != 0:
            return {
                "ok": False,
                "before": before,
                "after": before,
                "error": (proc.stderr or proc.stdout or "Erreur pip")[:400],
            }
        importlib.reload(yt_dlp.version)
        after = get_ytdlp_version()
        return {
            "ok": True,
            "before": before,
            "after": after,
            "message": (
                f"yt-dlp mis à jour : {before} → {after} (redémarre WebAspi pour activer le nouveau module)."
                if after != before
                else f"yt-dlp est déjà à jour (v{after})."
            ),
        }
    except Exception as exc:
        return {"ok": False, "before": before, "after": before, "error": str(exc)[:300]}

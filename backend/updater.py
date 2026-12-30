"""Built-in yt-dlp version check and hardened update helper."""
from __future__ import annotations

import hashlib
import importlib
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import zipfile
from pathlib import Path
from typing import Any
from urllib.parse import urljoin, urlparse

import requests
import yt_dlp

from .config import IS_FROZEN
from .py_overrides import get_overrides_dir

ALLOWED_WHEEL_HOSTS = frozenset({"files.pythonhosted.org", "pypi.org"})
MAX_WHEEL_BYTES = 25 * 1024 * 1024  # 25 MiB
MAX_EXTRACTED_FILES = 2500
MAX_SINGLE_FILE_BYTES = 15 * 1024 * 1024  # 15 MiB
MAX_EXTRACTED_BYTES = 60 * 1024 * 1024  # 60 MiB
_UPDATE_LOCK = threading.Lock()


def get_ytdlp_version() -> str:
    try:
        import yt_dlp.version as yv

        return str(yv.__version__)
    except Exception:
        return "inconnue"


def _parse_version_key(version: str) -> tuple[int, ...] | None:
    """Parse a numeric dot-separated version (e.g. '2026.12.12') without external packaging deps."""
    m = re.match(r"^\s*v?(\d+(?:\.\d+)*)", str(version or ""))
    if not m:
        return None
    try:
        return tuple(int(part) for part in m.group(1).split("."))
    except ValueError:
        return None


def _validate_https_host(url: str) -> str:
    parsed = urlparse(str(url or "").strip())
    if parsed.scheme != "https":
        raise ValueError(f"Schéma non sécurisé refusé pour la mise à jour : {parsed.scheme or 'vide'}")
    if parsed.username is not None or parsed.password is not None:
        raise ValueError("Identifiants intégrés interdits dans l'URL de mise à jour.")
    host = (parsed.hostname or "").strip().lower().rstrip(".")
    if host not in ALLOWED_WHEEL_HOSTS:
        raise ValueError(f"Hôte de mise à jour non autorisé : {host or 'inconnu'}")
    return str(url).strip()


def _safe_pypi_get(url: str, *, stream: bool = False, timeout: int = 15, max_redirects: int = 3) -> requests.Response:
    """Perform HTTPS GET restricted strictly to PyPI allowlisted hosts across redirects."""
    sess = requests.Session()
    sess.trust_env = False
    current = _validate_https_host(url)
    for _ in range(max_redirects + 1):
        resp = sess.get(current, stream=stream, timeout=timeout, allow_redirects=False)
        if resp.is_redirect or resp.status_code in (301, 302, 303, 307, 308):
            location = resp.headers.get("Location")
            resp.close()
            if not location:
                raise ValueError("Redirection invalide lors de la mise à jour.")
            current = _validate_https_host(urljoin(current, location.strip()))
            continue
        return resp
    raise ValueError("Trop de redirections lors de la mise à jour.")


def check_ytdlp_update() -> dict[str, Any]:
    current = get_ytdlp_version()
    try:
        resp = _safe_pypi_get("https://pypi.org/pypi/yt-dlp/json", timeout=8)
        resp.raise_for_status()
        latest = str(resp.json()["info"]["version"])
        cur_key = _parse_version_key(current)
        lat_key = _parse_version_key(latest)
        update_available = (lat_key > cur_key) if (cur_key and lat_key) else (latest != current)
        return {
            "ok": True,
            "current": current,
            "latest": latest,
            "update_available": update_available,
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
    """Safely extract only ``top_dir/...`` entries from a wheel into ``staging_dir`` with zip-bomb quotas."""
    prefix = f"{top_dir}/"
    staging_resolved = staging_dir.resolve()
    extracted_files = 0
    total_written = 0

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

            extracted_files += 1
            if extracted_files > MAX_EXTRACTED_FILES:
                raise ValueError("Archive wheel refusée : nombre maximal de fichiers dépassé.")
            if member.file_size > MAX_SINGLE_FILE_BYTES:
                raise ValueError(f"Fichier trop volumineux dans la wheel : {name}")

            dest.parent.mkdir(parents=True, exist_ok=True)
            file_written = 0
            with zf.open(member, "r") as src, open(dest, "wb") as dst:
                while True:
                    chunk = src.read(65536)
                    if not chunk:
                        break
                    file_written += len(chunk)
                    total_written += len(chunk)
                    if file_written > MAX_SINGLE_FILE_BYTES:
                        raise ValueError(f"Fichier décompressé trop volumineux dans la wheel : {name}")
                    if total_written > MAX_EXTRACTED_BYTES:
                        raise ValueError("Archive wheel refusée : taille totale décompressée dépassée.")
                    dst.write(chunk)

    pkg_dir = staging_resolved / top_dir
    if extracted_files == 0 or not (pkg_dir / "__init__.py").is_file():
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
    *,
    current_version: str | None = None,
) -> tuple[str, Path, bool]:
    """Download the latest pure-Python wheel from PyPI, verify SHA-256 & version monotonicity, and swap it in.

    Returns (version, target_dir, updated_bool).
    """
    overrides_dir.mkdir(parents=True, exist_ok=True)
    resp = _safe_pypi_get(f"https://pypi.org/pypi/{package_name}/json", timeout=15)
    resp.raise_for_status()
    payload = resp.json()
    latest_version = str(payload["info"]["version"])

    if current_version:
        cur_key = _parse_version_key(current_version)
        lat_key = _parse_version_key(latest_version)
        if cur_key is not None and lat_key is not None:
            if lat_key < cur_key:
                raise ValueError(
                    f"Rétrogradation refusée pour {package_name} ({current_version} → {latest_version})."
                )
            if lat_key == cur_key:
                return latest_version, overrides_dir / top_dir, False

    wheel_info = _select_pure_wheel(payload.get("urls") or [])
    wheel_url = _validate_https_host(str(wheel_info["url"]))
    expected_sha256 = str((wheel_info.get("digests") or {}).get("sha256") or "").lower().strip()
    if not expected_sha256 or len(expected_sha256) != 64:
        raise RuntimeError(f"Empreinte SHA-256 absente ou invalide pour {package_name} {latest_version}.")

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
            downloaded_bytes = 0
            with _safe_pypi_get(wheel_url, stream=True, timeout=30) as dl:
                dl.raise_for_status()
                for chunk in dl.iter_content(chunk_size=65536):
                    if not chunk:
                        continue
                    downloaded_bytes += len(chunk)
                    if downloaded_bytes > MAX_WHEEL_BYTES:
                        raise ValueError(f"Wheel {package_name} refusée : taille maximale dépassée.")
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
        return latest_version, target_dir, True
    finally:
        if tmp_wheel_path and tmp_wheel_path.exists():
            try:
                tmp_wheel_path.unlink()
            except Exception:
                pass
        if staging_dir.exists():
            shutil.rmtree(staging_dir, ignore_errors=True)


def update_ytdlp() -> dict[str, Any]:
    if not _UPDATE_LOCK.acquire(blocking=False):
        return {
            "ok": False,
            "before": get_ytdlp_version(),
            "after": get_ytdlp_version(),
            "error": "Une mise à jour de yt-dlp est déjà en cours.",
        }
    try:
        before = get_ytdlp_version()
        if IS_FROZEN:
            overrides_dir = get_overrides_dir()
            try:
                latest_ver, _, changed = _download_and_extract_pure_wheel(
                    "yt-dlp", "yt_dlp", overrides_dir, current_version=before
                )
                ejs_note = ""
                ejs_warning: str | None = None
                try:
                    ejs_ver, _, _ = _download_and_extract_pure_wheel(
                        "yt-dlp-ejs", "yt_dlp_ejs", overrides_dir
                    )
                    ejs_note = f" + yt-dlp-ejs v{ejs_ver}"
                except Exception as ejs_exc:
                    ejs_warning = f"yt-dlp-ejs non mis à jour : {str(ejs_exc)[:160]}"

                if not changed:
                    msg = f"yt-dlp est déjà à jour (v{latest_ver}){ejs_note}."
                    if ejs_warning:
                        msg += f" ({ejs_warning})"
                    return {
                        "ok": True,
                        "before": before,
                        "after": latest_ver,
                        "restart_required": False,
                        "warning": ejs_warning,
                        "message": msg,
                    }
                msg = (
                    f"yt-dlp mis à jour : {before} → {latest_ver}{ejs_note} "
                    "(redémarre WebAspi pour activer la nouvelle version)."
                )
                if ejs_warning:
                    msg += f" ({ejs_warning})"
                return {
                    "ok": True,
                    "before": before,
                    "after": latest_ver,
                    "restart_required": True,
                    "warning": ejs_warning,
                    "message": msg,
                }
            except Exception as exc:
                return {"ok": False, "before": before, "after": before, "error": str(exc)[:300]}

        try:
            proc = subprocess.run(
                [sys.executable, "-m", "pip", "install", "--upgrade", "--only-binary=:all:", "yt-dlp"],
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
    finally:
        _UPDATE_LOCK.release()

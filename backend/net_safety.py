"""Outbound URL validation and SSRF protection for WebAspi (HTTP requests & yt-dlp)."""
from __future__ import annotations

import ipaddress
import socket
from typing import Any
from urllib.parse import urljoin, urlparse

import requests

from .config import API_PORT

_BLOCKED_HOSTNAMES = {"localhost", "ip6-localhost", "ip6-loopback", "metadata.google.internal"}
_BLOCKED_SUFFIXES = (".localhost", ".local", ".internal")
_MAX_REDIRECTS = 5


class SSRFBlockedError(ValueError):
    """Raised when an outbound URL targets a non-public, loopback, local, or disallowed address."""


def is_public_ip(ip_str: str) -> bool:
    """Return True only if ip_str is a globally routable public IP address."""
    try:
        addr = ipaddress.ip_address(ip_str.strip().split("%", 1)[0])
        if isinstance(addr, ipaddress.IPv6Address) and addr.ipv4_mapped is not None:
            addr = addr.ipv4_mapped
        return bool(
            addr.is_global
            and not addr.is_private
            and not addr.is_loopback
            and not addr.is_link_local
            and not addr.is_multicast
            and not addr.is_reserved
            and not addr.is_unspecified
        )
    except ValueError:
        return False


def _is_ambiguous_ip_literal(hostname: str) -> bool:
    """Reject decimal/hex/octal obfuscated IPv4 literals such as 2130706433 or 0x7f000001."""
    h = hostname.strip().lower()
    if h.startswith("0x") or h.isdigit():
        return True
    parts = h.split(".")
    if len(parts) in (2, 3, 4) and all(p.isdigit() or p.startswith("0x") for p in parts if p):
        # Standard dotted decimal IPv4 is handled cleanly by ipaddress.ip_address
        try:
            ipaddress.IPv4Address(h)
            return False
        except ValueError:
            return True
    return False


def assert_safe_url_syntax(url: str | None) -> str:
    """Validate URL scheme, credentials, port, and literal hostname/IP without performing DNS."""
    if not url or not isinstance(url, str):
        raise SSRFBlockedError("URL manquante ou invalide.")
    cleaned = url.strip()
    try:
        parsed = urlparse(cleaned)
    except Exception as exc:
        raise SSRFBlockedError("URL malformée.") from exc

    if parsed.scheme not in ("http", "https"):
        raise SSRFBlockedError("Seuls les schémas http:// et https:// sont autorisés.")
    if parsed.username is not None or parsed.password is not None:
        raise SSRFBlockedError("Identifiants intégrés dans l'URL non autorisés.")

    host = (parsed.hostname or "").strip().lower().rstrip(".")
    if not host:
        raise SSRFBlockedError("Nom d'hôte absent de l'URL.")
    if host in _BLOCKED_HOSTNAMES or host.endswith(_BLOCKED_SUFFIXES):
        raise SSRFBlockedError("Accès aux hôtes locaux ou internes interdit.")

    if parsed.port is not None:
        if parsed.port == API_PORT or parsed.port < 1 or parsed.port > 65535:
            raise SSRFBlockedError("Port réseau non autorisé.")

    if _is_ambiguous_ip_literal(host):
        raise SSRFBlockedError("Notation d'adresse IP non standard interdite.")

    try:
        ipaddress.ip_address(host)
        is_literal = True
    except ValueError:
        is_literal = False

    if is_literal and not is_public_ip(host):
        raise SSRFBlockedError("Accès aux adresses IP privées, locales ou réservées interdit.")

    return cleaned


def assert_public_http_url(url: str | None, *, require_dns: bool = True) -> str:
    """Validate URL syntax and verify all DNS-resolved IPs are strictly public."""
    cleaned = assert_safe_url_syntax(url)
    parsed = urlparse(cleaned)
    host = (parsed.hostname or "").strip().lower().rstrip(".")
    port = parsed.port or (443 if parsed.scheme == "https" else 80)

    try:
        ipaddress.ip_address(host)
        return cleaned
    except ValueError:
        pass

    try:
        infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except socket.gaierror as exc:
        if require_dns:
            raise SSRFBlockedError(f"Résolution DNS impossible pour « {host} ».") from exc
        return cleaned

    if not infos and require_dns:
        raise SSRFBlockedError(f"Aucune adresse IP trouvée pour « {host} ».")

    for info in infos:
        ip_str = info[4][0]
        if not is_public_ip(ip_str):
            raise SSRFBlockedError("Redirection ou résolution DNS vers une adresse non publique interdite.")
    return cleaned


def _verify_response_peer_public(resp: requests.Response) -> None:
    """Defense against DNS rebinding: confirm connected socket peer IP is still public."""
    try:
        conn = getattr(resp.raw, "_connection", None)
        sock = getattr(conn, "sock", None) if conn is not None else None
        if sock is None:
            return
        peer = sock.getpeername()
        if peer and not is_public_ip(str(peer[0])):
            resp.close()
            raise SSRFBlockedError("Connexion établie vers une adresse IP non publique bloquée.")
    except SSRFBlockedError:
        raise
    except Exception:
        pass


def safe_http_get(
    url: str,
    *,
    headers: dict[str, str] | None = None,
    cookies: list[dict[str, Any]] | None = None,
    stream: bool = False,
    timeout: float = 10.0,
    max_redirects: int = _MAX_REDIRECTS,
) -> requests.Response:
    """Perform a GET request enforcing public-IP checks on the initial URL, redirects, and connected peer."""
    sess = requests.Session()
    sess.trust_env = False  # Ignore proxy/.netrc env overrides for SSRF & credential hygiene
    if cookies:
        for c in cookies:
            name = str(c.get("name") or "").strip()
            value = str(c.get("value") or "")
            domain = str(c.get("domain") or "").strip()
            path = str(c.get("path") or "/")
            if name and domain:
                sess.cookies.set(name, value, domain=domain, path=path)

    current_url = assert_public_http_url(url, require_dns=True)
    for _ in range(max_redirects + 1):
        resp = sess.get(
            current_url,
            headers=headers or {},
            allow_redirects=False,
            stream=stream,
            timeout=timeout,
        )
        _verify_response_peer_public(resp)
        if resp.is_redirect or resp.status_code in (301, 302, 303, 307, 308):
            location = resp.headers.get("Location")
            resp.close()
            if not location:
                raise SSRFBlockedError("Redirection HTTP invalide (en-tête Location manquant).")
            next_url = urljoin(current_url, location.strip())
            current_url = assert_public_http_url(next_url, require_dns=True)
            continue
        return resp
    raise SSRFBlockedError("Trop de redirections HTTP.")


def install_ytdlp_ssrf_guard(ydl: Any) -> None:
    """Wrap yt-dlp's internal urlopen() so redirects and HLS/DASH segment requests respect SSRF blocks."""
    orig_urlopen = getattr(ydl, "urlopen", None)
    if not callable(orig_urlopen):
        return

    def guarded_urlopen(req: Any):
        target = req if isinstance(req, str) else getattr(req, "url", None)
        if target:
            assert_public_http_url(str(target), require_dns=True)
        resp = orig_urlopen(req)
        final_url = getattr(resp, "url", None)
        if final_url:
            try:
                assert_public_http_url(str(final_url), require_dns=True)
            except SSRFBlockedError:
                try:
                    resp.close()
                except Exception:
                    pass
                raise
        return resp

    ydl.urlopen = guarded_urlopen

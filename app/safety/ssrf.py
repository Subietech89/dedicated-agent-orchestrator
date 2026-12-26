"""URL validation and SSRF protection helpers with explicit LAN callback opt-in."""

from __future__ import annotations

import ipaddress
import socket
from urllib.parse import urlparse


class UnsafeURLError(ValueError):
    """Raised when a URL fails validation or SSRF policy checks."""


def validate_http_url(url: str, *, allow_private: bool = True) -> str:
    """Validate that url is a well-formed http/https URL without embedded credentials."""
    if not url or not isinstance(url, str):
        raise UnsafeURLError("URL must be a non-empty string")
    cleaned = url.strip()
    parsed = urlparse(cleaned)
    if parsed.scheme not in ("http", "https"):
        raise UnsafeURLError(f"Unsupported URL scheme: {parsed.scheme!r} (allowed: http, https)")
    if not parsed.hostname:
        raise UnsafeURLError("URL must include a hostname")
    if parsed.username or parsed.password:
        raise UnsafeURLError("URL must not embed credentials; use a credential reference instead")

    if not allow_private:
        _reject_private_host(parsed.hostname, allow_rfc1918=False)
    return cleaned.rstrip("/")


def validate_callback_url(
    url: str,
    allowlist: list[str],
    *,
    allow_private: bool = False,
) -> str:
    """Validate a callback destination against SSRF rules and an explicit allowlist.

    Cloud metadata / link-local (169.254.0.0/16) and loopback remain blocked even when
    allow_private=True; setting allow_private=True permits RFC1918 LAN targets ONLY if
    the host explicitly matches allowlist.
    """
    cleaned = validate_http_url(url, allow_private=True)
    parsed = urlparse(cleaned)
    host = (parsed.hostname or "").lower()

    if not allowlist:
        raise UnsafeURLError("Callback destination rejected: callback allowlist is empty")

    allowed = False
    for entry in allowlist:
        norm = entry.strip().lower()
        if not norm:
            continue
        if norm.startswith("*."):
            suffix = norm[1:]
            if host.endswith(suffix) and len(host) > len(suffix):
                allowed = True
                break
        elif host == norm:
            allowed = True
            break

    if not allowed:
        raise UnsafeURLError(f"Callback destination host {host!r} is not in allowlist")

    _reject_private_host(host, allow_rfc1918=allow_private)
    return cleaned


def _reject_private_host(hostname: str, *, allow_rfc1918: bool = False) -> None:
    lowered = hostname.lower()
    if lowered in ("localhost", "localhost.localdomain"):
        raise UnsafeURLError(f"Callback host {hostname!r} is blocked (loopback)")
    if not allow_rfc1918 and lowered.endswith(".local"):
        raise UnsafeURLError(f"Callback host {hostname!r} is blocked (local domain)")
    try:
        ip = ipaddress.ip_address(lowered)
        if _is_disallowed_ip(ip, allow_rfc1918=allow_rfc1918):
            raise UnsafeURLError(f"Callback IP {ip} is blocked")
        return
    except ValueError:
        pass

    try:
        infos = socket.getaddrinfo(hostname, None, type=socket.SOCK_STREAM)
    except socket.gaierror:
        return
    for info in infos:
        addr = info[4][0]
        try:
            ip = ipaddress.ip_address(addr)
        except ValueError:
            continue
        if _is_disallowed_ip(ip, allow_rfc1918=allow_rfc1918):
            raise UnsafeURLError(
                f"Callback host {hostname!r} resolves to disallowed IP {ip}"
            )


def _is_disallowed_ip(
    ip: ipaddress.IPv4Address | ipaddress.IPv6Address,
    *,
    allow_rfc1918: bool = False,
) -> bool:
    if ip.is_loopback or ip.is_link_local or ip.is_multicast or ip.is_reserved or ip.is_unspecified:
        return True
    if ip.is_private and not allow_rfc1918:
        return True
    return False

"""URL validation and SSRF protection helpers."""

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
        _reject_private_host(parsed.hostname)
    return cleaned.rstrip("/")


def validate_callback_url(url: str, allowlist: list[str]) -> str:
    """Validate a callback destination against SSRF rules and an explicit allowlist."""
    cleaned = validate_http_url(url, allow_private=False)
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
    return cleaned


def _reject_private_host(hostname: str) -> None:
    lowered = hostname.lower()
    if lowered in ("localhost", "localhost.localdomain") or lowered.endswith(".local"):
        raise UnsafeURLError(f"Callback host {hostname!r} is blocked (loopback/local)")
    try:
        ip = ipaddress.ip_address(lowered)
        if _is_disallowed_ip(ip):
            raise UnsafeURLError(f"Callback IP {ip} is blocked (non-public range)")
        return
    except ValueError:
        pass

    try:
        infos = socket.getaddrinfo(hostname, None, type=socket.SOCK_STREAM)
    except socket.gaierror:
        # Unresolvable at validation time is allowed if caller explicitly allowlists it later;
        # network call will still fail safely.
        return
    for info in infos:
        addr = info[4][0]
        try:
            ip = ipaddress.ip_address(addr)
        except ValueError:
            continue
        if _is_disallowed_ip(ip):
            raise UnsafeURLError(
                f"Callback host {hostname!r} resolves to disallowed IP {ip}"
            )


def _is_disallowed_ip(ip: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    return bool(
        ip.is_private
        or ip.is_loopback
        or ip.is_link_local
        or ip.is_multicast
        or ip.is_reserved
        or ip.is_unspecified
    )

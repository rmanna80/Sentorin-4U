"""Outbound HTTP for map data, weather and Muster: one place for TLS, identification and error wording."""

from __future__ import annotations

import logging
import ssl

import httpx

from . import __version__

log = logging.getLogger("detail")

try:  # Use the operating system's certificate store (Windows, macOS), so antivirus or
    import truststore  # network HTTPS inspection that the browser trusts is trusted here too.

    VERIFY: ssl.SSLContext | bool = truststore.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
except Exception:  # truststore missing or unsupported: fall back to certifi's bundle
    VERIFY = True


def client(timeout: float = 30, **kw) -> httpx.Client:
    return httpx.Client(verify=VERIFY, timeout=timeout, **kw)


def user_agent(contact: str | None) -> str:
    who = f"; {contact}" if contact and not contact.endswith("@example.com") else ""
    return f"SentorinDetail/{__version__} (+https://github.com/rmanna80/Sentorin-4U{who})"


def reason(exc: Exception) -> str:
    """A short, plain cause for a failed request."""
    if isinstance(exc, httpx.HTTPStatusError):
        code = exc.response.status_code
        hint = {403: " (the service refused this server)", 429: " (too many requests; wait a minute)",
                504: " (the service is busy)"}.get(code, "")
        return f"HTTP {code}{hint}"
    text = str(exc)
    if "CERTIFICATE_VERIFY_FAILED" in text or "certificate verify failed" in text:
        return "certificate check failed (antivirus or network HTTPS scanning?)"
    if isinstance(exc, httpx.TimeoutException):
        return "timed out"
    if isinstance(exc, httpx.ProxyError):
        return f"proxy refused it ({text[:80]})"
    if isinstance(exc, httpx.ConnectError):
        return f"could not connect ({text[:80]})"
    return f"{exc.__class__.__name__}: {text[:100]}"

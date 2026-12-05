"""Публичный origin интеграций из настроек сервера, без доверия к Host запроса."""
from __future__ import annotations

import ipaddress
import os
import re
from urllib.parse import urlsplit


def normalize_origin(value: str) -> str | None:
    try:
        if not isinstance(value, str) or any(ord(c) <= 32 for c in value):
            return None
        u = urlsplit(value)
        if u.scheme not in ("https", "http") or not u.hostname or u.username is not None or u.password is not None:
            return None
        if u.path not in ("", "/") or u.query or u.fragment:
            return None
        host = u.hostname.lower()
        try:
            address = ipaddress.ip_address(host)
            host = f"[{address}]" if address.version == 6 else str(address)
        except ValueError:
            if len(host) > 253 or not all(re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", label)
                                          for label in host.split('.')):
                return None
        return f"{u.scheme}://{host}:{u.port or (443 if u.scheme == 'https' else 80)}"
    except ValueError:
        return None


def configured_origin():
    # Server configuration only: never request Host/X-Forwarded-*.
    # A configured but invalid higher-priority URL fails closed.
    from config import MINI_APP_URL, PUBLIC_BASE_URL
    if PUBLIC_BASE_URL:
        return str(PUBLIC_BASE_URL).rstrip('/') if normalize_origin(PUBLIC_BASE_URL) else ''
    if MINI_APP_URL:
        try:
            u = urlsplit(MINI_APP_URL)
            base = f"{u.scheme}://{u.netloc}"
            if not normalize_origin(base) or any(ord(c) <= 32 for c in MINI_APP_URL) or u.query or u.fragment:
                return ''
            return base
        except ValueError:
            return ''
    domain = os.getenv('RAILWAY_PUBLIC_DOMAIN', '')
    if domain:
        # Railway provides a hostname, not a URL, path, credentials or port.
        if not re.fullmatch(r"[A-Za-z0-9.-]{1,253}", domain):
            return ''
        base = 'https://' + domain
        return base if normalize_origin(base) else ''
    return ''



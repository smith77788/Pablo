"""Воркер удаляет только старые кэши оболочки и сам кэширует лишь неизменяемые файлы."""
import re
from pathlib import Path

SW = Path(__file__).resolve().parents[1] / "mini_app" / "sw.js"


def test_sw_retires_versioned_shell_without_app_cache_access():
    src = SW.read_text(encoding="utf-8")
    assert r"/^infragram-shell-v[0-9]+$/" in src
    assert "LEGACY_SHELL_CACHE.test(key)" in src and "caches.delete" in src
    # Открывается только кэш неизменяемых файлов, общий caches.match не нужен.
    assert set(re.findall(r"caches\.open\(([^)]*)\)", src)) == {"ASSETS"}
    assert "caches.match(" not in src
    assert "req.method !== 'GET'" in src and "url.pathname !== ROOT.pathname" in src

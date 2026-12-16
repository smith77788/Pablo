"""Service worker: свежая оболочка, API мимо кэша.

Сети-первым SW уже отдаёт новое; кэш — офлайн-запас. Но имя кэша обязано
меняться при правках оболочки (index / screens): иначе activate не вычищает
старый vN, и PWA-клиент висит на устаревшем `infragram-shell-*`.
"""
from __future__ import annotations

import re
from pathlib import Path

SW = Path(__file__).resolve().parents[1] / "mini_app" / "sw.js"


def test_sw_cache_name_is_versioned_and_api_stays_live():
    src = SW.read_text(encoding="utf-8")
    m = re.search(r"const CACHE = '([^']+)'", src)
    assert m, "SW не объявляет имя кэша"
    name = m.group(1)
    assert re.fullmatch(r"infragram-shell-v\d+", name), name
    # API никогда не кэшируем — только оболочка.
    assert "/api/" in src and "req.method !== 'GET'" in src
    assert "caches.delete" in src  # старые имена вычищаются на activate

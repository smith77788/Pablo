"""Общая проверка «браузер для DOM-тестов на месте».

Playwright-пакет и Chromium — разные вещи: шаг CI ставит оба, но
`continue-on-error` может оставить только CHROME_BIN (или ни одного).
Тест, который проверяет лишь CHROME_BIN, шёл в node и падал на
ERR_MODULE_NOT_FOUND вместо skip.
"""
from __future__ import annotations

import os
import shutil
from pathlib import Path

_PLAYWRIGHT_CANDIDATES = (
    "",
    "/opt/node22/lib/node_modules/playwright/index.mjs",
    "/opt/node22/lib/node_modules/playwright/index.js",
    "/usr/lib/node_modules/playwright/index.mjs",
)
_CHROME_CANDIDATES = (
    "",
    "/opt/pw-browsers/chromium-1194/chrome-linux/chrome",
    "/opt/pw-browsers/chromium/chrome-linux/chrome",
    "/usr/bin/chromium",
    "/usr/bin/chromium-browser",
    "/usr/bin/google-chrome",
)


def browser_missing_reason() -> str | None:
    """None — браузер готов; иначе причина skip."""
    if not shutil.which("node"):
        return "нет node"
    chrome = os.getenv("CHROME_BIN") or next(
        (p for p in _CHROME_CANDIDATES if p and Path(p).exists()), "")
    if not chrome or not Path(chrome).exists():
        return "нет Chromium (задайте CHROME_BIN)"
    pw = os.getenv("PLAYWRIGHT_JS") or next(
        (p for p in _PLAYWRIGHT_CANDIDATES if p and Path(p).exists()), "")
    if not pw or not Path(pw).exists():
        return "нет Playwright (задайте PLAYWRIGHT_JS)"
    return None

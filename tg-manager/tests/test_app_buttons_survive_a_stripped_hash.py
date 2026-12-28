"""Кнопки бота открывают нужный раздел, даже если Telegram стёр «#раздел».

Жалоба владельца 23.12: разделы из меню (и из карточек в строке сообщения)
открывали главную. Мини-апп читает раздел из «#раздела» в адресе, а часть
клиентов Telegram этот хвост стирает или подменяет своим (#tgWebAppData=…).
Теперь кнопки бота несут маршрут и в параметре ?open=, а мини-апп берёт его,
когда «#раздела» нет.
"""
from __future__ import annotations

import pathlib
import re

from services import sections_menu
from services.app_links import app_route

ROOT = pathlib.Path(__file__).resolve().parents[1]


def test_the_route_goes_into_the_query_and_the_hash():
    assert app_route("https://x.example/miniapp/", "section:sales") == \
        "https://x.example/miniapp/?open=section:sales#section:sales"
    assert app_route("https://x.example/miniapp/?m=1", "obj:crm.today") == \
        "https://x.example/miniapp/?m=1&open=obj:crm.today#obj:crm.today"
    assert app_route("https://x.example/miniapp/", "") == "https://x.example/miniapp/"


def test_every_section_button_carries_the_query_route():
    rows = sections_menu.rows("https://x.example/miniapp/")
    urls = [b["url"] for row in rows for b in row]
    assert urls and all("?open=" in u for u in urls)
    assert any(u.endswith("#operation") and "?open=operation" in u for u in urls)


def test_no_bot_button_builds_a_hash_only_route():
    bad = []
    for p in [*ROOT.joinpath("bot").rglob("*.py"), *ROOT.joinpath("services").rglob("*.py")]:
        src = p.read_text(encoding="utf-8")
        if re.search(r'WebAppInfo\(url=f"\{[^}]+\}#', src):
            bad.append(str(p.relative_to(ROOT)))
    assert not bad, bad


def test_the_mini_app_reads_the_query_route_when_the_hash_is_gone():
    html = (ROOT / "mini_app" / "index.html").read_text(encoding="utf-8")
    boot = html[html.index("tg.initDataUnsafe?.start_param"):]
    boot = boot[:boot.index("runPulseAction({kind: _screen")]
    assert "_qs.get('open')" in boot
    # Порядок: start_param, затем «#раздел», и только потом ?open=.
    assert boot.index("location.hash") < boot.index("_qs.get('open')")

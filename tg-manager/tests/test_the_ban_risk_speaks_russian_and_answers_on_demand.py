"""Риск бана говорил владельцу по-английски и только когда уже поздно.

ПЕРВЫЙ РАЗРЫВ — ЯЗЫК. `behavioral_engine.predict_ban_risk` отдаёт причины
списком строк, и `account_monitor.ban_risk_check` вставляет их владельцу В
СООБЩЕНИЕ целиком («Причины: …»). Строки были английские: «High failure
rate: 45%», «Flood events: 3», «Account status: cooldown», «Low trust score:
0.21», а подпись балла — «Risk score». Владелец английского не знает: он
получал тревогу о бане и не мог прочитать, почему. При сбое подсчёта в
причины уходил текст исключения — тоже по-английски и из потрохов.

ВТОРОЙ РАЗРЫВ — ВРЕМЯ. Балл существовал, но спросить его было негде:
тревога приходит только при «критично». То есть узнать, что аккаунт на
грани, можно было ровно в тот момент, когда он уже за ней.

ЧТО СТАЛО. Причины и подписи по-русски; `GET
/api/miniapp/account/{id}/ban_risk` и карточка «⚠️ Риск бана за сутки» в
карточке аккаунта — балл, уровень и причины по запросу.

ПОЧЕМУ ВЛАДЕНИЕ ПРОВЕРЯЕТСЯ ДО ДВИЖКА. `predict_ban_risk(pool, account_id)`
берёт аккаунт по одному id, без владельца. Дверь обязана отсечь чужой
аккаунт сама, иначе по чужому id вернётся чужая активность.

ПОЧЕМУ «failed» ОТДЕЛЬНО. При сбое движок отдаёт risk_score 0 с уровнем
«unknown». Ноль на этой шкале читается как «всё спокойно».
"""
from __future__ import annotations

import os
import pathlib
import re
import shutil
import subprocess

import pytest

ROOT = pathlib.Path(__file__).resolve().parents[1]

import sys  # noqa: E402

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from miniapp_source import api_routes  # noqa: E402

ENGINE = (ROOT / "services" / "behavioral_engine.py").read_text(encoding="utf-8")
MONITOR = (ROOT / "services" / "account_monitor.py").read_text(encoding="utf-8")
API = (ROOT / "services" / "mini_app_accounts.py").read_text(encoding="utf-8")
SCREEN = (ROOT / "mini_app" / "screens" / "accounts_list.js").read_text(encoding="utf-8")


def _predict_src() -> str:
    body = ENGINE[ENGINE.index("async def predict_ban_risk("):]
    return body[:body.index("\nasync def predict_campaign_success(")]


def test_every_reason_the_owner_reads_is_russian():
    src = _predict_src()
    appends = re.findall(r"reasons\.append\((.*?)\)\n", src, re.S)
    assert appends, "не нашли, где собираются причины — мерку править, не код"
    for a in appends:
        # Проза — это литерал с пробелом: имена полей и ключи словарей
        # (`acc_status`) пробелов не содержат и владельцу не показываются.
        # Латиница в прозе = английская строка в переписке владельца.
        for t in re.findall(r'"([^"]*)"', a):
            if " " not in t:
                continue
            # Подстановки f-строки ({fail_rate:.0%}) владелец не видит: он
            # видит их значение. Мерим только буквы ПРОЗЫ.
            t = re.sub(r"\{[^}]*\}", "", t)
            assert not re.findall(r"[A-Za-z]", t), (
                f"причина «{t}» содержит латиницу — она уходит владельцу в "
                "сообщение целиком, а он английского не знает"
            )


def test_a_failed_prediction_does_not_leak_the_exception_text():
    src = _predict_src()
    assert "str(e)" not in src.split('"reasons"')[-1][:200], (
        "текст исключения уходит владельцу в причины"
    )
    assert "оценка не посчиталась" in src


def test_the_alert_labels_the_score_in_russian():
    assert "Балл риска" in MONITOR, "подпись балла в тревоге осталась английской"
    assert "Risk score" not in MONITOR


def test_the_account_statuses_have_russian_names():
    assert "_ACC_STATUS_RU" in ENGINE, (
        "статус аккаунта подставлялся в причину сырым ключом"
    )
    for key in ("cooldown", "spamblock", "banned"):
        assert f'"{key}"' in ENGINE[ENGINE.index("_ACC_STATUS_RU"):][:600], (
            f"у статуса «{key}» нет русской подписи"
        )


def test_the_door_exists_and_checks_ownership_before_the_engine():
    assert "/api/miniapp/account/{acc_id}/ban_risk" in api_routes(), (
        "нет двери к риску бана — спросить его по своей воле негде"
    )
    body = API[API.index("async def account_ban_risk("):]
    body = body[:body.index("\n    app.router.add_get")]
    # Докстринг объясняет, зачем нужна проверка, и сам называет движок:
    # мерку порядка строим по КОДУ, а не по объяснению.
    body = body[body.index('"""', body.index('"""') + 3) + 3:]
    own = body.index("owner_id=$2")
    engine = body.index("predict_ban_risk")
    assert own < engine, (
        "владение проверяется ПОСЛЕ движка — по чужому id вернётся чужая "
        "активность"
    )
    assert "404" in body, "чужой аккаунт не отвергается как «не найден»"


def test_the_reasons_are_not_cut_on_the_way_out():
    body = API[API.index("async def account_ban_risk("):]
    body = body[:body.index("\n    app.router.add_get")]
    line = next(ln for ln in body.splitlines() if '"reasons"' in ln)
    assert "[:" not in line, "причины обрезаны — это обещание «больше ничего нет»"


def test_a_failed_score_is_not_shown_as_calm():
    body = API[API.index("async def account_ban_risk("):]
    body = body[:body.index("\n    app.router.add_get")]
    assert '"failed"' in body
    assert "d.failed" in SCREEN, "экран показал бы ноль баллов как спокойствие"


def test_the_card_loads_with_the_account():
    head = SCREEN.split("async function openAccount(", 1)[1].split("\nasync function ", 1)[0]
    assert "loadAccBanRisk(id, active, session)" in head, (
        "риск бана не грузится в карточке аккаунта"
    )
    assert 'id="acdBanRisk"' in SCREEN, "карточке риска негде показаться"

def test_account_risk_and_editing_in_the_mobile_lazy_build():
    if not shutil.which("node") or not os.getenv("CHROME_BIN"):
        pytest.skip("нужен локальный Chromium")
    result = subprocess.run(
        ["node", "deploy/scripts/check_account_editor_route_dom.mjs"],
        cwd=ROOT,
        env={**os.environ, "PYTHON": sys.executable},
        capture_output=True, text=True, timeout=100, check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr

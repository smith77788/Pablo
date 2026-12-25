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

ROOT = pathlib.Path(__file__).resolve().parents[1]

import sys  # noqa: E402

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from miniapp_source import api_routes  # noqa: E402

ENGINE = (ROOT / "services" / "behavioral_engine.py").read_text(encoding="utf-8")
MONITOR = (ROOT / "services" / "account_monitor.py").read_text(encoding="utf-8")
API = (ROOT / "services" / "mini_app_accounts.py").read_text(encoding="utf-8")
SCREEN = (ROOT / "mini_app" / "screens" / "accounts_list.js").read_text(encoding="utf-8")


def _js_body(src: str, name: str) -> str:
    """Тело JS-функции по настоящим фигурным скобкам, а не по окну длины."""
    i = src.index("function " + name + "(")
    start = src.index("{", i)
    depth = 0
    for j in range(start, len(src)):
        if src[j] == "{":
            depth += 1
        elif src[j] == "}":
            depth -= 1
            if depth == 0:
                return src[start:j + 1]
    raise AssertionError("не закрыта функция " + name)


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
    """Подписи берутся из словаря продукта, а не из своего списка.

    Раньше у модуля был собственный `_ACC_STATUS_RU`, и один и тот же аккаунт
    читался на разных экранах разными словами (круг 31). Теперь сюда идут
    слова из `services/account_status`, а в модуле остаются только состояния,
    которых в словаре нет.
    """
    import re

    from services import account_status
    from services.behavioral_engine import _acc_status_ru

    assert "_acc_status_ru(" in ENGINE, (
        "статус аккаунта подставлялся в причину сырым ключом"
    )
    for key in ("cooldown", "spamblock", "banned"):
        label = _acc_status_ru(key)
        assert label and label != key, f"у статуса «{key}» нет русской подписи"
        assert re.search(r"[а-яё]", label, re.I), (
            f"подпись статуса «{key}» не по-русски: {label}")
    # Слова словаря обязаны доходить без подмены — иначе разнобой вернётся.
    assert _acc_status_ru("banned") == account_status.ru_label("banned")


def test_the_door_uses_the_owned_snapshot():
    assert "/api/miniapp/account/{acc_id}/ban_risk" in api_routes()
    body = API[API.index("async def account_ban_risk("):].split("\n    app.router.add_get", 1)[0]
    assert "predict_owned_ban_risk(pool, acc_id, uid)" in body
    assert "if pred is None:" in body and "404" in body
    query = ENGINE.split("async def predict_owned_ban_risk(", 1)[1].split(
        "\nasync def predict_campaign_success(", 1
    )[0]
    assert query.count("await pool.fetchrow(") == 1
    assert "a.owner_id=$2" in query and "j.owner_id=a.owner_id" in query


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


def test_the_card_loads_risk_once_after_the_exact_account_response():
    card = SCREEN.split("async function openAccount(", 1)[1].split("async function loadAccBanRisk(", 1)[0]
    assert card.count("loadAccBanRisk(") == 1
    slot = "const cardDepth = STACK.length"
    retained = "const retained = () =>"
    request = "loadAccBanRisk(id, retained, session)"
    assert card.index("push('s-accdetail')") < card.index(slot) < card.index("await api(")
    assert card.index("d?.account?.id !== id") < card.index('id="acdBanRisk"') < card.index(
        retained
    ) < card.index(request)
    scope = card.split(retained, 1)[1].split(request, 1)[0]
    assert "seq === _accCardSequence" in scope
    assert "STACK[cardDepth-1] === 's-accdetail'" in scope
    assert "authority()" in scope
    authority = card.split("const authority = () =>", 1)[1].split("const active = () =>", 1)[0]
    for predicate in ("!!session.token", "!!session.proof", "session.proof === _deviceProof",
                      "session === _editorAuth()"):
        assert predicate in authority
    loader = SCREEN.split("async function loadAccBanRisk(", 1)[1].split("function openAccountSessions(", 1)[0]
    assert "editorActive:()=>el.isConnected && isCurrent()" in loader

"""Ответ клиенту из мини-аппа проходит ту же сверку, что и ответ из бота.

НАХОДКА. Релей бота сверял ответ менеджера ДО отправки
(services/crm_presend): «есть 5 шт.» при остатке 2, просроченное обещание
этому же клиенту, скидка выше потолка. В мини-аппе ответ уходил БЕЗ
проверки: один и тот же текст проверялся или нет в зависимости от того,
откуда владелец его отправил.

КАК ИСПРАВЛЕНО. Проверка стоит на СЕРВЕРЕ, в самой ручке ответа: экран не
может её обойти, а будущий второй вызывающий получит её даром. Замечания не
держат ответ — владелец подтверждает отправку (`confirm: true`) и шлёт.

Код ответа — 428, а не 409: у этой же ручки 409 значит «человек
заблокировал бота», и экран обязан отличать «спросить владельца» от
«отправить нельзя».

Замыслы 2 и 8 docs/INTENT.md.
"""
from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
API = (ROOT / "services" / "mini_app_crm.py").read_text("utf-8")
JS = (ROOT / "mini_app" / "screens" / "crm_inbox.js").read_text("utf-8")
RELAY = (ROOT / "bot" / "handlers" / "relay.py").read_text("utf-8")


def _api_fn(name: str) -> str:
    i = API.index(f"async def {name}(")
    head = API[:i].rsplit("\n", 1)[-1]
    base = len(head) - len(head.lstrip())
    out = []
    started = False
    for ln in API[i - len(head):].splitlines():
        if not started:
            out.append(ln)
            if ln.rstrip().endswith(":"):
                started = True
            continue
        if ln.strip() and (len(ln) - len(ln.lstrip())) <= base:
            break
        out.append(ln)
    return "\n".join(out)


def test_ручка_ответа_сверяет_до_отправки() -> None:
    body = _api_fn("inbox_reply")
    assert "crm_presend as _presend" in body
    assert "_presend.check(pool, uid, pid, text)" in body


def test_проверка_стоит_перед_отправкой_а_не_после() -> None:
    body = _api_fn("inbox_reply")
    assert body.index("_presend.check") < body.index("send_message"), (
        "сверка после отправки бессмысленна: ответ уже у клиента")


def test_замечания_не_держат_ответ_а_спрашивают() -> None:
    body = _api_fn("inbox_reply")
    assert 'confirmed = bool((body or {}).get("confirm"))' in body
    assert "status=428" in body
    assert "Ответ клиенту ещё не ушёл" in body


def test_код_отличается_от_отказа_отправки() -> None:
    body = _api_fn("inbox_reply")
    assert "человек мог заблокировать бота" in body and "409" in body
    assert body.count("status=428") == 1


def test_экран_спрашивает_владельца_и_шлёт_повторно() -> None:
    assert "first.status !== 428" in JS
    assert "Отправить всё равно?" in JS
    assert "confirm: true" in JS


def test_отказ_владельца_ничего_не_отправляет() -> None:
    i = JS.index("Отправить всё равно?")
    tail = JS[i:i + 220]
    assert "Ответ не отправлен" in tail
    assert "return;" in tail


def test_правило_сверки_одно_на_бота_и_на_приложение() -> None:
    """В боте и в приложении зовётся одна и та же функция."""
    assert "crm_presend.check(pool, message.from_user.id" in RELAY
    assert "_presend.check(pool, uid, pid, text)" in API


def test_сверка_не_зовётся_второй_раз_после_подтверждения() -> None:
    body = _api_fn("inbox_reply")
    assert body.count("_presend.check") == 1
    assert "if not confirmed:" in body

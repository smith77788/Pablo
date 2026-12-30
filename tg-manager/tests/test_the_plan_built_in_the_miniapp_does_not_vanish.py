"""План, собранный в мини-аппе, не исчезает вместе с окном.

`/api/miniapp/intent/plan` собирал план и ничего не записывал: окно закрыли —
и описание, разбор и шаги пропали. Тот же движок в боте пишет цель в `intents`
и показывает «Историю целей» (`cb_intent_history`), поэтому истории у
мини-аппа не было не потому, что она не нужна (docs/INTENT.md, замыслы 3 и 8).
"""
from __future__ import annotations

from pathlib import Path

from tests.miniapp_source import api_function, api_routes

ROOT = Path(__file__).resolve().parents[1]
JS = (ROOT / "mini_app" / "screens" / "growth_plan.js").read_text("utf-8")


def _js_fn(name: str) -> str:
    """Тело функции по балансу скобок: окно фиксированной длины — молча
    отключаемый предохранитель (tests/test_no_silently_disabled_guards.py)."""
    i = JS.index(name)
    start = JS.index("{", i)
    depth = 0
    for j in range(start, len(JS)):
        if JS[j] == "{":
            depth += 1
        elif JS[j] == "}":
            depth -= 1
            if depth == 0:
                return JS[i:j + 1]
    raise AssertionError(f"не нашёл конец функции {name}")


def test_двери_истории_и_карточки_заведены() -> None:
    assert "/api/miniapp/intent/history" in api_routes()
    assert "/api/miniapp/intent/{iid}" in api_routes()


def test_план_записывается_в_историю() -> None:
    body = api_function("intent_plan")
    assert "db.create_intent(" in body, "план по-прежнему никуда не пишется"
    assert '"saved"' in body and '"intent_id"' in body


def test_сбой_записи_не_отнимает_план_но_и_не_врёт() -> None:
    body = api_function("intent_plan")
    tail = body[body.index("db.create_intent("):]
    assert "except Exception" in tail, "сбой записи уронил бы готовый план"
    assert "saved_id is not None" in body, "saved обязан считаться по факту записи"


def test_чужая_цель_не_открывается() -> None:
    body = api_function("intent_detail")
    # get_intent сверяет owner_id в самом запросе; ручка обязана его передать.
    assert "db.get_intent(pool, iid, uid)" in body
    assert '_err("Цель не найдена", 404)' in body


def test_в_карточке_нет_внутренних_идентификаторов_аккаунтов() -> None:
    body = api_function("intent_detail")
    assert 'k != "account_ids"' in body, "список аккаунтов уходит за дверь"


def test_история_показывается_при_открытии_экрана() -> None:
    assert "loadIntentHistory();" in _js_fn("async function gpLoad()")


def test_сбой_чтения_истории_не_выдают_за_пустоту() -> None:
    fn = _js_fn("async function loadIntentHistory()")
    catch = fn[fn.index("} catch"):]
    assert "Не удалось прочитать" in catch
    assert "Повторить" in catch
    assert "Пока пусто" not in catch, "сбой подписан как «целей не было»"


def test_экран_не_обещает_историю_когда_запись_не_прошла() -> None:
    fn = _js_fn("async function buildIntentPlan()")
    assert "d.saved" in fn
    assert "В историю записать не удалось" in fn


def test_в_карточке_цели_нет_вчерашнего_запаса_ресурсов() -> None:
    """Запас был верен на момент сборки: показать его сейчас — выдать старое
    число за сегодняшнее."""
    fn = _js_fn("async function openIntentDetail(")
    assert "accounts_available" not in fn

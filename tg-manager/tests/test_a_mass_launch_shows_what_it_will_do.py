"""Массовый запуск показывает, что будет сделано, и спрашивает — до постановки.

Замысел (docs/INTENT.md), пункт 8: функция не готова без предпросмотра и
подтверждения. Компас замысла (deploy/scripts/intent_compass.py) 28.12.2026
нашёл операции, которые меняли флот одним нажатием: проверка номеров,
раскладка контактов по книгам всего флота, кросспостинг, оживление ноды
флотом и другие. Их починили одним механизмом: мини-апп шлёт тот же запрос
запуска с ?preview=1, обработчик проходит свой путь до operation_bus.submit,
и submit вместо постановки отдаёт, что встало бы (services/op_preview.py).

Что сторожит этот файл.

1. Храповик. Каждая операция, которую запускает человек из мини-аппа, имеет
   и подтверждение, и предпросмотр — кроме списка ниже, который только
   сокращается. Новая операция без них не проходит проверки; починенная —
   требует вычеркнуть себя из списка.
2. Предпросмотр не делает работы. Маршрут из op_preview.PREVIEW_ROUTES дошёл
   до постановки, ничего не записав по дороге: в обработчике до submit нет
   INSERT/UPDATE/DELETE. Иначе «предпросмотр» сделал бы часть запуска.
3. Каждый вызов launchWithPreview в мини-аппе идёт на маршрут из списка:
   маршрут вне списка на ?preview=1 отказывает — кнопка была бы мёртвой.
4. submit в режиме предпросмотра не трогает базу и отдаёт описание.
"""
from __future__ import annotations

import asyncio
import importlib.util
import pathlib
import re
import sys

import pytest

ROOT = pathlib.Path(__file__).resolve().parents[1]
_PATH = ROOT / "deploy" / "scripts" / "intent_compass.py"
_spec = importlib.util.spec_from_file_location("intent_compass_t", _PATH)
ic = importlib.util.module_from_spec(_spec)
sys.modules["intent_compass_t"] = ic
_spec.loader.exec_module(ic)

# Запускаются без подтверждения или без предпросмотра на 28.12.2026. Только
# сокращается. Почти все — проверки и сканы, которые лишь читают; у фермы и
# у сообщества свой разбор плана, которого компас по коду не узнаёт.
KNOWN_WITHOUT_CONFIRM = frozenset({
    "ad_intel_scan", "check_bot_geoban", "check_owned_restrictions", "compliance_scan",
    "farm_create", "find_contact", "instagram_sync", "parse_audience", "profile_setter",
})
KNOWN_WITHOUT_PREVIEW = frozenset({
    "ad_intel_scan", "check_bot_geoban", "check_owned_restrictions", "community_core",
    "instagram_sync", "niche_scan", "scheduled_fill",
})


@pytest.fixture(scope="module")
def rows():
    return ic.compass(ROOT)


def _user_ops(rows):
    return [r for r in rows if r["kind"] == "user"]


def test_no_new_launch_goes_without_a_confirmation(rows):
    missing = {r["op"] for r in _user_ops(rows) if not r["confirm"]}
    new = sorted(missing - KNOWN_WITHOUT_CONFIRM)
    assert not new, (
        "Эти операции запускаются из мини-аппа без подтверждения: " + ", ".join(new)
        + ". Оберните запуск в launchWithPreview(путь, запрос, вопрос) — он покажет, что "
        "будет сделано, и спросит (docs/INTENT.md, пункт 8).")
    fixed = sorted(KNOWN_WITHOUT_CONFIRM - missing)
    assert not fixed, "Подтверждение появилось — вычеркните из KNOWN_WITHOUT_CONFIRM: " + ", ".join(fixed)


def test_no_new_launch_goes_without_a_preview(rows):
    missing = {r["op"] for r in _user_ops(rows) if not r["preview"]}
    new = sorted(missing - KNOWN_WITHOUT_PREVIEW)
    assert not new, (
        "Эти операции запускаются из мини-аппа без предпросмотра: " + ", ".join(new)
        + ". Добавьте маршрут запуска в services/op_preview.PREVIEW_ROUTES (прочитав, что "
        "обработчик до постановки ничего не пишет) и зовите его через launchWithPreview.")
    fixed = sorted(KNOWN_WITHOUT_PREVIEW - missing)
    assert not fixed, "Предпросмотр появился — вычеркните из KNOWN_WITHOUT_PREVIEW: " + ", ".join(fixed)


def _preview_routes() -> list[str]:
    src = (ROOT / "services" / "op_preview.py").read_text(encoding="utf-8")
    block = src.split("PREVIEW_ROUTES", 1)[1].split("})", 1)[0]
    return re.findall(r'"(/api/miniapp/[^"]+)"', block)


def test_every_preview_route_is_a_real_launch_that_writes_nothing_before_the_queue():
    routes_snapshot = (ROOT / "tests" / "miniapp_routes_snapshot.txt").read_text(encoding="utf-8")
    funcs, routes, submits, _bot, callers = ic.scan_python(ROOT, frozenset(ic.op_registry(ROOT)))
    submitters = set().union(*submits.values())
    for path in _preview_routes():
        assert f"POST {path}" in routes_snapshot, f"{path}: такого POST-маршрута нет"
        handlers = {h for h in ic.handlers_of(path, routes)
                    if re.search(r"\bsubmit\(|_submit\(", funcs.get(h, {}).get("src", ""))
                    or h in submitters}
        assert handlers, f"{path}: обработчик не ставит операцию — предпросмотру нечего показать"
        for h in handlers:
            src = funcs[h]["src"]
            head = re.split(r"\b(?:operation_bus\.|_obus\.)?_?submit\(", src, maxsplit=1)[0]
            writes = re.findall(r"\b(INSERT\s+INTO|UPDATE\s+\w+\s+SET|DELETE\s+FROM)\b", head, re.I)
            assert not writes, (
                f"{path}: обработчик {h} пишет в базу ДО постановки ({writes}) — в предпросмотре "
                "эта запись случилась бы по-настоящему. Уберите маршрут из PREVIEW_ROUTES или "
                "перенесите запись после submit.")


def test_every_launch_with_preview_calls_a_route_that_supports_it():
    allowed = _preview_routes()
    pats = []
    for route in allowed:
        parts = [re.escape(x) for x in re.split(r"\{[^}]+\}", route)]
        pats.append(re.compile(r".{0,80}?".join(parts) + r"['\"`]"))
    js = "\n".join(p.read_text(encoding="utf-8") for p in sorted((ROOT / "mini_app").rglob("*.js")))
    js += (ROOT / "mini_app" / "index.html").read_text(encoding="utf-8")
    calls = re.findall(r"launchWithPreview\(\s*([^\n]{0,160})", js)
    calls = [c for c in calls if not c.startswith("path,")]   # само определение помощника
    assert calls, "launchWithPreview больше никто не зовёт"
    for call in calls:
        literal = call
        if "_cbPath(" in literal:
            literal = "/api/miniapp/cb/community/1" + literal.split("_cbPath(", 1)[1]
        assert any(p.search(literal) for p in pats), (
            "launchWithPreview зовёт маршрут вне op_preview.PREVIEW_ROUTES — сервер откажет "
            "в предпросмотре, и запуск станет невозможен: " + call[:120])


def test_submit_in_preview_mode_returns_the_plan_and_touches_nothing(monkeypatch):
    pytest.importorskip("aiohttp")
    pytest.importorskip("asyncpg")
    from services import op_preview, operation_bus

    class _NoDb:
        def __getattr__(self, name):
            raise AssertionError(f"предпросмотр полез в базу: pool.{name}")

    import types
    fake_immunity = types.SimpleNamespace(check_policy=lambda *a, **k: _none())

    async def _none():
        return None

    monkeypatch.setitem(sys.modules, "services.immunity_engine", fake_immunity)
    import services
    monkeypatch.setattr(services, "immunity_engine", fake_immunity, raising=False)

    async def run():
        token = op_preview._ACTIVE.set(True)
        try:
            await operation_bus.submit(_NoDb(), 7, "phone_check", {"phones": ["+1", "+2", "+3"]},
                                       total_items=3, label="Проверка 3 номеров")
        finally:
            op_preview._ACTIVE.reset(token)

    with pytest.raises(op_preview.OperationPreview) as got:
        asyncio.run(run())
    s = got.value.summary
    assert s["preview"] is True and s["op_type"] == "phone_check" and s["total_items"] == 3
    assert "Действие: Проверка 3 номеров" in s["lines"] and "Целей: 3" in s["lines"]


def test_the_preview_slips_past_handlers_that_catch_every_error():
    pytest.importorskip("aiohttp")
    from services import op_preview
    assert issubclass(op_preview.OperationPreview, BaseException)
    assert not issubclass(op_preview.OperationPreview, Exception), (
        "Обработчики ловят `except Exception` вокруг submit и превратили бы предпросмотр в ошибку")


class _Route:
    def __init__(self, canonical):
        self.resource = type("R", (), {"canonical": canonical})()


class _Req:
    def __init__(self, path, method="POST", preview=True):
        self.query = {"preview": "1"} if preview else {}
        self.method = method
        self.match_info = type("M", (), {"route": _Route(path)})()


def _mw():
    from services import op_preview
    return op_preview, op_preview.make_middleware(
        lambda data, status=200: ("json", status, data), lambda msg, status=400: ("err", status, msg))


def test_a_route_outside_the_list_refuses_preview_without_running_the_handler():
    pytest.importorskip("aiohttp")
    op_preview, mw = _mw()
    ran = []

    async def handler(_r):
        ran.append(1)
        return "launched"

    kind, status, _ = asyncio.run(mw(_Req("/api/miniapp/something/else"), handler))
    assert (kind, status) == ("err", 400) and not ran


def test_a_listed_route_answers_with_the_plan_instead_of_launching():
    pytest.importorskip("aiohttp")
    op_preview, mw = _mw()

    async def handler(_r):
        assert op_preview.active()
        try:
            raise op_preview.OperationPreview({"preview": True, "op_type": "phone_check"})
        except Exception:      # как у обработчиков вокруг submit
            return "swallowed"

    kind, status, data = asyncio.run(mw(_Req("/api/miniapp/phone_check"), handler))
    assert kind == "json" and data["op_type"] == "phone_check"
    assert not op_preview.active()


def test_without_preview_flag_the_launch_goes_as_before():
    pytest.importorskip("aiohttp")
    op_preview, mw = _mw()

    async def handler(_r):
        assert not op_preview.active()
        return "launched"

    assert asyncio.run(mw(_Req("/api/miniapp/phone_check", preview=False), handler)) == "launched"

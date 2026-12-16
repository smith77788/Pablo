"""Роли процесса и снятый потолок операций (находка аудита №2).

БЫЛО: бот, HTTP-API на 500+ маршрутов и ~49 фоновых циклов в ОДНОМ процессе
(`Procfile: web: python main.py`), а `_MAX_PARALLEL = 8` было зашито в код и
означало ёмкость ВСЕЙ платформы — все клиенты делили восемь слотов, и добавить
мощности было нечем.

СТАЛО: `ROLE=all|web|worker` разводит тот же образ по процессам, а потолок —
настройка воркера. Оба изменения СОВМЕСТИМЫ НАЗАД: без переменных окружения
поведение ровно прежнее, иначе включение ролей стало бы сюрпризом на деплое.
"""
from __future__ import annotations

import ast
import importlib
import os

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _src(rel: str) -> str:
    return open(os.path.join(ROOT, rel), encoding="utf-8").read()


def _func_src(rel: str, name: str) -> str:
    src = _src(rel)
    for node in ast.walk(ast.parse(src)):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == name:
            return "\n".join(src.split("\n")[node.lineno - 1:node.end_lineno])
    raise AssertionError(f"{name} не найдена в {rel}")


# ── потолок операций ──────────────────────────────────────────────────────────

def _reload_worker(**env):
    """Перечитать op_worker с заданным окружением (константы читаются на импорте)."""
    saved = {k: os.environ.get(k) for k in env}
    os.environ.update({k: str(v) for k, v in env.items()})
    try:
        from services import op_worker
        return importlib.reload(op_worker)
    finally:
        for k, v in saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v


def test_parallel_cap_defaults_to_previous_behaviour():
    ow = _reload_worker(OP_MAX_PARALLEL="", OP_MAX_PARALLEL_PER_OWNER="")
    assert ow._MAX_PARALLEL == 8, "дефолт изменился — деплой без настроек поведёт себя иначе"
    assert ow._MAX_PARALLEL_PER_OWNER == 3


def test_parallel_cap_is_configurable():
    ow = _reload_worker(OP_MAX_PARALLEL="32", OP_MAX_PARALLEL_PER_OWNER="8")
    assert ow._MAX_PARALLEL == 32, "потолок платформы всё ещё зашит в код"
    assert ow._MAX_PARALLEL_PER_OWNER == 8
    _reload_worker(OP_MAX_PARALLEL="", OP_MAX_PARALLEL_PER_OWNER="")   # вернуть дефолт


def test_parallel_cap_survives_garbage_and_extremes():
    """Опечатка в переменной не должна ни ронять старт, ни снимать все ограничения."""
    assert _reload_worker(OP_MAX_PARALLEL="не-число")._MAX_PARALLEL == 8
    assert _reload_worker(OP_MAX_PARALLEL="0")._MAX_PARALLEL == 1        # зажим снизу
    assert _reload_worker(OP_MAX_PARALLEL="999999")._MAX_PARALLEL == 256  # зажим сверху
    _reload_worker(OP_MAX_PARALLEL="")


# ── роли процесса ─────────────────────────────────────────────────────────────

def test_role_env_var_is_namespaced():
    """Имя переменной обязано быть с префиксом.

    Короткое «ROLE» — слишком общее: если оно уже задано в окружении под что-то
    другое, ВСЕ фоновые задачи молча выключаются, и продукт выглядит зависшим.
    Ровно эта ошибка была допущена и стоила аварии.
    """
    src = _src("main.py")
    assert 'os.getenv("ROLE")' not in src, (
        "вернулось общее имя ROLE — риск коллизии с чужой переменной окружения")


def test_role_default_is_all_and_unknown_falls_back():
    src = _src("main.py")
    assert '_ROLE = (os.getenv("INFRAGRAM_ROLE") or "all")' in src, "роль по умолчанию не 'all'"
    assert '_VALID_ROLES = ("all", "web", "worker")' in src
    # неизвестная роль не роняет процесс, а честно предупреждает и работает как all
    i = src.index("_VALID_ROLES")
    head = src[i:i + 600]
    assert "log.warning" in head and '_ROLE = "all"' in head


def test_web_role_starts_no_background_loops():
    """ROLE=web обязан пропускать фоновые сервисы — иначе разделение бессмысленно."""
    body = _func_src("main.py", "_resilient")
    assert '_ROLE == "web"' in body, "фоновые циклы не отключаются в роли web"
    # Выход ДО запуска сервиса, а не после. Раньше здесь стоял якорь
    # `while True` — сам цикл присмотра. Его вынесли в
    # services/service_supervisor.py (вложенной функцией он был непроверяем, и
    # там пряталось зависание процесса на сервисе, выключенном настройкой).
    # Якорем стал вызов присмотра: это и есть точка, после которой сервис
    # начинает работать.
    assert body.index('_ROLE == "web"') < body.index("supervise("), \
        "проверка роли стоит после запуска сервиса — он всё равно стартует"


def test_worker_role_does_not_poll_telegram():
    """Два процесса на одном getUpdates отбирают апдейты друг у друга: Telegram
    отдаёт апдейт ровно одному, и бот начал бы отвечать через раз.

    Проверяем ПОРЯДОК ветвей, а не окно фиксированной длины: окно уже один раз
    промахнулось, когда поллинг обернули в цикл перезапуска.
    """
    src = _src("main.py")
    i_worker = src.index('_ROLE == "worker"')
    i_poll = src.index("await dp.start_polling(")
    assert i_worker < i_poll, (
        "ветка воркера обязана стоять ДО поллинга — иначе воркер тоже начнёт "
        "забирать апдейты и бот будет отвечать через раз")
    between = src[i_worker:i_poll]
    assert "else:" in between, (
        "поллинг должен быть в ветке else относительно роли worker")


def test_role_gate_is_in_one_place_not_scattered():
    """Гейт роли — в одной точке (_resilient), а не размазан по 49 создателям задач.

    Размазанная проверка гарантированно разъедется: новый сервис добавят без неё.
    """
    src = _src("main.py")
    # в самом файле роль упоминается считаное число раз: объявление, гейт, поллинг
    hits = [ln for ln in src.split("\n")
            if "_ROLE" in ln and not ln.strip().startswith("#")]
    # 9 = объявление (4 строки), гейт фоновых циклов, страж реплик, поллинг и
    # передача роли HTTP-серверу (воркер отдаёт только здоровье, ROADMAP R2).
    assert len(hits) <= 9, f"проверка роли расползлась по файлу ({len(hits)} мест)"
    assert sum(1 for ln in hits if '_ROLE == "web"' in ln) == 1


# ── HTTP-сервер по ролям (ROADMAP R2) ────────────────────────────────────────

def _app_paths(role: str) -> set[str]:
    from unittest.mock import MagicMock

    os.environ.setdefault("MANAGER_BOT_TOKEN", "1:test-token")
    os.environ.setdefault("DATABASE_URL", "postgresql://u:p@localhost:5432/test")
    from services import payment_webhook

    app = payment_webhook.make_app(MagicMock(), MagicMock(), role)
    return {getattr(r.resource, "canonical", str(r.resource)) for r in app.router.routes()}


def test_worker_http_serves_only_health():
    """Исполнитель не обслуживает людей: ни мини-аппа, ни REST, ни вебхуков.

    Иначе разделение ролей ничего не разделяет: тот же API поднят дважды, и
    вебхук платежей может прийти в процесс, о котором никто не думает.
    """
    assert _app_paths("worker") == {"/health", "/health/ready"}


def test_web_and_all_keep_the_whole_api():
    """Роль web и прежняя all обслуживают всё, как раньше."""
    for role in ("web", "all"):
        paths = _app_paths(role)
        assert {"/health", "/health/ready", "/webhook/deploy"} <= paths
        assert any(p.startswith("/api/miniapp/") for p in paths), role
        assert len(paths) > 500, role


@pytest.mark.asyncio
async def test_worker_server_takes_no_bot_updates(monkeypatch):
    """Воркер с WEBHOOK_URL не вешает приём апдейтов бота на свой сервер."""
    from unittest.mock import MagicMock

    from services import payment_webhook

    registered = []
    monkeypatch.setattr(payment_webhook, "register_telegram_webhook",
                        lambda *a, **k: registered.append(a))

    class _Stop(Exception):
        pass

    class _Runner:
        def __init__(self, app, **_k):
            self.app = app

        async def setup(self):
            raise _Stop

        async def cleanup(self):
            return None

    monkeypatch.setattr(payment_webhook.web, "AppRunner", _Runner)
    for role, expect in (("worker", 0), ("web", 1)):
        registered.clear()
        try:
            await payment_webhook.run(MagicMock(), MagicMock(), dp=object(), role=role)
        except _Stop:
            pass
        assert len(registered) == expect, role



# ── Боты-зеркала и вебхук по ролям (ROADMAP R2, шаг 2) ───────────────────────

def test_mirror_bots_run_where_updates_are_received():
    """Боты-зеркала отвечают людям, как главный бот: им место в web/all.

    Раньше они шли через общий гейт фоновых циклов и в роли web не запускались
    вовсе — после разделения процессов зеркала молча замолкали бы.
    """
    src = _src("main.py")
    body = _func_src("main.py", "_resilient")
    assert '_ROLE == "web" and not updates' in body
    spawns = [i for i in range(len(src)) if src.startswith('_resilient("mirror_runtime"', i)]
    assert len(spawns) == 2, "мест запуска зеркал стало не два — проверь, что все с updates=True"
    for i in spawns:
        call = src[i:src.index("))", i)]
        assert "updates=True" in call, call


def test_worker_branch_comes_before_webhook_and_polling():
    """Воркер не ставит вебхук и не поднимает зеркала: ветка роли — первой."""
    src = _src("main.py")
    i_worker = src.index('if _ROLE == "worker":')
    i_hook = src.index("await bot.set_webhook(")
    i_mirror = src.index('_resilient("mirror_runtime"')
    assert i_worker < i_hook and i_worker < i_mirror
    assert "elif _webhook_url:" in src[i_worker:i_hook]

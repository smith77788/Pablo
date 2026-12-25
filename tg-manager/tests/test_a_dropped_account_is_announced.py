"""Аккаунт, выбывший из флота, объявляется владельцу — а не только в лог.

РАЗРЫВ. Аккаунт деактивируют два фоновых пути: проверка здоровья
(`account_health._spambot_check_one` — бан, удалённый аккаунт, мёртвая сессия
при явном auth_error от Telegram) и strike-прогон (`strike_engine` —
PEER_FLOOD или бан посреди волны). Оба писали РОВНО строку в лог. Флот
уменьшался молча: следующая массовая операция честно брала меньше целей, а
владелец искал причину по экрану аккаунтов сам.

Вторая половина разрыва — порог. Единственная функция, которая умела об этом
сказать (`account_monitor.check_owner_now`), во-первых, не звалась ниоткуда, а
во-вторых, сообщала только когда активных осталось МЕНЬШЕ ДВУХ. Владелец с
флотом в пятьдесят аккаунтов терял их по одному в тишине, пока не оставалось
два. «Аккаунт выбыл» и «аккаунтов почти не осталось» — разные факты.

Тест держит три вещи: дверь одна, оба пути её зовут, и ключ анти-повтора —
на АККАУНТ (сводный ключ склеивал несколько выбывших в один слот, и о втором
владелец не узнавал вовсе).
"""
from __future__ import annotations

import ast
import asyncio
import pathlib
import re

ROOT = pathlib.Path(__file__).resolve().parents[1]
SERVICES = ROOT / "services"


def _src(name: str) -> str:
    return (SERVICES / name).read_text(encoding="utf-8")


def _func(name: str, module: str) -> str:
    src = _src(module)
    for node in ast.walk(ast.parse(src)):
        if isinstance(node, (ast.AsyncFunctionDef, ast.FunctionDef)) and node.name == name:
            return ast.get_source_segment(src, node) or ""
    raise AssertionError(f"функция {name} не найдена в {module}")


# ── Дверь ──────────────────────────────────────────────────────────────────

def test_the_door_exists_and_speaks_russian():
    body = _func("account_dropped_out", "account_monitor.py")
    assert "Аккаунт выбыл из флота" in body, (
        "у факта «аккаунт выбыл» нет собственного текста для владельца")
    for phrase in ("отключён автоматически", "Активных аккаунтов осталось"):
        assert phrase in body, f"в тексте владельцу нет «{phrase}»"
    # Причины — закрытый русский словарь, а не acc_status с экрана.
    reasons = _func_free_const("DROPOUT_REASON_RU", "account_monitor.py")
    assert "banned" in reasons and "заблокирован" in reasons, (
        "владелец снова прочитает сырой acc_status вроде «banned»")
    # Каждая причина — фраза ПО-РУССКИ. Имена собственные («Telegram») в ней
    # законны, поэтому ищем кириллицу, а не отсутствие латиницы.
    for value in re.findall(r":\s*\"([^\"]+)\"", reasons):
        assert re.search(r"[А-Яа-яЁё]", value), (
            f"причина выбытия не на русском: {value!r}")


def _func_free_const(name: str, module: str) -> str:
    src = _src(module)
    for node in ast.walk(ast.parse(src)):
        if (isinstance(node, ast.Assign) and len(node.targets) == 1
                and isinstance(node.targets[0], ast.Name)
                and node.targets[0].id == name):
            return ast.get_source_segment(src, node) or ""
    raise AssertionError(f"{name} не найдена в {module}")


def test_the_notice_does_not_wait_for_the_fleet_to_run_out():
    body = _func("account_dropped_out", "account_monitor.py")
    # Сообщение собирается ДО проверки минимума, а порог только добавляет
    # строку. Если текст окажется внутри `if cnt < _MIN_ACCOUNTS`, владелец с
    # большим флотом снова ничего не узнает.
    head, _, tail = body.partition("_MIN_ACCOUNTS")
    assert "Аккаунт выбыл из флота" in head, (
        "сообщение о выбывшем аккаунте снова спрятано за порогом «почти не "
        "осталось аккаунтов»")


def test_the_dedup_key_is_per_account():
    body = _func("account_dropped_out", "account_monitor.py")
    assert re.search(r"account_dropped:\{account_id", body), (
        "ключ анти-повтора не на аккаунт: несколько выбывших склеятся в один "
        "слот, и о втором владелец не узнает")


def test_a_botless_service_can_still_reach_the_owner():
    body = _func("account_dropped_out", "account_monitor.py")
    assert "notify_outbox" in body, (
        "без бота уведомление останется только в ленте — фоновые службы бота "
        "не держат")
    assert "get_notification_settings" in body, (
        "очередь доставки обошла бы настройку уведомлений владельца")


def test_check_owner_now_goes_through_the_same_door():
    body = _func("check_owner_now", "account_monitor.py")
    assert "account_dropped_out(" in body, (
        "второй текст того же факта рядом с первым — он и разъедется")


# ── Оба пути деактивации зовут дверь ───────────────────────────────────────

_PATHS = (
    ("account_health.py", "_spambot_check_one"),
    ("strike_engine.py", "_one_account_strike"),
)


def test_the_two_eager_paths_announce_on_the_spot():
    """Там, где код УЖЕ знает, что аккаунт выбыл, он говорит сразу."""
    silent = []
    for module, func in _PATHS:
        body = _func(func, module)
        if "is_active=FALSE" not in body:
            silent.append(f"{module}:{func} больше не деактивирует аккаунт — "
                          f"проверьте, не переехал ли путь")
            continue
        if "account_dropped_out(" not in body:
            silent.append(f"{module}:{func}")
    assert not silent, (
        "аккаунт выбывает из флота, а владельцу об этом не говорит никто:\n  "
        + "\n  ".join(silent))


def test_the_safety_net_is_a_trigger_and_not_a_list_of_names():
    """Перечисление путей руками этот класс не закрывает — его закрывает база.

    Деактивация живёт в семи модулях и четырнадцати местах. Список имён
    следующий путь не поймает (тот же урок, что про реестры дверей в
    CLAUDE.md), поэтому факт выбытия ловит триггер на переходе
    `is_active` TRUE -> FALSE, а объявляет один наблюдатель.
    """
    migration = None
    for path in sorted(ROOT.glob("schema_v*_account_dropout_notice.sql")):
        migration = path.read_text(encoding="utf-8")
    assert migration, "миграции с заявками на объявление нет"
    assert "AFTER UPDATE OF is_active ON tg_accounts" in migration, (
        "триггер не стоит на переходе активности — страховка не сработает")
    assert "OLD.is_active IS TRUE AND NEW.is_active IS NOT TRUE" in migration, (
        "заявка ставится не на выбытие, а на любую запись")
    assert "idx_account_dropouts_one_open" in migration, (
        "без уникальной открытой заявки один выбывший аккаунт даст несколько "
        "сообщений: его деактивируют подряд несколько путей")

    watcher = _func("announce_dropouts", "account_monitor.py")
    assert "notified_at = now()" in watcher and "notified_at IS NULL" in watcher, (
        "наблюдатель не отмечает заявку — владелец получит её каждый круг")
    assert watcher.index("notified_at = now()") < watcher.index(
        "account_dropped_out("), (
        "отметка ставится ПОСЛЕ отправки: обрыв между ними повторит "
        "уведомление на следующем круге")
    assert "SET notified_at=NULL" in watcher, (
        "временный сбой доставки закрывает заявку навсегда — владелец так и "
        "не узнает, что аккаунт выбыл")


def test_the_watcher_runs_every_cycle():
    body = _func("run", "account_monitor.py")
    assert "announce_dropouts(pool, bot)" in body, (
        "наблюдатель написан и не запускается — механизм, который не "
        "выполняется ни разу")


def test_every_deactivation_path_is_known_to_the_census():
    """Самопроверка: перепись видит все модули, которые деактивируют аккаунт."""
    modules = set()
    for path in sorted(SERVICES.glob("*.py")):
        src = path.read_text(encoding="utf-8")
        if re.search(r"UPDATE tg_accounts SET is_active=FALSE", src):
            modules.add(path.name)
    assert len(modules) >= 7, (
        f"перепись путей деактивации нашла {len(modules)} модулей — она сузилась")
    assert {m for m, _ in _PATHS} <= modules


# ── Поведение двери на живой заглушке ──────────────────────────────────────

class _Pool:
    def __init__(self, active: int):
        self.active = active

    async def fetchval(self, sql, *a):
        assert "is_active=true" in sql
        return self.active


def _run(coro):
    return asyncio.get_event_loop_policy().new_event_loop().run_until_complete(coro)


def test_the_text_names_the_account_and_what_is_left(monkeypatch):
    from database import db
    from services import account_monitor

    sent = {}

    async def _fake_notify(pool, bot, uid, pref, text, **kw):
        sent.update({"uid": uid, "pref": pref, "text": text, "key": kw.get("dedup_key")})
        return True

    async def _fake_settings(pool, uid):
        return {"restriction": False}      # очередь доставки не трогаем

    monkeypatch.setattr(db, "notify_if_enabled", _fake_notify)
    monkeypatch.setattr(db, "get_notification_settings", _fake_settings)
    _run(account_monitor.account_dropped_out(
        _Pool(17), 555, account_id=42, label="@worker", reason="бан"))
    assert sent["uid"] == 555 and sent["pref"] == "restriction"
    assert "@worker" in sent["text"] and "бан" in sent["text"]
    assert "<b>17</b>" in sent["text"], "не сказано, сколько аккаунтов осталось"
    assert "рабочего минимума" not in sent["text"], (
        "семнадцать активных — это не «почти не осталось»")
    assert sent["key"] == "account_dropped:42"


def test_a_nearly_empty_fleet_adds_its_own_line(monkeypatch):
    from database import db
    from services import account_monitor

    sent = {}

    async def _fake_notify(pool, bot, uid, pref, text, **kw):
        sent["text"] = text
        return True

    async def _fake_settings(pool, uid):
        return {"restriction": False}

    monkeypatch.setattr(db, "notify_if_enabled", _fake_notify)
    monkeypatch.setattr(db, "get_notification_settings", _fake_settings)
    _run(account_monitor.account_dropped_out(_Pool(1), 555, account_id=7))
    assert "Аккаунт выбыл из флота" in sent["text"]
    assert "рабочего минимума" in sent["text"], (
        "один активный аккаунт — об этом надо сказать отдельно")

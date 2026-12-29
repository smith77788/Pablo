"""Экран раздела показывает, что с флотом сейчас, и ведёт к проблеме кнопкой.

Разделы «📱 Аккаунты» и «📡 Каналы и боты» были только описанием. Что три
аккаунта вылетели из сессии, а два попали под ограничения, владелец узнавал,
лишь открыв список аккаунтов и пролистав его. Теперь на экране раздела стоит
сводка («Сейчас: 12 аккаунтов · ⚠️ 2 с ограничениями · 🔑 3 без сессии»), а
первые кнопки ведут туда, где это чинится: «🔑 Войти заново: 3» — в
переавторизатор, «⚠️ С ограничениями: 2» — в здоровье. Пустой флот — кнопка
«➕ Добавить первый аккаунт» / «➕ Подключить бота» первой.
"""
from __future__ import annotations

import asyncio
from types import SimpleNamespace

_APP = "https://app.example/miniapp/"


class _Pool:
    def __init__(self, row, fetched=None):
        self.row = row
        self.fetched = list(fetched or [])

    async def fetch(self, sql, *a, **k):
        if isinstance(self.row, BaseException):
            raise self.row
        return self.fetched.pop(0) if self.fetched else []

    async def fetchrow(self, *a, **k):
        if isinstance(self.row, BaseException):
            raise self.row
        return self.row


def _fleet(total, paused, limited, expired):
    """Строка общего счётчика флота (services/owner_counts.accounts_sql).

    Раздел берёт числа оттуда же, откуда главная приложения, — заглушка
    отдаёт строку в его форме: «с ограничениями» = ограничены + потеряны.
    """
    return {"total": total, "ready": 0, "cooldown": paused, "restricted": limited,
            "session_expired": expired, "lost": 0, "off": 0}


def _open(monkeypatch, key, row, fetched=None, app_url=""):
    from bot.handlers import botmother_menu as bm

    if key == "accounts" and isinstance(row, dict) and "paused" in row:
        row = _fleet(row["total"], row["paused"], row["limited"], row["expired"])

    shown: list[tuple[str, object]] = []

    async def fake_edit(cb, text, markup=None):
        shown.append((text, markup))

    async def fake_answer(cb, *a, **k):
        return None

    async def fake_plan(pool, uid):
        return "free"

    monkeypatch.setattr(bm, "_edit", fake_edit)
    monkeypatch.setattr(bm, "safe_answer", fake_answer)
    monkeypatch.setattr(bm, "_get_user_plan", fake_plan)
    monkeypatch.setattr(bm, "_APP_URL", app_url)
    cb = SimpleNamespace(from_user=SimpleNamespace(id=99189001))
    asyncio.run(bm.cb_section(cb, bm.BmCb(action="section", sub=key), _Pool(row, fetched)))
    assert len(shown) == 1
    text, markup = shown[0]
    btns = [(b.text, b.callback_data or (b.web_app.url if b.web_app else ""))
            for r in markup.inline_keyboard for b in r]
    return text, btns


def test_accounts_section_names_problems_and_leads_to_the_fix(monkeypatch):
    text, btns = _open(monkeypatch, "accounts",
                       {"total": 12, "paused": 1, "limited": 2, "expired": 3})
    assert "Сейчас: 12 аккаунтов · ⏳ 1 на паузе · ⚠️ 2 с ограничениями · 🔑 3 без сессии" in text
    assert btns[0][0] == "🔑 Войти заново: 3" and btns[0][1].startswith("acc:reauth_list")
    assert btns[1][0] == "⚠️ С ограничениями: 2" and btns[1][1].startswith("hlth:menu")
    # Обычные действия раздела остались.
    assert any(t == "📱 TG-аккаунты" for t, _ in btns)


def test_healthy_fleet_gets_only_the_summary(monkeypatch):
    text, btns = _open(monkeypatch, "accounts",
                       {"total": 1, "paused": 0, "limited": 0, "expired": 0})
    assert "Сейчас: 1 аккаунт</i>" in text
    assert btns[0][0] in ("🌐 Открыть раздел в приложении", "📱 TG-аккаунты")


def test_empty_fleet_offers_to_add_first(monkeypatch):
    text, btns = _open(monkeypatch, "accounts",
                       {"total": 0, "paused": 0, "limited": 0, "expired": 0})
    assert "Аккаунтов пока нет" in text
    assert btns[0][0] == "➕ Добавить первый аккаунт" and btns[0][1].startswith("acc:add")


def test_channels_section_counts_bots_and_channels(monkeypatch):
    text, btns = _open(monkeypatch, "channels", {"bots": 0, "chans": 2})
    assert "Сейчас: 0 ботов · 2 канала" in text
    assert btns[0][0] == "➕ Подключить бота"


def test_database_hiccup_still_shows_the_section(monkeypatch):
    text, btns = _open(monkeypatch, "accounts", RuntimeError("db down"))
    assert "Сейчас:" not in text
    assert any(t == "📱 TG-аккаунты" for t, _ in btns)


def test_messages_section_shows_running_sends_as_buttons(monkeypatch):
    bcs = [{"id": 7, "bot_id": 555, "sent_count": 300, "failed_count": 40,
            "total_users": 1200, "status": "running"}]
    dms = [{"id": 9, "name": "Осенняя акция для старых клиентов", "sent_count": 5,
            "fail_count": 0, "total_targets": 50, "status": "paused"}]
    text, btns = _open(monkeypatch, "messages", None, [bcs, dms], app_url=_APP)
    assert "Сейчас идёт: 📢 1 рассылка через бота · ⏸ 1 на паузе" in text
    assert btns[0] == ("📢 Рассылка идёт: 340 из 1200", "bc:detail:555:7:")
    # Кампании в личку живут в мини-аппе (с 25.12.2026): кнопка — дверь туда.
    assert btns[1][0] == "⏸ «Осенняя акция для стары…» на паузе"
    assert btns[1][1].startswith(_APP) and "open=section:messages" in btns[1][1]


def test_paused_campaign_without_the_app_still_counts(monkeypatch):
    """Без адреса мини-аппа кнопки кампании нет, но строка о ней остаётся."""
    dms = [{"id": 9, "name": "Акция", "sent_count": 5, "fail_count": 0,
            "total_targets": 50, "status": "paused"}]
    text, btns = _open(monkeypatch, "messages", None, [[], dms])
    assert "Сейчас идёт: ⏸ 1 на паузе" in text
    assert "Сейчас ничего не отправляется." not in text


def test_quiet_messages_section_says_so(monkeypatch):
    text, btns = _open(monkeypatch, "messages", None, [[], []])
    assert "Сейчас ничего не отправляется." in text
    # Первой в разделе стоит дверь к Instagram (3471066 вернул его в бот);
    # тихий раздел обязан предлагать начать рассылку в первых кнопках.
    assert {b[0] for b in btns[:2]} & {"🌐 Открыть раздел в приложении",
                                        "📢 Рассылка через бота"}, btns[:3]


def test_audience_section_offers_to_invite_the_last_collected(monkeypatch):
    row = {"people": 4200, "running": 1, "last_run_id": 31,
           "last_source": "cryptochat", "last_saved": 1350}
    text, btns = _open(monkeypatch, "audience", row, app_url=_APP)
    assert "Сейчас: 4 200 человек в базе · 🔄 1 сбор идёт" in text
    # Сбор аудитории (парсер) — в мини-аппе: ход сбора открывается там.
    assert btns[0][0] == "🔄 Идёт сбор аудитории: 1" and "open=section:audience" in btns[0][1]
    assert btns[1] == ("📨 Пригласить собранных из @cryptochat: 1 350", "inv:from_run:31")


def test_empty_audience_offers_to_collect_first(monkeypatch):
    row = {"people": 0, "running": 0, "last_run_id": None, "last_source": None, "last_saved": None}
    text, btns = _open(monkeypatch, "audience", row, app_url=_APP)
    assert "Базы пока нет" in text
    assert btns[0][0] == "👥 Собрать первую аудиторию" and "open=section:audience" in btns[0][1]

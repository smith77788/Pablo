"""Накрученных подписчиков не берёт ни одна отправка.

ЧТО БЫЛО. `flood_guard` существует ровно затем, чтобы всплеск накрутки не
попадал в рассылки: при режиме `protect`/`block` он ставит подписчикам
`bot_users.suspect=TRUE` — «вон из аудитории и статистики» (см. шапку
`services/flood_guard.py` и `purge_suspects`, которая заодно вычищает их из
`funnel_subscriptions`).

Флаг читали только `db.get_audience_count` / `get_audience_user_ids`, счётчик в
`broadcaster.mass_broadcast_with_scheduling` и повтор недоставленным. А вот
исполнитель, который реально отправляет, — `op_worker._exec_run_broadcast` —
брал аудиторию БЕЗ этого условия. Значит защита от накрутки не защищала: экран
обещал «получат N», операция уходила по N + накрученные, и владелец платил
репутацией бота за рассылку по фальшивым аккаунтам. То же самое в сетевой
рассылке, в воронках, в сегментах «новые»/«по языку» и в личных сообщениях.

ЧТО СТАЛО. Отбор адресатов и счётчик «сколько получат» смотрят на один и тот
же набор условий.
"""
from __future__ import annotations

import asyncio
import inspect
import pathlib
import re

from database import db

from tests.miniapp_source import api_source
from tests.worker_source import worker_source


def _run(coro):
    return asyncio.run(coro)


class _RecordingPool:
    def __init__(self):
        self.queries: list[str] = []

    async def fetch(self, query, *args):
        self.queries.append(query)
        return []

    def sql(self) -> str:
        return "\n".join(self.queries)


def _flat(text: str) -> str:
    return " ".join(text.split())


# ── отправка ─────────────────────────────────────────────────────────────────

def _send_sql() -> str:
    """Запрос, которым исполнитель рассылки отбирает адресатов.

    29.11.2026 запрос уехал из `op_worker._exec_run_broadcast` в общую дверь
    `broadcaster.broadcast_audience_ids` — её же зовёт A/B-рассылка, которая
    раньше выбирала между «взять всех» и «списать условие себе». Тест,
    читавший тело исполнителя, упал на `ValueError: substring not found`, то
    есть сломался на УЛУЧШЕНИИ: это ровно тот случай из CLAUDE.md, когда код
    уехал в одно место, а измеритель остался смотреть на прежнее. Проверяем
    дверь и то, что исполнитель именно её и зовёт.
    """
    from services import broadcaster, op_worker

    exec_src = inspect.getsource(op_worker._exec_run_broadcast)
    assert "broadcast_audience_ids(" in exec_src, (
        "исполнитель рассылки больше не зовёт общую дверь отбора адресатов — "
        "проверьте, откуда он берёт аудиторию и что она отсекает накрученных")
    src = inspect.getsource(broadcaster.broadcast_audience_ids)
    return src[src.index("FROM bot_users"):]


def test_broadcast_executor_skips_suspects():
    sel = _send_sql()
    assert "suspect" in sel[:400], (
        "исполнитель рассылки шлёт накрученным — защита flood_guard не "
        "работает там, где она и нужна:\n" + sel[:400])


def test_network_broadcast_skips_suspects():

    src = worker_source()  # ядро и драйверы (R7)
    picks = [ln for ln in src.splitlines()
             if "SELECT user_id FROM bot_users" in ln]
    assert picks, "отбор адресатов из bot_users исчез — проверьте тест"
    for line in picks:
        idx = src.index(line)
        assert "suspect" in src[idx: idx + len(line) + 200], (
            "отбор адресатов не отсекает накрученных:\n" + line)


def test_funnels_skip_suspects():
    """flood_guard чистит funnel_subscriptions у suspect — значит и не заводить.

    Мерка считала ЧЕТЫРЕ отдельных запроса — по одному на срез. Срезы уехали в
    таблицу `_SEGMENT_WHERE`, и запрос стал один: старая форма нашла одну строку
    из четырёх и покраснела на здоровом коде. Правится измеритель, а не код
    (CLAUDE.md). Теперь проверяется то, что и должно: КАЖДЫЙ отбор адресатов
    воронки из `bot_users` несёт `suspect=FALSE`, сколько бы запросов ни было,
    и ни один довесок среза не подменяет таблицу.
    """
    from services import auto_funnel

    src = pathlib.Path(auto_funnel.__file__).read_text()
    # Запрос бывает склеен из нескольких строк — меряем по тексту целиком,
    # а не по строке исходника.
    picks = [m for m in re.finditer(
        r"SELECT user_id\s*(?:\"\s*\n\s*\")?\s*FROM bot_users", src)]
    assert picks, "отбор адресатов воронки из bot_users исчез — проверьте мерку"
    for m in picks:
        tail = src[m.start(): m.start() + 400]
        assert "suspect=FALSE" in tail, (
            "воронка заводит накрученных:\n" + tail[:200])
    # Довески срезов только сужают — таблицу они не подменяют.
    for seg, where in auto_funnel._SEGMENT_WHERE.items():
        assert "bot_users" not in where and "FROM" not in where.upper(), seg
        assert where == "" or where.lstrip().startswith("AND"), seg
    assert len(auto_funnel._SEGMENT_WHERE) >= 4, (
        f"сегментов воронки стало меньше: {len(auto_funnel._SEGMENT_WHERE)}")


def test_bot_segments_skip_suspects():
    for call in (
        lambda p: db.get_audience_new_users(p, 10, 7),
        lambda p: db.get_audience_by_language(p, 10, "ru"),
    ):
        pool = _RecordingPool()
        _run(call(pool))
        assert "suspect" in pool.sql(), pool.sql()


def test_direct_messages_skip_suspects():
    from services import dm_engine

    src = inspect.getsource(dm_engine._get_targets)
    for marker in ("bu.bot_id=$1 AND mb.added_by=$2", "mb.added_by=$1"):
        assert marker in src, marker
        tail = src[src.index(marker): src.index(marker) + 400]
        assert "suspect" in tail, f"источник {marker!r} тянет накрученных:\n{tail}"


# ── обещание на экране ───────────────────────────────────────────────────────

def test_promised_total_matches_what_is_sent():
    """Счётчик и отправка должны считать одно и то же множество."""
    from services import broadcaster

    cnt = inspect.getsource(broadcaster.mass_broadcast_with_scheduling)
    cnt = _flat(cnt[cnt.index("COUNT(*) FROM bot_users"):][:300])
    send = _flat(_send_sql()[:300])
    for cond in ("is_active", "is_blocked", "suspect"):
        assert cond in cnt, f"счётчик не учитывает {cond}: {cnt}"
        assert cond in send, f"отправка не учитывает {cond}: {send}"


def test_miniapp_preview_counts_the_same_audience():
    """«Сколько получат» в мини-аппе не должно обещать больше, чем уйдёт.

    Берём именно два обработчика рассылки — создание и предпросмотр. Общий
    поиск по файлу здесь не годится: тем же запросом считают подписчиков для
    карточки бота и для аналитики, и там накрученные как раз нужны.
    """
    from services import mini_app_api

    # Весь слой: ручки мини-аппа разъехались по services/mini_app_*.py,
    # и чтение одного модуля ослепло бы при следующем выносе.
    src = api_source()
    for handler in ("create_broadcast", "broadcast_recipients"):
        start = src.index(f"async def {handler}(request")
        body = src[start: src.index("    async def ", start + 10)]
        i = body.index("COUNT(*) FROM bot_users")
        chunk = _flat(body[i: i + 220])
        assert "is_blocked=false" in chunk and "suspect=false" in chunk, (
            f"{handler}: счётчик обещает больше, чем уйдёт:\n{chunk}")


def test_admin_broadcast_through_bots_skips_suspects_and_marks_blocks():
    """Рассылка администратора через управляемых ботов — тоже отправка.

    У неё своя выборка и своя пометка «мёртвых»: категорию недоставки она
    складывала в один список, поэтому заблокировавший получал только
    `is_active=FALSE`, а след блокировки терялся. И накрученных она не
    отсекала, хотя flood_guard помечает их ровно затем.
    """
    root = pathlib.Path(__file__).resolve().parent.parent
    src = (root / "bot" / "handlers" / "admin.py").read_text(encoding="utf-8")
    i = src.index("SELECT user_id FROM bot_users ")
    chunk = _flat(src[i: i + 400])
    assert "is_blocked,false)=false" in chunk, chunk
    assert "suspect,false)=false" in chunk, (
        "админская рассылка через ботов берёт накрученных:\n" + chunk)

    j = src.index("UPDATE bot_users SET is_active=FALSE, is_blocked=TRUE")
    assert j > 0, "блокировка снова неотличима от удалённого аккаунта"

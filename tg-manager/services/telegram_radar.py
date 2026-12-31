"""Telegram Behavior Radar — редакционный цикл и публикация сводок.

Текст сводки готовит конвейер из четырёх агентов (telegram_radar_agents:
Детектив → Стратег → Редактор ⇄ Критик); этот модуль — хранение, одобрение,
публикация, расписание. Журнал шагов агентов лежит в pipeline_log.

Жизненный цикл строки `telegram_radar_posts` (schema_v780):
  draft → pending_approval → publishing → published
                           ↘ rejected
  publishing → publish_failed  (Telegram ответил отказом — можно опубликовать снова)
  publishing → publish_unknown (ответа не было — повторять вслепую нельзя)
  skipped — данных мало или текст не прошёл проверку.

Режимы (настройка):
  • approval_required (по умолчанию) — черновик уходит платформенным админам
    (bot.utils.subscription.platform_alert_recipients) с кнопками
    «Опубликовать / Перегенерировать / Отклонить»;
  • scheduled_auto — сводка публикуется в канал сообщества сама по расписанию.
Модуль выключен, пока TELEGRAM_RADAR_ENABLED не включён (или platform_settings
`telegram_radar_enabled` = 1): после выкатки он ничего не шлёт сам.

Идемпотентность. Ключ окна (kind, period_end, trigger) уникален: рестарт
контейнера посреди прохода не создаст вторую сводку. Каждый переход статуса —
условный UPDATE до внешнего действия (claim). Публикация отмечается
`publishing` ДО отправки; если процесс умер между отметкой и ответом Telegram,
строка через RECONCILE_AFTER переходит в publish_unknown и админ решает сам —
пост в публичный канал вслепую не повторяется (README п. 9).

Публикация — от имени бота Infragram (Bot API): бот должен быть администратором
канала или участником чата сообщества.
"""
from __future__ import annotations

import asyncio
import html
import json
import logging
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Optional

from services import telegram_radar_agents as agents
from services import telegram_radar_editor as editor
from services import telegram_radar_snapshot as S

log = logging.getLogger(__name__)

MODES = ("approval_required", "scheduled_auto")
KINDS = ("7d", "24h")
CHECK_EVERY_S = 600
CATCH_UP = timedelta(hours=6)          # пропущенное окно старше — не догоняем
RECONCILE_AFTER = timedelta(minutes=15)
RESEND_APPROVAL_AFTER = timedelta(minutes=10)
MAX_REGEN = 3
SEND_TIMEOUT_S = 30.0
MSK = timedelta(hours=3)

STATUS_LABELS = {
    "draft": "черновик", "pending_approval": "ждёт решения", "publishing": "публикуется",
    "published": "опубликована", "rejected": "отклонена", "publish_failed": "Telegram не принял пост",
    "publish_unknown": "исход публикации неизвестен", "skipped": "пропущена",
}


class RadarError(Exception):
    """Понятный админу отказ (русский текст)."""


@dataclass(frozen=True)
class RadarSettings:
    enabled: bool = False
    mode: str = "approval_required"
    kind: str = "7d"
    chat: str = ""
    hour_msk: int = 10
    weekday: int = 0                    # 0 — понедельник (для недельной сводки)
    use_llm: bool = True


def _flag(raw: str, default: bool) -> bool:
    raw = (raw or "").strip().lower()
    if not raw:
        return default
    return raw in ("1", "true", "yes", "on", "да")


async def load_settings(pool) -> RadarSettings:
    """Окружение задаёт значения по умолчанию, platform_settings — переопределяет
    (менять режим можно без перевыкатки)."""
    import config as cfg

    async def ps(key: str) -> str:
        try:
            from database import db as _db
            return (await _db.get_platform_setting(pool, key, "")).strip()
        except Exception:
            log.debug("telegram_radar: platform_settings недоступны", exc_info=True)
            return ""

    enabled = _flag(await ps("telegram_radar_enabled")
                    or cfg.env_text("TELEGRAM_RADAR_ENABLED", ""), False)
    mode = (await ps("telegram_radar_mode") or cfg.env_text("TELEGRAM_RADAR_MODE", "")).strip()
    kind = (await ps("telegram_radar_kind") or cfg.env_text("TELEGRAM_RADAR_KIND", "")).strip()
    chat = (await ps("telegram_radar_chat") or cfg.env_text("TELEGRAM_RADAR_CHAT", "")).strip()
    try:
        hour = int(cfg.env_text("TELEGRAM_RADAR_HOUR_MSK", "10") or 10)
    except ValueError:
        hour = 10
    try:
        weekday = int(cfg.env_text("TELEGRAM_RADAR_WEEKDAY", "0") or 0)
    except ValueError:
        weekday = 0
    return RadarSettings(
        enabled=enabled,
        mode=mode if mode in MODES else "approval_required",
        kind=kind if kind in KINDS else "7d",
        chat=chat,
        hour_msk=min(max(hour, 0), 23),
        weekday=min(max(weekday, 0), 6),
        use_llm=_flag(cfg.env_text("TELEGRAM_RADAR_USE_LLM", ""), True))


def due_period_end(st: RadarSettings, now: datetime) -> Optional[datetime]:
    """Последняя граница окна по расписанию (в UTC), если она свежая."""
    now = now.astimezone(timezone.utc)
    msk = now + MSK
    boundary = msk.replace(hour=st.hour_msk, minute=0, second=0, microsecond=0)
    if boundary > msk:
        boundary -= timedelta(days=1)
    if st.kind == "7d":
        while boundary.weekday() != st.weekday:
            boundary -= timedelta(days=1)
    end = (boundary - MSK).replace(tzinfo=timezone.utc)
    return end if now - end <= CATCH_UP else None


def _chat_ref(chat: str):
    c = chat.strip()
    return int(c) if c.lstrip("-").isdigit() else c


def _period_label(row) -> str:
    a = row["period_start"] + MSK
    b = row["period_end"] + MSK
    word = "сутки" if row["kind"] == "24h" else "неделя"
    return f"{word} {a:%d.%m} – {b:%d.%m}"


# ── Хранение ──────────────────────────────────────────────────────────────────
_SELECT = """SELECT id, kind, trigger, period_start, period_end, status, mode, body,
                    body_source, review_notes, regen_count, approval_messages, decided_by,
                    target_chat, published_message_id, error, created_at, updated_at
               FROM telegram_radar_posts"""


async def get_post(pool, post_id: int):
    return await pool.fetchrow(_SELECT + " WHERE id = $1", int(post_id))


async def recent_posts(pool, limit: int = 5):
    return await pool.fetch(_SELECT + " ORDER BY created_at DESC LIMIT $1", int(limit))


async def prepare(pool, st: RadarSettings, end: datetime, *, trigger: str = "schedule",
                  complete: Optional[editor.Complete] = None) -> tuple[Any, bool]:
    """Создать сводку за окно, если её ещё нет. (строка, создана ли сейчас).

    Снимок и текст считаются до вставки; при гонке двух процессов вторая
    вставка ничего не делает (ON CONFLICT), и оба получают одну строку."""
    key = (st.kind, end, trigger)
    existing = await pool.fetchrow(
        _SELECT + " WHERE kind = $1 AND period_end = $2 AND trigger = $3", *key)
    if existing:
        return existing, False
    result = await agents.Orchestrator(complete=complete, use_llm=st.use_llm).run(
        pool, st.kind, end)
    snap = result.report.snapshot
    snapshot_json = snap.to_json()          # падает, если в снимке нашлось похожее на PII
    body, source = result.text, (result.draft.source if result.draft else "template")
    status = "draft" if result.status == "approved" else "skipped"
    notes = _notes(result)
    row = await pool.fetchrow(
        """INSERT INTO telegram_radar_posts
               (kind, trigger, period_start, period_end, status, mode, snapshot, body,
                body_source, review_notes, pipeline_log)
           VALUES ($1, $2, $3, $4, $5, $6, $7::jsonb, $8, $9, $10, $11::jsonb)
           ON CONFLICT (kind, period_end, trigger) DO NOTHING
           RETURNING id""",
        st.kind, trigger, snap.window.current_start, end, status, st.mode, snapshot_json,
        body, source, notes, _steps_json(result))
    if row is None:
        return await pool.fetchrow(
            _SELECT + " WHERE kind = $1 AND period_end = $2 AND trigger = $3", *key), False
    return await get_post(pool, row["id"]), True


def _notes(result) -> Optional[str]:
    """Коротко для админа: что пришлось поправить по дороге (без текста поста)."""
    if result.status == "skipped":
        return "мало данных: " + ", ".join(result.report.snapshot.coverage.missing or ["actions"])
    parts = []
    rounds = sum(1 for s in result.steps if s.agent == "editor" and s.action == "revise")
    if rounds:
        parts.append(f"критик вернул текст на доработку {rounds} раз")
    if any(s.action == "fallback" for s in result.steps):
        parts.append("текст ИИ не прошёл проверку, пост собран шаблоном")
    if result.status == "rejected_by_critic" and result.verdicts:
        parts.append("критик не пропустил текст: "
                     + "; ".join(i.detail for i in result.verdicts[-1].issues)[:300])
    return "; ".join(parts) or None


def _steps_json(result) -> str:
    return json.dumps([s.model_dump() for s in result.steps], ensure_ascii=False)


def _snapshot_of(raw) -> S.TelegramBehaviorShiftSnapshot:
    if isinstance(raw, (bytes, str)):
        return S.TelegramBehaviorShiftSnapshot.model_validate_json(raw)
    return S.TelegramBehaviorShiftSnapshot.model_validate(raw)


# ── Одобрение ─────────────────────────────────────────────────────────────────
def approval_markup(post_id: int):
    from aiogram.utils.keyboard import InlineKeyboardBuilder

    from bot.callbacks import RadarCb
    kb = InlineKeyboardBuilder()
    kb.button(text="✅ Опубликовать", callback_data=RadarCb(action="pub", id=int(post_id)))
    kb.button(text="🔄 Перегенерировать", callback_data=RadarCb(action="regen", id=int(post_id)))
    kb.button(text="✖️ Отклонить", callback_data=RadarCb(action="rej", id=int(post_id)))
    kb.adjust(1, 2)
    return kb.as_markup()


def approval_text(row) -> str:
    source = "текст написал ИИ и прошёл проверки" if row["body_source"] == "llm" else \
        "текст собран шаблоном из данных"
    head = (f"📡 <b>Черновик сводки Telegram Radar</b> · {html.escape(_period_label(row))}\n"
            f"<i>{source}. До решения в канал ничего не уходит.</i>\n\n")
    return head + (row["body"] or "")


async def _recipients(pool) -> list[int]:
    from bot.utils.subscription import platform_alert_recipients
    return sorted(await platform_alert_recipients(pool))


async def is_radar_admin(pool, user_id: int) -> bool:
    return int(user_id) in set(await _recipients(pool))


async def send_for_approval(pool, bot, post_id: int, *, resend: bool = False) -> int:
    """Отправить черновик админам. Число доставленных сообщений."""
    if resend:
        row = await pool.fetchrow(
            """UPDATE telegram_radar_posts SET updated_at = now()
                WHERE id = $1 AND status = 'pending_approval'
                  AND approval_messages = '[]'::jsonb
            RETURNING id""", int(post_id))
    else:
        row = await pool.fetchrow(
            """UPDATE telegram_radar_posts SET status = 'pending_approval', updated_at = now()
                WHERE id = $1 AND status = 'draft' RETURNING id""", int(post_id))
    if row is None:
        return 0
    post = await get_post(pool, post_id)
    recipients = await _recipients(pool)
    if not recipients:
        await pool.execute(
            "UPDATE telegram_radar_posts SET error = $2, updated_at = now() WHERE id = $1",
            int(post_id), "некому отправить черновик: не задан ни один админ платформы")
        log.warning("telegram_radar: черновик %s некому отправить", post_id)
        return 0
    sent: list[dict] = []
    for uid in recipients:
        try:
            msg = await asyncio.wait_for(
                bot.send_message(uid, approval_text(post), parse_mode="HTML",
                                 reply_markup=approval_markup(post_id)),
                SEND_TIMEOUT_S)
            sent.append({"chat_id": int(uid), "message_id": int(msg.message_id)})
        except Exception:
            log.warning("telegram_radar: черновик %s не доставлен админу", post_id, exc_info=True)
    if sent:
        await pool.execute(
            """UPDATE telegram_radar_posts SET approval_messages = $2::jsonb, error = NULL,
                      updated_at = now() WHERE id = $1""",
            int(post_id), json.dumps(sent))
    return len(sent)


async def close_approvals(bot, row, note: str, *, except_message: Optional[int] = None) -> None:
    """Убрать кнопки у черновика у всех админов и дописать решение."""
    raw = row["approval_messages"]
    items = json.loads(raw) if isinstance(raw, str) else (raw or [])
    text = approval_text(row) + "\n\n" + note
    for it in items:
        if except_message and int(it.get("message_id", 0)) == int(except_message):
            continue
        try:
            await asyncio.wait_for(
                bot.edit_message_text(text=text[:4096], chat_id=int(it["chat_id"]),
                                      message_id=int(it["message_id"]), parse_mode="HTML",
                                      reply_markup=None),
                SEND_TIMEOUT_S)
        except Exception:
            log.debug("telegram_radar: черновик у админа не обновлён", exc_info=True)


async def reject(pool, bot, post_id: int, actor_id: int) -> Any:
    row = await pool.fetchrow(
        """UPDATE telegram_radar_posts
              SET status = 'rejected', decided_by = $2, decided_at = now(), updated_at = now()
            WHERE id = $1 AND status IN ('draft', 'pending_approval', 'publish_failed', 'publish_unknown')
        RETURNING id""", int(post_id), int(actor_id))
    if row is None:
        raise RadarError(_status_refusal(await get_post(pool, post_id)))
    post = await get_post(pool, post_id)
    await close_approvals(bot, post, "✖️ Отклонено, в канал не ушло.")
    return post


async def regenerate(pool, post_id: int, actor_id: int, *,
                     complete: Optional[editor.Complete] = None,
                     use_llm: bool = True) -> Any:
    post = await pool.fetchrow(
        "SELECT id, status, regen_count, body, snapshot FROM telegram_radar_posts WHERE id = $1",
        int(post_id))
    if post is None or post["status"] != "pending_approval":
        raise RadarError(_status_refusal(post))
    if int(post["regen_count"]) >= MAX_REGEN:
        raise RadarError(f"Перегенерировать можно не больше {MAX_REGEN} раз: опубликуйте или отклоните.")
    report = agents.report_from_snapshot(_snapshot_of(post["snapshot"]))
    result = await agents.Orchestrator(complete=complete, use_llm=use_llm).from_report(report)
    if result.status != "approved":
        raise RadarError("Новый текст не прошёл проверку критика, оставил прежний.")
    body, source, notes = result.text, result.draft.source, _notes(result)
    row = await pool.fetchrow(
        """UPDATE telegram_radar_posts
              SET body = $3, body_source = $4, review_notes = $5, pipeline_log = $6::jsonb,
                  regen_count = regen_count + 1, updated_at = now()
            WHERE id = $1 AND status = 'pending_approval' AND regen_count = $2
        RETURNING id""", int(post_id), int(post["regen_count"]), body, source, notes,
        _steps_json(result))
    if row is None:
        raise RadarError("Сводку уже изменили, обновите сообщение.")
    return await get_post(pool, post_id)


def _status_refusal(row) -> str:
    if row is None:
        return "Сводка не найдена."
    return f"Сводка уже в статусе «{STATUS_LABELS.get(row['status'], row['status'])}»."


# ── Публикация ────────────────────────────────────────────────────────────────
async def publish(pool, bot, post_id: int, st: RadarSettings, *, actor_id: Optional[int] = None,
                  from_statuses: tuple[str, ...] = ("pending_approval", "publish_failed")) -> Any:
    """Опубликовать сводку в канал сообщества. Возвращает итоговую строку."""
    if not st.chat:
        raise RadarError("Не задан канал сообщества: укажите TELEGRAM_RADAR_CHAT "
                         "или platform_settings telegram_radar_chat.")
    claimed = await pool.fetchrow(
        """UPDATE telegram_radar_posts
              SET status = 'publishing', decided_by = COALESCE($3, decided_by),
                  decided_at = now(), target_chat = $4, error = NULL, updated_at = now()
            WHERE id = $1 AND status = ANY($2::text[]) AND body <> ''
        RETURNING id, body""", int(post_id), list(from_statuses), actor_id, st.chat)
    if claimed is None:
        raise RadarError(_status_refusal(await get_post(pool, post_id)))
    try:
        from aiogram.exceptions import TelegramNetworkError
    except Exception:                       # без aiogram (тесты) — только таймаут
        TelegramNetworkError = asyncio.TimeoutError    # noqa: N806
    try:
        msg = await asyncio.wait_for(
            bot.send_message(_chat_ref(st.chat), claimed["body"], parse_mode="HTML"),
            SEND_TIMEOUT_S)
    except (asyncio.TimeoutError, TelegramNetworkError):
        await pool.execute(
            """UPDATE telegram_radar_posts SET status = 'publish_unknown', updated_at = now(),
                      error = 'Telegram не ответил: пост мог выйти, проверьте канал'
                WHERE id = $1 AND status = 'publishing'""", int(post_id))
        log.warning("telegram_radar: исход публикации %s неизвестен", post_id, exc_info=True)
    except Exception as exc:
        await pool.execute(
            """UPDATE telegram_radar_posts SET status = 'publish_failed', updated_at = now(),
                      error = $2 WHERE id = $1 AND status = 'publishing'""",
            int(post_id), _refusal_text(exc))
        log.warning("telegram_radar: публикация %s отклонена Telegram", post_id, exc_info=True)
    else:
        await pool.execute(
            """UPDATE telegram_radar_posts SET status = 'published', published_message_id = $2,
                      published_at = now(), updated_at = now()
                WHERE id = $1 AND status = 'publishing'""",
            int(post_id), int(getattr(msg, "message_id", 0) or 0))
    return await get_post(pool, post_id)


def _refusal_text(exc: BaseException) -> str:
    name = type(exc).__name__
    if "Forbidden" in name:
        return "бот не может писать в канал сообщества: добавьте его администратором"
    if "BadRequest" in name:
        return "Telegram не принял пост: проверьте адрес канала сообщества"
    if "RetryAfter" in name:
        return "Telegram попросил подождать перед публикацией, попробуйте позже"
    return "Telegram не принял пост"


async def reconcile(pool, bot) -> int:
    """Зависшая публикация (процесс умер между отметкой и ответом) → unknown."""
    rows = await pool.fetch(
        """UPDATE telegram_radar_posts
              SET status = 'publish_unknown', updated_at = now(),
                  error = 'публикация оборвалась: пост мог выйти, проверьте канал'
            WHERE status = 'publishing' AND updated_at < now() - $1::interval
        RETURNING id""", RECONCILE_AFTER)
    for r in rows:
        post = await get_post(pool, r["id"])
        for uid in await _recipients(pool):
            try:
                await asyncio.wait_for(bot.send_message(
                    uid, f"⚠️ Сводка Telegram Radar ({html.escape(_period_label(post))}): "
                         "публикация оборвалась, и неизвестно, вышел ли пост. Проверьте канал; "
                         "повторно сам не публикую.", parse_mode="HTML"), SEND_TIMEOUT_S)
            except Exception:
                log.debug("telegram_radar: предупреждение не доставлено", exc_info=True)
    return len(rows)


# ── Цикл ──────────────────────────────────────────────────────────────────────
async def tick(pool, bot, *, now: Optional[datetime] = None,
               settings: Optional[RadarSettings] = None,
               complete: Optional[editor.Complete] = None) -> Optional[str]:
    """Один проход. Возвращает статус сводки окна, если с ней что-то делали."""
    st = settings or await load_settings(pool)
    if not st.enabled:
        return None
    now = now or datetime.now(timezone.utc)
    await reconcile(pool, bot)
    stale = await pool.fetch(
        """SELECT id FROM telegram_radar_posts
            WHERE status = 'pending_approval' AND approval_messages = '[]'::jsonb
              AND updated_at < now() - $1::interval""", RESEND_APPROVAL_AFTER)
    for r in stale:
        await send_for_approval(pool, bot, r["id"], resend=True)
    end = due_period_end(st, now)
    if end is None:
        return None
    row, _created = await prepare(pool, st, end, complete=complete)
    if row["status"] != "draft":
        return row["status"]
    if st.mode == "scheduled_auto" and st.chat:
        row = await publish(pool, bot, row["id"], st, from_statuses=("draft",))
        if row["status"] in ("publish_failed", "publish_unknown"):
            await _notify_admins(pool, bot, row)
        return row["status"]
    await send_for_approval(pool, bot, row["id"])
    return "pending_approval"


async def _notify_admins(pool, bot, row) -> None:
    text = (f"⚠️ Сводка Telegram Radar ({html.escape(_period_label(row))}) не опубликована: "
            f"{html.escape(row['error'] or STATUS_LABELS.get(row['status'], ''))}.")
    for uid in await _recipients(pool):
        try:
            await asyncio.wait_for(bot.send_message(uid, text, parse_mode="HTML"), SEND_TIMEOUT_S)
        except Exception:
            log.debug("telegram_radar: предупреждение не доставлено", exc_info=True)


async def manual_draft(pool, bot, actor_id: int) -> Any:
    """Черновик по требованию админа: окно до текущего часа, всегда на одобрение
    (даже в режиме scheduled_auto) — так можно проверить сводку до включения."""
    st = await load_settings(pool)
    st = RadarSettings(enabled=True, mode="approval_required", kind=st.kind, chat=st.chat,
                       hour_msk=st.hour_msk, weekday=st.weekday, use_llm=st.use_llm)
    end = datetime.now(timezone.utc).replace(minute=0, second=0, microsecond=0)
    row, _created = await prepare(pool, st, end, trigger="manual")
    if row["status"] == "draft":
        await send_for_approval(pool, bot, row["id"])
        row = await get_post(pool, row["id"])
    return row


async def run(pool, bot) -> None:
    log.info("telegram_radar: starting")
    while True:
        try:
            await tick(pool, bot)
        except Exception:
            log.exception("telegram_radar: проход не удался")
        await asyncio.sleep(CHECK_EVERY_S)


# ── Состояние радара для админского экрана ───────────────────────────────────
#
# РАЗРЫВ, который это закрывает: сводки радара живут в telegram_radar_posts со
# своими исходами, и два из них — publish_failed (Telegram отказал) и
# publish_unknown (ответа не было, вслепую повторять нельзя) — не видел НИКТО:
# кнопки уходят админам в бот одним сообщением на черновик, а сорвавшуюся
# публикацию не показывал ни один экран. Радар мог молчать неделями, и это
# выглядело как «нечего публиковать».

#: Исходы сводки — словами, а не кодом.
STATUS_RU = {
    "draft": "черновик",
    "pending_approval": "ждёт решения админов",
    "publishing": "публикуется",
    "published": "опубликована",
    "rejected": "отклонена",
    "publish_failed": "Telegram отказал — можно опубликовать снова",
    "publish_unknown": "ответа от Telegram не было — вслепую не повторяем",
    "skipped": "пропущена: данных мало или текст не прошёл проверку",
}

#: Режимы — тоже словами.
MODE_RU = {
    "approval_required": "с одобрением админов",
    "scheduled_auto": "сама по расписанию",
}


def state_words(d: dict) -> str:
    """Одна строка о радаре: включён ли и что с последними сводками."""
    if not d.get("enabled"):
        return "радар выключен — сводки не готовятся и не публикуются"
    bits = [f"режим: {MODE_RU.get(d.get('mode') or '', d.get('mode') or '')}"]
    if not d.get("chat_set"):
        bits.append("канал не задан — публиковать некуда")
    stuck = int(d.get("needs_attention") or 0)
    bits.append(f"сорвавшихся публикаций: {stuck}" if stuck
                else "сорвавшихся публикаций нет")
    return "; ".join(bits)


async def overview(pool, *, days: int = 30, limit: int = 10) -> dict:
    """Настройки радара и судьба его сводок за окно.

    Канал наружу не отдаём — только факт, задан он или нет: это
    административная настройка платформы, а не данные экрана.
    """
    days = max(1, min(int(days or 30), 365))
    limit = max(1, min(int(limit or 10), 50))
    st = await load_settings(pool)
    by_status: dict[str, int] = {}
    for r in await pool.fetch(
            "SELECT status, count(*) AS n FROM telegram_radar_posts "
            "WHERE created_at > now() - make_interval(days => $1) "
            "GROUP BY status", days):
        by_status[r["status"]] = int(r["n"])
    rows = await pool.fetch(
        "SELECT id, kind, status, period_start, period_end, error, "
        "published_message_id, created_at, updated_at "
        "FROM telegram_radar_posts ORDER BY created_at DESC LIMIT $1", limit)
    items = []
    for r in rows:
        items.append({
            "id": int(r["id"]), "kind": r["kind"], "status": r["status"],
            "status_ru": STATUS_RU.get(r["status"], r["status"]),
            "period": _period_label(r),
            # Причину отказа показываем админу как есть, обрезая длину.
            "error": (r["error"] or "")[:200],
            "published": r["published_message_id"] is not None,
            "created_at": r["created_at"].isoformat() if r["created_at"] else None,
        })
    out = {
        "enabled": bool(st.enabled),
        "mode": st.mode, "mode_ru": MODE_RU.get(st.mode, st.mode),
        "kind": st.kind, "chat_set": bool(st.chat),
        "hour_msk": int(st.hour_msk), "days": days,
        "by_status": [{"status": s, "status_ru": STATUS_RU.get(s, s), "count": n}
                      for s, n in sorted(by_status.items(), key=lambda p: -p[1])],
        "needs_attention": (by_status.get("publish_failed", 0)
                            + by_status.get("publish_unknown", 0)),
        "pending": by_status.get("pending_approval", 0),
        "items": items,
        "note": ("Сводку со статусом «ответа от Telegram не было» вслепую "
                 "повторять нельзя: сверьте канал, прежде чем публиковать снова."),
    }
    out["words"] = state_words(out)
    return out

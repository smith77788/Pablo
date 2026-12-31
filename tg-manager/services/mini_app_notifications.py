"""Лента уведомлений владельца в мини-аппе (schema_v385).

ЗАЧЕМ. Уведомления продукта жили только как сообщения в личке бота: «операция
завершилась», «аккаунт ограничен», «новый подписчик», «прокси умер». Владелец,
который был не в сети или промотал чат, не мог посмотреть, что произошло: ни
истории, ни счётчика непрочитанного в приложении не было нигде.

ЗАПИСЬ. Обычные уведомления пишет `database/db.py::_feed_record` после
проверки настроек. Входящие CRM обновляют общую строку без отправки из ленты.
Здесь только чтение и отметка прочитанного. Строка в ленте не подтверждает
доставку сообщения в Telegram.

ЧТО ОТДАЁМ. Текст уведомления — HTML для Telegram (<b>, <code>, <a href>).
Экран мини-аппа вставляет его как текст, а не как разметку, поэтому разметку
снимаем ЗДЕСЬ, на сервере: иначе владелец читал бы «&lt;b&gt;Операция&lt;/b&gt;».
Снимаем в одном месте и для ленты, и для будущих потребителей.
"""
from __future__ import annotations

import html as _html
import json as _json
import logging
import re
from datetime import datetime, timezone

from aiohttp import web

log = logging.getLogger(__name__)

_PAGE = 30
_MAX_PAGE = 100

# Подписи типов уведомлений ПО-РУССКИ. Экран показывал бы ключ настройки
# («notify_ops», «notify_error») — то же, что печатать имя столбца вместо
# названия поля. Ключи — из database/db.py::get_notification_settings.
PREF_LABELS: dict[str, str] = {
    "notify_ops": "Операции",
    "notify_error": "Ограничения и защита",
    "notify_newuser": "Новые подписчики",
    "notify_position": "Позиции в поиске",
    "notify_leads": "Лиды и заявки",
    "notify_reports": "Отчёты",
    "notify_advice": "Советы",
}
PREF_ICONS: dict[str, str] = {
    "notify_ops": "⚙️",
    "notify_error": "⚠️",
    "notify_newuser": "👤",
    "notify_position": "📈",
    "notify_leads": "🎯",
    "notify_reports": "📋",
    "notify_advice": "💡",
}

# The delivery layer stores its actual preference keys, while older feed
# entries and the filter UI still use historical aliases.
_PREF_GROUP = {
    "op_complete": "notify_ops", "op_started": "notify_ops",
    "restriction": "notify_error", "flood_warning": "notify_error",
    "new_user": "notify_newuser", "position_change": "notify_position",
    "leads": "notify_leads", "lead_reminder": "notify_leads",
    "reports": "notify_reports", "advice": "notify_advice",
}

_TAG_RE = re.compile(r"<[^>]+>")

# Куда уведомлению позволено вести. Белый список, а не «любая функция из базы»:
# строка ленты живёт месяцами, за это время экран могли переименовать, а
# «открыть» в ленте — это вызов функции фронта по имени. Экран дополнительно
# проверяет, что такая функция есть (defense in depth).
LINK_FNS = frozenset({
    "openOpDetail", "openAccount", "openBot", "openChannel",
    "openContactDetail", "openBroadcastSearch", "openNotificationsFeed",
    "openAccountSessions", "openVaultConnect", "openVaAdmin", "openInbox",
})


def safe_link(raw) -> dict | None:
    """Дверь строки ленты или None. Чужое имя функции — это не дверь."""
    if isinstance(raw, str):
        try:
            raw = _json.loads(raw)
        except Exception:
            return None
    if not isinstance(raw, dict):
        return None
    fn = str(raw.get("fn") or "")
    if fn not in LINK_FNS:
        return None
    arg = raw.get("arg")
    if isinstance(arg, bool) or not isinstance(arg, (int, str)):
        return None
    if fn == "openAccountSessions":
        arg = _feed_id(arg)
        return {"fn": fn, "arg": str(arg)} if arg else None
    if fn in ("openVaultConnect", "openVaAdmin", "openInbox"):
        exact = {"openVaultConnect": "vault_connect", "openVaAdmin": "va", "openInbox": "inbox"}[fn]
        return {"fn": fn, "arg": exact} if arg == exact else None
    return {"fn": fn, "arg": arg if isinstance(arg, int) else str(arg)[:120]}


def plain_text(raw: str) -> str:
    """HTML уведомления → строка для экрана: без тегов и без &amp;.

    Порядок важен: сначала убираем теги, потом разворачиваем сущности. Наоборот
    — и `&lt;b&gt;` из текста самого уведомления превратился бы в тег, который
    следом снимут, то есть кусок текста владельца исчез бы.
    """
    s = _TAG_RE.sub("", str(raw or ""))
    s = _html.unescape(s)
    return s.strip()


def title_and_body(raw: str) -> tuple[str, str]:
    """Первая строка — заголовок, остальное — тело: так уведомления и пишутся."""
    text = plain_text(raw)
    if not text:
        return "Уведомление", ""
    head, _, rest = text.partition("\n")
    return head.strip()[:120], rest.strip()


# ── Человеческий вид строки ленты ───────────────────────────────────────────
# Владелец (26.12.2026, скриншот ленты): «слишком неудобно и режет глаза».
# Каждая строка несла значок категории, точку и ВТОРОЙ значок в заголовке,
# одна операция давала две строки («#2767 принята исполнителем» и следом
# «#2767 завершена частично за 4.6c»), а одинаковый совет «10 клиентов ждут
# ответа» повторялся строкой каждые несколько часов. Сервер сам по-русски
# называет, что это и чем кончилось (`headline`, `status`), и даёт ключ
# `group`: строки с одним ключом экран сводит в одну. `title` остаётся как
# был — его читают другие потребители и проверки.

_EMOJI_RE = re.compile(
    "[\U0001F000-\U0001FAFF\u2600-\u27BF\u2B00-\u2BFF\u2300-\u23FF"
    "\uFE0F\u200D\u20E3]+")
_OP_TITLE_RE = re.compile(
    r"^Операция #([1-9][0-9]{0,18})\s+(.+?)(?:\s+за\s+([0-9]+(?:[.,][0-9]+)?)\s*[cс])?"
    r"(?:\s+·\s+(.+))?$")
# Состояние операции из заголовка → подпись и тон. Подписи — короткие и
# человеческие: «принята исполнителем» — внутреннее слово очереди.
_OP_STATES = (
    ("завершена частично", "Выполнена частично", "warn"),
    ("завершилась с ошибкой", "Ошибка", "bad"),
    ("принята исполнителем", "Принята в работу", "info"),
    ("в процессе", "Выполняется", "info"),
    ("завершена", "Готово", "ok"),
    ("отменена", "Отменена", "muted"),
    ("на паузе", "На паузе", "warn"),
    ("ожидает", "В очереди", "muted"),
    ("запустится позже", "Запустится позже", "muted"),
    ("ждёт подтверждения", "Ждёт подтверждения", "warn"),
)
# Сводки и советы повторяются по расписанию с другим числом внутри. Такие
# строки сводятся в одну по тексту без чисел. Ограничения, лиды, подписчики
# не сводятся: там за похожим текстом разные люди и аккаунты.
_REPEAT_KINDS = frozenset({"notify_advice", "notify_reports"})


def clean_headline(title: str) -> str:
    """Заголовок без значков: категорию экран и так показывает своей меткой."""
    s = _EMOJI_RE.sub(" ", str(title or ""))
    s = " ".join(s.split()).strip(" ·—-:")
    return s or "Уведомление"


def _duration(raw: str | None) -> str:
    if not raw:
        return ""
    try:
        sec = float(raw.replace(",", "."))
    except ValueError:
        return ""
    if sec < 1:
        return ""
    if sec < 60:
        return f"{round(sec)} с"
    if sec < 3600:
        return f"{round(sec / 60)} мин"
    return f"{sec / 3600:.1f} ч".replace(".", ",")


def describe(title: str, kind: str, link: dict | None) -> dict:
    """headline/status/ref/group для строки ленты. Никогда не бросает."""
    headline = clean_headline(title)
    out: dict = {"headline": headline, "status": None, "ref": "", "group": ""}
    m = _OP_TITLE_RE.match(headline)
    if m:
        op_id, state, secs, name = m.groups()
        label, tone = state.rstrip("… ."), "muted"
        for needle, human, t in _OP_STATES:
            if state.startswith(needle):
                label, tone = human, t
                break
        took = _duration(secs)
        if took and tone in ("ok", "warn"):
            label = f"{label} за {took}"
        out.update(headline=(name or f"Операция №{op_id}").strip()[:120],
                   status={"label": label, "tone": tone},
                   ref=f"№{op_id}" if name else "", group=f"op:{op_id}")
        return out
    if link and link.get("fn") == "openOpDetail":
        out["group"] = f"op:{link.get('arg')}"
        out["ref"] = f"№{link.get('arg')}"
        return out
    if kind in _REPEAT_KINDS or "сводка" in headline.lower():
        norm = re.sub(r"[0-9]+(?:[.,][0-9]+)?", "#", headline.lower())
        out["group"] = f"rep:{kind}:{norm}"[:160]
    return out


def _feed_id(value) -> int | None:
    if type(value) not in (int, str) or not re.fullmatch(r"[1-9][0-9]{0,18}", str(value)):
        return None
    result = int(value)
    return result if result < 2**63 else None


def _stored_link(raw, pref, dedup_key):
    canonical = safe_link(raw)
    if canonical is not None or not isinstance(dedup_key, str):
        return canonical
    # Known producer formats only. Never extract accounts from display names,
    # message text, or unsafe numbers. The target endpoint rechecks ownership.
    if pref == "restriction":
        match = re.fullmatch(r"foreign_sess:([1-9][0-9]{0,18}):[0-9a-f]{1,8}", dedup_key)
        if match:
            return safe_link({"fn": "openAccountSessions", "arg": match.group(1)})
    if pref in ("op_complete", "op_started"):
        match = re.fullmatch(r"(?:start|done|fail|recurring-stop):([1-9][0-9]{0,18})", dedup_key)
        if match and _feed_id(match.group(1)):
            return {"fn": "openOpDetail", "arg": match.group(1)}
    if pref == "new_user":
        match = re.fullmatch(r"start:([1-9][0-9]{0,18}):[1-9][0-9]{0,18}", dedup_key)
        if match and _feed_id(match.group(1)):
            return {"fn": "openBot", "arg": match.group(1)}
    if pref == "reports" and dedup_key == "channel_admin_daily":
        return {"fn": "openVaAdmin", "arg": "va"}
    if pref == "advice" and dedup_key == "vault_stale":
        return {"fn": "openVaultConnect", "arg": "vault_connect"}
    return None


def _feed_boundary(cursor: str) -> tuple[datetime, int] | None:
    timestamp, sep, ident = cursor.partition(",") if len(cursor) <= 64 else ("", "", "")
    row_id = _feed_id(ident)
    if not sep or row_id is None or not timestamp.endswith("+00:00"):
        return None
    try:
        when = datetime.fromisoformat(timestamp)
    except ValueError:
        return None
    return (when, row_id) if when.tzinfo == timezone.utc else None


def setup_routes(app: web.Application, pool) -> None:
    from services import owner_reason as _owner_reason
    from services.mini_app_api import (
        _err, _get_uid, _json_resp, _list_limit, _list_offset,
    )

    async def feed_waiting(request: web.Request) -> web.Response:
        """Отчёты этого владельца, которые ещё не доставлены. Только чтение.

        РАЗРЫВ. Очередь недоставленных отчётов работала молча: доставленные
        приходили, окончательно потерянные уходили в счётчик Prometheus, а
        ждущие не были видны нигде. Не получив отчёт об операции, владелец не
        мог отличить «ещё летит» от «уже потерян».
        """
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        from services import notify_outbox as _nb
        try:
            data = await _nb.waiting_for(pool, uid)
        except Exception as exc:
            log.exception("feed_waiting uid=%s", uid)
            return _owner_reason.response(
                exc, fallback="Не удалось прочитать очередь отчётов.")
        return _json_resp(data)

    async def feed_list(request: web.Request) -> web.Response:
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        limit = _list_limit(request, _PAGE, _MAX_PAGE)
        offset = _list_offset(request)
        unread_only = request.query.get("unread") in ("1", "true", "yes")
        pref = (request.query.get("pref") or "").strip()[:64]
        where = ["owner_id = $1"]
        args: list = [uid]
        if unread_only:
            where.append("read_at IS NULL")
        if pref in PREF_LABELS:
            args.append([pref] + [raw for raw, category in _PREF_GROUP.items() if category == pref])
            where.append(f"pref = ANY(${len(args)}::text[])")
        cursor = request.query.get("before")
        if cursor is not None:
            boundary = _feed_boundary(cursor)
            if boundary is None or offset:
                return _err("Некорректная страница уведомлений", 400)
            args.extend(boundary)
            where.append(f"(created_at, id) < (${len(args) - 1}::timestamptz, ${len(args)}::bigint)")
        cond = " AND ".join(where)
        try:
            # +1 строка сверх страницы — честный признак «есть ещё» без второго
            # COUNT по всей ленте.
            rows = await pool.fetch(
                f"SELECT id, pref, text, created_at, read_at, link, live_key, dedup_key "
                f"FROM notification_feed "
                f"WHERE {cond} ORDER BY created_at DESC, id DESC "
                f"LIMIT ${len(args) + 1} OFFSET ${len(args) + 2}",
                *args, limit + 1, offset)
            unread = await pool.fetchval(
                "SELECT COUNT(*) FROM notification_feed "
                "WHERE owner_id=$1 AND read_at IS NULL", uid)
            per_pref = await pool.fetch(
                "SELECT pref, COUNT(*) AS n, COUNT(*) FILTER (WHERE read_at IS NULL) AS u "
                "FROM notification_feed WHERE owner_id=$1 GROUP BY pref", uid)
        except Exception as exc:
            log.warning("notifications: лента не прочитана uid=%s: %s", uid, exc)
            return _err("Не удалось загрузить уведомления", 500)
        has_more = len(rows) > limit
        counts: dict[str, tuple[int, int]] = {}
        for r in per_pref or []:
            key = _PREF_GROUP.get(r["pref"], r["pref"])
            n, u = counts.get(key, (0, 0))
            counts[key] = (n + int(r["n"] or 0), u + int(r["u"] or 0))
        items = []
        for r in rows[:limit]:
            head, body = title_and_body(r["text"])
            kind = _PREF_GROUP.get(r["pref"], r["pref"])
            link = _stored_link(r["link"], r["pref"], r["dedup_key"])
            items.append({
                **describe(head, kind, link),
                "id": int(r["id"]),
                "id_text": str(r["id"]),
                "pref": r["pref"] or "",
                "kind": PREF_LABELS.get(kind, "Событие"),
                "kind_key": kind if kind in PREF_LABELS else "",
                "icon": PREF_ICONS.get(kind, "🔔"),
                "title": head,
                "body": body,
                "created_at": r["created_at"].isoformat() if r["created_at"] else None,
                "unread": r["read_at"] is None,
                # Куда ведёт уведомление: «Операция #412 завершена» открывает
                # саму операцию, а не оставляет владельца искать её руками.
                "link": link,
                # Живая строка (schema_v388) — дело, которое идёт ПРЯМО
                # СЕЙЧАС: прогресс операции. Она обновляется на месте, и
                # экран обязан показать её как состояние, а не как событие в
                # прошлом: «2 минуты назад» под живым процентом читается как
                # «операция встала».
                "live": bool(r["live_key"] and r["live_key"] != "crm_inbound"),
            })
        boundary_cursor = None
        if has_more:
            last = rows[limit - 1]
            boundary_cursor = f"{last['created_at'].isoformat()},{last['id']}"
        return _json_resp({
            "items": items,
            "unread": int(unread or 0),
            "page": {"has_more": has_more, "offset": offset, "limit": limit,
                     "next_cursor": boundary_cursor},
            # Сколько событий в каждой категории: экран показывает фильтром
            # только те категории, где что-то есть, а не семь пустых пунктов.
            "kinds": [{"key": k, "label": v, "icon": PREF_ICONS.get(k, "🔔"),
                       "count": counts.get(k, (0, 0))[0], "unread": counts.get(k, (0, 0))[1]}
                      for k, v in PREF_LABELS.items()],
        })

    async def feed_read(request: web.Request) -> web.Response:
        """Отметить прочитанным: список id или всё (`{"all": true}`).

        Скоуп держит сам ЗАПРОС (`owner_id=$1`), а не проверка в обработчике:
        id уведомления — обычное целое, его перебирают.
        """
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            data = await request.json()
        except Exception:
            data = {}
        if not isinstance(data, dict):
            return _err("Некорректный запрос", 400)
        # Only an explicit, unambiguous request may change the entire feed.
        read_all = data.get("all", False)
        if not isinstance(read_all, bool) or (read_all and "ids" in data):
            return _err("Выберите уведомления или отметьте всю ленту, но не оба варианта", 400)
        ids = data.get("ids")
        try:
            if read_all:
                await pool.execute(
                    "UPDATE notification_feed SET read_at = now() "
                    "WHERE owner_id=$1 AND read_at IS NULL", uid)
            elif isinstance(ids, list) and ids:
                clean = [parsed for raw in ids[:_MAX_PAGE] if (parsed := _feed_id(raw)) is not None]
                if not clean:
                    return _err("Нечего отмечать: список id пуст")
                await pool.execute(
                    "UPDATE notification_feed SET read_at = now() "
                    "WHERE owner_id=$1 AND id = ANY($2::bigint[]) AND read_at IS NULL",
                    uid, clean)
            else:
                return _err("Нечего отмечать: выберите уведомление или нажмите «Прочитать всё»")
            n = await pool.fetchval(
                "SELECT COUNT(*) FROM notification_feed "
                "WHERE owner_id=$1 AND read_at IS NULL", uid)
        except Exception as exc:
            log.warning("notifications: отметка прочитанного uid=%s: %s", uid, exc)
            return _err("Не удалось отметить прочитанным", 500)
        return _json_resp({"ok": True, "unread": int(n or 0)})

    app.router.add_get("/api/miniapp/notifications", feed_list)
    app.router.add_get("/api/miniapp/notifications/waiting", feed_waiting)
    app.router.add_post("/api/miniapp/notifications/read", feed_read)

"""Операционный пульт Infragram из любого чата.

Приватность держится по месту, где видно сообщение:
  * В общем чате (и на инлайн-сообщении) доступны только действия «с этим
    чатом» (вступить/покинуть/собрать и т.п.): в их экранах нет ни операций,
    ни флота, ни названий — лишь цель и обобщённые действия, а итог запуска
    (номер операции) уходит владельцу во всплывающем окне, невидимом другим.
    Запуск идёт тут же, колбэками, без возврата в бот.
  * Снимки рабочего стола (операции, флот, очередь) — только в личном чате
    владельца с ботом и в «Избранном»; в общем чате они отбиваются окном.
  * Любой колбэк проверяет владельца (HMAC-метка в кнопке, id не утекает),
    а каждый запрос к базе скоупится по owner_id.
"""
from __future__ import annotations

import asyncio
import hashlib
import hmac
import logging
import os
from datetime import datetime, timezone
from html import escape

from aiogram import Bot, Router
from aiogram.exceptions import TelegramBadRequest
from aiogram.filters.callback_data import CallbackData
from aiogram.types import (
    CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, InlineQueryResultArticle,
    InputTextMessageContent, LinkPreviewOptions,
)

from services import op_owner_controls as controls
from services import op_status

router = Router(name="inline_operational_panel")
log = logging.getLogger(__name__)

BOT_URL = "https://t.me/MEXAHI3MBOT"
_TIMEOUT = 4
_PAGE = 6

# Тот же набор фильтров, что у рабочего стола в личке (inline_workspace.OPS_FILTERS).
FILTERS = {
    "all": ("Все", None),
    "active": ("В работе", (op_status.RUNNING, op_status.PENDING, op_status.SCHEDULED)),
    "attention": ("Ждут решения", (op_status.PAUSED, op_status.WAITING_APPROVAL)),
    "issues": ("С ошибками", (op_status.PARTIAL, op_status.FAILED)),
    "done": ("Закрыты", (op_status.DONE, op_status.CANCELLED)),
}

ACTION_LABELS = {
    "pause": "⏸ Пауза",
    "resume": "▶️ Продолжить",
    "run_now": "⚡ Запустить сейчас",
    "approve": "✅ Подтвердить",
    "cancel": "✖️ Отменить",
}
CONFIRM_TEXT = {
    "run_now": ("Запустить сейчас операцию #{id}?\n\nРасписание будет снято только для "
                "доступной операции. Она останется в очереди до готовности исполнителя."),
    "cancel": ("Отменить операцию #{id}?\n\nОтмена необратима: операция остановится, "
               "уже сделанное останется, продолжить её будет нельзя."),
    "approve": ("Подтвердить операцию #{id}?\n\nПосле подтверждения она встанет в очередь "
                "и начнёт работать с реальными аккаунтами."),
}


class PanelCb(CallbackData, prefix="igp"):
    v: str          # экран: h, l, o, a, f, q; запуск: t, r, s, c, x
    k: str = ""     # параметр экрана
    o: str = ""     # метка владельца
    d: int = 1      # 1 — сдержанный вид (общий чат), 0 — полный


# Экраны запуска «с этим чатом»: в них нет приватных данных рабочего стола
# (операций, флота, названий), поэтому они допустимы и в общем чате. Все
# остальные экраны — снимки рабочего стола — работают только в личном чате
# владельца.
LAUNCH_VIEWS = {"t", "r", "s", "c", "x"}


# ── Владелец ────────────────────────────────────────────────────────────────

def owner_tag(user_id: int) -> str:
    """Короткая метка владельца: по ней нельзя восстановить id без ключа бота."""
    key = (os.getenv("MANAGER_BOT_TOKEN") or "infragram-panel").encode()
    return hmac.new(key, f"igp:{int(user_id)}".encode(), hashlib.sha256).hexdigest()[:6]


def is_owner(tag: str, user_id: int) -> bool:
    return bool(tag) and hmac.compare_digest(tag, owner_tag(user_id))


def discreet_for(chat_type: str | None) -> bool:
    """Полный вид — только в «Избранном»: там сообщение видит один владелец."""
    return chat_type != "sender"


# ── Кнопки ──────────────────────────────────────────────────────────────────

class _Ctx:
    def __init__(self, tag: str, discreet: bool):
        self.tag, self.discreet = tag, discreet

    def btn(self, text: str, view: str, key: str = "", *, style: str | None = None):
        return InlineKeyboardButton(text=text, style=style, callback_data=PanelCb(
            v=view, k=key, o=self.tag, d=int(self.discreet)).pack())


def _url(text: str, start: str = "infragram_work") -> InlineKeyboardButton:
    return InlineKeyboardButton(text=text, url=f"{BOT_URL}?start={start}")


def _markup(rows) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[r for r in rows if r])


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%H:%M UTC")


# ── Данные ──────────────────────────────────────────────────────────────────

async def read_counts(pool, uid: int):
    return await pool.fetchrow(
        """SELECT count(*) FILTER (WHERE status='running') AS running,
                  count(*) FILTER (WHERE status IN ('pending','scheduled')) AS waiting,
                  count(*) FILTER (WHERE status IN ('paused','waiting_approval')) AS attention,
                  count(*) FILTER (WHERE status='done'
                       AND finished_at > now() - interval '24 hours') AS done,
                  count(*) FILTER (WHERE status IN ('partial','failed')
                       AND finished_at > now() - interval '24 hours') AS issues
           FROM operation_queue
          WHERE owner_id=$1 AND (status IN ('running','pending','scheduled','paused','waiting_approval')
                                 OR finished_at > now() - interval '24 hours')""",
        uid,
    )


async def read_ops(pool, uid: int, group: str = "all", before: int | None = None, limit: int = _PAGE + 1):
    _, statuses = FILTERS.get(group, FILTERS["all"])
    return await pool.fetch(
        """SELECT id, op_type, status, label, done_items, total_items, pause_requested
             FROM operation_queue
            WHERE owner_id=$1 AND ($2::integer IS NULL OR id<$2)
              AND ($3::text[] IS NULL OR status=ANY($3::text[]))
            ORDER BY id DESC LIMIT $4""",
        uid, before, list(statuses) if statuses else None, limit,
    )


async def read_op(pool, uid: int, op_id: int):
    return await pool.fetchrow(
        """SELECT id, op_type, status, label, done_items, total_items, scheduled_for,
                  requires_approval, approved_at, pause_requested, retry_count, max_retries,
                  acct_wait_since, claimed_by, last_error
             FROM operation_queue WHERE owner_id=$1 AND id=$2""", uid, op_id,
    )


async def read_fleet(pool, uid: int) -> tuple[dict, list[dict]]:
    from services import account_verdict, fleet_pulse

    states = await fleet_pulse.account_states(pool, uid)
    verdicts = [account_verdict.verdict_for({"acc_status": a.get("acc_status"), "is_active": True}, a)
                for a in states]
    summary = account_verdict.summarize(verdicts)
    summary["total"] = len(states)
    busy = [a for a in states if a.get("state") != "ready"]
    return summary, busy


# ── Подписи ─────────────────────────────────────────────────────────────────

def _type_name(row) -> str:
    from bot.utils.op_names import op_name
    return op_name(row["op_type"])


def caption(row, discreet: bool) -> str:
    """Название операции. В общем чате — только тип: название пишет владелец."""
    text = _type_name(row) if discreet else str(row["label"] or "").strip() or _type_name(row)
    return text[:44]


def _progress(row) -> str:
    total, done = int(row["total_items"] or 0), int(row["done_items"] or 0)
    if not total:
        return ""
    filled = max(0, min(10, round(10 * done / total)))
    return f"{'▰' * filled}{'▱' * (10 - filled)} {done} из {total}"


def _status_line(row) -> str:
    status = op_status.normalize(row["status"])
    if status == op_status.RUNNING and row.get("pause_requested"):
        return "⏸ приостанавливается"
    return f"{op_status.icon(status)} {op_status.LABELS.get(status, 'состояние неизвестно')}"


def _int(v) -> int:
    try:
        return int(v or 0)
    except (TypeError, ValueError):
        return 0


def _head(discreet: bool) -> str:
    return "🎛 <b>Пульт Infragram</b>" + (" · <i>кнопки только для владельца</i>" if discreet else "")


def summary_line(counts) -> str:
    return (f"В работе {_int(counts['running'])} · очередь {_int(counts['waiting'])} · "
            f"ждут решения {_int(counts['attention'])} · ошибок за сутки {_int(counts['issues'])}")


def fleet_line(fleet: dict | None) -> str:
    if not fleet:
        return ""
    if not fleet.get("total"):
        return "Аккаунтов в работе нет"
    line = f"Работают {fleet.get('ok', 0)} · пауза {fleet.get('pause', 0)} · нужно действие {fleet.get('action', 0)}"
    return line + (f" · потеряны {fleet['lost']}" if fleet.get("lost") else "")


# ── Экраны ──────────────────────────────────────────────────────────────────

def home_screen(c: _Ctx, counts, fleet: dict | None):
    att, run, iss = _int(counts["attention"]), _int(counts["running"]), _int(counts["issues"])
    text = (
        f"{_head(c.discreet)}\n\n"
        "<b>Операции</b>\n"
        f"▶️ В работе: <b>{run}</b> · 🕒 в очереди: <b>{_int(counts['waiting'])}</b>\n"
        f"🔐 Ждут решения: <b>{att}</b>\n"
        f"За сутки: ✅ <b>{_int(counts['done'])}</b> · ⚠️ <b>{iss}</b>\n"
    )
    if fleet is not None:
        text += f"\n<b>Флот</b>\n{escape(fleet_line(fleet))}\n"
    text += f"\n<i>Обновлено {_now()}</i>"
    rows = [
        [c.btn(f"🔐 Ждут решения · {att}", "l", "attention", style="primary" if att else None),
         c.btn(f"▶️ В работе · {run}", "l", "active")],
        [c.btn(f"⚠️ С ошибками · {iss}", "l", "issues", style="danger" if iss else None),
         c.btn("📋 Все операции", "l", "all")],
        [c.btn("🚀 Запустить операцию", "r", style="success")],
        [c.btn("💓 Флот", "f"), c.btn("⏯ Вся очередь", "q")],
        [c.btn("🔄 Обновить", "h"), _url("🏠 Рабочий стол в боте")],
    ]
    return text, _markup(rows)


def _list_key(group: str, before: int | None = None) -> str:
    return f"{group},{before}" if before else group


def _parse_list_key(key: str) -> tuple[str, int | None]:
    group, _, cursor = (key or "all").partition(",")
    group = group if group in FILTERS else "all"
    return group, parse_id(cursor)


def list_screen(c: _Ctx, records, group: str, before: int | None):
    name = FILTERS[group][0]
    rows = [[c.btn(f"{op_status.icon(r['status'])} #{r['id']} · {caption(r, c.discreet)}",
                   "o", f"{r['id']};{group}")] for r in records[:_PAGE]]
    paging = []
    if before:
        paging.append(c.btn("« К новым", "l", group))
    if len(records) > _PAGE:
        paging.append(c.btn("Раньше »", "l", _list_key(group, records[_PAGE - 1]["id"])))
    rows.append(paging)
    tabs = [c.btn(("• " if k == group else "") + label, "l", k) for k, (label, _) in FILTERS.items()
            if k != "all"]
    rows.append(tabs[:2])
    rows.append(tabs[2:])
    rows.append([c.btn("🔄", "l", _list_key(group, before)), c.btn("🎛 Пульт", "h")])
    body = "Нажмите на операцию, чтобы открыть её карточку и действия." if records else "Здесь пусто."
    return f"{_head(c.discreet)}\n\n<b>Операции › {escape(name)}</b>\n{body}", _markup(rows)


def detail_screen(c: _Ctx, row, group: str = "all", note: str = ""):
    back = [c.btn("« К списку", "l", group), c.btn("🎛 Пульт", "h")]
    if not row:
        return f"{_head(c.discreet)}\n\nОперация не найдена.", _markup([back])
    from bot.handlers.inline_workspace import _status_hint

    op_id = int(row["id"])
    lines = [_head(c.discreet), "",
             f"<b>#{op_id} · {escape(caption(row, c.discreet))}</b>",
             _status_line(row)]
    bar = _progress(row)
    if bar:
        lines.append(bar)
    hint = _status_hint(row)
    if hint:
        lines += ["", f"<i>{escape(hint)}</i>"]
    if note:
        lines += ["", f"<b>{escape(note)}</b>"]
    acts = controls.available(row)
    buttons = [c.btn(ACTION_LABELS[a], "a", f"{a}.{op_id}.0;{group}",
                     style="danger" if a == "cancel" else ("success" if a in {"approve", "resume"} else None))
               for a in acts]
    rows = [buttons[i:i + 2] for i in range(0, len(buttons), 2)]
    rows.append([c.btn("🔄 Обновить", "o", f"{op_id};{group}"),
                 _url("📄 Подробности", f"ws_op_{op_id}")])
    rows.append(back)
    return "\n".join(lines), _markup(rows)


def confirm_screen(c: _Ctx, action: str, row, group: str):
    op_id = int(row["id"])
    text = (f"{_head(c.discreet)}\n\n<b>#{op_id} · {escape(caption(row, c.discreet))}</b>\n\n"
            + escape(CONFIRM_TEXT[action].format(id=op_id)))
    yes = {"cancel": "Да, отменить", "run_now": "Да, снять расписание"}.get(action, "Да, подтвердить")
    return text, _markup([
        [c.btn(yes, "a", f"{action}.{op_id}.1;{group}", style="danger" if action == "cancel" else "success"),
         c.btn("Нет", "o", f"{op_id};{group}")],
    ])


def fleet_screen(c: _Ctx, fleet: dict, busy: list[dict]):
    lines = [_head(c.discreet), "", "<b>💓 Флот</b>", escape(fleet_line(fleet))]
    if busy and not c.discreet:
        lines += ["", "<b>Кому нужна пауза или починка</b>"]
        for a in busy[:8]:
            tail = f" · через {a['ready_in']}" if a.get("ready_in") else ""
            lines.append(f"{escape(str(a.get('state_label') or ''))} <b>{escape(str(a.get('name') or '')[:24])}</b>"
                         f"{escape(tail)}\n   <i>{escape(str(a.get('reason') or '')[:90])}</i>")
        if len(busy) > 8:
            lines.append(f"…и ещё {len(busy) - 8}")
    elif busy:
        lines += ["", f"Не готовы к работе: <b>{len(busy)}</b>. Имена и причины видны в «Избранном» "
                      "или в боте — здесь сообщение видят все участники чата."]
    lines += ["", f"<i>Обновлено {_now()}</i>"]
    return "\n".join(lines), _markup([
        [c.btn("🔄 Обновить", "f"), _url("🩺 Пульс флота в боте", "infragram_work")],
        [c.btn("🎛 Пульт", "h")],
    ])


def queue_screen(c: _Ctx, counts, note: str = ""):
    text = (f"{_head(c.discreet)}\n\n<b>⏯ Вся очередь</b>\n"
            f"{escape(summary_line(counts))}\n\n"
            "«Пауза всего» ставит на паузу ожидающие операции, а идущие остановятся после "
            "текущего действия. «Возобновить всё» возвращает их в очередь, время запуска не меняется.")
    if note:
        text += f"\n\n<b>{escape(note)}</b>"
    return text, _markup([
        [c.btn("⏸ Пауза всего", "a", "pause_all.0.0"), c.btn("▶️ Возобновить всё", "a", "resume_all.0.0")],
        [c.btn("🔄 Обновить", "q"), c.btn("🎛 Пульт", "h")],
    ])


def parse_id(value: str) -> int | None:
    if value and value.isascii() and value.isdecimal() and len(value) <= 10:
        n = int(value)
        return n if 1 <= n <= 2_147_483_647 else None
    return None


# ── Сборка экрана по нажатию ────────────────────────────────────────────────

async def _fleet_or_none(pool, uid):
    try:
        summary, _ = await asyncio.wait_for(read_fleet(pool, uid), _TIMEOUT)
        return summary
    except Exception as exc:
        log.info("inline panel fleet unavailable: %s", type(exc).__name__)
        return None


async def render(pool, uid: int, c: _Ctx, view: str, key: str, *, bot=None,
                 inline_message_id: str = "", shared: bool = False) -> tuple[str, InlineKeyboardMarkup, str]:
    """Экран по нажатию. Третье значение — текст всплывающего ответа (или пусто)."""
    if view == "l":
        group, before = _parse_list_key(key)
        records = await asyncio.wait_for(read_ops(pool, uid, group, before), _TIMEOUT)
        return (*list_screen(c, records, group, before), "")
    if view == "o":
        ident, _, group = key.partition(";")
        op_id = parse_id(ident)
        row = await asyncio.wait_for(read_op(pool, uid, op_id), _TIMEOUT) if op_id else None
        return (*detail_screen(c, row, group if group in FILTERS else "all"), "")
    if view == "f":
        fleet, busy = await asyncio.wait_for(read_fleet(pool, uid), _TIMEOUT)
        return (*fleet_screen(c, fleet, busy), "")
    if view == "q":
        counts = await asyncio.wait_for(read_counts(pool, uid), _TIMEOUT)
        return (*queue_screen(c, counts), "")
    if view == "a":
        return await _act(pool, uid, c, key)
    if view in LAUNCH_VIEWS:
        return await _launch_view(pool, uid, c, view, key, bot=bot,
                                  inline_message_id=inline_message_id, shared=shared)
    counts = await asyncio.wait_for(read_counts(pool, uid), _TIMEOUT)
    return (*home_screen(c, counts, await _fleet_or_none(pool, uid)), "")


async def _act(pool, uid: int, c: _Ctx, key: str):
    spec, _, group = key.partition(";")
    group = group if group in FILTERS else "all"
    action, _, rest = spec.partition(".")
    ident, _, confirmed = rest.partition(".")
    if action in {"pause_all", "resume_all"}:
        fn = controls.pause_all if action == "pause_all" else controls.resume_all
        _, note = await asyncio.wait_for(fn(pool, uid), _TIMEOUT)
        counts = await asyncio.wait_for(read_counts(pool, uid), _TIMEOUT)
        return (*queue_screen(c, counts, note), note)
    op_id = parse_id(ident)
    if action not in controls.ACTIONS or not op_id:
        counts = await asyncio.wait_for(read_counts(pool, uid), _TIMEOUT)
        return (*home_screen(c, counts, None), "Кнопка устарела.")
    row = await asyncio.wait_for(read_op(pool, uid, op_id), _TIMEOUT)
    if row and action == "run_now" and action not in controls.available(row):
        return (*detail_screen(c, row, group), "Это действие уже недоступно.")
    if row and action in controls.CONFIRM and confirmed != "1":
        if action not in controls.available(row):
            return (*detail_screen(c, row, group), "Это действие уже недоступно.")
        return (*confirm_screen(c, action, row, group), "")
    if not row:
        return (*detail_screen(c, None, group), "Операция не найдена.")
    _, note = await asyncio.wait_for(controls.ACTIONS[action](pool, op_id, uid), _TIMEOUT)
    row = await asyncio.wait_for(read_op(pool, uid, op_id), _TIMEOUT)
    return (*detail_screen(c, row, group, note), note)


@router.callback_query(PanelCb.filter())
async def panel_callback(callback: CallbackQuery, callback_data: PanelCb, bot: Bot, pool=None) -> None:
    uid = callback.from_user.id
    if not is_owner(callback_data.o, uid):
        await callback.answer("Это чужой пульт. Наберите @MEXAHI3MBOT в строке сообщения, "
                              "чтобы открыть свой.", show_alert=True)
        return
    message = callback.message
    chat = getattr(message, "chat", None)
    inline_id = callback.inline_message_id or ""
    private_here = (not inline_id
                    and getattr(chat, "type", None) == "private"
                    and getattr(chat, "id", None) == uid)
    if not private_here and callback_data.v not in LAUNCH_VIEWS:
        # Сообщение вне личного чата владельца видят все участники. Снимки
        # операций и флота туда не отдаём — только действия «с этим чатом»,
        # у которых в сообщении нет приватных данных, а результат уходит во
        # всплывающем окне, видном лишь владельцу.
        await callback.answer("Список операций и флот — в личном рабочем столе Infragram, в боте.",
                              show_alert=True)
        return
    c = _Ctx(callback_data.o, bool(callback_data.d))
    try:
        if pool is None:
            raise RuntimeError("no pool")
        text, markup, note = await render(pool, uid, c, callback_data.v, callback_data.k,
                                          bot=bot, inline_message_id=inline_id, shared=not private_here)
    except Exception as exc:
        log.warning("inline panel %s failed: %s", callback_data.v, type(exc).__name__)
        await callback.answer("Не удалось загрузить экран. Ничего не изменено, попробуйте ещё раз.",
                              show_alert=True)
        return
    await callback.answer(note[:190], show_alert=bool(note) and callback_data.v in {"a", "x"})
    try:
        if inline_id:
            await bot.edit_message_text(text, inline_message_id=inline_id,
                                        reply_markup=markup, parse_mode="HTML")
        else:
            await message.edit_text(text, reply_markup=markup, parse_mode="HTML")
    except TelegramBadRequest as exc:
        if "message is not modified" not in exc.message.lower():
            raise


# ── Список результатов в строке сообщения ──────────────────────────────────

def _article(rid: str, title: str, description: str, text: str, markup: InlineKeyboardMarkup | None = None):
    return InlineQueryResultArticle(
        id=rid[:64], title=title[:120], description=description[:200],
        input_message_content=InputTextMessageContent(
            message_text=text, parse_mode="HTML", link_preview_options=LinkPreviewOptions(is_disabled=True)),
        reply_markup=markup or _markup([[_url("Открыть личный рабочий стол")]]),
    )


_OPS_WORDS = ("оп", "операц", "очеред", "задач")
_FLEET_WORDS = ("флот", "акк", "аккаунт")
_ATT_WORDS = ("жд", "реш", "подтв", "пауз")
_ISSUE_WORDS = ("ошиб", "упал", "сбо", "провал")


def _intent(query: str) -> tuple[str, int | None]:
    q = query.strip().casefold().lstrip("#").removeprefix("op:").strip()
    if not q:
        return "home", None
    ident = parse_id(q)
    if ident:
        return "op", ident
    if q.startswith(_FLEET_WORDS):
        return "fleet", None
    if q.startswith(_ATT_WORDS):
        return "attention", None
    if q.startswith(_ISSUE_WORDS):
        return "issues", None
    if q.startswith(_OPS_WORDS):
        return "ops", None
    return "search", None


async def build_results(pool, uid: int, query: str, chat_type: str | None):
    """Живой список для строки сообщения. Пустой список — запрос не про пульт."""
    if chat_type != "sender":
        # Сообщение в общем чате видят все участники, поэтому обе карточки не
        # зависят ни от запроса, ни от данных рабочего стола и ничего не читают
        # из базы. Первая запускает действия «с этим чатом» (в её тексте нет ни
        # операций, ни флота, ни названий — только кнопки; результат виден лишь
        # владельцу), вторая ведёт в личный рабочий стол за остальным.
        c = _Ctx(owner_tag(uid), True)
        launch_text, launch_markup = launcher_screen(c, None, here=True)
        return [
            _article("igp-launch-here", "🎯 Действия флотом с этим чатом",
                     "Вступить, покинуть, собрать участников — прямо здесь, без данных в чате",
                     launch_text, launch_markup),
            _article("igp-private-workspace", "🎛 Открыть свой Infragram",
                     "Операции, аккаунты и настройки — в личном рабочем столе",
                     "<b>Infragram</b>\n\nОперации, аккаунты и настройки доступны в личном рабочем столе."),
        ]
    c = _Ctx(owner_tag(uid), False)
    intent, ident = _intent(query)
    results = []
    if intent == "op":
        row = await asyncio.wait_for(read_op(pool, uid, ident), _TIMEOUT)
        if row:
            text, _ = detail_screen(c, row)
            results.append(_article(f"igp-op-{row['id']}", f"#{row['id']} · {caption(row, False)}",
                                    _status_line(row) + (" · " + _progress(row) if _progress(row) else ""),
                                    text))
        return results
    counts, fleet_data = await asyncio.gather(
        asyncio.wait_for(read_counts(pool, uid), _TIMEOUT),
        _fleet_full_or_none(pool, uid) if intent in {"home", "fleet"} else _none(),
    )
    fleet = fleet_data[0] if fleet_data else None
    if intent in {"home", "fleet"}:
        if intent == "home":
            text, _ = home_screen(c, counts, fleet)
            results.append(_article("igp-home", "🎛 Снимок Infragram для Избранного",
                                    summary_line(counts), text))
        if fleet_data:
            text, _ = fleet_screen(c, *fleet_data)
            results.append(_article("igp-fleet", "💓 Флот", fleet_line(fleet), text))
    groups = {"home": ("attention", "active", "issues"), "ops": ("all",), "attention": ("attention",),
              "issues": ("issues",), "fleet": (), "search": ("all",)}[intent]
    seen: set[int] = set()
    for group in groups:
        records = await asyncio.wait_for(
            read_ops(pool, uid, group, limit=30 if intent == "search" else _PAGE + 1), _TIMEOUT)
        if intent == "search":
            needle = query.strip().casefold()
            records = [r for r in records if needle in caption(r, False).casefold()
                       or needle in str(r["op_type"] or "").casefold()]
        if intent == "home" and records:
            lines = [
                f"• #{r['id']} · {escape(caption(r, False))} · {_status_line(r)}"
                for r in records[:_PAGE]
            ]
            text = (
                f"<b>Снимок очереди › {escape(FILTERS[group][0])}</b>\n"
                + "\n".join(lines) + "\n\nДействия доступны в личном рабочем столе."
            )
            results.append(_article(f"igp-list-{group}", f"📋 {FILTERS[group][0]}: {len(records[:_PAGE])}"
                                    + ("+" if len(records) > _PAGE else ""),
                                    "Снимок. Действия в личном рабочем столе", text))
        for r in records[:_PAGE]:
            if r["id"] in seen:
                continue
            seen.add(r["id"])
            text, _ = detail_screen(c, r, group)
            bar = _progress(r)
            results.append(_article(f"igp-op-{r['id']}", f"{op_status.icon(r['status'])} #{r['id']} · "
                                    f"{caption(r, False)}", _status_line(r) + (f" · {bar}" if bar else ""),
                                    text))
    return results[:30]


async def _none():
    return None


async def _fleet_full_or_none(pool, uid):
    try:
        return await asyncio.wait_for(read_fleet(pool, uid), _TIMEOUT)
    except Exception as exc:
        log.info("inline panel fleet unavailable: %s", type(exc).__name__)
        return None


# ── Быстрый запуск на цель в чате ──────────────────────────────────────────

def _tkey(target) -> str:
    """Цель в кнопке: юзернейм или «голый» id чата (юзернейм цифрой не начинается)."""
    who = target.username or str(target.chat or "")
    return f"{who}.{target.post or ''}"


def _parse_tkey(key: str):
    from services.chat_quick_launch import Target, parse_target

    name, _, post = key.partition(".")
    if name.isascii() and name.isdecimal() and 0 < len(name) <= 15:
        return Target(chat=int(name), post=parse_id(post))
    base = parse_target("@" + name) if name else None
    if not base:
        return None
    return Target(base.username, parse_id(post)) if post else base


def _parse_op_key(key: str):
    """«vw1.name.123» → (QuickOp, индекс размера, Target)."""
    from services.chat_quick_launch import QUICK_OPS

    code_idx, _, rest = key.partition(".")
    op = QUICK_OPS.get(code_idx[:2])
    idx = int(code_idx[2]) if len(code_idx) == 3 and code_idx[2] in "012" else -1
    return op, idx, _parse_tkey(rest)


def _fits(c: _Ctx, view: str, key: str) -> bool:
    return len(PanelCb(v=view, k=key, o=c.tag, d=int(c.discreet)).pack().encode()) <= 64


def launcher_screen(c: _Ctx, target, own: list | None = None, *, here: bool = False):
    from services.chat_quick_launch import ops_for

    head = f"{_head(c.discreet)}\n\n<b>🚀 Действия флотом</b>\n"
    if not target:
        if here:
            text = head + ("Пульт отправлен в этот чат. Нажмите «🎯 Этот чат» — бот узнает его сам, "
                           "и откроются действия: вступить, покинуть, разобрать участников и другие.")
        else:
            text = head + ("Выберите цель: «🎯 Этот чат» — тот, где лежит пульт, свой канал из списка "
                           "или любой другой: <code>@MEXAHI3MBOT запуск @канал</code>, для поста — "
                           "<code>@MEXAHI3MBOT t.me/канал/123</code>.")
        rows = [[c.btn("🎯 Этот чат", "t", style="primary")]]
        if own:
            picks = [c.btn(t.ref, "r", _tkey(t)) for t in own if _fits(c, "c", f"vw0.{_tkey(t)}")]
            rows += [picks[i:i + 2] for i in range(0, len(picks), 2)]
        rows.append([InlineKeyboardButton(text="✍️ Другая цель", switch_inline_query_current_chat="запуск @")])
        rows.append([c.btn("🎛 Пульт", "h")])
        return text, _markup(rows)
    text = head + f"Цель: <b>{escape(target.title)}</b>\n"
    if not target.ref:
        text += ("\nСсылку на этот чат узнать не удалось: бота в нём нет, и среди ваших каналов его тоже нет. "
                 "Добавьте бота в чат (права не нужны) и нажмите «🎯 Этот чат» ещё раз, "
                 "или назовите чат в строке: <code>@MEXAHI3MBOT запуск @чат</code>.")
        return text, _markup([
            [c.btn("🎯 Проверить ещё раз", "t", style="primary")],
            [InlineKeyboardButton(text="✍️ Указать @чат", switch_inline_query_current_chat="запуск @")],
            [c.btn("🎛 Пульт", "h")],
        ])
    text += "\nВыберите действие. Перед постановкой в очередь будет подтверждение."
    if not target.post:
        text += "\n\n<i>Для просмотров и реакций вставьте в строку ссылку на конкретный пост.</i>"
    buttons = [c.btn(op.title, "s", f"{op.code}.{_tkey(target)}") for op in ops_for(target)
               if _fits(c, "c", f"{op.code}0.{_tkey(target)}")]
    rows = [buttons[i:i + 2] for i in range(0, len(buttons), 2)]
    rows.append([c.btn("« Другая цель", "r"), c.btn("🎛 Пульт", "h")])
    return text, _markup(rows)


def size_screen(c: _Ctx, op, target):
    from services.chat_quick_launch import _sizes, size_label

    text = (f"{_head(c.discreet)}\n\n<b>{escape(op.title)}</b>\nЦель: <b>{escape(target.title)}</b>\n\n"
            + ("Сколько аккаунтов задействовать?" if op.uses_accounts else "Сколько участников собрать?"))
    row = [c.btn(size_label(op, i), "c", f"{op.code}{i}.{_tkey(target)}") for i in range(len(_sizes(op)))]
    return text, _markup([row, [c.btn("« Назад", "r", _tkey(target)), c.btn("🎛 Пульт", "h")]])


def launch_confirm_screen(c: _Ctx, op, idx: int, target):
    from services.chat_quick_launch import describe

    text = (f"{_head(c.discreet)}\n\n<b>Подтвердите запуск</b>\n\n{escape(describe(op, target, idx))}\n\n"
            "Операция встанет в общую очередь: её можно будет приостановить или отменить из этого пульта.")
    return text, _markup([
        [c.btn("🚀 Запустить", "x", f"{op.code}{idx}.{_tkey(target)}", style="success"),
         c.btn("Нет", "s", f"{op.code}.{_tkey(target)}")],
    ])


def launched_screen(c: _Ctx):
    """Нейтральный итог запуска для общего чата: без номера и названия операции."""
    text = (f"{_head(c.discreet)}\n\n<b>✅ Операция поставлена в очередь</b>\n\n"
            "Номер и ход операции — в личном рабочем столе Infragram, в боте. "
            "Там же её можно приостановить или отменить.")
    return text, _markup([
        [c.btn("🔄 Ещё действие с этим чатом", "t", style="primary")],
        [c.btn("🎯 Другая цель", "r")],
    ])


async def _launch_view(pool, uid: int, c: _Ctx, view: str, key: str, *, bot=None,
                       inline_message_id: str = "", shared: bool = False):
    from services import chat_quick_launch as quick

    if view == "t":
        bare = quick.chat_from_inline_message_id(inline_message_id)
        if not bare or bot is None:
            return (*launcher_screen(c, None, here=shared), "Здесь чат не определить: это личная переписка. "
                    "Назовите цель в строке сообщения.")
        target = await asyncio.wait_for(quick.resolve_chat(bot, pool, uid, bare), _TIMEOUT)
        return (*launcher_screen(c, target), "")
    if view == "r":
        target = _parse_tkey(key) if key else None
        own = None
        # Список своих каналов — это приватные данные рабочего стола; в общий
        # чат его кнопками не выводим, там цель задают «Этим чатом» или строкой.
        if not target and not shared:
            try:
                own = await asyncio.wait_for(quick.own_targets(pool, uid), _TIMEOUT)
            except Exception as exc:
                log.info("inline panel own targets unavailable: %s", type(exc).__name__)
        return (*launcher_screen(c, target, own, here=shared and not target), "")
    # «s» несёт код без размера («vw.name.123»), остальные — с размером («vw1.name.123»).
    op, idx, target = _parse_op_key(key[:2] + "0" + key[2:] if view == "s" else key)
    if not op or not target or (op.needs_post and not target.post):
        return (*launcher_screen(c, None), "Кнопка устарела, выберите цель заново.")
    if view == "s":
        return (*size_screen(c, op, target), "")
    if idx < 0:
        return (*size_screen(c, op, target), "")
    if target.chat and not target.username and bot is not None:
        target = await asyncio.wait_for(quick.resolve_chat(bot, pool, uid, target.chat, target.post), _TIMEOUT)
    if view == "c":
        return (*launch_confirm_screen(c, op, idx, target), "")
    op_id, note = await asyncio.wait_for(quick.launch(pool, uid, op, target, idx), 10)
    if not op_id:
        return (*launcher_screen(c, target), note)
    if shared:
        # В общем чате карточку операции (её номер, название, прогресс) не
        # показываем: номер уходит владельцу во всплывающем окне, а сообщение
        # остаётся без приватных данных.
        return (*launched_screen(c), note)
    row = await asyncio.wait_for(read_op(pool, uid, op_id), _TIMEOUT)
    return (*detail_screen(c, row, "active", note), note)


def results_button(_query: str):
    """Open the private bot before launching an authenticated workcenter.

    Telegram does not send WebAppInitData to a Web App launched directly from
    inline mode. A Bot API start_parameter is only a route, not a credential:
    the private chat supplies a normal web_app button for Telegram sign-in.
    """
    from aiogram.types import InlineQueryResultsButton

    return InlineQueryResultsButton(
        text="🎛 Разделы Infragram · через бота",
        start_parameter="share_ops",
    )

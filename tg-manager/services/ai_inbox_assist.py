"""ИИ в переписке оператора: черновик ответа, сводка разговора и тип входящего.

ЗАЧЕМ. В «Входящих» оператор видел ленту сообщений со всех аккаунтов, ботов и
релея, но отвечал и разбирался сам. У лидеров рынка в мессенджерах (respond.io,
Intercom) оператор в один тап получает черновик ответа, сводку длинного
разговора и метку входящего: спрашивает цену, жалуется, готов купить.

Что здесь:
  • classify_text — тип последнего входящего по фразам. ЧИСТАЯ, мгновенная,
    работает без ключей ИИ и служит запасным путём, если модель не ответила;
  • classify      — локальные правила, без отправки переписки модели;
  • draft_reply   — черновик ответа оператору: в окно ответа, а не клиенту.
    Отправляет всегда человек;
  • summarize     — сводка разговора в 2–4 строки и что ждёт клиент.

Смешанные входящие содержат личную переписку и не имеют доказанного разрешения
на передачу отдельных полей. Черновик и сводка используют существующие локальные
правила. Внешние модели не получают исходные сообщения, память или контекст.
"""
from __future__ import annotations

import logging
import re
from datetime import timezone
from typing import Optional

log = logging.getLogger(__name__)

INTENTS = ("ready_to_buy", "price", "complaint", "question", "other")
INTENT_LABELS = (("ready_to_buy", "Готов купить"), ("price", "Спрашивает цену"),
                 ("complaint", "Жалоба"), ("question", "Вопрос"), ("other", "Другое"))

# Порядок важен: «где мой заказ, деньги верните» — жалоба, а не покупка.
_RULES = (
    ("complaint", r"жалоб|верните|возврат|обман|не\s+пришл|не\s+работает|ужасн|отвратит|"
                  r"разочаров|кошмар|недовол|претензи|refund|scam|не\s+доставил|сломал"),
    ("ready_to_buy", r"беру|возьму|оформ|закаж|хочу\s+(?:купить|заказать)|куплю|"
                     r"как\s+(?:оплатить|купить)|давайте|готов\w*\s+(?:купить|оплатить)|"
                     r"реквизит|счёт|счет\b|оплачу"),
    ("price", r"сколько\s+стоит|цен[аыуе]|стоимост|почём|почем|прайс|за\s+сколько|"
              r"сколько\s+будет|скидк|дорого|price|cost"),
    ("question", r"\?|как\s|где\s|когда\s|можно\s+ли|есть\s+ли|подскажите|какой|какая|какие"),
)
_RULES_RE = tuple((label, re.compile(rx, re.I)) for label, rx in _RULES)

_PRIVATE_REASON = "Переписка обработана локально: передача этих данных внешним моделям не разрешена."


def intent_label(intent: str) -> str:
    return dict(INTENT_LABELS).get(intent or "", "")


def classify_text(text: str) -> str:
    """Тип входящего по фразам. ЧИСТАЯ."""
    t = (text or "").strip()
    if not t:
        return "other"
    for label, rx in _RULES_RE:
        if rx.search(t):
            return label
    return "other"


def label_threads(threads: list[dict]) -> list[dict]:
    """Метка типа входящего на каждом ждущем разговоре списка. ЧИСТАЯ.

    В списке — фразами: мгновенно и без расхода лимита ИИ на каждый из сотни
    разговоров. В открытом разговоре тип также определяется локальными правилами. Ответили — метка не нужна: человек уже не ждёт."""
    for t in threads or []:
        if t.get("waiting"):
            intent = classify_text(t.get("last_text") or "")
            if intent != "other":
                t["intent"], t["intent_label"] = intent, intent_label(intent)
    return threads


# Деньги вперёд, но не поверх забытых. Порядок очереди ждущих: сначала те,
# кто ждёт дольше суток (их и теряют по-настоящему), затем те, в чьих словах
# слышны деньги, и только потом остальные — внутри каждой группы первым тот,
# кто ждёт дольше.
MONEY_INTENTS = ("ready_to_buy", "price")


def queue_rank(thread: dict) -> int:
    """Группа разговора в очереди ждущих: меньше — выше. ЧИСТАЯ."""
    if (thread or {}).get("overday"):
        return 0
    return 1 if (thread or {}).get("intent") in MONEY_INTENTS else 2


def money_first(threads: list[dict]) -> list[dict]:
    """Очередь ждущих: забытые, потом деньги, потом остальные. ЧИСТАЯ.

    Было «кто ждёт дольше всех — сверху», и человек, написавший «беру,
    давайте счёт» двадцать минут назад, стоял ниже вчерашнего «а подскажите,
    у вас как вообще». Деньги ждали за шумом.

    Порядок внутри групп не меняется: список приходит уже отсортированным по
    длительности ожидания, а сортировка в Python устойчива.
    """
    return sorted(threads or [], key=queue_rank)


def _last_incoming(messages: list[dict]) -> str:
    for m in reversed(messages or []):
        if m.get("direction") == "in" and (m.get("text") or "").strip():
            return m["text"]
    return ""


def _validate_messages(messages: list[dict]) -> None:
    if not isinstance(messages, list) or any(
        not isinstance(m, dict) or m.get("direction") not in ("in", "out")
        or (m.get("text") is not None and not isinstance(m.get("text"), str))
        for m in messages
    ):
        raise ValueError("Invalid inbox messages")


def parse_intent(raw: Optional[str]) -> Optional[str]:
    """Метка из ответа модели или None, если модель ответила не по формату."""
    t = (raw or "").strip().lower()
    for label in INTENTS:
        if re.search(rf"\b{label}\b", t):
            return label
    return None


async def classify(messages: list[dict], *, owner_id: Optional[int] = None) -> dict:
    """Classify locally; no raw message or identifier reaches a provider."""
    _validate_messages(messages)
    intent = classify_text(_last_incoming(messages))
    return {"intent": intent, "label": intent_label(intent), "by": "rules"}


def reply_account_id(messages: list[dict]) -> Optional[int]:
    """Аккаунт флота, на который человек написал последним. ЧИСТАЯ.

    Отвечать ему будут этим же аккаунтом, значит и черновик — его голосом."""
    for m in reversed(messages or []):
        if m.get("direction") == "in" and m.get("account_id"):
            try:
                return int(m["account_id"])
            except (TypeError, ValueError):
                return None
    return None


async def draft_reply(messages: list[dict], *, owner_id: Optional[int] = None,
                      business: str = "", persona: str = "",
                      strategy: str = "", knowledge: Optional[dict] = None) -> dict:
    """Existing local draft, never forward mixed/private Inbox material.

    The signature remains compatible; arbitrary business/persona/strategy text
    is not forwarded. Only the owner's local FAQ/prices feed the rules.
    """
    _validate_messages(messages)
    last = _last_incoming(messages)
    if not last:
        return {"draft": None, "reason": "В разговоре нет сообщения клиента, на которое отвечать"}
    from services import dialog_rules
    kb = knowledge or {}
    text, basis = dialog_rules.draft(
        last, classify_text(last), faqs=kb.get("faqs"), products=kb.get("products"),
        currency=kb.get("currency") or "")
    return {"draft": text, "reason": _PRIVATE_REASON, "by": "rules", "privacy_blocked": True,
            "note": f"{_PRIVATE_REASON} Без ИИ: {basis}"}


async def summarize(messages: list[dict], *, owner_id: Optional[int] = None, tz=None) -> dict:
    """Existing local extractive summary for the authenticated owner."""
    _validate_messages(messages)
    if not any((m.get("text") or "").strip() for m in messages):
        return {"summary": None, "reason": "Сообщений нет — сводить нечего"}
    from services import dialog_rules
    return {"summary": dialog_rules.summary(messages[-60:], tz or timezone.utc),
            "reason": _PRIVATE_REASON, "note": _PRIVATE_REASON, "by": "rules",
            "privacy_blocked": True}


async def _reply_context(pool, owner_id: int, thread: dict, peer_id: Optional[int] = None):
    """(голос аккаунта | None, стратегия, подпись состояния) для черновика.

    Связка трёх модулей в одном ответе: голос — из «Профилей» (персона
    аккаунта, на который написал человек, с её памятью), стратегия — из
    «Модели поведения» (состояние человека и что с ним делать). Всё fail-open:
    без них черновик пишется, как раньше.

    `peer_id` — Telegram-id человека: если персона уже говорила с ним (в
    чатах прогрева), черновик пишется как знакомому (persona_peers)."""
    voice = None
    acc = reply_account_id(thread.get("messages") or [])
    if acc:
        try:
            from services import persona_voice as _pv
            last_in = next((m.get("text") or "" for m in reversed(thread.get("messages") or [])
                            if m.get("direction") == "in"), "")
            v = await _pv.load(pool, acc, context=last_in,
                               peers=[int(peer_id)] if peer_id else None)
            voice = v if v.persona is not None else None
        except Exception:  # noqa: BLE001
            log.warning("inbox draft: voice unavailable")
    strategy = label = ""
    cid = thread.get("contact_id")
    if cid:
        try:
            from services import virtual_layer as _vl
            st = await _vl.get_state(pool, int(owner_id), _vl.USER, cid)
            if st:
                eff = _vl.effective(st)
                value = (eff or {}).get("value") if isinstance(eff, dict) else None
                value = value or st.get("value")
                g = _vl.state_guide(value)
                if g.get("meaning"):
                    strategy = f"{g['meaning']} {g.get('action') or ''}".strip()
                    label = _vl.VALUE_LABEL.get(value, "") or ""
        except Exception:  # noqa: BLE001
            log.warning("inbox draft: contact state unavailable")
    return voice, strategy, label


async def load_knowledge(pool, owner_id: int, messages: list[dict]) -> dict:
    """База знаний и прайс того продавца, которому писал человек.

    Продавцов у владельца бывает несколько, с разными товарами: берём того,
    что назначен боту из переписки, а без него — единственного. Не ясно, чей
    это клиент, — пусто: чужая цена в черновике хуже заготовки."""
    from services import bot_sales_persona as sp
    try:
        # Local catalog selection needs no payment/configuration columns.
        personas = [dict(row) for row in await pool.fetch(
            "SELECT id, bot_id, currency FROM bot_sales_personas "
            "WHERE owner_id=$1 ORDER BY created_at DESC", int(owner_id))]
        bots = {int(m["bot_id"]) for m in messages or [] if m.get("bot_id")}
        mine = [p for p in personas if p.get("bot_id") and int(p["bot_id"]) in bots] or personas
        if len(mine) != 1:
            return {}
        pid = int(mine[0]["id"])
        return {"faqs": await sp.list_faq(pool, pid, active_only=True),
                "products": await sp.list_products(pool, pid, active_only=True),
                "currency": sp.catalog_currency(mine[0])}
    except Exception:  # noqa: BLE001 - без базы знаний остаётся заготовка
        log.warning("inbox draft: knowledge unavailable")
        return {}


def setup_routes(app, pool) -> None:
    """POST /api/miniapp/inbox/{peer}/ai-draft и /ai-summary.

    POST сохранён как прежняя явная команда оператора; внешняя модель не вызывается."""
    from services import unified_inbox as _ui
    from services import owner_reason as _owner_reason
    from services.mini_app_api import _err, _get_uid, _json_resp, log as _log

    def _peer(request):
        try:
            v = int(request.match_info["peer_user_id"])
        except (KeyError, ValueError):
            return None
        return v if v > 0 else None

    async def _thread(request):
        uid = _get_uid(request)
        if not uid:
            return None, None, _err("Unauthorized", 401)
        pid = _peer(request)
        if not pid:
            return None, None, _err("Неверный собеседник", 400)
        thread = await _ui.get_thread(pool, uid, pid, limit=200)
        return uid, thread, None

    async def ai_draft(request):
        try:
            uid, thread, err = await _thread(request)
            if err is not None:
                return err
            msgs = thread["messages"]
            _validate_messages(msgs)
            knowledge = await load_knowledge(pool, uid, msgs) if _last_incoming(msgs) else None
            out = await draft_reply(msgs, owner_id=uid, knowledge=knowledge)
            out["intent"] = await classify(msgs, owner_id=uid)
            return _json_resp(out)
        except Exception as exc:
            _log.warning("inbox ai_draft code=%s", _owner_reason.classify(exc).code)
            return _owner_reason.response(
                exc, fallback="Черновик ответа не составлен.")

    async def ai_summary(request):
        try:
            uid, thread, err = await _thread(request)
            if err is not None:
                return err
            msgs = thread["messages"]
            _validate_messages(msgs)
            from services.crm_promises import owner_tz
            out = await summarize(msgs, owner_id=uid, tz=await owner_tz(pool, uid))
            out["intent"] = await classify(msgs, owner_id=uid)
            return _json_resp(out)
        except Exception as exc:
            _log.warning("inbox ai_summary code=%s", _owner_reason.classify(exc).code)
            return _owner_reason.response(
                exc, fallback="Пересказ переписки не составлен.")

    app.router.add_post("/api/miniapp/inbox/{peer_user_id}/ai-draft", ai_draft)
    app.router.add_post("/api/miniapp/inbox/{peer_user_id}/ai-summary", ai_summary)

    async def telegram_compose(request):
        from services.telegram_ai_compose import handle
        return await handle(request, pool, vault=False)

    app.router.add_post("/api/miniapp/inbox/{peer_user_id}/telegram-compose", telegram_compose)

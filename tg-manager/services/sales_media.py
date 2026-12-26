"""Фото, чек, голосовое и контакт клиента: продавец больше не молчит в ответ.

ЗАЧЕМ. Бот-продавец читал только текст. Клиент по просьбе самого бота
присылал скриншот оплаты — и не получал ничего, а владелец о чеке не знал.
Так же пропадали голосовые, фото «вот такой хочу» и номер, отправленный
кнопкой «Поделиться контактом».

Теперь контакт и геоточка становятся обычной репликой и попадают в заказ, а
файл уходит человеку в главного бота, клиент же слышит, что его увидели.
Голосовое сначала расшифровывается, а в фото ищется товар из прайса
(services/sales_senses); человеку уходит то, с чем бот не справился. Оплаченным
по присланному чеку ничего не отмечается: это решает человек.
"""
from __future__ import annotations

import json
import logging
import re

log = logging.getLogger(__name__)

MAX_BYTES = 10 * 1024 * 1024
# вид: (метод Bot API, поле, имя файла, как назвать человеку)
KINDS = {
    "photo": ("sendPhoto", "photo", "photo.jpg", "фото"),
    "document": ("sendDocument", "document", "file", "файл"),
    "voice": ("sendVoice", "voice", "voice.ogg", "голосовое сообщение"),
    "video_note": ("sendVideoNote", "video_note", "video.mp4", "видеосообщение"),
    "video": ("sendVideo", "video", "video.mp4", "видео"),
    "audio": ("sendAudio", "audio", "audio.mp3", "аудио"),
}


def as_text(msg: dict) -> str:
    """Контакт или геоточка → реплика клиента. ЧИСТАЯ.

    Чужую визитку (не самого клиента) его номером не считаем."""
    c = msg.get("contact")
    if isinstance(c, dict) and c.get("phone_number"):
        own = (msg.get("from") or {}).get("id")
        if c.get("user_id") and own and int(c["user_id"]) == int(own):
            digits = re.sub(r"\D", "", str(c["phone_number"]))
            return f"Мой телефон: +{digits}" if digits else ""
        return ""
    loc = msg.get("location")
    if isinstance(loc, dict) and loc.get("latitude") is not None:
        place = msg.get("venue") or {}
        name = " ".join(str(place.get(k) or "") for k in ("title", "address")).strip()
        point = f"https://maps.google.com/?q={loc['latitude']},{loc['longitude']}"
        return f"Моя геопозиция: {name + ' ' if name else ''}{point}"
    return ""


def media_of(msg: dict) -> tuple[str, str, int] | None:
    """(вид, file_id, размер) вложения или None. ЧИСТАЯ."""
    for kind in KINDS:
        m = msg.get(kind)
        if kind == "photo" and isinstance(m, list) and m:
            m = m[-1]
        if isinstance(m, dict) and m.get("file_id"):
            return kind, str(m["file_id"]), int(m.get("file_size") or 0)
    return None


def reply_text(kind: str, *, awaiting_payment: bool, handed_off: bool) -> str:
    """Что слышит клиент. Пусто — диалог ведёт человек, бот молчит. ЧИСТАЯ."""
    if handed_off:
        return ""
    if kind in ("voice", "video_note", "audio"):
        return ("Передал ваше сообщение коллеге: сам я его не расслышал. "
                "Если напишете текстом, отвечу сразу.")
    if awaiting_payment and kind in ("photo", "document"):
        return "Спасибо, получил! Передал на проверку оплаты, напишем, как только подтвердим."
    return "Спасибо, получил и передал коллеге. Напишите, пожалуйста, что вас интересует?"


def _already_said(history, text: str) -> bool:
    """Бот только что сказал это же, а клиент с тех пор присылал лишь файлы. ЧИСТАЯ."""
    if isinstance(history, str):
        history = json.loads(history or "[]")
    for turn in reversed(history or []):
        if turn.get("role") == "assistant":
            return turn.get("content") == text
        if not str(turn.get("content") or "").startswith("[клиент прислал"):
            return False
    return False


async def download(http, token: str, file_id: str, size: int = 0) -> tuple[bytes, str] | None:
    """(содержимое, имя файла) вложения или None: слишком большой, не отдался."""
    import aiohttp
    from services import bot_api
    from services.token_vault import decrypt_token
    if size > MAX_BYTES:
        return None
    info = await bot_api._call(http, token, "getFile", file_id=file_id)
    path = str(((info or {}).get("result") or {}).get("file_path") or "")
    if not re.fullmatch(r"[A-Za-z0-9_\-./]+", path) or ".." in path:
        return None
    url = f"https://api.telegram.org/file/bot{decrypt_token(token)}/{path}"
    data = bytearray()
    async with http.get(url, allow_redirects=False, timeout=aiohttp.ClientTimeout(total=30)) as r:
        if r.status != 200:
            return None
        async for chunk in r.content.iter_chunked(65536):
            data.extend(chunk)
            if len(data) > MAX_BYTES:
                return None
    return bytes(data), path.rsplit("/", 1)[-1]


async def _copy_to(http, shop_token: str, main_token: str, person: int, kind: str,
                   file_id: str, size: int, caption: str) -> bool:
    """Файл из бота точки — человеку в главного бота. file_id у каждого бота
    свой, поэтому файл скачивается и отправляется заново."""
    import aiohttp
    from services import bot_api
    got = await download(http, shop_token, file_id, size)
    if not got:
        return False
    method, field, fname, _ = KINDS[kind]
    form = aiohttp.FormData()
    form.add_field("chat_id", str(int(person)))
    if kind != "video_note":
        form.add_field("caption", caption[:1000])
    form.add_field(field, got[0], filename=got[1] or fname)
    async with http.post(bot_api.api_url(main_token, method), data=form,
                         timeout=aiohttp.ClientTimeout(total=60)) as r:
        answer = await r.json()
    return bool(isinstance(answer, dict) and answer.get("ok"))


async def intake(pool, http, token: str, bot_id: int, owner_id: int, chat_id: int,
                 msg: dict, bot_row: dict | None) -> str:
    """Вложение клиента. Возвращает реплику для обычного хода продавца (контакт,
    геоточка, расшифровка голосового, подпись к файлу) или пусто: отвечать
    больше не на что."""
    from services import bot_sales_persona as bsp
    text, media = as_text(msg), media_of(msg)
    caption = str(msg.get("caption") or "").strip()
    if not (text or media) or (msg.get("chat") or {}).get("type", "private") != "private":
        return caption
    persona = await bsp.get_persona_for_bot(pool, bot_id)
    if not persona or not persona.get("is_active") or int(persona["owner_id"]) != int(owner_id):
        return caption
    if text:
        return text
    dialog = await bsp.get_or_create_dialog(pool, bot_id, chat_id, owner_id, persona["id"])
    seen = ""
    if not dialog.get("handed_off"):
        from services import sales_senses
        # Голосовое — такая же реплика, как набранная (services/sales_senses).
        words = await sales_senses.hear(http, token, int(owner_id), media,
                                        int((msg.get(media[0]) or {}).get("duration") or 0)) \
            if media[0] in sales_senses.VOICE_KINDS else None
        if words:
            return words
        if media[0] == "photo" and not await _awaiting_payment(pool, bot_id, chat_id, owner_id):
            hits, seen = await sales_senses.look(pool, http, token, int(owner_id), persona, media, caption)
            if hits:
                from services import bot_api
                reply = sales_senses.reply_text(hits, persona)
                await bot_api._call(http, token, "sendMessage", chat_id=int(chat_id), text=reply,
                                    reply_markup=sales_senses.markup(hits) if persona.get("can_take_orders", True)
                                    else None)
                await bsp.append_turn(pool, dialog["id"], f"[клиент прислал фото] {caption}".strip(), reply)
                return ""
    if dialog.get("handed_off"):
        # Голос клиента в работу: человеку — расшифровка, суть и черновик
        # ответа (services/voice_to_work), и только по включению владельца.
        try:
            from services import voice_to_work as _vtw
            await _vtw.handle(pool, http, token, bot_id=bot_id, owner_id=int(owner_id),
                              chat_id=int(chat_id), msg=msg, dialog=dialog,
                              persona=persona, media=media)
        except Exception:
            log.warning("sales_media: голос в работу не разобран bot=%s", bot_id,
                        exc_info=True)
    await _pass_file(pool, http, token, bot_id, owner_id, chat_id, msg, bot_row, persona, media,
                     seen=seen, quiet=bool(caption))
    return caption


async def _awaiting_payment(pool, bot_id: int, chat_id: int, owner_id: int):
    """Подтверждённый неоплаченный заказ: фото сейчас — скорее всего чек."""
    return await pool.fetchval(
        "SELECT id FROM bot_sales_orders WHERE bot_id=$1 AND customer_chat_id=$2 AND owner_id=$3 "
        "AND status='confirmed' AND paid_at IS NULL ORDER BY created_at DESC LIMIT 1",
        int(bot_id), int(chat_id), int(owner_id))


async def _pass_file(pool, http, token: str, bot_id: int, owner_id: int, chat_id: int,
                     msg: dict, bot_row: dict | None, persona: dict, media: tuple, *,
                     seen: str = "", quiet: bool = False) -> None:
    """Файл клиента — людям, клиенту — ответ, что его увидели.

    seen — что на фото разглядела модель; quiet — у файла есть подпись, и на неё
    ответит сам продавец."""
    from services import bot_api, sales_desk, sales_team
    from services import bot_sales_persona as bsp
    kind, file_id, size = media
    label = KINDS[kind][3]
    dialog = await bsp.get_or_create_dialog(pool, bot_id, chat_id, owner_id, persona["id"])
    order = await _awaiting_payment(pool, bot_id, chat_id, owner_id)
    await bsp.record_customer_message(pool, dialog["id"], f"[клиент прислал {label}]")
    user = msg.get("from") or {}
    summary = f"Клиент прислал {label}."
    if order and kind in ("photo", "document"):
        summary += f" Возможно, это чек по заказу №{order}: проверьте оплату."
    if seen:
        summary += f" На фото: {seen[:200]}"
    main = sales_desk._main_token()
    people = await sales_team.recipients(pool, int(owner_id), "message",
                                         assigned_user_id=dialog.get("assigned_user_id"))
    copied = 0
    for person in people if main else []:
        try:
            copied += await _copy_to(http, token, main, person, kind, file_id, size,
                                     f"{sales_desk.who(user, chat_id)}: {summary}")
        except Exception:
            log.warning("sales_media: файл не ушёл человеку bot=%s", bot_id, exc_info=True)
    if not copied:
        summary += " Сам файл переслать не удалось: откройте переписку с ботом точки."
    told = await sales_desk.notify_staff(
        pool, http, owner_id=int(owner_id), bot_id=int(bot_id), chat_id=int(chat_id),
        kind="message" if dialog.get("handed_off") else "media", from_user=user, summary=summary,
        bot_row=bot_row, assigned_user_id=dialog.get("assigned_user_id"),
        order_id=int(order) if order else None)
    text = reply_text(kind, awaiting_payment=bool(order), handed_off=bool(dialog.get("handed_off")))
    if quiet:
        return
    if text and not (told or copied):
        text = "Не получилось передать файл коллеге. Напишите, пожалуйста, текстом."
    # Альбом приходит отдельными сообщениями: отвечаем на него один раз.
    if text and not _already_said(dialog.get("history"), text):
        await bot_api.send_message(http, token, chat_id, text)
        await bsp.append_assistant(pool, dialog["id"], text)

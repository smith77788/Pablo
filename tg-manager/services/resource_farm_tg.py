"""Ферма отлёжки — обращения к Telegram.

Здесь то, чего нет в `account_manager`: передача владельца канала/группы с
вводом пароля 2FA (SRP), передача бота через BotFather с паролем и выбором
получателя, проверка «кто владелец», действия живости (просмотр, реакция) и
Bot API для ботов фермы. Создание, оформление, публикация и вступление идут
существующими функциями `account_manager` — второй реализации не заводим.

Каждая функция возвращает словарь с полем `outcome` — закрытым списком
исходов, по которому исполнитель решает, что делать дальше:

  ok             — сделано;
  need_join      — получатель не может стать админом, пока не вступит сам
                   (приватность «кто может добавлять меня»);
  retry_after    — Telegram велел подождать (seconds): свежий пароль/сессия;
  flood          — FloodWait (seconds);
  recipient_full — получатель упёрся в 500 каналов (USER_CHANNELS_TOO_MUCH);
  no_2fa         — у аккаунта нет пароля 2FA, а Telegram его требует;
  bad_2fa        — сохранённый пароль не подошёл;
  banned         — аккаунт-исполнитель мёртв;
  not_found      — ресурс/получатель не найден;
  error          — прочее (текст в error).

Пароль 2FA никогда не логируется.
"""
from __future__ import annotations

import asyncio
import logging
import random
import re

log = logging.getLogger(__name__)

_BOTFATHER = "BotFather"

# Потолок ОДНОГО запроса к Telegram. Щедрый сознательно: живой Telegram
# отвечает за секунды, поэтому 45 означают мёртвый сокет (половина паузы
# half-open прокси), а ложный таймаут на УСПЕШНОЙ передаче владельца увёл бы
# позицию в повтор — то есть в лишний запрос по аккаунту, который её уже
# выполнил. Тот же _OP_TIMEOUT, что у account_manager; стережёт
# tests/test_no_unbounded_telegram_request.py.
_REQ_TIMEOUT = 45.0
# Диалог с BotFather идёт опросом чата и живёт минутами: его потолок — у
# каждого отдельного запроса внутри (клиент обёрнут account_manager.timeboxed).
_BF_REPLY_TIMEOUT = 40.0


def _err_name(e: BaseException) -> str:
    return f"{type(e).__name__} {e}".upper()


def _seconds_in(e: BaseException, default: int = 3600) -> int:
    """Секунды паузы из ошибки Telegram.

    ПЕРВОЕ число в тексте брать НЕЛЬЗЯ: сообщение про свежий пароль звучит как
    «The password was modified less than 24 hours ago, try again in 3600
    seconds», и первое число там — 24, то есть позиция вернулась бы в очередь
    через две минуты вместо часа и сожгла бы попытки впустую (поймано
    tests/test_resource_farm.py). Поэтому: атрибут `seconds` Telethon, затем
    число ПОСЛЕ «try again in», и только потом — наибольшее число в тексте.
    """
    s = getattr(e, "seconds", None)
    if isinstance(s, int) and s > 0:
        return s
    text = str(e)
    m = re.search(r"try again in\s+(\d+)", text, re.IGNORECASE)
    if m:
        return int(m.group(1))
    nums = [int(x) for x in re.findall(r"\d+", text)]
    return max(nums) if nums else default


def classify_error(e: BaseException) -> dict:
    """Ошибка Telegram → исход. Сверка по имени, чтобы пережить смену версии Telethon."""
    n = _err_name(e)
    if "FLOODWAIT" in n.replace("_", "") or "FLOOD_WAIT" in n:
        return {"outcome": "flood", "seconds": _seconds_in(e, 300)}
    if "PASSWORD_TOO_FRESH" in n or "PASSWORDTOOFRESH" in n or "SESSION_TOO_FRESH" in n \
            or "SESSIONTOOFRESH" in n or "FRESH_CHANGE_ADMINS" in n or "FRESHCHANGEADMINS" in n:
        return {"outcome": "retry_after", "seconds": _seconds_in(e, 86400) + 120,
                "error": "Telegram требует выждать: пароль 2FA или сессия слишком свежие"}
    if "PASSWORD_MISSING" in n or "PASSWORDMISSING" in n:
        return {"outcome": "no_2fa", "error": "У аккаунта-владельца нет пароля 2FA — Telegram без него не передаёт"}
    if "PASSWORD_HASH_INVALID" in n or "PASSWORDHASHINVALID" in n:
        return {"outcome": "bad_2fa", "error": "Сохранённый пароль 2FA не подошёл"}
    if "USER_CHANNELS_TOO_MUCH" in n or "USERCHANNELSTOOMUCH" in n:
        return {"outcome": "recipient_full", "error": "Получатель уже в 500 каналах и группах"}
    if any(k in n for k in ("USER_PRIVACY_RESTRICTED", "USERPRIVACYRESTRICTED",
                            "USER_NOT_MUTUAL_CONTACT", "USERNOTMUTUALCONTACT",
                            "USER_NOT_PARTICIPANT", "USERNOTPARTICIPANT",
                            "CHAT_MEMBER_ADD_FAILED")):
        return {"outcome": "need_join", "error": "Получатель должен сначала вступить сам"}
    if any(k in n for k in ("USER_DEACTIVATED", "USERDEACTIVATED", "AUTH_KEY", "SESSION_REVOKED")):
        return {"outcome": "banned", "error": "Аккаунт-исполнитель недоступен (бан или отозванная сессия)"}
    if any(k in n for k in ("CHANNEL_PRIVATE", "CHANNEL_INVALID", "CHANNELPRIVATE",
                            "CHANNELINVALID", "USERNAME_NOT_OCCUPIED", "USERNAME_INVALID",
                            "INPUT_USER_DEACTIVATED")):
        return {"outcome": "not_found", "error": "Ресурс или получатель не найден"}
    if "CHANNELS_TOO_MUCH" in n or "CHANNELSTOOMUCH" in n:
        return {"outcome": "account_full", "error": "Аккаунт уже в 500 каналах и группах"}
    return {"outcome": "error", "error": str(e)[:200]}


async def _connect(acc: dict, action: str):
    from services import account_manager as am
    client = await am.connect_client(acc["session_str"], acc, action)
    return am.timeboxed(client)


async def _disconnect(client) -> None:
    from services import account_manager as am
    await am.safe_disconnect(client)


async def _channel_peer(client, tg_id: int, access_hash: int = 0):
    from services import account_manager as am
    return await am._resolve_channel_peer(client, int(tg_id), int(access_hash or 0))


async def _srp(client, password: str):
    from telethon.password import compute_check
    from telethon.tl.functions.account import GetPasswordRequest
    pwd = await asyncio.wait_for(client(GetPasswordRequest()), timeout=_REQ_TIMEOUT)
    if not getattr(pwd, "has_password", False):
        return None
    return compute_check(pwd, password)


def _edit_creator_request(peer, user, srp):
    """Новый слой: messages.editChatCreator; старый: channels.editCreator."""
    try:
        from telethon.tl.functions.messages import EditChatCreatorRequest
        return EditChatCreatorRequest(peer=peer, user_id=user, password=srp)
    except ImportError:
        from telethon.tl.functions.channels import EditCreatorRequest  # type: ignore
        return EditCreatorRequest(channel=peer, user_id=user, password=srp)


async def _participant_role(client, peer, user) -> str:
    """'creator' | 'admin' | 'member' | 'none'."""
    from telethon.tl.functions.channels import GetParticipantRequest
    try:
        res = await asyncio.wait_for(
            client(GetParticipantRequest(channel=peer, participant=user)), timeout=_REQ_TIMEOUT)
    except Exception as e:
        if "NOT_PARTICIPANT" in _err_name(e).replace(" ", "_") or "NOTPARTICIPANT" in _err_name(e):
            return "none"
        raise
    kind = type(getattr(res, "participant", None)).__name__
    if "Creator" in kind:
        return "creator"
    if "Admin" in kind:
        return "admin"
    if "Left" in kind or "Banned" in kind:
        return "none"
    return "member"


async def owner_of(acc: dict, tg_id: int, access_hash: int, recipient: str) -> dict:
    """Сверка исхода: стал ли получатель владельцем. Для повтора после обрыва."""
    client = None
    try:
        client = await _connect(acc, "farm_verify")
        peer = await _channel_peer(client, tg_id, access_hash)
        user = await asyncio.wait_for(client.get_input_entity(recipient), timeout=_REQ_TIMEOUT)
        return {"outcome": "ok", "role": await _participant_role(client, peer, user)}
    except Exception as e:
        return classify_error(e)
    finally:
        await _disconnect(client)


async def transfer_channel(acc: dict, tg_id: int, access_hash: int, recipient: str,
                           password: str) -> dict:
    """Передать владельца канала/группы получателю, вводя 2FA автоматически.

    Порядок: получатель уже владелец → ok (повтор безопасен); не админ →
    назначить админом с полными правами; затем editCreator с SRP-проверкой
    пароля. Пароль берётся из `tg_accounts.twofa_enc` вызывающим.
    """
    from telethon.tl.functions.channels import EditAdminRequest
    from telethon.tl.types import ChatAdminRights
    client = None
    try:
        client = await _connect(acc, "farm_transfer")
        peer = await _channel_peer(client, tg_id, access_hash)
        try:
            user = await asyncio.wait_for(client.get_input_entity(recipient),
                                          timeout=_REQ_TIMEOUT)
        except Exception as e:
            out = classify_error(e)
            if out["outcome"] == "error":
                out = {"outcome": "not_found", "error": f"Получатель @{recipient} не найден"}
            return out
        role = await _participant_role(client, peer, user)
        if role == "creator":
            return {"outcome": "ok", "already": True}
        if role != "admin":
            rights = ChatAdminRights(
                change_info=True, post_messages=True, edit_messages=True,
                delete_messages=True, ban_users=True, invite_users=True,
                pin_messages=True, add_admins=True, manage_call=True, other=True)
            try:
                await asyncio.wait_for(
                    client(EditAdminRequest(channel=peer, user_id=user,
                                            admin_rights=rights, rank="")),
                    timeout=_REQ_TIMEOUT)
            except Exception as e:
                out = classify_error(e)
                if out["outcome"] == "error" and "NOT_MODIFIED" in _err_name(e):
                    pass
                else:
                    return out
            await asyncio.sleep(random.uniform(4, 10))
        if not password:
            return {"outcome": "no_2fa", "error": "Пароль 2FA аккаунта-владельца не сохранён в системе"}
        srp = await _srp(client, password)
        if srp is None:
            return {"outcome": "no_2fa", "error": "У аккаунта-владельца не включён пароль 2FA"}
        await asyncio.wait_for(client(_edit_creator_request(peer, user, srp)),
                               timeout=_REQ_TIMEOUT)
        return {"outcome": "ok"}
    except Exception as e:
        return classify_error(e)
    finally:
        await _disconnect(client)


# ── BotFather ────────────────────────────────────────────────────────────────

class _BotFather:
    """Диалог с BotFather: отправка, ожидание ответа, нажатие кнопок."""

    def __init__(self, client):
        self.c = client
        self.bf = None

    async def open(self):
        self.bf = await self.c.get_entity(_BOTFATHER)

    async def _last_id(self) -> int:
        msgs = await self.c.get_messages(self.bf, limit=1)
        return msgs[0].id if msgs else 0

    async def _wait_new(self, baseline: int, timeout: float = _BF_REPLY_TIMEOUT):
        loop = asyncio.get_event_loop()
        deadline = loop.time() + timeout
        while loop.time() < deadline:
            await asyncio.sleep(2.5)
            for m in await self.c.get_messages(self.bf, limit=5):
                if m.id > baseline and m.sender_id == self.bf.id:
                    return m
        return None

    async def _wait_edit_or_new(self, msg, baseline: int, timeout: float = _BF_REPLY_TIMEOUT):
        """BotFather часто РЕДАКТИРУЕТ сообщение с кнопками вместо нового."""
        loop = asyncio.get_event_loop()
        deadline = loop.time() + timeout
        old_text = msg.text or ""
        while loop.time() < deadline:
            await asyncio.sleep(2.5)
            for m in await self.c.get_messages(self.bf, limit=5):
                if m.sender_id != self.bf.id:
                    continue
                if m.id > baseline:
                    return m
                if m.id == msg.id and (m.text or "") != old_text:
                    return m
        return None

    async def send(self, text: str):
        base = await self._last_id()
        await asyncio.sleep(random.uniform(1.2, 3.0))
        await self.c.send_message(self.bf, text)
        return await self._wait_new(base)

    @staticmethod
    def find(msg, *needles: str):
        for i, row in enumerate(msg.buttons or []):
            for j, b in enumerate(row):
                t = (getattr(b, "text", "") or "").lower()
                if any(n.lower() in t for n in needles):
                    return i, j, b
        return None

    async def click(self, msg, i: int, j: int, password: str | None = None):
        base = await self._last_id()
        await asyncio.sleep(random.uniform(1.2, 3.0))
        await msg.click(i, j, password=password) if password else await msg.click(i, j)
        return await self._wait_edit_or_new(msg, base)

    async def share_user(self, msg, button, user):
        """Кнопка «выбрать получателя» (request_peer): отдать пользователя."""
        from telethon.tl.functions.messages import SendBotRequestedPeerRequest
        raw = getattr(button, "button", button)
        btn_id = getattr(raw, "button_id", None)
        if btn_id is None:
            btn_id = getattr(getattr(raw, "type", None), "button_id", None)
        if btn_id is None:
            return None
        base = await self._last_id()
        await asyncio.sleep(random.uniform(1.2, 3.0))
        await self.c(SendBotRequestedPeerRequest(
            peer=self.bf, msg_id=msg.id, button_id=btn_id,
            requested_peers=[await self.c.get_input_entity(user)]))
        return await self._wait_new(base)


def _is_request_peer(button) -> bool:
    raw = getattr(button, "button", button)
    names = type(raw).__name__ + type(getattr(raw, "type", None)).__name__
    return "RequestPeer" in names


def _needs_password(button) -> bool:
    raw = getattr(button, "button", button)
    return bool(getattr(raw, "requires_password", False)
                or getattr(getattr(raw, "type", None), "requires_password", False))


async def _find_bot_settings(bf: _BotFather, bot_username: str):
    """/mybots → кнопка бота, листая страницы (до 8)."""
    msg = await bf.send("/mybots")
    uname = bot_username.lstrip("@").lower()
    for _ in range(8):
        if msg is None:
            return None
        hit = bf.find(msg, f"@{uname}") or bf.find(msg, uname)
        if hit:
            return await bf.click(msg, hit[0], hit[1])
        nxt = bf.find(msg, "»", "next", "→", "›")
        if not nxt:
            return False
        msg = await bf.click(msg, nxt[0], nxt[1])
    return False


async def bot_owned(acc: dict, bot_username: str) -> dict:
    """Есть ли бот в /mybots аккаунта. Нужна, чтобы сверить исход передачи."""
    client = None
    try:
        client = await _connect(acc, "farm_verify")
        bf = _BotFather(client)
        await bf.open()
        res = await _find_bot_settings(bf, bot_username)
        if res is None:
            return {"outcome": "error", "error": "BotFather не ответил"}
        return {"outcome": "ok", "owned": res is not False}
    except Exception as e:
        return classify_error(e)
    finally:
        await _disconnect(client)


async def transfer_bot(acc: dict, bot_username: str, recipient: str, password: str) -> dict:
    """Передать бота через BotFather: выбор получателя и подтверждение с 2FA."""
    client = None
    try:
        client = await _connect(acc, "farm_transfer_bot")
        bf = _BotFather(client)
        await bf.open()
        settings = await _find_bot_settings(bf, bot_username)
        if settings is None:
            return {"outcome": "error", "error": "BotFather не ответил на /mybots"}
        if settings is False:
            return {"outcome": "not_found", "error": f"Бота @{bot_username} нет у аккаунта"}
        hit = bf.find(settings, "transfer", "передать")
        if not hit:
            return {"outcome": "error", "error": "В настройках бота нет кнопки передачи"}
        step = await bf.click(settings, hit[0], hit[1])
        if step is None:
            return {"outcome": "error", "error": "BotFather не ответил на передачу"}
        # Выбор получателя: кнопка request_peer (новый BotFather) или ввод @ника.
        chooser = None
        for i, row in enumerate(step.buttons or []):
            for j, b in enumerate(row):
                if _is_request_peer(b):
                    chooser = (i, j, b)
        if chooser is not None:
            step = await bf.share_user(step, chooser[2], recipient)
        else:
            hit = bf.find(step, "choose", "recipient", "выбрать", "получател")
            if hit and not _is_request_peer(hit[2]):
                step = await bf.click(step, hit[0], hit[1]) or step
            step = await bf.send(f"@{recipient.lstrip('@')}")
        for _ in range(4):
            if step is None:
                return {"outcome": "error", "error": "BotFather не ответил после выбора получателя"}
            text = (step.text or "").lower()
            if any(k in text for k in ("2-step", "two-step", "двухэтап", "облачн", "cloud password")) \
                    and "enabled" in text and "7" in text:
                return {"outcome": "retry_after", "seconds": 7 * 86400,
                        "error": "BotFather требует 2FA, включённую не менее 7 дней назад"}
            if any(k in text for k in ("success", "transferred", "успешно", "передан")) \
                    and not step.buttons:
                return {"outcome": "ok"}
            if "can't" in text or "cannot" in text or "не удалось" in text or "error" in text:
                return {"outcome": "error", "error": (step.text or "")[:200]}
            confirm = bf.find(step, "yes", "sure", "proceed", "да", "уверен", "transfer", "передать")
            if confirm:
                needs_pw = _needs_password(confirm[2])
                if needs_pw and not password:
                    return {"outcome": "no_2fa", "error": "BotFather спросил пароль 2FA, а он не сохранён"}
                step = await bf.click(step, confirm[0], confirm[1],
                                      password=password if needs_pw else None)
                continue
            if any(k in text for k in ("password", "пароль")):
                if not password:
                    return {"outcome": "no_2fa", "error": "BotFather спросил пароль 2FA, а он не сохранён"}
                step = await bf.send(password)
                continue
            return {"outcome": "error", "error": f"Неожиданный ответ BotFather: {(step.text or '')[:200]}"}
        return {"outcome": "error", "error": "BotFather не подтвердил передачу"}
    except Exception as e:
        return classify_error(e)
    finally:
        await _disconnect(client)


# ── Живость ──────────────────────────────────────────────────────────────────

async def view_and_react(acc: dict, tg_id: int, access_hash: int, msg_ids: list[int],
                         react: bool, emoji: str = "👍", *, latest: int = 0) -> dict:
    """Просмотреть посты (+1 к счётчику) и, если react, поставить реакцию на последний.

    latest > 0 — id постов взять из ленты канала (последние `latest`): у
    отложенного поста после выхода другой id, и журнал фермы его не знает.
    """
    from telethon.tl.functions.messages import GetMessagesViewsRequest, SendReactionRequest
    from telethon.tl.types import ReactionEmoji
    client = None
    try:
        client = await _connect(acc, "farm_view")
        peer = await _channel_peer(client, tg_id, access_hash)
        if not msg_ids and latest > 0:
            got = await asyncio.wait_for(client.get_messages(peer, limit=int(latest)),
                                         timeout=_REQ_TIMEOUT)
            msg_ids = sorted(int(m.id) for m in (got or []) if getattr(m, "id", None))
        if msg_ids:
            await asyncio.wait_for(
                client(GetMessagesViewsRequest(peer=peer, id=list(msg_ids)[-10:],
                                               increment=True)), timeout=_REQ_TIMEOUT)
        if react and msg_ids:
            await asyncio.sleep(random.uniform(2, 6))
            await asyncio.wait_for(
                client(SendReactionRequest(peer=peer, msg_id=int(msg_ids[-1]),
                                           reaction=[ReactionEmoji(emoticon=emoji)])),
                timeout=_REQ_TIMEOUT)
        return {"outcome": "ok"}
    except Exception as e:
        return classify_error(e)
    finally:
        await _disconnect(client)


async def _has_posts(client, peer) -> bool | None:
    """Есть ли в ресурсе хоть одна публикация. None — Telegram не ответил: это не «пусто»."""
    try:
        last = await asyncio.wait_for(client.get_messages(peer, limit=10), timeout=_REQ_TIMEOUT)
    except Exception as e:  # noqa: BLE001 - карточка уже получена; без этого ответа поле остаётся неизвестным
        log.info("resource_farm_tg: публикации не прочитаны: %s", type(e).__name__)
        return None
    return any(getattr(m, "action", None) is None for m in last)


async def check_alive(acc: dict, tg_id: int, access_hash: int, *, content: bool = False) -> dict:
    """Жив ли ресурс и владеет ли им ещё этот аккаунт. content — посмотреть и на публикации."""
    from telethon.tl.functions.channels import GetFullChannelRequest
    client = None
    try:
        client = await _connect(acc, "farm_check")
        peer = await _channel_peer(client, tg_id, access_hash)
        full = await asyncio.wait_for(client(GetFullChannelRequest(channel=peer)),
                                      timeout=_REQ_TIMEOUT)
        chats = getattr(full, "chats", None) or []
        ch = next((c for c in chats if getattr(c, "id", None) == int(tg_id)), chats[0] if chats else None)
        info = full.full_chat
        restricted = bool(getattr(ch, "restricted", False) or getattr(ch, "scam", False)
                          or getattr(ch, "fake", False))
        photo = type(getattr(ch, "photo", None)).__name__
        posts = await _has_posts(client, peer) if content and not restricted else None
        # Свойства карточки приходят тем же ответом: отдельных запросов паспорту ресурса не нужно.
        return {"outcome": "ok", "creator": bool(getattr(ch, "creator", False)),
                "admin": getattr(ch, "admin_rights", None) is not None,
                "restricted": restricted, "content": posts,
                "title": getattr(ch, "title", None), "about": getattr(info, "about", None),
                "username": getattr(ch, "username", None) or "",
                "avatar": photo not in ("ChatPhotoEmpty", "NoneType"),
                "discussion": None if getattr(ch, "megagroup", False)
                else bool(getattr(info, "linked_chat_id", None)),
                "members": int(getattr(info, "participants_count", 0) or 0)}
    except Exception as e:
        return classify_error(e)
    finally:
        await _disconnect(client)


# ── Bot API ──────────────────────────────────────────────────────────────────

async def bot_call(token: str, method: str, data: dict | None = None,
                   files: dict | None = None) -> dict:
    import aiohttp
    url = f"https://api.telegram.org/bot{token}/{method}"
    timeout = aiohttp.ClientTimeout(total=30)
    try:
        async with aiohttp.ClientSession(timeout=timeout) as s:
            if files:
                form = aiohttp.FormData()
                for k, v in (data or {}).items():
                    form.add_field(k, str(v))
                for k, (name, blob) in files.items():
                    form.add_field(k, blob, filename=name)
                async with s.post(url, data=form) as r:
                    return await r.json(content_type=None)
            async with s.post(url, json=data or {}) as r:
                return await r.json(content_type=None)
    except Exception as e:
        return {"ok": False, "description": f"сеть: {type(e).__name__}"}


async def bot_setup(token: str, *, description: str, short: str, commands: list[tuple[str, str]],
                    photo: bytes | None = None) -> list[str]:
    """Оформить бота. Возвращает список предупреждений (пусто — всё прошло)."""
    import json
    warns = []
    for method, payload in (
        ("setMyDescription", {"description": description[:512]}),
        ("setMyShortDescription", {"short_description": short[:120]}),
        ("setMyCommands", {"commands": [{"command": c, "description": d} for c, d in commands]}),
    ):
        r = await bot_call(token, method, payload)
        if not r.get("ok"):
            warns.append(f"{method}: {r.get('description', '')[:80]}")
        await asyncio.sleep(random.uniform(0.5, 1.5))
    if photo:
        r = await bot_call(token, "setMyProfilePhoto",
                           {"photo": json.dumps({"type": "static", "photo": "attach://p"})},
                           files={"p": ("avatar.jpg", photo)})
        if not r.get("ok"):
            warns.append(f"аватар: {r.get('description', '')[:80]}")
    return warns


async def bot_alive(token: str) -> dict:
    r = await bot_call(token, "getMe")
    if r.get("ok"):
        return {"outcome": "ok", "username": (r.get("result") or {}).get("username")}
    desc = (r.get("description") or "").lower()
    if "unauthorized" in desc or r.get("error_code") == 401:
        return {"outcome": "not_found", "error": "Токен бота отозван"}
    return {"outcome": "error", "error": r.get("description", "")[:120]}


async def bot_card(token: str) -> dict:
    """Карточка бота по его токену. Поле, на которое Telegram не ответил, остаётся None."""
    me = await bot_call(token, "getMe")
    if not me.get("ok"):
        return await bot_alive(token)
    user = me.get("result") or {}
    card = {"outcome": "ok", "bot": True, "creator": True, "username": user.get("username"),
            "title": user.get("first_name")}
    for key, method, field in (("about", "getMyDescription", "description"),
                               ("short_info", "getMyShortDescription", "short_description")):
        got = await bot_call(token, method)
        card[key] = (got.get("result") or {}).get(field) if got.get("ok") else None
    photos = await bot_call(token, "getUserProfilePhotos", {"user_id": user.get("id"), "limit": 1})
    card["avatar"] = bool((photos.get("result") or {}).get("total_count")) if photos.get("ok") else None
    return card


async def bot_post(token: str, chat_id: int, text: str) -> dict:
    r = await bot_call(token, "sendMessage", {"chat_id": chat_id, "text": text[:4000],
                                              "disable_web_page_preview": True})
    if r.get("ok"):
        return {"outcome": "ok", "msg_id": (r.get("result") or {}).get("message_id")}
    retry = (r.get("parameters") or {}).get("retry_after")
    if retry:
        return {"outcome": "flood", "seconds": int(retry)}
    return {"outcome": "error", "error": r.get("description", "")[:120]}


def bot_chat_id(tg_id: int) -> int:
    """Внутренний id канала → chat_id Bot API (-100…)."""
    return int(f"-100{int(tg_id)}")


async def promote_bot(acc: dict, tg_id: int, access_hash: int, bot_username: str) -> dict:
    """Сделать бота админом канала с правом публикации (бот получает активность)."""
    from telethon.tl.functions.channels import EditAdminRequest
    from telethon.tl.types import ChatAdminRights
    client = None
    try:
        client = await _connect(acc, "farm_promote_bot")
        peer = await _channel_peer(client, tg_id, access_hash)
        user = await asyncio.wait_for(client.get_input_entity(bot_username),
                                      timeout=_REQ_TIMEOUT)
        await asyncio.wait_for(
            client(EditAdminRequest(channel=peer, user_id=user, rank="",
                                    admin_rights=ChatAdminRights(post_messages=True,
                                                                 edit_messages=True))),
            timeout=_REQ_TIMEOUT)
        return {"outcome": "ok"}
    except Exception as e:
        return classify_error(e)
    finally:
        await _disconnect(client)


async def promote_backup(acc: dict, tg_id: int, access_hash: int, user_id: int) -> dict:
    """Резервный админ из флота: полные права, чтобы вести ресурс без создателя."""
    from services import account_manager as am
    ok, reason = await am.promote_to_admin_ex(
        acc["session_str"], int(tg_id), int(user_id), _acc=acc, access_hash=int(access_hash or 0),
        post_messages=True, invite_users=True, change_info=True, delete_messages=True,
        ban_users=True, pin_messages=True, add_admins=True)
    if ok:
        return {"outcome": "ok"}
    if reason == "not_participant":
        return {"outcome": "need_join", "error": "резервный аккаунт ещё не вступил"}
    return {"outcome": "error", "error": reason or "не удалось назначить"}


def short_reason(out: dict) -> str:
    return (out.get("error") or out.get("outcome") or "")[:200]


def is_transient(out: dict) -> bool:
    return out.get("outcome") in ("flood", "retry_after", "error")


def password_of(acc: dict) -> str:
    """Пароль 2FA аккаунта из хранилища. Никогда не логировать."""
    enc = acc.get("twofa_enc")
    if not enc:
        return ""
    try:
        from services.token_vault import decrypt_token
        return decrypt_token(enc) or ""
    except Exception:
        log.warning("resource_farm_tg: пароль 2FA acc=%s не расшифрован", acc.get("id"))
        return ""


__all__ = [
    "classify_error", "transfer_channel", "owner_of", "transfer_bot", "bot_owned",
    "view_and_react", "check_alive", "bot_setup", "bot_alive", "bot_card", "bot_post", "bot_chat_id",
    "promote_bot", "promote_backup", "password_of", "is_transient", "short_reason",
]

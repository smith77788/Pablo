"""Профиль, который клиент носит с собой: заполнил один раз — открыл кому хочет.

ЗАЧЕМ. В каждом новом магазине человек заново пишет имя, телефон, город,
адрес и размер. Здесь он заполняет это один раз у себя, а каждому бизнесу
открывает отдельно и так же отдельно закрывает. Бизнес получает точные
данные без расспросов, клиент — быстрый заказ, и ни у кого нет профиля,
собранного за спиной человека.

КАК. В любом боте-продавце Infragram клиент пишет /profile (или «Мой
профиль»):
  • «✏️ Заполнить» — следующим сообщением он присылает поля «Имя: …»,
    «Телефон: …» и т.д.; бот сохраняет только известные поля;
  • «🤝 Открыть этому магазину» — доступ получает владелец этого бота (весь
    его бизнес, не только этот бот); «🚫 Закрыть доступ» — сразу перестаёт
    быть видно;
  • «🗑 Удалить профиль» — удаляет данные и все доступы.
Бизнес с доступом видит профиль в карточке клиента, а его продавец не
переспрашивает то, что уже есть.

ДАННЫЕ. Хранится только то, что клиент написал сам, в полях FIELDS (без
здоровья, документов и платёжных данных). Без доступа бизнес не видит
ничего, профиль не сводится с перепиской и никуда не передаётся.
Включается двумя ключами: общий рубильник администратора
CLIENT_PROFILE_ENABLED и переключатель владельца «Клиенты могут хранить свои
данные» (персона, client_profile_enabled; экран «Сделки на автопилоте»).
Оба по умолчанию выключены. Клиент узнаёт о профиле не по команде, а по
кнопке «Сохранить мои данные», которую бот предлагает один раз — после
заказа или подтверждённой договорённости (offer_after_deal).
"""
from __future__ import annotations

import html
import json
import logging
import re
from typing import Optional

log = logging.getLogger(__name__)

CALLBACK_PREFIX = "cp:"
EDIT_MINUTES = 15
VALUE_MAX = 120
FIELDS = {"name": "Имя", "phone": "Телефон", "city": "Город", "address": "Адрес доставки",
          "size": "Размер", "note": "Пожелания"}
_ALIASES = {
    "name": ("имя", "name", "как обращаться"),
    "phone": ("телефон", "тел", "phone", "номер"),
    "city": ("город", "city"),
    "address": ("адрес", "адрес доставки", "доставка", "address"),
    "size": ("размер", "size", "размеры"),
    "note": ("пожелания", "заметка", "примечание", "note"),
}
_COMMANDS = ("/profile", "/myprofile", "мой профиль")
_LINE = re.compile(r"^\s*([^:=\n]{2,30})\s*[:=]\s*(.+?)\s*$")
_CTRL = re.compile(r"[\x00-\x1f\x7f]")


def enabled() -> bool:
    from config import env_text
    return env_text("CLIENT_PROFILE_ENABLED", "").strip().lower() in ("1", "true", "yes", "on")


def is_command(text: str) -> bool:
    t = (text or "").strip().lower()
    return any(t == c or t.startswith(c + " ") or t.startswith(c + "@") for c in _COMMANDS)


def _key(label: str) -> Optional[str]:
    lab = re.sub(r"\s+", " ", label.strip().lower())
    for k, names in _ALIASES.items():
        if lab in names:
            return k
    return None


def parse(text: str) -> dict:
    """«Имя: Анна; Телефон: +380…» → {name, phone}. Неизвестное — мимо. ЧИСТАЯ."""
    out: dict = {}
    for part in re.split(r"[\n;]+", text or ""):
        m = _LINE.match(part)
        if not m:
            continue
        k = _key(m.group(1))
        v = _CTRL.sub(" ", m.group(2)).strip()[:VALUE_MAX]
        if k and v:
            out[k] = v
    return out


def clean(data) -> dict:
    """Только известные поля, строки до VALUE_MAX. ЧИСТАЯ."""
    if isinstance(data, str):
        try:
            data = json.loads(data)
        except ValueError:
            data = {}
    return {k: str(v)[:VALUE_MAX] for k, v in (data or {}).items() if k in FIELDS and v}


def card_text(data: dict, shared: bool) -> str:
    """Карточка профиля для клиента (HTML). ЧИСТАЯ."""
    data = clean(data)
    rows = [f"{FIELDS[k]}: <b>{html.escape(v)}</b>" for k, v in data.items()]
    body = "\n".join(rows) if rows else "<i>Пока пусто.</i>"
    access = ("Этот магазин видит ваш профиль." if shared
              else "Этот магазин ваш профиль не видит.")
    return ("👤 <b>Ваш профиль</b>\n"
            "Заполните один раз — и открывайте его только тем магазинам, кому хотите.\n\n"
            f"{body}\n\n{access}")


def card_markup(shared: bool) -> dict:
    p = CALLBACK_PREFIX
    return {"inline_keyboard": [
        [{"text": "✏️ Заполнить", "callback_data": f"{p}edit"}],
        [{"text": "🚫 Закрыть доступ этому магазину", "callback_data": f"{p}revoke"} if shared
         else {"text": "🤝 Открыть этому магазину", "callback_data": f"{p}grant"}],
        [{"text": "🗑 Удалить профиль", "callback_data": f"{p}delete"}]]}


EDIT_HINT = ("Пришлите одним сообщением, что хотите сохранить, например:\n"
             "Имя: Анна\nТелефон: +380 00 000 00 00\nГород: Киев\n"
             "Адрес доставки: ул. Примерная, 1\nРазмер: M\nПожелания: звонить после 18:00\n\n"
             "Можно не все поля. Пустой профиль никто не видит.")


def prompt_line(data: dict) -> Optional[str]:
    """Строка для продавца-ИИ: что клиент сам открыл. ЧИСТАЯ."""
    data = clean(data)
    if not data:
        return None
    return ("Профиль, которым клиент сам поделился с вами (не переспрашивай это): "
            + ", ".join(f"{FIELDS[k]}: {v}" for k, v in data.items()))


# ── База ─────────────────────────────────────────────────────────────────────

async def bot_allows(pool, bot_id: int) -> bool:
    """Владелец этого бота включил профиль клиентов на своём продавце."""
    from services.bot_sales_persona import get_persona_for_bot
    persona = await get_persona_for_bot(pool, int(bot_id))
    return bool(persona and persona.get("client_profile_enabled"))


OFFER_TEXT = ("Хотите в следующий раз не вводить данные заново? Сохраните их один раз — "
              "и откройте только тем магазинам, кому захотите.")


def offer_markup() -> dict:
    return {"inline_keyboard": [[{"text": "👤 Сохранить мои данные",
                                  "callback_data": f"{CALLBACK_PREFIX}edit"}]]}


async def offer_after_deal(pool, http, token: str, bot_id: int, user_id: int) -> bool:
    """Один раз предложить клиенту профиль — после заказа или договорённости."""
    from services import bot_api
    if not enabled() or not await bot_allows(pool, bot_id):
        return False
    claimed = await pool.fetchval(
        "INSERT INTO client_profiles (telegram_user_id, offered_at) VALUES ($1, NOW()) "
        "ON CONFLICT (telegram_user_id) DO UPDATE SET offered_at = NOW() "
        "WHERE client_profiles.offered_at IS NULL AND client_profiles.data = '{}'::jsonb "
        "RETURNING 1", int(user_id))
    if not claimed:
        return False
    ok, _ = await bot_api.send_message(http, token, int(user_id), OFFER_TEXT, reply_markup=offer_markup())
    return bool(ok)


async def _get(pool, user_id: int) -> dict:
    r = await pool.fetchrow("SELECT data FROM client_profiles WHERE telegram_user_id = $1", int(user_id))
    return clean(r["data"]) if r else {}


async def _shared(pool, user_id: int, owner_id: int) -> bool:
    return bool(await pool.fetchval(
        "SELECT 1 FROM client_profile_grants WHERE telegram_user_id = $1 AND owner_id = $2 "
        "AND revoked_at IS NULL", int(user_id), int(owner_id)))


async def shared_with(pool, owner_id: int, user_id: int) -> dict:
    """Профиль клиента для бизнеса — только если клиент сам открыл доступ."""
    r = await pool.fetchrow(
        "SELECT p.data, g.granted_at FROM client_profile_grants g "
        "JOIN client_profiles p ON p.telegram_user_id = g.telegram_user_id "
        "WHERE g.telegram_user_id = $1 AND g.owner_id = $2 AND g.revoked_at IS NULL",
        int(user_id), int(owner_id))
    if not r:
        return {}
    data = clean(r["data"])
    if not data:
        return {}
    at = r["granted_at"]
    return {"fields": [{"label": FIELDS[k], "value": v} for k, v in data.items()],
            "data": data, "granted_at": at.isoformat() if hasattr(at, "isoformat") else at}


async def _show(pool, http, token: str, owner_id: int, user_id: int) -> None:
    from services import bot_api
    shared = await _shared(pool, user_id, owner_id)
    await bot_api.send_message(http, token, int(user_id),
                               card_text(await _get(pool, user_id), shared),
                               reply_markup=card_markup(shared))


async def on_message(pool, http, token: str, bot_id: int, owner_id: int, user_id: int,
                     text: str) -> bool:
    """Команда /profile или ответ в режиме заполнения. True — сообщение наше."""
    from services import bot_api
    if not enabled() or not await bot_allows(pool, bot_id):
        return False
    if is_command(text):
        await _show(pool, http, token, owner_id, user_id)
        return True
    editing = await pool.fetchval(
        "SELECT 1 FROM client_profiles WHERE telegram_user_id = $1 AND editing_bot_id = $2 "
        "AND editing_until > NOW()", int(user_id), int(bot_id))
    if not editing:
        return False
    fields = parse(text)
    if not fields:
        await pool.execute("UPDATE client_profiles SET editing_until = NULL, editing_bot_id = NULL "
                           "WHERE telegram_user_id = $1", int(user_id))
        return False                      # обычная реплика продавцу, а не профиль
    await pool.execute(
        "UPDATE client_profiles SET data = data || $2::jsonb, editing_until = NULL, "
        "editing_bot_id = NULL, updated_at = NOW() WHERE telegram_user_id = $1",
        int(user_id), json.dumps(fields, ensure_ascii=False))
    await bot_api.send_message(http, token, int(user_id), "✅ Сохранено.")
    await _show(pool, http, token, owner_id, user_id)
    return True


async def on_button(pool, http, token: str, bot_id: int, owner_id: int, user_id: int,
                    data: str) -> None:
    """Кнопки карточки профиля. Действует только за себя: user_id — тот, кто нажал."""
    from services import bot_api
    if not enabled() or not await bot_allows(pool, bot_id):
        return
    action = (data or "")[len(CALLBACK_PREFIX):]
    uid, oid = int(user_id), int(owner_id)
    if action == "edit":
        await pool.execute(
            "INSERT INTO client_profiles (telegram_user_id, editing_until, editing_bot_id) "
            "VALUES ($1, NOW() + make_interval(mins => $3), $2) "
            "ON CONFLICT (telegram_user_id) DO UPDATE SET editing_until = EXCLUDED.editing_until, "
            "editing_bot_id = EXCLUDED.editing_bot_id", uid, int(bot_id), EDIT_MINUTES)
        await bot_api.send_message(http, token, uid, EDIT_HINT)
        return
    if action == "grant":
        await pool.execute(
            "INSERT INTO client_profile_grants (telegram_user_id, owner_id) VALUES ($1, $2) "
            "ON CONFLICT (telegram_user_id, owner_id) DO UPDATE SET granted_at = NOW(), revoked_at = NULL",
            uid, oid)
        await bot_api.send_message(http, token, uid, "🤝 Этот магазин теперь видит ваш профиль. "
                                   "Закрыть доступ можно в любой момент: /profile.")
    elif action == "revoke":
        await pool.execute("UPDATE client_profile_grants SET revoked_at = NOW() "
                           "WHERE telegram_user_id = $1 AND owner_id = $2 AND revoked_at IS NULL", uid, oid)
        await bot_api.send_message(http, token, uid, "🚫 Доступ закрыт: магазин больше не видит профиль.")
    elif action == "delete":
        await pool.execute("DELETE FROM client_profile_grants WHERE telegram_user_id = $1", uid)
        await pool.execute("DELETE FROM client_profiles WHERE telegram_user_id = $1", uid)
        await bot_api.send_message(http, token, uid, "🗑 Профиль и все доступы удалены.")
        return
    else:
        return
    await _show(pool, http, token, owner_id, user_id)

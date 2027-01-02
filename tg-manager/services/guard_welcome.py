"""Пост «Модератор активирован» — в формате публикаций ИИ, с кнопками действий.

Когда нашего бота делают админом группы, он пишет в чат один пост. Раньше это
был голый HTML-текст со списком команд. Теперь пост собирается тем же
форматтером, которым ИИ-менеджер оформляет публикации сообществ
(services/community_post_format): оформленное сообщение Telegram
(sendRichMessage) с заголовком, списком, цитатой и кнопками внутри поста, а если
сервер его не принял — HTML с клавиатурой, затем простой текст с клавиатурой.

Кнопки применяют настройку сразу, вместо команд в тексте. Нажать их может только
админ чата (проверяет хендлер); после нажатия пост перерисовывается с новым
состоянием. Команды (/guard, /welcome, /stopword…) остаются рабочими.

Модуль без aiogram: callback_data упаковывает вызывающий (функция ``pack``),
отправка идёт через обёртку Bot API с методом ``call`` (community_builder).
Название чата — внешние данные: выводится как есть (Raw), разметка в нём не
действует.
"""
from __future__ import annotations

import logging
from collections.abc import Callable
from typing import Any

import asyncpg

from services import chat_guard as cg
from services import community_post_format as pf

log = logging.getLogger(__name__)

# Тумблеры поста: ключ → (эмодзи выкл., подпись). Порядок = порядок кнопок.
TOGGLES: dict[str, tuple[str, str]] = {
    "captcha": ("🤖", "Капча"),
    "antiflood": ("🌊", "Антифлуд"),
    "antispam_links": ("🔗", "Без ссылок"),
    "night_mode": ("🌙", "Ночной режим"),
    "newbie_restrict": ("🔒", "Новички без медиа"),
    "welcome": ("👋", "Приветствие"),
    "clean_service": ("🧹", "Чистка уведомлений"),
}
# Что из этого работает только с правом «Блокировка пользователей».
NEEDS_RESTRICT = {"captcha", "antiflood", "night_mode", "newbie_restrict"}

DEFAULT_WELCOME = ("👋 {name}, добро пожаловать в {chat}! Загляните в закреп "
                   "и общайтесь по-доброму.")

# Права бота, без которых модерация не работает: атрибут → подпись.
RIGHTS: dict[str, str] = {
    "can_delete_messages": "удаление сообщений",
    "can_restrict_members": "блокировка пользователей",
}

PackFn = Callable[[str, str], str]   # (action, key) → callback_data

# Пресеты защиты: одно нажатие вместо пяти тумблеров. Ключ → (кнопка, подпись,
# значения). «Мягкая» — это профиль «из коробки» (DEFAULT_SETTINGS) по защитным
# тумблерам; ночной режим пресеты не включают — он закрывает чат на ночь, это
# решение владельца, а не «защита».
PRESETS: dict[str, tuple[str, str, dict[str, Any]]] = {
    "strict": ("🛡", "Строгая защита", {
        "clean_service": True, "captcha": True, "antiflood": True, "antispam_links": True,
        "antispam_forward": True, "newbie_restrict": True}),
    "soft": ("🌿", "Мягкая", {
        "clean_service": True, "captcha": False, "antiflood": False, "antispam_links": False,
        "antispam_forward": False, "newbie_restrict": False, "night_mode": False}),
}


def missing_rights(member: Any) -> list[str]:
    """Подписи прав, которых нет у бота (по ChatMember бота)."""
    if member is None:
        return list(RIGHTS.values())
    if getattr(member, "status", "") == "creator":
        return []
    return [label for attr, label in RIGHTS.items() if not bool(getattr(member, attr, False))]


def is_on(settings: dict[str, Any], key: str) -> bool:
    if key == "welcome":
        return bool(settings.get("welcome_text"))
    return bool(settings.get(key))


def preset_of(settings: dict[str, Any]) -> str:
    """Какой пресет сейчас совпадает с настройками ('' — свои настройки)."""
    for key, (_e, _l, values) in PRESETS.items():
        if all(bool(settings.get(k)) == bool(v) for k, v in values.items()):
            return key
    return ""


def preset_label(key: str, settings: dict[str, Any]) -> str:
    emoji, label, _ = PRESETS[key]
    return f"{'✅' if preset_of(settings) == key else emoji} {label}"


def preset_toast(key: str, missing: list[str]) -> str:
    label = PRESETS[key][1]
    if key == "strict":
        text = (f"{label} включена: капча, антифлуд, без ссылок и пересылок, "
                "новички без медиа")
        if RIGHTS["can_restrict_members"] in missing:
            text += ". Нужно право «блокировка пользователей», иначе не сработает"
        return text
    return f"{label} защита: только чистка уведомлений и команды модерации"


async def apply_preset(pool: asyncpg.Pool, chat_id: int, key: str) -> dict[str, Any]:
    """Применить пресет одной записью. Остальные настройки (стоп-слова,
    приветствие, пороги) не трогаются."""
    if key not in PRESETS:
        raise ValueError(f"неизвестный пресет: {key}")
    return await cg.set_settings(pool, chat_id, dict(PRESETS[key][2]))


def _row(items: list[pf.Action], size: int = 2) -> list[list[pf.Action]]:
    return [items[i:i + size] for i in range(0, len(items), size)]


def build_post(chat_title: str, settings: dict[str, Any], missing: list[str], *,
               pack: PackFn, rights_url: str = "") -> pf.Post:
    """Собрать пост активации: что уже работает, быстрые действия, права."""
    title = (chat_title or "").strip()
    where = f"в «{title}»" if title else "в этом чате"
    blocks: list[pf.Block] = [
        pf.Block("p", lines=[pf.Raw(
            f"Теперь я слежу за порядком {where}. Базовая защита уже включена, "
            "остальное — кнопками ниже, в одно касание.")]),
        pf.Block("h", lines=["Уже работает"]),
        pf.Block("ul", lines=[
            "🧹 **Чистка уведомлений** — убираю «вошёл», «вышел», закрепы, смену фото и названия"
            if is_on(settings, "clean_service") else
            "🧹 **Чистка уведомлений** — выключена, включается кнопкой ниже",
            "🔨 **Модерация** — /ban, /mute, /kick, /warn и /del в ответ на сообщение",
            "👋 **Приветствие новичков** — включено"
            if is_on(settings, "welcome") else
            "👋 **Приветствие новичков** — включается кнопкой ниже",
        ]),
    ]
    if missing:
        blocks.append(pf.Block("quote", lines=[
            "⚠️ **Не хватает прав:** " + ", ".join(missing) + ".",
            ("Без них часть защиты не сработает. Нажмите «Выдать права» "
             "или включите их в настройках администраторов."),
        ]))
    blocks += [
        pf.Block("h", lines=["Быстрые действия"]),
        pf.Block("aside", lines=[("«Строгая защита» включает всё сразу, «Мягкая» — настройки "
                                  "по умолчанию. ✅ — уже включено, нажатие переключает. "
                                  "Менять настройки могут только админы чата.")]),
    ]
    current = preset_of(settings)
    actions: list[list[pf.Action]] = [[
        pf.Action(text=preset_label(key, settings), data=pack("wpre", key),
                  style="success" if current == key else "")
        for key in PRESETS]]
    toggles = []
    for key, (emoji, label) in TOGGLES.items():
        on = is_on(settings, key)
        toggles.append(pf.Action(text=f"{'✅' if on else emoji} {label}",
                                 data=pack("wset", key), style="success" if on else ""))
    actions += _row(toggles)
    actions.append([pf.Action(text="⚙️ Все настройки", data=pack("wpanel", ""), style="primary")])
    if missing:
        fix: list[pf.Action] = []
        if rights_url:
            fix.append(pf.Action(text="🔑 Выдать права", url=rights_url, style="danger"))
        fix.append(pf.Action(text="🔄 Проверить права", data=pack("wrights", "")))
        actions.append(fix)
    return pf.Post(title="🛡 Модератор активирован", blocks=blocks, buttons=[],
                   signature="Тонкая настройка — /guard · стоп-слова — /stopword",
                   actions=actions)


async def apply_toggle(pool: asyncpg.Pool, chat_id: int, key: str) -> tuple[dict[str, Any], bool]:
    """Переключить настройку из поста. Возвращает (свежие настройки, включено ли).

    «Приветствие» не теряет свой текст: выключение прячет его в welcome_saved,
    включение возвращает сохранённый текст или ставит стандартный."""
    if key not in TOGGLES:
        raise ValueError(f"неизвестное действие: {key}")
    if key != "welcome":
        settings = await cg.toggle_setting(pool, chat_id, key)
        return settings, bool(settings.get(key))
    cur = await cg.get_chat(pool, chat_id)
    s = dict(cur["settings"]) if cur else dict(cg.DEFAULT_SETTINGS)
    if s.get("welcome_text"):
        await cg.set_setting(pool, chat_id, "welcome_saved", s["welcome_text"])
        settings = await cg.set_setting(pool, chat_id, "welcome_text", None)
        return settings, False
    settings = await cg.set_setting(pool, chat_id, "welcome_text",
                                    s.get("welcome_saved") or DEFAULT_WELCOME)
    return settings, True


def toggle_toast(key: str, on: bool, missing: list[str]) -> str:
    """Короткое подтверждение после нажатия."""
    label = TOGGLES[key][1]
    text = f"{label}: {'включено ✅' if on else 'выключено'}"
    if on and key in NEEDS_RESTRICT and RIGHTS["can_restrict_members"] in missing:
        text += ". Нужно право «блокировка пользователей», иначе не сработает"
    return text


# ── Личка владельца ──────────────────────────────────────────────────────────

def _title(chat_title: str) -> str:
    title = (chat_title or "").strip()
    return f"«{title}»" if title else "ваш чат"


def owner_note(chat_title: str, missing: list[str]) -> str:
    """Короткое сообщение в личку тому, кто сделал бота админом группы.

    Без разметки (parse_mode=None): название чата — внешние данные."""
    lines = [f"🛡 Модератор включён в {_title(chat_title)}.",
             ("Уже работает: убираю уведомления о входе и выходе, модерирую по командам "
              "/ban, /mute, /warn. В чат я отправил пост с кнопками.")]
    if missing:
        lines.append("⚠️ Не хватает прав: " + ", ".join(missing)
                     + ". Без них капча и антифлуд не сработают.")
    lines.append("Настроить защиту можно прямо отсюда, не заходя в чат:")
    return "\n\n".join(lines)


def private_panel_text(chat_title: str, settings: dict[str, Any], *, active: bool,
                       missing: list[str] | None) -> str:
    """Панель чата в личке: что включено и почему что-то может не работать.

    Без разметки (parse_mode=None)."""
    status = "🟢 работает" if active else "⚪️ выключена: бот не админ в чате"
    preset = preset_of(settings)
    mode = {"strict": "строгая", "soft": "мягкая"}.get(preset, "своя")
    lines = [f"🛡 {_title(chat_title)}", f"Охрана: {status}. Защита: {mode}."]
    if missing:
        lines.append("⚠️ Не хватает прав: " + ", ".join(missing) + ".")
    sw = len(settings.get("stopwords") or [])
    lines.append(f"Стоп-слов: {sw}. Порог предупреждений: {settings.get('max_warns', 3)}.")
    lines.append("✅ — включено. Нажатие сразу меняет настройку в чате.")
    return "\n".join(lines)


def channel_note(chat_title: str, *, can_post: bool, can_invite: bool) -> str:
    """Личка владельцу, когда бота сделали админом канала (без разметки)."""
    title = _title(chat_title).replace("ваш чат", "ваш канал")
    if can_post:
        lines = [f"✅ Я добавлен в канал {title}.",
                 ("Могу вести его сам: придумывать темы, писать и публиковать в лучшие часы. "
                  "Без вашей команды ничего не публикую.")]
    else:
        lines = [f"🔔 Я добавлен в канал {title}, но без права публиковать.",
                 ("Чтобы я вёл канал или присылал туда уведомления, выдайте право "
                  "«Публикация сообщений» — кнопка ниже.")]
    if can_invite:
        lines.append("Заявки на вступление в канал теперь приходят вам сюда.")
    else:
        lines.append("Чтобы заявки на вступление приходили сюда, выдайте право "
                     "«Пригласительные ссылки».")
    return "\n\n".join(lines)


# ── Отправка и перерисовка ───────────────────────────────────────────────────

async def send(tg, chat_id: int, post: pf.Post) -> tuple[Any, str]:
    """Отправить пост лучшим видом, который примет Telegram.

    Следующий вид — только после явного отказа (400/неизвестный метод): сетевой
    сбой не повторяем, чтобы пост не ушёл в чат дважды."""
    from services.community_builder import TgError, _format_refused
    attempts = pf.attempts_for(post, "rich")
    for i, (method, kind, params) in enumerate(attempts):
        try:
            return await tg.call(method, chat_id=chat_id, publication_send=True, **params), kind
        except TgError as e:
            if i == len(attempts) - 1 or not _format_refused(e):
                raise
            log.info("guard welcome: %s refused (%s), trying %s", kind, e.code, attempts[i + 1][1])
    raise RuntimeError("нет вариантов отправки")


def _not_modified(e: Exception) -> bool:
    return "not modified" in (getattr(e, "description", "") or str(e)).lower()


async def edit(tg, chat_id: int, message_id: int, post: pf.Post, *, rich: bool) -> str:
    """Перерисовать пост на месте. rich — пост был оформленным сообщением.

    Возвращает вид, которым пост перерисован; «не изменилось» — тоже успех."""
    from services.community_builder import TgError, _format_refused
    attempts = pf.attempts_for(post, "rich")
    if not rich:
        attempts = [a for a in attempts if a[1] != "rich"]
    for i, (_method, kind, params) in enumerate(attempts):
        try:
            await tg.call("editMessageText", chat_id=chat_id, message_id=message_id, **params)
            return kind
        except TgError as e:
            if _not_modified(e):
                return kind
            if i == len(attempts) - 1 or not _format_refused(e):
                raise
    return ""

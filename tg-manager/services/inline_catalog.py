"""Public navigation metadata; never carries owner data or write actions."""
from base64 import urlsafe_b64decode, urlsafe_b64encode
from binascii import Error as Base64Error
from collections import OrderedDict
from dataclasses import dataclass
from hashlib import blake2s
import re
from secrets import token_urlsafe
from time import monotonic
from unicodedata import normalize

from services.task_sections import BY_KEY

@dataclass(frozen=True)
class Card:
    key: str
    title: str
    summary: str
    body: str
    search: str
    main_label: str = "Открыть Mini App"
    start: str = "share_app"
    category: str = "start"
    route: str | None = None


_FEATURED = (
    Card("app", "⚡ Infragram: рабочее место в Telegram",
         "Один вход в ботов, каналы и операции",
         "Ведёте Telegram-канал или работаете с ботами? Откройте Mini App, выберите "
         "один свой ресурс и посмотрите, какие инструменты доступны вам.",
         "главная обзор приложение app overview bots каналы infragram"),
    Card("first", "🧭 Быстрый старт: один ресурс",
         "Три шага после первого входа",
         "1. Откройте Mini App.\n2. В «Ботах» или «Каналах» выберите один свой ресурс.\n"
         "3. После пробного действия проверьте его статус в «Операциях».",
         "быстрый старт начать обучение инструкция guide start first"),
    Card("operations", "🎛 Рабочий центр Infragram",
         "Где смотреть состояние и приоритеты",
         "В Рабочем центре собраны приоритеты, рабочие пространства и состояние "
         "сервиса. Откройте его в своём Mini App, чтобы проверить задачи.",
         "операции состояние прогресс задачи рабочий центр operations status",
         "Открыть Рабочий центр", "share_ops", "work"),
    Card("guard", "🛡 Модерация своего чата",
         "Настройки защиты и модерации для администраторов",
         "В Infragram можно настроить правила для своего чата: удаление служебного "
         "шума, антиспам и команды модерации. Этот пост ничего не применяет к чату.",
         "модерация модератор антиспам защита чат очистка guard moderation spam",
         "Открыть модератор", "share_guard", "admin"),
    Card("plans", "💳 Тарифы Infragram",
         "Сравните возможности перед выбором",
         "Сначала проверьте свой сценарий в Mini App. Когда понадобятся дополнительные "
         "возможности, откройте меню тарифов и сравните доступные условия.",
         "тариф тарифы планы подписка стоимость plans pricing subscription",
         "Сравнить тарифы", "share_plans", "settings"),
)


# Categories are editorial and safe by default; the full Mini App remains the
# source of authorization. Never expose action tokens, active object IDs or data.
CATEGORIES = {
    "start": ("Старт", "старт", "guide"),
    "work": ("Работа", "работа", "операции"),
    "content": ("Контент", "контент", "публикации"),
    "channels": ("Каналы и боты", "каналы", "боты"),
    "clients": ("Клиенты", "клиенты", "crm"),
    "admin": ("Управление", "управление", "модерация"),
    "settings": ("Настройки", "настройки", "тарифы"),
}


def _entry(key: str, title: str, category: str, route: str, description: str,
           search: str, body: str = "") -> Card:
    return Card(key, title, description, body or description, search,
                "Открыть раздел", "share_" + key, category, route)


def _section(key: str, section: str, category: str, desc: str, search: str) -> Card:
    return _entry(key, BY_KEY[section].title, category, "section:" + section, desc, search)


CARDS = _FEATURED + (
    _entry("checklist", "Чек-лист подключения", "start", "onboarding",
           "Начните с одного своего ресурса и увидите следующие шаги.", "чеклист чек лист подключение"),
    _entry("dashboard", "Дашборд", "work", "summary",
           "Посмотрите итоги за 7 или 30 дней и блок «Требует внимания».", "дашборд отчёт аналитика кпи"),
    _section("overview", "overview", "work", "Раздел с показателями, уведомлениями и журналом.",
             "единый обзор показатели журнал"),
    _entry("jobs", "Журнал операций", "work", "operation",
           "Проверьте состояние и результат своих операций.", "журнал операции статус задачи прогресс"),
    _entry("health", "Здоровье системы", "admin", "health",
           "Посмотрите состояние сервисов и проверьте, где требуется внимание.", "здоровье диагностика health"),
    _section("content", "messages", "content", "Раздел сообщений, расписания и шаблонов.",
             "сообщения контент расписание шаблоны посты"),
    _entry("instagram", "Instagram: общение и CRM", "content", "instagram",
           "Откройте раздел Instagram в своей рабочей области.", "инстаграм instagram диалоги"),
    _section("assets", "channels", "channels", "Рабочий раздел для собственных каналов и ботов.",
             "активы каналы боты фабрика"),
    _entry("channel_list", "Список моих каналов", "channels", "channels",
           "Найдите нужный канал и откройте его карточку.", "каналы список канал карточки"),
    _entry("add_account", "Подключение своего аккаунта", "admin", "accounts_add",
           "Откройте форму подключения в Mini App. Карточка ничего не подключает.",
           "подключить аккаунт аккаунты импорт профиль"),
    _section("accounts", "accounts", "admin", "Раздел подключённых аккаунтов и их состояния.",
             "аккаунты флот профили здоровье"),
    _section("crm", "sales", "clients", "Раздел клиентов, сделок и входящих.",
             "crm срм продажи клиенты сделки"),
    _entry("inbox", "Входящие сообщения", "clients", "inbox",
           "Посмотрите входящие сообщения в своём пространстве.", "входящие инбокс inbox сообщения диалоги"),
    _entry("deals", "Канбан сделок", "clients", "deals",
           "Откройте сделки и посмотрите их текущие стадии.", "сделки канбан crm стадии"),
    _entry("contact_list", "Контакты и аудитория", "clients", "section:audience",
           "Перейдите в раздел «Аудитория», чтобы открыть свои контакты.", "контакты аудитория клиенты"),
    _entry("vault_info", "Хранилище диалогов", "clients", "vault_connect",
           "Посмотрите требования и инструкцию. Карточка не даёт доступ к перепискам.",
           "хранилище архив диалоги подключение business"),
    _section("settings", "settings", "settings", "Откройте настройки, доступы и рабочие пространства.",
             "настройки доступ тариф интеграции рабочие пространства"),
    _entry("geo", "Геосеть: планирование", "channels", "geo",
           "Откройте настройки Геосети. Переход не создаёт каналы и не запускает операции.",
           "геосеть гео сеть города география"),
    _entry("invite", "Приглашения в свой чат", "channels", "invite",
           "Откройте настройки приглашений. Переход ничего не отправляет.",
           "приглашения инвайт инвайтинг согласие чат"),
    _entry("read_replies", "Диалоги, где ждут ответа", "clients", "vault:waiting",
           "Откройте папку ожидания ответа в своём Хранилище, если оно подключено.",
           "ждут ответа хранилище папка поддержка"),
    _entry("owned_infra", "Моя инфраструктура", "channels", "vlayer",
           "Откройте обзор своей инфраструктуры в Mini App.", "инфраструктура инфраструктурная обзор"),
)
BY_START = {card.start: card for card in CARDS}
SHARE_START_PARAMS = frozenset(BY_START)
PAGE_SIZE = 8


def _terms(text: str) -> tuple[str, ...]:
    text = normalize("NFKC", text[:256]).casefold().replace("ё", "е")
    return tuple(part for part in re.split(r"[^\w]+|_+", text) if part)[:12]


_CATEGORY_ALIAS = {alias: key for key, names in CATEGORIES.items()
                   for alias in (key, *_terms(names[1]), *_terms(names[2]))}
_INDEX = {
    card.key: frozenset(_terms(" ".join((card.key, card.title, card.search, card.summary))))
    for card in CARDS
}
_SORT_SCORE = {card.key: position for position, card in enumerate(CARDS)}
_CATALOG_VERSION = blake2s("|".join(card.key for card in CARDS).encode(), digest_size=3).hexdigest()


def find_cards(query: str) -> tuple[Card, ...]:
    text = query[:256].strip()
    if text.casefold().startswith("id:"):
        key = text[3:].casefold()
        return tuple(card for card in CARDS if card.key == key)
    category = None
    if text.startswith("#"):
        tag, _, text = text[1:].partition(" ")
        bits = _terms(tag)
        category = _CATEGORY_ALIAS.get(bits[0]) if len(bits) == 1 else None
        if category is None:
            return ()
    terms = _terms(text)
    candidates = tuple(card for card in CARDS if not category or card.category == category)
    if not terms:
        return candidates if not text.strip() else ()
    return tuple(sorted(
        (card for card in candidates
         if all(any(word.startswith(term) for word in _INDEX[card.key]) for term in terms)),
        key=lambda c: (-sum(term in _INDEX[c.key] for term in terms), _SORT_SCORE[c.key]),
    ))


def preview_page(cards: tuple[Card, ...], page: int) -> tuple[tuple[Card, ...], int, bool]:
    page = min(max(page, 0), max(len(cards)-1, 0) // PAGE_SIZE)
    start = page * PAGE_SIZE
    return cards[start:start + PAGE_SIZE], page, start + PAGE_SIZE < len(cards)


BY_CARD_KEY = {card.key: card for card in CARDS}
PREVIEW_ROOT = "share_preview"
PREVIEW_CARD_PREFIX = "pv_"
PREVIEW_CATEGORY_PREFIX = "pvc_"
PREVIEW_SEARCH_PREFIX = "pvs_"


def is_preview_start(value: str) -> bool:
    return value == PREVIEW_ROOT or value.startswith((PREVIEW_CARD_PREFIX, PREVIEW_CATEGORY_PREFIX, PREVIEW_SEARCH_PREFIX))


def search_key(matches: tuple[Card, ...]) -> str:
    """Encode only catalog positions, no user text or personal data."""
    mask = sum(1 << _SORT_SCORE[card.key] for card in matches)
    raw = mask.to_bytes((mask.bit_length() + 7) // 8, "little")
    token = PREVIEW_SEARCH_PREFIX + _CATALOG_VERSION + urlsafe_b64encode(raw).decode().rstrip("=")
    # The same key must fit a Telegram callback after action and page fields.
    return token if len(token) <= 50 else ""


def search_cards_from_key(key: str) -> tuple[Card, ...]:
    prefix = PREVIEW_SEARCH_PREFIX + _CATALOG_VERSION
    if not key.startswith(prefix) or not re.fullmatch(r"[A-Za-z0-9_-]{11,50}", key):
        return ()
    token = key[len(prefix):]
    try:
        raw = urlsafe_b64decode(token + "=" * (-len(token) % 4))
    except (ValueError, Base64Error):
        return ()
    mask = int.from_bytes(raw, "little")
    if mask >> len(CARDS):
        return ()
    return tuple(card for i, card in enumerate(CARDS) if mask & (1 << i))


def search_selection(choice: str, page: int) -> tuple[Card | None, str]:
    # Carry an index on the current result page, not the query or a duplicate
    # card key. The versioned result set makes stale buttons fail closed.
    key, sep, slot = choice.rpartition(".")
    if not sep or len(slot) != 1 or slot not in "0123456789":
        return None, ""
    matches = search_cards_from_key(key)
    if not matches:
        return None, ""
    cards, current, _ = preview_page(matches, page)
    index = int(slot)
    if page != current or index >= len(cards):
        return None, ""
    return cards[index], key


def preview_start(query: str) -> str:
    """Send only validated catalog keys to private chat, never raw query text."""
    if not query.strip():
        return PREVIEW_ROOT
    found = find_cards(query)
    if len(found) == 1:
        return PREVIEW_CARD_PREFIX + found[0].key
    if found:
        return search_key(found) or PREVIEW_ROOT
    return PREVIEW_ROOT


class PublishPreviews:
    """Bound short-lived inline publish results to a user's private preview.

    Deliberately process-local: after restart, reopening the preview is safe.
    Inline clients may request the same result several times when switching
    chats, so opening the result list does not consume the grant.
    """

    prefix = "publish "

    def __init__(self, ttl=900, maximum=8192, clock=monotonic):
        self._ttl = ttl
        self._maximum = maximum
        self._clock = clock
        self._grants: OrderedDict[str, tuple[int, str, float]] = OrderedDict()

    def issue(self, user_id: int, card: Card) -> str:
        now = self._clock()
        while self._grants:
            oldest = next(iter(self._grants.values()))
            if oldest[2] > now and len(self._grants) < self._maximum:
                break
            self._grants.popitem(last=False)
        token = token_urlsafe(18)
        self._grants[token] = (user_id, card.key, now + self._ttl)
        return self.prefix + token

    def select(self, user_id: int, query: str) -> Card | None:
        if not query.startswith(self.prefix):
            return None
        token = query[len(self.prefix):]
        if not re.fullmatch(r"[A-Za-z0-9_-]{24}", token):
            return None
        grant = self._grants.get(token)
        if not grant:
            return None
        owner_id, key, expires = grant
        if expires <= self._clock():
            self._grants.pop(token, None)
            return None
        return BY_CARD_KEY.get(key) if owner_id == user_id else None


WORKSPACE_PREFIX = "ws_"
WORKSPACE_HOME = "infragram_work"


def workspace_start(query: str) -> str:
    """Public inline search opens a personal tool, not the publishing flow."""
    preview = preview_start(query)
    return WORKSPACE_HOME if preview == PREVIEW_ROOT else WORKSPACE_PREFIX + preview


def is_workspace_start(start: str) -> bool:
    return start == WORKSPACE_HOME or start.startswith(WORKSPACE_PREFIX)

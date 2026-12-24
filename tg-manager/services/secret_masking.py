"""Маскирование секретов в тексте, который увидит человек или лог.

Один источник правды на весь проект: токены ботов, строки сессий Telethon,
строки подключения к БД и прокси с логином-паролем не должны попадать ни в
логи, ни в сообщения бота, ни в ответы API. Раньше каждое место решало само —
и решало по-разному: где-то печаталось начало токена, где-то хвост, а хвост
токена бота это и есть его секретная часть.

Функции чистые и без зависимостей: их можно звать откуда угодно, в том числе
из обработчика ошибки, где падать уже нельзя.
"""
from __future__ import annotations

import functools
import re

_MASK = "***"

# Токен бота: <числовой id>:<35+ символов секрета>. Идентификатор бота не
# секрет (он виден в @username через getMe), секрет — только часть после
# двоеточия, поэтому её и прячем, оставляя id пригодным для поиска в логах.
_BOT_TOKEN_RE = re.compile(r"\b(\d{6,12}):([A-Za-z0-9_-]{30,})")

# Строка сессии Telethon (StringSession): версия «1» и длинный base64.
# Это ПОЛНЫЙ доступ к аккаунту — в тексте не место даже куску.
_SESSION_RE = re.compile(r"\b1[A-Za-z0-9+/=_-]{80,}")

# Строка подключения/прокси с логином и паролем: scheme://user:pass@host
_URL_CRED_RE = re.compile(r"\b([a-zA-Z][a-zA-Z0-9+.-]*://)([^\s:/@]+):([^\s@]+)@")
# MTProto-прокси: секрет — это и есть доступ, и стоит он ДО «@» без двоеточия
# (mtproto://секрет@host:port), то есть шаблон логина-пароля его не видит.
_MTPROXY_SECRET_RE = re.compile(r"\b(mtproto://)([^\s/@]+)@", re.IGNORECASE)
# То же в ссылке tg://proxy / t.me/proxy: секрет в параметре secret=.
_MTPROXY_LINK_SECRET_RE = re.compile(r"([?&]secret=)[^\s&#]+", re.IGNORECASE)


def _mask_url_creds(value: str) -> str:
    value = _URL_CRED_RE.sub(lambda m: f"{m.group(1)}{m.group(2)}:{_MASK}@", value)
    value = _MTPROXY_SECRET_RE.sub(lambda m: f"{m.group(1)}{_MASK}@", value)
    return _MTPROXY_LINK_SECRET_RE.sub(lambda m: f"{m.group(1)}{_MASK}", value)

# Ключи ИИ-провайдеров: Anthropic (sk-ant-…), OpenRouter (sk-or-v1-…), OpenAI
# (sk-…, sk-proj-…). Попадали в лог текстом ошибки SDK и в ответ владельцу.
_API_KEY_RE = re.compile(r"\bsk-(?:ant-|or-|proj-|svcacct-)?[A-Za-z0-9_-]{20,}")

# Заголовок авторизации целиком: что бы ни стояло после Bearer — это ключ.
_BEARER_RE = re.compile(r"\b(Bearer)\s+[A-Za-z0-9._~+/:=-]{8,}")

# Токен сессии мини-аппа (mini_app_auth.make_token): uid:ts[:sid][:wN]:подпись.
# Двухчасовой ключ ко всем данным владельца.
_MINIAPP_TOKEN_RE = re.compile(
    r"\b\d{1,19}:\d{9,11}(?::[A-Za-z0-9_-]{0,128})?(?::w\d{9,11})?:[0-9a-f]{24}\b")


def mask_bot_token(token: str | None) -> str:
    """Токен бота → «<id>:***». По id можно найти бота, секрет не раскрыт.

    Не логировать ни начало, ни конец секретной части: и то и другое сужает
    перебор, а хвост — это прямо кусок ключа.
    """
    if not token:
        return _MASK
    m = _BOT_TOKEN_RE.match(str(token).strip())
    if m:
        return f"{m.group(1)}:{_MASK}"
    return _MASK


def mask_session(session_str: str | None) -> str:
    """Строка сессии → «***». Куски строки сессии наружу не отдаём никогда."""
    return _MASK if session_str else _MASK


def redact_secrets(text: str | None, limit: int = 2000) -> str:
    """Вычистить секреты из произвольного текста (ошибка, ответ API, лог).

    Ставится на узких местах — там, где текст уходит наружу, — чтобы утечка не
    зависела от того, вспомнил ли автор конкретного места про маскирование.
    """
    if not text:
        return ""
    s = str(text)[:limit]
    s = _SESSION_RE.sub(_MASK, s)
    s = _BEARER_RE.sub(lambda m: f"{m.group(1)} {_MASK}", s)
    s = _API_KEY_RE.sub(_MASK, s)
    s = _MINIAPP_TOKEN_RE.sub(_MASK, s)
    s = _BOT_TOKEN_RE.sub(lambda m: f"{m.group(1)}:{_MASK}", s)
    s = _mask_url_creds(s)
    return s


# Ключи, значение которых наружу не уходит НИКОГДА, чем бы оно ни выглядело.
# Это имена колонок с секретами (`tg_accounts.session_str`, пароль 2FA,
# api_hash) и их обычные написания.
#
# Чего здесь намеренно НЕТ и почему:
#   * `token` — под этим ключом мини-апп получает свой токен входа; токен бота
#     ловится ниже по форме значения;
#   * `session` — под этим ключом владелец выгружает СВОЮ сессию (кнопка
#     «экспорт сессии», owner-scoped) и должен получить её целиком;
#   * `proxy_url` — его нельзя гасить целиком: экран печатает ХОСТ прокси
#     (`(p.proxy_url||'').split('@').pop()`), и «***» вместо значения оставил
#     бы список прокси без имён. Поэтому он закрыт иначе — ниже, в
#     URL_CRED_FIELD_NAMES: из значения вырезается только пароль.
#     (Прежняя причина исключения — «приложение отправляет URL назад, когда
#     проверяет сессию через этот прокси» — больше не действует: адрес
#     выбранного прокси сервер берёт у себя по proxy_id, см.
#     services/session_importer.py.)
SENSITIVE_FIELD_NAMES = frozenset({
    "session_str", "session_string", "string_session",
    "api_hash", "app_hash",
    "password", "passwd", "twofa_password", "two_fa_password",
    "password_2fa", "cloud_password", "new_password", "current_password",
    "twofa_enc",
    "bot_token", "token_plain", "secret", "admin_secret",
})
_SECRET_KEYS = SENSITIVE_FIELD_NAMES

# Ключи, у которых наружу уходит САМО значение, но без пароля внутри: адрес
# нужен читателю, доступ — нет. Гасить такой ключ целиком нельзя (экран
# показывает хост), оставлять как есть — тоже: в `socks5://user:pass@host` к
# клиенту уезжает рабочий доступ к чужой сети.
#
# Почему это не делается для ВСЕХ строк ответа подряд: владелец хранит в
# сейфе свои сообщения, и в них бывают ссылки с логином и паролем, которые он
# сохранил нарочно. Вычищать их — это уже не защита, а порча его собственных
# данных. Поэтому правило привязано к именам полей, где значение заведомо
# является адресом доступа.
URL_CRED_FIELD_NAMES = frozenset({"proxy_url", "cf_relay_url", "webhook_url"})
_URL_CRED_KEYS = URL_CRED_FIELD_NAMES

# Минимальная длина строки, в которой вообще может уместиться секрет по форме:
# 6 цифр + двоеточие + 30 символов. Короче — не проверяем, и это делает проход
# по ответу почти бесплатным: подавляющая часть полей короткая.
_MIN_SECRET_LEN = 37

# Потолок вложенности: ответы API — плоские структуры, а цикл в данных (или
# просто очень глубокая вложенность) не должен превращаться в рекурсию без дна.
_MAX_SCRUB_DEPTH = 12


def _scrub_str(value: str) -> str:
    """Вычистить токен бота ПО ФОРМЕ значения, где бы он ни лежал.

    Строку сессии здесь НЕ ищем намеренно. Её шаблон — «1» плюс 80+ символов
    base64, а ответы этого API несут base64-картинки (QR входа в аккаунт
    отдаётся как data:image/png;base64,...). Внутри такого блока `+` и `/`
    создают границы слова, и шаблон сессии совпал бы с куском картинки — QR
    приехал бы битым. Сессия закрыта по ИМЕНИ ключа (_SECRET_KEYS), а форма
    токена бота с base64 не пересекается: двоеточия в base64 не бывает.
    """
    if len(value) < _MIN_SECRET_LEN or ":" not in value:
        return value
    return _BOT_TOKEN_RE.sub(lambda m: f"{m.group(1)}:{_MASK}", value)


@functools.lru_cache(maxsize=4096)
def _key_kind(key: str) -> int:
    """0 — обычный ключ, 1 — секрет целиком, 2 — адрес с паролем внутри.

    Ключей в ответах — десятки разных на сотни тысяч вхождений, поэтому
    `lower()` и проверка по наборам считаются один раз на имя ключа.
    """
    low = key.lower()
    if low in _SECRET_KEYS:
        return 1
    if low in _URL_CRED_KEYS:
        return 2
    return 0


# Значения, в которых секрета быть не может по типу: их не обходим вовсе.
_PLAIN_TYPES = frozenset({int, float, bool, type(None)})


def scrub_payload(data, _depth: int = 0):
    """Последний барьер перед отдачей данных наружу: секретов в ответе нет.

    Ставится в единственной двери ответа API, а не в 500 обработчиках. Смысл
    именно в этом: обработчик, который завтра напишут через `SELECT *` по
    таблице с секретами, не сможет отдать их клиенту, даже если автор о
    секретах не подумал.

    Возвращает исходный объект, если чистить нечего — большие ответы не
    копируются лишний раз. Копия словаря/списка заводится только при первой
    замене: проход идёт по каждому ответу API, и на мегабайтных ответах
    (топология сети, здоровье флота) прежний обход со сборкой копии каждого
    словаря занимал больше половины времени ручки.
    """
    if _depth > _MAX_SCRUB_DEPTH:
        return data
    t = type(data)
    if t in _PLAIN_TYPES:
        return data
    if t is str or isinstance(data, str):
        return _scrub_str(data)
    deeper = _depth + 1
    if isinstance(data, dict):
        out = None
        for key, val in data.items():
            kind = _key_kind(key) if isinstance(key, str) else 0
            if kind == 1:
                new = _MASK if val not in (None, "", b"") else val
            elif kind == 2 and isinstance(val, str) and ("@" in val or "secret=" in val):
                new = _mask_url_creds(val)
                if new == val:
                    new = val  # без изменений — тот же объект
            elif type(val) in _PLAIN_TYPES:
                continue
            elif type(val) is str:
                if deeper > _MAX_SCRUB_DEPTH or len(val) < _MIN_SECRET_LEN or ":" not in val:
                    continue
                new = _scrub_str(val)
            else:
                new = scrub_payload(val, deeper)
            if new is not val:
                if out is None:
                    out = dict(data)
                out[key] = new
        if out is None:
            return data
        return out
    if isinstance(data, (list, tuple)):
        items = None
        for i, v in enumerate(data):
            if type(v) in _PLAIN_TYPES:
                continue
            n = scrub_payload(v, deeper)
            if n is not v:
                if items is None:
                    items = list(data)
                items[i] = n
        if items is None:
            return data
        return type(data)(items) if isinstance(data, tuple) else items
    return data


# ── Access-лог без секретов в строке запроса (D19) ───────────────────────
#
# aiohttp по умолчанию пишет в access-лог строку запроса целиком. Билет
# мини-аппа (`ticket`), старый токен (`token`), initData и ключи API — всё,
# что ходит в query, оказалось бы в логах платформы. Логгер ниже пишет путь
# и имена параметров, а значения секретных параметров заменяет на «***».

_SECRET_QUERY_KEYS = frozenset({
    "token", "ticket", "initdata", "init_data", "tgwebappdata", "key",
    "api_key", "apikey", "secret", "password", "hash", "sig", "signature",
    "code", "state", "access_token", "client_secret", "hub.verify_token",
})


# Адреса, где секрет — сам кусок пути: входящие вебхуки сценариев и CRM.
# Токен в адресе — единственная защита этих точек, в журнале его быть не должно.
_SECRET_PATH_RE = re.compile(r"^(/webhook/(?:scenario|crm|flow)/)[^/?]+")


def redact_path(path: str) -> str:
    """`/webhook/scenario/abc` → `/webhook/scenario/***`."""
    return _SECRET_PATH_RE.sub(lambda m: m.group(1) + _MASK, path)


def redact_query(path_qs: str) -> str:
    """`/a?token=x&page=2` → `/a?token=***&page=2`; секрет в пути — тоже «***»."""
    from urllib.parse import unquote_plus

    path_qs = redact_path(path_qs)
    if "?" not in path_qs:
        return path_qs
    path, _, qs = path_qs.partition("?")
    parts = []
    for item in qs.split("&"):
        k, eq, _v = item.partition("=")
        if eq and unquote_plus(k).lower() in _SECRET_QUERY_KEYS:
            parts.append(f"{k}={_MASK}")
        else:
            parts.append(item)
    return f"{path}?{'&'.join(parts)}"


try:
    from aiohttp.abc import AbstractAccessLogger as _AbstractAccessLogger

    class RedactingAccessLogger(_AbstractAccessLogger):
        """Access-лог aiohttp с вычищенной строкой запроса."""

        def log(self, request, response, time):  # noqa: A002 — сигнатура aiohttp
            try:
                remote = request.remote or "-"
                line = redact_query(request.path_qs)
                self.logger.info(
                    '%s "%s %s" %s %s %.3fs',
                    remote, request.method, line, response.status,
                    response.body_length, time,
                )
            except Exception:
                pass
except Exception:  # aiohttp нет — модулю есть что делать и без логгера
    RedactingAccessLogger = None  # type: ignore[assignment,misc]


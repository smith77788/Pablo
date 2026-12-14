"""Telegram Mini App — initData validation and session tokens."""
from __future__ import annotations

import functools
import hashlib
import hmac
import json
import logging
import re
import time
import urllib.parse
from typing import Optional

log = logging.getLogger(__name__)

# Ниже этой длины строка заведомо не токен бота (настоящий — около 46 символов:
# "1234567890:AA...").
_MIN_SIGNING_SECRET = 16
# Насколько auth_date может опережать наши часы (рассинхрон, секунды).
_INIT_DATA_FUTURE_SKEW = 300
# Сколько живут права на ЗАПИСЬ после подписи Telegram (auth_date в initData).
# initData годится для входа сутки (INIT_DATA_MAX_AGE), но перехваченная строка
# входа — из лога, истории браузера, чужого прокси — не должна сутки давать
# право что-то менять: удалять аккаунты, выгружать сессии, запускать операции.
# Через час после открытия мини-аппа чтение продолжает работать, а изменение
# требует открыть приложение заново (свежая подпись Telegram).
INIT_DATA_MAX_AGE = 86400
WRITE_WINDOW = 3600


@functools.lru_cache(maxsize=1)
def _complain_no_secret() -> None:
    """Пожаловаться один раз за процесс — иначе зальём лог на каждом запросе."""
    log.error(
        "mini_app_auth: BOT_TOKEN не задан (или не похож на токен) — вход в "
        "мини-апп отключён. Подпись сессий выводится из токена бота; из пустой "
        "строки получается общеизвестный ключ, и тогда сессию подделывает кто "
        "угодно от имени любого владельца. Задайте BOT_TOKEN (или "
        "MANAGER_BOT_TOKEN) и перезапустите."
    )


def signing_secret_ok(secret: Optional[str]) -> bool:
    """Годится ли строка как ключ подписи входа.

    Ключ выводится из токена бота: sha256(token). Пустая строка — тоже «ключ»,
    только общеизвестный: sha256(b"") — константа, подпись с ней подделывается
    за секунду. Дальше это полный обход входа: злоумышленник подписывает токен
    с ЛЮБЫМ user_id и работает от имени любого владельца — его аккаунты, строки
    сессий, операции, платежи. Хуже всего, что снаружи всё выглядит рабочим:
    мини-апп открывается, вход «проходит».

    Пустой токен — не теория. Веб-роль (INFRAGRAM_ROLE=web) поднимается
    отдельным процессом, переменную легко не донести до неё при редеплое или
    переименовании, и os.getenv молча вернёт "".

    Поэтому пустой (или явно не похожий на токен) секрет — отказ, а не тихая
    работа с нулевым ключом.
    """
    if not secret or len(secret.strip()) < _MIN_SIGNING_SECRET:
        _complain_no_secret()
        return False
    return True


def validate_init_data(init_data: str, bot_token: str) -> Optional[dict]:
    """Validate Telegram Mini App initData using HMAC-SHA256.
    Returns user dict on success, None on failure.
    """
    if not signing_secret_ok(bot_token):
        return None
    try:
        parsed = dict(urllib.parse.parse_qsl(init_data, keep_blank_values=True))
        hash_value = parsed.pop("hash", None)
        if not hash_value:
            return None
        data_check = "\n".join(f"{k}={v}" for k, v in sorted(parsed.items()))
        secret = hmac.new(b"WebAppData", bot_token.encode(), hashlib.sha256).digest()
        computed = hmac.new(secret, data_check.encode(), hashlib.sha256).hexdigest()
        if not hmac.compare_digest(computed, hash_value):
            return None
        auth_date = int(parsed.get("auth_date", 0))
        age = time.time() - auth_date
        # Дата из будущего — не «очень свежая подпись», а признак подделки или
        # сбитых часов: такая строка прожила бы сутки сверх положенного.
        if age > INIT_DATA_MAX_AGE or age < -_INIT_DATA_FUTURE_SKEW:
            return None
        user = json.loads(parsed.get("user", "{}"))
        if not isinstance(user, dict):
            return None
        uid = int(user.get("id", 0))
        # Без пользователя (вход из inline-режима/чужого контекста) или с
        # нелепым id — не вход: токен на id 0 ничей и открывает ничьё.
        if uid <= 0:
            return None
        return {
            "user_id": uid,
            "username": user.get("username", ""),
            "first_name": user.get("first_name", ""),
            "auth_date": auth_date,
        }
    except Exception:
        return None


def write_deadline(auth_date: int, now: float | None = None) -> int:
    """До какого момента (unix) токен вправе менять данные.

    auth_date — время подписи initData. Для входа без initData (привязанное
    устройство) передаётся время выдачи токена. Нет даты (0) — окно уже
    закрыто: молча выдать полный час по строке без даты нельзя.
    """
    now = int(now if now is not None else time.time())
    # Подпись «из будущего» (рассинхрон часов в пределах допуска) не продлевает
    # окно сверх часа от текущего момента.
    return min(int(auth_date or 0), now) + WRITE_WINDOW


def make_token(user_id: int, bot_token: str, sid: str | None = None,
               write_until: int | None = None) -> str:
    """Generate a 2-hour session token.

    sid — номер сеанса владельца (services/owner_sessions): с ним токен
    становится отзывным — завершённый сеанс отбивается на каждом запросе.
    write_until — до какого момента токен вправе менять данные (write_deadline);
    подписан вместе с остальным, подменить нельзя.
    Формат `uid:ts:sid:w<write_until>:sig`, без write_until — прежний
    `uid:ts:sid:sig`, без sid — `uid:ts:sig`.
    """
    if not signing_secret_ok(bot_token):
        # Выдать токен, подписанный общеизвестным ключом, хуже чем не выдать
        # ничего: он выглядит настоящим и открывает вход кому угодно.
        raise ValueError("нет ключа подписи: BOT_TOKEN не задан")
    ts = int(time.time())
    sid = str(sid or "").replace(":", "")
    if write_until is not None:
        payload = f"{user_id}:{ts}:{sid}:w{int(write_until)}"
    else:
        payload = f"{user_id}:{ts}:{sid}" if sid else f"{user_id}:{ts}"
    secret = hashlib.sha256(bot_token.encode()).digest()
    sig = hmac.new(secret, payload.encode(), hashlib.sha256).hexdigest()[:24]
    return f"{payload}:{sig}"


def _parse_token_full(token: str, bot_token: str, max_age: int = 7200
                      ) -> tuple[Optional[int], Optional[str], Optional[int]]:
    """Проверить токен → (uid, sid, write_until). None в полях — нет данных."""
    if not signing_secret_ok(bot_token):
        return None, None, None
    try:
        parts = token.split(":")
        write_until = None
        if len(parts) == 3:
            uid, ts_s, sig = parts
            sid = None
            payload = f"{uid}:{ts_s}"
        elif len(parts) == 4:
            uid, ts_s, sid, sig = parts
            if not sid:
                return None, None, None
            payload = f"{uid}:{ts_s}:{sid}"
        elif len(parts) == 5:
            uid, ts_s, sid, wu, sig = parts
            if not wu.startswith("w"):
                return None, None, None
            write_until = int(wu[1:])
            payload = f"{uid}:{ts_s}:{sid}:{wu}"
            sid = sid or None
        else:
            return None, None, None
        if not -_INIT_DATA_FUTURE_SKEW <= time.time() - int(ts_s) <= max_age:
            return None, None, None
        secret = hashlib.sha256(bot_token.encode()).digest()
        expected = hmac.new(secret, payload.encode(), hashlib.sha256).hexdigest()[:24]
        if not hmac.compare_digest(expected, sig):
            return None, None, None
        if int(uid) <= 0:
            return None, None, None
        return int(uid), sid, write_until
    except Exception:
        return None, None, None


def parse_token_sid(token: str, bot_token: str,
                    max_age: int = 7200) -> tuple[Optional[int], Optional[str]]:
    """Проверить токен → (uid, sid). sid None — токен без номера сеанса."""
    uid, sid, _wu = _parse_token_full(token, bot_token, max_age)
    return uid, sid


def token_write_expired(token: str, bot_token: str, now: float | None = None) -> bool:
    """Истекло ли у токена окно записи (WRITE_WINDOW).

    True только для настоящего (подписанного) токена с окном, которое уже
    закрылось. Токен без окна (выдан до этой проверки или служебными
    скриптами) доживает свои два часа как раньше; все новые входы получают
    окно (mini_app_api.auth, pair_exchange). Невалидный токен — не наша забота:
    его отбивает проверка входа в самой ручке.
    """
    uid, _sid, wu = _parse_token_full(token, bot_token)
    if not uid or wu is None:
        return False
    return (now if now is not None else time.time()) > wu


def parse_token(token: str, bot_token: str, max_age: int = 7200) -> Optional[int]:
    """Validate a session token, return user_id or None."""
    return parse_token_sid(token, bot_token, max_age)[0]


# ── Пропуск для одной ссылки ────────────────────────────────────────────────
#
# Токен сессии раньше ездил в строке запроса (`?token=`): так открывались
# выгрузки во внешнем браузере (`tg.openLink`), нативное сохранение файла
# (`tg.downloadFile`) и живой поток (EventSource не умеет заголовки). Строка
# запроса оседает в журнале доступа aiohttp, в логах платформы и в истории
# внешнего браузера — то есть двухчасовой ключ ко ВСЕМ данным владельца
# лежал там, куда владелец не заглядывает. SECURITY.md это прямо запрещает.
#
# Пропуск отличается от токена тремя вещами: подписан с другой меткой (токеном
# сессии его не подменить и наоборот), привязан к ОДНОМУ пути и живёт столько,
# сколько нужно одной ссылке. Утёкший пропуск выгрузки через две минуты мёртв
# и ничего, кроме этой выгрузки, не открывал.

URL_TICKET_TTL = 120
# EventSource переподключается САМ, повторяя тот же адрес, поэтому пропуск
# потока живёт как сессия; сервер всё равно закрывает поток по его сроку.
EVENTS_PATH = "/api/miniapp/events"
EVENTS_TICKET_TTL = 7200


def url_ticket_ttl(path: str) -> int:
    return EVENTS_TICKET_TTL if path == EVENTS_PATH else URL_TICKET_TTL


def _ticket_sig(uid: int, ts: int, path: str, bot_token: str,
                sid: str | None = None) -> str:
    secret = hashlib.sha256(bot_token.encode()).digest()
    message = (f"url-ticket-v2|{uid}|{ts}|{sid}|{path}" if sid
               else f"url-ticket|{uid}|{ts}|{path}")
    return hmac.new(secret, message.encode(), hashlib.sha256).hexdigest()[:32]


def make_url_ticket(user_id: int, bot_token: str, path: str,
                    sid: str | None = None) -> str:
    """Sign one GET path, bound to the originating owner session when supplied.

    Legacy pure callers retain the three-field format. HTTP entry points must
    require a session-bound ticket to enforce revocation; the legacy format
    cannot identify the originating session.
    """
    if not signing_secret_ok(bot_token):
        raise ValueError("нет ключа подписи: BOT_TOKEN не задан")
    if sid is not None and not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", sid):
        raise ValueError("неверный номер сеанса")
    ts = int(time.time())
    uid = int(user_id)
    signature = _ticket_sig(uid, ts, path, bot_token, sid)
    payload = f"{uid}.{ts}.{sid}" if sid else f"{uid}.{ts}"
    return f"{payload}.{signature}"


def parse_url_ticket_sid(ticket: str, bot_token: str,
                         path: str) -> tuple[Optional[int], Optional[str]]:
    """Validate path, expiry and session signature; return (uid, sid)."""
    if not signing_secret_ok(bot_token) or not ticket:
        return None, None
    try:
        parts = ticket.split(".")
        if len(parts) == 3:
            uid_s, ts_s, sig = parts
            sid = None
        elif len(parts) == 4:
            uid_s, ts_s, sid, sig = parts
            if not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", sid):
                return None, None
        else:
            return None, None
        uid, ts = int(uid_s), int(ts_s)
        if uid <= 0 or not 0 <= time.time() - ts <= url_ticket_ttl(path):
            return None, None
        expected = _ticket_sig(uid, ts, path, bot_token, sid)
        if not hmac.compare_digest(expected, sig):
            return None, None
        return uid, sid
    except (TypeError, ValueError, AttributeError):
        return None, None


def parse_url_ticket(ticket: str, bot_token: str, path: str) -> Optional[int]:
    """Compatibility helper: validate a bound or legacy ticket for one path."""
    return parse_url_ticket_sid(ticket, bot_token, path)[0]

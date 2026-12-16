"""Единый разбор строки прокси: форматы ввода, схема, кортеж для Telethon.

Зачем отдельный модуль. До него разбор жил в трёх местах и расходился:

* экраны (мини-апп, бот) принимали ``socks5://``, ``socks4://`` и ``http://``
  и записывали тип в ``user_proxies.proxy_type``;
* проверка живости (``proxy_selector.probe_proxy``) ходила через
  ``aiohttp_socks`` и схему уважала — HTTP-прокси честно показывался живым;
* а настоящее подключение аккаунта (``account_manager._parse_proxy``) всегда
  собирало кортеж ``socks.SOCKS5``. HTTP- и SOCKS4-прокси аккаунту подключались
  как SOCKS5 и не работали, хотя экран показывал их зелёными.

Плюс поставщики прокси отдают списки без схемы — ``host:port:login:password``
или ``login:password@host:port`` (оба формата принимает и TeleRaptor). Раньше
такая строка отбраковывалась целиком («должен начинаться с socks5://»), и
владелец переписывал сотни строк руками.

Модуль чистый: без БД, без сети (кроме явной асинхронной
``detect_proxy_scheme``), тестируется напрямую.
"""
from __future__ import annotations

import asyncio
import ipaddress
import re
import time
from dataclasses import dataclass

# Схемы, которые реально умеет транспорт аккаунтов (Telethon через
# python-socks/PySocks) и проверка живости (aiohttp_socks).
SUPPORTED_SCHEMES = ("socks5", "socks4", "http", "mtproto")
# Схемы, через которые возможен обычный TCP-туннель (aiohttp_socks, PySocks).
# MTProto-прокси (MTProxy) туннелем не является: он понимает только
# обфусцированный MTProto до Telegram, поэтому HTTP-проверки и определение
# страны по выходному IP через него невозможны.
TUNNEL_SCHEMES = ("socks5", "socks4", "http")

# Синонимы, которые встречаются в выгрузках поставщиков. socks5h/socks4a —
# «резолвить имя на стороне прокси»; Telethon и так шлёт rdns=True, так что
# это та же схема. https:// у поставщиков почти всегда означает HTTP-прокси с
# CONNECT (TLS до самого прокси ни Telethon, ни aiohttp_socks не умеют), поэтому
# честнее отказать, чем молча подключать не тем протоколом.
_SCHEME_ALIASES = {
    "socks5": "socks5",
    "socks5h": "socks5",
    "socks": "socks5",
    "socks4": "socks4",
    "socks4a": "socks4",
    "http": "http",
    "mtproto": "mtproto",
    "mtproxy": "mtproto",
}

# Номера типов PySocks (socks.SOCKS4 == 1, socks.SOCKS5 == 2, socks.HTTP == 3).
# Telethon принимает их и при python-socks (см. Connection._parse_proxy), а
# держать константы здесь — значит не тянуть PySocks в чистый модуль.
_PYSOCKS_TYPE = {"socks4": 1, "socks5": 2, "http": 3}

_HOST_RE = re.compile(r"^[A-Za-z0-9.\-]+$")


class ProxyFormatError(ValueError):
    """Строку нельзя разобрать как прокси. ``code`` — машинная причина,
    ``str(exc)`` — объяснение владельцу по-русски."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


@dataclass(frozen=True)
class ParsedProxy:
    scheme: str            # socks5 | socks4 | http
    host: str
    port: int
    username: str | None
    password: str | None
    scheme_explicit: bool  # схема была в строке (а не подставлена по умолчанию)
    secret: str | None = None  # MTProxy: секрет в hex (32 или dd + 32 символа)

    @property
    def is_mtproto(self) -> bool:
        return self.scheme == "mtproto"

    @property
    def url(self) -> str:
        """Каноническая запись ``scheme://[user[:pass]@]host:port``.

        Креды не URL-кодируются: так их уже хранят и разбирают все прежние
        потребители (``rsplit('@')`` + ``split(':', 1)``), и смена записи
        поменяла бы ``proxy_fp`` — дедуп перестал бы узнавать прокси,
        добавленные раньше.
        """
        host = f"[{self.host}]" if ":" in self.host else self.host
        if self.is_mtproto:
            return f"mtproto://{self.secret}@{host}:{self.port}"
        cred = ""
        if self.username is not None:
            cred = self.username
            if self.password is not None:
                cred += f":{self.password}"
            cred += "@"
        return f"{self.scheme}://{cred}{host}:{self.port}"

    def telethon_tuple(self) -> tuple:
        """Кортеж ``proxy=`` для ``TelegramClient`` в порядке PySocks:
        (тип, хост, порт, rdns, логин, пароль). Для MTProxy — ``MTProxyTuple``
        (хост, порт, секрет): его подключают не ``proxy=`` с обфускацией, а
        своим классом соединения (см. ``mtproxy_connection_class``)."""
        if self.is_mtproto:
            return MTProxyTuple((self.host, self.port, self.secret))
        return (_PYSOCKS_TYPE[self.scheme], self.host, self.port, True,
                self.username, self.password)


class MTProxyTuple(tuple):
    """(хост, порт, секрет) MTProto-прокси. Отдельный тип, чтобы транспорт
    аккаунта отличал его от кортежа SOCKS/HTTP и выбирал класс соединения."""

    @property
    def secret(self) -> str:
        return self[2]


def mtproxy_connection_class(secret: str):
    """Класс соединения Telethon под секрет MTProxy: ``dd``-секрет требует
    RandomizedIntermediate (иначе Telethon отказывает), обычный —
    Intermediate."""
    from telethon.network.connection import (
        ConnectionTcpMTProxyIntermediate,
        ConnectionTcpMTProxyRandomizedIntermediate,
    )
    if str(secret).lower().startswith("dd"):
        return ConnectionTcpMTProxyRandomizedIntermediate
    return ConnectionTcpMTProxyIntermediate


def _normalize_mtproxy_secret(raw: str) -> str:
    """Секрет из ссылки → hex. Ссылки бывают и с base64-секретом."""
    import base64
    import binascii

    sec = (raw or "").strip()
    if not sec:
        raise ProxyFormatError("secret", "У MTProto-прокси не указан секрет")
    if re.fullmatch(r"[0-9a-fA-F]+", sec):
        data = bytes.fromhex(sec) if len(sec) % 2 == 0 else b""
    else:
        try:
            data = base64.urlsafe_b64decode(sec + "=" * (-len(sec) % 4))
        except (binascii.Error, ValueError):
            data = b""
    if data[:1] == b"\xee" and len(data) > 17:
        raise ProxyFormatError(
            "secret", "MTProto-прокси с маскировкой под TLS (секрет ee…) не "
            "поддерживается клиентом аккаунтов — возьмите у поставщика секрет "
            "dd… или обычный")
    if len(data) == 17 and data[0] == 0xDD:
        return data.hex()
    if len(data) == 16:
        return data.hex()
    raise ProxyFormatError("secret", "Секрет MTProto-прокси должен быть 16 байт "
                           "(32 шестнадцатеричных символа) или dd + 32 символа")


def _parse_mtproxy_link(raw: str) -> ParsedProxy | None:
    """``tg://proxy?server=&port=&secret=`` и ``https://t.me/proxy?…``."""
    from urllib.parse import parse_qs, urlsplit

    low = raw.lower()
    if not (low.startswith("tg://proxy") or re.match(
            r"^(https?://)?(t\.me|telegram\.me|telegram\.dog)/proxy\?", low)):
        return None
    if not low.startswith(("tg://", "http://", "https://")):
        raw = "https://" + raw
    q = parse_qs(urlsplit(raw).query)
    server = (q.get("server") or [""])[0]
    host = _check_host(server)
    port = _parse_port((q.get("port") or [""])[0])
    secret = _normalize_mtproxy_secret((q.get("secret") or [""])[0])
    return ParsedProxy(scheme="mtproto", host=host, port=port, username=None,
                       password=None, scheme_explicit=True, secret=secret)


def _parse_port(raw: str) -> int:
    raw = (raw or "").strip()
    if not raw.isdigit():
        raise ProxyFormatError("port", "Порт прокси должен быть числом")
    port = int(raw)
    if not 1 <= port <= 65535:
        raise ProxyFormatError("port", "Порт прокси должен быть от 1 до 65535")
    return port


def _check_host(host: str) -> str:
    host = (host or "").strip()
    if host.startswith("[") and host.endswith("]"):
        host = host[1:-1]
    if not host:
        raise ProxyFormatError("host", "Не указан адрес прокси")
    try:
        ipaddress.ip_address(host)
        return host
    except ValueError:
        pass
    if not _HOST_RE.match(host) or ".." in host or host.startswith((".", "-")):
        raise ProxyFormatError("host", "Адрес прокси содержит недопустимые символы")
    return host


def _split_hostport(part: str) -> tuple[str, int]:
    part = part.strip()
    if part.startswith("["):  # [IPv6]:port
        end = part.find("]")
        if end < 0 or not part[end + 1:].startswith(":"):
            raise ProxyFormatError("format", "Не удалось разобрать адрес IPv6 прокси")
        return _check_host(part[1:end]), _parse_port(part[end + 2:])
    if part.count(":") != 1:
        raise ProxyFormatError("format", "Ожидалось «адрес:порт»")
    host, port = part.split(":", 1)
    return _check_host(host), _parse_port(port)


def _split_creds(part: str) -> tuple[str | None, str | None]:
    if part == "":
        raise ProxyFormatError("format", "Пустые логин и пароль перед «@»")
    if ":" in part:
        user, password = part.split(":", 1)
        return user, password
    return part, None


def parse_proxy(line: str, default_scheme: str = "socks5") -> ParsedProxy:
    """Разобрать строку прокси в любом из принятых форматов.

    Принимается:
      * ``scheme://[login:password@]host:port`` (socks5, socks5h, socks4,
        socks4a, http);
      * ``login:password@host:port`` и ``host:port@login:password``;
      * ``host:port:login:password`` (формат большинства поставщиков);
      * ``host:port``.

    Строка без схемы получает ``default_scheme`` и ``scheme_explicit=False`` —
    по этому флагу импорт решает, определять ли протокол проверкой.
    Бросает ``ProxyFormatError`` с русским объяснением.
    """
    raw = (line or "").strip()
    if not raw:
        raise ProxyFormatError("empty", "Пустая строка прокси")
    if len(raw) > 500:
        raise ProxyFormatError("too_long", "Строка прокси слишком длинная: максимум 500 символов")
    if any(ch.isspace() for ch in raw):
        raise ProxyFormatError("format", "В строке прокси не должно быть пробелов")

    link = _parse_mtproxy_link(raw)
    if link is not None:
        return link

    scheme = None
    if "://" in raw:
        sch, raw = raw.split("://", 1)
        scheme = _SCHEME_ALIASES.get(sch.lower())
        if scheme is None:
            raise ProxyFormatError(
                "scheme",
                "Поддерживаются прокси SOCKS5, SOCKS4, HTTP и MTProto "
                "(socks5://, socks4://, http://, ссылка tg://proxy)")
        raw = raw.rstrip("/")
        if "/" in raw or "?" in raw or "#" in raw:
            raise ProxyFormatError("format", "Лишние символы после порта прокси")

    explicit = scheme is not None
    scheme = scheme or default_scheme
    if scheme == "mtproto":
        # Каноническая запись: mtproto://секрет@host:port
        if "@" not in raw:
            raise ProxyFormatError("format", "Ожидалось mtproto://секрет@адрес:порт")
        sec, hostport = raw.rsplit("@", 1)
        host, port = _split_hostport(hostport)
        return ParsedProxy(scheme="mtproto", host=host, port=port, username=None,
                           password=None, scheme_explicit=True,
                           secret=_normalize_mtproxy_secret(sec))
    if scheme not in SUPPORTED_SCHEMES:
        raise ProxyFormatError("scheme", "Неподдерживаемый тип прокси")

    user = password = None
    if "@" in raw:
        left, right = raw.rsplit("@", 1)
        # host:port@login:password — справа нет точки/скобки и слева есть порт.
        if (not explicit and re.fullmatch(r"[^:@]+:\d{1,5}", left)
                and not re.fullmatch(r"[^:@]+:\d{1,5}", right)):
            host, port = _split_hostport(left)
            user, password = _split_creds(right)
        else:
            host, port = _split_hostport(right)
            user, password = _split_creds(left)
    elif not explicit and raw.count(":") >= 3 and not raw.startswith("["):
        # host:port:login:password — пароль может содержать двоеточие.
        host, port_s, user, password = raw.split(":", 3)
        host, port = _check_host(host), _parse_port(port_s)
        if not user:
            raise ProxyFormatError("format", "Пустой логин прокси")
    else:
        host, port = _split_hostport(raw)

    return ParsedProxy(scheme=scheme, host=host, port=port, username=user,
                       password=password, scheme_explicit=explicit)


def normalize_proxy(line: str, default_scheme: str = "socks5") -> str:
    """Строка любого принятого формата → каноническая ``scheme://…``."""
    return parse_proxy(line, default_scheme=default_scheme).url


def try_parse_proxy(line: str, default_scheme: str = "socks5") -> ParsedProxy | None:
    try:
        return parse_proxy(line, default_scheme=default_scheme)
    except ProxyFormatError:
        return None


def proxy_scheme(url: str) -> str | None:
    """Тип прокси по строке (с учётом синонимов) или None, если строка не
    разбирается. Строка без схемы считается SOCKS5 — так её и подключат."""
    p = try_parse_proxy(url)
    return p.scheme if p else None


# ── Определение протокола ────────────────────────────────────────────────────
# Поставщик часто отдаёт голое «host:port:login:password» без указания типа.
# Угадать по порту нельзя (3128 бывает SOCKS5, 1080 — HTTP), поэтому протокол
# определяется рукопожатием: прокси просят открыть TCP до DC Telegram тем
# протоколом, которым аккаунт потом и будет подключаться. Это тот же путь, что
# у Telethon (python-socks), а не HTTP-запрос к api.telegram.org — HTTP-запрос
# прошёл бы и через прокси, который Telegram-DC режет.

TELEGRAM_PROBE_TARGET = ("149.154.167.51", 443)  # DC2, основной для большинства
DETECT_ORDER = ("socks5", "http", "socks4")


async def _handshake(parsed: ParsedProxy, scheme: str, timeout: float,
                     target: tuple[str, int]) -> float:
    from python_socks import ProxyType
    from python_socks.async_.asyncio import Proxy

    ptype = {"socks5": ProxyType.SOCKS5, "socks4": ProxyType.SOCKS4,
             "http": ProxyType.HTTP}[scheme]
    proxy = Proxy.create(proxy_type=ptype, host=parsed.host, port=parsed.port,
                         username=parsed.username, password=parsed.password,
                         rdns=True)
    t0 = time.monotonic()
    sock = await proxy.connect(dest_host=target[0], dest_port=target[1],
                               timeout=timeout)
    elapsed = (time.monotonic() - t0) * 1000.0
    try:
        sock.close()
    except Exception:
        pass
    return elapsed


async def detect_proxy_scheme(line: str, timeout: float = 6.0,
                              target: tuple[str, int] | None = None,
                              order: tuple[str, ...] = DETECT_ORDER,
                              recheck_scheme: bool = False,
                              any_scheme: bool = False) -> dict:
    """Определить протокол прокси рукопожатием до DC Telegram.

    Если схема в строке указана явно — проверяется только она (владелец знает
    лучше; подменять его выбор нельзя). ``recheck_scheme=True`` — исключение
    для проверки уже сохранённого прокси, который по своей схеме не ответил:
    тогда сначала пробуются ДРУГИЕ протоколы, а записанный — последним.
    ``any_scheme=True`` — строка уже канонизирована (схема в ней подставлена
    по умолчанию, владелец её не указывал): пробуются все протоколы. Пробы
    идут одновременно; при ничьей побеждает протокол раньше в ``order``.
    Возвращает
    ``{"ok": bool, "scheme": str|None, "url": str|None, "latency_ms": int|None,
    "error": str|None}``; ``url`` — каноническая запись с найденной схемой.
    """
    target = target or TELEGRAM_PROBE_TARGET
    try:
        parsed = parse_proxy(line)
    except ProxyFormatError as exc:
        return {"ok": False, "scheme": None, "url": None, "latency_ms": None,
                "error": str(exc)}
    if parsed.is_mtproto:
        # У MTProxy выбирать протокол не из чего; живость проверяет
        # proxy_selector.probe_proxy настоящим MTProto-обменом.
        return {"ok": False, "scheme": None, "url": None, "latency_ms": None,
                "error": "Протокол MTProto-прокси не определяется рукопожатием SOCKS/HTTP"}
    if recheck_scheme:
        candidates = tuple(x for x in order if x != parsed.scheme) + (parsed.scheme,)
    elif parsed.scheme_explicit and not any_scheme:
        candidates = (parsed.scheme,)
    else:
        candidates = tuple(order)
    # Протоколы пробуются ОДНОВРЕМЕННО, побеждает первый ответивший. По
    # очереди нельзя: HTTP-прокси, получив SOCKS5-приветствие, молча ждёт
    # строку запроса до тайм-аута (так ведут себя squid и большинство
    # поставщиков), и каждая HTTP-строка стоила бы полного тайм-аута.
    # При ничьей (порт понимает несколько протоколов) — порядок ``order``.
    errors: dict[str, str] = {}

    async def _try(scheme: str):
        try:
            ms = await asyncio.wait_for(
                _handshake(parsed, scheme, timeout, target), timeout + 1.0)
            return scheme, ms
        except asyncio.TimeoutError:
            errors[scheme] = "Прокси не ответил за отведённое время"
        except Exception as exc:  # отказ рукопожатия/авторизации/сети
            errors[scheme] = _ru_handshake_error(exc)
        return None

    tasks = {asyncio.ensure_future(_try(sc)): sc for sc in candidates}
    winner = None
    try:
        pending = set(tasks)
        while pending and winner is None:
            done, pending = await asyncio.wait(pending, return_when=asyncio.FIRST_COMPLETED)
            wins = [t.result() for t in done if t.result()]
            if wins:
                wins.sort(key=lambda w: candidates.index(w[0]))
                winner = wins[0]
    finally:
        for t in tasks:
            if not t.done():
                t.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
    if winner is not None:
        scheme, ms = winner
        found = ParsedProxy(scheme=scheme, host=parsed.host, port=parsed.port,
                            username=parsed.username, password=parsed.password,
                            scheme_explicit=True)
        return {"ok": True, "scheme": scheme, "url": found.url,
                "latency_ms": int(ms), "error": None}
    # Самая содержательная причина: отказ в пароле важнее тайм-аута.
    last_error = "Прокси не ответил ни по одному протоколу"
    for msg in errors.values():
        if "парол" in msg:
            last_error = msg
            break
    else:
        if errors:
            last_error = errors.get(parsed.scheme) or next(iter(errors.values()))
    return {"ok": False, "scheme": None, "url": None, "latency_ms": None,
            "error": last_error}


def _ru_handshake_error(exc: Exception) -> str:
    text = str(exc).lower()
    if "auth" in text or "407" in text or "credential" in text or "password" in text:
        return "Прокси отклонил логин или пароль"
    if "refused" in text:
        return "Прокси отказал в подключении"
    if "timed out" in text or "timeout" in text:
        return "Прокси не ответил за отведённое время"
    if "name" in text and ("resolve" in text or "known" in text):
        return "Адрес прокси не найден"
    return "Прокси не открыл соединение с Telegram"

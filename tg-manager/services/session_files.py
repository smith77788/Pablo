"""Файлы сессий продавцов: `.session` (Telethon или Pyrogram) и `.json` рядом.

Зачем. Аккаунты обычно приходят парой «`<имя>.session` + `<имя>.json`». В
`.session` — только ключ авторизации; в `.json` — данные подключения, с
которыми этот ключ создавался: модель устройства, версия системы и
приложения, языки, иногда пароль 2FA и номер. Если подключить ключ с другим
устройством, Telegram видит «тот же сеанс с другого телефона» — частая
причина ограничения сразу после покупки. Поэтому устройство из `.json`
берётся и для проверочного подключения при импорте, и сохраняется в аккаунт.

Раньше импорт читал только `.session` и только схему Telethon: `.json`
игнорировался, а Pyrogram-файл (у него другая таблица `sessions`) отклонялся
как «некорректный», хотя экран обещал «Telethon/Pyrogram».

Модуль ничего не подключает к Telegram: только разбор файлов. Подключение —
`account_manager.import_from_session_file`.
"""
from __future__ import annotations

import base64
import json
import os
import re
import sqlite3
import struct
import tempfile
from dataclasses import dataclass, field
from ipaddress import IPv4Address, IPv6Address, ip_address

# Адреса основных DC (продакшн). Нужны, когда в файле нет адреса (Pyrogram
# хранит только номер DC) или адрес не IPv4.
DC_IPV4 = {
    1: "149.154.175.53",
    2: "149.154.167.51",
    3: "149.154.175.100",
    4: "149.154.167.91",
    5: "91.108.56.130",
}

_MAX_JSON = 64 * 1024
_MAX_FIELD = 128
_LANG_RE = re.compile(r"^[a-z]{2,3}(?:[-_][a-z0-9]{2,8})?$", re.I)


class SessionFileError(ValueError):
    """Файл не подходит; текст — для владельца, по-русски."""


@dataclass(frozen=True)
class SessionKey:
    dc_id: int
    server: str
    port: int
    auth_key: bytes
    flavor: str            # "telethon" | "pyrogram"
    api_id: int | None = None
    user_id: int | None = None

    def string_session(self) -> str:
        """Строка Telethon StringSession (версия 1)."""
        try:
            addr = ip_address(self.server)
        except ValueError:
            addr = IPv4Address(DC_IPV4.get(self.dc_id, DC_IPV4[2]))
        if isinstance(addr, IPv6Address):
            fmt = ">B16sH256s"
        else:
            fmt = ">B4sH256s"
        packed = struct.pack(fmt, self.dc_id, addr.packed, self.port, self.auth_key)
        return "1" + base64.urlsafe_b64encode(packed).decode("ascii")


@dataclass(frozen=True)
class SessionJson:
    """Что из `.json` влияет на подключение и запись аккаунта."""
    device: dict = field(default_factory=dict)   # ключи как у _make_client
    api_id: int | None = None
    api_hash: str | None = None
    twofa: str | None = None
    phone: str | None = None
    user_id: int | None = None
    ignored: tuple = ()                          # поля, отброшенные проверкой


def read_session_sqlite(data: bytes) -> SessionKey:
    """Ключ из `.session` (SQLite) Telethon или Pyrogram."""
    if not data or not bytes(data[:16]).startswith(b"SQLite format 3"):
        raise SessionFileError("Это не файл .session: внутри нет базы SQLite.")
    fd, path = tempfile.mkstemp(suffix=".session")
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
        try:
            # Схема чужой базы умеет вычислять (генерируемые столбцы):
            # потолки длины и работы — services/sqlite_untrusted.py.
            from services.sqlite_untrusted import open_untrusted
            conn = open_untrusted(path)
        except sqlite3.Error as exc:
            raise SessionFileError(f"Файл .session не открывается: {exc}") from None
        try:
            try:
                cols = [r[1] for r in conn.execute("PRAGMA table_info(sessions)")]
            except sqlite3.DatabaseError:
                raise SessionFileError("Файл .session повреждён.") from None
            if not cols:
                raise SessionFileError("В файле .session нет таблицы sessions.")
            if "server_address" in cols:
                row = conn.execute(
                    "SELECT dc_id, server_address, port, auth_key FROM sessions "
                    "WHERE auth_key IS NOT NULL LIMIT 1").fetchone()
                if not row:
                    raise SessionFileError("Сессия пустая: аккаунт в ней не авторизован.")
                dc, server, port, key = row
                flavor, api_id, user_id = "telethon", None, None
            elif "auth_key" in cols and "dc_id" in cols:
                want = ["dc_id", "auth_key"] + [c for c in ("api_id", "user_id", "test_mode")
                                                 if c in cols]
                row = conn.execute(
                    f"SELECT {', '.join(want)} FROM sessions LIMIT 1").fetchone()
                if not row:
                    raise SessionFileError("Сессия пустая: аккаунт в ней не авторизован.")
                got = dict(zip(want, row))
                if got.get("test_mode"):
                    raise SessionFileError("Это сессия тестовых серверов Telegram.")
                dc, key = got["dc_id"], got["auth_key"]
                server, port, flavor = None, 443, "pyrogram"
                api_id = _int_or_none(got.get("api_id"))
                user_id = _int_or_none(got.get("user_id"))
            else:
                raise SessionFileError("Неизвестная схема .session: нет ключа авторизации.")
        finally:
            conn.close()
    finally:
        try:
            os.unlink(path)
        except OSError:
            pass
    dc = _int_or_none(dc)
    if dc not in DC_IPV4:
        raise SessionFileError(f"Неизвестный дата-центр в сессии: {dc}.")
    key = bytes(key or b"")
    if len(key) != 256:
        raise SessionFileError(
            f"Ключ авторизации неполный: {len(key)} байт вместо 256.")
    return SessionKey(dc_id=dc, server=str(server or DC_IPV4[dc]),
                      port=int(port or 443), auth_key=key, flavor=flavor,
                      api_id=api_id, user_id=user_id)


def _int_or_none(v) -> int | None:
    try:
        i = int(v)
    except (TypeError, ValueError):
        return None
    return i if i > 0 else None


def _text(v) -> str | None:
    if v is None or isinstance(v, (dict, list, bool)):
        return None
    s = str(v).strip()
    if not s or len(s) > _MAX_FIELD or any(ord(c) < 32 for c in s):
        return None
    return s


def _first(d: dict, *keys):
    for k in keys:
        if k in d and d[k] not in (None, ""):
            return k, d[k]
    return None, None


def parse_session_json(raw: bytes | str) -> SessionJson:
    """Разобрать `.json` к сессии. Неверное поле отбрасывается, а не ломает импорт."""
    if isinstance(raw, (bytes, bytearray)):
        if len(raw) > _MAX_JSON:
            raise SessionFileError("Файл .json слишком большой для данных подключения.")
        try:
            raw = bytes(raw).decode("utf-8-sig")
        except UnicodeDecodeError:
            raise SessionFileError("Файл .json не в UTF-8.") from None
    try:
        d = json.loads(raw)
    except (json.JSONDecodeError, TypeError):
        raise SessionFileError("Файл .json не читается как JSON.") from None
    if not isinstance(d, dict):
        raise SessionFileError("В .json ожидается объект с данными подключения.")

    ignored: list[str] = []
    device: dict[str, str] = {}
    for out, keys in (("device_model", ("device_model", "device")),
                      ("system_version", ("system_version", "sdk")),
                      ("app_version", ("app_version",))):
        k, v = _first(d, *keys)
        if k is None:
            continue
        s = _text(v)
        if s:
            device[out] = s
        else:
            ignored.append(k)
    for out, keys in (("lang_code", ("lang_code", "lang_pack")),
                      ("system_lang_code", ("system_lang_code", "system_lang_pack"))):
        k, v = _first(d, *keys)
        if k is None:
            continue
        s = _text(v)
        # lang_pack у части продавцов — имя пакета («android», «tdesktop»), а
        # не код языка; такое в код языка не кладём.
        if s and _LANG_RE.match(s):
            device[out] = s.replace("_", "-").lower()
        else:
            ignored.append(k)

    _, api_id = _first(d, "app_id", "api_id")
    _, api_hash = _first(d, "app_hash", "api_hash")
    api_id = _int_or_none(api_id)
    api_hash = _text(api_hash)
    if api_hash and not re.fullmatch(r"[0-9a-f]{32}", api_hash.lower()):
        ignored.append("app_hash")
        api_hash = None

    k, twofa = _first(d, "twoFA", "twofa", "2fa", "password")
    twofa = _text(twofa) if k else None
    if k and twofa is None:
        ignored.append(k)

    _, phone = _first(d, "phone", "phone_number")
    phone = _text(phone)
    if phone:
        digits = re.sub(r"\D", "", phone)
        phone = digits if 7 <= len(digits) <= 15 else None
    _, uid = _first(d, "user_id", "id")
    return SessionJson(device=device, api_id=api_id, api_hash=api_hash,
                       twofa=twofa, phone=phone, user_id=_int_or_none(uid),
                       ignored=tuple(ignored))


@dataclass
class SessionPair:
    name: str
    session: bytes
    companion: bytes | None


def pair_session_files(files: dict[str, bytes]) -> tuple[list[SessionPair], list[str]]:
    """Пары `<имя>.session` + `<имя>.json` из набора файлов (обычно ZIP).

    Возвращает (пары, имена .json без своей .session). Сопоставление по имени
    файла без расширения и папке; `.json` с полем `session_file` тоже находит
    свою сессию.
    """
    sessions: dict[str, bytes] = {}
    jsons: dict[str, bytes] = {}
    for path, data in files.items():
        p = path.replace("\\", "/")
        base = os.path.basename(p)
        if base.startswith("._") or "/__MACOSX/" in f"/{p}":
            continue                      # служебные копии macOS
        stem, ext = os.path.splitext(p)
        ext = ext.lower()
        if ext == ".session":
            sessions[stem] = data
        elif ext == ".json":
            jsons[stem] = data
    pairs: list[SessionPair] = []
    used: set[str] = set()
    for stem in sorted(sessions):
        comp = jsons.get(stem)
        if comp is not None:
            used.add(stem)
        pairs.append(SessionPair(os.path.basename(stem), sessions[stem], comp))
    # `.json` с другим именем, но с явной ссылкой на файл сессии.
    by_base = {os.path.basename(s): i for i, s in enumerate(sorted(sessions))}
    for stem, data in sorted(jsons.items()):
        if stem in used:
            continue
        try:
            ref = json.loads(data.decode("utf-8-sig")).get("session_file")
        except Exception:
            ref = None
        ref = os.path.splitext(os.path.basename(str(ref or "")))[0]
        i = by_base.get(ref)
        if i is not None and pairs[i].companion is None:
            pairs[i].companion = data
            used.add(stem)
    orphans = sorted(os.path.basename(s) + ".json" for s in jsons if s not in used)
    return pairs, orphans

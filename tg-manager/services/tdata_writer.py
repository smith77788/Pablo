"""Сборка папки tdata Telegram Desktop из сессии аккаунта (session → tdata).

Зачем. Импорт tdata в Infragram есть давно (``tdata_converter``,
``account_manager.import_from_tdata``), а обратного пути не было: аккаунт,
заведённый строкой сессии или по номеру, нельзя было открыть в Telegram Desktop
у себя на компьютере — например, чтобы вручную ответить на обращение
поддержки или посмотреть, что видит аккаунт. TeleRaptor держит оба
конвертера (tdata → session и session → tdata).

Формат — открытый формат локального хранилища Telegram Desktop (исходники
клиента опубликованы под GPLv3; здесь независимая реализация по описанию
формата, без копирования кода):

* каждый файл — ``TDF$`` ‖ версия (int32 LE) ‖ данные ‖ MD5(данные ‖
  len(данные) int32 LE ‖ версия ‖ ``TDF$``);
* данные — поток Qt QDataStream (big-endian; QByteArray = uint32 длина ‖ байты);
* зашифрованный блок (``EncryptedDescriptor`` → ``PrepareEncrypted``):
  [uint32 LE полная длина] ‖ полезная нагрузка ‖ паддинг до 16;
  msgKey = SHA1(блок)[:16]; AES-256-IGE с ключом из ``prepareAES_oldmtp``
  (x = 8); на диск — msgKey ‖ шифротекст;
* ``key_datas``: QByteArray(соль 32) ‖ QByteArray(зашифрованный паролем
  локальный ключ 256 байт) ‖ QByteArray(зашифрованный локальным ключом список
  аккаунтов);
* ``<имя>s`` для каждого аккаунта (имя — MD5 от ``data``/``data#N``):
  блок ``dbiMtpAuthorization`` с id пользователя, главным DC и ключами
  авторизации по DC;
* ``<имя>/maps`` — пустая карта локального хранилища аккаунта (кэш, черновики
  и настройки клиент заведёт сам).

Секреты: на выходе в файлах лежит ключ авторизации — это ровно то же, что
сессия; такой архив отдаётся только владельцу аккаунта и только по явному
запросу (см. ``mini_app_accounts.account_export_tdata``).
"""
from __future__ import annotations

import hashlib
import io
import os
import secrets
import struct
import zipfile
from dataclasses import dataclass

from services.tdata_converter import (
    _aes_ige_encrypt,
    _create_local_key_candidates,
    _prepare_aes_oldmtp,
)

TDF_MAGIC = b"TDF$"
# Версия клиента, записываемая в заголовок файлов. Формат с 64-битными id
# пользователей (kWideIdsTag) читается клиентами 3.x и новее; 4.0.0 — заведомо
# не новее любого актуального клиента (новый клиент старые файлы читает).
TDF_VERSION = 4_000_000

LOCAL_SALT_SIZE = 32
LOCAL_KEY_SIZE = 256
AUTH_KEY_SIZE = 256
DBI_MTP_AUTHORIZATION = 0x4B
WIDE_IDS_TAG = 0xFFFFFFFFFFFFFFFF  # признак 64-битных id в блоке авторизации
MAX_ACCOUNTS = 3  # столько аккаунтов держит одна папка Telegram Desktop


@dataclass(frozen=True)
class TdataAccount:
    dc_id: int
    auth_key: bytes
    user_id: int


# ── Примитивы формата ────────────────────────────────────────────────────────

def _qba(data: bytes) -> bytes:
    """QByteArray в QDataStream: uint32 BE длина ‖ байты."""
    return struct.pack(">I", len(data)) + data


def _tdf_file(payload: bytes, version: int = TDF_VERSION) -> bytes:
    ver = struct.pack("<i", version)
    md5 = hashlib.md5(  # nosec B324 — контрольная сумма задана форматом TDF
        payload + struct.pack("<i", len(payload)) + ver + TDF_MAGIC).digest()
    return TDF_MAGIC + ver + payload + md5


def _encrypt_local(key: bytes, payload: bytes) -> bytes:
    """``EncryptedDescriptor`` + ``PrepareEncrypted`` Telegram Desktop."""
    full = 4 + len(payload)
    padded = full + (-full % 16)
    block = struct.pack("<I", full) + payload + secrets.token_bytes(padded - full)
    msg_key = hashlib.sha1(block).digest()[:16]  # nosec B324 — задано форматом
    aes_key, aes_iv = _prepare_aes_oldmtp(key, msg_key)
    return msg_key + _aes_ige_encrypt(aes_key, aes_iv, block)


def data_name(index: int) -> str:
    """Имя хранилища аккаунта: ``data`` для первого, ``data#2`` для второго…"""
    return "data" if index == 0 else f"data#{index + 1}"


def file_part(name: str) -> str:
    """Имя файла по имени хранилища: MD5 → первые 8 байт как uint64 LE →
    16 шестнадцатеричных цифр от младшей тетрады (``ToFilePart``)."""
    val = struct.unpack("<Q", hashlib.md5(name.encode()).digest()[:8])[0]  # nosec B324
    out = []
    for _ in range(16):
        v = val & 0xF
        out.append(chr(ord("0") + v) if v < 10 else chr(ord("A") + v - 10))
        val >>= 4
    return "".join(out)


def _mtp_authorization(acc: TdataAccount) -> bytes:
    """Сериализованная авторизация: тег широких id, id пользователя, главный
    DC, ключи по DC (у сессии он один — главного DC), ключи к удалению (нет)."""
    body = struct.pack(">QQi", WIDE_IDS_TAG, acc.user_id, acc.dc_id)
    body += struct.pack(">i", 1) + struct.pack(">i", acc.dc_id) + acc.auth_key
    body += struct.pack(">i", 0)
    return struct.pack(">i", DBI_MTP_AUTHORIZATION) + _qba(body)


def _validate(accounts: list[TdataAccount]) -> None:
    if not accounts:
        raise ValueError("Нет аккаунтов для выгрузки")
    if len(accounts) > MAX_ACCOUNTS:
        raise ValueError(f"В одну папку tdata помещается не больше {MAX_ACCOUNTS} аккаунтов")
    for a in accounts:
        if not 1 <= int(a.dc_id) <= 5:
            raise ValueError("Неизвестный дата-центр Telegram у сессии")
        if len(a.auth_key) != AUTH_KEY_SIZE:
            raise ValueError("Ключ авторизации сессии повреждён")
        if not 0 < int(a.user_id) < 2 ** 63:
            raise ValueError("У аккаунта неизвестен id пользователя Telegram")


def build_tdata_files(accounts: list[TdataAccount], passcode: str = "") -> dict[str, bytes]:
    """Файлы папки tdata: ``{относительный путь: содержимое}``.

    ``passcode`` — локальный пароль Telegram Desktop (тот, что клиент спросит
    при запуске); пустой — без пароля.
    """
    _validate(accounts)
    local_key = secrets.token_bytes(LOCAL_KEY_SIZE)
    salt = secrets.token_bytes(LOCAL_SALT_SIZE)
    # Первая (современная) схема CreateLocalKey: её пишут все актуальные клиенты.
    passcode_key = _create_local_key_candidates(passcode.encode("utf-8"), salt)[0]

    info = struct.pack(">i", len(accounts))
    for i in range(len(accounts)):
        info += struct.pack(">i", i)
    info += struct.pack(">i", 0)  # активный аккаунт — первый

    files = {
        "key_datas": _tdf_file(
            _qba(salt)
            + _qba(_encrypt_local(passcode_key, local_key))
            + _qba(_encrypt_local(local_key, info))),
    }
    for i, acc in enumerate(accounts):
        part = file_part(data_name(i))
        files[f"{part}s"] = _tdf_file(_qba(_encrypt_local(local_key, _mtp_authorization(acc))))
        # Пустая карта: старой соли и старого ключа нет, блоков в карте нет.
        files[f"{part}/maps"] = _tdf_file(_qba(b"") + _qba(b"") + _qba(_encrypt_local(local_key, b"")))
    return files


def write_tdata(target_dir: str, accounts: list[TdataAccount], passcode: str = "") -> list[str]:
    """Записать папку tdata на диск. Возвращает пути созданных файлов."""
    out = []
    for rel, data in build_tdata_files(accounts, passcode).items():
        path = os.path.join(target_dir, *rel.split("/"))
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "wb") as fh:
            fh.write(data)
        out.append(path)
    return out


def tdata_zip(accounts: list[TdataAccount], passcode: str = "") -> bytes:
    """ZIP с папкой ``tdata/`` — распаковать рядом с Telegram.exe / Telegram.app."""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for rel, data in build_tdata_files(accounts, passcode).items():
            zf.writestr(f"tdata/{rel}", data)
    return buf.getvalue()


def account_from_string_session(session_str: str, user_id: int) -> TdataAccount:
    """StringSession Telethon (v1: dc ‖ ip ‖ port ‖ ключ) → данные для tdata."""
    import base64

    s = (session_str or "").strip()
    if not s or s[0] != "1":
        raise ValueError("Сессия не в формате Telethon StringSession")
    raw = base64.urlsafe_b64decode(s[1:] + "=" * (-len(s[1:]) % 4))
    if len(raw) == 1 + 4 + 2 + AUTH_KEY_SIZE:
        dc_id, key = raw[0], raw[7:]
    elif len(raw) == 1 + 16 + 2 + AUTH_KEY_SIZE:  # IPv6-адрес DC
        dc_id, key = raw[0], raw[19:]
    else:
        raise ValueError("Сессия повреждена: неожиданная длина")
    return TdataAccount(dc_id=int(dc_id), auth_key=bytes(key), user_id=int(user_id))

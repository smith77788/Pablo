"""AES-256-GCM encryption for bot tokens and sensitive credentials at rest.

Usage:
    from services.token_vault import encrypt_token, decrypt_token

    enc = encrypt_token("1234567890:AAHxxxxxx")   # store in DB
    raw = decrypt_token(enc)                       # use for API calls
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import logging
import os
import time

log = logging.getLogger(__name__)

_MARKER = "ENC:"

# Троттлинг предупреждения о сбое расшифровки. Неверный/ротированный
# TOKEN_ENCRYPTION_KEY роняет расшифровку КАЖДОЙ строки (сессии, токены, прокси)
# — без троттла один misconfig зальёт логи тысячами строк в секунду. Печатаем не
# чаще раза в минуту, но обязательно печатаем: тихий сбой ключа = весь флот молча
# «мёртв» без причины в логах.
_DECRYPT_WARN_INTERVAL = 60.0
_last_decrypt_warn = 0.0


def _warn_decrypt_failure() -> None:
    """Сообщить о провале расшифровки ENC:-строки (throttled). Секрет НЕ логируем."""
    global _last_decrypt_warn
    now = time.monotonic()
    if now - _last_decrypt_warn >= _DECRYPT_WARN_INTERVAL:
        _last_decrypt_warn = now
        log.warning(
            "token_vault: расшифровка ENC:-значения провалилась — возвращаю "
            "шифротекст как есть. Вероятно неверный/ротированный "
            "TOKEN_ENCRYPTION_KEY или повреждённая строка. Downstream сочтёт "
            "значение невалидным (сессия/токен/прокси не сработают). "
            "Сообщение троттлится до 1/мин.",
            exc_info=True,
        )


_key_warned = False

# Ниже этой длины ключ не запрещаем (прод с коротким ключом не должен лечь
# после выкатки), но громко говорим, что его пора сменить.
_MIN_KEY_LEN = 32


class VaultKeyMissing(RuntimeError):
    """TOKEN_ENCRYPTION_KEY не задан — шифровать секреты нечем."""


_MISSING_KEY_MESSAGE = (
    "TOKEN_ENCRYPTION_KEY не задан. Это отдельный ключ шифрования строк "
    "сессий, токенов ботов и прокси; выводить его из токена бота больше "
    "нельзя: утечка одного токена бота открывала бы все сессии. Задайте "
    "переменную (например: python -c \"import secrets; "
    "print(secrets.token_urlsafe(48))\") и перезапустите. Если раньше ключ "
    "выводился из токена бота, оставьте MANAGER_BOT_TOKEN как есть: старые "
    "строки прочитаются, а deploy/scripts/rotate_vault_key.py --apply "
    "перешифрует их новым ключом.")


def _key() -> bytes:
    """32-байтный ключ AES из TOKEN_ENCRYPTION_KEY. Запасных вариантов нет.

    Раньше без переменной ключ выводился из токена бота. Это делало токен
    бота ключом ко всему хранилищу: утёк токен (логи, переписка, чужой
    сервер вебхуков) — вместе с дампом базы открываются ВСЕ сессии всех
    клиентов. А обычная ротация токена бота превращала хранилище в мусор.
    Теперь шифруем только отдельным ключом; ключ из токена бота остаётся в
    связке на ЧТЕНИЕ (_decrypt_keys) — чтобы перейти на отдельный ключ без
    потери данных.
    """
    global _key_warned
    raw = os.environ.get("TOKEN_ENCRYPTION_KEY", "")
    if not raw:
        if not _key_warned:
            _key_warned = True
            log.error("token_vault: %s", _MISSING_KEY_MESSAGE)
        # Раньше здесь подставлялся токен бота (а ещё раньше — строка из
        # исходников). Отказ честнее: запись секрета падает громко.
        raise VaultKeyMissing(_MISSING_KEY_MESSAGE)
    if len(raw) < _MIN_KEY_LEN and not _key_warned:
        _key_warned = True
        log.warning(
            "token_vault: TOKEN_ENCRYPTION_KEY короче %d символов — смените его "
            "на длинный случайный (старый положите в "
            "TOKEN_ENCRYPTION_KEYS_PREVIOUS и запустите "
            "deploy/scripts/rotate_vault_key.py --apply).", _MIN_KEY_LEN)
    return hashlib.sha256(raw.encode()).digest()


# ── Envelope-шифрование через внешний KMS ────────────────────────────────────
#
# Когда KMS настроен (services/kms_provider), секреты шифрует не ключ из
# окружения, а 32-байтный ключ данных (DEK). Сам DEK хранится ЗАВЁРНУТЫМ
# (зашифрованным мастер-ключом KMS) в переменной VAULT_WRAPPED_DEK; развернуть
# его может только KMS. При старте приложение один раз просит KMS развернуть
# DEK и держит его в памяти — дальше шифрование идёт локально, без похода в KMS
# на каждую строку. Дамп базы без доступа к KMS бесполезен: завёрнутый DEK в
# окружении развернуть нечем.
#
# Прежние завёрнутые DEK (VAULT_WRAPPED_DEK_PREVIOUS, через запятую) остаются в
# связке на ЧТЕНИЕ — так DEK ротируется без потери данных, как и env-ключ.
#
# ОТПЕЧАТКИ (keyed_fingerprint) НЕ переводятся на DEK: они считаются по
# TOKEN_ENCRYPTION_KEY и обязаны быть стабильны, иначе дедуп параметров
# операций сломается. KMS защищает секреты-на-диске (сессии/токены/прокси) —
# именно их раскрывала утечка дампа. Поэтому TOKEN_ENCRYPTION_KEY остаётся
# обязательным и при включённом KMS.
_dek: bytes | None = None          # развёрнутый текущий ключ данных (в памяти)
_dek_previous: list[bytes] = []    # прежние ключи данных — только на чтение
_dek_loaded = False                # KMS уже опрошен в этом процессе


class VaultDEKError(RuntimeError):
    """KMS настроен, но развернуть ключ данных не удалось."""


def _unwrap(provider, b64: str) -> bytes:
    try:
        wrapped = base64.b64decode(b64)
    except Exception as exc:
        raise VaultDEKError("VAULT_WRAPPED_DEK не является base64") from exc
    try:
        dek = provider.unwrap(wrapped)
    except Exception as exc:
        # Любой сбой разворота (неверные права/ключ/сеть KMS) — одна ясная
        # ошибка: без DEK стартовать нельзя.
        raise VaultDEKError(f"KMS не смог развернуть ключ данных: {exc}") from exc
    if len(dek) != 32:
        raise VaultDEKError(
            f"KMS развернул ключ данных неверной длины ({len(dek)}, нужно 32)")
    return dek


def load_vault_dek(*, force: bool = False) -> bool:
    """Развернуть ключ данных через KMS и закэшировать. → настроен ли KMS.

    KMS выключен (KMS_PROVIDER пуст) → None-DEK, шифруем ключом из окружения,
    как раньше: возвращает False и ничего не трогает. KMS настроен → требуется
    VAULT_WRAPPED_DEK; развернуть обязаны успешно, иначе VaultDEKError (секреты
    молча уходить под env-ключ при включённом KMS не должны).
    """
    global _dek, _dek_previous, _dek_loaded
    if _dek_loaded and not force:
        return _dek is not None
    from services import kms_provider
    provider = kms_provider.get_provider()  # бросает KMSError при кривой настройке
    if provider is None:
        _dek, _dek_previous, _dek_loaded = None, [], True
        return False
    wrapped = (os.environ.get("VAULT_WRAPPED_DEK") or "").strip()
    if not wrapped:
        raise VaultDEKError(
            f"KMS_PROVIDER={provider.provider_id} задан, но VAULT_WRAPPED_DEK "
            "пуст. Сгенерируйте ключ данных один раз: "
            "python3 deploy/scripts/kms_init_dek.py — он завернёт его через KMS "
            "и напечатает VAULT_WRAPPED_DEK для окружения.")
    dek = _unwrap(provider, wrapped)
    prev: list[bytes] = []
    for b64 in (os.environ.get("VAULT_WRAPPED_DEK_PREVIOUS") or "").split(","):
        b64 = b64.strip()
        if b64:
            prev.append(_unwrap(provider, b64))
    _dek, _dek_previous, _dek_loaded = dek, prev, True
    log.info("token_vault: ключ данных развёрнут через KMS=%s", provider.provider_id)
    return True


def _active_dek() -> bytes | None:
    """Текущий DEK (развернув лениво при первом обращении). None — KMS выключен."""
    if not _dek_loaded:
        load_vault_dek()
    return _dek


def _data_key() -> bytes:
    """Ключ, которым ШИФРУЕМ секреты: DEK при включённом KMS, иначе env-ключ."""
    dek = _active_dek()
    return dek if dek is not None else _key()


def require_vault_key() -> None:
    """Проверка на старте процесса: без ключа шифрования не запускаемся.

    Падать на старте лучше, чем при первом обращении к секрету: иначе бот и
    мини-апп «работают», а импорт сессий, прокси и токенов отваливается по
    одному. Требует TOKEN_ENCRYPTION_KEY всегда (отпечатки + чтение legacy), а
    при настроенном KMS — ещё и успешно развёрнутый ключ данных. Бросает
    VaultKeyMissing / VaultDEKError с понятным текстом.
    """
    _key()
    load_vault_dek(force=True)


def _decrypt_keys() -> list[bytes]:
    """Ключи, которыми пробуем РАСШИФРОВАТЬ: текущий первым, затем прежние.

    Зачем связка. Ключ один на все секреты (сессии, токены ботов, прокси,
    файлы облака), и номера ключа в шифротексте нет. Пока расшифровка знала
    только текущий ключ, сменить его было нельзя вообще: новое значение
    TOKEN_ENCRYPTION_KEY превращало всё хранилище в мусор разом. Теперь
    смена ключа — это три шага без потери данных:

      1. новый ключ в TOKEN_ENCRYPTION_KEY, старый — в
         TOKEN_ENCRYPTION_KEYS_PREVIOUS (через запятую, если их несколько);
      2. приложение читает старые строки прежним ключом, а пишет уже новым;
         deploy/scripts/rotate_vault_key.py --apply перешифровывает остаток
         базы одним проходом (reencrypt_token ниже);
      3. когда скрипт в dry-run показывает ноль строк, старый ключ убирается
         из TOKEN_ENCRYPTION_KEYS_PREVIOUS. Исключение — файлы облака
         (encrypt_bytes): они лежат вне базы, скрипт их не видит, и пока они
         нужны, прежний ключ должен оставаться в связке.

    Отдельно: если задан MANAGER_BOT_TOKEN, ключ, выведенный из него, остаётся
    в связке ТОЛЬКО на чтение. Это путь ухода с «ключа из токена бота» на
    отдельную переменную: строки, зашифрованные до неё, читаются, а
    rotate_vault_key.py --apply перешифровывает их текущим ключом. Шифровать
    ключом из токена бота нельзя (_key).

    При включённом KMS связка начинается с ключа данных (DEK) и его прежних
    версий, а затем идут env-ключи — так строки, зашифрованные до перехода на
    KMS, читаются прежним ключом, а rotate_vault_key.py --apply перешифровывает
    их на DEK. KMS выключен → DEK нет, связка начинается с env-ключа, как
    раньше (полная совместимость).

    Перебор ключей безопасен: GCM проверяет тег, и чужой ключ даёт отказ, а не
    правдоподобный мусор.
    """
    keys: list[bytes] = []
    dek = _active_dek()
    if dek is not None:
        keys.append(dek)
        keys.extend(_dek_previous)
    keys.append(_key())
    for raw in (os.environ.get("TOKEN_ENCRYPTION_KEYS_PREVIOUS") or "").split(","):
        raw = raw.strip()
        if raw:
            keys.append(hashlib.sha256(raw.encode()).digest())
    bot_raw = os.environ.get("MANAGER_BOT_TOKEN", "")
    if bot_raw:
        keys.append(hashlib.sha256(bot_raw.encode()).digest())
    seen: set[bytes] = set()
    out: list[bytes] = []
    for k in keys:
        if k not in seen:
            seen.add(k)
            out.append(k)
    return out


def _open_gcm(raw: bytes) -> tuple[bytes, int]:
    """Расшифровать nonce|tag|ct первым подходящим ключом связки.

    Возвращает (plaintext, номер ключа в связке): 0 — текущий ключ, больше —
    прежний (строку пора перешифровать). Бросает, если не подошёл ни один.
    """
    from Crypto.Cipher import AES as _AES

    nonce, tag, ct = raw[:12], raw[12:28], raw[28:]
    last_exc: Exception | None = None
    for idx, key in enumerate(_decrypt_keys()):
        try:
            cipher = _AES.new(key, _AES.MODE_GCM, nonce=nonce)
            return cipher.decrypt_and_verify(ct, tag), idx
        except Exception as exc:  # неверный тег — пробуем следующий ключ
            last_exc = exc
    raise last_exc or ValueError("token_vault: нет ключей для расшифровки")


def _encrypt_plaintext(token: str) -> str:
    from Crypto.Cipher import AES as _AES

    nonce = os.urandom(12)
    cipher = _AES.new(_data_key(), _AES.MODE_GCM, nonce=nonce)
    ct, tag = cipher.encrypt_and_digest(token.encode())
    return _MARKER + base64.b64encode(nonce + tag + ct).decode()


def encrypt_token(token: str) -> str:
    """Encrypt *token*; returns 'ENC:<base64>' string safe for text column."""
    if not token or token.startswith(_MARKER):
        return token  # empty or already encrypted — pass through
    return _encrypt_plaintext(token)


def encrypt_plaintext_token(token: str) -> str:
    """Зашифровать заведомый plaintext, даже если он начинается с ``ENC:``."""
    return _encrypt_plaintext(token) if token else token


def decrypt_token(enc: str) -> str:
    """Decrypt token. Returns plaintext. Falls back to input for backward compat."""
    if not enc:
        return enc
    if not enc.startswith(_MARKER):
        return enc  # plaintext (legacy row) — return as-is
    try:
        raw = base64.b64decode(enc[len(_MARKER):])
        plain, _idx = _open_gcm(raw)
        return plain.decode()
    except Exception:
        # Значение ЯВНО помечено ENC:, но расшифровать не удалось — это не legacy
        # plaintext, а реальная ошибка (неверный ключ / порча). Сигналим (throttled)
        # и возвращаем исходное, чтобы не терять данные молча.
        _warn_decrypt_failure()
        return enc


def try_decrypt(enc: str) -> str | None:
    """Расшифровать без записи в лог. None — ENC:-значение не открыл ни один ключ.

    Для самопроверок (контрольная запись хранилища на старте), где нечитаемое
    значение — ожидаемый исход проверки, а не сбой. Пустое и plaintext-значение
    без метки ENC: возвращаются как есть, как в decrypt_token.
    """
    if not enc or not enc.startswith(_MARKER):
        return enc
    try:
        plain, _idx = _open_gcm(base64.b64decode(enc[len(_MARKER):]))
        return plain.decode()
    except Exception:
        return None


def encrypt_bytes(data: bytes) -> bytes:
    """AES-256-GCM шифрование произвольных БАЙТ (для кусков файлов облака).
    Возвращает nonce(12) + tag(16) + ciphertext. Ключ — тот же _data_key()."""
    from Crypto.Cipher import AES as _AES
    nonce = os.urandom(12)
    cipher = _AES.new(_data_key(), _AES.MODE_GCM, nonce=nonce)
    ct, tag = cipher.encrypt_and_digest(data or b"")
    return nonce + tag + ct


def decrypt_bytes(blob: bytes) -> bytes:
    """Обратное к encrypt_bytes. Бросает при неверном ключе/порче (целостность
    важнее «тихого» возврата — для файлов молчаливая порча недопустима)."""
    if not blob or len(blob) < 28:
        return b""
    plain, _idx = _open_gcm(blob)
    return plain


def needs_reencrypt(enc: str) -> bool:
    """Зашифрована ли строка НЕ текущим ключом (то есть её пора перешифровать).

    False для пустых, plaintext-строк (их шифрует encrypt_legacy_secrets без
    --rotate) и строк, которые не открывает ни один ключ: перешифровать такую
    нечем, и выдавать её за «готовую к ротации» было бы враньём.
    """
    if not enc or not enc.startswith(_MARKER):
        return False
    try:
        _plain, idx = _open_gcm(base64.b64decode(enc[len(_MARKER):]))
    except Exception:
        return False
    return idx > 0


def reencrypt_token(enc: str) -> str:
    """Перешифровать строку текущим ключом, если она открыта прежним.

    Строка на текущем ключе, plaintext и нечитаемые возвращаются как есть —
    функция никогда не теряет данные и безопасна для повторного прогона.
    """
    if not needs_reencrypt(enc):
        return enc
    plain, _idx = _open_gcm(base64.b64decode(enc[len(_MARKER):]))
    return _encrypt_plaintext(plain.decode())


def session_fingerprint(session_str: str) -> str:
    """Детерминированный fingerprint сессии для ДЕДУПА (не для безопасности).

    encrypt_token недетерминирован (случайный nonce) → одинаковая сессия каждый
    раз шифруется по-разному, поэтому дедуп по равенству шифротекста невозможен.
    Здесь считаем стабильный sha256 от PLAINTEXT-сессии: если на вход пришла уже
    зашифрованная строка — сначала снимаем шифр, чтобы fp совпадал с plaintext.
    """
    if not session_str:
        return ""
    plain = decrypt_token(session_str) if session_str.startswith(_MARKER) else session_str
    return hashlib.sha256(plain.encode()).hexdigest()


def proxy_fingerprint(proxy_url: str) -> str:
    """Детерминированный fingerprint proxy_url для дедупа/ключей (тот же приём,
    что session_fingerprint): sha256 от PLAINTEXT. proxy_url — общий межтабличный
    ключ (UNIQUE user_proxies, PK infra_memory_proxies), а шифр недетерминирован,
    поэтому дедуп/ON CONFLICT переводятся на этот fp."""
    return session_fingerprint(proxy_url)


def keyed_fingerprint(value: str, *, namespace: str) -> str:
    """Стабильный HMAC для дедупа секретных данных без offline-перебора.

    Обычный sha256 подходит для высокоэнтропийных session/proxy значений, но
    пароль пользователя часто короткий. HMAC не позволяет проверить догадку о
    пароле без серверного ключа шифрования.
    """
    # НЕ _data_key(): отпечаток обязан быть стабилен при включении/ротации
    # KMS, иначе дедуп параметров операций перестанет совпадать. Он считается
    # по TOKEN_ENCRYPTION_KEY всегда.
    payload = f"{namespace}\0{value}".encode()
    return hmac.new(_key(), payload, hashlib.sha256).hexdigest()

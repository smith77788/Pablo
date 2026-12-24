"""Внешний KMS для envelope-шифрования секретов (обёртка ключа данных).

Зачем. Раньше все секреты (строки сессий, токены ботов, прокси) шифровались
ключом, который целиком лежал в переменной окружения `TOKEN_ENCRYPTION_KEY`.
Утечка дампа базы ВМЕСТЕ с этой переменной (её видно в конфиге деплоя, в логах
старта, в снимке процесса) раскрывала все аккаунты всех клиентов разом.

Envelope-схема разрывает эту связь. Ключ данных (DEK, Data Encryption Key) —
32 случайных байта — шифрует секреты, как и прежде. Но сам DEK хранится не в
открытом виде, а «завёрнутым» (зашифрованным) мастер-ключом (KEK), который
живёт ТОЛЬКО во внешнем KMS и наружу не выдаётся. Приложение при старте один
раз просит KMS развернуть DEK и держит его в памяти. Дамп базы без доступа к
KMS бесполезен: завёрнутый DEK развернуть нечем.

Этот модуль — тонкая абстракция над KMS: `wrap(dek)` заворачивает ключ данных,
`unwrap(blob)` разворачивает. Конкретный провайдер выбирается переменной
`KMS_PROVIDER`. SDK провайдера импортируется ЛЕНИВО — пока KMS не настроен,
ни одна облачная библиотека не нужна, и путь без KMS работает как раньше.

Провайдеры:
  * (пусто)  — KMS выключен: wrap/unwrap недоступны, секреты шифрует ключ из
               TOKEN_ENCRYPTION_KEY (прежнее поведение, полная совместимость).
  * local    — программный «KMS» для разработки и тестов: KEK = sha256(
               KMS_LOCAL_KEK), заворачивает DEK локально. НЕ для прода: KEK в
               окружении, той же проблемы, что и без envelope, он не решает.
  * aws      — AWS KMS. KMS_KEY_ID = ARN/alias ключа; доступ по стандартным
               переменным AWS (AWS_ACCESS_KEY_ID/… или роль). pip: boto3.
  * gcp      — Google Cloud KMS. KMS_KEY_ID = полное имя ключа; доступ по
               GOOGLE_APPLICATION_CREDENTIALS. pip: google-cloud-kms.
  * vault    — HashiCorp Vault (Transit). VAULT_ADDR/VAULT_TOKEN, KMS_KEY_ID =
               имя transit-ключа. pip: hvac.
"""
from __future__ import annotations

import base64
import hashlib
import logging
import os

log = logging.getLogger(__name__)

_DEK_LEN = 32


class KMSError(RuntimeError):
    """KMS настроен, но завернуть/развернуть ключ не удалось."""


class KMSProvider:
    """Интерфейс провайдера. wrap/unwrap работают с СЫРЫМИ байтами DEK."""

    provider_id = "base"

    def wrap(self, dek: bytes) -> bytes:  # pragma: no cover - интерфейс
        raise NotImplementedError

    def unwrap(self, wrapped: bytes) -> bytes:  # pragma: no cover - интерфейс
        raise NotImplementedError


class LocalKMSProvider(KMSProvider):
    """Программный KMS для dev/тестов. KEK = sha256(KMS_LOCAL_KEK)."""

    provider_id = "local"

    def __init__(self, kek_material: str):
        if not kek_material:
            raise KMSError("KMS_PROVIDER=local, но KMS_LOCAL_KEK не задан")
        self._kek = hashlib.sha256(kek_material.encode()).digest()

    def wrap(self, dek: bytes) -> bytes:
        from Crypto.Cipher import AES
        nonce = os.urandom(12)
        ct, tag = AES.new(self._kek, AES.MODE_GCM, nonce=nonce).encrypt_and_digest(dek)
        return nonce + tag + ct

    def unwrap(self, wrapped: bytes) -> bytes:
        from Crypto.Cipher import AES
        nonce, tag, ct = wrapped[:12], wrapped[12:28], wrapped[28:]
        try:
            return AES.new(self._kek, AES.MODE_GCM, nonce=nonce).decrypt_and_verify(ct, tag)
        except Exception as exc:
            raise KMSError("local KMS: не удалось развернуть DEK (неверный KMS_LOCAL_KEK)") from exc


class AwsKMSProvider(KMSProvider):
    """AWS KMS. Заворачивает DEK как есть (≤4 КБ — DEK 32 байта проходит)."""

    provider_id = "aws"

    def __init__(self, key_id: str):
        if not key_id:
            raise KMSError("KMS_PROVIDER=aws, но KMS_KEY_ID не задан")
        self._key_id = key_id
        try:
            import boto3  # noqa: F401
        except Exception as exc:
            raise KMSError("KMS_PROVIDER=aws требует boto3 (pip install boto3)") from exc
        self._region = os.environ.get("AWS_REGION") or os.environ.get("AWS_DEFAULT_REGION")

    def _client(self):
        import boto3
        return boto3.client("kms", region_name=self._region) if self._region else boto3.client("kms")

    def wrap(self, dek: bytes) -> bytes:
        try:
            return self._client().encrypt(KeyId=self._key_id, Plaintext=dek)["CiphertextBlob"]
        except Exception as exc:
            raise KMSError(f"AWS KMS: не удалось завернуть DEK ({exc})") from exc

    def unwrap(self, wrapped: bytes) -> bytes:
        try:
            return self._client().decrypt(KeyId=self._key_id, CiphertextBlob=wrapped)["Plaintext"]
        except Exception as exc:
            raise KMSError(f"AWS KMS: не удалось развернуть DEK ({exc})") from exc


class GcpKMSProvider(KMSProvider):
    """Google Cloud KMS. KMS_KEY_ID — полное имя cryptoKey."""

    provider_id = "gcp"

    def __init__(self, key_id: str):
        if not key_id:
            raise KMSError("KMS_PROVIDER=gcp, но KMS_KEY_ID (имя ключа) не задан")
        self._key_id = key_id
        try:
            from google.cloud import kms  # noqa: F401
        except Exception as exc:
            raise KMSError("KMS_PROVIDER=gcp требует google-cloud-kms") from exc

    def _client(self):
        from google.cloud import kms
        return kms.KeyManagementServiceClient()

    def wrap(self, dek: bytes) -> bytes:
        try:
            return self._client().encrypt(
                request={"name": self._key_id, "plaintext": dek}).ciphertext
        except Exception as exc:
            raise KMSError(f"GCP KMS: не удалось завернуть DEK ({exc})") from exc

    def unwrap(self, wrapped: bytes) -> bytes:
        try:
            return self._client().decrypt(
                request={"name": self._key_id, "ciphertext": wrapped}).plaintext
        except Exception as exc:
            raise KMSError(f"GCP KMS: не удалось развернуть DEK ({exc})") from exc


class VaultKMSProvider(KMSProvider):
    """HashiCorp Vault Transit. KMS_KEY_ID — имя transit-ключа."""

    provider_id = "vault"

    def __init__(self, key_id: str):
        if not key_id:
            raise KMSError("KMS_PROVIDER=vault, но KMS_KEY_ID (имя transit-ключа) не задан")
        self._key_id = key_id
        self._addr = os.environ.get("VAULT_ADDR", "")
        self._token = os.environ.get("VAULT_TOKEN", "")
        if not self._addr or not self._token:
            raise KMSError("KMS_PROVIDER=vault требует VAULT_ADDR и VAULT_TOKEN")
        try:
            import hvac  # noqa: F401
        except Exception as exc:
            raise KMSError("KMS_PROVIDER=vault требует hvac (pip install hvac)") from exc

    def _client(self):
        import hvac
        return hvac.Client(url=self._addr, token=self._token)

    def wrap(self, dek: bytes) -> bytes:
        try:
            res = self._client().secrets.transit.encrypt_data(
                name=self._key_id, plaintext=base64.b64encode(dek).decode())
            return res["data"]["ciphertext"].encode()
        except Exception as exc:
            raise KMSError(f"Vault Transit: не удалось завернуть DEK ({exc})") from exc

    def unwrap(self, wrapped: bytes) -> bytes:
        try:
            res = self._client().secrets.transit.decrypt_data(
                name=self._key_id, ciphertext=wrapped.decode())
            return base64.b64decode(res["data"]["plaintext"])
        except Exception as exc:
            raise KMSError(f"Vault Transit: не удалось развернуть DEK ({exc})") from exc


_PROVIDERS = {
    "local": lambda: LocalKMSProvider(os.environ.get("KMS_LOCAL_KEK", "")),
    "aws": lambda: AwsKMSProvider(os.environ.get("KMS_KEY_ID", "")),
    "gcp": lambda: GcpKMSProvider(os.environ.get("KMS_KEY_ID", "")),
    "vault": lambda: VaultKMSProvider(os.environ.get("KMS_KEY_ID", "")),
}


def provider_name() -> str:
    """Выбранный провайдер в нижнем регистре; пусто — KMS выключен."""
    return (os.environ.get("KMS_PROVIDER") or "").strip().lower()


def is_configured() -> bool:
    return provider_name() in _PROVIDERS


def get_provider() -> KMSProvider | None:
    """Провайдер по KMS_PROVIDER, или None если KMS выключен. Бросает KMSError
    при неизвестном имени или нехватке настроек/SDK — ошибку конфигурации
    нельзя молча считать «KMS выключен», иначе секреты уедут под env-ключ."""
    name = provider_name()
    if not name:
        return None
    factory = _PROVIDERS.get(name)
    if factory is None:
        raise KMSError(
            f"KMS_PROVIDER={name!r} неизвестен. Допустимо: "
            f"{', '.join(sorted(_PROVIDERS))} или пусто.")
    return factory()


def new_dek() -> bytes:
    """Сгенерировать новый случайный ключ данных."""
    return os.urandom(_DEK_LEN)

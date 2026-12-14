"""Envelope-шифрование секретов через внешний KMS.

Секреты шифрует ключ данных (DEK), а сам DEK хранится завёрнутым мастер-ключом
KMS — дамп базы без доступа к KMS бесполезен. Здесь KMS представлен локальным
программным провайдером (KMS_PROVIDER=local): он гоняет ровно тот же путь
wrap/unwrap, что и облачные, но без сети.
"""
from __future__ import annotations

import base64
import importlib

import pytest

_VAULT_ENV = (
    "TOKEN_ENCRYPTION_KEY", "TOKEN_ENCRYPTION_KEYS_PREVIOUS", "MANAGER_BOT_TOKEN",
    "KMS_PROVIDER", "KMS_LOCAL_KEK", "KMS_KEY_ID",
    "VAULT_WRAPPED_DEK", "VAULT_WRAPPED_DEK_PREVIOUS",
)
_KEK = "local-kek-for-tests-0123456789abcdef"
_ENV_KEY = "env-token-encryption-key-0123456789"


def _wrap_dek(kek: str, dek: bytes) -> str:
    """Собрать VAULT_WRAPPED_DEK так же, как kms_init_dek, но прямо в тесте."""
    from services.kms_provider import LocalKMSProvider
    return base64.b64encode(LocalKMSProvider(kek).wrap(dek)).decode()


@pytest.fixture
def vault(monkeypatch):
    def _load(**env):
        for k in _VAULT_ENV:
            monkeypatch.delenv(k, raising=False)
        for k, v in env.items():
            monkeypatch.setenv(k, v)
        import services.kms_provider as kp
        importlib.reload(kp)
        import services.token_vault as tv
        return importlib.reload(tv)
    yield _load
    monkeypatch.undo()
    import services.kms_provider as kp
    importlib.reload(kp)
    import services.token_vault as tv
    importlib.reload(tv)


# ── KMS выключен: прежнее поведение ──────────────────────────────────────────
def test_kms_off_is_unchanged(vault):
    tv = vault(TOKEN_ENCRYPTION_KEY=_ENV_KEY)
    assert tv.load_vault_dek() is False
    assert tv._data_key() == tv._key()
    enc = tv.encrypt_token("1234567890:AAHsecret")
    assert enc.startswith("ENC:")
    assert tv.decrypt_token(enc) == "1234567890:AAHsecret"
    assert tv.needs_reencrypt(enc) is False


# ── KMS включён: шифруем под DEK ─────────────────────────────────────────────
def test_kms_local_encrypts_under_dek(vault):
    import os
    dek = os.urandom(32)
    tv = vault(TOKEN_ENCRYPTION_KEY=_ENV_KEY, KMS_PROVIDER="local",
               KMS_LOCAL_KEK=_KEK, VAULT_WRAPPED_DEK=_wrap_dek(_KEK, dek))
    assert tv.load_vault_dek() is True
    assert tv._data_key() == dek
    assert tv._data_key() != tv._key(), "DEK не выводится из env-ключа"
    enc = tv.encrypt_token("session-string-abc")
    assert tv.decrypt_token(enc) == "session-string-abc"
    assert tv.needs_reencrypt(enc) is False, "свежая строка уже на DEK"


def test_dump_without_kms_cannot_read_dek_ciphertext(vault):
    """Строка под DEK не читается, если KMS недоступен (нет KMS_LOCAL_KEK)."""
    import os
    dek = os.urandom(32)
    tv = vault(TOKEN_ENCRYPTION_KEY=_ENV_KEY, KMS_PROVIDER="local",
               KMS_LOCAL_KEK=_KEK, VAULT_WRAPPED_DEK=_wrap_dek(_KEK, dek))
    enc = tv.encrypt_token("super-secret-session")
    # Тот же дамп базы (enc) + окружение без доступа к KMS: env-ключ тот же,
    # но DEK развернуть нечем. decrypt_token не должен вернуть plaintext.
    tv2 = vault(TOKEN_ENCRYPTION_KEY=_ENV_KEY)
    assert tv2.decrypt_token(enc) == enc, "без KMS шифротекст DEK не раскрывается"


# ── Миграция legacy → DEK ────────────────────────────────────────────────────
def test_legacy_env_rows_read_and_migrate_to_dek(vault):
    import os
    legacy = vault(TOKEN_ENCRYPTION_KEY=_ENV_KEY).encrypt_token("old-session")
    dek = os.urandom(32)
    tv = vault(TOKEN_ENCRYPTION_KEY=_ENV_KEY, KMS_PROVIDER="local",
               KMS_LOCAL_KEK=_KEK, VAULT_WRAPPED_DEK=_wrap_dek(_KEK, dek))
    assert tv.decrypt_token(legacy) == "old-session", "legacy читается env-ключом из связки"
    assert tv.needs_reencrypt(legacy) is True, "legacy помечен к перешифровке"
    migrated = tv.reencrypt_token(legacy)
    assert tv.decrypt_token(migrated) == "old-session"
    assert tv.needs_reencrypt(migrated) is False, "после перешифровки строка на DEK"


# ── Ротация ключа данных ─────────────────────────────────────────────────────
def test_previous_dek_still_decrypts_after_rotation(vault):
    import os
    old_dek = os.urandom(32)
    tv = vault(TOKEN_ENCRYPTION_KEY=_ENV_KEY, KMS_PROVIDER="local",
               KMS_LOCAL_KEK=_KEK, VAULT_WRAPPED_DEK=_wrap_dek(_KEK, old_dek))
    enc = tv.encrypt_token("rotated-session")
    new_dek = os.urandom(32)
    tv = vault(TOKEN_ENCRYPTION_KEY=_ENV_KEY, KMS_PROVIDER="local", KMS_LOCAL_KEK=_KEK,
               VAULT_WRAPPED_DEK=_wrap_dek(_KEK, new_dek),
               VAULT_WRAPPED_DEK_PREVIOUS=_wrap_dek(_KEK, old_dek))
    assert tv.decrypt_token(enc) == "rotated-session", "прежний DEK в связке на чтение"
    assert tv.needs_reencrypt(enc) is True, "строку под прежним DEK пора перешифровать"


# ── Отпечатки стабильны при включении KMS ────────────────────────────────────
def test_keyed_fingerprint_is_stable_across_kms(vault):
    import os
    fp_off = vault(TOKEN_ENCRYPTION_KEY=_ENV_KEY).keyed_fingerprint("x", namespace="n")
    tv = vault(TOKEN_ENCRYPTION_KEY=_ENV_KEY, KMS_PROVIDER="local", KMS_LOCAL_KEK=_KEK,
               VAULT_WRAPPED_DEK=_wrap_dek(_KEK, os.urandom(32)))
    assert tv.keyed_fingerprint("x", namespace="n") == fp_off, (
        "отпечаток не должен зависеть от DEK, иначе дедуп операций сломается")


# ── Ошибки конфигурации ──────────────────────────────────────────────────────
def test_kms_configured_without_wrapped_dek_fails_fast(vault):
    tv = vault(TOKEN_ENCRYPTION_KEY=_ENV_KEY, KMS_PROVIDER="local", KMS_LOCAL_KEK=_KEK)
    with pytest.raises(tv.VaultDEKError) as e:
        tv.load_vault_dek()
    assert "VAULT_WRAPPED_DEK" in str(e.value) and "kms_init_dek" in str(e.value)


def test_wrong_kek_cannot_unwrap(vault):
    import os
    wrapped = _wrap_dek(_KEK, os.urandom(32))
    tv = vault(TOKEN_ENCRYPTION_KEY=_ENV_KEY, KMS_PROVIDER="local",
               KMS_LOCAL_KEK="a-totally-different-kek-value-9999", VAULT_WRAPPED_DEK=wrapped)
    with pytest.raises(tv.VaultDEKError):
        tv.load_vault_dek()


def test_unknown_provider_is_an_error(vault):
    import services.kms_provider as kp
    tv = vault(TOKEN_ENCRYPTION_KEY=_ENV_KEY, KMS_PROVIDER="nonsense")
    with pytest.raises(kp.KMSError):
        tv.load_vault_dek()


def test_require_vault_key_checks_dek(vault):
    import os
    # KMS настроен правильно → не бросает.
    ok = vault(TOKEN_ENCRYPTION_KEY=_ENV_KEY, KMS_PROVIDER="local", KMS_LOCAL_KEK=_KEK,
               VAULT_WRAPPED_DEK=_wrap_dek(_KEK, os.urandom(32)))
    ok.require_vault_key()
    # KMS настроен, но DEK не завёрнут → старт запрещён.
    bad = vault(TOKEN_ENCRYPTION_KEY=_ENV_KEY, KMS_PROVIDER="local", KMS_LOCAL_KEK=_KEK)
    with pytest.raises(bad.VaultDEKError):
        bad.require_vault_key()
    # Без env-ключа — прежний отказ, даже если KMS есть.
    none = vault(KMS_PROVIDER="local", KMS_LOCAL_KEK=_KEK)
    with pytest.raises(none.VaultKeyMissing):
        none.require_vault_key()


# ── Скрипт инициализации DEK ─────────────────────────────────────────────────
def test_init_script_round_trips(vault, monkeypatch, capsys):
    vault(TOKEN_ENCRYPTION_KEY=_ENV_KEY, KMS_PROVIDER="local", KMS_LOCAL_KEK=_KEK)
    import importlib
    import deploy.scripts.kms_init_dek as init
    importlib.reload(init)
    assert init.main() == 0
    line = [ln for ln in capsys.readouterr().out.splitlines() if ln.startswith("VAULT_WRAPPED_DEK=")]
    assert line, "скрипт обязан напечатать VAULT_WRAPPED_DEK"
    b64 = line[0].split("=", 1)[1]
    from services.kms_provider import LocalKMSProvider
    dek = LocalKMSProvider(_KEK).unwrap(base64.b64decode(b64))
    assert len(dek) == 32, "развёрнутый ключ данных — 32 байта"

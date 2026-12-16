"""Ключ шифрования — только отдельная переменная, без запасных вариантов.

TOKEN_ENCRYPTION_KEY шифрует строки сессий, токены ботов и прокси. Раньше без
неё ключ выводился из токена бота: утечка одного токена бота вместе с дампом
базы открывала все сессии всех клиентов. Ещё раньше подставлялась строка из
исходников, то есть шифрования не было вовсе. Теперь без переменной шифровать
нечем, а процесс не стартует (main.py → require_vault_key).
"""
from __future__ import annotations

import importlib
import logging
import os

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


@pytest.fixture
def vault(monkeypatch):
    def _load(**env):
        for k in ("TOKEN_ENCRYPTION_KEY", "MANAGER_BOT_TOKEN",
                  "TOKEN_ENCRYPTION_KEYS_PREVIOUS"):
            monkeypatch.delenv(k, raising=False)
        for k, v in env.items():
            monkeypatch.setenv(k, v)
        import services.token_vault as tv
        return importlib.reload(tv)
    yield _load
    import services.token_vault as tv
    monkeypatch.undo()
    importlib.reload(tv)


def test_explicit_key_is_silent(vault, caplog):
    tv = vault(TOKEN_ENCRYPTION_KEY="proper-secret-key-" + "k" * 32)
    with caplog.at_level(logging.WARNING):
        tv._key()
    assert not caplog.records


def test_short_key_works_but_warns_once(vault, caplog):
    tv = vault(TOKEN_ENCRYPTION_KEY="short-key")
    with caplog.at_level(logging.WARNING):
        tv._key()
        tv._key()
    warnings = [r for r in caplog.records if r.levelno == logging.WARNING]
    assert len(warnings) == 1
    assert "TOKEN_ENCRYPTION_KEY" in warnings[0].getMessage()


def test_bot_token_is_never_used_to_encrypt(vault, caplog):
    """Токен бота есть, отдельного ключа нет — отказ, а не ключ из токена."""
    tv = vault(MANAGER_BOT_TOKEN="1234567890:AAH" + "x" * 32)
    with caplog.at_level(logging.WARNING):
        with pytest.raises(tv.VaultKeyMissing):
            tv._key()
        with pytest.raises(tv.VaultKeyMissing):
            tv.encrypt_token("1234567890:AAHsecret")
        with pytest.raises(tv.VaultKeyMissing):
            tv.require_vault_key()
    errors = [r for r in caplog.records if r.levelno == logging.ERROR]
    assert len(errors) == 1, "ошибка должна быть одна за процесс"
    assert "TOKEN_ENCRYPTION_KEY" in errors[0].getMessage()


def test_no_key_at_all_is_a_refusal_not_a_public_key(vault):
    tv = vault()
    with pytest.raises(tv.VaultKeyMissing):
        tv.encrypt_token("1234567890:AAHsecret")
    assert not hasattr(tv, "_DEFAULT_KEY"), "ключ по умолчанию вернулся в исходники"


def test_bot_token_key_stays_readable_for_migration(vault):
    """Строки, зашифрованные ключом из токена бота, читаются и ждут ротации."""
    bot = "1234567890:AAH" + "x" * 32
    legacy = vault(TOKEN_ENCRYPTION_KEY=bot).encrypt_token("legacy-session")
    tv = vault(MANAGER_BOT_TOKEN=bot, TOKEN_ENCRYPTION_KEY="separate-" + "k" * 32)
    assert tv.decrypt_token(legacy) == "legacy-session"
    assert tv.needs_reencrypt(legacy) is True
    fresh = tv.encrypt_token("new-session")
    assert tv.needs_reencrypt(fresh) is False, "новые строки — только отдельным ключом"


def test_roundtrip_with_explicit_key(vault):
    tv = vault(TOKEN_ENCRYPTION_KEY="k1-" + "k" * 32)
    enc = tv.encrypt_token("1234567890:AAHsecretsecretsecret")
    assert enc.startswith("ENC:")
    assert tv.decrypt_token(enc) == "1234567890:AAHsecretsecretsecret"


def test_process_refuses_to_start_without_key():
    """main() проверяет ключ до того, как поднимет что-либо ещё."""
    src = open(os.path.join(ROOT, "main.py"), encoding="utf-8").read()
    body = src[src.index("async def main()"):]
    check = body.index("require_vault_key()")
    assert check < body.index("_start_bootstrap_health_server()"), (
        "проверка ключа должна идти до health-сервера: иначе Railway примет "
        "деплой, который не умеет шифровать")
    assert "SystemExit" in body[check:check + 400]

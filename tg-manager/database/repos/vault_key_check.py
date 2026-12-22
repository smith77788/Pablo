"""Проверка ключа шифрования на старте: контрольная запись и настоящие секреты.

Все секреты продукта (строки сессий, прокси, токены ботов, ключи SMM-панелей)
зашифрованы одним ключом token_vault. Чтобы смена ключа замечалась на старте, а
не по одному отвалившемуся аккаунту, рядом с ними хранится контрольная запись
(таблица vault_key_check), зашифрованная тем же ключом.

Контрольная запись сама может отстать от ключа: её зашифровали когда-то давно, а
ключ с тех пор сменили и данные перешифровали. Тогда проверка падает на каждом
старте, хотя все настоящие секреты читаются, и громкая ошибка становится шумом —
настоящую смену ключа за ним уже не видно. Так было в проде Infragram: запись
сентября открывалась ни одним ключом связки, а сессии, токены и прокси читались.

Поэтому, когда запись не открылась, проверка смотрит на сами секреты. Все
прочитанные открываются ключами связки → запись устарела, её перезаписывают
текущим ключом. Хоть одно значение не открывается или проверить не вышло →
громкая ошибка, как раньше, с числом нечитаемых значений по колонкам.
"""
from __future__ import annotations

import logging

log = logging.getLogger(__name__)

# Канарейка хранилища: строка, зашифрованная тем же ключом, что и секреты.
_VAULT_CANARY_PLAIN = "infragram-vault-canary-v1"

# Колонки с главными секретами, которые проверяются, когда контрольная запись не
# открылась. Имена — константы кода, в SQL они подставляются только отсюда.
_VAULT_SECRET_COLUMNS: tuple[tuple[str, str], ...] = (
    ("tg_accounts", "session_str"),
    ("tg_accounts", "reserve_session_enc"),
    ("tg_accounts", "twofa_enc"),
    ("booster_sessions", "session_str"),
    ("booster_sessions", "proxy"),
    ("user_proxies", "proxy_url"),
    ("bot_warehouse", "bot_token_enc"),
    ("smm_panels", "api_key_enc"),
)
# Сколько значений на колонку читать на старте: проверка не должна тормозить
# запуск на большой базе, а для вывода «ключ тот же» хватает выборки.
_VAULT_SAMPLE_PER_COLUMN = 500


async def _check_vault_secrets(conn) -> dict | None:
    """Прочитать выборку зашифрованных секретов и попробовать открыть каждый.

    Возвращает {"checked": n, "unreadable": n, "by_column": {"t.c": нечитаемых}}
    или None, если проверить не удалось (ошибка запроса). Отсутствующие таблицы и
    колонки пропускаются: старой схеме нечего проверять. Секреты не логируются.
    """
    from services.token_vault import try_decrypt

    tables = sorted({t for t, _c in _VAULT_SECRET_COLUMNS})
    try:
        rows = await conn.fetch(
            "SELECT table_name, column_name FROM information_schema.columns "
            "WHERE table_schema='public' AND table_name = ANY($1::text[])",
            tables,
        )
        present = {(r["table_name"], r["column_name"]) for r in rows}
        report: dict = {"checked": 0, "unreadable": 0, "by_column": {}}
        for table, column in _VAULT_SECRET_COLUMNS:
            if (table, column) not in present:
                continue
            values = await conn.fetch(
                f'SELECT "{column}" AS v FROM "{table}" '  # nosec B608 — имена из константы выше
                f"WHERE \"{column}\" LIKE 'ENC:%' LIMIT $1",
                _VAULT_SAMPLE_PER_COLUMN,
            )
            bad = sum(1 for r in values if try_decrypt(r["v"]) is None)
            report["checked"] += len(values)
            if bad:
                report["unreadable"] += bad
                report["by_column"][f"{table}.{column}"] = bad
        return report
    except Exception:
        log.warning("vault_key_check: секреты проверить не удалось", exc_info=True)
        return None


async def _repair_canary(conn, old_canary: str, report: dict) -> bool:
    """Перезаписать устаревшую контрольную запись текущим ключом. → удалось ли."""
    from services.token_vault import encrypt_token

    try:
        # Условие на старое значение: если запись успел заменить другой процесс,
        # её не трогаем.
        await conn.execute(
            "UPDATE vault_key_check SET canary=$1 WHERE id=1 AND canary=$2",
            encrypt_token(_VAULT_CANARY_PLAIN), old_canary,
        )
    except Exception:
        log.warning("vault_key_check: не удалось перезаписать контрольную запись", exc_info=True)
        return False
    log.warning(
        "vault_key_check: контрольная запись была зашифрована ключом, которого нет в "
        "связке, но все проверенные секреты (%d) читаются текущими ключами. Запись "
        "устарела, а не ключ сменился: она перезаписана текущим ключом.",
        report["checked"],
    )
    return True


async def verify_vault_key(conn, *, strict: bool = False) -> str:
    """Проверить на старте, что ключ шифрования тот же, что и раньше.

    Если ключ сменился, расшифровка падает не на старте, а при первом обращении к
    каждой строке: аккаунты по одному перестают подключаться, прокси «не
    работают», и причина выглядит как отказ Telegram. Поэтому при первом старте
    рядом с секретами сохраняется канарейка, а каждый следующий старт её
    расшифровывает.

    Возвращает 'ok', 'initialized', 'repaired' (запись устарела и перезаписана),
    'changed' или 'skipped'.
    """
    from services.token_vault import encrypt_token, try_decrypt

    # Таблицу заводит schema_v219_vault_key_check.sql. Здесь её не создаём:
    # таблица, появляющаяся при первом обращении, не оставляет следа в схеме —
    # перестали звать создателя, и раздел молча исчез.
    try:
        row = await conn.fetchrow("SELECT canary FROM vault_key_check WHERE id=1")
    except Exception:
        # Таблицы нет или база недоступна — это не повод не стартовать.
        log.warning("vault_key_check: проверка ключа шифрования не выполнена", exc_info=True)
        return "skipped"

    # Дальше работает шифрование. Самопроверка старта не имеет права ронять
    # процесс собственной поломкой — отсутствием библиотеки, отказом записи, —
    # поэтому всё, что не является самим несовпадением ключа, лишь помечается.
    try:
        if row is None:
            await conn.execute(
                "INSERT INTO vault_key_check(id, canary) VALUES(1, $1) "
                "ON CONFLICT (id) DO NOTHING",
                encrypt_token(_VAULT_CANARY_PLAIN),
            )
            log.info("vault_key_check: канарейка ключа шифрования сохранена")
            return "initialized"
        # try_decrypt, а не decrypt_token: несовпадение здесь — ожидаемый исход
        # проверки, и печатать на него трейсбек token_vault незачем. Строка без
        # метки ENC: возвращается как есть и с канарейкой не совпадёт.
        matches = try_decrypt(row["canary"]) == _VAULT_CANARY_PLAIN
    except Exception:
        log.warning("vault_key_check: проверка ключа шифрования не выполнена", exc_info=True)
        return "skipped"

    if matches:
        # Канарейка открылась ПРЕЖНИМ ключом из TOKEN_ENCRYPTION_KEYS_PREVIOUS:
        # идёт ротация. Переписываем её текущим ключом, чтобы следующий старт
        # без прежнего ключа не принял законченную ротацию за смену ключа.
        try:
            from services.token_vault import needs_reencrypt, reencrypt_token
            if needs_reencrypt(row["canary"]):
                await conn.execute(
                    "UPDATE vault_key_check SET canary=$1 WHERE id=1",
                    reencrypt_token(row["canary"]))
                log.warning(
                    "vault_key_check: канарейка была зашифрована прежним ключом — "
                    "идёт ротация ключа. Перешифруйте остальные секреты: "
                    "deploy/scripts/rotate_vault_key.py --apply")
        except Exception:
            log.warning("vault_key_check: не удалось обновить канарейку", exc_info=True)
        return "ok"

    # Запись не открылась. Смотрим на сами секреты: устарела запись или ключ.
    report = await _check_vault_secrets(conn)
    if report is not None and report["unreadable"] == 0:
        if await _repair_canary(conn, row["canary"], report):
            return "repaired"

    if report is None:
        scope = "Секреты проверить не удалось."
    elif report["unreadable"]:
        scope = "Не открываются секреты: " + ", ".join(
            f"{col} — {n}" for col, n in sorted(report["by_column"].items())) + "."
    else:
        scope = "Секреты читаются, но перезаписать запись не удалось."
    log.error(
        "Контрольная запись хранилища не прошла проверку. Причина может быть "
        "в несовпадении доступных ключей или в самой контрольной записи. "
        "Эта проверка не подтверждает, что остальные данные нечитаемы. %s "
        "Проверьте настройки TOKEN_ENCRYPTION_KEY и TOKEN_ENCRYPTION_KEYS_PREVIOUS "
        "без вывода значений, и результаты dry-run для сессий (tg_accounts, "
        "booster_sessions), прокси (user_proxies), токенов ботов (bot_warehouse) "
        "и SMM-панелей (smm_panels). Не меняйте ключи до проверки результата.",
        scope,
    )
    if strict:
        from database.db import SchemaMigrationError
        raise SchemaMigrationError(
            "контрольная запись хранилища не прошла проверку")
    return "changed"

"""Репозиторий аккаунтов флота (`tg_accounts`) и сетевых настроек владельца.

Вынесено из `database/db.py` без изменения поведения: тела функций те же,
`db.py` реэкспортирует каждое имя, поэтому `db.upsert_tg_account(...)` и
`from database.db import AccountNotSaved` работают как раньше.

Чем сюда НЕ пользоваться: функциями `db.py` по прямому импорту на уровне
модуля — `db.py` импортирует этот файл при своей загрузке, и круговой импорт
оборвётся. Нужное из `db.py` берётся в момент вызова через `_db()`; заодно
подмена `db.<имя>` в тестах продолжает действовать.
"""
from __future__ import annotations

import asyncpg
import logging

from services.logger import log_exc_swallow

# Имя логгера прежнее: фильтры и разбор журнала завязаны на "database.db".
log = logging.getLogger("database.db")


def _db():
    from database import db

    return db


# ── Telegram user accounts ──────────────────────────────────────────────────


async def get_tg_accounts(
    pool: asyncpg.Pool, owner_id: int, status_filter: str | None = None
) -> list:
    base = (
        "SELECT id, phone, tg_user_id, first_name, username, added_at, is_active, "
        # session_str один раз: прежний псевдоним `session_string` вёз ту же
        # зашифрованную строку второй раз в каждой строке — на флоте в тысячи
        # аккаунтов это мегабайты на каждое открытие меню. Читатели берут
        # `acc.get("session_str") or acc.get("session_string")`.
        "session_str, "
        "COALESCE(acc_status, 'active') AS acc_status, status_checked_at, status_reason, "
        "(session_str IS NOT NULL AND session_str <> '') AS has_session, "
        "trust_score, cooldown_until, pool, tags, warnings "
        "FROM tg_accounts WHERE owner_id=$1"
    )
    if status_filter and status_filter != "all":
        return await pool.fetch(
            base + " AND COALESCE(acc_status,'active')=$2 ORDER BY added_at DESC",
            owner_id,
            status_filter,
        )
    return await pool.fetch(base + " ORDER BY added_at DESC", owner_id)


async def count_tg_accounts(pool: asyncpg.Pool, owner_id: int) -> int:
    """Сколько аккаунтов у владельца — для проверки лимита тарифа.

    Раньше лимит проверялся как `len(await get_tg_accounts(...))`: ради одного
    числа из базы ехал весь флот вместе с зашифрованными сессиями.
    """
    return int(await pool.fetchval(
        "SELECT COUNT(*) FROM tg_accounts WHERE owner_id=$1", owner_id) or 0)


async def update_acc_status(
    pool: asyncpg.Pool, acc_id: int, status: str, reason: str = ""
) -> None:
    await pool.execute(
        "UPDATE tg_accounts SET acc_status=$1, status_reason=$2, status_checked_at=now() WHERE id=$3",
        status,
        reason,
        acc_id,
    )


async def get_tg_account(pool: asyncpg.Pool, acc_id: int, owner_id: int):
    return await pool.fetchrow(
        """SELECT a.*, p.proxy_url, p.label AS proxy_label
           FROM tg_accounts a
           LEFT JOIN user_proxies p ON p.id = a.proxy_id AND p.is_active = TRUE
           WHERE a.id=$1 AND a.owner_id=$2""",
        acc_id,
        owner_id,
    )


async def set_cf_credentials(pool, owner_id: int, api_token: str | None,
                             account_id: str, subdomain: str) -> None:
    """Сохранить доступы Cloudflare владельца в platform_users.settings_json.cf.
    Токен шифруется (token_vault). Если api_token пустой — НЕ перезатираем
    существующий (можно менять только account_id/subdomain). Merge, не clobber."""
    import json as _json
    from services.token_vault import encrypt_token
    # settings_json хранится как JSON-СТРОКА (text-колонка) — мержим в Python и
    # пишем строкой, как остальной код (mini_app_api settings save). JSONB-операторы
    # (||, ->, ::jsonb) тут падали «COALESCE types text and jsonb cannot be matched».
    raw = await pool.fetchval(
        "SELECT settings_json FROM platform_users WHERE user_id=$1", owner_id)
    try:
        settings = raw if isinstance(raw, dict) else (_json.loads(raw) if raw else {})
    except Exception:
        settings = {}
    if not isinstance(settings, dict):
        settings = {}
    cf = settings.get("cf") if isinstance(settings.get("cf"), dict) else {}
    cf["account_id"] = (account_id or "").strip()
    cf["subdomain"] = (subdomain or "").strip().replace(".workers.dev", "")
    if api_token and api_token.strip():
        cf["token_enc"] = encrypt_token(api_token.strip())
    settings["cf"] = cf
    await pool.execute(
        "UPDATE platform_users SET settings_json=$2 WHERE user_id=$1",
        owner_id, _json.dumps(settings))


async def set_ipv6_subnet(pool, owner_id: int, subnet: str) -> str:
    """Сохранить IPv6-подсеть владельца (settings_json.ipv6_subnet) для уникального
    IP на аккаунт без прокси. '' = выключить. Валидирует, что это IPv6-сеть.
    Возвращает нормализованную подсеть. Обновляет и in-memory кэш account_manager."""
    import json as _json
    subnet = (subnet or "").strip()
    if subnet:
        import ipaddress
        net = ipaddress.ip_network(subnet, strict=False)  # бросит при неверном
        if net.version != 6:
            raise ValueError("Нужна IPv6-подсеть (напр. 2a01:4f8:abcd::/64)")
        if net.num_addresses <= 2:
            raise ValueError("Подсеть слишком мала — нужна хотя бы /126, а лучше /64")
        subnet = str(net)
    raw = await pool.fetchval(
        "SELECT settings_json FROM platform_users WHERE user_id=$1", owner_id)
    try:
        settings = raw if isinstance(raw, dict) else (_json.loads(raw) if raw else {})
    except Exception:
        settings = {}
    if not isinstance(settings, dict):
        settings = {}
    settings["ipv6_subnet"] = subnet
    await pool.execute(
        "UPDATE platform_users SET settings_json=$2 WHERE user_id=$1",
        owner_id, _json.dumps(settings))
    try:
        from services import account_manager
        account_manager.set_owner_ipv6_subnet(owner_id, subnet)
    except Exception:
        pass
    return subnet


async def get_ipv6_subnet_or_raise(pool, owner_id: int | None) -> str:
    """IPv6-подсеть владельца ('' — не задана). Сбой чтения ПРОБРАСЫВАЕТ.

    Нужна там, где «не задана» и «не смогли прочитать» — разные вещи. Транспорт
    аккаунта именно такой случай: приняв сбой БД за «подсети нет», процесс уводит
    аккаунт напрямую с host-IP, тогда как другой процесс ходит с его IPv6. Одна
    сессия с двух адресов — AUTH_KEY_DUPLICATED, то есть мёртвый аккаунт.
    """
    if not owner_id:
        return ""
    import json as _json
    raw = await pool.fetchval(
        "SELECT settings_json FROM platform_users WHERE user_id=$1", owner_id)
    if not raw:
        return ""
    try:
        data = raw if isinstance(raw, dict) else _json.loads(raw)
    except Exception:
        return ""      # битый JSON — это «не задана», а не сбой чтения
    return ((data or {}).get("ipv6_subnet") or "").strip()


async def get_ipv6_subnet(pool, owner_id: int | None) -> str:
    """IPv6-подсеть владельца из settings_json (или '' если не задана).

    Мягкий вариант: сбой чтения тоже даёт ''. Для решений о транспорте берите
    `get_ipv6_subnet_or_raise` — там разница принципиальна.
    """
    try:
        return await get_ipv6_subnet_or_raise(pool, owner_id)
    except Exception:
        return ""


async def get_cf_credentials(pool, owner_id: int) -> dict | None:
    """Достать доступы Cloudflare владельца (токен расшифрован). None если нет строки."""
    import json as _json
    from services.token_vault import decrypt_token
    try:
        raw = await pool.fetchval(
            "SELECT settings_json FROM platform_users WHERE user_id=$1", owner_id)
    except Exception:
        return None
    if not raw:
        return None
    d = raw if isinstance(raw, dict) else _json.loads(raw)
    cf = (d or {}).get("cf") or {}
    tok_enc = cf.get("token_enc")
    return {
        "api_token": decrypt_token(tok_enc) if tok_enc else "",
        "account_id": cf.get("account_id") or "",
        "subdomain": cf.get("subdomain") or "",
        "has_token": bool(tok_enc),
    }


async def get_proxy_policy(pool, owner_id: int | None) -> str:
    """Политика прокси владельца: 'strict' (все соединения только через прокси)
    | 'allow_direct' (можно без прокси, риск блокировок). Хранится в
    platform_users.settings_json.proxy_policy; по умолчанию 'allow_direct'."""
    from services.proxy_policy import normalize_policy
    if not owner_id:
        return normalize_policy(None)
    try:
        raw = await pool.fetchval(
            "SELECT settings_json FROM platform_users WHERE user_id=$1", owner_id)
    except Exception:
        return normalize_policy(None)
    if not raw:
        return normalize_policy(None)
    try:
        import json as _json
        data = _json.loads(raw) if isinstance(raw, str) else raw
        return normalize_policy((data or {}).get("proxy_policy"))
    except Exception:
        return normalize_policy(None)


# ── ОДИН источник полей для построения Telethon-клиента ──────────────────────
# Транспорт аккаунта (прокси / CF-релей / IPv6 / прямой выход) выбирает
# `account_manager._make_client` ПО ПОЛЯМ переданного словаря. Если выборка не
# содержит хотя бы одно из них, клиент пойдёт ДРУГИМ путём, чем остальные
# подсистемы того же аккаунта. Одна сессия с двух адресов — это
# AUTH_KEY_DUPLICATED, и Telegram отзывает ключ.
#
# Так и случилось: обе проверки здоровья писали свои SELECT-ы вручную и не
# выбирали cf_relay_url. Аккаунты с назначенным релеем ходили в операциях через
# edge-IP, а в проверке — напрямую с host-IP, и КАЖДАЯ проверка помечала их
# конфликтом. Поэтому список полей теперь один на всех.
TELETHON_ACC_COLS = (
    "a.id, a.owner_id, a.session_str, a.phone, a.first_name, a.username, "
    "a.acc_status, a.device_model, a.system_version, a.app_version, "
    "a.lang_code, a.system_lang_code, a.cf_relay_url, a.proxy_id, "
    "p.proxy_url, p.geo_country"
)
TELETHON_ACC_FROM = (
    "FROM tg_accounts a "
    "LEFT JOIN user_proxies p ON p.id = a.proxy_id AND p.is_active = TRUE"
)


def telethon_accounts_query(where: str, extra_cols: str = "") -> str:
    """SELECT для аккаунтов, из которых будет построен Telethon-клиент.

    `where` — условия без слова WHERE. `extra_cols` — дополнительные колонки
    (через запятую, с префиксом `a.`), если экрану нужно что-то сверх транспорта.
    """
    cols = TELETHON_ACC_COLS + (", " + extra_cols if extra_cols else "")
    return f"SELECT {cols} {TELETHON_ACC_FROM} WHERE {where}"


async def get_account_for_telethon(pool, acc_id: int, owner_id: int | None = None):
    """Fetch account dict with device fingerprint + proxy_url + owner proxy_policy
    for _make_client. Возвращает dict (не Record), чтобы можно было доложить
    proxy_policy — вычисляемое поле, которого нет в таблице."""
    if owner_id is not None:
        row = await pool.fetchrow(
            """SELECT a.id, a.owner_id, a.session_str, a.phone, a.first_name,
                      a.device_model, a.system_version, a.app_version,
                      a.lang_code, a.system_lang_code, a.cf_relay_url,
                      a.proxy_id, p.proxy_url, p.geo_country
               FROM tg_accounts a
               LEFT JOIN user_proxies p ON p.id=a.proxy_id AND p.is_active=TRUE
               WHERE a.id=$1 AND a.owner_id=$2""",
            acc_id,
            owner_id,
        )
    else:
        row = await pool.fetchrow(
            """SELECT a.id, a.owner_id, a.session_str, a.phone, a.first_name,
                      a.device_model, a.system_version, a.app_version,
                      a.lang_code, a.system_lang_code, a.cf_relay_url,
                      a.proxy_id, p.proxy_url, p.geo_country
               FROM tg_accounts a
               LEFT JOIN user_proxies p ON p.id=a.proxy_id AND p.is_active=TRUE
               WHERE a.id=$1""",
            acc_id,
        )
    if row is None:
        return None
    d = dict(row)
    d["proxy_policy"] = await get_proxy_policy(pool, d.get("owner_id"))
    # Пер-владелец IPv6-подсеть (уникальный IP на аккаунт без прокси) — в _make_client.
    d["ipv6_subnet"] = await get_ipv6_subnet(pool, d.get("owner_id"))
    return d


class AccountNotSaved(ValueError):
    """Аккаунт не записан по понятной человеку причине; текст — для экрана."""


class AccountLimitReached(AccountNotSaved):
    """Флот владельца уже на лимите тарифа (services/tiers.py) — новый не пишем."""


class AccountIdentityMissing(AccountNotSaved):
    """Telegram не вернул ни номера, ни id аккаунта — записать нечего.

    Без обоих ключей строка легла бы с phone='' и на уникальном
    (owner_id, phone) перезаписала бы ДРУГОЙ аккаунт с пустым номером.
    """


def normalize_account_phone(phone, tg_user_id) -> str:
    """Ключ аккаунта в (owner_id, phone): номер или `id:<tg_user_id>`.

    У tdata, `.session` и строк сессии Telegram часто отдаёт пустой номер.
    Пустая строка в ключе — это один «аккаунт» на всех таких: вторая сессия
    падала на уникальном индексе с «ошибкой БД» или, хуже, обновляла чужую
    строку. Поэтому пустой номер заменяется на `id:<uid>`, а без uid — отказ.
    """
    p = str(phone or "").strip()
    if p:
        return p
    try:
        uid = int(tg_user_id) if tg_user_id is not None else 0
    except (TypeError, ValueError):
        uid = 0
    if uid > 0:
        return f"id:{uid}"
    raise AccountIdentityMissing(
        "Telegram не вернул ни номер, ни id аккаунта — сессию не записать")


async def check_account_cap(pool, conn, owner_id: int) -> None:
    """Бросает AccountLimitReached, если новый аккаунт не входит в тариф.

    Лимит — services.tiers.owner_account_cap: тариф Старт/Про/Бизнес, без
    лимита у подписки до тарифов и у админа; на бесплатном — 1 аккаунт, если
    ещё положен пробный период (он выдаётся после первого аккаунта и здесь же,
    когда второй упирается в бесплатный лимит).
    """
    from bot.utils import tariffs
    from services import tiers

    cap = await tiers.owner_account_cap(pool, owner_id)
    if cap >= tariffs.UNLIMITED:
        return
    count = int(await conn.fetchval(
        "SELECT count(*) FROM tg_accounts WHERE owner_id=$1", owner_id) or 0)
    if count < cap:
        return
    if count >= 1:
        from services import trial
        try:
            if await trial.maybe_grant(pool, owner_id):
                cap = await tiers.owner_account_cap(pool, owner_id)
                if count < cap:
                    return
        except Exception:
            log.warning("check_account_cap: trial grant failed owner=%s", owner_id,
                        exc_info=True)
    if cap <= 0:
        raise AccountLimitReached(
            "Аккаунты Telegram подключаются по подписке. Выберите тариф в /subscription")
    raise AccountLimitReached(
        f"Лимит тарифа — {cap} аккаунтов, подключено {count}. Перейдите на тариф "
        "больше в /subscription или удалите ненужные аккаунты")


async def upsert_tg_account(
    pool: asyncpg.Pool,
    owner_id: int,
    phone: str,
    session_str: str,
    tg_user_id: int | None,
    first_name: str | None = "",
    username: str | None = "",
    device_model: str | None = None,
    system_version: str | None = None,
    app_version: str | None = None,
    lang_code: str | None = None,
    system_lang_code: str | None = None,
    *,
    api_id: int | None = None,
    proxy_id: int | None = None,
    override_proxy: bool = False,
    auto_proxy: bool = False,
    twofa_password: str | None = None,
) -> tuple[int, bool, int | None]:
    """Единственная запись аккаунта в базу. → (id, создан_ли, proxy_id).

    Через неё идут все входы: телефон, QR, `.session`, tdata (мини-апп и бот),
    строка сессии и авторегистрация. Раньше у строки сессии и авторегистрации
    были свои INSERT без этих гарантий: строка сессии теряла tg_user_id, имя и
    username, плодила второй аккаунт той же личности с другой сессией и падала
    «ошибкой БД» на пустом номере; авторегистрация не снимала залипшие
    блокировки.

    Гарантии:
      • ключ — номер или `id:<uid>` (`normalize_account_phone`);
      • анти-дубль по ЛИЧНОСТИ: уже есть аккаунт этого владельца с тем же
        tg_user_id (или, если uid нет, с той же сессией) — обновляется он, а не
        создаётся второй;
      • переимпорт = новая рабочая сессия: снимаются блокировки прошлой;
      • api_id и прокси аккаунта при переимпорте НЕ меняются — смена
        приложения или IP у живого аккаунта сама по себе признак угона;
        переданные значения ставятся только новому аккаунту или там, где
        их не было. Исключение — прокси, который человек выбрал сам
        (`override_proxy=True`);
      • `auto_proxy=True` и прокси не задан — аккаунт без прокси садится на
        наименее загруженный живой прокси владельца. Иначе каждый добавленный
        по одному аккаунт (а в боте — любой) оставался на общем IP сервера, и
        флот собирался в одну когорту по самому сильному признаку связи.
    """
    # Шифруем сессию at-rest (session_str — эквивалент пароля к аккаунту).
    # session_fp — детерминированный fingerprint для дедупа (шифр недетерминирован).
    from services.token_vault import encrypt_token, session_fingerprint

    phone = normalize_account_phone(phone, tg_user_id)
    _enc_session = encrypt_token(session_str)
    _fp = session_fingerprint(session_str)

    # Анти-дубль по ЛИЧНОСТИ Telegram (tg_user_id), а не только по телефону.
    # Повторное добавление уже подключённого аккаунта — частый случай: архив
    # tdata залили дважды, или тот же аккаунт добавили и по номеру, и из tdata.
    # Телефон в качестве ключа тут не спасает: у tdata/.session Telegram часто
    # отдаёт ПУСТОЙ номер, и он подставляется как "id:<uid>", тогда как при входе
    # по номеру стоит реальный "+7…". Разные значения phone → ключ
    # (owner_id, phone) НЕ срабатывает и создаётся второй аккаунт той же
    # личности. Поэтому, если аккаунт с этим tg_user_id у владельца уже есть,
    # приводим phone к его телефону — и ON CONFLICT ниже ОБНОВИТ существующую
    # строку (освежит сессию), а не наплодит дубль. tg_user_id неизменен для
    # аккаунта, так что это надёжный ключ тождества. Без uid тот же приём
    # работает по отпечатку сессии.
    try:
        _uid_val = int(tg_user_id) if tg_user_id is not None else 0
    except (TypeError, ValueError):
        _uid_val = 0
    _existing_phone = None
    if _uid_val > 0:
        _existing_phone = await pool.fetchval(
            "SELECT phone FROM tg_accounts WHERE owner_id=$1 AND tg_user_id=$2 "
            "ORDER BY id LIMIT 1",
            owner_id, _uid_val)
    if _existing_phone is None:
        _existing_phone = await pool.fetchval(
            "SELECT phone FROM tg_accounts WHERE owner_id=$1 AND session_fp=$2 "
            "ORDER BY id LIMIT 1",
            owner_id, _fp)
    if _existing_phone is not None and _existing_phone != phone:
        phone = _existing_phone

    if auto_proxy and not proxy_id:
        proxy_id = await _least_loaded_proxy(pool, owner_id)

    # Лимит флота тарифа (services/tiers.py) — только для НОВОГО аккаунта:
    # переимпорт уже подключённого лимит не тратит. Проверка и запись идут под
    # блокировкой владельца одной транзакцией: пакетный импорт сессий пишет
    # параллельно и иначе проскочил бы лимит пачкой.
    is_new = _existing_phone is None and not await pool.fetchval(
        "SELECT 1 FROM tg_accounts WHERE owner_id=$1 AND phone=$2", owner_id, phone)
    async with pool.acquire() as conn:
        async with conn.transaction():
            if is_new:
                await conn.execute("SELECT pg_advisory_xact_lock(hashtext($1))",
                                   f"tg_accounts_cap|{owner_id}")
                await check_account_cap(pool, conn, owner_id)
            row = await conn.fetchrow(
                """INSERT INTO tg_accounts(owner_id, phone, session_str, tg_user_id,
                       first_name, username, device_model, system_version, app_version,
                       lang_code, system_lang_code, session_fp, api_id, proxy_id)
                   VALUES($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11,$12,$13,$14)
                   ON CONFLICT (owner_id, phone) DO UPDATE
                   SET session_str=$3,
                       tg_user_id=COALESCE($4, tg_accounts.tg_user_id),
                       first_name=COALESCE(NULLIF($5, ''), tg_accounts.first_name),
                       username=COALESCE(NULLIF($6, ''), tg_accounts.username),
                       device_model=COALESCE($7, tg_accounts.device_model),
                       system_version=COALESCE($8, tg_accounts.system_version),
                       app_version=COALESCE($9, tg_accounts.app_version),
                       lang_code=COALESCE($10, tg_accounts.lang_code),
                       system_lang_code=COALESCE($11, tg_accounts.system_lang_code),
                       session_fp=$12,
                       api_id=COALESCE(tg_accounts.api_id, $13),
                       proxy_id=CASE WHEN $15 THEN COALESCE($14, tg_accounts.proxy_id)
                                     ELSE COALESCE(tg_accounts.proxy_id, $14) END,
                       acc_status='active',
                       status_reason=NULL,
                       status_checked_at=now(),
                       is_active=true,
                       -- Переимпорт = НОВАЯ рабочая сессия: снимаем ВСЕ операционные
                       -- блокировки, унаследованные от прошлой (сожжённой) сессии, иначе
                       -- «переподключил, а флот не работает» — аккаунт молча исключался
                       -- из операций/мониторов:
                       --  • in_operation — залипший lock исключал из выборки/прогрева;
                       --  • cooldown_until — старый кулдаун держал respect_cooldown-фильтр;
                       --  • trust_score — крит-обнуление (trust_engine) не проходило
                       --    min_trust-гейт операций и показывало 0% здоровья.
                       in_operation=FALSE,
                       cooldown_until=NULL,
                       trust_score=GREATEST(COALESCE(tg_accounts.trust_score, 1.0), 1.0),
                       flood_count_7d=0,
                       last_used=now()
                   RETURNING id, (xmax = 0) AS created, proxy_id""",
                owner_id,
                phone,
                _enc_session,
                _uid_val or None,
                first_name or "",
                username or "",
                device_model,
                system_version,
                app_version,
                lang_code,
                system_lang_code,
                _fp,
                api_id,
                proxy_id,
                bool(override_proxy),
            )
    acc_id = row["id"]
    # Пароль 2FA, которым вошли, — у аккаунта, зашифрованным (twofa_enc, v331).
    # Без него умершая сессия = потерянный аккаунт: войти заново можно только
    # с паролем, а его владелец ввёл один раз и не записал. Пустой пароль не
    # затирает сохранённый.
    if twofa_password:
        await remember_account_twofa(pool, owner_id, acc_id, twofa_password)
    # След в журнале действий: подключение и переподключение аккаунта раньше
    # не оставляли ничего — на вопрос «откуда этот аккаунт и когда ему сменили
    # сессию» ответа в системе не было. Не бросает.
    await record_manual_action(
        pool, owner_id, "account_add" if row["created"] else "account_reimport",
        target=f"account:{acc_id}")
    # Регистрируем связь телефон→владелец для анти-абуз системы
    await _db().record_phone_link(pool, phone, owner_id)
    # CF-релей НЕ раздаём автоматически: транспорт — прокси (задаёт пользователь)
    # или прямой host-IP. CF/IPv6 — только по явному выбору пользователя. Авто-
    # раздача CF делала его «основой» и запирала аккаунты на нерабочих воркерах.
    # Сразу после подключения — синхронизация контактов «как с устройства»:
    # хранилище контактов уезжает в книгу этого аккаунта своей операцией в общей
    # очереди (решение владельца 11.10.2026). Подключение её не ждёт, сбой
    # постановки ему не мешает.
    from services.contacts_hub.device_sync import schedule_for_new_account
    await schedule_for_new_account(pool, owner_id, acc_id)
    return acc_id, bool(row["created"]), row["proxy_id"]


async def _least_loaded_proxy(pool: asyncpg.Pool, owner_id: int) -> int | None:
    """Наименее загруженный живой прокси владельца (None — прокси нет)."""
    try:
        from services.proxy_balancer import plan_distribution

        prows = await pool.fetch(
            """SELECT p.id,
                      (SELECT COUNT(*) FROM tg_accounts a
                        WHERE a.proxy_id = p.id) AS used
                 FROM user_proxies p
                WHERE p.owner_id=$1 AND p.is_active
                  AND COALESCE(p.is_alive, TRUE)""", owner_id)
        plan = plan_distribution(
            [(int(r["id"]), int(r["used"] or 0)) for r in prows], 1)
        return plan[0] if plan else None
    except Exception as e:
        log.debug("auto proxy pick failed owner=%s: %s", owner_id, e)
        return None


async def add_tg_account(
    pool: asyncpg.Pool,
    owner_id: int,
    phone: str,
    session_str: str,
    tg_user_id: int,
    first_name: str,
    username: str,
    device_model: str | None = None,
    system_version: str | None = None,
    app_version: str | None = None,
    lang_code: str | None = None,
    system_lang_code: str | None = None,
    twofa_password: str | None = None,
) -> int:
    """Записать аккаунт (вход по телефону, QR, `.session`, tdata). → id.

    Обёртка над `upsert_tg_account` с прежней сигнатурой. Аккаунт без прокси
    садится на наименее загруженный живой прокси владельца — так же, как при
    импорте пачкой; раньше это делал только мини-апп, и аккаунт, добавленный
    в боте, сидел на IP сервера.
    """
    acc_id, _created, _proxy = await upsert_tg_account(
        pool, owner_id, phone, session_str, tg_user_id, first_name, username,
        device_model, system_version, app_version, lang_code, system_lang_code,
        auto_proxy=True, twofa_password=twofa_password,
    )
    return acc_id


async def remember_account_twofa(pool: asyncpg.Pool, owner_id: int,
                                 account_id: int, password: str | None) -> bool:
    """Запомнить пароль 2FA аккаунта зашифрованным (пустой — забыть). → записан ли.

    Общая дверь: ею пользуются вход (`upsert_tg_account`) и оформление,
    которое ставит/меняет 2FA массово. Пишем повторно: потеря этой записи
    стоит доступа к аккаунту при следующем перелогине.
    """
    from services.token_vault import encrypt_plaintext_token
    enc = encrypt_plaintext_token(password) if password else None
    for _attempt in (1, 2):
        try:
            await pool.execute(
                "UPDATE tg_accounts SET twofa_enc=$1 WHERE id=$2 AND owner_id=$3",
                enc, account_id, owner_id)
            return True
        except Exception:
            log_exc_swallow(log, f"remember_account_twofa acc={account_id} attempt={_attempt}")
    return False


async def record_manual_action(
    pool: asyncpg.Pool | asyncpg.Connection,
    owner_id: int,
    action: str,
    *,
    target: str | None = None,
    result: str = "success",
    error_msg: str | None = None,
    require_audit: bool = False,
    operation_id: int | None = None,
) -> None:
    """Записать в журнал действие, сделанное человеком руками.

    Зачем. Массовые операции пишут в operation_audit каждый шаг, и по журналу
    видно, что делал движок. А разрушительные действия из интерфейса —
    удаление аккаунтов, ботов, прокси, выдача и отзыв тарифа, приглашение в
    workspace — не писали НИЧЕГО. На вопрос «куда делись сорок аккаунтов»
    ответа в системе не было, хотя доступ к чужим ресурсам даётся и через
    workspace, и через экосистему, то есть удалить их мог не только хозяин.

    account_id остаётся пустым намеренно. behavioral_engine считает риск
    аккаунта как долю неудач среди ВСЕХ его строк в operation_audit за сутки:
    добавив туда записи интерфейса, мы разбавили бы долю неудач и аккаунт
    выглядел бы безопаснее, чем он есть. Идентификатор объекта кладём в target.

    По умолчанию сбой журнала не прерывает действие. В общей транзакции
    require_audit позволяет откатить действие вместе с записью журнала.
    """
    try:
        await pool.execute(
            """INSERT INTO operation_audit(
                   owner_id, action, target, result, error_msg, operation_id
               ) VALUES ($1,$2,$3,$4,$5,$6)""",
            int(owner_id), action, target, result, error_msg, operation_id,
        )
    except Exception:
        if require_audit:
            raise
        log.debug("record_manual_action failed: %s owner=%s", action, owner_id,
                  exc_info=True)


async def get_account_label(
    pool: asyncpg.Pool, acc_id: int, owner_id: int
) -> str | None:
    """Подпись аккаунта для экранов бота. None — аккаунт не этого владельца.

    Экраны подтверждения и деталей показывали имя и ТЕЛЕФОН аккаунта, найдя
    его запросом `WHERE id=$1` без владельца. id приходит в callback_data, то
    есть целиком со стороны клиента, а у каждого пользователя этого продукта
    есть свой MTProto-клиент: подставив чужой номер, посторонний читал чужой
    телефон прямо с экрана. Само действие дальше отбивалось проверкой
    владельца — утекали именно личные данные.

    Одна функция на все такие экраны: их много, и каждый писал запрос сам.
    """
    row = await pool.fetchrow(
        "SELECT first_name, phone FROM tg_accounts WHERE id=$1 AND owner_id=$2",
        int(acc_id), int(owner_id),
    )
    if not row:
        return None
    return row["first_name"] or row["phone"] or f"id{int(acc_id)}"


async def remove_tg_account(pool: asyncpg.Pool, acc_id: int, owner_id: int) -> bool:
    # managed_channels.acc_id не имеет FK ON DELETE CASCADE — чистим вручную в
    # одной транзакции, иначе каналы удалённого аккаунта остаются «фантомами»
    # и продолжают засчитываться в лимит каналов.
    async with pool.acquire() as conn:
        async with conn.transaction():
            await _db().lock_managed_channel_catalog(conn, owner_id)
            await conn.execute(
                "DELETE FROM managed_channels WHERE owner_id=$1 AND acc_id=$2",
                owner_id, acc_id,
            )
            result = await conn.execute(
                "DELETE FROM tg_accounts WHERE id=$1 AND owner_id=$2",
                acc_id, owner_id,
            )
    if result != "DELETE 0":
        await record_manual_action(pool, owner_id, "account_delete", target=str(acc_id))
    return result != "DELETE 0"


async def update_tg_account_used(pool: asyncpg.Pool, acc_id: int, owner_id: int) -> None:
    await pool.execute(
        "UPDATE tg_accounts SET last_used=now() WHERE id=$1 AND owner_id=$2",
        acc_id,
        owner_id,
    )


async def update_tg_account_status(
    pool: asyncpg.Pool,
    acc_id: int,
    owner_id: int,
    is_active: bool,
) -> bool:
    """Обновляет статус активности аккаунта. Возвращает True если запись найдена и обновлена."""
    result = await pool.execute(
        "UPDATE tg_accounts SET is_active=$3 WHERE id=$1 AND owner_id=$2",
        acc_id,
        owner_id,
        is_active,
    )
    return result != "UPDATE 0"


async def get_active_account_for_owner(
    pool: asyncpg.Pool, owner_id: int
) -> dict | None:
    """Возвращает первый активный аккаунт пользователя (используется ranking_checker'ом).

    Всегда фильтруется по owner_id — пользователь видит только свои аккаунты.
    """
    row = await pool.fetchrow(
        "SELECT a.*, p.proxy_url FROM tg_accounts a "
        "LEFT JOIN user_proxies p ON p.id=a.proxy_id AND p.is_active=TRUE "
        "WHERE a.owner_id=$1 AND a.is_active=TRUE AND a.session_str IS NOT NULL "
        "ORDER BY a.last_used DESC NULLS LAST, a.added_at DESC LIMIT 1",
        owner_id,
    )
    return dict(row) if row else None

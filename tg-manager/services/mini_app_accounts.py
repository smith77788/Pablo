"""Аккаунты Telegram владельца — маршруты мини-аппа.

Вынесено из `services/mini_app_api.py`: 39 маршрутов `/api/miniapp/account*`
и `/api/miniapp/accounts*` — список и карточка, массовые действия, профиль,
диалоги консоли, прокси и заметки, жалоба на спам-блок, оживление, прогрев,
здоровье, и четыре способа добавить аккаунт (телефон, QR, файл сессии, архив
tdata).

Вместе с ручками уехали семь замыканий, которыми пользуется ТОЛЬКО этот блок:
`_accounts_where`, `_build_profile_params`, `_console_account`,
`_multipart_file_and_proxy`, `_parse_access_hash`, `_persist_login`,
`_resolve_proxy_url`. Условие готовности аккаунта (`ACTIVE_ACC_SQL`) осталось
в монолите на уровне модуля: его читает не только этот блок, и второй копии у
него быть не должно — именно из-за расхождения счётчик «готовых» когда-то
считал мёртвые аккаунты.

В монолите остался `accounts_bulk_profile`: двухстрочная обёртка над ОБЩИМ
замыканием `_bulk_edit_op`, которым пользуются ещё боты и каналы.

Аккаунт — главный расходуемый ресурс продукта: его теряют за бан, поэтому
темп, карантин и выбор под нагрузкой живут не здесь, а в
`services/resource_selector.py`, `services/infra_memory.py` и
`services/account_manager.py`. Здесь только разбор запроса, скоуп владельца,
русские ошибки и вызов движка. Поведение при переносе не менялось: тела
обработчиков и строки регистрации маршрутов перенесены дословно.
"""
from __future__ import annotations

import asyncio
import base64
from collections import OrderedDict
from datetime import datetime, timezone
import re
import time

from aiohttp import web


# Потолок «применить ко всему срезу». Было 5000 — меньше, чем флот у крупных
# владельцев; сверх потолка операция честно сообщает, сколько не вошло (поле
# capped в ответе). Совпадает с FLEET_MASS_CAP в mini_app/screens/fleet_tools.js.
MASS_CAP = 20000


# Значение среза «пул», означающее «аккаунты без пула».
UNPOOLED = "__none__"

# Запись известного пароля 2FA (account_twofa_known): неверных сверок в час на
# аккаунт и журнальное имя действия, по которому они считаются.
_TWOFA_KNOWN_MAX_WRONG = 3
_TWOFA_KNOWN_ACTION = "twofa_known"
_TWOFA_KNOWN_MAX_LEN = 256


def _console_error_ru(exc: BaseException) -> str:
    """Отказ консоли аккаунта — по-русски, словами уже существующего разбора.

    Семь обработчиков консоли отвечали владельцу `f"Ошибка: {str(exc)[:140]}"`,
    то есть сырым текстом telethon: «The key is not registered in the system»,
    «A wait of 45 seconds is required», «Could not find the input entity».
    Владелец английского не читает, а главное — каждая из этих фраз означает
    РАЗНОЕ действие: переавторизовать аккаунт, подождать, начать диалог из
    общего чата. Разбор этих форм в продукте уже есть
    (`account_console.classify_error`) и ровно эти случаи и называет; здесь он
    просто не звался, хотя ошибки прилетают из той же консоли.

    Фраза о неизвестной ошибке у разбора своя, и в ней остаётся хвост
    исходного текста — он нужен в поддержке; владельцу он не мешает, потому
    что остальное предложение русское.
    """
    try:
        from services.account_console import classify_error
        return classify_error(str(exc))[1]
    except Exception:  # разбор — удобство, а не обязанность
        return "⚠️ Ошибка аккаунта — проверьте сессию и прокси"


def setup_routes(app: web.Application, pool) -> None:
    """Зарегистрировать маршруты аккаунтов на приложении мини-аппа."""
    from services import owner_reason as _owner_reason
    from services.mini_app_api import (
        _FLOODED_SQL, _FOREIGN_SQL, _LOW_TRUST_SQL, _NO2FA_SQL,
        ACCOUNT_FILTERS, ACCOUNT_STAGES, ACTIVE_ACC_SQL, _body_wants_platform_scope, _csv_resp, _err, _geo_code, _get_uid,
        _json_resp, _obus, _proxy_display_host, _safe_count, _safe_fetch,
        _safe_fetchrow, _safe_fetchval, _text, _wants_platform_scope, log,
        alert_owner_drain, normalize_phone, read_upload, read_upload_text,
        require_owner_pin,
    )
    from services.security import validate_string
    from core.commands import CommandContext, bus_for
    from core.commands.http import http_status
    from core.domain.accounts import commands as account_commands

    def _mass_cap() -> int:
        # Читаем при каждом вызове: тест подменяет потолок на маленький.
        return MASS_CAP

    def _norm_tag(raw) -> str:
        """Тег: без решётки и крайних пробелов, нижний регистр, до 32 символов."""
        t = str(raw or "").strip().lstrip("#").strip().lower()
        t = re.sub(r"\s+", " ", t)
        return t[:32]

    def _accounts_where(uid: int, flt: str, stage: str, q: str, admin: bool = False,
                        acc_pool: str = "", geo: str = "", tag: str = "") -> tuple[str, list]:
        """Собрать WHERE + args для списка аккаунтов из фильтра здоровья, CRM-статуса
        и поиска. Возвращает (sql_where, args). Серверная фильтрация снимает
        100-лимит клиента: срез считается по ВСЕЙ таблице, не по загруженной странице.
        admin=True — межтенантный просмотр (все аккаунты платформы, без owner-скоупа)."""
        if admin:
            clauses = ["TRUE"]
            args: list = []
        else:
            clauses = ["owner_id=$1"]
            args = [uid]
        if flt == "active":
            # Честный «активный» = тот, кого реально возьмёт операция. Список и
            # счётчик обязаны показывать ОДИН набор: клик по чипу «Активные N»
            # открывает ровно тех, кого обещал счётчик, и масс-операция по этому
            # срезу идёт ровно по ним. Условие — общее (ACTIVE_ACC_SQL).
            clauses.append(ACTIVE_ACC_SQL)
        elif flt == "cooldown":
            clauses.append("cooldown_until IS NOT NULL AND cooldown_until > now()")
        elif flt == "banned":
            clauses.append("COALESCE(acc_status,'ok') = 'banned'")
        elif flt == "spamblock":
            clauses.append("COALESCE(acc_status,'ok') = 'spamblock'")
        elif flt == "proxy_down":
            # Аккаунты, простаивающие ИЗ-ЗА ПРОКСИ, а не по своей вине: сами они
            # целы, но каждая их операция падает по сети. Без этого среза мёртвый
            # прокси нельзя было ни увидеть списком, ни починить оптом.
            # Строго is_alive=FALSE: непроверенный прокси (NULL) — не мёртвый.
            # Текст условия совпадает с _PROXY_DOWN_SQL, которым считает плитку
            # экран «Здоровье»; здесь он выписан, потому что его сторожит
            # tests/test_fleet_proxy_visibility.py.
            clauses.append(
                "proxy_id IS NOT NULL AND EXISTS ("
                "SELECT 1 FROM user_proxies p WHERE p.id = tg_accounts.proxy_id "
                "AND p.is_alive IS FALSE)")
        elif flt == "attention":
            # Ровно то, что считает значок вкладки «Аккаунты»: условие берём
            # ИЗ НЕГО, а не переписываем рядом — иначе значок и список начнут
            # расходиться, и число на вкладке станет необъяснимым.
            from services.mini_app_badges import ACCOUNTS_ATTENTION_SQL
            clauses.append(ACCOUNTS_ATTENTION_SQL)
        elif flt == "low_trust":
            # Тот же порог, что у плитки «Низкий траст» на экране «Здоровье».
            clauses.append(_LOW_TRUST_SQL)
        elif flt == "flooded":
            # Ловили флуд-ожидание за 7 дней — плитка «Флуд 7д» на «Здоровье».
            clauses.append(_FLOODED_SQL)
        elif flt == "foreign":
            # Чужие сеансы — плитка «Чужие сеансы» на «Здоровье».
            clauses.append(_FOREIGN_SQL)
        elif flt == "no2fa":
            # Без пароля 2FA — плитка «Без 2FA» на «Здоровье».
            clauses.append(_NO2FA_SQL)
        elif flt == "dead":
            # Невоскрешаемые: забанен / удалён-деактивирован / сессия отозвана.
            # Именно их массово удаляют «в один тап». Конфликт двух IP (cooldown)
            # СЮДА не входит — он лечится перезаливом, а не удалением.
            clauses.append("COALESCE(acc_status,'ok') IN ('banned','deactivated','session_expired')")
        if stage in ACCOUNT_STAGES:
            args.append(stage)
            if stage == "new":
                # «Новый» в разбивке включает аккаунты без проставленной стадии
                # (stage IS NULL трактуется как 'new'). Фильтр обязан показывать
                # ровно тех, кого считает чип, иначе клик по «Новый N» открыл бы
                # меньше, чем обещал счётчик.
                clauses.append(f"(stage = ${len(args)} OR stage IS NULL)")
            else:
                clauses.append(f"stage = ${len(args)}")
        if q:
            args.append(f"%{q}%")
            n = len(args)
            clauses.append(f"(phone ILIKE ${n} OR first_name ILIKE ${n} OR username ILIKE ${n})")
        # Пул — то, чем владелец делит флот на группы. На экране «Инфраструктура»
        # он был виден числом («Пул europe — 42 акк») и ничем больше: открыть
        # эти 42 аккаунта было нечем, среза под пул не существовало.
        if acc_pool == UNPOOLED:
            # «Без пула» — отдельный срез: строка «Без пула» на экране пулов
            # открывала ВЕСЬ флот (пустой пул = нет фильтра).
            clauses.append("(pool IS NULL OR pool = '')")
        elif acc_pool:
            args.append(acc_pool)
            clauses.append(f"pool = ${len(args)}")
        # Страна аккаунта = страна его прокси (так же считает geo_router). На
        # карте присутствия страна была видна столбиком и числом, и ничем
        # больше: открыть «эти 42 аккаунта в Германии» было нечем.
        if geo:
            args.append(geo)
            clauses.append(
                "COALESCE((SELECT UPPER(p.geo_country) FROM user_proxies p "
                "WHERE p.id = tg_accounts.proxy_id), 'UNKNOWN') = ${}".format(len(args)))
        # Метка (schema_v424): ОДИН источник правды — массив tg_accounts.tags.
        # Раньше срез читал таблицу account_tags, а дверь выбора аккаунтов для
        # операций (flood_engine) — массив: метка из приложения для операций не
        # существовала. Форма `tags @> ARRAY[$n]` берёт тот же индекс, что и
        # дверь выбора, то есть срез на экране и срез операции — один набор.
        if tag:
            args.append(tag)
            clauses.append(
                "COALESCE(tg_accounts.tags,'{{}}') @> ARRAY[${}]::text[]".format(len(args)))
        return " AND ".join(clauses), args

    def _platform_read_requested(request: web.Request) -> bool:
        return (request.rel_url.query.get("scope") or "").strip().lower() in ("all", "platform")

    async def _platform_read_denial(uid: int):
        """A process-local admin cache cannot authorize account data disclosure."""
        from bot.utils.subscription import is_permanent_platform_admin

        if is_permanent_platform_admin(uid):
            return None
        try:
            current = await pool.fetchval(
                "SELECT EXISTS(SELECT 1 FROM platform_admin_sessions "
                "WHERE user_id=$1 AND expires_at > statement_timestamp())",
                uid, timeout=2.0,
            )
        except Exception as exc:
            log.warning("account platform read grant unavailable (%s)", type(exc).__name__)
            return _err("Не удалось подтвердить доступ к аккаунтам платформы", 503)
        if current is not True:
            return _err("Нет действующего доступа к аккаунтам платформы", 403)
        return None

    async def accounts(request: web.Request) -> web.Response:
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        # По умолчанию — СВОИ аккаунты (даже для админа). Платформенный срез —
        # только явным ?scope=platform. Иначе два админ-профиля видели одинаковые
        # 25 аккаунтов всей платформы вместо своих.
        admin = _platform_read_requested(request)
        if admin and (denial := await _platform_read_denial(uid)) is not None:
            return denial
        # Параметры серверной пагинации/фильтрации
        qs = request.rel_url.query
        flt = qs.get("filter", "all")
        if flt not in ACCOUNT_FILTERS:
            flt = "all"
        stage = (qs.get("stage") or "").strip().lower()
        if stage and stage not in ACCOUNT_STAGES:
            stage = ""
        q = (qs.get("q") or "").strip()[:64]
        acc_pool = (qs.get("pool") or "").strip()[:64]
        acc_geo = _geo_code(qs.get("geo"))
        acc_tag = _norm_tag(qs.get("tag"))
        from services import list_sort
        order = list_sort.order_by("accounts", qs.get("sort"), qs.get("dir"))
        try:
            offset = max(0, int(qs.get("offset", 0)))
        except (TypeError, ValueError):
            offset = 0
        try:
            limit = min(200, max(1, int(qs.get("limit", 100))))
        except (TypeError, ValueError):
            limit = 100

        # admin=True — межтенантный просмотр всех аккаунтов платформы (без owner-скоупа).
        where, args = _accounts_where(uid, flt, stage, q, admin=admin,
                                      acc_pool=acc_pool, geo=acc_geo, tag=acc_tag)
        page_args = args + [limit, offset]
        # Прод 17.12.2026: база в другом регионе, каждый запрос ~145 мс, а
        # экран делал 12 запросов строго по очереди (1,8 с). Независимые
        # запросы — страница, итог под фильтром, KPI и стадии — идут разом,
        # добавки к строкам страницы (пульс+вердикт, бюджет) — тоже разом.
        if admin:
            st_coro = _safe_fetchrow(pool,
                """SELECT COUNT(*) AS total,
                          COUNT(*) FILTER (WHERE COALESCE(acc_status,'ok')='banned') AS banned,
                          COUNT(*) FILTER (WHERE COALESCE(acc_status,'ok')='spamblock') AS spamblock,
                          COUNT(*) FILTER (WHERE cooldown_until IS NOT NULL AND cooldown_until > now()) AS cooldown,
                          COUNT(*) FILTER (WHERE COALESCE(acc_status,'ok') IN ('banned','deactivated','session_expired')) AS dead,
                          COUNT(*) FILTER (WHERE """ + ACTIVE_ACC_SQL + """) AS active
                   FROM tg_accounts""")
        else:
            st_coro = _safe_fetchrow(pool,
                """SELECT COUNT(*) AS total,
                          COUNT(*) FILTER (WHERE COALESCE(acc_status,'ok')='banned') AS banned,
                          COUNT(*) FILTER (WHERE COALESCE(acc_status,'ok')='spamblock') AS spamblock,
                          COUNT(*) FILTER (WHERE cooldown_until IS NOT NULL AND cooldown_until > now()) AS cooldown,
                          COUNT(*) FILTER (WHERE COALESCE(acc_status,'ok') IN ('banned','deactivated','session_expired')) AS dead,
                          COUNT(*) FILTER (WHERE """ + ACTIVE_ACC_SQL + """) AS active,
                          -- Простаивают из-за прокси: аккаунт цел, чинить надо
                          -- прокси. Строго IS FALSE — непроверенный не считаем.
                          COUNT(*) FILTER (
                              WHERE proxy_id IS NOT NULL AND EXISTS (
                                  SELECT 1 FROM user_proxies p
                                   WHERE p.id = tg_accounts.proxy_id AND p.is_alive IS FALSE)
                          ) AS proxy_down
                   FROM tg_accounts WHERE owner_id=$1""", uid)
        if admin:
            stages_coro = _safe_fetch(pool,
                "SELECT COALESCE(stage,'new') AS stage, COUNT(*) AS c FROM tg_accounts "
                "GROUP BY COALESCE(stage,'new')")
        else:
            stages_coro = _safe_fetch(pool,
                "SELECT COALESCE(stage,'new') AS stage, COUNT(*) AS c FROM tg_accounts "
                "WHERE owner_id=$1 GROUP BY COALESCE(stage,'new')", uid)
        rows_coro = _safe_fetch(pool,
            f"""SELECT id, phone, first_name, username, is_active, last_used, added_at,
                      -- trust_score хранится 0..1 → отдаём как проценты 0..100
                      -- (фронт рендерит как «${{trust}}%»). Без *100 всё было ~1%.
                      ROUND(COALESCE(trust_score, 1.0) * 100) AS trust_score,
                      COALESCE(acc_status, 'ok') AS acc_status,
                      cooldown_until, cluster, stage, pool,
                      -- Чужие сеансы аккаунта (дозор угона, services/session_watch).
                      COALESCE(foreign_sessions, 0) AS foreign_sessions,
                      -- Без сессии аккаунт не берёт ни одна операция (условие
                      -- двери выбора). Строке это тоже нужно: иначе экран
                      -- показывает «Активен» там, где работать нечем.
                      (session_str IS NOT NULL) AS has_session,
                      (COALESCE(tg_user_id,0) > 0) AS avatar_eligible,
                      -- Живость прокси СКАЛЯРНЫМ подзапросом, а не JOIN: у
                      -- tg_accounts и user_proxies совпадают id/owner_id/
                      -- is_active, и после JOIN условия из _accounts_where
                      -- стали бы неоднозначными — запрос упал бы, а список
                      -- аккаунтов молча опустел.
                      (proxy_id IS NOT NULL) AS has_proxy,
                      (SELECT p.is_alive FROM user_proxies p
                        WHERE p.id = tg_accounts.proxy_id) AS proxy_alive,
                      (SELECT COALESCE(p.label, p.geo_country) FROM user_proxies p
                        WHERE p.id = tg_accounts.proxy_id) AS proxy_label,
                      -- Сколько ботов уже у аккаунта: у @BotFather потолок 20,
                      -- и фабрика ботов выбирала аккаунты вслепую.
                      (SELECT COUNT(*) FROM managed_bots mb
                        WHERE mb.acc_id = tg_accounts.id
                          AND mb.deleted_at IS NULL) AS bots_owned,
                      -- Метки строки — из того же массива, по которому
                      -- операции выбирают аккаунты (schema_v424).
                      COALESCE(tags, '{{}}') AS tags
               FROM tg_accounts WHERE {where}
               ORDER BY {order}, id
               LIMIT ${len(args)+1} OFFSET ${len(args)+2}""", *page_args)
        # Сколько всего под текущим фильтром — для пагинации «Загрузить ещё».
        count_coro = _safe_count(pool,
            f"SELECT COUNT(*) FROM tg_accounts WHERE {where}", *args)
        rows, filtered_total, st, stage_rows = await asyncio.gather(
            rows_coro, count_coro, st_coro, stages_coro)
        filtered_total = int(filtered_total or 0)

        # Единый риск-пульс поверх сырого acc_status: аккаунт может быть is_active
        # («Активен» в UI), но иммунная система (restriction_events/flood/trust/
        # health_score) держит его в карантине/риске — и операции его тихо
        # пропускают (is_account_quarantined fail-open). Без этого пользователь
        # видит «Активен», а действия по нему не идут («аккаунты не работают,
        # хотя активны»). Мержим health_status в каждую строку (owner-scoped;
        # для admin межтенантного просмотра пропускаем — health по своим).
        rows = [dict(r) for r in (rows or [])]
        # Метки приходят в самой строке (tg_accounts.tags) — отдельного
        # запроса больше нет: раньше он читал вторую таблицу, и экран показывал
        # метки, которых дверь выбора аккаунтов не видела (schema_v424).
        for r in rows:
            r["tags"] = sorted(str(t) for t in (r.get("tags") or []) if t)
            if admin:
                r.pop("avatar_eligible", None)
        async def _health_and_verdict() -> None:
            if not admin and rows:
                try:
                    from services.infra_memory import get_account_health
                    # Пульс только для строк этой страницы: вердикт тот же, а
                    # считать весь флот ради ста строк стоило ~200 мс на каждую
                    # страницу и подгрузку при 10 000 аккаунтов (замер 08.11.2026).
                    _hp = await get_account_health(
                        pool, uid, account_ids=[r["id"] for r in rows])
                    _hmap = {a["account_id"]: a for a in _hp.get("accounts", [])}
                    for r in rows:
                        h = _hmap.get(r["id"])
                        if h:
                            r["health_status"] = h["status"]          # quarantine|at_risk|healthy
                            r["health_score"] = h["score"]
                            r["restrictions"] = h.get("restrictions", 0)
                            r["floods"] = h.get("floods", 0)
                            # Причина — рядом со статусом: список показывал «🛑 На
                            # паузе» без неё, и владелец шёл искать объяснение в
                            # карточку аккаунта.
                            r["health_reason"] = h.get("reason") or ""
                            r["health_needs_owner"] = bool(h.get("needs_owner"))
                except Exception as _e:  # fail-soft: пульс не должен ронять список
                    log.debug("accounts health merge owner=%s: %s", uid, _e)

            # Одна метка здоровья на строку (Работает / Пауза / Нужно действие /
            # Потерян) — из пульса флота, тем же предикатом, что дверь выбора.
            # Фронт рисует значок по ней, а не собирает его сам из шести оценок.
            if not admin and rows:
                try:
                    from services import account_verdict as _verdict
                    await _verdict.annotate(pool, uid, rows)
                except Exception as _e:  # fail-soft: метка не должна ронять список
                    log.debug("accounts verdict owner=%s: %s", uid, _e)

        async def _budget() -> None:
            # Остаток дневного бюджета действий на аккаунт. Список говорил
            # «дневной лимит исчерпан», но не говорил, СКОЛЬКО осталось у
            # остальных: человек не мог понять, хватит ли флота на задуманную
            # операцию, пока она не останавливалась на середине. Считаем только
            # по ПОКАЗАННОЙ странице — это запрос к operation_audit, и по всему
            # парку он стоил бы заметно дороже ради цифры, которой не видно.
            if not admin and rows:
                try:
                    from services import account_budget as _ab
                    _lim = await _ab.get_daily_budget(pool)
                    _left = await _ab.remaining_bulk(
                        pool, [r["id"] for r in rows], limit=_lim)
                    for r in rows:
                        r["budget_left"] = _left.get(r["id"])
                        r["budget_limit"] = _lim or None
                except Exception as _e:
                    # Fail-soft: остаток — добавка к строке, а не её суть. Но
                    # молча подставлять ноль нельзя: ноль здесь значит «больше
                    # ничего нельзя», а это другое утверждение. Собственный сбой
                    # счёта движок закрывает сам — `remaining_bulk` на
                    # нечитаемом счёте отдаёт НОЛЬ, ровно как отбор перед
                    # операцией, то есть ноль на экране совпадает с тем, что
                    # сделает исполнитель. Здесь ловится только отказ уровнем
                    # выше (нет модуля, нет колонки) — там остатка не существует.
                    log.debug("accounts budget owner=%s: %s", uid, _e)
                    for r in rows:
                        r.setdefault("budget_left", None)
                        r.setdefault("budget_limit", None)

        await asyncio.gather(_health_and_verdict(), _budget())

        # Одно действие-лечение на строку. Считается ПОСЛЕ мержа пульса —
        # карантин/риск видны только оттуда. Список важнее подсказки: любая
        # ошибка здесь молча оставляет строки без кнопок.
        try:
            from services import account_fix as _afix
            _afix.annotate(rows)
        except Exception as _e:  # pragma: no cover
            log.debug("accounts fix annotate owner=%s: %s", uid, _e)

        # Серверная агрегация KPI (глобальные счётчики, не срез). Админ — по всей
        # платформе, обычный пользователь — по своим аккаунтам.
        stats = {k: int((st[k] if st and k in st.keys() else 0) or 0)
                 for k in ("total", "banned", "spamblock", "cooldown", "dead",
                           "active", "proxy_down")} if st else {}
        # by_stage скоупим по owner_id для не-админа (иначе — межтенантная утечка
        # разбивки стадий по ВСЕЙ платформе). Админ видит всё, как в основной статистике.
        # Аккаунты без проставленной CRM-стадии (stage IS NULL) считаем «new» —
        # это и есть первая стадия воронки «только заведён, ещё не обработан».
        # Иначе разбивка охватывала лишь аккаунты со стадией, и чип «Все»
        # показывал их сумму (7 из 52) — владелец читал это как «всего 7
        # аккаунтов». Теперь COALESCE(stage,'new') покрывает ВЕСЬ флот, и сумма
        # чипов сходится с «Все 52» сверху (жалоба: «количество аккаунтов и
        # готовых не верное»).
        by_stage = {r["stage"]: int(r["c"] or 0) for r in (stage_rows or [])
                    if r.get("stage") in ACCOUNT_STAGES}
        stats["by_stage"] = by_stage
        if admin and (denial := await _platform_read_denial(uid)) is not None:
            return denial
        response = _json_resp({
            "accounts": rows,
            "resource_menu": not admin,
            "stats": stats,
            "admin_view": admin,
            "page": {
                "offset": offset, "limit": limit,
                "filtered_total": filtered_total,
                "has_more": offset + len(rows) < filtered_total,
                "filter": flt, "stage": stage, "q": q, "pool": acc_pool,
                "tag": acc_tag, "sort": qs.get("sort") or "default",
            },
        })
        if admin:
            response.headers["Cache-Control"] = "no-store"
        return response

    async def accounts_trust_trend(request: web.Request) -> web.Response:
        """У кого падает доверие. Только чтение.

        РАЗРЫВ. История доверия писалась каждые полчаса и чистилась по сроку, а
        читать её не читал никто: экран показывал только сегодняшнее число.
        Аккаунт, у которого доверие сползает третью неделю, и аккаунт, который
        только что поднялся с нуля, выглядели одинаково.
        """
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            days = max(1, min(180, int(request.query.get("days") or 14)))
        except (TypeError, ValueError):
            days = 14
        from services import trust_engine as _te
        try:
            return _json_resp(await _te.falling(pool, uid, days=days))
        except Exception as exc:
            log.exception("accounts_trust_trend uid=%s", uid)
            return _owner_reason.response(
                exc, fallback="Не удалось прочитать историю доверия.")

    async def accounts_dropouts(request: web.Request) -> web.Response:
        """Кто выбыл из флота за период. Только чтение.

        РАЗРЫВ. Журнал выбытия существовал ради ОДНОГО сообщения в личку:
        «аккаунт выбыл». Пропустил сообщение — и потери флота нигде не видны. А
        это главный ответ на вопрос, не слишком ли быстро мы гоним аккаунты.
        """
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            days = max(1, min(365, int(request.query.get("days") or 30)))
        except (TypeError, ValueError):
            days = 30
        from services import account_monitor as _am
        try:
            return _json_resp(await _am.dropouts(pool, uid, days=days))
        except Exception as exc:
            log.exception("accounts_dropouts uid=%s", uid)
            return _owner_reason.response(
                exc, fallback="Не удалось прочитать журнал выбытия.")

    async def accounts_tags(request: web.Request) -> web.Response:
        """Теги владельца с числом аккаунтов — для чипов фильтра и подсказок."""
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        rows = await _safe_fetch(pool,
            "SELECT tag, COUNT(*) AS n FROM tg_accounts a, unnest(a.tags) AS tag "
            "WHERE a.owner_id=$1 AND tag <> '' "
            "GROUP BY tag ORDER BY COUNT(*) DESC, tag LIMIT 200", uid)
        return _json_resp({"tags": [{"tag": r["tag"], "count": int(r["n"])} for r in (rows or [])]})

    async def account_detail(request: web.Request) -> web.Response:
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        # Платформенный срез только по явному ?scope=platform (по умолчанию — свой).
        admin = _platform_read_requested(request)
        if admin and (denial := await _platform_read_denial(uid)) is not None:
            return denial
        try:
            acc_id = int(request.match_info["acc_id"])
        except (KeyError, ValueError):
            return _err("Неверный идентификатор аккаунта", 400)
        if admin:
            from bot.utils.subscription import is_permanent_platform_admin

            acc = await _safe_fetchrow(pool,
                """SELECT id, phone, first_name, username, tg_user_id,
                          is_active, added_at, last_used,
                          ROUND(COALESCE(trust_score, 1.0) * 100) AS trust_score,
                          COALESCE(acc_status, 'ok') AS acc_status,
                          status_reason, cooldown_until, cluster, stage, proxy_id,
                          COALESCE(foreign_sessions, 0) AS foreign_sessions, project, pool
                   FROM tg_accounts WHERE id=$1 AND (
                        owner_id=$2 OR $3::boolean OR EXISTS (
                            SELECT 1 FROM platform_admin_sessions
                             WHERE user_id=$2 AND expires_at > statement_timestamp()
                        )
                   )""", acc_id, uid, is_permanent_platform_admin(uid))
        else:
            acc = await _safe_fetchrow(pool,
                """SELECT id, phone, first_name, username, tg_user_id,
                          is_active, added_at, last_used,
                          ROUND(COALESCE(trust_score, 1.0) * 100) AS trust_score,
                          COALESCE(acc_status, 'ok') AS acc_status,
                          status_reason, cooldown_until, cluster, stage, proxy_id,
                          COALESCE(foreign_sessions, 0) AS foreign_sessions, project, pool
                   FROM tg_accounts WHERE id=$1 AND owner_id=$2""", acc_id, uid)
        if not acc:
            if admin and (denial := await _platform_read_denial(uid)) is not None:
                return denial
            return _err("Аккаунт не найден", 404)
        caps = await _safe_fetchrow(pool,
            """SELECT can_invite, can_dm, can_create_channel, can_create_bot,
                      can_set_username, is_premium, has_2fa,
                      daily_dm_limit, daily_invite_limit, last_discovery
               FROM account_capabilities WHERE account_id=$1""", acc_id)
        warmup = await _safe_fetchrow(pool,
            """SELECT id, current_day, target_days, status, started_at
               FROM account_warmup_plans WHERE account_id=$1
               ORDER BY started_at DESC LIMIT 1""", acc_id)
        # Состояние восстановления. Без него карточка аккаунта со спам-блоком
        # была тупиком: статус «ограничен» и ни слова о том, что система уже
        # который день вытаскивает этот аккаунт (или давно сдалась и ждёт
        # решения человека).
        rehab = None
        _rh_row = await _safe_fetchrow(pool,
            """SELECT r.phase, r.note, r.attempts, r.next_action_at,
                      r.release_at, r.relapses, a.acc_status, a.cooldown_until
                 FROM account_rehab_state r
                 JOIN tg_accounts a ON a.id = r.acc_id
                WHERE r.acc_id=$1""", acc_id)
        if _rh_row:
            try:
                from services import account_rehab as _rh

                rehab = _rh.describe(dict(_rh_row))
            except Exception:
                log.debug("account_detail rehab acc=%s", acc_id)
        recent_ops = await _safe_fetch(pool,
            """SELECT id, op_type, label, status, done_items, total_items, created_at
               FROM operation_queue WHERE owner_id=$1
               ORDER BY created_at DESC, id DESC LIMIT 8""", uid)
        # Риск-пульс аккаунта — объясняет «активен, но операции его пропускают»
        # (тот же единый сигнал, что и в списке; owner-scoped, fail-soft).
        health = None
        if not admin:
            try:
                from services.infra_memory import get_account_health
                _hp = await get_account_health(pool, uid, account_ids=[acc_id])
                health = next((a for a in _hp.get("accounts", [])
                               if a["account_id"] == acc_id), None)
            except Exception as _e:
                log.debug("account_detail health owner=%s acc=%s: %s", uid, acc_id, _e)
        # Та же одна метка, что в списке (account_verdict): карточка не имеет
        # права называть аккаунт иначе, чем строка, по которой в неё пришли.
        verdict = None
        if not admin:
            try:
                from services import account_verdict as _verdict
                verdict = await _verdict.for_account(pool, uid, dict(acc))
            except Exception as _e:
                log.debug("account_detail verdict owner=%s acc=%s: %s", uid, acc_id, _e)
        # Допуск: что этому аккаунту можно в его состоянии. Ограниченный
        # аккаунт (спам-блок, карантин, прогрев, заморозка) не выбывает из
        # всех операций: безопасные — просмотр, реакции, вступление, выход —
        # он выполняет, и карточка говорит это прямо, а не только «ограничен».
        clearance = None
        try:
            from services import account_clearance as _clear

            _conds = (await _clear.conditions_for_accounts(pool, [dict(acc)])).get(int(acc_id))
            if _conds:
                clearance = _clear.describe(_conds)
        except Exception as _e:
            log.debug("account_detail clearance acc=%s: %s", acc_id, _e)
        # Прокси/IP аккаунта — ЧЕРЕЗ ЧТО он выходит в сеть. Пользователь должен
        # видеть свой реальный IP и уникален ли он. Транспорт (account_manager):
        # свой прокси (уник. IP 1:1) → свой IPv6 → CF-relay (ОБЩИЙ IP) → прямое.
        # Только для владельца: прокси/IPv6 привязаны к owner_id; для admin
        # межтенантного просмотра lookup по его uid дал бы неверный «общий IP».
        transport = None
        pid = None
        if not admin:
            try:
                pid = acc["proxy_id"]
            except Exception:
                pid = None
        if pid:
            prow = await _safe_fetchrow(pool,
                "SELECT id, label, proxy_url, proxy_type, is_alive FROM user_proxies "
                "WHERE id=$1 AND owner_id=$2", pid, uid)
            if prow:
                from services.token_vault import decrypt_token
                host = ""
                try:
                    host = _proxy_display_host(decrypt_token(prow["proxy_url"]) or "")
                except Exception:
                    host = ""
                transport = {
                    "kind": "proxy", "unique": True,
                    "proxy_id": prow["id"],
                    "label": prow["label"] or "",
                    "host": host,                       # это и есть выходной IP/хост аккаунта
                    "proxy_type": prow["proxy_type"] or "socks5",
                    "is_alive": prow["is_alive"],
                    "title": "Свой прокси — уникальный IP 1:1",
                }
        if transport is None and not admin:
            # Нет своего прокси: IPv6 (если настроен у владельца) или общий CF-relay/прямое.
            ipv6 = False
            try:
                from database.db import get_ipv6_subnet
                ipv6 = bool(await get_ipv6_subnet(pool, uid))
            except Exception:
                ipv6 = False
            if ipv6:
                transport = {"kind": "ipv6", "unique": True,
                             "title": "Свой IPv6 — уникальный IP без прокси"}
            else:
                transport = {"kind": "shared", "unique": False,
                             "title": "Без своего прокси — общий CF-relay/прямое (НЕ уникальный IP)"}
        from services.network_builder import project_pilot_enabled

        # Безопасность аккаунта — одна картина выживаемости: 2FA (установлен и
        # сохранён ли у нас пароль — без сохранённого аккаунт не вернуть),
        # запасной ключ (второй наш сеанс, оживляет аккаунт при смерти основной
        # сессии), чужие сеансы и включена ли автозащита щита. Раньше запасной
        # ключ был виден только флот-широким тумблером, а по аккаунту — никак.
        security = None
        if not admin:
            srow = await _safe_fetchrow(pool,
                "SELECT (twofa_enc IS NOT NULL) AS twofa_saved, "
                "(reserve_session_enc IS NOT NULL) AS has_reserve, reserve_auth_hash, "
                "CASE WHEN twofa_reset_until > now() THEN twofa_reset_until END AS reset_until, "
                "(twofa_mismatch_at IS NOT NULL) AS password_changed "
                "FROM tg_accounts WHERE id=$1 AND owner_id=$2", acc_id, uid)
            guard = {}
            try:
                from services import account_shield as _shield
                _cfg = await _shield.get_shield_config(pool, uid)
                guard = {"sessions": bool(getattr(_cfg, "guard_sessions", False)),
                         "reserve": bool(getattr(_cfg, "guard_reserve", False)),
                         "twofa": bool(getattr(_cfg, "guard_twofa", False))}
            except Exception as _e:
                log.debug("account_detail shield owner=%s acc=%s: %s", uid, acc_id, _e)
            security = {
                "has_2fa": bool(caps and caps["has_2fa"]),
                "twofa_saved": bool(srow and srow["twofa_saved"]),
                "has_reserve": bool(srow and srow["has_reserve"]),
                "foreign_sessions": int(acc["foreign_sessions"] or 0),
                "guard": guard,
                # Сигналы атаки (services/account_alarm): запрошенный сброс
                # пароля 2FA и пароль, сменённый не через Infragram.
                "reset_until": (srow["reset_until"].isoformat()
                                if srow and srow.get("reset_until") else None),
                "password_changed": bool(srow and srow.get("password_changed")),
            }
        # Бот Infragram — бизнес-бот аккаунта (services/account_business_bot):
        # подключён ли и почему нет (нет Premium, пауза Telegram и т. п.).
        business_bot = None
        if not admin:
            try:
                from services import account_business_bot as _bb
                business_bot = _bb.describe(await _bb.get_status(pool, uid, acc_id))
            except Exception as _e:
                log.debug("account_detail business_bot acc=%s: %s", acc_id, _e)
        if admin and (denial := await _platform_read_denial(uid)) is not None:
            return denial
        response = _json_resp({
            "account": acc,
            "business_bot": business_bot,
            "avatar_eligible": not admin and bool(acc.get("tg_user_id")),
            "public_channel_capacity_available": not admin and bool(acc["is_active"]) and project_pilot_enabled(uid),
            "capabilities": caps,
            "warmup": warmup,
            "rehab": rehab,
            "recent_ops": recent_ops,
            "health": health,
            "verdict": verdict,
            "clearance": clearance,
            "transport": transport,
            "security": security,
        })
        if admin:
            response.headers["Cache-Control"] = "no-store"
        return response

    avatar_cache: OrderedDict[tuple[int, int, int], tuple[float, str | None]] = OrderedDict()
    avatar_slot = asyncio.Semaphore(1)

    async def account_avatar(request: web.Request) -> web.Response:
        uid = _get_uid(request)
        if not uid:
            return _err("Нужна авторизация", 401)
        raw = request.match_info.get("acc_id", "")
        if not re.fullmatch(r"[1-9][0-9]{0,9}", raw) or int(raw) > 2147483647:
            return _err("Неверный идентификатор аккаунта", 400)
        acc_id = int(raw)

        async def owner_row():
            return await _safe_fetchrow(pool,
                "SELECT tg_user_id FROM tg_accounts WHERE id=$1 AND owner_id=$2", acc_id, uid)

        def thumbnail(value):
            res = _json_resp({"avatar": value})
            res.headers["Cache-Control"] = "private, no-store"
            return res

        row = await owner_row()
        if not row:
            return _err("Аккаунт не найден", 404)
        target = row["tg_user_id"]
        if type(target) is not int or not 0 < target < 2**52:
            return thumbnail(None)
        key = (uid, acc_id, target)
        cached = avatar_cache.get(key)
        if cached and cached[0] > time.monotonic():
            avatar_cache.move_to_end(key)
            return thumbnail(cached[1])
        if avatar_slot.locked():
            return thumbnail(None)
        from config import BOT_TOKEN
        from services.mini_app_bots import _telegram_bot_thumbnail

        if not re.fullmatch(r"[0-9]+:[A-Za-z0-9_-]+", BOT_TOKEN or ""):
            return thumbnail(None)
        async with avatar_slot:
            try:
                data = await _telegram_bot_thumbnail(BOT_TOKEN, target)
            except Exception:
                # The underlying URL can contain a bot credential.
                data = None
            same = await owner_row()
            if not same or same["tg_user_id"] != target:
                return _err("Аккаунт не найден", 404)
            value = base64.b64encode(data).decode("ascii") if data else None
            avatar_cache[key] = (time.monotonic() + (60 if value else 30), value)
            avatar_cache.move_to_end(key)
            if len(avatar_cache) > 64:
                avatar_cache.popitem(last=False)
            return thumbnail(value)

    async def accounts_export(request: web.Request) -> web.Response:
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        # Экспорт — свои аккаунты; вся платформа только по явному ?scope=platform.
        admin = _platform_read_requested(request)
        if admin and (denial := await _platform_read_denial(uid)) is not None:
            return denial
        if admin:
            rows = await _safe_fetch(pool,
                """SELECT id, phone, first_name, username, tg_user_id,
                          is_active, added_at, last_used,
                          ROUND(COALESCE(trust_score, 1.0) * 100) AS trust_score,
                          COALESCE(acc_status, 'ok') AS acc_status,
                          cooldown_until
                   FROM tg_accounts
                   ORDER BY is_active DESC, last_used DESC NULLS LAST""")
        else:
            rows = await _safe_fetch(pool,
                """SELECT id, phone, first_name, username, tg_user_id,
                          is_active, added_at, last_used,
                          ROUND(COALESCE(trust_score, 1.0) * 100) AS trust_score,
                          COALESCE(acc_status, 'ok') AS acc_status,
                          cooldown_until
                   FROM tg_accounts WHERE owner_id=$1
                   ORDER BY is_active DESC, last_used DESC NULLS LAST""", uid)
        header = ["id", "phone", "first_name", "username", "tg_user_id",
                  "is_active", "trust_score", "acc_status", "cooldown_until",
                  "last_used", "added_at"]
        csv_rows = []
        for r in rows:
            cd = r.get("cooldown_until")
            csv_rows.append([
                r.get("id"),
                r.get("phone"),
                r.get("first_name"),
                r.get("username"),
                r.get("tg_user_id"),
                r.get("is_active"),
                r.get("trust_score"),
                r.get("acc_status"),
                cd.isoformat() if cd else "",
                r.get("last_used"),
                r.get("added_at"),
            ])
        if admin and (denial := await _platform_read_denial(uid)) is not None:
            return denial
        response = _csv_resp("accounts_export.csv", header, csv_rows)
        if admin:
            response.headers["Cache-Control"] = "no-store"
        return response

    async def accounts_check(request: web.Request) -> web.Response:
        """Массовая проверка аккаунтов (админ: все, обычный: свои)."""
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        # «Проверить все» = ВСЕ аккаунты в области видимости, включая неактивные:
        # смысл проверки — в т.ч. вернуть в строй ошибочно отключённые (об этом и
        # предупреждение в UI). Фильтр is_active здесь выбирал только активные
        # (6 из 25) и противоречил обещанию кнопки. Скоуп: по умолчанию СВОИ;
        # вся платформа — только явным ?scope=platform у админа (не по умолчанию,
        # иначе админ проверял бы чужие аккаунты).
        admin = _wants_platform_scope(request, uid)
        if admin:
            rows = await _safe_fetch(pool, "SELECT id FROM tg_accounts")
        else:
            rows = await _safe_fetch(pool,
                "SELECT id FROM tg_accounts WHERE owner_id=$1", uid)
        ids = [int(r["id"]) for r in (rows or [])]
        if not ids:
            return _err("Нет аккаунтов для проверки", 400)
        # Быстрая проверка (без диалога с @SpamBot): сессия жива, аккаунт не
        # удалён и не заморожен. Полная ещё спрашивает @SpamBot про спамблок —
        # это дольше и само по себе действие аккаунта. Исполнитель умел обе,
        # экран всегда запускал полную. По умолчанию — полная, как было.
        # can_read_body в части клиентов/версий aiohttp — False при живом теле;
        # без чтения JSON настройка «быстрая проверка» не доходила до params.
        try:
            _body = await request.json()
        except Exception:
            _body = {}
        if not isinstance(_body, dict):
            _body = {}
        _spambot = not (isinstance(_body, dict) and _body.get("spambot") is False)
        try:
            _params = {"account_ids": ids, "check_spambot": _spambot}
            if admin:
                # Проверка подключается к Telegram сессией аккаунта, поэтому
                # исполнитель по умолчанию чужие id отбрасывает. Право на
                # платформенный срез проверено выше — отмечаем его явно.
                _params["cross_owner"] = True
            op_id = await _obus.submit(
                pool, uid, "check_accounts_health", _params,
                total_items=len(ids),
                label=(f"Проверка · аккаунтов: {len(ids)}"
                       + ("" if _spambot else " · быстрая")),
            )
            return _json_resp({"ok": True, "op_id": op_id, "count": len(ids),
                               "spambot": _spambot})
        except PermissionError as exc:
            # Отказ по тарифу (operation_bus.PlanRequiredError) — это НЕ сбой:
            # честный 403 с причиной вместо сырого 500 с внутренним текстом.
            return _err(str(exc) or "Требуется подписка", 403)
        except Exception as exc:
            log.exception("accounts_check uid=%d", uid)
            return _owner_reason.response(exc)

    def _build_profile_params(op: str, body: dict, ids: list) -> tuple:
        """Собрать params для profile_setter. Возвращает (params, label) или (None, error)."""
        params: dict = {"op": op, "account_ids": ids}
        if op == "name":
            fn = (body.get("first_name") or "").strip()
            if not fn:
                return None, "Укажите имя"
            params["name_data"] = {
                "first_name": fn,
                "last_name": (body.get("last_name") or "").strip(),
                "about": (body.get("about") or "").strip(),
            }
            return params, "Смена имени/bio"
        if op == "avatar":
            url = (body.get("avatar_url") or "").strip()
            if not url:
                return None, "Укажите ссылку на аватар"
            params["avatar_url"] = url
            return params, "Смена аватара"
        if op == "2fa":
            np = (body.get("new_password") or "").strip()
            if not np:
                return None, "Укажите новый пароль"
            params["new_password"] = np
            params["current_password"] = (body.get("current_password") or "").strip()
            params["hint"] = (body.get("hint") or "").strip()
            return params, "Смена 2FA"
        if op == "username":
            un = (body.get("username") or "").strip().lstrip("@")
            if not un:
                return None, "Укажите username"
            params["username"] = un
            return params, "Смена username"
        if op == "bio":
            about = (body.get("about") or "").strip()
            if not about:
                return None, "Укажите текст «О себе»"
            params["about"] = about[:70]
            return params, "Смена «О себе»"
        if op == "close_sessions":
            return params, "Закрыть сторонние сессии"
        if op == "privacy":
            key = (body.get("privacy_key") or "").strip()
            if key not in ("phone", "invite", "lastseen"):
                return None, "Неизвестный ключ приватности"
            params["privacy_key"] = key
            params["privacy_allow"] = bool(body.get("privacy_allow"))
            return params, "Настройка приватности"
        if op == "reset_2fa":
            cp = (body.get("current_password") or "").strip()
            if not cp:
                return None, "Укажите текущий пароль 2FA для снятия"
            params["current_password"] = cp
            return params, "Снятие 2FA"
        if op in ("clear_bio", "remove_username", "remove_avatar", "set_online", "check_restriction"):
            return params, {"clear_bio": "Очистка «О себе»", "remove_username": "Снятие username",
                            "remove_avatar": "Удаление фото", "set_online": "В сети",
                            "check_restriction": "Проверка ограничений"}[op]
        return None, "Неизвестная операция"

    async def _accounts_pool_plan(body, uid, where, args, requested):
        from services import fleet_pool_plan as plans
        from services import infra_hub as infra
        from services.channel_change_approval import ApprovalError

        raw = body.get("value")
        mode, token = body.get("pool_plan"), body.get("confirmation")
        if (raw is not None and not isinstance(raw, str)) or mode not in ("preview", "apply"):
            return _err("Неверный план назначения пула", 400)
        if mode == "apply" and (not isinstance(token, str) or not 1 <= len(token) <= 2048):
            return _err("Сначала подтвердите предпросмотр", 400)
        try:
            target = infra.normalize_pool_name(raw) if raw else None
            values = (pool, uid, target, where, args, _mass_cap(), requested)
            data = await (plans.prepare(*values) if mode == "preview" else plans.apply(*values, token))
            return _json_resp(data)
        except infra.PoolNameError as e:
            return _err(str(e), 400)
        except plans.PoolPlanTooLarge as e:
            return _err(str(e), 422)
        except ApprovalError as e:
            return _err(str(e), 409)
        except Exception as exc:
            log.exception("accounts_pool_plan uid=%s", uid)
            return _owner_reason.response(exc)

    async def accounts_mass_preview(request: web.Request) -> web.Response:
        """Что именно будет стёрто массовым удалением. ТОЛЬКО чтение.

        POST /api/miniapp/accounts/mass/preview. Подтверждение называло одно
        число — «удалить N аккаунтов безвозвратно». Но статус аккаунта
        проверяется не постоянно: среди отмеченных мог оказаться ЖИВОЙ, у
        которого состояние «мёртв» осталось со старой проверки, — и владелец
        уничтожал рабочую сессию, не увидев об этом ни слова. Здесь он видит,
        сколько из отмеченных живы по статусу и насколько свежа проверка.
        """
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            body = await request.json()
        except Exception:
            return _err("Не удалось разобрать запрос", 400)
        ids = sorted({int(x) for x in (body.get("account_ids") or [])
                      if str(x).lstrip("-").isdigit()})
        if not ids or len(ids) > _mass_cap():
            return _err("Отметьте аккаунты в пределах лимита", 400)
        row = await _safe_fetchrow(
            pool,
            "SELECT COUNT(*) AS found, "
            " COUNT(*) FILTER (WHERE COALESCE(acc_status,'ok') NOT IN "
            "   ('banned','deactivated','session_expired')) AS alive, "
            " COUNT(*) FILTER (WHERE status_checked_at IS NULL) AS never_checked, "
            " EXTRACT(DAY FROM now() - MIN(status_checked_at))::int AS oldest_days "
            "FROM tg_accounts WHERE owner_id=$1 AND id=ANY($2::bigint[])",
            uid, ids)
        if not row or not int(row["found"] or 0):
            return _err("Этих аккаунтов уже нет", 404)
        found = int(row["found"])
        alive = int(row["alive"] or 0)
        never = int(row["never_checked"] or 0)
        oldest = row["oldest_days"]
        parts = [f"найдено {found} из отмеченных {len(ids)}"]
        if alive:
            parts.append(f"живых по статусу: {alive}")
        else:
            parts.append("живых по статусу нет")
        if never:
            parts.append(f"никогда не проверялись: {never}")
        elif oldest is not None and int(oldest) > 0:
            parts.append(f"самая старая проверка — {int(oldest)} дн. назад")
        return _json_resp({
            "ok": True, "asked": len(ids), "found": found, "alive": alive,
            "never_checked": never,
            "oldest_check_days": (None if oldest is None else int(oldest)),
            "words": "; ".join(parts),
        })

    async def accounts_mass(request: web.Request) -> web.Response:
        """Массовое действие над выбранными аккаунтами.
        body: {op: check|scan|leave_all|name|avatar|2fa, account_ids: [..], ...}"""
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            body = await request.json()
        except Exception:
            return _err("Неверный запрос", 400)
        if not isinstance(body, dict):
            return _err("Неверный запрос", 400)
        op = body.get("op")
        target_stage = None
        if op == "set_stage":
            if body.get("select_all_filtered") and "target_stage" not in body:
                return _err("Укажите новый статус для выбранного среза", 400)
            raw_stage = body.get("target_stage", body.get("stage"))
            if raw_stage is not None and not isinstance(raw_stage, str):
                return _err("Неизвестный статус", 400)
            target_stage = (raw_stage or "").strip().lower() or None
            if target_stage is not None and target_stage not in ACCOUNT_STAGES:
                return _err("Неизвестный статус", 400)
        # По умолчанию масс-операция идёт по СВОИМ аккаунтам (даже у админа) —
        # чтобы админ случайно не оперировал над чужими. Платформенный срез —
        # только явным {"scope":"platform"} в теле.
        admin = _body_wants_platform_scope(uid, body)
        planned_pool = op == "set_pool" and "pool_plan" in body
        if planned_pool and (admin or body.get("scope") == "platform"):
            return _err("Пул назначается только своим аккаунтам", 400)
        capped = 0
        # Режим «применить ко всему срезу»: id берём не из загруженной страницы,
        # а резолвим весь набор под текущим фильтром на сервере (тот же WHERE, что
        # и список) со скоупом owner/admin. Снимает 100-лимит для масс-операций.
        if body.get("select_all_filtered"):
            flt = body.get("filter", "all")
            if flt not in ACCOUNT_FILTERS:
                return _err("Неизвестный фильтр аккаунтов", 400)
            if any(body.get(key) is not None and not isinstance(body[key], str)
                   for key in ("stage", "q", "pool", "geo", "tag")):
                return _err("Неверный формат фильтра аккаунтов", 400)
            stage = (body.get("stage") or "").strip().lower()
            if stage and stage not in ACCOUNT_STAGES:
                return _err("Неизвестный статус в фильтре", 400)
            qterm = (body.get("q") or "").strip()[:64]
            # Срез по пулу обязан доехать и сюда: иначе «применить ко всему
            # срезу» взяло бы аккаунты вне показанного пула — операция ушла бы
            # шире, чем видел владелец.
            bpool = (body.get("pool") or "").strip()[:64]
            # То же и про срез по стране: иначе «применить ко всему срезу»
            # ушло бы по всему флоту, а владелец видел одну страну.
            bgeo = _geo_code(body.get("geo"))
            if (body.get("geo") or "").strip() and not bgeo:
                return _err("Неизвестная страна в фильтре", 400)
            btag = _norm_tag(body.get("tag"))
            # A filter/count cannot identify the rows the owner reviewed.
            # Refuse even legacy clients before resolving or mutating any row.
            if op == "delete":
                return _err("Удаление всего среза недоступно. Отметьте конкретные аккаунты.", 409)
            where, wargs = _accounts_where(uid, flt, stage, qterm, admin=admin,
                                           acc_pool=bpool, geo=bgeo, tag=btag)
            if planned_pool:
                return await _accounts_pool_plan(body, uid, where, wargs, None)
            # Потолок выборки — MASS_CAP. Сколько под фильтром сверх него,
            # отдаём в ответе (capped): операция не должна молча взять
            # меньше, чем видел владелец.
            owned = await _safe_fetch(pool,
                f"SELECT id FROM tg_accounts WHERE {where} ORDER BY id LIMIT {_mass_cap() + 1}",
                *wargs)
            ids = [int(r["id"]) for r in (owned or [])]
            cap = _mass_cap()
            if len(ids) > cap:
                total_under = await _safe_count(pool,
                    f"SELECT COUNT(*) FROM tg_accounts WHERE {where}", *wargs)
                capped = max(0, int(total_under or 0) - cap)
                ids = ids[:cap]
            if not ids:
                return _err("Под фильтром нет аккаунтов", 404)
        else:
            if planned_pool:
                raw_ids = body.get("account_ids")
                if (not isinstance(raw_ids, list) or not raw_ids or len(raw_ids) > _mass_cap()
                        or any(type(i) is not int or not 0 < i < 2**63 for i in raw_ids)):
                    return _err("Выберите корректный список аккаунтов в пределах лимита", 400)
                plan_ids = sorted(set(raw_ids))
                return await _accounts_pool_plan(
                    body, uid, "owner_id=$1 AND id=ANY($2::bigint[])", [uid, plan_ids], len(plan_ids))
            ids_in = [int(x) for x in (body.get("account_ids") or []) if str(x).lstrip("-").isdigit()]
            if not ids_in:
                return _err("Выберите аккаунты", 400)
            if admin:
                owned = await _safe_fetch(pool,
                    "SELECT id FROM tg_accounts WHERE id = ANY($1::bigint[])",
                    ids_in)
            else:
                owned = await _safe_fetch(pool,
                    "SELECT id FROM tg_accounts WHERE owner_id=$1 AND id = ANY($2::bigint[])",
                    uid, ids_in)
            ids = [int(r["id"]) for r in (owned or [])]
            if not ids:
                return _err("Аккаунты не найдены", 404)
        n = len(ids)
        try:
            if op == "set_pool":
                # Пул выбранным аккаунтам (или всему срезу). Раньше назначить
                # пул из мини-аппа было нечем — только из бота, хотя пустой
                # экран пулов отправлял «назначить на карточке аккаунта».
                from services import infra_hub as _ih
                raw_pool = body.get("value")
                if raw_pool in (None, ""):
                    new_pool = None
                else:
                    try:
                        new_pool = _ih.normalize_pool_name(raw_pool)
                    except _ih.PoolNameError as e:
                        return _err(str(e), 400)
                if admin:
                    return _err("Пул назначается только своим аккаунтам", 400)
                changed = await _ih.assign_pool(pool, uid, new_pool, account_ids=ids)
                return _json_resp({"ok": True, "count": changed, "pool": new_pool,
                                   "label": _ih.pool_label(new_pool), "capped": capped})
            if op in ("add_tag", "remove_tag"):
                # Метка пишется ОБЩЕЙ дверью в массив tg_accounts.tags — тот
                # самый, по которому операции выбирают аккаунты. Раньше здесь
                # стоял свой INSERT во вторую таблицу (account_tags), и метка
                # из приложения для операций не существовала (schema_v424).
                tag = _norm_tag(body.get("value") or body.get("tag_value"))
                if not tag:
                    return _err("Укажите тег", 400)
                if admin:
                    return _err("Метки ставятся только своим аккаунтам", 400)
                from services import account_bulk_attrs as _aba
                door = _aba.add_role if op == "add_tag" else _aba.remove_role
                try:
                    changed = await door(pool, uid, ids, tag)
                except ValueError as exc:
                    return _err(str(exc) or "Метка не принята", 400)
                return _json_resp({"ok": True, "count": int(changed), "selected": n,
                                   "tag": tag, "capped": capped})
            if op == "set_gender":
                # Пол — локальная категоризация оператора (персоны под
                # анти-детект). Умела только панель в боте.
                from services import account_bulk_attrs as _aba
                if admin:
                    return _err("Пол проставляется только своим аккаунтам", 400)
                try:
                    changed = await _aba.set_gender(
                        pool, uid, ids, str(body.get("value") or "").strip())
                except ValueError as exc:
                    return _err(str(exc) or "Неизвестный пол", 400)
                return _json_resp({"ok": True, "count": int(changed), "selected": n,
                                   "capped": capped})
            if op == "regen_versions":
                # Перегенерация device-fingerprint: у пачки аккаунтов не должно
                # быть одинаковой сигнатуры, и каждому выдаётся своя. Умела
                # только панель в боте, хотя действие локальное (без Telegram).
                from services import account_bulk_attrs as _aba
                if admin:
                    return _err("Версии перегенерируются только своим аккаунтам", 400)
                changed = await _aba.regenerate_versions(pool, uid, ids)
                return _json_resp({"ok": True, "count": int(changed), "selected": n,
                                   "capped": capped})
            if op == "check":
                _params = {"account_ids": ids, "check_spambot": True}
                if admin:
                    # См. accounts_check: признак ставится только после проверки
                    # прав на платформенный срез.
                    _params["cross_owner"] = True
                op_id = await _obus.submit(
                    pool, uid, "check_accounts_health", _params,
                    total_items=n, label=f"Проверка · аккаунтов: {n}")
                return _json_resp({"ok": True, "op_id": op_id, "count": n, "capped": capped})
            if op == "scan":
                op_id = await _obus.submit(
                    pool, uid, "scan_owned_resources", {"account_ids": ids},
                    total_items=n, label=f"Скан ресурсов: {n} акк.")
                return _json_resp({"ok": True, "op_id": op_id, "count": n, "capped": capped})
            if op == "set_stage":
                # Пере­мещение в CRM-статус — чистое DB-действие, без очереди/Telethon.
                result = await pool.execute(
                    "UPDATE tg_accounts SET stage=$1 WHERE owner_id=$2 AND id=ANY($3::bigint[])",
                    target_stage, uid, ids)
                changed = int(result.split()[-1])
                return _json_resp({"ok": True, "count": changed, "stage": target_stage,
                                   "capped": capped})
            if op == "keep_online":
                # «Держать в сети» выбранным аккаунтам или всему срезу —
                # чистое DB-действие, сам держатель — services/keep_online.
                from services import keep_online as _ko
                if admin:
                    return _err("Режим «в сети» ставится только своим аккаунтам", 400)
                modes = _ko.normalize_modes(body.get("modes"))
                if modes is None or "modes" not in body:
                    return _err("Выберите режимы: круглосуточно, днём, вечером или смешанный", 400)
                changed = await _ko.set_modes(pool, uid, ids, modes)
                return _json_resp({"ok": True, "count": changed, "selected": n,
                                   "label": _ko.modes_label(modes), "capped": capped})
            if op == "detach_proxy":
                # Снять прокси у выбранных аккаунтов — чтобы работать БЕЗ прокси
                # (прямое соединение). Чистое DB-действие. После этого аккаунт
                # не привязан к IP прокси и подключается напрямую.
                await pool.execute(
                    "UPDATE tg_accounts SET proxy_id=NULL WHERE owner_id=$1 AND id=ANY($2::bigint[])",
                    uid, ids)
                return _json_resp({"ok": True, "count": n, "capped": capped})
            if op == "delete":
                # Тот же код Infragram, что у удаления одного аккаунта: иначе
                # массовое удаление обходило стену.
                gate = await require_owner_pin(request, pool, uid)
                if gate is not None:
                    return gate
                # Жёсткое удаление только явно выбранных аккаунтов.
                # Необратимо. Связанные строки: часть таблиц имеет
                # FK ON DELETE CASCADE/SET NULL (trust/health history, flood_log,
                # gifts и т.п.) и чистится сразу; таблицы БЕЗ FK
                # (account_status_events/daily_stats/rehab_state) остаются висячими,
                # но не обрабатываются (consumers join'ят tg_accounts) и подчищаются
                # фоново в db_maintenance. Скоуп уже применён при резолве ids
                # (owner/admin), поэтому чужие не заденем.
                res = await pool.execute(
                    "DELETE FROM tg_accounts WHERE id=ANY($1::bigint[])"
                    + ("" if admin else " AND owner_id=$2"),
                    ids, *([] if admin else [uid]))
                deleted = int(str(res).rsplit(" ", 1)[-1]) if str(res).startswith("DELETE") else n
                # Массовое удаление идёт сырым запросом мимо db.remove_tg_account,
                # поэтому журнал пишем здесь: иначе на вопрос «куда делись сорок
                # аккаунтов» ответа в системе нет, а удалить их мог и напарник по
                # workspace.
                if deleted:
                    from database.db import record_manual_action

                    await record_manual_action(
                        pool, uid, "accounts_bulk_delete",
                        target=",".join(str(i) for i in ids[:50]))
                    alert_owner_drain(pool, uid, "account_delete", f"аккаунтов: {deleted}")
                return _json_resp({"ok": True, "count": deleted, "capped": capped})
            if op == "leave_all":
                # leave_all_chats — по одному аккаунту, ставим N операций
                op_ids = []
                for aid in ids:
                    oid = await _obus.submit(
                        pool, uid, "leave_all_chats", {"account_id": aid},
                        total_items=1, label=f"Выход из всех чатов (акк. {aid})")
                    op_ids.append(int(oid))
                return _json_resp({"ok": True, "op_ids": op_ids, "count": n, "capped": capped})
            if op in ("name", "avatar", "2fa", "username", "bio", "close_sessions", "privacy",
                      "clear_bio", "remove_username", "remove_avatar", "reset_2fa",
                      "set_online", "check_restriction"):
                params, label = _build_profile_params(op, body, ids)
                if params is None:
                    return _err(label, 400)
                op_id = await _obus.submit(
                    pool, uid, "profile_setter", params,
                    total_items=n, label=f"{label}: {n} акк.")
                return _json_resp({"ok": True, "op_id": op_id, "count": n, "capped": capped})
            return _err("Неизвестная операция", 400)
        except PermissionError as exc:
            # Отказ по тарифу (operation_bus.PlanRequiredError) — это НЕ сбой:
            # честный 403 с причиной вместо сырого 500 с внутренним текстом.
            return _err(str(exc) or "Требуется подписка", 403)
        except Exception as exc:
            log.exception("accounts_mass uid=%d op=%s", uid, op)
            return _owner_reason.response(exc)

    async def account_profile(request: web.Request) -> web.Response:
        """Сменить профиль аккаунта: имя/bio | аватар | 2FA (op).
        Маппится на op_type=profile_setter (контракт _exec_bulk_set_profile)."""
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            acc_id = int(request.match_info["acc_id"])
            body = await request.json()
        except Exception:
            return _err("Неверный запрос", 400)
        owns = await _safe_count(pool,
            "SELECT COUNT(*) FROM tg_accounts WHERE id=$1 AND owner_id=$2", acc_id, uid)
        if not owns:
            return _err("Аккаунт не найден", 404)
        op = body.get("op")
        params: dict = {"op": op, "account_ids": [acc_id]}
        if op == "name":
            fn = (body.get("first_name") or "").strip()
            if not fn:
                return _err("Укажите имя", 400)
            params["name_data"] = {
                "first_name": fn,
                "last_name": (body.get("last_name") or "").strip(),
                "about": (body.get("about") or "").strip(),
            }
            label = "Смена имени/bio"
        elif op == "avatar":
            url = (body.get("avatar_url") or "").strip()
            if not url:
                return _err("Укажите ссылку на аватар", 400)
            params["avatar_url"] = url
            label = "Смена аватара"
        elif op == "2fa":
            np = (body.get("new_password") or "").strip()
            if not np:
                return _err("Укажите новый пароль", 400)
            params["new_password"] = np
            params["current_password"] = (body.get("current_password") or "").strip()
            params["hint"] = (body.get("hint") or "").strip()
            label = "Смена 2FA"
        elif op == "username":
            un = (body.get("username") or "").strip().lstrip("@")
            if not un:
                return _err("Укажите username", 400)
            params["username"] = un
            label = "Смена username"
        elif op == "close_sessions":
            label = "Закрыть сторонние сессии"
        elif op == "privacy":
            pk = (body.get("privacy_key") or "phone").strip()
            if pk not in ("phone", "invite", "lastseen"):
                return _err("Настройка приватности: телефон, приглашения в группы или «был в сети»", 400)
            params["privacy_key"] = pk
            params["privacy_allow"] = bool(body.get("privacy_allow", False))
            label = f"Приватность: {pk}"
        elif op == "reset_2fa":
            cp = (body.get("current_password") or "").strip()
            if not cp:
                return _err("Укажите текущий пароль 2FA для снятия", 400)
            params["current_password"] = cp
            label = "Снятие 2FA"
        elif op in ("clear_bio", "remove_username", "remove_avatar", "set_online", "check_restriction"):
            label = {"clear_bio": "Очистка «О себе»", "remove_username": "Снятие username",
                     "remove_avatar": "Удаление фото", "set_online": "В сети",
                     "check_restriction": "Проверка ограничений"}[op]
        else:
            return _err("Неизвестная операция", 400)
        # Единичный аккаунт — исполняем ИНЛАЙН с немедленным результатом (как
        # check_restriction). Раньше op просто ставился в очередь и молча падал в
        # фоне при мёртвой сессии/прокси → пользователь видел «ничего не происходит».
        acc = await _safe_fetchrow(pool,
            "SELECT id, session_str, device_model, system_version, app_version, "
            "lang_code, system_lang_code, "
            "(SELECT proxy_url FROM user_proxies up WHERE up.id=tg_accounts.proxy_id AND up.is_active=TRUE) AS proxy_url "
            "FROM tg_accounts WHERE id=$1 AND owner_id=$2 AND is_active=TRUE", acc_id, uid)
        if not acc or not acc.get("session_str"):
            return _err("Аккаунт недоступен", 400)
        try:
            from services import profile_setter_engine as pse
            res = await asyncio.wait_for(
                pse.apply_op(acc["session_str"], dict(acc), op, params), timeout=45)
            if res.get("ok"):
                # То же, что делает очередь (op_worker._exec_bulk_set_profile):
                # пароль 2FA, поставленный с карточки аккаунта, раньше не
                # сохранялся нигде — тот же дефект, что закрывала v331 для
                # массового пути; закрытые чужие сеансы обнуляют дозор.
                from database import db as _db
                if op == "2fa":
                    await _db.remember_account_twofa(
                        pool, uid, acc_id, params.get("new_password") or "")
                elif op == "reset_2fa":
                    await _db.remember_account_twofa(pool, uid, acc_id, "")
                elif op == "close_sessions":
                    from services import session_watch as _sw
                    await _sw.forget(pool, uid, acc_id)
                return _json_resp({"ok": True, "result": res, "label": label})
            return _err(res.get("error") or "Операция не выполнена", 400)
        except asyncio.TimeoutError:
            return _err("Аккаунт не ответил за 45с — проверьте прокси/сессию", 400)
        except Exception as exc:
            log.exception("account_profile inline uid=%d acc=%d op=%s", uid, acc_id, op)
            return _err(_console_error_ru(exc), 400)

    async def account_login_code(request: web.Request) -> web.Response:
        """Получить последний код входа Telegram для аккаунта (инлайн, из чата 777000).
        Аналог «Получить код авторизации» — раньше в mini-app недоступно."""
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            acc_id = int(request.match_info["acc_id"])
        except (KeyError, ValueError):
            return _err("Неверный идентификатор аккаунта", 400)
        acc = await _safe_fetchrow(pool,
            "SELECT id, session_str, device_model, system_version, app_version, "
            "lang_code, system_lang_code, "
            "(SELECT proxy_url FROM user_proxies up WHERE up.id=tg_accounts.proxy_id AND up.is_active=TRUE) AS proxy_url "
            "FROM tg_accounts WHERE id=$1 AND owner_id=$2 AND is_active=TRUE", acc_id, uid)
        if not acc or not acc.get("session_str"):
            return _err("Аккаунт недоступен", 400)
        from services import owner_guard
        if not await owner_guard.has_pin(pool, uid):
            return _json_resp({"error": "Сначала настройте код Infragram в разделе «Мои входы»", "need_pin_setup": True}, status=403)
        denied = await require_owner_pin(request, pool, uid, mandatory=True)
        if denied is not None:
            return denied
        try:
            from services import profile_setter_engine as pse
            # Таймаут на инлайн-коннект — иначе зависание → edge 502/520.
            res = await asyncio.wait_for(
                pse.get_login_code(acc["session_str"], {**dict(acc), "_low_risk": True}), timeout=30
            )
            if res.get("ok"):
                # Код прочитал владелец — значит, вход его: дозор атаки
                # (services/account_alarm) не будет тревожить об этом коде.
                from services import account_alarm as _alarm
                await _alarm.note_code_read(pool, uid, acc_id)
                alert_owner_drain(pool, uid, "login_code", f"Аккаунт #{acc_id}")
                response = _json_resp({"ok": True, "code": res["code"]})
                response.headers["Cache-Control"] = "no-store, private"
                return response
            return _err(res.get("error") or "Код не найден", 404)
        except asyncio.TimeoutError:
            return _err("Аккаунт не ответил за 30с — проверьте прокси/сессию", 400)
        except Exception:
            log.exception("account_login_code uid=%d acc=%d", uid, acc_id)
            return _err("Ошибка получения кода", 400)

    async def account_check_restriction(request: web.Request) -> web.Response:
        """Инлайн-проверка ограничений одного аккаунта (жив/ограничен/удалён).
        Аналог раздела «ПРОВЕРКА» Telegram Expert — результат сразу, без очереди."""
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            acc_id = int(request.match_info["acc_id"])
        except (KeyError, ValueError):
            return _err("Неверный идентификатор аккаунта", 400)
        acc = await _safe_fetchrow(pool,
            "SELECT id, session_str, device_model, system_version, app_version, "
            "lang_code, system_lang_code, "
            "(SELECT proxy_url FROM user_proxies up WHERE up.id=tg_accounts.proxy_id AND up.is_active=TRUE) AS proxy_url "
            "FROM tg_accounts WHERE id=$1 AND owner_id=$2 AND is_active=TRUE", acc_id, uid)
        if not acc or not acc.get("session_str"):
            return _err("Аккаунт недоступен", 400)
        try:
            from services import profile_setter_engine as pse
            # Инлайн-коннект к Telegram с ЖЁСТКИМ таймаутом: без него зависший
            # коннект (мёртвая сессия/плохой прокси) висит до edge-таймаута и
            # отдаёт 502/520 → фронт показывает «Сервис временно недоступен».
            res = await asyncio.wait_for(
                pse.check_restriction(acc["session_str"], {**dict(acc), "_low_risk": True}), timeout=30
            )
            if not res.get("ok"):
                # Бизнес-ошибка (не смогли проверить), НЕ 502 — иначе фронт покажет
                # «сервис недоступен» вместо реальной причины.
                return _err(res.get("error") or "Не удалось проверить аккаунт", 400)
            return _json_resp({
                "ok": True,
                "alive": res.get("alive"),
                "restricted": res.get("restricted"),
                "deleted": res.get("deleted"),
                "reason": res.get("reason"),
                "username": res.get("username"),
                "user_id": res.get("user_id"),
            })
        except asyncio.TimeoutError:
            return _err("Аккаунт не ответил за 30с — проверьте прокси/сессию", 400)
        except Exception:
            log.exception("account_check_restriction uid=%d acc=%d", uid, acc_id)
            return _err("Ошибка проверки аккаунта", 400)

    async def account_business_bot_connect(request: web.Request) -> web.Response:
        """«Подключить ещё раз»: бот Infragram бизнес-ботом этого аккаунта.

        Подключение ставится само при добавлении аккаунта; кнопка нужна, когда
        оно не прошло (купили Premium, включили бизнес-режим бота, кончилась
        пауза Telegram). Операция в общей очереди, итог — в карточке и журнале."""
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            acc_id = int(request.match_info["acc_id"])
        except (KeyError, ValueError):
            return _err("Неверный идентификатор аккаунта", 400)
        if not 0 < acc_id <= 2147483647:
            return _err("Неверный идентификатор аккаунта", 400)
        acc = await _safe_fetchrow(pool,
            "SELECT id FROM tg_accounts WHERE id=$1 AND owner_id=$2 AND is_active=TRUE",
            acc_id, uid)
        if not acc:
            return _err("Аккаунт не найден", 404)
        from services import account_business_bot as _bb
        op_id = await _bb.schedule(pool, uid, [acc_id],
                                   label="Подключение бизнес-бота: повтор")
        if not op_id:
            return _err("Не удалось поставить подключение в очередь", 503)
        return _json_resp({"ok": True, "op_id": op_id,
                           "business_bot": _bb.describe({"status": _bb.PENDING})})

    async def accounts_business_bot_summary(request: web.Request) -> web.Response:
        """Сколько аккаунтов флота ещё без бизнес-бота Infragram (экран «Аккаунты»)."""
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        from services import account_business_bot as _bb
        try:
            summary = await _bb.bulk_summary(pool, uid)
        except Exception:
            log.exception("accounts_business_bot_summary uid=%s", uid)
            return _err("Не удалось посчитать аккаунты", 503)
        summary.pop("ids", None)
        return _json_resp(summary)

    async def accounts_business_bot_connect_all(request: web.Request) -> web.Response:
        """«Подключить ко всем»: бот Infragram бизнес-ботом уже добавленных аккаунтов.

        Список считается здесь же, на сервере, тем же запросом, что и число на
        кнопке: подключённых, стоящих в очереди, без Premium и отключённых на
        самом аккаунте не трогаем. Одна операция в общей очереди; исполнитель
        останавливается после серии неожиданных ошибок (канарейка)."""
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        from services import account_business_bot as _bb
        try:
            summary = await _bb.bulk_summary(pool, uid)
        except Exception:
            log.exception("accounts_business_bot_connect_all uid=%s", uid)
            return _err("Не удалось посчитать аккаунты", 503)
        ids = summary["ids"]
        if not ids:
            return _err("Подключать нечего: на всех аккаунтах бот уже подключён или ждёт своей очереди", 409)
        op_id = await _bb.schedule(pool, uid, ids,
                                   label=f"Подключение бизнес-бота на {len(ids)} аккаунтах")
        if not op_id:
            return _err("Не удалось поставить подключение в очередь", 503)
        return _json_resp({"ok": True, "op_id": op_id, "count": len(ids)})

    async def account_twofa_known(request: web.Request) -> web.Response:
        """Записать известный владельцу пароль 2FA, не меняя его в Telegram.

        Аналог TeleRaptor «Изменение параметров аккаунтов → 2фа». Нужен, когда
        на аккаунте пароль есть, а у нас его нет (пришёл с паролем продавца,
        пароль сменили вне Infragram): без записи перелогин и запасной ключ
        невозможны. Пароль сверяется с Telegram по SRP до записи — неверный
        пароль в базе хуже пустого. Код Infragram обязателен: подмена записи
        пароля так же опасна, как его выгрузка. Неверные попытки считаются по
        журналу (переживают рестарт и вторую реплику) — Telegram сам режет
        частые неверные проверки, и ловить его флуд на аккаунте незачем.
        """
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            acc_id = int(request.match_info["acc_id"])
        except (KeyError, ValueError):
            return _err("Неверный идентификатор аккаунта", 400)
        try:
            body = await request.json()
        except Exception:
            body = {}
        password = body.get("password") if isinstance(body, dict) else None
        if not isinstance(password, str) or not password.strip():
            return _err("Укажите действующий пароль 2FA", 400)
        password = password.strip()
        if len(password) > _TWOFA_KNOWN_MAX_LEN:
            return _err("Слишком длинный пароль", 400)
        acc = await _safe_fetchrow(pool,
            "SELECT id, session_str, device_model, system_version, app_version, "
            "lang_code, system_lang_code, "
            "(SELECT proxy_url FROM user_proxies up WHERE up.id=tg_accounts.proxy_id AND up.is_active=TRUE) AS proxy_url "
            "FROM tg_accounts WHERE id=$1 AND owner_id=$2 AND is_active=TRUE", acc_id, uid)
        if not acc or not acc.get("session_str"):
            return _err("Аккаунт недоступен", 400)
        from services import owner_guard
        if not await owner_guard.has_pin(pool, uid):
            return _json_resp({"error": "Сначала настройте код Infragram в разделе «Мои входы»", "need_pin_setup": True}, status=403)
        denied = await require_owner_pin(request, pool, uid, mandatory=True)
        if denied is not None:
            return denied
        target = f"account:{acc_id}"
        try:
            wrong = await pool.fetchval(
                "SELECT count(*) FROM operation_audit WHERE owner_id=$1 AND action=$2 "
                "AND target=$3 AND result='wrong_password' "
                "AND occurred_at > now() - interval '1 hour'",
                uid, _TWOFA_KNOWN_ACTION, target)
        except Exception:
            log.exception("account_twofa_known: счётчик попыток uid=%d acc=%d", uid, acc_id)
            return _err("Не удалось проверить число попыток — повторите позже", 503)
        if int(wrong or 0) >= _TWOFA_KNOWN_MAX_WRONG:
            return _err("Три неверных пароля за час — следующая попытка через час, "
                        "чтобы Telegram не ограничил проверку пароля", 429)
        from database import db as _db
        from services import profile_setter_engine as pse
        try:
            res = await asyncio.wait_for(
                pse.verify_2fa_password(acc["session_str"], {**dict(acc), "_low_risk": True}, password),
                timeout=45)
        except asyncio.TimeoutError:
            return _err("Аккаунт не ответил за 45с — проверьте прокси/сессию", 400)
        if not res.get("ok"):
            return _err(res.get("error") or "Не удалось сверить пароль", 400)
        if not res.get("has_password"):
            return _err("На аккаунте нет пароля 2FA — поставьте его через «2FA пароль»", 409)
        if not res.get("valid"):
            await _db.record_manual_action(
                pool, uid, _TWOFA_KNOWN_ACTION, target=target, result="wrong_password")
            left = max(0, _TWOFA_KNOWN_MAX_WRONG - int(wrong or 0) - 1)
            return _err(f"Telegram не принял этот пароль. Осталось попыток в этот час: {left}", 400)
        if not await _db.remember_account_twofa(pool, uid, acc_id, password):
            return _err("Пароль верный, но не сохранился — повторите", 503)
        try:
            await pool.execute(
                "UPDATE tg_accounts SET twofa_on=TRUE, twofa_mismatch_at=NULL "
                "WHERE id=$1 AND owner_id=$2", acc_id, uid)
        except Exception:
            # Пароль уже записан — главное сделано; флаги поправит следующий обход.
            log.exception("account_twofa_known: флаги 2FA uid=%d acc=%d", uid, acc_id)
        await _db.record_manual_action(pool, uid, _TWOFA_KNOWN_ACTION, target=target)
        response = _json_resp({"ok": True, "saved": True})
        response.headers["Cache-Control"] = "no-store, private"
        return response

    _SESS_COLS = (
        "SELECT id, session_str, device_model, system_version, app_version, "
        "lang_code, system_lang_code, trusted_session_hashes, "
        "(SELECT proxy_url FROM user_proxies up WHERE up.id=tg_accounts.proxy_id AND up.is_active=TRUE) AS proxy_url "
        "FROM tg_accounts WHERE id=$1 AND owner_id=$2 AND is_active=TRUE")

    async def account_sessions(request: web.Request) -> web.Response:
        """Живой список сеансов аккаунта (устройства) — для карточки.

        Берётся прямым запросом к Telegram, поэтому показывает правду, а не
        денормализованный счётчик. Каждый сеанс помечен, свой он («это я») или
        нет, и можно ли его сейчас закрыть (Telegram не даёт из сеанса моложе
        суток)."""
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            acc_id = int(request.match_info["acc_id"])
        except (KeyError, ValueError):
            return _err("Неверный идентификатор аккаунта", 400)
        acc = await _safe_fetchrow(pool, _SESS_COLS, acc_id, uid)
        if not acc or not acc.get("session_str"):
            return _err("Аккаунт недоступен", 400)
        try:
            from services import profile_setter_engine as pse
            from services import session_watch as _sw
            res = await asyncio.wait_for(
                pse.list_sessions(acc["session_str"], {**dict(acc), "_low_risk": True}), timeout=30)
            if not isinstance(res, dict):
                return _err("Список сеансов не подтверждён", 503)
            if res.get("ok") is not True:
                return _err(res.get("error") or "Не удалось получить список сеансов", 400)
            rows, own_created = res.get("sessions"), res.get("own_created")
            if not isinstance(rows, list) or type(own_created) is not int or own_created <= 0:
                return _err("Список сеансов не подтверждён", 503)
            trusted = {int(h) for h in (acc.get("trusted_session_hashes") or ()) if h is not None}
            old_enough = _sw.session_old_enough(own_created)
            out, seen = [], set()
            for s in rows:
                h = s.get("hash") if isinstance(s, dict) else None
                if (type(h) is not int or not -(1 << 63) <= h < (1 << 63) or not h
                        or h in seen or type(s.get("official")) is not bool):
                    return _err("Список сеансов не подтверждён", 503)
                seen.add(h)
                # Отпечаток сеанса — int64, а JSON-число в браузере — double:
                # всё, что больше 2^53, приходит в экран округлённым. Экран
                # отправлял назад ДРУГОЙ отпечаток, «это я» ложилось на сеанс,
                # которого нет, и после перезагрузки списка ничего не менялось;
                # «завершить» так же промахивалось. Отдаём строкой.
                out.append({**s, "hash": str(h), "trusted": h in trusted})
            return _json_resp({"ok": True, "sessions": out,
                               "own_created": own_created,
                               # Можно ли сейчас закрывать чужие сеансы (сутки прошли).
                               "can_close": old_enough})
        except asyncio.TimeoutError:
            return _err("Аккаунт не ответил за 30с — проверьте прокси/сессию", 400)
        except Exception:
            log.warning("account_sessions: unavailable")
            return _err("Ошибка получения сеансов", 400)

    async def account_session_close(request: web.Request) -> web.Response:
        """Завершить ОДИН чужой сеанс по его отпечатку."""
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            acc_id = int(request.match_info["acc_id"])
            body = await request.json()
            h = int(body.get("hash"))
        except Exception:
            return _err("Неверный запрос", 400)
        if not h:
            return _err("Не указан сеанс", 400)
        acc = await _safe_fetchrow(pool, _SESS_COLS, acc_id, uid)
        if not acc or not acc.get("session_str"):
            return _err("Аккаунт недоступен", 400)
        try:
            from services import profile_setter_engine as pse
            from services import session_watch as _sw
            res = await asyncio.wait_for(
                pse.close_one_session(acc["session_str"], {**dict(acc), "_low_risk": True}, h),
                timeout=30)
            if not res.get("ok"):
                return _err(res.get("error") or "Не удалось закрыть сеанс", 400)
            await _sw.drop_one(pool, uid, acc_id, h)
            return _json_resp({"ok": True})
        except asyncio.TimeoutError:
            return _err("Аккаунт не ответил за 30с — проверьте прокси/сессию", 400)
        except Exception:
            log.exception("account_session_close uid=%d acc=%d", uid, acc_id)
            return _err("Ошибка закрытия сеанса", 400)

    async def account_session_trust(request: web.Request) -> web.Response:
        """Пометить сеанс своим / снять пометку. Своё не считается чужим и не
        закрывается автозащитой."""
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            acc_id = int(request.match_info["acc_id"])
            body = await request.json()
            h = int(body.get("hash"))
        except Exception:
            return _err("Неверный запрос", 400)
        if not h:
            return _err("Не указан сеанс", 400)
        on = bool(body.get("trust", True))
        owns = await _safe_count(pool,
            "SELECT COUNT(*) FROM tg_accounts WHERE id=$1 AND owner_id=$2", acc_id, uid)
        if not owns:
            return _err("Аккаунт не найден", 404)
        from services import session_watch as _sw
        await _sw.set_trust(pool, uid, acc_id, h, on)
        return _json_resp({"ok": True, "trusted": on})

    async def account_security_action(request: web.Request) -> web.Response:
        """Защитное действие по аккаунту: отменить сброс пароля 2FA, поставить
        пароль 2FA, закрыть чужие сеансы (кроме «это я» и запасного ключа).
        Те же действия, что кнопки под тревогой в боте."""
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            acc_id = int(request.match_info["acc_id"])
        except (KeyError, ValueError):
            return _err("Неверный идентификатор аккаунта", 400)
        action = request.match_info.get("action", "")
        from services import account_alarm as _alarm
        fn = {"decline_reset": _alarm.decline_reset_now,
              "set_twofa": _alarm.set_twofa_now,
              "close_foreign": _alarm.close_foreign_now}.get(action)
        if fn is None:
            return _err("Неизвестное действие", 400)
        try:
            res = await asyncio.wait_for(fn(pool, uid, acc_id), timeout=60)
        except asyncio.TimeoutError:
            return _err("Аккаунт не ответил за минуту — проверьте прокси/сессию", 400)
        if not res.get("ok"):
            return _err(res.get("error") or "Не получилось", 400)
        return _json_resp({k: v for k, v in res.items() if k != "error"})

    async def account_public_channel_capacity(request: web.Request) -> web.Response:
        from services.account_manager import probe_public_channel_capacity
        from services.network_builder import project_pilot_enabled
        from services.op_worker import release_accounts, try_claim_account
        from services.security import validate_integer

        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        if not project_pilot_enabled(uid):
            return _err("Недоступно", 403)
        acc_id = validate_integer(request.match_info["acc_id"], min_val=1)
        if acc_id is None:
            return _err("Неверный идентификатор аккаунта", 400)
        acc = await _console_account(uid, acc_id)
        if not acc:
            return _err("Аккаунт не найден или отключён", 404)
        if not await try_claim_account(acc_id):
            return _json_resp({"ok": True, "status": "unknown", "reason": "busy"})
        try:
            result = await asyncio.wait_for(
                probe_public_channel_capacity(acc.get("session_str"), dict(acc)), timeout=45)
        except TimeoutError:
            result = {"status": "unknown", "reason": "telegram_unavailable"}
        finally:
            await release_accounts([acc_id])
        return _json_resp({
            "ok": True, "status": result["status"], "reason": result.get("reason"),
            "retry_after": result.get("retry_after"),
            "checked_at": datetime.now(timezone.utc).isoformat(),
        })

    async def accounts_export_xlsx(request: web.Request) -> web.Response:
        """Список аккаунтов владельца в Excel: русские колонки, без секретов.

        Телефоны всего флота — данные, ради которых крадут доступ, поэтому
        выгрузка идёт через код Infragram (если он настроен) и сигналит
        владельцу, как прочие опасные действия (owner_guard.DANGEROUS)."""
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        gate = await require_owner_pin(request, pool, uid)
        if gate is not None:
            return gate
        from services import account_export_xlsx as _ax
        try:
            rows = await _ax.export_rows(pool, uid)
            data = await asyncio.to_thread(_ax.build_workbook, rows)
        except Exception:
            log.exception("accounts_export_xlsx uid=%s", uid)
            return _err("Не удалось собрать файл — попробуйте позже", 500)
        alert_owner_drain(pool, uid, "accounts_export", f"{len(rows)} акк., Excel")
        return web.Response(
            body=data,
            content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            headers={"Content-Disposition": 'attachment; filename="accounts.xlsx"',
                     "Cache-Control": "no-store"})

    async def account_toggle(request: web.Request) -> web.Response:
        """Вкл/выкл аккаунта (is_active)."""
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            acc_id = int(request.match_info["acc_id"])
        except (KeyError, ValueError):
            return _err("Неверный идентификатор аккаунта", 400)
        try:
            row = await pool.fetchrow(
                "SELECT is_active FROM tg_accounts WHERE id=$1 AND owner_id=$2", acc_id, uid)
            if not row:
                return _err("Аккаунт не найден", 404)
            new_state = not bool(row["is_active"])
            await pool.execute(
                # Ручное переключение снимает метку паузы щита: иначе щит по
                # истечении срока включил бы аккаунт, выключенный владельцем.
                "UPDATE tg_accounts SET is_active=$1, shield_paused_until=NULL "
                "WHERE id=$2 AND owner_id=$3",
                new_state, acc_id, uid)
            # Отвечаем тем, что ЛЕЖИТ В БАЗЕ, а не тем, что собирались
            # записать: если строки уже нет (аккаунт удалили в соседней
            # вкладке), экран нарисовал бы переключатель, которого никто не
            # сохранял.
            saved = await pool.fetchrow(
                "SELECT is_active FROM tg_accounts WHERE id=$1 AND owner_id=$2",
                acc_id, uid)
            if saved is None:
                return _err("Аккаунт не найден — возможно, он удалён", 404)
            return _json_resp({"ok": True, "is_active": bool(saved["is_active"])})
        except Exception as exc:
            log.exception("account_toggle uid=%d acc=%d", uid, acc_id)
            return _owner_reason.response(exc)

    async def account_delete_preview(request: web.Request) -> web.Response:
        """Что потеряется при удалении аккаунта. Ничего не меняет.

        Подтверждение без последствий — не подтверждение: владелец соглашался
        «удалить аккаунт», а останавливались перехваты, менеджеры и прогрев, и
        узнать об этом было неоткуда.
        """
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            acc_id = int(request.match_info["acc_id"])
        except (KeyError, ValueError):
            return _err("Неверный идентификатор аккаунта", 400)
        own = await _safe_fetchval(pool,
            "SELECT phone FROM tg_accounts WHERE id=$1 AND owner_id=$2", acc_id, uid)
        if own is None:
            return _err("Аккаунт не найден", 404)
        from services import account_teardown as _td
        out = await _td.preview(pool, uid, acc_id)
        return _json_resp({"ok": True, **out})

    async def account_delete(request: web.Request) -> web.Response:
        """Удалить аккаунт."""
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            acc_id = int(request.match_info["acc_id"])
        except (KeyError, ValueError):
            return _err("Неверный идентификатор аккаунта", 400)
        # Опасное действие: код Infragram (если стоит) + сигнал владельцу.
        gate = await require_owner_pin(request, pool, uid)
        if gate is not None:
            return gate
        try:
            from services import account_teardown as _td
            phone = await _safe_fetchval(pool,
                "SELECT phone FROM tg_accounts WHERE id=$1 AND owner_id=$2", acc_id, uid)
            # Уборка и удаление — одной транзакцией. Иначе при обрыве между
            # ними остались бы «активные» перехваты и менеджеры, указывающие
            # на аккаунт, которого уже нет: зелёный статус без работы.
            async with pool.acquire() as conn, conn.transaction():
                res = await conn.execute(
                    "DELETE FROM tg_accounts WHERE id=$1 AND owner_id=$2", acc_id, uid)
                if str(res).endswith(" 0"):
                    return _err("Аккаунт не найден", 404)
                stopped = await _td.teardown(conn, uid, acc_id)
            from database.db import record_manual_action

            await record_manual_action(
                pool, uid, "account_delete", target=str(acc_id))
            alert_owner_drain(pool, uid, "account_delete", phone or f"#{acc_id}")
            # Отчёт по действию: что именно остановилось вместе с аккаунтом.
            return _json_resp({"ok": True, "stopped": stopped,
                               "lines": _td.lines(stopped)})
        except Exception as exc:
            log.exception("account_delete uid=%d acc=%d", uid, acc_id)
            return _owner_reason.response(exc)

    async def _export_tdata(request: web.Request, uid: int,
                            acc_id: int) -> web.Response | dict:
        """Сессия аккаунта → папка tdata Telegram Desktop (ZIP).

        Это тот же полный вход в аккаунт, что и строка сессии, поэтому и дверь
        та же: обязательный код Infragram, журнал КАЖДОЙ попытки (без записи в
        журнал архив не отдаём) и сигнал владельцу. Архив уходит документом в
        чат владельца с ботом — в мобильном Telegram скачивание из мини-аппа
        ненадёжно; если бот отправить не смог, архив отдаётся в ответе.

        Один ключ с двух адресов Telegram считает угоном и отзывает навсегда
        (AUTH_KEY_DUPLICATED), поэтому по умолчанию аккаунт ставится на паузу
        в Infragram до того, как архив попадёт к владельцу.
        """
        import base64 as _b64

        from database.db import record_manual_action
        from services import owner_guard
        from services.tdata_writer import account_from_string_session, tdata_zip

        try:
            body = await request.json()
        except Exception:
            body = {}
        pause = bool((body or {}).get("pause", True))
        passcode = str((body or {}).get("passcode") or "")
        if len(passcode) > 64:
            return _err("Локальный пароль tdata — не длиннее 64 символов", 400)

        async def _audit(result: str, error_msg: str | None = None,
                         *, required: bool = False) -> None:
            await record_manual_action(
                pool, uid, "tdata_export", target=str(acc_id),
                result=result, error_msg=error_msg, require_audit=required)

        if not await owner_guard.has_pin(pool, uid):
            await _audit("denied", "код Infragram не настроен")
            return _json_resp({
                "error": "Выгрузка tdata доступна только с кодом Infragram. "
                         "Настройте код в разделе «Мои входы» и повторите.",
                "need_pin_setup": True}, status=403)
        gate = await require_owner_pin(request, pool, uid, mandatory=True)
        if gate is not None:
            await _audit("denied", "код Infragram не подтверждён")
            return gate
        from database import db as _db
        row = await _safe_fetchrow(pool,
            _db.telethon_accounts_query("a.id=$1 AND a.owner_id=$2",
                                        "a.tg_user_id"), acc_id, uid)
        if not row or not row["session_str"]:
            return _err("Сессия недоступна", 404)
        if not row["tg_user_id"]:
            return _err("У аккаунта ещё не известен id в Telegram — запустите "
                        "проверку аккаунта и повторите", 409)
        from services.token_vault import _MARKER, decrypt_token
        sess = decrypt_token(row["session_str"])
        if not sess or sess.startswith(_MARKER):
            await _audit("error", "сессия не расшифровалась")
            return _err("Сессия недоступна: не удалось расшифровать", 409)
        try:
            archive = tdata_zip(
                [account_from_string_session(sess, int(row["tg_user_id"]))], passcode)
        except ValueError as exc:
            await _audit("error", str(exc)[:200])
            return _err(str(exc), 409)
        try:
            await _audit("success", required=True)
        except Exception:
            log.exception("tdata_export audit uid=%d acc=%d", uid, acc_id)
            return _err("Выгрузка отклонена: не удалось записать её в журнал. "
                        "Попробуйте позже.", 503)
        paused = False
        if pause:
            try:
                await pool.execute(
                    "UPDATE tg_accounts SET is_active=FALSE WHERE id=$1 AND owner_id=$2",
                    acc_id, uid)
                paused = True
            except Exception:
                log.warning("tdata_export: пауза не поставлена acc=%d", acc_id,
                            exc_info=True)
        log.warning("tdata_export: владелец %d выгрузил tdata аккаунта %d", uid, acc_id)
        phone = row.get("phone") or f"#{acc_id}"
        alert_owner_drain(pool, uid, "export_session", phone)
        digits = "".join(ch for ch in str(phone) if ch.isdigit()) or str(acc_id)
        filename = f"tdata_{digits}.zip"
        sent = await _send_owner_document(
            uid, archive, filename,
            "🗂 tdata аккаунта " + str(phone) + ". Распакуйте рядом с Telegram "
            "Desktop (папка tdata). " + ("Аккаунт поставлен на паузу в Infragram — "
            "не включайте его, пока он открыт в Telegram Desktop." if paused else
            "Не держите аккаунт включённым в Infragram, пока он открыт в Telegram "
            "Desktop: один ключ с двух адресов Telegram отзывает."))
        # Тело ответа собирает account_action литералом: поля ответа видны
        # проверкам «экран читает только то, что сервер отдаёт».
        return {"sent": sent, "paused": paused, "filename": filename,
                "zip_b64": None if sent else _b64.b64encode(archive).decode()}

    async def _send_owner_document(uid: int, data: bytes, filename: str,
                                   caption: str) -> bool:
        """Документ владельцу в чат с ботом. False — не удалось (нет токена,
        владелец не запускал бота, сеть)."""
        try:
            from aiogram import Bot
            from aiogram.types import BufferedInputFile
            from services import mini_app_api as _mapi
            token = _mapi._bot_token()
            if not token:
                return False
            bot = Bot(token)
            try:
                await bot.send_document(
                    uid, BufferedInputFile(data, filename=filename),
                    caption=caption[:1000], request_timeout=60)
            finally:
                await bot.session.close()
            return True
        except Exception:
            log.warning("tdata_export: документ не отправлен uid=%d", uid, exc_info=True)
            return False

    async def account_action(request: web.Request) -> web.Response:
        """Операция от имени одного аккаунта: scan | leave_all.
        Маппится на существующие op_type (scan_owned_resources / leave_all_chats)."""
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            acc_id = int(request.match_info["acc_id"])
            act = request.match_info["act"]
        except (KeyError, ValueError):
            return _err("Неверный запрос", 400)
        owns = await _safe_count(pool,
            "SELECT COUNT(*) FROM tg_accounts WHERE id=$1 AND owner_id=$2", acc_id, uid)
        if not owns:
            return _err("Аккаунт не найден", 404)
        if act == "scan":
            op_type, params, label = "scan_owned_resources", {"account_ids": [acc_id]}, "Скан ресурсов аккаунта"
        elif act == "leave_all":
            op_type, params, label = "leave_all_chats", {"account_id": acc_id}, "Выход из всех чатов"
        elif act == "read_all":
            op_type, params, label = "read_all_dialogs", {"account_id": acc_id}, "Прочитать все диалоги"
        elif act == "delete_pm":
            op_type, params, label = "delete_private_dialogs", {"account_id": acc_id}, "Удаление личных диалогов"
        elif act == "reset_cooldown":
            # СИНХРОННО (раньше был фантомный op reset_cooldown без исполнителя →
            # кнопка ничего не делала). Чистим durable-кулдаун И снимаем карантин
            # риск-пульса: раньше сбрасывался только cooldown_until, а карантин по
            # restriction_events держал аккаунт вне операций — владелец видел
            # «кулдаун не сбрасывается». risk_cleared_at=NOW() говорит
            # is_account_quarantined считать только НОВЫЕ ограничения (история
            # событий цела; свежее ограничение снова уведёт в карантин).
            #
            # Полный сброс — пять шагов (кулдаун в БД и в памяти flood_engine,
            # отметка риска, транзиентный acc_status, запрет suitability), и он
            # ОДИН на все кнопки: services/account_reset.py. Раньше эта кнопка,
            # кнопка бота и массовый сброс были написаны порознь и пропускали
            # разные шаги — результат зависел от того, откуда владелец нажал.
            try:
                from services.account_reset import reset_account
                await reset_account(pool, acc_id, uid)
                return _json_resp({"ok": True, "message": "⚡ Кулдаун и риск-карантин сброшены"})
            except Exception as exc:
                log.exception("reset_cooldown uid=%d acc=%d", uid, acc_id)
                return _owner_reason.response(exc)
        elif act == "export_session":
            # Готовая строка сессии = полный вход в чужой Telegram-аккаунт.
            # Поэтому дверь одна (в боте экспорта больше нет) и закрыта
            # трижды: обязательный код Infragram (без настроенного кода — отказ),
            # запись в журнал КАЖДОЙ попытки, включая отказы, и сигнал владельцу.
            # Журнал обязателен: не смогли записать — сессию не отдаём.
            from database.db import record_manual_action
            from services import owner_guard

            async def _audit(result: str, error_msg: str | None = None,
                             *, required: bool = False) -> None:
                await record_manual_action(
                    pool, uid, "session_export", target=str(acc_id),
                    result=result, error_msg=error_msg, require_audit=required)

            if not await owner_guard.has_pin(pool, uid):
                await _audit("denied", "код Infragram не настроен")
                return _json_resp({
                    "error": "Экспорт сессии доступен только с кодом Infragram. "
                             "Настройте код в разделе «Мои входы» и повторите.",
                    "need_pin_setup": True}, status=403)
            gate = await require_owner_pin(request, pool, uid, mandatory=True)
            if gate is not None:
                await _audit("denied", "код Infragram не подтверждён")
                return gate
            row = await _safe_fetchrow(pool,
                "SELECT session_str, phone FROM tg_accounts WHERE id=$1 AND owner_id=$2",
                acc_id, uid)
            if not row or not row["session_str"]:
                return _err("Сессия недоступна", 404)
            from services.token_vault import _MARKER, decrypt_token
            sess = decrypt_token(row["session_str"])
            if not sess or sess.startswith(_MARKER):
                # Не расшифровалось — отдавать шифротекст под видом сессии
                # бессмысленно и вводит в заблуждение.
                await _audit("error", "сессия не расшифровалась")
                return _err("Сессия недоступна: не удалось расшифровать", 409)
            try:
                await _audit("success", required=True)
            except Exception:
                log.exception("session_export audit uid=%d acc=%d", uid, acc_id)
                return _err("Экспорт отклонён: не удалось записать его в журнал. "
                            "Попробуйте позже.", 503)
            log.warning("session_export: владелец %d выгрузил сессию аккаунта %d",
                        uid, acc_id)
            alert_owner_drain(pool, uid, "export_session", row.get("phone") or f"#{acc_id}")
            return _json_resp({"ok": True, "session": sess})
        elif act == "export_tdata":
            res = await _export_tdata(request, uid, acc_id)
            if isinstance(res, web.Response):
                return res
            return _json_resp({"ok": True, "sent": res["sent"], "paused": res["paused"],
                               "filename": res["filename"], "zip_b64": res["zip_b64"]})
        elif act == "reauth":
            # Переавторизация требует ОДНОРАЗОВЫЙ КОД из Telegram (вводится вручную) —
            # фоновой операцией невозможно. Раньше ставился фантомный op reauth_account
            # (нет исполнителя) → «запущена», но ничего не происходило. Честно ведём в
            # бота, где flow релога реально работает (шлёт код → приём кода → вход).
            return _json_resp({"ok": True, "message": (
                "🔑 Переавторизация требует код из Telegram (вводится вручную), поэтому "
                "выполняется в боте: Аккаунты → 🔄 Переавторизатор → выберите этот аккаунт "
                "→ Релог. После входа аккаунт снова станет активным.")})
        else:
            return _err("Неизвестное действие", 400)
        try:
            op_id = await _obus.submit(
                pool, uid, op_type, params, total_items=1, label=label)
            return _json_resp({"ok": True, "op_id": op_id})
        except PermissionError as exc:
            # Отказ по тарифу (operation_bus.PlanRequiredError) или предохранитель
            # Ban Weather (ImmunityBlockedError) — это НЕ сбой: честный 403 с
            # причиной вместо сырого 500 с внутренним текстом.
            return _err(str(exc) or "Требуется подписка", 403)
        except Exception as exc:
            log.exception("account_action uid=%d acc=%d act=%s", uid, acc_id, act)
            return _owner_reason.response(exc)

    async def account_post_story(request: web.Request) -> web.Response:
        """Story Manager: опубликовать историю на СВОЙ аккаунт из media_url.
        body: {media_url, caption?, period_hours?}. Инлайн, немедленный итог."""
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            acc_id = int(request.match_info["acc_id"])
            body = await request.json()
        except Exception:
            return _err("Неверный запрос", 400)
        media_url = (body.get("media_url") or "").strip()
        if not media_url:
            return _err("Укажите ссылку на медиа (фото/видео)", 400)
        caption = (body.get("caption") or "").strip()
        period_hours = body.get("period_hours", 24)
        acc = await _safe_fetchrow(pool,
            "SELECT id, session_str, device_model, system_version, app_version, "
            "lang_code, system_lang_code, "
            "(SELECT proxy_url FROM user_proxies up WHERE up.id=tg_accounts.proxy_id AND up.is_active=TRUE) AS proxy_url "
            "FROM tg_accounts WHERE id=$1 AND owner_id=$2 AND is_active=TRUE", acc_id, uid)
        if not acc or not acc.get("session_str"):
            return _err("Аккаунт недоступен", 400)
        try:
            from services import story_manager
            res = await asyncio.wait_for(
                story_manager.post_story(acc["session_str"], media_url, caption,
                                         period_hours, dict(acc), pool=pool),
                timeout=180)
        except asyncio.TimeoutError:
            return _err("Публикация не завершилась за 180с — проверьте прокси/сессию", 400)
        except Exception as exc:
            log.exception("account_post_story uid=%d acc=%d", uid, acc_id)
            return _err(_console_error_ru(exc), 400)
        if res.get("ok"):
            return _json_resp({"ok": True, "status": res.get("status"),
                               "label": f"✅ История опубликована ({res.get('period_hours', 24)}ч)"})
        return _err(res.get("error") or "Не удалось опубликовать историю", 400)

    def _parse_access_hash(raw) -> int | None:
        """access_hash из query/body/form → int|None. Позволяет резолвить
        собеседника (контакт) без общего чата; пустое/мусор → None (безопасно)."""
        if raw is None:
            return None
        s = str(raw).strip()
        if s and s.lstrip("-").isdigit():
            return int(s)
        return None

    async def _console_account(uid: int, acc_id: int):
        """Загрузить сессию+транспорт аккаунта для консоли, скоуп по владельцу.

        Транспорт берём КАНОНИЧЕСКИМ загрузчиком `db.get_account_for_telethon`.
        Свой SELECT здесь брал только session_str, отпечаток устройства и
        proxy_url, а `_make_client` выбирает выход по четырём полям: назначенный
        прокси, `cf_relay_url`, политика прокси владельца (`owner_id` →
        `proxy_policy`) и его IPv6-подсеть. Трёх последних в словаре не было,
        поэтому консоль уводила аккаунт ДРУГИМ выходом, чем массовые операции:
        владелец с политикой strict или со своей IPv6-подсетью получал одну
        сессию с двух адресов. Это AUTH_KEY_DUPLICATED — Telegram отзывает ключ
        навсегда, а снаружи это выглядит как «аккаунты сами отваливаются».

        Внешние данные (тексты, имена) — это ДАННЫЕ: экранирует их фронт, бэкенд
        отдаёт сырьё. session_str наружу не отдаём и не логируем.
        """
        # Отдельной строкой, потому что канонический загрузчик не фильтрует
        # is_active: выключенный аккаунт консоли не отдаём.
        alive = await _safe_fetchval(
            pool,
            "SELECT 1 FROM tg_accounts WHERE id=$1 AND owner_id=$2 AND is_active=TRUE",
            acc_id, uid)
        if not alive:
            return None
        from database import db as _db
        return await _db.get_account_for_telethon(pool, acc_id, uid)

    async def account_dialogs(request: web.Request) -> web.Response:
        """Список диалогов аккаунта (только чтение)."""
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            acc_id = int(request.match_info["acc_id"])
        except (KeyError, ValueError):
            return _err("Неверный идентификатор аккаунта", 400)
        acc = await _console_account(uid, acc_id)
        if not acc or not acc.get("session_str"):
            return _err("Аккаунт недоступен", 400)
        try:
            from services import account_console
            res = await asyncio.wait_for(
                account_console.list_dialogs(acc["session_str"], dict(acc), limit=50,
                                             pool=pool),
                timeout=60)
        except asyncio.TimeoutError:
            return _err("Аккаунт не ответил за 60с — проверьте прокси/сессию", 400)
        except Exception as exc:
            log.exception("account_dialogs uid=%d acc=%d", uid, acc_id)
            return _err(_console_error_ru(exc), 400)
        if not res.get("ok"):
            return _err(res.get("error") or "Не удалось получить диалоги", 400)
        return _json_resp({"ok": True, "dialogs": res.get("dialogs", [])})

    async def account_dialog_history(request: web.Request) -> web.Response:
        """История одного диалога аккаунта (только чтение)."""
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            acc_id = int(request.match_info["acc_id"])
        except (KeyError, ValueError):
            return _err("Неверный идентификатор аккаунта", 400)
        from services import account_console
        peer = account_console.parse_peer(request.match_info.get("peer", ""))
        if peer == "" or peer is None:
            return _err("Не указан собеседник", 400)
        access_hash = _parse_access_hash(request.query.get("access_hash"))
        acc = await _console_account(uid, acc_id)
        if not acc or not acc.get("session_str"):
            return _err("Аккаунт недоступен", 400)
        try:
            res = await asyncio.wait_for(
                account_console.get_history(acc["session_str"], dict(acc), peer,
                                            limit=50, access_hash=access_hash,
                                            pool=pool),
                timeout=60)
        except asyncio.TimeoutError:
            return _err("Аккаунт не ответил за 60с — проверьте прокси/сессию", 400)
        except Exception as exc:
            log.exception("account_dialog_history uid=%d acc=%d", uid, acc_id)
            return _err(_console_error_ru(exc), 400)
        if not res.get("ok"):
            return _err(res.get("error") or "Не удалось получить историю", 400)
        return _json_resp({"ok": True, "peer_name": res.get("peer_name"),
                           "messages": res.get("messages", [])})

    async def account_dialog_send(request: web.Request) -> web.Response:
        """Отправить текстовое сообщение в диалог (ручное действие 1:1)."""
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            acc_id = int(request.match_info["acc_id"])
            body = await request.json()
        except Exception:
            return _err("Неверный запрос", 400)
        from services import account_console
        peer = account_console.parse_peer(request.match_info.get("peer", ""))
        if peer == "" or peer is None:
            return _err("Не указан собеседник", 400)
        text = _text(body.get("text"))
        if not text:
            return _err("Введите текст сообщения", 400)
        access_hash = _parse_access_hash(body.get("access_hash"))
        acc = await _console_account(uid, acc_id)
        if not acc or not acc.get("session_str"):
            return _err("Аккаунт недоступен", 400)
        try:
            res = await asyncio.wait_for(
                account_console.send_text(acc["session_str"], dict(acc), peer, text,
                                          access_hash=access_hash, pool=pool),
                timeout=60)
        except asyncio.TimeoutError:
            return _err("Аккаунт не ответил за 60с — проверьте прокси/сессию", 400)
        except Exception as exc:
            log.exception("account_dialog_send uid=%d acc=%d", uid, acc_id)
            return _err(_console_error_ru(exc), 400)
        if not res.get("ok"):
            return _err(res.get("error") or "Не удалось отправить", 400)
        return _json_resp({"ok": True, "message_id": res.get("message_id")})

    async def account_dialog_send_file(request: web.Request) -> web.Response:
        """Отправить файл (фото/документ) в диалог (ручное действие 1:1).

        multipart: file (обязательно), caption?, access_hash?. Лимит 20 МБ —
        защита от OOM; читаем чанками.
        """
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            acc_id = int(request.match_info["acc_id"])
        except (KeyError, ValueError):
            return _err("Неверный идентификатор аккаунта", 400)
        from services import account_console
        peer = account_console.parse_peer(request.match_info.get("peer", ""))
        if peer == "" or peer is None:
            return _err("Не указан собеседник", 400)
        try:
            reader = await request.multipart()
        except Exception:
            return _err("Неверный запрос", 400)
        file_bytes = b""
        filename = "file"
        caption = ""
        access_hash = None
        _MAX = 20 * 1024 * 1024
        async for part in reader:
            if part.name == "file":
                filename = part.filename or "file"
                buf = bytearray()
                while True:
                    chunk = await part.read_chunk(65536)
                    if not chunk:
                        break
                    buf += chunk
                    if len(buf) > _MAX:
                        return _err("Файл слишком большой (макс 20 МБ)", 400)
                file_bytes = bytes(buf)
            elif part.name == "caption":
                caption = (await read_upload_text(part))[:1024]
            elif part.name == "access_hash":
                access_hash = _parse_access_hash((await read_upload_text(part)).strip())
        if not file_bytes:
            return _err("Файл не получен", 400)
        acc = await _console_account(uid, acc_id)
        if not acc or not acc.get("session_str"):
            return _err("Аккаунт недоступен", 400)
        try:
            res = await asyncio.wait_for(
                account_console.send_file(acc["session_str"], dict(acc), peer,
                                          file_bytes, filename, caption, access_hash,
                                          pool=pool),
                timeout=180)
        except asyncio.TimeoutError:
            return _err("Отправка файла не завершилась за 180с — проверьте прокси/сессию", 400)
        except Exception as exc:
            log.exception("account_dialog_send_file uid=%d acc=%d", uid, acc_id)
            return _err(_console_error_ru(exc), 400)
        if not res.get("ok"):
            return _err(res.get("error") or "Не удалось отправить файл", 400)
        return _json_resp({"ok": True, "message_id": res.get("message_id")})

    async def account_contacts(request: web.Request) -> web.Response:
        """Контакты аккаунта — адресная книга Telegram (только чтение)."""
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            acc_id = int(request.match_info["acc_id"])
        except (KeyError, ValueError):
            return _err("Неверный идентификатор аккаунта", 400)
        acc = await _console_account(uid, acc_id)
        if not acc or not acc.get("session_str"):
            return _err("Аккаунт недоступен", 400)
        try:
            from services import account_console
            res = await asyncio.wait_for(
                account_console.list_contacts(acc["session_str"], dict(acc), pool=pool),
                timeout=60)
        except asyncio.TimeoutError:
            return _err("Аккаунт не ответил за 60с — проверьте прокси/сессию", 400)
        except Exception as exc:
            log.exception("account_contacts uid=%d acc=%d", uid, acc_id)
            return _err(_console_error_ru(exc), 400)
        if not res.get("ok"):
            return _err(res.get("error") or "Не удалось получить контакты", 400)
        return _json_resp({"ok": True, "contacts": res.get("contacts", [])})

    async def account_channels(request: web.Request) -> web.Response:
        """Каналы/чаты, ПРИВЯЗАННЫЕ К ЭТОМУ аккаунту (managed_channels.acc_id).

        Именно это «ресурсы аккаунта»: только каналы, где acc_id = выбранный
        аккаунт, а не весь портфель владельца. Скоуп по owner_id И acc_id.
        """
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            acc_id = int(request.match_info["acc_id"])
        except (KeyError, ValueError):
            return _err("Неверный идентификатор аккаунта", 400)
        if not 0 < acc_id <= 2147483647:
            return _err("Неверный идентификатор аккаунта", 400)
        try:
            rows = await pool.fetch(
                """SELECT c.channel_id AS id, c.channel_id, c.channel_id::text AS channel_id_text,
                          c.username, c.title, c.type, c.member_count, c.total
                   FROM tg_accounts a
                   LEFT JOIN LATERAL (
                       SELECT channel_id, username, title, type,
                              COALESCE(members_count, 0) AS member_count,
                              COUNT(*) OVER () AS total
                       FROM managed_channels
                       WHERE owner_id=$1 AND acc_id=$2
                       ORDER BY member_count DESC, channel_id
                       LIMIT 500
                   ) c ON TRUE
                   WHERE a.owner_id=$1 AND a.id=$2
                   ORDER BY c.member_count DESC NULLS LAST, c.channel_id""",
                uid, acc_id, timeout=8,
            )
        except Exception as exc:
            log.warning("account_channels: storage read failed (%s)", type(exc).__name__)
            return _err("Не удалось прочитать каналы и чаты аккаунта. Повторите позже.", 503)
        if not rows:
            return _err("Аккаунт не найден", 404)
        total = int(rows[0]["total"] or 0)
        channels = [{key: value for key, value in row.items() if key != "total"}
                    for row in rows if row["channel_id"] is not None]
        return _json_resp({"channels": channels, "total": total,
                           "page": {"limit": 500, "shown": len(channels),
                                    "has_more": len(channels) < total}})

    async def account_bots(request: web.Request) -> web.Response:
        """Боты, СОЗДАННЫЕ через этот аккаунт (managed_bots.acc_id).

        Боты не привязаны к аккаунту в общем случае (добавляются по токену
        владельцем), но созданные в Bot Factory через конкретный аккаунт несут
        acc_id — их и показываем. Скоуп по added_by (владелец) И acc_id.
        """
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            acc_id = int(request.match_info["acc_id"])
        except (KeyError, ValueError):
            return _err("Неверный идентификатор аккаунта", 400)
        if not 0 < acc_id <= 2_147_483_647:
            return _err("Неверный идентификатор аккаунта", 400)
        try:
            # Keep the exact bot identity and count from the same snapshot.
            rows = await pool.fetch(
                "SELECT b.bot_id, b.bot_id_text, b.username, b.first_name, b.is_active, b.total_count "
                "FROM tg_accounts a LEFT JOIN LATERAL ("
                "  SELECT bot_id, bot_id::text AS bot_id_text, username, first_name, is_active, "
                "         added_at, COUNT(*) OVER() AS total_count "
                "  FROM managed_bots WHERE added_by=$1 AND acc_id=$2 AND deleted_at IS NULL "
                "    AND acc_id=a.id ORDER BY added_at DESC, bot_id LIMIT 500"
                ") b ON TRUE WHERE a.id=$2 AND a.owner_id=$1 "
                "ORDER BY b.added_at DESC, b.bot_id",
                uid, acc_id,
            )
        except Exception as exc:
            log.warning("account_bots: не удалось прочитать список (%s)", type(exc).__name__)
            return _err("Список ботов недоступен. Попробуйте ещё раз.", 503)
        if not rows:
            return _err("Аккаунт недоступен. Откройте его из своего списка.", 404)
        # The left join emits a NULL bot row for a verified empty account.
        total = rows[0]["total_count"] or 0
        bots = [{k: row[k] for k in ("bot_id", "bot_id_text", "username", "first_name", "is_active")}
                for row in rows if row["bot_id"] is not None]
        return _json_resp({"account_id": acc_id, "bots": bots, "total": total,
                           "page": {"limit": 500, "shown": len(bots),
                                    "has_more": len(bots) < total}})

    async def account_spamblock_appeal(request: web.Request) -> web.Response:
        """Снятие спамблока: запрос в @SpamBot с проходом по кнопкам аппеляции.
        Инлайн, немедленный результат (реабилитация своего аккаунта)."""
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            acc_id = int(request.match_info["acc_id"])
        except (KeyError, ValueError):
            return _err("Неверный идентификатор аккаунта", 400)
        acc = await _safe_fetchrow(pool,
            "SELECT id, session_str, device_model, system_version, app_version, "
            "lang_code, system_lang_code, "
            "(SELECT proxy_url FROM user_proxies up WHERE up.id=tg_accounts.proxy_id AND up.is_active=TRUE) AS proxy_url "
            "FROM tg_accounts WHERE id=$1 AND owner_id=$2 AND is_active=TRUE", acc_id, uid)
        if not acc or not acc.get("session_str"):
            return _err("Аккаунт недоступен", 400)
        # Аппеляция — шаг реабилитации, а не действие мимо неё: счётчик
        # аппеляций, фаза и статус аккаунта (снят → 'active', подтверждён →
        # 'spamblock') ведутся там же, где у автоматики. Раньше ручная
        # аппеляция их не трогала, и автоматика через минуты писала @SpamBot
        # повторно; а снятый блок записывался несуществующим статусом 'ok'.
        from services import account_rehab

        res = await account_rehab.run_manual_appeal(pool, uid, acc_id, dict(acc))
        if res.get("status") == "timeout":
            return _err("Аккаунт не ответил за 60с — проверьте прокси/сессию", 400)
        if res.get("status") == "error" and not res.get("reply"):
            # Сырой текст исключения уходил на экран — теперь он в логе.
            return _err("Не удалось связаться с @SpamBot — проверьте прокси и сессию "
                        "аккаунта и повторите", 400)
        labels = {"free": "✅ Спамблок снят — аккаунт активен",
                  "appeal_sent": "📨 Аппеляция отправлена — ждите решения",
                  "still_blocked": "🔴 Спамблок активен, кнопки аппеляции нет",
                  "error": "⚠️ Ошибка обращения к @SpamBot",
                  "no_session": "⚠️ Сессия недоступна",
                  # Заморозку автоматика не обжалует: дальше анкета с капчей
                  # «подтвердите, что вы человек», её проходит сам владелец.
                  "frozen": ("🧊 Аккаунт заморожен Telegram — апелляцию подайте "
                             "сами в @SpamBot с этого аккаунта, иначе Telegram "
                             "удалит его после даты из сообщения"),
                  "banned": "❌ Аккаунт заблокирован Telegram — апелляция не поможет"}
        if not res.get("ok") and res.get("status") not in (
                "still_blocked", "appeal_sent", "free", "frozen", "banned"):
            # Ответ @SpamBot в текст ошибки не подмешиваем: это внешний текст
            # (данные, не сообщение продукта), он и так есть в поле reply успеха.
            return _err(labels.get(res.get("status"), "Не выполнено"), 400)
        return _json_resp({"ok": True, "status": res.get("status"),
                           "label": labels.get(res.get("status"), res.get("status")),
                           "reply": res.get("reply"), "steps": res.get("steps", 0)})

    async def account_set_proxy(request: web.Request) -> web.Response:
        """Назначить/снять прокси у аккаунта. body: {proxy_id: int|null}."""
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            acc_id = int(request.match_info["acc_id"])
            body = await request.json()
        except Exception:
            return _err("Неверный запрос", 400)
        owns = await _safe_count(pool,
            "SELECT COUNT(*) FROM tg_accounts WHERE id=$1 AND owner_id=$2", acc_id, uid)
        if not owns:
            return _err("Аккаунт не найден", 404)
        raw = body.get("proxy_id")
        proxy_id = None
        if raw not in (None, "", 0, "0"):
            try:
                proxy_id = int(raw)
            except (TypeError, ValueError):
                return _err("Неверный идентификатор прокси", 400)
            owns_proxy = await _safe_count(pool,
                "SELECT COUNT(*) FROM user_proxies WHERE id=$1 AND owner_id=$2", proxy_id, uid)
            if not owns_proxy:
                return _err("Прокси не найден", 404)
        try:
            saved = await pool.fetchrow(
                "UPDATE tg_accounts SET proxy_id=$1 WHERE id=$2 AND owner_id=$3 RETURNING proxy_id",
                proxy_id, acc_id, uid)
            if saved is None:
                return _err("Аккаунт не найден", 404)
            return _json_resp({"ok": True, "proxy_id": saved["proxy_id"]})
        except Exception as exc:
            log.exception("account_set_proxy uid=%d acc=%d", uid, acc_id)
            return _owner_reason.response(exc)

    async def _account_command(request: web.Request, name: str) -> web.Response:
        """Ручка-транспорт: разбор запроса → команда шины → прежняя форма ответа.

        Проверка владельца, разбор полей и запись живут в
        `core/domain/accounts/commands.py`; номер запроса (`request_id`), если
        экран его прислал, делает повтор безопасным.
        """
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            acc_id = int(request.match_info["acc_id"])
            body = await request.json()
        except Exception:
            return _err("Неверный запрос", 400)
        if not isinstance(body, dict):
            return _err("Неверный запрос", 400)
        ctx = CommandContext(owner_id=uid, actor_id=uid, source="miniapp", db=pool)
        receipt = await bus_for(pool).dispatch(name, {**body, "acc_id": acc_id}, ctx)
        code = http_status(receipt)
        if code == 500:
            log.error("%s uid=%d acc=%d: %s", name, uid, acc_id, receipt.message)
            # `receipt.message` — для журнала: это текст исполнителя, и он
            # бывает английским. Владельцу — по-русски и про его аккаунт.
            return _err("Действие над аккаунтом не выполнено.", 500)
        if not receipt.ok:
            return _err(receipt.message, code)
        return _json_resp(receipt.legacy_response())

    async def account_set_note(request: web.Request) -> web.Response:
        """Заметка к аккаунту (account_notes)."""
        return await _account_command(request, account_commands.SET_NOTE)

    async def account_set_meta(request: web.Request) -> web.Response:
        """Привязка аккаунта к кластеру и/или переименование метки (first_name)."""
        return await _account_command(request, account_commands.SET_META)

    async def account_check_one(request: web.Request) -> web.Response:
        """Проверить один аккаунт (с реактивацией если рабочий)."""
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            acc_id = int(request.match_info["acc_id"])
        except (KeyError, ValueError):
            return _err("Неверный идентификатор аккаунта", 400)
        owns = await _safe_count(pool,
            "SELECT COUNT(*) FROM tg_accounts WHERE id=$1 AND owner_id=$2", acc_id, uid)
        if not owns:
            return _err("Аккаунт не найден", 404)
        try:
            op_id = await _obus.submit(
                pool, uid, "check_accounts_health",
                {"account_ids": [acc_id], "check_spambot": True},
                total_items=1, label="Проверка аккаунта")
            return _json_resp({"ok": True, "op_id": op_id})
        except PermissionError as exc:
            # Отказ по тарифу (operation_bus.PlanRequiredError) — это НЕ сбой:
            # честный 403 с причиной вместо сырого 500 с внутренним текстом.
            return _err(str(exc) or "Требуется подписка", 403)
        except Exception as exc:
            log.exception("account_check_one uid=%d acc=%d", uid, acc_id)
            return _owner_reason.response(exc)

    # Условие «залип» — ОДНО на подъём флота и на его предпросмотр. Пять
    # признаков залипания легко разойтись двум копиям, а тогда кнопка обещает
    # одно число, а поднимает другое.
    _REVIVE_STUCK_SQL = (
        " AND ("
        "      COALESCE(is_active, FALSE) = FALSE"
        "   OR COALESCE(in_operation, FALSE) = TRUE"
        "   OR cooldown_until IS NOT NULL"
        "   OR COALESCE(acc_status, 'active') <> 'active'"
        "   OR COALESCE(trust_score, 1.0) < 1.0"
        ")")

    async def _revive_busy(uid: int) -> tuple[list[int], set[int]]:
        """Аккаунты владельца с сессией и те из них, что заняты прямо сейчас.

        Оба источника правды: аренда в БД (её держит любой процесс) и память
        этого процесса. Бросает исключение при сбое — вызывающий обязан
        фейлиться ЗАКРЫТО: цена ошибки здесь — сожжённая сессия.
        """
        _own = await pool.fetch(
            "SELECT id, (op_lease_until IS NOT NULL "
            "            AND op_lease_until > now()) AS leased "
            "  FROM tg_accounts "
            " WHERE owner_id=$1 AND session_str IS NOT NULL "
            "   AND session_str != ''",
            uid,
        )
        own_ids = [int(r["id"]) for r in (_own or [])]
        busy = {int(r["id"]) for r in (_own or []) if r["leased"]}
        from services import op_worker as _opw
        busy |= await _opw.accounts_busy_now(own_ids)
        return own_ids, busy

    async def accounts_revive_preview(request: web.Request) -> web.Response:
        """Скольких поднимет «Поднять флот» — ТЕМ ЖЕ условием.

        Подтверждение перечисляло, что именно снимется, но не говорило, со
        скольких аккаунтов: на флоте, где залип один, и на флоте, где залипли
        все двести, текст был один и тот же.
        """
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            own_ids, busy = await _revive_busy(uid)
            stuck = await pool.fetchval(
                "SELECT COUNT(*) FROM tg_accounts"
                " WHERE owner_id=$1 AND session_str IS NOT NULL AND session_str != ''"
                " AND NOT (id = ANY($2::int[]))"
                " AND (op_lease_until IS NULL OR op_lease_until < now())"
                + _REVIVE_STUCK_SQL,
                uid, sorted(busy))
        except Exception:
            log.exception("accounts_revive_preview uid=%s", uid)
            return _err("Не удалось проверить состояние флота", 500)
        return _json_resp({"ok": True, "stuck": int(stuck or 0),
                           "busy_skipped": len(busy),
                           "with_session": len(own_ids)})

    async def accounts_revive(request: web.Request) -> web.Response:
        """«Поднять флот»: снять операционные блокировки со ВСЕХ аккаунтов
        владельца, у которых есть сессия, чтобы недавно переподключённый флот
        сразу заработал.

        Переимпорт чинит это на будущее (add_tg_account), но уже переподключённые
        аккаунты сохранили залипшие блокировки от прошлой (сожжённой) сессии:
        in_operation (исключал из выборки/прогрева), cooldown_until (старый
        кулдаун), trust_score=0 (крит-обнуление не проходило min_trust-гейт),
        is_active=FALSE / acc_status. Чистим их одним апдейтом. Оптимистично
        активируем — если сессия физически мертва, монитор пере-пометит её
        session_expired на следующем цикле (безопасно, как и при импорте).
        """
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)

        # Аккаунты, которыми ПРЯМО СЕЙЧАС работает операция, не трогаем.
        # Снять с такого блокировку значит отдать живую сессию второму
        # исполнителю: `_db_claim` пускает по аренде, аренда снята — аккаунт
        # свободен, и две операции коннектятся одним auth-key
        # (AUTH_KEY_DUPLICATED, сессия сгорает). Спрашиваем оба источника
        # правды: аренду в БД (её держит любой процесс) и память этого
        # процесса (там же прогрев, призрак и пре-флайт).
        #
        # FAIL-CLOSED: не смогли узнать, кто занят — не поднимаем ничего.
        # Цена отказа — владелец нажмёт кнопку снова; цена ошибки —
        # сожжённая сессия.
        _own_ids: list[int] = []
        busy: set[int] = set()
        try:
            _own_ids, busy = await _revive_busy(uid)
        except Exception:
            log.exception("accounts_revive uid=%s: проверка занятости", uid)
            return _err(
                "Не удалось проверить, какие аккаунты заняты операцией — "
                "флот не тронут, попробуйте ещё раз", 500)

        try:
            res = await pool.execute(
                # op_lease_until/op_lease_owner гасим вместе с флагом: снятый
                # флаг при живой аренде — это и есть то состояние, в котором
                # аккаунт нельзя ни взять, ни продлить (см. _db_claim).
                # Условие по аренде дублирует список busy намеренно: между
                # SELECT выше и этим UPDATE операция может успеть взять
                # аккаунт, и защищает здесь именно SQL, а не снимок.
                """UPDATE tg_accounts
                   SET is_active=TRUE,
                       shield_paused_until=NULL,
                       acc_status='active',
                       status_reason=NULL,
                       in_operation=FALSE,
                       op_lease_until=NULL,
                       op_lease_owner=NULL,
                       cooldown_until=NULL,
                       trust_score=GREATEST(COALESCE(trust_score, 1.0), 1.0),
                       flood_count_7d=0
                   WHERE owner_id=$1
                     AND session_str IS NOT NULL AND session_str != ''
                     AND NOT (id = ANY($2::int[]))
                     AND (op_lease_until IS NULL OR op_lease_until < now())"""
                + _REVIVE_STUCK_SQL,
                uid, sorted(busy),
            )
            try:
                revived = int(str(res).split()[-1])
            except (ValueError, IndexError):
                revived = 0
            # Снимаем cf_relay_url с аккаунтов, чей CF-воркер лёг (нет в живом пуле):
            # иначе безпроксёвый аккаунт при каждом коннекте тратит таймаут на
            # мёртвый релей, прежде чем откатиться на прямой host-IP. Best-effort
            # (таблица cf_worker_pool может отсутствовать на старой схеме).
            try:
                cleared = await pool.execute(
                    "UPDATE tg_accounts SET cf_relay_url=NULL "
                    "WHERE owner_id=$1 AND proxy_id IS NULL AND cf_relay_url IS NOT NULL "
                    "AND cf_relay_url NOT IN (SELECT worker_url FROM cf_worker_pool "
                    "  WHERE owner_id=$1 AND status <> 'down')",
                    uid)
                log.info("accounts_revive uid=%s: cleared dead relays %s", uid, cleared)
            except Exception:
                log.debug("accounts_revive: dead-relay clear skipped", exc_info=True)
            # Снимаем и in-memory lock op_worker'а (иначе арбитр держал бы «занят»
            # до рестарта, и revive из БД не помог бы операции их захватить).
            try:
                from services import op_worker as _opw
                # Занятые — мимо: release_accounts снимает и аренду в БД, то
                # есть вернул бы ровно то состояние, от которого защищает
                # UPDATE выше.
                await _opw.release_accounts(
                    [i for i in _own_ids if i not in busy])
            except Exception:
                log.debug("accounts_revive: op_worker release skipped", exc_info=True)
            return _json_resp(
                {"ok": True, "revived": revived, "busy_skipped": len(busy)})
        except Exception as exc:
            log.exception("accounts_revive uid=%s", uid)
            return _owner_reason.response(exc)

    async def start_warmup(request: web.Request) -> web.Response:
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            acc_id = int(request.match_info["acc_id"])
            body = await request.json()
        except Exception:
            return _err("Неверный запрос", 400)
        plan_type = body.get("plan_type", "standard")
        if plan_type not in ("standard", "gentle", "aggressive"):
            plan_type = "standard"
        # Та же дверь, что у экрана прогрева: владелец, сессия, пригодность
        # аккаунта, тариф и запись плана. Раньше карточка писала план своим
        # запросом без проверки пригодности — план заводился на забаненном
        # аккаунте и стоял на «дне 0» вечно, а старая жалоба (причина паузы)
        # оставалась висеть на новом плане.
        from services import account_warmer as _aw

        try:
            plan_id = await _aw.create_warmup_plan(pool, uid, acc_id, plan_type)
            plan = await pool.fetchrow(
                "SELECT target_days FROM account_warmup_plans WHERE id=$1 AND owner_id=$2",
                plan_id, uid)
            # Операция — след в истории; план уже записан, исполнитель его
            # не пересоздаёт.
            label = f"Прогрев аккаунта #{acc_id} ({plan_type})"
            op_id = await _obus.submit(
                pool, uid, "account_warmup",
                {"account_id": acc_id, "plan_type": plan_type},
                total_items=1, label=label)
            return _json_resp({"ok": True, "id": plan_id, "op_id": op_id,
                               "target_days": plan["target_days"] if plan else None})
        except _aw.WarmupNotAllowed as exc:
            return _err(str(exc), exc.status)
        except PermissionError as exc:
            # Отказ по тарифу (operation_bus.PlanRequiredError) или предохранитель
            # Ban Weather (ImmunityBlockedError) — это НЕ сбой: честный 403 с
            # причиной вместо сырого 500 с внутренним текстом.
            return _err(str(exc) or "Требуется подписка", 403)
        except Exception:
            log.exception("start_warmup acc=%d uid=%d", acc_id, uid)
            return _err("Не удалось запустить прогрев", 500)

    async def pause_warmup(request: web.Request) -> web.Response:
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            acc_id = int(request.match_info["acc_id"])
        except (KeyError, ValueError):
            return _err("Неверный идентификатор аккаунта", 400)
        try:
            # Пауза человека — с причиной 'user', как у паузы с экрана прогрева:
            # без неё она выглядела паузой движка (бан, спам-блок), и экран
            # прятал «Возобновить», а уведомление о самоостановке уходило
            # владельцу о его же собственном нажатии.
            row = await pool.fetchrow(
                """UPDATE account_warmup_plans
                      SET status='paused', pause_reason='user', pause_detail=NULL,
                          paused_at=NOW(), pause_notified_at=NOW()
                   WHERE account_id=$1 AND owner_id=$2 AND status='active'
                   RETURNING id""", acc_id, uid)
            if not row:
                return _err("Активного прогрева нет", 404)
            return _json_resp({"ok": True})
        except Exception:
            log.exception("pause_warmup")
            return _err("Не удалось приостановить", 500)

    async def accounts_health(request: web.Request) -> web.Response:
        """Единый риск-пульс аккаунтов владельца (иммунные сигналы → один сигнал)."""
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            from services.infra_memory import get_account_health
            return _json_resp(await get_account_health(pool, uid))
        except Exception as exc:
            log.exception("accounts_health uid=%s", uid)
            return _owner_reason.response(exc)

    async def accounts_survival(request: web.Request) -> web.Response:
        """Выживаемость флота: доля потерь за 7 и 30 дней, причины, тренд."""
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            from services.account_survival import fetch_survival
            return _json_resp(await fetch_survival(pool, uid))
        except Exception as exc:
            log.exception("accounts_survival uid=%s", uid)
            return _owner_reason.response(exc)

    async def _resolve_proxy_url(_uid: int, proxy_id) -> tuple[int | None, str | None]:
        """proxy_id → (validated_proxy_id, proxy_url) со скоупом по владельцу."""
        try:
            pid = int(proxy_id) if proxy_id else None
        except (TypeError, ValueError):
            return None, None
        if not pid:
            return None, None
        row = await _safe_fetchrow(pool,
            "SELECT proxy_url FROM user_proxies WHERE id=$1 AND owner_id=$2 AND is_active=TRUE",
            pid, _uid)
        return (pid, row["proxy_url"]) if row else (None, None)

    async def _persist_login(_uid: int, session_str: str, info: dict, pid: int | None) -> int:
        """Сохранить залогиненный аккаунт (шифрование+дедуп) + закрепить прокси."""
        from database import db as _db
        # Прокси — в той же записи: выбранный человеком ставится и уже
        # подключённому аккаунту, а без выбора — наименее загруженный живой
        # прокси владельца, но только аккаунту без прокси (у живого аккаунта
        # IP при повторном входе не меняется).
        acc_id, _created, _proxy = await _db.upsert_tg_account(
            pool, _uid,
            phone=info.get("phone") or "",
            session_str=session_str,
            tg_user_id=info.get("tg_user_id"),
            first_name=info.get("first_name", ""),
            username=info.get("username", ""),
            device_model=info.get("device_model"),
            system_version=info.get("system_version"),
            app_version=info.get("app_version"),
            lang_code=info.get("lang_code"),
            system_lang_code=info.get("system_lang_code"),
            proxy_id=pid, override_proxy=bool(pid), auto_proxy=True,
            twofa_password=info.get("twofa_password"),
            api_id=info.get("api_id"),
        )
        return acc_id

    def _login_err(exc, fallback: str) -> str:
        """Отказ Telegram → действие, по-русски.

        Общий текст («Не удалось повторно отправить код») — тупик: владелец не
        узнаёт из него ни что ждать, ни что начать заново, а автоповтор на
        фронте останавливается молча. Настоящую причину знает только лог,
        куда владелец не заглядывает.
        """
        # Сбой базы или сети при сохранении входа — не отказ Telegram: его
        # причину называет owner_reason (A6), иначе вышло бы «Telegram отказал».
        r = _owner_reason.classify(exc)
        if r.code != "error":
            return r.message
        try:
            from services import account_manager as am
            return am.login_error_ru(exc) or fallback
        except Exception:
            return fallback

    def _import_err(exc, fallback: str) -> str:
        """Сбой импорта файла сессии: известная причина (owner_reason) или
        прежний текст — отказом Telegram это не называем."""
        r = _owner_reason.classify(exc)
        return r.message if r.code != "error" else fallback

    async def account_add_phone_start(request: web.Request) -> web.Response:
        uid = _get_uid(request)
        if not uid: return _err("Unauthorized", 401)
        try:
            body = await request.json()
            phone = normalize_phone(body.get("phone") or "")
            if not phone:
                return _err("Укажите номер телефона (7–15 цифр), например +71234567890", 400)
            _pid, proxy_url = await _resolve_proxy_url(uid, body.get("proxy_id"))
            from services import account_manager as am
            phone_code_hash, hint = await asyncio.wait_for(
                am.start_login(phone, proxy_url=proxy_url, owner_id=uid), timeout=40)
            # Telegram отдаёт код В ПРИЛОЖЕНИЕ — в любую живую сессию номера, а
            # не владельцу в SMS. Если такая сессия есть у нас, код можно
            # прочитать прямо из служебного чата 777000 и не ждать доставки
            # вовсе. Номер в tg_accounts хранится как отдал Telegram (часто без
            # «+»), поэтому сверяем по одним цифрам.
            digits = re.sub(r"\D", "", phone)
            code_acc = await _safe_fetchval(pool,
                "SELECT id FROM tg_accounts WHERE owner_id=$1 AND is_active=TRUE "
                "AND session_str IS NOT NULL AND session_str <> '' "
                "AND regexp_replace(COALESCE(phone,''), '[^0-9]', '', 'g') = $2 "
                "LIMIT 1", uid, digits) if digits else None
            return _json_resp({"ok": True, "phone_code_hash": phone_code_hash,
                               "hint": hint,
                               "code_from_account": int(code_acc) if code_acc else None})
        except asyncio.TimeoutError:
            return _err("Telegram не ответил за 40с — проверьте номер/прокси", 400)
        except ValueError as ve:
            return _err(str(ve), 400)
        except Exception as exc:
            log.exception("account_add_phone_start uid=%s", uid)
            return _err(_login_err(exc, "Не удалось отправить код"), 400)

    async def account_add_phone_code(request: web.Request) -> web.Response:
        uid = _get_uid(request)
        if not uid: return _err("Unauthorized", 401)
        try:
            body = await request.json()
            # Тот же нормализатор, что и в start — Telethon сверяет вход по номеру,
            # он должен совпадать байт-в-байт с использованным при отправке кода.
            phone = normalize_phone(body.get("phone") or "") or (body.get("phone") or "").strip()
            code = (body.get("code") or "").strip()
            pch = (body.get("phone_code_hash") or "").strip()
            if not phone or not code or not pch:
                return _err("Не хватает данных входа: запросите код заново", 400)
            from services import account_manager as am
            res = await asyncio.wait_for(am.confirm_code(phone, code, pch), timeout=40)
            if res == "need_2fa":
                return _json_resp({"ok": True, "needs_2fa": True})
            session_str, info = await am.get_client_info_and_session(phone)
            pid, _ = await _resolve_proxy_url(uid, body.get("proxy_id"))
            acc_id = await _persist_login(uid, session_str, info, pid)
            return _json_resp({"ok": True, "account_id": acc_id, "username": info.get("username")})
        except asyncio.TimeoutError:
            return _err("Telegram не ответил за 40с", 400)
        except ValueError as ve:
            return _err(str(ve), 400)
        except Exception as exc:
            log.exception("account_add_phone_code uid=%s", uid)
            return _err(_login_err(exc, "Не удалось подтвердить код"), 400)

    async def account_add_phone_2fa(request: web.Request) -> web.Response:
        uid = _get_uid(request)
        if not uid: return _err("Unauthorized", 401)
        try:
            body = await request.json()
            phone = (body.get("phone") or "").strip()
            password = body.get("password") or ""
            if not phone or not password:
                return _err("Нужны номер телефона и пароль двухфакторной защиты", 400)
            from services import account_manager as am
            await asyncio.wait_for(am.confirm_2fa(phone, password), timeout=40)
            session_str, info = await am.get_client_info_and_session(phone)
            pid, _ = await _resolve_proxy_url(uid, body.get("proxy_id"))
            acc_id = await _persist_login(uid, session_str, info, pid)
            return _json_resp({"ok": True, "account_id": acc_id, "username": info.get("username")})
        except asyncio.TimeoutError:
            return _err("Telegram не ответил за 40с", 400)
        except ValueError as ve:
            return _err(str(ve), 400)
        except Exception as exc:
            log.exception("account_add_phone_2fa uid=%s", uid)
            return _err(_login_err(exc, "Не удалось подтвердить 2FA"), 400)

    async def account_add_phone_resend(request: web.Request) -> web.Response:
        """Повторный запрос кода авторизации (кнопка «Повторить»).

        Telegram не всегда присылает код с первого раза, поэтому владельцу нужна
        возможность запрашивать его повторно — в т.ч. автоповтором на фронте,
        пока код не придёт. ResendCode просит Telegram прислать код следующим
        способом (обычно SMS, если первым был пуш в приложение).

        FloodWait отдаём СТРУКТУРНО (ok=false, flood=true, retry_after) со
        статусом 200, а не ошибкой: фронт по этому полю показывает, сколько
        ждать, и сам останавливает автоповтор, а не уходит в общий тост ошибки.
        timeout — рекомендованная Telegram пауза до следующего запроса; фронт
        пейсит по ней автоповтор.
        """
        uid = _get_uid(request)
        if not uid: return _err("Unauthorized", 401)
        try:
            body = await request.json()
            # Тот же нормализатор, что и в start/code — Telethon сверяет номер
            # байт-в-байт с тем, что ушёл в send_code_request.
            phone = normalize_phone(body.get("phone") or "") or (body.get("phone") or "").strip()
            pch = (body.get("phone_code_hash") or "").strip()
            if not phone or not pch:
                return _err("Не хватает данных входа: запросите код заново", 400)
            from services import account_manager as am
            from telethon.errors import FloodWaitError
            try:
                new_hash, hint, timeout = await asyncio.wait_for(
                    am.resend_code(phone, pch), timeout=40)
            except FloodWaitError as fw:
                secs = int(getattr(fw, "seconds", 0) or 0)
                return _json_resp({
                    "ok": False, "flood": True, "retry_after": secs,
                    "hint": f"⏳ Telegram просит подождать {secs} сек перед новым запросом кода",
                })
            return _json_resp({"ok": True, "phone_code_hash": new_hash,
                               "hint": hint, "timeout": timeout})
        except asyncio.TimeoutError:
            return _err("Telegram не ответил за 40с", 400)
        except ValueError as ve:
            return _err(str(ve), 400)
        except Exception as exc:
            log.exception("account_add_phone_resend uid=%s", uid)
            return _err(_login_err(exc, "Не удалось повторно отправить код"), 400)

    async def account_add_qr_start(request: web.Request) -> web.Response:
        uid = _get_uid(request)
        if not uid: return _err("Unauthorized", 401)
        try:
            from services import account_manager as am
            png = await asyncio.wait_for(am.start_qr_login(uid), timeout=40)
            b64 = base64.b64encode(png).decode("ascii")
            return _json_resp({"ok": True, "qr_png": f"data:image/png;base64,{b64}"})
        except asyncio.TimeoutError:
            return _err("Не удалось создать QR за 40с", 400)
        except Exception as exc:
            log.exception("account_add_qr_start uid=%s", uid)
            return _err(_login_err(exc, "Не удалось создать QR"), 400)

    async def account_add_qr_poll(request: web.Request) -> web.Response:
        uid = _get_uid(request)
        if not uid: return _err("Unauthorized", 401)
        try:
            body = await request.json()
            from services import account_manager as am
            from telethon.errors import SessionPasswordNeededError
            try:
                # короткий таймаут — фронт опрашивает периодически
                session_str, info = await am.wait_qr_login(uid, timeout=8.0)
            except SessionPasswordNeededError:
                return _json_resp({"ok": True, "status": "need_2fa"})
            except (asyncio.TimeoutError, TimeoutError):
                return _json_resp({"ok": True, "status": "pending"})
            except ValueError as ve:
                # QR-сессия не найдена/истекла — начать заново
                return _err(str(ve), 400)
            pid, _ = await _resolve_proxy_url(uid, body.get("proxy_id"))
            acc_id = await _persist_login(uid, session_str, info, pid)
            return _json_resp({"ok": True, "status": "done", "account_id": acc_id,
                               "username": info.get("username")})
        except ValueError as ve:
            # Лимит тарифа или нет личности аккаунта — причина для человека.
            return _err(str(ve), 400)
        except Exception as exc:
            log.exception("account_add_qr_poll uid=%s", uid)
            return _err(_login_err(exc, "Ошибка ожидания QR"), 400)

    async def account_add_qr_2fa(request: web.Request) -> web.Response:
        uid = _get_uid(request)
        if not uid: return _err("Unauthorized", 401)
        try:
            body = await request.json()
            password = body.get("password") or ""
            if not password:
                return _err("Введите пароль 2FA", 400)
            from services import account_manager as am
            session_str, info = await asyncio.wait_for(am.confirm_qr_2fa(uid, password), timeout=40)
            pid, _ = await _resolve_proxy_url(uid, body.get("proxy_id"))
            acc_id = await _persist_login(uid, session_str, info, pid)
            return _json_resp({"ok": True, "account_id": acc_id, "username": info.get("username")})
        except asyncio.TimeoutError:
            return _err("Telegram не ответил за 40с", 400)
        except ValueError as ve:
            return _err(str(ve), 400)
        except Exception as exc:
            log.exception("account_add_qr_2fa uid=%s", uid)
            return _err(_login_err(exc, "Не удалось подтвердить 2FA"), 400)

    async def _multipart_file_and_proxy(request, max_bytes: int,
                                        extra: dict | None = None):
        """Достать (file_bytes, filename, proxy_id) из multipart-запроса.

        `extra` — сюда кладётся необязательная часть `json` (данные
        подключения к `.session`), если вызывающий её ждёт.
        """
        reader = await request.multipart()
        file_bytes = b""
        filename = ""
        proxy_id = None
        async for part in reader:
            if part.name == "file":
                filename = part.filename or ""
                file_bytes = await read_upload(part, max_bytes)
            elif part.name == "proxy_id":
                proxy_id = (await read_upload_text(part)).strip() or None
            elif part.name == "json" and extra is not None:
                extra["json"] = await read_upload(part, 64 * 1024)
        return file_bytes, filename, proxy_id

    async def account_add_session_file(request: web.Request) -> web.Response:
        uid = _get_uid(request)
        if not uid: return _err("Unauthorized", 401)
        try:
            extra: dict = {}
            file_bytes, filename, proxy_id = await _multipart_file_and_proxy(
                request, 20 * 1024 * 1024, extra)
            if not file_bytes:
                return _err("Файл сессии не получен", 400)
            from services import account_manager as am
            if file_bytes[:4] == b"PK\x03\x04":
                # ZIP пар `.session` + `.json` — как партия tdata.
                return await _persist_batch(uid, proxy_id, await asyncio.wait_for(
                    am.import_session_pairs_from_zip(file_bytes), timeout=240))
            session_str, info = await asyncio.wait_for(
                am.import_from_session_file(file_bytes, filename,
                                            extra.get("json")), timeout=60)
            pid, _ = await _resolve_proxy_url(uid, proxy_id)
            acc_id = await _persist_login(uid, session_str, info, pid)
            return _json_resp({"ok": True, "account_id": acc_id, "username": info.get("username")})
        except ValueError as ve:
            return _err(str(ve), 400)
        except asyncio.TimeoutError:
            return _err("Импорт занял слишком долго — проверьте прокси/сессию", 400)
        except Exception as exc:
            log.exception("account_add_session_file uid=%s", uid)
            return _err(_import_err(exc, "Не удалось импортировать .session"), 400)

    async def _persist_batch(uid: int, proxy_id, res: dict) -> web.Response:
        """Сохранить партию аккаунтов (tdata или пары .session+.json)."""
        accounts = res.get("accounts") or []
        conv_errors = res.get("errors") or []
        if not accounts:
            _why = "; ".join(conv_errors[:3]) or "аккаунты не найдены"
            return _err(f"Не удалось импортировать ни одного аккаунта: {_why}", 400)
        pid, _ = await _resolve_proxy_url(uid, proxy_id)
        added: list[int] = []
        add_errors: list[str] = []
        for session_str, info in accounts:
            try:
                # pid=None → _persist_login сам разложит по живым прокси
                # (один аккаунт на прокси) — это и есть «Авто» со скрина.
                acc_id = await _persist_login(uid, session_str, info, pid)
                added.append(acc_id)
            except Exception as _pe:
                # Причину отказа двери (лимит тарифа) не режем — это текст
                # для человека; техническое исключение — коротко.
                _why = str(_pe) if isinstance(_pe, ValueError) else str(_pe)[:80]
                add_errors.append(f"{info.get('phone') or info.get('username') or '—'}: {_why}")
        all_errors = conv_errors + add_errors
        return _json_resp({
            "ok": bool(added),
            "added": len(added),
            "found": res.get("found", len(accounts)),
            "account_id": added[0] if added else None,
            # Весь список: мастер добавления ставит метку и проверку каждому
            # добавленному, а не только первому (запрос потока мини-аппа, R12).
            "account_ids": added,
            "errors": all_errors[:8],
            # Сколько отказов всего: на экране видно, что список ошибок урезан.
            "errors_total": len(all_errors),
        })

    async def account_add_tdata(request: web.Request) -> web.Response:
        uid = _get_uid(request)
        if not uid: return _err("Unauthorized", 401)
        try:
            file_bytes, filename, proxy_id = await _multipart_file_and_proxy(request, 50 * 1024 * 1024)
            if not file_bytes:
                return _err("ZIP-архив не получен", 400)
            if not filename.lower().endswith(".zip"):
                return _err("Ожидается ZIP-архив папки tdata", 400)
            from services import account_manager as am
            # Архив может нести ОДИН или МНОГО аккаунтов (по папке tdata на
            # каждый). Импортируем ВСЕ: битая папка/сессия не рушит партию.
            res = await asyncio.wait_for(
                am.import_tdata_accounts_from_zip_bytes(file_bytes), timeout=240)
            return await _persist_batch(uid, proxy_id, res)
        except ValueError as ve:
            return _err(str(ve), 400)
        except ImportError:
            return _err("Конвертер tdata недоступен на сервере — используйте .session или строку", 400)
        except asyncio.TimeoutError:
            return _err("Конвертация tdata заняла слишком долго", 400)
        except Exception as exc:
            log.exception("account_add_tdata uid=%s", uid)
            return _err(_import_err(exc, "Не удалось импортировать tdata"), 400)

    app.router.add_post("/api/miniapp/accounts/revive", accounts_revive)
    app.router.add_get("/api/miniapp/accounts/revive/preview", accounts_revive_preview)
    # Подписи уровня риска — НА СЕРВЕРЕ: тот же балл печатает тревога
    # `account_monitor.ban_risk_check`, и собери подписи экран у себя, на
    # новом уровне два интерфейса продукта сказали бы разное.
    _BAN_RISK_RU = {
        "low": "🟢 Низкий",
        "medium": "🟡 Средний",
        "high": "🟠 Высокий",
        "critical": "🔴 Критический",
        "unknown": "⚪ Неизвестно",
    }

    async def account_ban_risk(request: web.Request) -> web.Response:
        """Риск бана КОНКРЕТНОГО аккаунта по его активности за сутки.

        РАЗРЫВ. `behavioral_engine.predict_ban_risk` считает балл 0–100 с
        причинами (доля сбоев, ограничения по флуду, статус, доверие) и уже
        поднимает тревогу: при «критично» `account_monitor.ban_risk_check`
        пишет владельцу в Telegram. Но увидеть этот балл по своей воле —
        открыть карточку аккаунта и спросить, насколько он сейчас на грани, —
        было негде. Владелец узнавал о риске только из тревоги, то есть
        слишком поздно и только про критичные.

        Текущий аккаунт и журнал читаются в одном запросе с проверкой владельца.
        """
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            acc_id = int(request.match_info["acc_id"])
        except (KeyError, ValueError):
            return _err("Неверный идентификатор аккаунта", 400)
        if not 0 < acc_id <= 2147483647:
            return _err("Аккаунт не найден", 404)
        try:
            from services import behavioral_engine as _be
            pred = await _be.predict_owned_ban_risk(pool, acc_id, uid)
        except Exception as exc:
            log.exception("account_ban_risk uid=%s acc=%s", uid, acc_id)
            return _owner_reason.response(exc)
        if pred is None:
            return _err("Аккаунт не найден", 404)
        level = pred.get("risk_level") or "unknown"
        return _json_resp({
            "account_id": acc_id,
            "risk_level": level,
            "risk_label": _BAN_RISK_RU.get(level, "⚪ Неизвестно"),
            "risk_score": int(pred.get("risk_score") or 0),
            # Причины — русские строки движка, целиком: обрезка здесь
            # означала бы «больше ничего нет».
            "reasons": list(pred.get("reasons") or ()),
            # «Не посчиталось» и «риск низкий» — разные ответы: ноль баллов
            # читается как «всё спокойно».
            "failed": level == "unknown",
        })

    app.router.add_get("/api/miniapp/accounts", accounts)
    app.router.add_get("/api/miniapp/accounts/export", accounts_export)
    app.router.add_get("/api/miniapp/accounts/tags", accounts_tags)
    app.router.add_get("/api/miniapp/accounts/dropouts", accounts_dropouts)
    app.router.add_get("/api/miniapp/accounts/trust_trend", accounts_trust_trend)
    app.router.add_get("/api/miniapp/account/{acc_id}", account_detail)
    app.router.add_post("/api/miniapp/account/{acc_id}/warmup/start", start_warmup)
    app.router.add_post("/api/miniapp/account/{acc_id}/warmup/pause", pause_warmup)
    async def accounts_capabilities_discover(request: web.Request) -> web.Response:
        """Переоценить возможности флота (базовая оценка).

        Карточка аккаунта показывает шесть возможностей и суточные лимиты из
        `account_capabilities`, а заполнял эту таблицу ровно один обработчик
        бота. Без него у всего флота честно, но вечно стояло «Не проверено»:
        смотреть есть на что, а обновить нечем (замыслы 3 и 8
        docs/INTENT.md).

        Оценка названа базовой и такой и остаётся: она считается по статусу и
        доверию, без запросов в Telegram. Точную проверку делает «Проверить
        все» в разделе аккаунтов.
        """
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        from services import account_capabilities as _caps
        try:
            out = await _caps.discover(pool, uid)
        except Exception as exc:
            log.exception("accounts_capabilities_discover uid=%d", uid)
            return _owner_reason.response(exc)
        n = int(out.get("updated") or 0)
        return _json_resp({
            "ok": True, "updated": n, "accounts": int(out.get("accounts") or 0),
            "basic": True,
            "message": (f"Оценено аккаунтов: {n}. Это базовая оценка по "
                        "статусу и доверию — точную даёт «Проверить все»."
                        if n else
                        "Живых аккаунтов нет — оценивать нечего."),
        })

    app.router.add_post("/api/miniapp/accounts/check", accounts_check)
    app.router.add_post("/api/miniapp/accounts/capabilities/discover", accounts_capabilities_discover)
    app.router.add_post("/api/miniapp/accounts/check_all", accounts_check)

    async def accounts_cooled_preview(request: web.Request) -> web.Response:
        """Сколько аккаунтов остывает — тем же списком, что и сбросит кнопка.

        Подтверждение говорило «со всех остывающих» без числа, а остывание
        назначено защитой от флуда: снимать его вслепую — это и есть способ
        получить бан там, где причина ещё не ушла.
        """
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        from services.account_reset import cooled_account_ids
        try:
            cooled = await cooled_account_ids(pool, uid)
        except Exception as exc:
            log.exception("accounts_cooled_preview uid=%d", uid)
            return _owner_reason.response(exc, fallback="Не удалось посчитать остывающие аккаунты")
        return _json_resp({"ok": True, "cooled": len(cooled)})

    async def accounts_reset_cooled(request: web.Request) -> web.Response:
        """Снять кулдаун и риск-карантин со ВСЕХ остывающих аккаунтов.

        В мини-аппе это делалось по одному: на флоте в сотню и тридцати
        остывающих — тридцать нажатий, и владелец уходил делать это в бота,
        где кнопка была (bot/handlers/health_dashboard.py). Дверь та же, что у
        одиночного сброса и у бота — `services/account_reset`: пять шагов
        (кулдаун в БД и в памяти flood_engine, отметка риска, транзиентный
        acc_status, запрет suitability), и писать их заново нельзя — именно
        так результат раньше зависел от того, откуда владелец нажал.

        Набор — ровно тот, что владелец видит в срезе «Кулдаун», и не шире.
        """
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        from services.account_reset import cooled_account_ids, reset_all_cooled
        try:
            cooled = await cooled_account_ids(pool, uid)
        except Exception as exc:
            log.exception("accounts_reset_cooled list uid=%d", uid)
            return _owner_reason.response(exc)
        if not cooled:
            # Честный ответ вместо «сброшено 0»: нечего сбрасывать — это не
            # сбой и не успех, и кнопка обязана сказать именно это.
            return _json_resp({"ok": True, "reset": 0, "cooled": 0,
                               "message": "Остывающих аккаунтов нет — сбрасывать нечего"})
        try:
            n = await reset_all_cooled(pool, uid)
        except Exception:
            log.exception("accounts_reset_cooled uid=%d", uid)
            return _err("Сброс не удался — попробуйте позже", 500)
        return _json_resp({
            "ok": True, "reset": int(n), "cooled": len(cooled),
            "message": (f"⚡ Снят кулдаун и риск-карантин: {int(n)} "
                        f"из {len(cooled)} остывающих"
                        if int(n) != len(cooled) else
                        f"⚡ Кулдаун и риск-карантин сняты: {int(n)}")})

    app.router.add_post("/api/miniapp/accounts/mass/preview", accounts_mass_preview)
    app.router.add_post("/api/miniapp/accounts/mass", accounts_mass)
    app.router.add_post("/api/miniapp/accounts/reset_cooled", accounts_reset_cooled)
    app.router.add_get("/api/miniapp/accounts/cooled", accounts_cooled_preview)
    app.router.add_post("/api/miniapp/account/{acc_id}/profile", account_profile)
    app.router.add_post("/api/miniapp/account/{acc_id}/login_code", account_login_code)
    app.router.add_post("/api/miniapp/account/{acc_id}/check_restriction", account_check_restriction)
    app.router.add_post("/api/miniapp/account/{acc_id}/twofa_known", account_twofa_known)
    app.router.add_post("/api/miniapp/account/{acc_id}/business_bot", account_business_bot_connect)
    app.router.add_get("/api/miniapp/accounts/business_bot", accounts_business_bot_summary)
    app.router.add_post("/api/miniapp/accounts/business_bot/connect_all", accounts_business_bot_connect_all)
    app.router.add_get("/api/miniapp/account/{acc_id}/sessions", account_sessions)
    app.router.add_get("/api/miniapp/account/{acc_id}/avatar", account_avatar)
    app.router.add_get("/api/miniapp/account/{acc_id}/ban_risk", account_ban_risk)
    app.router.add_post("/api/miniapp/account/{acc_id}/session/close", account_session_close)
    app.router.add_post("/api/miniapp/account/{acc_id}/session/trust", account_session_trust)
    app.router.add_post("/api/miniapp/account/{acc_id}/security/{action}", account_security_action)
    app.router.add_post("/api/miniapp/account/{acc_id}/public_channel_capacity", account_public_channel_capacity)
    app.router.add_get("/api/miniapp/accounts/export_xlsx", accounts_export_xlsx)
    app.router.add_post("/api/miniapp/account/{acc_id}/toggle", account_toggle)
    app.router.add_post("/api/miniapp/account/{acc_id}/check", account_check_one)
    app.router.add_post("/api/miniapp/account/{acc_id}/action/{act}", account_action)
    app.router.add_post("/api/miniapp/account/{acc_id}/spamblock_appeal", account_spamblock_appeal)
    app.router.add_get("/api/miniapp/account/{acc_id}/dialogs", account_dialogs)
    app.router.add_get("/api/miniapp/account/{acc_id}/dialog/{peer}/history", account_dialog_history)
    app.router.add_post("/api/miniapp/account/{acc_id}/dialog/{peer}/send", account_dialog_send)
    app.router.add_post("/api/miniapp/account/{acc_id}/dialog/{peer}/send_file", account_dialog_send_file)
    app.router.add_get("/api/miniapp/account/{acc_id}/contacts", account_contacts)
    app.router.add_get("/api/miniapp/account/{acc_id}/channels", account_channels)
    app.router.add_get("/api/miniapp/account/{acc_id}/bots", account_bots)
    app.router.add_post("/api/miniapp/account/{acc_id}/post_story", account_post_story)
    app.router.add_post("/api/miniapp/account/{acc_id}/proxy", account_set_proxy)
    app.router.add_post("/api/miniapp/account/{acc_id}/note", account_set_note)
    app.router.add_post("/api/miniapp/account/{acc_id}/meta", account_set_meta)
    app.router.add_get("/api/miniapp/account/{acc_id}/delete_preview",
                      account_delete_preview)
    app.router.add_delete("/api/miniapp/account/{acc_id}", account_delete)
    app.router.add_get("/api/miniapp/accounts/health", accounts_health)
    app.router.add_get("/api/miniapp/accounts/survival", accounts_survival)
    app.router.add_post("/api/miniapp/account/add/phone/start", account_add_phone_start)
    app.router.add_post("/api/miniapp/account/add/phone/code", account_add_phone_code)
    app.router.add_post("/api/miniapp/account/add/phone/2fa", account_add_phone_2fa)
    app.router.add_post("/api/miniapp/account/add/phone/resend", account_add_phone_resend)
    app.router.add_post("/api/miniapp/account/add/qr/start", account_add_qr_start)
    app.router.add_post("/api/miniapp/account/add/qr/poll", account_add_qr_poll)
    app.router.add_post("/api/miniapp/account/add/qr/2fa", account_add_qr_2fa)
    app.router.add_post("/api/miniapp/account/add/session_file", account_add_session_file)
    app.router.add_post("/api/miniapp/account/add/tdata", account_add_tdata)

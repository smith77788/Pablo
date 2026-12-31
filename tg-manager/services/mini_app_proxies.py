"""Прокси владельца: пул, проверка, ротация, переезд аккаунтов, выгрузка.

Вынесено из `services/mini_app_api.py`: тот файл — больше 25 тысяч строк в
одной функции `setup_routes`, и четырнадцать обработчиков прокси лежали в нём
ТРЕМЯ кусками — основной блок в середине, ротация на девять тысяч строк выше,
статистика на пять тысяч ниже. Группа собрана в один модуль не для красоты:
здесь единственное место в мини-аппе, где расшифровывается доступ к чужой
сети, и обращаться с ним одинаково во всех четырнадцати обработчиках можно
только видя их рядом.

ПРАВИЛО ЭТОГО МОДУЛЯ. Наружу уходит АДРЕС прокси, но не доступ к нему.
Выгрузка (`proxy_export`) и статистика (`proxy_stats`) маскировали пароль с
самого начала, а список (`proxies`) отдавал полный URL — потому что лежал от
них в двухстах строках, и расхождение никому не бросалось в глаза. Теперь
маскируют все три, а последний барьер в ответах API (`secret_masking`,
`URL_CRED_FIELD_NAMES`) гасит пароль в `proxy_url` даже у обработчика,
который напишут завтра.

Адрес, который уходит в Telethon, по пути НЕ расшифровывается: `proxy_url` в
`user_proxies` хранится зашифрованным, а разбирает его
`account_manager._parse_proxy` (с passthrough для старых строк в открытом
виде). Расшифровка в обработчике означала бы лишнее появление пароля в памяти
процесса.

Что маршруты не потерялись, стережёт слепок в
`tests/test_miniapp_routes_are_not_lost.py`.
"""
from __future__ import annotations

import asyncio

import asyncpg
from aiohttp import web


def setup_routes(app: web.Application, pool) -> None:
    """Регистрирует маршруты прокси на общем приложении мини-аппа."""
    # Общие помощники живут в mini_app_api, а он импортирует этот модуль —
    # импорт сверху дал бы цикл. К моменту вызова mini_app_api уже загружен.
    from services import owner_reason as _owner_reason
    from services.mini_app_api import (
        PROXY_IMPORT_BATCH, _apply_proxy_moves,
        _check_all_proxies_core, _collect_valid_proxies, _csv_resp, _err,
        _get_uid, _json_resp, _owner_ru, _proxy_display_host,
        _explicit_scheme_urls, _reject_proxy_reason,
        _list_limit, _list_offset, _page_meta,
        _safe_count, _safe_fetch, _safe_fetchrow, log,
        normalize_proxy_input, parse_proxy_type, proxy_input_has_scheme,
    )
    from services.security import validate_integer, validate_string

    async def rotate_proxies(request: web.Request) -> web.Response:
        """Безопасная ротация назначений прокси по пулу (anti-detection), без потери
        изоляции. Меняет только proxy_id простаивающих аккаунтов внутри транзакции с
        FOR UPDATE; резолвер не трогаем. body: {account_ids?: [], proxy_ids?: []}."""
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            body = await request.json()
        except Exception:
            body = {}
        acc_ids = body.get("account_ids") or []
        pool_ids_in = body.get("proxy_ids") or []
        from services import proxy_rotation
        try:
            # Единая реализация ротации (эффект+транзакция) — общая с ботом.
            result = await proxy_rotation.apply_rotation(pool, uid, acc_ids, pool_ids_in)
            return _json_resp(result)
        except Exception as exc:
            log.exception("rotate_proxies uid=%d", uid)
            return _owner_reason.response(exc)

    async def proxies(request: web.Request) -> web.Response:
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        # Список был жёстко обрезан двумя сотнями без единого признака обрезки:
        # плитка «Всего» на экране пула считалась по этой же странице, а четыре
        # выпадашки назначения прокси показывали её как весь парк. У владельца
        # с 300 прокси триста первый нельзя было ни увидеть, ни назначить.
        try:
            limit = min(validate_integer(request.query.get("limit", "200"),
                                         min_val=1, max_val=1000) or 200, 1000)
        except (ValueError, TypeError):
            limit = 200
        try:
            offset = max(validate_integer(request.query.get("offset", "0"),
                                          min_val=0, max_val=100000) or 0, 0)
        except (ValueError, TypeError):
            offset = 0
        from services import list_sort
        _order = list_sort.order_by("proxies", request.query.get("sort"),
                                    request.query.get("dir"))
        # Срез — на СЕРВЕРЕ. Экран пула резал загруженную страницу у себя, и
        # у владельца с парком больше страницы вкладка «🔴 Мёртвые» показывала
        # мёртвых только среди загруженных: остальные оставались невидимыми,
        # пока вручную не догрузишь весь парк. Полоска «Мёртвые» в командном
        # центре ведёт сюда же и обещает именно срез.
        _STATE_SQL = {
            "alive": " AND is_alive IS TRUE",
            "dead": " AND is_alive IS FALSE",
            "unchecked": " AND is_alive IS NULL",
            "backup": " AND COALESCE(is_backup, FALSE) IS TRUE",
        }
        state = (request.query.get("state") or "").strip().lower()
        if state not in _STATE_SQL:
            state = ""
        # В самих запросах стоит «WHERE owner_id=$1{...}», а переменная несёт
        # ТОЛЬКО условие среза: сужение по владельцу обязано быть видно в
        # тексте запроса — и человеку, и храповику
        # tests/test_proxy_selection_is_owner_scoped.py, который читает
        # постоянные части f-строки и за именем переменной сужения не видит.
        _state = _STATE_SQL.get(state, "")
        # Запасной запрос идёт без колонки is_backup (лаг миграции) — там
        # срез по резерву невозможен, и честнее отдать парк целиком, чем
        # выдать пустоту за «резервных нет».
        _state_nb = "" if state == "backup" else _STATE_SQL.get(state, "")
        # is_backup может ещё не примениться (лаг миграции) — тогда селект с колонкой
        # упадёт; фолбэк без неё, чтобы список прокси НИКОГДА не ломался.
        # acc_count — сколько аккаунтов сидит на прокси. Без него мёртвый прокси
        # с двенадцатью аккаунтами и мёртвый запасной без единого выглядели в
        # списке одинаково, и было непонятно, какой чинить первым. Тем же числом
        # объясняется отказ удаления (409 «прокси назначен N аккаунтам») ДО тапа.
        try:
            rows = await pool.fetch(
                f"""SELECT id, label, proxy_url, proxy_type, is_active, is_alive, last_check,
                          created_at, COALESCE(is_backup, FALSE) AS is_backup,
                          -- latency_avg_ms пишет сторож прокси; экран «Пул»
                          -- читал его как latency_ms и потому ВСЕГДА показывал
                          -- «Нет данных о задержке» и среднее «—».
                          latency_avg_ms AS latency_ms,
                          (SELECT COUNT(*) FROM tg_accounts a
                            WHERE a.owner_id=$1 AND a.proxy_id=user_proxies.id) AS acc_count
                   FROM user_proxies WHERE owner_id=$1{_state}
                   ORDER BY {_order}, id LIMIT $2 OFFSET $3""", uid, limit, offset)
        except Exception:
            rows = await _safe_fetch(pool,
                f"""SELECT id, label, proxy_url, proxy_type, is_active, is_alive, last_check, created_at
                    FROM user_proxies WHERE owner_id=$1{_state_nb}
                    ORDER BY created_at DESC, id LIMIT $2 OFFSET $3""", uid, limit, offset)
            rows = [dict(r, is_backup=False, acc_count=0, latency_ms=None) for r in rows]
        # proxy_url хранится зашифрованным. Расшифровываем для показа — но
        # МАСКИРУЕМ логин и пароль: экран печатает только хост (везде стоит
        # `(p.proxy_url||'').split('@').pop()`), а полный адрес с паролем
        # уходил клиенту просто потому, что так получилось. Выгрузка прокси
        # (proxy_export) маскирует его с тем же обоснованием — «не выгружаем
        # логин/пароль», — и docstring у _json_resp прямо обещает, что доступ
        # к прокси наружу не уйдёт. Обещание теперь выполняется и здесь.
        #
        # Единственное место, которому был нужен полный адрес, — проверка
        # сессии через выбранный прокси при импорте: экран брал URL из этого
        # ответа и отправлял его назад на сервер. Теперь сервер берёт адрес из
        # своего хранилища по proxy_id (см. services/session_importer.py).
        stability: dict[int, dict] = {}
        # Устойчивость прокси за неделю, прямо в строке списка. История
        # проверок есть и своя дверь у неё есть (🕘 pxHistory), но в списке
        # видно только нынешнее «жив/мёртв»: прокси, отваливающийся каждый
        # день на час, и надёжный выглядели одинаково, пока не ткнёшь в
        # каждый по очереди. А простой прокси — это простаивающие аккаунты,
        # целые сами по себе.
        #
        # Журнал проверок ОДИН — `proxy_quality_log`, тот же, что читает
        # экран истории, советчик и детектор аномалий. Второго источника
        # правды здесь не появляется: `proxy_health_log` рядом с ним писался
        # и не читался никем, и эта запись удалена (см. bot/handlers/
        # proxy_manager.py и tests/test_proxy_checks_have_one_journal.py).
        #
        # Своего owner_id у журнала нет, поэтому скоуп держит ПРИСОЕДИНЕНИЕ к
        # user_proxies внутри запроса — так же, как в proxy_history.
        # Считаем по показанной странице; fail-soft: отсутствие истории
        # значит «не знаю», и строка остаётся как была. Ноль проверок — тоже
        # «не знаю», а не «всё хорошо».
        if rows:
            try:
                hist = await pool.fetch(
                    """SELECT q.proxy_id,
                              COUNT(*) AS checks,
                              COUNT(*) FILTER (WHERE NOT q.success) AS fails,
                              MAX(q.latency_ms) AS worst_ms
                         FROM proxy_quality_log q
                         JOIN user_proxies up ON up.id = q.proxy_id
                        WHERE up.owner_id = $1 AND q.proxy_id = ANY($2::bigint[])
                          AND q.checked_at > NOW() - INTERVAL '7 days'
                        GROUP BY q.proxy_id""",
                    uid, [r["id"] for r in rows])
                for h in hist:
                    checks = int(h["checks"] or 0)
                    if not checks:
                        continue
                    fails = int(h["fails"] or 0)
                    stability[h["proxy_id"]] = {
                        "checks": checks,
                        "fails": fails,
                        # Доля успешных — целым процентом: «97,3%» здесь
                        # точность, которой нет.
                        "uptime": round(100 * (checks - fails) / checks),
                        "worst_ms": int(h["worst_ms"] or 0) or None,
                    }
            except Exception:
                log.debug("proxies: история проверок uid=%s", uid, exc_info=True)

        from services.proxy_hygiene import mask_proxy_url
        from services.token_vault import decrypt_token

        out = []
        for r in rows:
            d = dict(r)
            if d.get("proxy_url"):
                d["proxy_url"] = mask_proxy_url(decrypt_token(d["proxy_url"]))
            st = stability.get(d["id"])
            if st:
                d["stability"] = st
            out.append(d)
        # Счётчики — по ВСЕМУ парку, а не по странице: иначе плитки на экране
        # пула утверждали бы то, чего не проверяли.
        total = await _safe_count(
            pool, f"SELECT COUNT(*) FROM user_proxies WHERE owner_id=$1{_state}", uid)
        # Плитки экрана считают ВЕСЬ парк и при срезе тоже: «живых 3 из 500»
        # — это ответ, а «живых 3 из 3» — тавтология. Поэтому counts.total
        # остаётся числом всего парка, а total — числом в текущем срезе.
        park_total = total if not state else await _safe_count(
            pool, "SELECT COUNT(*) FROM user_proxies WHERE owner_id=$1", uid)
        counts = {"total": park_total}
        try:
            agg = await pool.fetchrow(
                """SELECT COUNT(*) FILTER (WHERE is_alive IS TRUE)  AS alive,
                          COUNT(*) FILTER (WHERE is_alive IS FALSE) AS dead,
                          COUNT(*) FILTER (WHERE is_alive IS NULL)  AS unchecked,
                          COUNT(*) FILTER (WHERE COALESCE(is_backup, FALSE)) AS backup,
                          AVG(latency_avg_ms) FILTER (WHERE latency_avg_ms > 0) AS avg_latency
                     FROM user_proxies WHERE owner_id=$1""", uid)
            if agg:
                counts.update({
                    "alive": int(agg["alive"] or 0),
                    "dead": int(agg["dead"] or 0),
                    "unchecked": int(agg["unchecked"] or 0),
                    "backup": int(agg["backup"] or 0),
                    "avg_latency": int(agg["avg_latency"]) if agg["avg_latency"] else None,
                })
        except Exception as exc:
            # Колонок могло не быть (лаг миграции) — тогда отдаём только total,
            # а фронт честно подпишет плитки «Показано», а не «Всего».
            log.warning("proxies uid=%d: агрегат недоступен: %s", uid, exc)
        # Масштаб массовых действий экрана — отдельным запросом, потому что
        # он считает НЕ прокси, а то, над чем операция реально работает.
        # Раньше кнопка «Переселить с мёртвых» носила число МЁРТВЫХ ПРОКСИ, а
        # переселяет она АККАУНТЫ, и только те, что сидят на прокси с
        # подтверждённым стриком отказов: при одном мёртвом прокси с десятью
        # аккаунтами кнопка обещала «1», при десяти мёртвых запасных без
        # единого аккаунта — «10» и не делала ничего. Чистка мёртвых точно так
        # же не трогает назначенные, а подпись называла всех мёртвых.
        try:
            from services.resource_selector import PROXY_DEAD_STREAK

            scale = await pool.fetchrow(
                """SELECT
                     (SELECT COUNT(*) FROM user_proxies up
                       WHERE up.owner_id=$1 AND up.is_alive IS FALSE
                         AND NOT EXISTS (SELECT 1 FROM tg_accounts a
                                         WHERE a.owner_id=$1 AND a.proxy_id=up.id)
                     ) AS dead_free,
                     (SELECT COUNT(*) FROM user_proxies up
                       WHERE up.owner_id=$1 AND up.is_alive IS FALSE
                         AND EXISTS (SELECT 1 FROM tg_accounts a
                                     WHERE a.owner_id=$1 AND a.proxy_id=up.id)
                     ) AS dead_assigned,
                     (SELECT COUNT(*) FROM tg_accounts a
                        JOIN user_proxies p ON p.id = a.proxy_id
                       WHERE a.owner_id=$1 AND a.is_active
                         AND p.is_alive IS FALSE
                         AND COALESCE(p.consecutive_failures,0) >= $2
                     ) AS evacuable,
                     (SELECT COUNT(*) FROM tg_accounts a
                       WHERE a.owner_id=$1 AND a.is_active
                         AND NOT COALESCE(a.in_operation, FALSE)
                     ) AS rotatable,
                     (SELECT COUNT(*) FROM user_proxies up
                       WHERE up.owner_id=$1 AND up.is_active
                         AND up.is_alive IS NOT FALSE
                     ) AS pool_live
                """, uid, PROXY_DEAD_STREAK)
            if scale:
                counts.update({k: int(scale[k] or 0) for k in (
                    "dead_free", "dead_assigned", "evacuable",
                    "rotatable", "pool_live")})
        except Exception as exc:
            # Фронт без этих чисел падает на прежние подписи без числа —
            # операция не блокируется отсутствием предпросмотра.
            log.warning("proxies uid=%d: масштаб действий недоступен: %s", uid, exc)
        return _json_resp({
            "proxies": out,
            "total": total,
            "state": state or "all",
            "counts": counts,
            "page": {"offset": offset, "limit": limit,
                     "has_more": offset + len(out) < total},
        })

    async def add_proxy(request: web.Request) -> web.Response:
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            body = await request.json()
        except Exception:
            return _err("Не удалось разобрать запрос")
        raw_proxy = (body.get("proxy_url") or "").strip()
        label = (body.get("label") or "").strip() or None
        if not raw_proxy:
            return _err("Нужен адрес прокси")
        # Форматы поставщиков без схемы (host:port:login:password и др.) —
        # в каноническую запись; протокол такой строки определяем рукопожатием.
        proxy_url = normalize_proxy_input(raw_proxy)
        detected = None
        # Единая валидация (паритет с import_proxies): длина, loopback, схема.
        _reason = _reject_proxy_reason(proxy_url)
        if _reason == "too_long":
            return _err("Строка прокси слишком длинная: максимум 500 символов")
        if _reason == "internal":
            return _err("Внутренние/loopback-адреса недопустимы")
        if _reason == "scheme":
            from services.proxy_format import ProxyFormatError, parse_proxy
            try:
                parse_proxy(raw_proxy)
            except ProxyFormatError as exc:
                return _err(f"{exc}. Примеры: socks5://login:pass@1.2.3.4:1080 "
                            "или 1.2.3.4:1080:login:pass")
            return _err("Поддерживаются прокси SOCKS5, SOCKS4 и HTTP")
        from services.security import proxy_url_is_public
        if not await proxy_url_is_public(proxy_url):
            return _err("Адрес прокси не найден или ведёт во внутреннюю сеть")
        if not proxy_input_has_scheme(raw_proxy):
            from services.proxy_format import detect_proxy_scheme
            detected = await detect_proxy_scheme(proxy_url, timeout=6.0, any_scheme=True)
            if detected.get("ok"):
                proxy_url = detected["url"]
        proxy_type = parse_proxy_type(proxy_url)
        try:
            # шифруем at-rest; дедуп по детерминированному proxy_fp (шифр недетерминирован)
            from services.token_vault import encrypt_token, proxy_fingerprint

            _fp = proxy_fingerprint(proxy_url)
            _enc = encrypt_token(proxy_url)
            try:
                row = await pool.fetchrow(
                    """INSERT INTO user_proxies(owner_id, label, proxy_url, proxy_type, proxy_fp)
                       VALUES($1,$2,$3,$4,$5)
                       ON CONFLICT(owner_id, proxy_fp) WHERE proxy_fp IS NOT NULL DO UPDATE
                       SET label=EXCLUDED.label RETURNING id""",
                    uid, label, _enc, proxy_type, _fp)
            except asyncpg.UndefinedColumnError:
                # proxy_fp ещё не мигрирован (лаг деплоя schema_v146) — фолбэк без него,
                # чтобы «добавить прокси» работало ВСЕГДА (без прокси не работает ничего).
                # Шифротекст уникален → дублей на UNIQUE(owner_id, proxy_url) не будет.
                row = await pool.fetchrow(
                    """INSERT INTO user_proxies(owner_id, label, proxy_url, proxy_type)
                       VALUES($1,$2,$3,$4) RETURNING id""",
                    uid, label, _enc, proxy_type)
            # Авто-определение страны прокси по его exit-IP. Без него geo_country
            # оставался пустым, и гео-подбор аккаунтов/прокси и проверка гео-бана
            # ботов не видели страну (её ставила только ручная кнопка в боте).
            # Best-effort: сбой/таймаут не роняет добавление (без прокси ничего не
            # работает) — страну тогда можно определить позже.
            geo_country = None
            try:
                from services.proxy_geo import detect_proxy_geo
                _geo = await detect_proxy_geo(proxy_url, timeout=8.0)
                geo_country = _geo.get("geo_country") or None
                if geo_country:
                    await pool.execute(
                        "UPDATE user_proxies SET geo_country=$1, geo_city=$2 "
                        "WHERE id=$3 AND owner_id=$4",
                        geo_country, _geo.get("geo_city"), row["id"], uid)
            except Exception:
                log.debug("add_proxy: авто-гео не удалось (не критично)")
            if detected is not None:
                # Результат рукопожатия — это и есть проверка живости.
                try:
                    await pool.execute(
                        "UPDATE user_proxies SET is_alive=$1, last_check=now() "
                        "WHERE id=$2 AND owner_id=$3",
                        bool(detected.get("ok")), row["id"], uid)
                except Exception:
                    log.warning("add_proxy: не записан итог проверки", exc_info=True)
            return _json_resp({
                "ok": True, "id": row["id"], "geo_country": geo_country,
                "proxy_type": proxy_type,
                "detected": (None if detected is None else {
                    "ok": bool(detected.get("ok")),
                    "scheme": detected.get("scheme"),
                    "latency_ms": detected.get("latency_ms"),
                    "error": (_owner_ru(detected["error"])
                              if detected.get("error") else None)}),
            })
        except Exception as e:
            log.exception("add_proxy uid=%d", uid)
            return _err(f"Не удалось добавить прокси: {str(e)[:120]}", 400)

    async def delete_proxy(request: web.Request) -> web.Response:
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            proxy_id = int(request.match_info["proxy_id"])
        except (KeyError, ValueError):
            return _err("Неверный идентификатор прокси", 400)
        try:
            from services import proxy_hygiene
            # Гард изоляции живёт в одной двери на весь продукт: FK
            # tg_accounts.proxy_id = ON DELETE SET NULL, и удалить назначенный
            # прокси значит молча обнулить proxy_id аккаунтов — они уйдут
            # напрямую со своего IP и получат AUTH_KEY_DUPLICATED.
            res = await proxy_hygiene.delete_proxy_safely(pool, uid, proxy_id)
            if not res.get("ok"):
                code = 409 if res.get("reason") == "assigned" else 404
                return _err(proxy_hygiene.delete_refusal_text(res), code)
            return _json_resp({"ok": True})
        except Exception as exc:
            log.exception("delete_proxy uid=%s proxy_id=%s", uid, proxy_id)
            return _owner_reason.response(exc, fallback="Не удалось удалить прокси")

    async def proxy_cleanup_dead(request: web.Request) -> web.Response:
        """Массово удалить подтверждённо-мёртвые (is_alive IS FALSE) НЕназначенные
        прокси. Назначенные и непроверенные не трогаем (изоляция). Read→delete."""
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            from services.proxy_hygiene import cleanup_dead_unassigned
            removed, skipped = await cleanup_dead_unassigned(pool, uid)
            return _json_resp({"ok": True, "removed": len(removed),
                               "skipped_assigned": int(skipped)})
        except Exception as exc:
            log.exception("proxy_cleanup_dead uid=%d", uid)
            return _owner_reason.response(exc)

    async def proxies_bulk(request: web.Request) -> web.Response:
        """Массовое действие над выбранными прокси.

        body: {op: delete|backup_on|backup_off|label, proxy_ids: [..], value?}
        Удаляются только не назначенные ни одному аккаунту (та же изоляция,
        что у одиночного удаления и чистки мёртвых): назначенные пропускаются
        и честно считаются в ответе."""
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            body = await request.json()
        except Exception:
            return _err("Не удалось разобрать запрос", 400)
        op = body.get("op")
        raw = body.get("proxy_ids")
        if not isinstance(raw, list) or not raw:
            return _err("Не выбран ни один прокси", 400)
        try:
            ids = list(dict.fromkeys(int(x) for x in raw))[:20000]
        except (TypeError, ValueError):
            return _err("Неверный идентификатор прокси", 400)
        try:
            if op == "delete":
                removed = await pool.fetch(
                    """DELETE FROM user_proxies up
                       WHERE up.owner_id=$1 AND up.id = ANY($2::bigint[])
                         AND NOT EXISTS (SELECT 1 FROM tg_accounts a
                                         WHERE a.owner_id=$1 AND a.proxy_id=up.id)
                       RETURNING id""", uid, ids)
                if removed:
                    from database.db import record_manual_action

                    await record_manual_action(
                        pool, uid, "proxies_bulk_delete",
                        target=",".join(str(r["id"]) for r in removed[:50]))
                return _json_resp({"ok": True, "count": len(removed),
                                   "skipped_assigned": len(ids) - len(removed)})
            if op in ("backup_on", "backup_off"):
                res = await pool.execute(
                    "UPDATE user_proxies SET is_backup=$1 WHERE owner_id=$2 AND id = ANY($3::bigint[])",
                    op == "backup_on", uid, ids)
                return _json_resp({"ok": True, "count": int(str(res).rsplit(" ", 1)[-1] or 0)})
            if op == "label":
                label = (validate_string(body.get("value"), max_len=64) or "").strip()
                res = await pool.execute(
                    "UPDATE user_proxies SET label=$1 WHERE owner_id=$2 AND id = ANY($3::bigint[])",
                    label or None, uid, ids)
                return _json_resp({"ok": True, "count": int(str(res).rsplit(" ", 1)[-1] or 0)})
            return _err("Неизвестное действие", 400)
        except Exception as exc:
            log.exception("proxies_bulk uid=%d op=%s", uid, op)
            return _owner_reason.response(exc)

    async def proxy_export(request: web.Request) -> web.Response:
        """Выгрузить список прокси (CSV/JSON) для аудита. Креды замаскированы —
        не выгружаем логин/пароль в файл. Показывает назначение и здоровье."""
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        fmt = request.query.get("format", "csv")
        try:
            from services import proxy_hygiene
            from services.token_vault import decrypt_token
            rows = await pool.fetch(
                """SELECT up.id, up.label, up.proxy_url, up.proxy_type, up.geo_country,
                          up.is_active, up.is_alive, up.last_check,
                          COALESCE(up.is_backup, FALSE) AS is_backup,
                          (SELECT COUNT(*) FROM tg_accounts a
                           WHERE a.owner_id=$1 AND a.proxy_id=up.id) AS assigned
                   FROM user_proxies up WHERE up.owner_id=$1 ORDER BY up.id""", uid)
            def _masked(enc):
                try:
                    return proxy_hygiene.mask_proxy_url(decrypt_token(enc))
                except Exception:
                    return proxy_hygiene.mask_proxy_url(enc)
            items = []
            for r in rows:
                items.append({
                    "id": r["id"], "label": r["label"] or "",
                    "url": _masked(r["proxy_url"]), "type": r["proxy_type"] or "",
                    "geo": r["geo_country"] or "", "active": bool(r["is_active"]),
                    "alive": (None if r["is_alive"] is None else bool(r["is_alive"])),
                    "last_check": str(r["last_check"] or ""), "backup": bool(r["is_backup"]),
                    "assigned": int(r["assigned"] or 0),
                })
            if fmt == "json":
                return _json_resp({"proxies": items})
            header = ["ID", "Метка", "URL (маска)", "Тип", "Гео", "Активен",
                      "Живой", "Проверен", "Резерв", "Назначен аккаунтам"]
            data = [[
                it["id"], it["label"], it["url"], it["type"], it["geo"],
                "да" if it["active"] else "нет",
                ("?" if it["alive"] is None else ("да" if it["alive"] else "нет")),
                it["last_check"], "да" if it["backup"] else "нет", it["assigned"],
            ] for it in items]
            return _csv_resp("proxies.csv", header, data)
        except Exception as exc:
            log.exception("proxy_export uid=%d", uid)
            return _owner_reason.response(exc)

    async def proxy_history(request: web.Request) -> web.Response:
        """История проверок ОДНОГО прокси: когда падал и насколько медленный.

        РАЗРЫВ, который это закрывает. Проверки прокси копятся с самого начала
        (`proxy_quality_log`, запись из бота и из фоновых проверок, хранится
        30 дней), и читали их только внутренние советчики — владельцу не было
        НИ ОДНОЙ двери. На экране прокси видно лишь нынешнее «жив/мёртв», и
        прокси, который отваливается через день на час, выглядел живым ровно
        так же, как надёжный. Решение «этот прокси пора менять» принять было
        нечем.

        Скоуп владельца: в `proxy_quality_log` нет `owner_id`, поэтому он
        берётся присоединением к `user_proxies` ВНУТРИ запроса, а не проверкой
        в обработчике. Отдельная проверка существования прокси ниже нужна
        ровно для того, чтобы отличить «чужой прокси» (404) от «своего, но
        ещё ни разу не проверенного» (пустая история).
        """
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            proxy_id = int(request.match_info["proxy_id"])
        except (KeyError, ValueError):
            return _err("Неверный идентификатор прокси", 400)
        own = await _safe_fetchrow(pool,
            "SELECT id FROM user_proxies WHERE id=$1 AND owner_id=$2", proxy_id, uid)
        if not own:
            return _err("Прокси не найден", 404)
        limit = _list_limit(request, 60, 500)
        offset = _list_offset(request)
        rows = await _safe_fetch(pool,
            """SELECT q.checked_at, q.success, q.latency_ms, q.error_msg
                 FROM proxy_quality_log q
                 JOIN user_proxies up ON up.id = q.proxy_id AND up.owner_id = $2
                WHERE q.proxy_id = $1
                ORDER BY q.checked_at DESC, q.id DESC
                LIMIT $3 OFFSET $4""", proxy_id, uid, limit, offset)
        # Свод считает ВСЯ таблица, а не показанная страница: «падал 14 раз из
        # 300» по шестидесяти строкам было бы неправдой.
        stat = await _safe_fetchrow(pool,
            """SELECT COUNT(*) AS checks,
                      COUNT(*) FILTER (WHERE NOT q.success) AS fails,
                      MAX(q.checked_at) AS last_at,
                      PERCENTILE_DISC(0.5) WITHIN GROUP (ORDER BY q.latency_ms)
                        FILTER (WHERE q.success AND q.latency_ms IS NOT NULL)
                        AS median_ms
                 FROM proxy_quality_log q
                 JOIN user_proxies up ON up.id = q.proxy_id AND up.owner_id = $2
                WHERE q.proxy_id = $1""", proxy_id, uid)
        checks = int(stat["checks"]) if stat and stat["checks"] is not None else None
        items = [{
            "checked_at": r["checked_at"].isoformat() if r["checked_at"] else None,
            "success": bool(r["success"]),
            "latency_ms": r["latency_ms"],
            # Текст ошибки сети владельцу читать нечем: переводим общей дверью.
            "error": _owner_ru(r["error_msg"] or "") if not r["success"] else None,
        } for r in (rows or [])]
        return _json_resp({
            "items": items,
            "total": checks,
            "fails": int(stat["fails"]) if stat and stat["fails"] is not None else None,
            "median_ms": int(stat["median_ms"]) if stat and stat["median_ms"] is not None else None,
            "last_at": (stat["last_at"].isoformat()
                        if stat and stat["last_at"] else None),
            "page": _page_meta(offset, limit, len(items), checks),
        })

    async def check_proxy(request: web.Request) -> web.Response:
        """Проверить живость прокси (probe → api.telegram.org), сохранить is_alive/last_check.
        Возможность test_proxy/check_proxy_health раньше была недоступна в UI."""
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            proxy_id = int(request.match_info["proxy_id"])
        except (KeyError, ValueError):
            return _err("Неверный идентификатор прокси", 400)
        row = await _safe_fetchrow(pool,
            "SELECT id, proxy_url FROM user_proxies WHERE id=$1 AND owner_id=$2", proxy_id, uid)
        if not row:
            return _err("Прокси не найден", 404)
        import time as _time
        from services.proxy_autodetect import (
            PROBE_TIMEOUT_S, heal_proxy_scheme, worth_rechecking)
        from services.proxy_selector import probe_proxy
        _t0 = _time.monotonic()
        res = await probe_proxy(row["proxy_url"])
        healed = None
        # Быстрый отказ по записанной схеме — повод перепроверить протокол:
        # HTTP-прокси, записанный как SOCKS5, иначе навсегда «мёртв».
        if not res.get("ok") and worth_rechecking(_time.monotonic() - _t0, PROBE_TIMEOUT_S):
            healed = await heal_proxy_scheme(pool, uid, proxy_id, row["proxy_url"])
            if healed:
                # heal_proxy_scheme уже записал is_alive=TRUE и новый протокол.
                return _json_resp({"ok": True, "alive": True,
                                   "latency_ms": healed.get("latency_ms"),
                                   "healed": healed, "error": ""})
        try:
            await pool.execute(
                "UPDATE user_proxies SET is_alive=$1, last_check=now() WHERE id=$2 AND owner_id=$3",
                bool(res.get("ok")), proxy_id, uid)
        except Exception:
            # log_exc_swallow в этом модуле не импортирован — обработчик ошибки сам
            # падал бы NameError, превращая штатный сбой записи в 500 и теряя
            # результат уже выполненной проверки прокси.
            log.warning("check_proxy persist failed proxy=%s", proxy_id, exc_info=True)
        return _json_resp({"ok": True, "alive": bool(res.get("ok")),
                           "latency_ms": res.get("latency_ms"),
                           "healed": None,
                           "error": _owner_ru(res.get("error") or "")})

    async def proxy_toggle_backup(request: web.Request) -> web.Response:
        """Пометить/снять прокси как резервный (is_backup) для failover."""
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            proxy_id = int(request.match_info["proxy_id"])
        except (KeyError, ValueError):
            return _err("Неверный идентификатор прокси", 400)
        row = await _safe_fetchrow(pool,
            "SELECT COALESCE(is_backup, FALSE) AS is_backup FROM user_proxies "
            "WHERE id=$1 AND owner_id=$2", proxy_id, uid)
        if row is None:
            return _err("Прокси не найден", 404)
        new_val = not bool(row["is_backup"])
        try:
            await pool.execute(
                "UPDATE user_proxies SET is_backup=$1 WHERE id=$2 AND owner_id=$3",
                new_val, proxy_id, uid)
        except Exception as e:
            log.exception("proxy_toggle_backup uid=%s proxy=%s", uid, proxy_id)
            return _err(f"Не удалось изменить: {str(e)[:120]}", 400)
        # Отвечаем тем, что лежит в базе: если прокси удалили в соседней
        # вкладке, UPDATE не тронул ничего, а экран показал бы метку.
        saved = await _safe_fetchrow(pool,
            "SELECT COALESCE(is_backup, FALSE) AS is_backup FROM user_proxies "
            "WHERE id=$1 AND owner_id=$2", proxy_id, uid)
        if saved is None:
            return _err("Прокси не найден — возможно, он удалён", 404)
        return _json_resp({"ok": True, "is_backup": bool(saved["is_backup"])})

    async def proxy_failover(request: web.Request) -> web.Response:
        """Failover: переназначить аккаунты с мёртвым прокси на живой резервный."""
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            from services.proxy_selector import failover_dead_proxies
            res = await asyncio.wait_for(failover_dead_proxies(pool, uid), timeout=180)
            return _json_resp({"ok": True, **res})
        except asyncio.TimeoutError:
            return _err("Проверка прокси заняла слишком долго — повторите", 400)
        except Exception as exc:
            log.exception("proxy_failover uid=%s", uid)
            return _owner_reason.response(exc)

    async def proxy_evacuate(request: web.Request) -> web.Response:
        """Переселить аккаунты с мёртвых прокси на живые.

        Сторож прокси просит «замените прокси или переназначьте аккаунты на
        рабочий», но единственное автоматическое переназначение (failover)
        берёт только прокси, заранее помеченные резервными. У пользователя,
        который просто держит несколько живых прокси, оно не делало ничего, и
        аккаунты стояли намертво. Здесь — переезд на наименее загруженный
        живой прокси; аккаунт на мёртвом прокси не делает ВООБЩЕ ничего,
        поэтому переезд лучше простоя даже ценой неполной изоляции — но об
        ухудшении изоляции мы говорим прямо.
        """
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        from services.proxy_balancer import (
            isolation_note, isolation_summary, plan_evacuation,
        )
        from services.resource_selector import PROXY_DEAD_STREAK

        stranded = await _safe_fetch(pool,
            """SELECT a.id FROM tg_accounts a
                 JOIN user_proxies p ON p.id = a.proxy_id
                WHERE a.owner_id=$1 AND a.is_active
                  AND p.is_alive IS FALSE
                  AND COALESCE(p.consecutive_failures,0) >= $2
                ORDER BY a.id""", uid, PROXY_DEAD_STREAK)
        acc_ids = [int(r["id"]) for r in (stranded or [])]
        if not acc_ids:
            return _json_resp({"ok": True, "moved": 0,
                               "note": "Аккаунтов на мёртвых прокси нет"})
        live = await _safe_fetch(pool,
            """SELECT p.id,
                      (SELECT COUNT(*) FROM tg_accounts a
                        WHERE a.proxy_id = p.id) AS used
                 FROM user_proxies p
                WHERE p.owner_id=$1 AND p.is_active
                  AND COALESCE(p.is_alive, TRUE) IS TRUE""", uid)
        loads = [(int(r["id"]), int(r["used"] or 0)) for r in (live or [])]
        prior = dict(loads)
        plan = plan_evacuation(acc_ids, loads)
        try:
            moved = await _apply_proxy_moves(pool, uid, plan["moves"])
        except Exception as exc:
            log.exception("proxy_evacuate: пакетный переезд не удался uid=%s", uid)
            return _owner_reason.response(exc, fallback="Не удалось переселить аккаунты")
        iso = isolation_summary([p for _a, p in plan["moves"]], prior)
        return _json_resp({
            "ok": True, "moved": moved,
            "stranded": len(plan["stranded"]),
            "isolation": iso,
            "isolation_note": isolation_note(iso),
            "note": (f"Переселено {moved} аккаунтов"
                     + (f"; {len(plan['stranded'])} остались без прокси — "
                        f"живых прокси не хватает" if plan["stranded"] else "")),
        })

    async def proxies_isolation_check(request: web.Request) -> web.Response:
        """Проверка уникальности IP: активные аккаунты, делящие один IP прокси
        (нарушение изоляции → риск бана), + аккаунты без прокси."""
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            from services.proxy_selector import audit_proxy_isolation
            return _json_resp(await audit_proxy_isolation(pool, uid))
        except Exception as exc:
            log.exception("proxies_isolation_check uid=%s", uid)
            return _owner_reason.response(exc)

    async def check_all_proxies(request: web.Request) -> web.Response:
        """Проверить все прокси владельца (ограниченная конкурентность)."""
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        return _json_resp(await _check_all_proxies_core(pool, uid))

    async def import_proxies(request: web.Request) -> web.Response:
        """Массовый импорт прокси: вставленный список (по одному на строку)."""
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            body = await request.json()
        except Exception:
            return _err("Не удалось разобрать запрос", 400)
        from services.token_vault import encrypt_token, proxy_fingerprint
        raw = validate_string(body.get("proxies"), max_len=50000) or ""
        cut_chars = max(0, len(str(body.get("proxies") or "")) - len(raw))

        # Валидация/нормализация — в чистой _collect_valid_proxies (тестируется),
        # затем ОДИН bulk-INSERT вместо N round-trip'ов (до 500 строк → до 500
        # запросов). Паритет с add_proxy: шифруем at-rest (encrypt_token) и дедуп
        # по детерминированному proxy_fp — иначе bulk-импорт клал креды прокси в
        # БД ПЛЕЙНТЕКСТОМ и не отсекал дубли, добавленные одиночно.
        purls, skipped, overflow = _collect_valid_proxies(raw)
        # Какие строки пришли со схемой. Канонизация её подставляет, поэтому
        # судим по исходной вставке: строка «host:port:…» без схемы в ней
        # встречается только в канонизированном виде.
        _explicit = _explicit_scheme_urls(raw)
        schemes = [p in _explicit for p in purls]
        if purls:
            from services.security import public_proxy_flags
            _ok = await public_proxy_flags(purls)
            skipped += _ok.count(False)
            schemes = [h for h, good in zip(schemes, _ok) if good]
            purls = [p for p, good in zip(purls, _ok) if good]
        # Строки без схемы: протокол — рукопожатием, в пределах бюджета ответа.
        # Не успевшие остаются SOCKS5 «не проверен» (is_alive NULL) — их
        # доведёт «Проверить» (она же исправит протокол, см. proxy_autodetect).
        schemeless = [p for p, had in zip(purls, schemes) if not had] if purls else []
        verdict: dict[str, bool] = {}
        detected_n = 0
        if schemeless:
            from services.proxy_autodetect import detect_schemes
            found = await detect_schemes(schemeless)
            remap = {}
            for src, res in found.items():
                if res.get("ok"):
                    remap[src] = res["url"]
                    verdict[res["url"]] = True
                    detected_n += 1
                else:
                    verdict[src] = False
            purls = [remap.get(p, p) for p in purls]
        encs = [encrypt_token(p) for p in purls]
        ptypes = [parse_proxy_type(p) for p in purls]
        fps = [proxy_fingerprint(p) for p in purls]

        added = 0
        if encs:
            try:
                rows = await pool.fetch(
                    """INSERT INTO user_proxies(owner_id, proxy_url, proxy_type, proxy_fp)
                       SELECT $1, u.enc, u.ptype, u.fp
                       FROM unnest($2::text[], $3::text[], $4::text[]) AS u(enc, ptype, fp)
                       ON CONFLICT(owner_id, proxy_fp) WHERE proxy_fp IS NOT NULL DO NOTHING
                       RETURNING id""",
                    uid, encs, ptypes, fps)
                added = len(rows)
            except asyncpg.UndefinedColumnError:
                # proxy_fp ещё не мигрирован (лаг деплоя schema_v146) — фолбэк без
                # него, как в add_proxy. Шифротекст недетерминирован, поэтому
                # ON CONFLICT(proxy_url) дубли не отсечёт, но импорт не упадёт.
                rows = await pool.fetch(
                    """INSERT INTO user_proxies(owner_id, proxy_url, proxy_type)
                       SELECT $1, u.enc, u.ptype
                       FROM unnest($2::text[], $3::text[]) AS u(enc, ptype)
                       ON CONFLICT(owner_id, proxy_url) DO NOTHING
                       RETURNING id""",
                    uid, encs, ptypes)
                added = len(rows)

        if verdict and added:
            # Итог рукопожатия записываем только новым строкам (RETURNING id),
            # не трогая прокси, которые у владельца уже были.
            try:
                new_ids = [int(r["id"]) for r in rows]
                await pool.execute(
                    """UPDATE user_proxies up SET is_alive=v.alive, last_check=now()
                         FROM unnest($2::text[], $3::bool[]) AS v(fp, alive)
                        WHERE up.owner_id=$1 AND up.proxy_fp=v.fp
                          AND up.id = ANY($4::bigint[])""",
                    uid, [proxy_fingerprint(u) for u in verdict],
                    list(verdict.values()), new_ids)
            except Exception:
                log.warning("import_proxies: итог проверки не записан", exc_info=True)
        duplicates = len(encs) - added   # прошли валидацию, но уже были в пуле
        # `overflow` — строки за потолком пачки, `cut_chars` — хвост, который
        # отрезал validate_string. Раньше ни то, ни другое не называлось, а
        # экран ещё и очищал поле: вставленное за потолком пропадало совсем.
        return _json_resp({"ok": True, "added": added, "skipped": skipped,
                           "duplicates": duplicates, "overflow": overflow,
                           "cut_chars": cut_chars,
                           "detected": detected_n,
                           "unanswered": sum(1 for v in verdict.values() if not v),
                           "unchecked": max(0, len(schemeless) - len(verdict)),
                           "batch": PROXY_IMPORT_BATCH})

    async def proxy_stats(request: web.Request) -> web.Response:
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            from services import account_manager as _am, proxy_hygiene
            from services.token_vault import decrypt_token
            rows = await pool.fetch(
                """SELECT up.id, up.label, up.proxy_url, up.geo_country, up.is_active,
                          up.is_alive, up.last_check,
                          (SELECT COUNT(*) FROM tg_accounts a
                           WHERE a.owner_id=$1 AND a.proxy_id=up.id) AS assigned
                   FROM user_proxies up WHERE up.owner_id=$1 ORDER BY up.id""",
                uid,
            )
            stats = []
            for r in rows:
                # runtime-статы keyed по СТРОКЕ proxy_url из БД (тот же шифротекст
                # используется в test_proxy → ключи совпадают); в UI показываем
                # МАСКИРОВАННЫЙ расшифрованный url, а не сырой ENC:-шифротекст.
                s = _am.get_proxy_stats(r["proxy_url"])
                try:
                    disp = proxy_hygiene.mask_proxy_url(decrypt_token(r["proxy_url"]))
                except Exception:
                    disp = proxy_hygiene.mask_proxy_url(r["proxy_url"])
                stats.append({
                    "id": r["id"],
                    "label": r["label"] or "",
                    "url": disp,
                    "geo": r["geo_country"],
                    "active": bool(r["is_active"]),
                    "alive": (None if r["is_alive"] is None else bool(r["is_alive"])),
                    "last_check": str(r["last_check"] or ""),
                    "assigned": int(r["assigned"] or 0),
                    **s,
                })
            return _json_resp({"proxies": stats})
        except Exception as exc:
            log.exception("proxy_stats uid=%s", uid)
            return _owner_reason.response(exc)

    async def proxy_outages_route(request: web.Request) -> web.Response:
        """Какие прокси падают чаще всего. Только чтение.

        РАЗРЫВ. Простой флота из-за прокси считался одним числом на всю сеть, а
        экран прокси показывал только «жив/мёртв СЕЙЧАС»: прокси, падавший шесть
        раз за месяц и поднявшийся к утру, выглядел здоровым. Действие у
        владельца одно — заменить тот самый прокси, и он не знал какой.
        """
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        try:
            days = max(1, min(90, int(request.query.get("days") or 30)))
        except (TypeError, ValueError):
            days = 30
        try:
            from services import proxy_hygiene
            from services.account_survival import (
                fetch_proxy_downtime, proxy_downtime_by_proxy,
            )
            from services.token_vault import decrypt_token

            rows = await proxy_downtime_by_proxy(pool, uid, days=days)
            total = await fetch_proxy_downtime(pool, uid)
        except Exception as exc:
            log.exception("proxy_outages uid=%s", uid)
            return _owner_reason.response(
                exc, fallback="Не удалось прочитать историю падений прокси.")
        for r in rows:
            raw = r.pop("proxy_url", "")
            if r.get("gone"):
                r["url"] = ""
                continue
            try:
                r["url"] = proxy_hygiene.mask_proxy_url(decrypt_token(raw))
            except Exception:
                # Расшифровать не вышло — маскируем как есть: показать
                # шифротекст владельцу нельзя, а строку терять незачем.
                r["url"] = proxy_hygiene.mask_proxy_url(raw)
        return _json_resp({
            "rows": rows,
            "days": days,
            "total": total,
            "note": ("Часы простоя считаются как «аккаунт × час»: аккаунты "
                     "стояли из-за прокси, а не из-за себя."),
        })

    async def budget_radar(request: web.Request) -> web.Response:
        """Куда уходят деньги флота: прокси, которые не окупаются.

        РАЗРЫВ. `services/budget_radar` считает утечки бюджета (прокси без
        аккаунтов, прокси с одними мёртвыми аккаунтами, подтверждённо мёртвый
        прокси с живым аккаунтом на нём, простаивающие связки) и сгоревшие
        регистрации — и дверь к нему была ТОЛЬКО в Telegram-боте
        (`bot/handlers/budget_radar.py`). В мини-аппе, где владелец и управляет
        прокси, этого отчёта не было: экран показывал парк и его состояние, но
        не говорил, за что из этого платят напрасно.

        Утечки отдаются страницами: у владельца с сотней прокси их бывает
        десятки, а в ответ движок кладёт весь список сразу.
        """
        uid = _get_uid(request)
        if not uid:
            return _err("Unauthorized", 401)
        limit = _list_limit(request, 20, 200)
        offset = _list_offset(request)
        try:
            from services import budget_radar as _br
            report = await _br.scan(pool, uid)
        except Exception as exc:
            log.exception("budget_radar uid=%d", uid)
            return _owner_reason.response(exc, fallback="Не удалось посчитать экономику флота")
        leaks = list(report.get("leaks") or [])
        total = len(leaks)
        page = leaks[offset:offset + limit]
        # Итоги (`monthly_waste`, `by_kind`, `burned`) считаются по ВСЕМУ
        # списку, а не по показанной странице: иначе «теряете 1200 ₽ в месяц»
        # менялось бы от того, долистал ли владелец до конца.
        return _json_resp({**report,
                           "leaks": page,
                           "leak_count": total,
                           "page": _page_meta(offset, limit, len(page), total)})

    app.router.add_get("/api/miniapp/budget_radar", budget_radar)
    app.router.add_get("/api/miniapp/proxies", proxies)
    app.router.add_post("/api/miniapp/proxy", add_proxy)
    app.router.add_post("/api/miniapp/proxy/cleanup_dead", proxy_cleanup_dead)
    app.router.add_post("/api/miniapp/proxy/rotate", rotate_proxies)
    app.router.add_get("/api/miniapp/proxy/export", proxy_export)
    app.router.add_delete("/api/miniapp/proxy/{proxy_id}", delete_proxy)
    app.router.add_get("/api/miniapp/proxy/{proxy_id}/history", proxy_history)
    app.router.add_post("/api/miniapp/proxy/{proxy_id}/check", check_proxy)
    app.router.add_post("/api/miniapp/proxy/{proxy_id}/backup", proxy_toggle_backup)
    app.router.add_post("/api/miniapp/proxy/failover", proxy_failover)
    app.router.add_post("/api/miniapp/proxy/evacuate", proxy_evacuate)
    app.router.add_post("/api/miniapp/proxies/check_all", check_all_proxies)
    app.router.add_get("/api/miniapp/proxies/isolation_check", proxies_isolation_check)
    app.router.add_post("/api/miniapp/proxies/import", import_proxies)
    app.router.add_post("/api/miniapp/proxies/bulk", proxies_bulk)
    app.router.add_get("/api/miniapp/proxy_stats", proxy_stats)
    app.router.add_get("/api/miniapp/proxy_outages", proxy_outages_route)

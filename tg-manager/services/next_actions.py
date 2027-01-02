"""Copilot «Что делать дальше» — контекстные подсказки следующих действий.

Закрывает жалобу пользователей: «система не предлагает дальнейшие возможности
основываясь на прежних действиях... приходится переключаться между разделами».

Движок читает РЕАЛЬНОЕ состояние владельца (аккаунты, прокси, операции, боты,
подписчики, воронки, авто-ответы, экосистемы, собранная аудитория) и его
последние операции из `operation_queue`, затем выдаёт приоритезированный список
конкретных следующих шагов. Каждый шаг несёт ссылку в нужный раздел мини-аппа
(`nav` — вкладка, `fn` — глобальная JS-функция открытия экрана), поэтому
пользователю не нужно искать раздел вручную.

Только реальные данные и реальные таблицы — никаких выдуманных метрик
(см. tg-manager/CLAUDE.md, ловушки #1/#3).

Кроме подсказок по системе есть подсказки по ЛЮДЯМ (contact_suggestions):
«3 горячих ждут ответа больше часа», «5 постоянных клиентов пропустили свой
ритм покупок» — из «Входящих» (services/unified_inbox) и прогноза покупок
(services/ai_predict).

Копайлот учится на реакциях владельца (copilot_feedback, schema_v281):
«открыл» и «применил» поднимают подсказку, «отложил» — опускает и прячет её
на срок `snooze_hours` на всех устройствах (rank_with_feedback).
"""

from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timedelta, timezone

import asyncpg
from bot.utils.fmt import plural

log = logging.getLogger(__name__)

# Порог «холодного»/рискового аккаунта по trust_score. Новые аккаунты имеют
# trust_score=NULL → COALESCE(...,1.0), поэтому под порог попадают только реально
# просевшие по доверию аккаунты, а не свежедобавленные (как в dashboard KPI).
_LOW_TRUST = 0.5


async def _fv(pool: asyncpg.Pool, q: str, *args):
    """fetchval, который не роняет весь копайлот из-за одной битой таблицы."""
    try:
        return await pool.fetchval(q, *args)
    except Exception as e:  # pragma: no cover - защита от рассинхрона схемы
        log.debug("next_actions fetchval failed: %s", e)
        return None


async def _fr(pool: asyncpg.Pool, q: str, *args):
    try:
        return await pool.fetch(q, *args)
    except Exception as e:  # pragma: no cover
        log.debug("next_actions fetch failed: %s", e)
        return []


# Счётчики, у которых «не прочитали» нельзя приравнивать к нулю: по нулю
# строится подсказка «подключите», а не «всё спокойно».
_UNKNOWN_IS_NONE = frozenset({"vault_conn", "vault_conn_off"})


# Счётчики состояния владельца: ключ → запрос. $1 — владелец, $2 — порог доверия.
_COUNTERS: tuple[tuple[str, str], ...] = (
    ("acc_active",
     "SELECT COUNT(*) FROM tg_accounts WHERE owner_id=$1 AND is_active=true"),
    ("acc_low_trust",
     "SELECT COUNT(*) FROM tg_accounts WHERE owner_id=$1 AND is_active=true AND COALESCE(trust_score, 1.0) < $2"),
    ("acc_no_proxy",
     "SELECT COUNT(*) FROM tg_accounts WHERE owner_id=$1 AND is_active=true AND proxy_id IS NULL"),
    ("acc_expired",
     "SELECT COUNT(*) FROM tg_accounts WHERE owner_id=$1 AND is_active=true AND acc_status='session_expired'"),
    ("proxies_total",
     "SELECT COUNT(*) FROM user_proxies WHERE owner_id=$1"),
    ("proxies_dead",
     "SELECT COUNT(*) FROM user_proxies WHERE owner_id=$1 AND is_alive=false AND last_check IS NOT NULL"),
    ("ops_failed_24h",
     "SELECT COUNT(*) FROM operation_queue WHERE owner_id=$1 AND status='failed' AND created_at > NOW() - INTERVAL '24 hours'"),
    ("ops_pending",
     "SELECT COUNT(*) FROM operation_queue WHERE owner_id=$1 AND status='pending'"),
    ("bots",
     "SELECT COUNT(*) FROM managed_bots WHERE added_by=$1"),
    # Найденные на флоте, но ещё не подключённые боты. Без этого «0 ботов»
    # при живом флоте вело только в парсер, хотя боты могли уже существовать
    # на самих аккаунтах и их достаточно подключить.
    ("bots_discovered_pending",
     "SELECT COUNT(*) FROM discovered_bots WHERE owner_id=$1 AND linked_bot_id IS NULL"),
    # Массив ботов владельца, а не JOIN managed_bots: с JOIN Postgres
    # шёл полным проходом по bot_users всей платформы.
    ("subscribers",
     "SELECT COUNT(DISTINCT bu.user_id) FROM bot_users bu WHERE bu.bot_id = ANY(ARRAY(SELECT bot_id FROM managed_bots WHERE added_by=$1)) AND bu.is_active=true"),
    ("dm_running",
     "SELECT COUNT(*) FROM dm_campaigns WHERE owner_id=$1 AND status='running'"),
    ("funnels",
     "SELECT COUNT(*) FROM funnels f JOIN managed_bots mb ON mb.bot_id=f.bot_id WHERE mb.added_by=$1"),
    ("auto_rules",
     "SELECT COUNT(*) FROM automation_rules ar JOIN managed_bots mb ON mb.bot_id=ar.bot_id WHERE mb.added_by=$1 AND ar.is_active=true"),
    ("channels",
     "SELECT COUNT(*) FROM managed_channels WHERE owner_id=$1"),
    ("channels_silent",
     "SELECT COUNT(*) FROM managed_channels WHERE owner_id=$1 AND last_post_at IS NOT NULL AND last_post_at < NOW() - INTERVAL '7 days'"),
    ("ecosystems",
     "SELECT COUNT(*) FROM ecosystems WHERE owner_id=$1"),
    ("parsed_recent",
     "SELECT COUNT(*) FROM parsed_audiences WHERE owner_id=$1 AND parsed_at > NOW() - INTERVAL '7 days'"),
    # ── Общие папки (chatlist_folders) ────────────────────────────────
    ("folders_total",
     "SELECT COUNT(*) FROM chatlist_folders WHERE owner_id=$1"),
    # Папка без ссылки — мёртвый артефакт: экспорт сессией не удался или
    # завис в draft. Окно в 10 минут отсекает те, что создаются прямо сейчас.
    ("folders_no_link",
     "SELECT COUNT(*) FROM chatlist_folders WHERE owner_id=$1 AND invite_link IS NULL AND created_at < NOW() - INTERVAL '10 minutes'"),
    # ── Связки (network_builder) ──────────────────────────────────────
    ("nets_total",
     "SELECT COUNT(*) FROM network_instances WHERE owner_id=$1"),
    ("nets_empty",
     "SELECT COUNT(*) FROM network_instances i WHERE i.owner_id=$1 AND NOT EXISTS (SELECT 1 FROM network_nodes n WHERE n.instance_id=i.id)"),
    # Узлы в 'pending' = связка нарисована, но не развёрнута: каналы/чаты
    # ещё не созданы и админки не назначены.
    ("net_nodes_pending",
     "SELECT COUNT(*) FROM network_nodes n JOIN network_instances i ON i.id=n.instance_id WHERE i.owner_id=$1 AND COALESCE(n.status,'pending')='pending'"),
    # ── Хранилище (Vault) ─────────────────────────────────────────────
    ("vault_conn",
     "SELECT COUNT(*) FROM business_connections WHERE owner_id=$1 AND is_enabled=true"),
    ("vault_conn_off",
     "SELECT COUNT(*) FROM business_connections WHERE owner_id=$1 AND is_enabled=false"),
    ("vault_rules",
     "SELECT COUNT(*) FROM vault_intent_rules WHERE owner_id=$1 AND is_active=true"),
    ("vault_intents_7d",
     "SELECT COUNT(*) FROM vault_intent_hits WHERE owner_id=$1 AND created_at > NOW() - INTERVAL '7 days'"),
)


async def _counters_in_one_query(pool: asyncpg.Pool, uid: int) -> dict | None:
    """Все счётчики _COUNTERS одним SELECT; None — если общий запрос не прошёл."""
    sql = "SELECT " + ", ".join(f"({q}) AS {k}" for k, q in _COUNTERS)
    try:
        row = await pool.fetchrow(sql, uid, _LOW_TRUST)
    except Exception as e:
        log.warning("next_actions: общий запрос счётчиков не прошёл (%s) — по одному",
                    type(e).__name__)
        return None
    if row is None:
        return None
    return {k: row[k] for k, _ in _COUNTERS}


async def _counters_one_by_one(pool: asyncpg.Pool, uid: int) -> dict:
    """Запасной путь: по запросу на счётчик, битая таблица гасит только свой."""
    out = {}
    for k, q in _COUNTERS:
        args = (uid, _LOW_TRUST) if "$2" in q else (uid,)
        out[k] = await _fv(pool, q, *args)
    return out


async def _gather_state(pool: asyncpg.Pool, uid: int) -> dict:
    """Собирает состояние владельца: счётчики одним запросом, плюс последние операции."""
    # Счётчики — ОДНИМ запросом на одном соединении. Раньше это были 27
    # отдельных запросов через gather: при пуле в 20 соединений одна ручка
    # занимала его целиком, и остальные экраны, которые мини-апп грузит
    # одновременно при открытии, стояли в очереди за соединением (прод-лог
    # 13.12.2026: next_actions 5–14 с, соседние ручки по 4–10 с).
    # Сбой общего запроса (рассинхрон схемы) — старый путь по одному запросу,
    # где битая таблица гасит только свой счётчик.
    counts = await _counters_in_one_query(pool, uid)
    if counts is None:
        counts = await _counters_one_by_one(pool, uid)
    q = {
        "recent_ops": _fr(
            pool,
            "SELECT op_type, status FROM operation_queue WHERE owner_id=$1 "
            "ORDER BY created_at DESC LIMIT 10",
            uid,
        ),
    }
    keys = list(counts.keys()) + list(q.keys())
    res = list(counts.values()) + list(await asyncio.gather(*q.values(), return_exceptions=True))
    out: dict = {}
    for k, v in zip(keys, res):
        if k in _UNKNOWN_IS_NONE and (v is None or isinstance(v, Exception)):
            # COUNT(*) не бывает NULL: None — это сбой чтения. Ноль здесь
            # утверждал бы «Хранилище не подключено» и звал бы подключить того,
            # у кого оно работает.
            out[k] = None
        elif isinstance(v, Exception):
            out[k] = 0 if k != "recent_ops" else []
        elif k == "recent_ops":
            out[k] = [dict(r) for r in (v or [])]
        else:
            out[k] = int(v or 0)
    # Цель из онбординга: тому, кто выбрал «продавать через бота», аккаунты
    # не нужны, и первым шагом ему положен бот, а не импорт сессии.
    try:
        from services.onboarding import load_goal
        out["goal"] = await load_goal(pool, uid)
    except Exception:
        out["goal"] = None
    return out


def _recent_op_types(state: dict) -> set[str]:
    return {
        (r.get("op_type") or "").lower()
        for r in state.get("recent_ops", [])
        if r.get("op_type")
    }


def _any_match(op_types: set[str], *needles: str) -> bool:
    return any(any(n in ot for n in needles) for ot in op_types)


def build_suggestions(state: dict) -> list[dict]:
    """Чистая функция: состояние → приоритезированные подсказки. Без БД —
    тестируется напрямую. Каждая подсказка: id, priority, icon, title, reason,
    cta, nav (вкладка|None), fn (JS-функция открытия|None)."""
    s: list[dict] = []
    acc = state.get("acc_active", 0)
    op_types = _recent_op_types(state)

    # 0. Совсем пустой аккаунт — первый шаг онбординга. Раньше «Добавьте первый
    # аккаунт» вставал наверх на КАЖДОЙ вкладке у всех, в том числе у того, кто
    # выбрал цель «продавать через бота» и уже подключил бота: аккаунты ему не
    # нужны. Теперь у такой цели первый шаг — бот, а баннер про аккаунты не
    # показывается.
    goal = state.get("goal")
    if acc == 0 and goal == "sell_bot":
        if not state.get("bots", 0):
            s.append(
                {
                    "id": "open_first_shop",
                    "priority": 100,
                    "icon": "🛍",
                    "title": "Откройте магазин из своего канала",
                    "reason": "Пришлите боту ссылку на канал или прайс: витрина соберётся сама, "
                    "свой бот не нужен.",
                    "cta": "Открыть магазин",
                    "nav": "bots",
                    "fn": "openShopInBot",
                }
            )
    elif acc == 0:
        s.append(
            {
                "id": "add_first_account",
                "priority": 100,
                "icon": "📱",
                "title": "Добавьте первый аккаунт",
                "reason": "Без Telegram-аккаунтов недоступны массовые операции — "
                "начните с импорта сессии или авторегистрации.",
                "cta": "Добавить аккаунт",
                "nav": "accounts",
                "fn": None,
            }
        )
        # На пустом аккаунте остальные подсказки бессмысленны — но всё же
        # подскажем собрать аудиторию, если есть боты.

    # 1. Упавшие операции за сутки — разобрать причины (наивысший приоритет
    #    среди «рабочих», т.к. это прямая жалоба «падения операций»).
    if state.get("ops_failed_24h", 0) > 0:
        n = state["ops_failed_24h"]
        s.append(
            {
                "id": "review_failed_ops",
                "apply": "Перезапустить упавшие",
                "priority": 96,
                "icon": "❌",
                "title": f"Разберите {n} {plural(n, 'упавшую операцию', 'упавшие операции', 'упавших операций')} за сутки",
                "reason": "Операции завершились ошибкой — откройте журнал, чтобы "
                "увидеть причину и перезапустить.",
                "cta": "Открыть операции",
                "nav": None,
                "fn": "openOps",
            }
        )

    # 2. КОНТЕКСТ: недавно собрали аудиторию → следующий логичный шаг — инвайт
    #    (ровно «дальнейшие возможности на основе прежних действий»).
    if state.get("parsed_recent", 0) > 0 and acc > 0:
        prio = 90 if not _any_match(op_types, "invite") else 60
        s.append(
            {
                "id": "invite_parsed_audience",
                "priority": prio,
                "icon": "🎯",
                "title": "Пригласите собранную аудиторию",
                "reason": f"За неделю собрано {state['parsed_recent']} контактов — "
                "запустите массовый инвайт в ваш канал или группу.",
                "cta": "Открыть инвайт",
                "nav": None,
                "fn": "openMassInvite",
            }
        )

    # 2.5. Сессии устарели (AuthKeyUnregistered при синке контактов и т.п.) — релог.
    #      Критично: пока не переавторизовать, операции с этими аккаунтами падают.
    if state.get("acc_expired", 0) > 0:
        n = state["acc_expired"]
        s.append(
            {
                "id": "relog_expired",
                "priority": 94,
                "icon": "🔑",
                "title": f"Переавторизуйте {n} {plural(n, 'аккаунт', 'аккаунта', 'аккаунтов')}",
                "reason": "Сессии устарели — Telegram не признаёт ключ авторизации. "
                "Пока не сделаете релог, операции с этими аккаунтами будут падать.",
                "cta": "Открыть аккаунты",
                "nav": "accounts",
                "fn": None,
            }
        )

    # 3. Аккаунты без прокси — риск для изоляции (продукт про anti-detection).
    if state.get("acc_no_proxy", 0) > 0 and state.get("proxies_total", 0) >= 0:
        n = state["acc_no_proxy"]
        s.append(
            {
                "id": "assign_proxies",
                "apply": "Назначить прокси",
                "priority": 85,
                "icon": "🛡️",
                "title": f"Назначьте прокси {n} {plural(n, 'аккаунту', 'аккаунтам', 'аккаунтам')}",
                "reason": "Аккаунты без выделенного IP делят отпечаток — это главный "
                "сигнал для бана. Назначьте прокси для изоляции.",
                "cta": "Открыть прокси",
                "nav": None,
                "fn": "openProxies",
            }
        )

    # 4. Мёртвые прокси — заменить.
    if state.get("proxies_dead", 0) > 0:
        n = state["proxies_dead"]
        s.append(
            {
                "id": "replace_dead_proxies",
                "apply": "Проверить все прокси",
                "priority": 83,
                "icon": "🔌",
                "title": f"{n} прокси {plural(n, 'не отвечает', 'не отвечают', 'не отвечают')}",
                "reason": "Проверка показала мёртвые прокси — замените их, иначе "
                "операции на этих IP будут падать.",
                "cta": "Проверить пул",
                "nav": None,
                "fn": "openProxyPool",
            }
        )

    # 5. Холодные/просевшие аккаунты — прогрев.
    if state.get("acc_low_trust", 0) > 0:
        n = state["acc_low_trust"]
        s.append(
            {
                "id": "warmup_cold_accounts",
                "apply": "Прогреть все",
                "priority": 78,
                "icon": "🔥",
                "title": f"Прогрейте {n} {plural(n, 'рисковый аккаунт', 'рисковых аккаунта', 'рисковых аккаунтов')}",
                "reason": "У аккаунтов просело доверие — прогрев имитирует живое "
                "поведение и снижает риск блокировки.",
                "cta": "Открыть прогрев",
                "nav": None,
                "fn": "openWarmup",
            }
        )

    # 6. Есть подписчики, но ни одной активной рассылки — деньги на столе.
    if (
        state.get("bots", 0) > 0
        and state.get("subscribers", 0) > 0
        and state.get("dm_running", 0) == 0
    ):
        s.append(
            {
                "id": "reach_subscribers",
                "priority": 72,
                "icon": "📨",
                "title": "Запустите рассылку по подписчикам",
                "reason": f"У вас {state['subscribers']} подписчиков и нет активных "
                "рассылок — вовлеките их сообщением или воронкой.",
                "cta": "Создать рассылку",
                "nav": None,
                "fn": "openBotBroadcast",
            }
        )

    # 7. Есть боты, но нет воронок — автоматизация работает без участия.
    if state.get("bots", 0) > 0 and state.get("funnels", 0) == 0:
        s.append(
            {
                "id": "setup_funnel",
                "priority": 62,
                "icon": "🔄",
                "title": "Настройте авто-воронку",
                "reason": "Воронка ведёт нового подписчика по цепочке сообщений "
                "автоматически — работает 24/7 без вашего участия.",
                "cta": "Создать воронку",
                "nav": None,
                "fn": "openAutoFunnels",
            }
        )

    # 8. Есть боты, но нет авто-ответов.
    if state.get("bots", 0) > 0 and state.get("auto_rules", 0) == 0:
        s.append(
            {
                "id": "setup_autoresponder",
                "priority": 58,
                "icon": "🤖",
                "title": "Включите авто-ответы",
                "reason": "Авто-ответы реагируют на сообщения и ключевые слова "
                "мгновенно, даже когда вы офлайн.",
                "cta": "Настроить авто-ответы",
                "nav": None,
                "fn": "openArScreen",
            }
        )

    # 9. Несколько каналов, но не объединены в экосистему.
    # КОНТЕКСТ: каналы постили, но замолчали 7+ дн. — теряют охваты/вовлечённость.
    # Только для «затихших» (last_post_at был), не для только что добавленных.
    if state.get("channels_silent", 0) > 0:
        n = state["channels_silent"]
        s.append(
            {
                "id": "revive_silent_channels",
                "priority": 55,
                "icon": "🔔",
                "title": f"{n} {plural(n, 'канал замолчал', 'канала замолчали', 'каналов замолчали')} на неделю",
                "reason": "Каналы без новых постов теряют охваты и вовлечённость — "
                "алгоритм реже показывает. Опубликуйте пост или включите автопостинг.",
                "cta": "Открыть каналы",
                "nav": None,
                "fn": "openChannels",
            }
        )

    if state.get("channels", 0) >= 2 and state.get("ecosystems", 0) == 0:
        s.append(
            {
                "id": "build_ecosystem",
                "apply": "Создать из каналов",
                "priority": 52,
                "icon": "🌐",
                "title": f"Объедините {state['channels']} {plural(state['channels'], 'канал', 'канала', 'каналов')} в экосистему",
                "reason": "Экосистема показывает здоровье, риски и связи всех "
                "ресурсов в одном месте — не нужно проверять каждый по отдельности.",
                "cta": "Открыть экосистемы",
                "nav": None,
                "fn": "openEcosystems",
            }
        )

    # 9b. Найдены боты на флоте, но не подключены — самый короткий путь к
    # рабочим ботам: они уже существуют, осталось забрать токены у BotFather.
    _disc = state.get("bots_discovered_pending", 0)
    if _disc > 0:
        s.append(
            {
                "id": "connect_discovered_bots",
                "priority": 82,
                "icon": "🔌",
                "title": f"Подключите {_disc} {plural(_disc, 'найденного бота', 'найденных ботов', 'найденных ботов')}",
                "reason": "Эти боты уже есть на ваших аккаунтах — Infragram заберёт "
                "их токены у @BotFather, и ими можно будет управлять.",
                "cta": "Подключить",
                "nav": None,
                "fn": "connectDiscoveredBots",
            }
        )

    # 9c. Флот есть, ботов нет и скан ещё не находил — боты могли быть созданы
    # с этих же аккаунтов, а прежняя подсказка вела в парсер мимо этого пути.
    if acc > 0 and state.get("bots", 0) == 0 and _disc == 0:
        s.append(
            {
                "id": "scan_fleet_bots",
                "priority": 70,
                "icon": "🔍",
                "title": "Проверьте флот на ботов",
                "reason": f"У вас {acc} аккаунтов и ни одного подключённого бота. "
                "Боты, созданные с этих аккаунтов, находятся сканом через @BotFather.",
                "cta": "Найти на флоте",
                "nav": None,
                "fn": "scanFleetBots",
            }
        )

    # 10. Есть аккаунты, но пусто по аудитории/ботам — предложить сбор аудитории.
    if (
        acc > 0
        and state.get("bots", 0) == 0
        and state.get("subscribers", 0) == 0
        and state.get("parsed_recent", 0) == 0
    ):
        s.append(
            {
                "id": "collect_audience",
                "priority": 48,
                "icon": "🧲",
                "title": "Соберите первую аудиторию",
                "reason": "Спарсите участников тематических чатов и каналов — это "
                "основа для инвайтов и рассылок.",
                "cta": "Открыть парсер",
                "nav": None,
                "fn": "openParser",
            }
        )

    # 11. КОНТЕКСТ: только что регистрировали/создавали аккаунты → канонический
    #     следующий шаг — прогрев (новые аккаунты имеют trust=NULL и не попадают
    #     под правило #5). Не дублируем, если warmup_cold_accounts уже добавлен.
    if (
        acc > 0
        and state.get("acc_low_trust", 0) == 0
        and _any_match(op_types, "auto_register", "reg_check", "bot_factory")
    ):
        s.append(
            {
                "id": "warmup_after_register",
                "apply": "Прогреть все",
                "priority": 76,
                "icon": "🔥",
                "title": "Прогрейте новые аккаунты",
                "reason": "Вы недавно создавали аккаунты — прогрев сразу после "
                "регистрации имитирует живое поведение и снижает риск бана.",
                "cta": "Открыть прогрев",
                "nav": None,
                "fn": "openWarmup",
            }
        )

    # 12. КОНТЕКСТ: пригласили аудиторию → следующий шаг вовлечения — рассылка
    #     (продолжение сценария). Не дублируем reach_subscribers (та про ботов).
    if (
        acc > 0
        and _any_match(op_types, "mass_invite")
        and not any(x["id"] == "reach_subscribers" for x in s)
    ):
        s.append(
            {
                "id": "engage_after_invite",
                "priority": 68,
                "icon": "📨",
                "title": "Вовлеките приглашённую аудиторию",
                "reason": "Вы недавно приглашали пользователей — закрепите результат "
                "приветственным сообщением или постом.",
                "cta": "Создать рассылку",
                "nav": None,
                "fn": "openBotBroadcast",
            }
        )

    # ── Папки, связки и Хранилище ─────────────────────────────────────────
    # Эти три модуля жили в копайлоте немыми: пользователь не узнавал ни о
    # сломанном артефакте (папка без ссылки), ни о неразвёрнутой связке, ни о
    # том, что архив перестал пополняться. Подсказки — по РЕАЛЬНЫМ состояниям.

    # 14. Папка без ссылки — экспорт не удался или завис. Артефакт есть, толку
    #     нет: раздавать нечего.
    if state.get("folders_no_link", 0) > 0:
        n = state["folders_no_link"]
        s.append(
            {
                "id": "fix_folder_link",
                "priority": 66,
                "icon": "📂",
                "title": f"{n} {plural(n, 'папка', 'папки', 'папок')} без ссылки",
                "reason": "Папка собрана, но chatlist-ссылку выгрузить не удалось — "
                "раздавать нечего. Повторите экспорт другим аккаунтом.",
                "cta": "Открыть папки",
                "nav": None,
                "fn": "openFolders",
            }
        )

    # 15. Связка нарисована, но не развёрнута: узлы ждут создания каналов и
    #     назначения админок. Без этого связка — просто схема.
    if state.get("net_nodes_pending", 0) > 0:
        n = state["net_nodes_pending"]
        s.append(
            {
                "id": "deploy_network",
                "priority": 64,
                "icon": "🧩",
                "title": f"Разверните связку: {n} {plural(n, 'узел ждёт', 'узла ждут', 'узлов ждут')}",
                "reason": "Узлы связки в состоянии «ожидает» — каналы и чаты ещё не "
                "созданы, админки не назначены. Разверните, чтобы схема заработала.",
                "cta": "Открыть связки",
                "nav": None,
                "fn": "openNetworkBuilder",
            }
        )

    # 16. Есть каналы, но ни одной общей папки — самый короткий путь раздать
    #     сразу всю связку одной ссылкой вместо N приглашений.
    if state.get("channels", 0) >= 2 and state.get("folders_total", 0) == 0:
        s.append(
            {
                "id": "create_shared_folder",
                "priority": 50,
                "icon": "🗂",
                "title": f"Соберите {state['channels']} {plural(state['channels'], 'канал', 'канала', 'каналов')} в общую папку",
                "reason": "Одна ссылка на папку добавляет человеку сразу всю связку "
                "каналов и чатов — вместо отдельного приглашения в каждый.",
                "cta": "Открыть папки",
                "nav": None,
                "fn": "openFolders",
            }
        )

    # 17. Связка создана, но пуста — узлы не добавлены.
    if state.get("nets_empty", 0) > 0:
        s.append(
            {
                "id": "fill_empty_network",
                "priority": 46,
                "icon": "🧩",
                "title": "Связка пуста — добавьте узлы",
                "reason": "Связка заведена, но в ней нет ни каналов, ни чатов, ни "
                "ботов. Добавьте узлы и рёбра, иначе разворачивать нечего.",
                "cta": "Открыть связки",
                "nav": None,
                "fn": "openNetworkBuilder",
            }
        )

    # 18. Есть и каналы, и боты, но они не связаны между собой.
    if (
        state.get("channels", 0) >= 1
        and state.get("bots", 0) >= 1
        and state.get("nets_total", 0) == 0
    ):
        s.append(
            {
                "id": "build_first_network",
                "priority": 44,
                "icon": "🕸",
                "title": "Свяжите бота с каналом",
                "reason": "Бот и канал работают порознь. Связка делает бота "
                "администратором канала и настраивает кросспостинг между ними.",
                "cta": "Открыть связки",
                "nav": None,
                "fn": "openNetworkBuilder",
            }
        )

    # 19. Хранилище отключено — архив молча перестал пополняться. Тихая потеря
    #     данных: переписка удаляется у собеседника и не остаётся нигде.
    if (state.get("vault_conn_off") or 0) > 0 and state.get("vault_conn") == 0:
        s.append(
            {
                "id": "vault_reconnect",
                "priority": 74,
                "icon": "🗄",
                "title": "Хранилище отключено",
                "reason": "Подключение бизнес-аккаунта выключено — архив не "
                "пополняется, удалённые сообщения больше не сохраняются.",
                "cta": "Переподключить",
                "nav": None,
                "fn": "openVaultConnect",
            }
        )

    # 19б. Хранилище не подключали ни разу. Раньше эту подсказку не давали
    #      никому («требует Premium, станет вечным баннером»), и главную фишку
    #      продукта новичок находил разве что случайно. Теперь подключать бота
    #      к личным чатам Telegram даёт и без Premium, и владелец решил
    #      (21.11.2026) показывать её всем одинаково. Чтобы не стать баннером,
    #      «отложить» прячет её на трое суток, а не на сутки; после подключения
    #      она уходит сама.
    if state.get("vault_conn") == 0 and state.get("vault_conn_off") == 0:
        s.append(
            {
                "id": "connect_vault",
                "priority": 72,
                "icon": "🗄",
                "title": "Подключите Хранилище диалогов",
                "reason": "Бот сохранит все ваши личные переписки — даже если "
                "собеседник удалит сообщение или весь диалог — и сообщит об этом. "
                "Подключение занимает минуту.",
                "cta": "Подключить",
                "nav": None,
                "fn": "openVaultConnect",
                "snooze_hours": 72,
            }
        )

    # 20. Сенсор поймал намерения — это горячие контакты, а не строчки журнала.
    if state.get("vault_intents_7d", 0) > 0:
        n = state["vault_intents_7d"]
        s.append(
            {
                "id": "review_intent_hits",
                "priority": 80,
                "icon": "🔥",
                "title": f"{n} {plural(n, 'сигнал', 'сигнала', 'сигналов')} о намерении за неделю",
                "reason": "Сенсор поймал в переписке фразы-намерения — это готовые к "
                "разговору контакты. Проверьте журнал, пока сигнал свежий.",
                "cta": "Открыть сенсор",
                "nav": None,
                "fn": "openIntentSensor",
            }
        )

    # 21. Хранилище работает, но правил нет — архив копится, сигналы никто не
    #     ловит: модуль наполовину выключен.
    if (state.get("vault_conn") or 0) > 0 and state.get("vault_rules", 0) == 0:
        s.append(
            {
                "id": "setup_intent_rules",
                "priority": 56,
                "icon": "🎣",
                "title": "Включите сенсор намерений",
                "reason": "Хранилище пишет переписку, но правил нет — «сколько стоит» "
                "и «готов купить» проходят мимо. Правило само двигает контакт по CRM.",
                "cta": "Настроить правила",
                "nav": None,
                "fn": "openIntentSensor",
            }
        )

    # 13. FALLBACK: активный пользователь без срочных подсказок всё равно должен
    #     видеть полезный следующий шаг (ТЗ: система всегда предлагает дальнейшие
    #     возможности). Проверка здоровья аккаунтов уместна всегда.
    if acc > 0 and not s:
        s.append(
            {
                "id": "check_account_health",
                "apply": "Проверить здоровье",
                "priority": 20,
                "icon": "💚",
                "title": "Проверьте здоровье аккаунтов",
                "reason": "Срочных задач нет — хороший момент оценить здоровье и "
                "риски аккаунтов, чтобы предупредить блокировки заранее.",
                "cta": "Открыть здоровье",
                "nav": None,
                "fn": "openHealth",
            }
        )

    # Дедуп по id, сортировка по приоритету (убыв.), затем по стабильному id.
    seen: set[str] = set()
    uniq: list[dict] = []
    for item in sorted(s, key=lambda x: (-x["priority"], x["id"])):
        if item["id"] in seen:
            continue
        seen.add(item["id"])
        uniq.append(item)
    return uniq


FEEDBACK_KINDS = ("opened", "applied", "snoozed")
_FEEDBACK_DAYS = 30


def _plural(n: int, one: str, few: str, many: str) -> str:
    n = abs(int(n))
    if n % 10 == 1 and n % 100 != 11:
        return one
    if 2 <= n % 10 <= 4 and not 12 <= n % 100 <= 14:
        return few
    return many


def contact_suggestions(cs: dict) -> list[dict]:
    """Подсказки по людям: кто ждёт ответа, кто уходит, кто не дожат. ЧИСТАЯ.

    cs: {hot_waiting, complaints_waiting, at_risk, hot_leads}."""
    s: list[dict] = []
    n = int(cs.get("hot_waiting") or 0)
    if n:
        s.append({
            "id": "contacts_hot_waiting", "priority": 98, "icon": "🔥",
            "title": f"{n} {_plural(n, 'горячий ждёт', 'горячих ждут', 'горячих ждут')} "
                     "ответа больше часа",
            "reason": "Спрашивали цену или готовы купить, а ответа нет — интерес "
                      "остывает с каждым часом.",
            "cta": "Открыть ждущих", "nav": None, "fn": "openInboxWaiting",
            "snooze_hours": 3})
    n = int(cs.get("complaints_waiting") or 0)
    if n:
        s.append({
            "id": "contacts_complaints_waiting", "priority": 97, "icon": "⚠️",
            "title": f"{n} {_plural(n, 'жалоба', 'жалобы', 'жалоб')} без ответа",
            "reason": "Недовольный клиент без ответа уходит и рассказывает другим — "
                      "ответьте первыми.",
            "cta": "Открыть ждущих", "nav": None, "fn": "openInboxWaiting",
            "snooze_hours": 3})
    n = int(cs.get("at_risk") or 0)
    if n:
        s.append({
            "id": "contacts_at_risk", "priority": 72, "icon": "📉",
            "title": f"{n} {_plural(n, 'постоянный клиент пропустил', 'постоянных клиента пропустили', 'постоянных клиентов пропустили')} "
                     "свой ритм покупок",
            "reason": "Покупали не раз, но давно не возвращались. Отметьте их тегом "
                      "и сделайте рассылку с поводом вернуться.",
            "cta": "Открыть прогноз", "nav": None, "fn": "openPurchaseForecast"})
    n = int(cs.get("hot_leads") or 0)
    if n:
        s.append({
            "id": "contacts_hot_leads", "priority": 74, "icon": "🎯",
            "title": f"{n} {_plural(n, 'человек спрашивал', 'человека спрашивали', 'человек спрашивали')} "
                     "цену и не купил",
            "reason": "Интерес был, заказа нет. Напишите им лично или отметьте "
                      "тегом для рассылки.",
            "cta": "Открыть прогноз", "nav": None, "fn": "openPurchaseForecast"})
    return s


def rank_with_feedback(items: list[dict], stats: dict, now: datetime | None = None) -> list[dict]:
    """Подсказки с учётом реакций владельца. ЧИСТАЯ.

    stats: {action_id: {used, snoozed, last_snoozed}} за 30 дней. Отложенная
    прячется на snooze_hours (по умолчанию сутки); каждое открытие/применение
    поднимает подсказку на 4 (до +20), каждое «отложить» опускает на 6 (до −30)."""
    now = now or datetime.now(timezone.utc)
    out = []
    for it in items:
        st = stats.get(it["id"]) or {}
        last = st.get("last_snoozed")
        hours = it.get("snooze_hours", 24)
        if last and now - last < timedelta(hours=hours):
            continue
        used, snoozed = int(st.get("used") or 0), int(st.get("snoozed") or 0)
        shift = 4 * min(used, 5) - 6 * min(snoozed, 5)
        item = dict(it)
        if shift:
            item["priority"] = it["priority"] + shift
            item["learned"] = ("Выше: вы часто этим пользуетесь" if shift > 0
                               else "Ниже: вы это часто откладываете")
        out.append(item)
    out.sort(key=lambda x: (-x["priority"], x["id"]))
    return out


async def feedback_stats(pool: asyncpg.Pool, uid: int) -> dict:
    rows = await _fr(
        pool,
        "SELECT action_id, "
        "COUNT(*) FILTER (WHERE kind IN ('opened','applied')) AS used, "
        "COUNT(*) FILTER (WHERE kind='snoozed') AS snoozed, "
        "MAX(created_at) FILTER (WHERE kind='snoozed') AS last_snoozed "
        "FROM copilot_feedback WHERE owner_id=$1 "
        f"AND created_at > now() - interval '{_FEEDBACK_DAYS} days' GROUP BY action_id",
        uid)
    out: dict = {}
    for r in rows:
        r = dict(r)
        if r.get("action_id"):  # битая строка или рассинхрон схемы — без учёта
            out[r["action_id"]] = {"used": r.get("used") or 0,
                                   "snoozed": r.get("snoozed") or 0,
                                   "last_snoozed": r.get("last_snoozed")}
    return out


async def record_feedback(pool: asyncpg.Pool, uid: int, action_id: str, kind: str) -> bool:
    action_id = (action_id or "").strip()[:80]
    if kind not in FEEDBACK_KINDS or not action_id:
        return False
    await pool.execute(
        "INSERT INTO copilot_feedback (owner_id, action_id, kind) VALUES ($1, $2, $3)",
        int(uid), action_id, kind)
    return True


def _hours_since(v, now: datetime) -> float:
    if isinstance(v, str):
        try:
            v = datetime.fromisoformat(v)
        except ValueError:
            return 0.0
    if not isinstance(v, datetime):
        return 0.0
    if v.tzinfo is None:
        v = v.replace(tzinfo=timezone.utc)
    return (now - v).total_seconds() / 3600.0


def count_waiting(threads: list[dict], now: datetime) -> dict:
    """Ждущие ответа дольше часа: горячие и жалобы. ЧИСТАЯ."""
    from services.ai_inbox_assist import classify_text

    hot = complaints = 0
    for t in threads:
        if not t.get("waiting") or _hours_since(t.get("last_at"), now) < 1:
            continue
        kind = classify_text(t.get("last_text") or "")
        if kind in ("ready_to_buy", "price"):
            hot += 1
        elif kind == "complaint":
            complaints += 1
    return {"hot_waiting": hot, "complaints_waiting": complaints}


async def _contact_state(pool: asyncpg.Pool, uid: int) -> dict:
    from services import ai_predict, unified_inbox

    now = datetime.now(timezone.utc)
    out: dict = {}
    try:
        threads = (await unified_inbox.list_threads(pool, uid, only_waiting=True,
                                                    limit=500))["threads"]
        out.update(count_waiting(threads, now))
    except Exception as e:  # pragma: no cover - сбой одного источника
        log.debug("next_actions inbox state failed: %s", e)
    try:
        scored = ai_predict.score_all(await ai_predict.load_customers(pool, uid), now)
        out["at_risk"] = sum(1 for c in scored if c["segment"] == "at_risk")
        out["hot_leads"] = sum(1 for c in scored if c["segment"] == "hot_leads")
    except Exception as e:  # pragma: no cover
        log.debug("next_actions forecast state failed: %s", e)
    return out


# Состояние владельца — с коротким кэшем и одним расчётом на владельца.
# Прод-лог 13.12.2026: экран звал next_actions по три раза за 20 секунд, и
# каждый вызов заново читал ВСЕ разговоры владельца (unified_inbox) и всю базу
# клиентов (ai_predict) — 5–14 секунд на ответ. Подсказкам не нужна точность
# до секунды; после «Применить» кэш сбрасывается (forget_state).
_STATE_TTL_SEC = 45.0
# Ключ — (пул, владелец): в проде пул один, а тесты с разными заглушками
# пула не видят чужое состояние.
_state_cache: dict[tuple[int, int], tuple[float, tuple[dict, dict]]] = {}
_state_locks: dict[tuple[int, int], asyncio.Lock] = {}


# Люди, которые ждут ответа, и прогноз по клиентам — самая тяжёлая часть:
# list_threads читает ВСЕ разговоры, load_customers — всю базу клиентов.
# Прод 14–17.12.2026: next_actions на промахе кэша 3,4–6 с. Эти счётчики
# меняются медленно, поэтому у них свой кэш на 10 минут: устаревшее значение
# отдаём сразу и пересчитываем в фоне, а на холодном старте ждём не дольше
# _CONTACTS_WAIT_SEC — подсказки по людям появятся при следующем открытии.
_CONTACTS_TTL_SEC = 600.0
_CONTACTS_WAIT_SEC = 1.5
_contacts_cache: dict[tuple[int, int], tuple[float, dict]] = {}
_contacts_jobs: dict[tuple[int, int], asyncio.Task] = {}


async def _refresh_contacts(pool: asyncpg.Pool, uid: int, key: tuple[int, int]) -> dict:
    import time

    try:
        data = await _contact_state(pool, uid)
        if len(_contacts_cache) > 5000:
            _contacts_cache.clear()
        _contacts_cache[key] = (time.monotonic(), data)
        return data
    finally:
        _contacts_jobs.pop(key, None)


async def _contacts_for(pool: asyncpg.Pool, uid: int, key: tuple[int, int]) -> dict:
    import time

    hit = _contacts_cache.get(key)
    if hit and time.monotonic() - hit[0] < _CONTACTS_TTL_SEC:
        return hit[1]
    job = _contacts_jobs.get(key)
    if job is None or job.done():
        job = asyncio.create_task(_refresh_contacts(pool, uid, key),
                                  name=f"next_actions_contacts_{uid}")
        _contacts_jobs[key] = job
    if hit:
        return hit[1]  # устаревшее, но мгновенно; свежее посчитается в фоне
    try:
        return await asyncio.wait_for(asyncio.shield(job), _CONTACTS_WAIT_SEC)
    except asyncio.TimeoutError:
        log.info("next_actions contacts still computing for uid=%s", uid)
        return {}
    except Exception as e:  # pragma: no cover - сбой источника
        log.debug("next_actions contacts failed for uid=%s: %s", uid, e)
        return {}


def forget_state(uid: int) -> None:
    """Сбросить кэш состояния владельца: после действия подсказки устарели."""
    for key in [k for k in _state_cache if k[1] == int(uid)]:
        _state_cache.pop(key, None)
    for key in [k for k in _contacts_cache if k[1] == int(uid)]:
        _contacts_cache.pop(key, None)


async def _cached_state(pool: asyncpg.Pool, uid: int) -> tuple[dict, dict]:
    import time

    key = (id(pool), int(uid))
    hit = _state_cache.get(key)
    if hit and time.monotonic() - hit[0] < _STATE_TTL_SEC:
        return hit[1]
    lock = _state_locks.setdefault(key, asyncio.Lock())
    async with lock:
        # Пока ждали замок, соседний запрос мог уже посчитать.
        hit = _state_cache.get(key)
        if hit and time.monotonic() - hit[0] < _STATE_TTL_SEC:
            return hit[1]
        state, contacts = await asyncio.gather(
            _gather_state(pool, uid), _contacts_for(pool, uid, key))
        if len(_state_cache) > 5000:  # память не растёт без предела
            _state_cache.clear()
            _state_locks.clear()
        _state_cache[key] = (time.monotonic(), (state, contacts))
        return state, contacts


async def compute_next_actions(
    pool: asyncpg.Pool, uid: int, limit: int = 5
) -> list[dict]:
    """Точка входа для API: состояние владельца → до `limit` подсказок."""
    try:
        state, contacts = await _cached_state(pool, uid)
    except Exception as e:  # pragma: no cover
        log.warning("next_actions state gather failed for uid=%s: %s", uid, e)
        return []
    items = build_suggestions(state)
    people = contact_suggestions(contacts)
    if people:
        # «Проверьте здоровье» — запасная подсказка на случай, когда делать
        # нечего; при людях, которые ждут, она лишняя.
        items = people + [i for i in items if i["id"] != "check_account_health"]
    return rank_with_feedback(items, await feedback_stats(pool, uid))[: max(0, limit)]

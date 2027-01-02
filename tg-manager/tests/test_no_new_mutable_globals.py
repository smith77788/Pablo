"""Храповик на изменяемые глобалы в services/ (находка аудита №3).

ЧТО ЭТО. Разбором AST находятся переменные уровня модуля, которые МУТИРУЮТСЯ из
функций: присваивание через `global`, запись по ключу (`X[k] = v`) и вызовы
меняющих методов (`append`, `add`, `pop`, `clear`, …). Каждая такая переменная —
кусок состояния, живущий в памяти ОДНОГО процесса.

ЗАЧЕМ. Пока продукт был одним процессом, это работало. После разделения на роли
(INFRAGRAM_ROLE=web|worker) и с несколькими репликами такое состояние молча
разъезжается, и цена зависит от того, что в нём лежит:
  • сессии админки держали РЕШЕНИЕ О ДОСТУПЕ → вынесены в БД (schema_v181);
  • предохранитель операций держал ПАУЗУ ФЛОТА → вынесен в БД (schema_v182);
  • заглушка уведомлений экосистем держала ТИШИНУ → вынесена в platform_settings;
  • IPv6-подсеть владельца выбирает ТРАНСПОРТ → праймится в старте операции.
Каждая из этих находок выглядела снаружи как «продукт не работает».

Поэтому здесь не запрет, а КЛАССИФИКАЦИЯ: каждый глобал обязан быть отнесён к
одной из четырёх групп с причиной. Новый глобал без записи в реестре роняет
тест — и автор обязан ответить на один вопрос: «что случится, если это состояние
разойдётся между процессами?».

КАК ДОБАВИТЬ ГЛОБАЛ. Впишите его в подходящую группу с короткой причиной:
  PROCESS_LOCAL   — делить нечего: примитивы asyncio, задачи, пулы, синглтоны.
  CACHE           — производное; расхождение стоит лишней работы или устаревшего
                    показания, но не корректности.
  DB_BACKED       — память лишь кэш, истина в БД.
  KNOWN_DIVERGENCE — расхождение реально стоит денег/качества, но пока принято.
                    Этот список расти НЕ должен (см. последний тест).
"""
from __future__ import annotations

import ast
import os
import re

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SERVICES = os.path.join(ROOT, "services")

# `set` в этом списке появился не сразу, и дыра нашлась случайно: у кэша поиска
# (search_engine._cache) единственным ВИДИМЫМ детектору изменением был
# `_cache.clear()` внутри clear_search_cache. Эту функцию удалили как мёртвую, и
# запись в реестре стала «устаревшей» — хотя кэш остался и по-прежнему пишется
# через `_cache.set(...)`. То есть детектор не видел записи в собственный кэш
# проекта, а вместе с ней — ещё семь глобалов в broadcaster, proxy_selector и
# logger. Правило: детектор, у которого запись в реестре «пропала» без правки
# самого глобала, сначала проверяется сам.
_MUTATORS = {"append", "extend", "add", "update", "pop", "clear", "remove",
             "discard", "setdefault", "insert", "popitem", "sort", "set"}


def _module_globals(tree: ast.Module) -> set[str]:
    names: set[str] = set()
    for node in tree.body:
        if isinstance(node, ast.Assign):
            names.update(t.id for t in node.targets if isinstance(t, ast.Name))
        elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
            names.add(node.target.id)
    return names


def _mutated_in_functions(tree: ast.Module, toplevel: set[str]) -> set[str]:
    found: set[str] = set()
    # 1) явное `global X` + присваивание
    for node in ast.walk(tree):
        if isinstance(node, ast.Global):
            found.update(n for n in node.names if n in toplevel)
    # 2) мутации контейнера внутри функции; имена, перекрытые локально, не в счёт
    for fn in ast.walk(tree):
        if not isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        shadowed: set[str] = set()
        for node in ast.walk(fn):
            if isinstance(node, ast.Assign):
                shadowed.update(t.id for t in node.targets if isinstance(t, ast.Name))
            elif isinstance(node, ast.arg):
                shadowed.add(node.arg)
        for node in ast.walk(fn):
            if (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                    and node.func.attr in _MUTATORS
                    and isinstance(node.func.value, ast.Name)
                    and node.func.value.id in toplevel
                    and node.func.value.id not in shadowed):
                found.add(node.func.value.id)
            if isinstance(node, ast.Assign):
                for t in node.targets:
                    if (isinstance(t, ast.Subscript) and isinstance(t.value, ast.Name)
                            and t.value.id in toplevel and t.value.id not in shadowed):
                        found.add(t.value.id)
    return found


def _mutated_through_core(tree: ast.Module, core_toplevel: set[str]) -> set[str]:
    """Глобалы ядра op_worker, которые драйвер мутирует как `_w.X` (R7).

    Драйвер services/op_drivers/* — это часть воркера, вынесенная в свой файл;
    состояние остаётся в ядре, и драйвер трогает его через `_w`. Без этого
    шага такая мутация выпадала бы из переписи, а запись реестра о глобале
    ядра выглядела бы устаревшей.
    """
    def core_name(v: ast.AST) -> str | None:
        if (isinstance(v, ast.Attribute) and isinstance(v.value, ast.Name)
                and v.value.id == "_w" and v.attr in core_toplevel):
            return v.attr
        return None

    found: set[str] = set()
    for node in ast.walk(tree):
        if (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                and node.func.attr in _MUTATORS):
            name = core_name(node.func.value)
            if name:
                found.add(name)
        if isinstance(node, ast.Assign):
            for t in node.targets:
                if isinstance(t, ast.Subscript):
                    name = core_name(t.value)
                    if name:
                        found.add(name)
    return found


def detect() -> set[str]:
    """{'services/файл.py:имя'} — все мутируемые глобалы в services/."""
    out: set[str] = set()
    core = os.path.join(SERVICES, "op_worker.py")
    core_toplevel = _module_globals(ast.parse(open(core, encoding="utf-8").read()))
    for dirpath, _dirs, files in os.walk(SERVICES):
        for fname in files:
            if not fname.endswith(".py"):
                continue
            path = os.path.join(dirpath, fname)
            rel = os.path.relpath(path, ROOT).replace(os.sep, "/")
            src = open(path, encoding="utf-8", errors="ignore").read()
            try:
                tree = ast.parse(src)
            except SyntaxError:
                continue
            toplevel = _module_globals(tree)
            for name in _mutated_in_functions(tree, toplevel):
                out.add(f"{rel}:{name}")
            if rel.startswith("services/op_drivers/"):
                for name in _mutated_through_core(tree, core_toplevel):
                    out.add(f"services/op_worker.py:{name}")
    return out


# ── Реестр ────────────────────────────────────────────────────────────────────

# Делить нечего: объекты привязаны к процессу/циклу событий по своей природе.
PROCESS_LOCAL: dict[str, str] = {
    "services/local_stt.py:_gate": (
        "asyncio-семафор: сколько распознаваний речи идёт одновременно в ЭТОМ процессе "
        "(память контейнера); у каждого процесса свой предел, делить нечего"),
    "services/op_preview.py:_ACTIVE": (
        "contextvar предпросмотра запуска на время одного HTTP-запроса (?preview=1, "
        "op_preview_middleware ставит и снимает); принадлежит задаче запроса, между "
        "запросами и процессами не делится"),
    "services/llm_share.py:_FARM_PACE": (
        "когда процессу можно сделать следующий запрос фермы к ИИ (ровный шаг на сутки); "
        "разойдётся между процессами — шаг станет чаще, но дневную долю фермы всё равно "
        "держит учёт в БД (llm_usage), так что лишних запросов сверх доли не будет"),
    "services/platform_agent.py:_LAST_PROBLEMS": (
        "какую причину незаконченной настройки агента процесс уже написал в журнал; "
        "разойдётся между процессами — каждый напишет свою строку один раз, только журнал"),
    "services/ai_gateway.py:_RATIONED_LOG": (
        "когда процесс последний раз писал в журнал штатный отказ ИИ по лимитам; "
        "разойдётся между процессами — каждый пишет свою строку раз в окно, только журнал"),
    "services/notify_topics.py:_topic_locks": (
        "asyncio-замки создания темы уведомлений внутри процесса; между процессами "
        "дубль ловит ON CONFLICT в notification_topic_threads (худшее — пустая лишняя тема)"),
    "services/mini_app_api.py:_DEGRADED": (
        "счётчик проглоченных чтений одного HTTP-запроса (contextvar на время "
        "запроса, degraded_middleware); между запросами и процессами не делится"),
    "services/account_sales.py:_locks": (
        "очередь ответов менеджера по (аккаунт, чат); отвечает только процесс, "
        "держащий клиента слушателя аккаунта"),
    "services/account_sales.py:_tasks": "сильные ссылки на задачи ответа менеджера",
    "services/account_sales.py:_sent": (
        "отправки менеджера за час по аккаунту; слать может только процесс с клиентом "
        "слушателя (audience_listener._listening), после рестарта окно пустое — потолок "
        "мягче на один час, FloodWait при этом пишется в БД через flood_engine"),
    "services/account_sales.py:_paused_until": (
        "пауза менеджера после FloodWait/PeerFlood; сама пауза аккаунта лежит в БД "
        "(flood_engine.note_flood), здесь — только чтобы этот процесс не долбил"),
    "services/account_sales.py:_our_sends": (
        "когда менеджер сам писал в чат — отличить своё эхо от ответа владельца; "
        "эхо приходит тому же клиенту, что отправлял"),
    "services/ai_watch.py:_state": (
        "Неудачи ИИ подряд в ответах клиентам, которые видел ЭТОТ процесс: "
        "каждая реплика считает свои вызовы. Повтор тревоги админам гасит "
        "notify_dedup_ok в БД, а расхождение стоит разве что лишней минуты до тревоги."),
    "services/community_live.py:_chat_at": (
        "Темп живого агента в ЭТОМ процессе: когда он последний раз отвечал в "
        "чате. У каждой реплики свой счётчик; расхождение стоит разве что "
        "нескольких лишних ответов, порог перестраховочный."),
    "services/community_live.py:_user_at": (
        "Темп живого агента на пользователя в ЭТОМ процессе: когда он "
        "последний раз отвечал этому пользователю. Процессный намеренно, "
        "расхождение между репликами — максимум пара лишних ответов."),
    "services/owner_time.py:_ZONE": (
        "contextvar пояса владельца на время одного апдейта бота: ставит и снимает "
        "bot/middlewares/owner_zone.py, у каждой задачи своё значение"
    ),
    "services/chat_warmup.py:_TURN": (
        "contextvar записей одного хода прогрева (play_turn): живёт в контексте "
        "одной задачи asyncio на время хода, между процессами не делится"),
    "services/community_live.py:_hour_hits": (
        "Часовой лимит ответов живого агента в ЭТОМ процессе по чатам. "
        "У каждой реплики свой; общим быть не обязан — потолок перестраховочный."),
    "services/pace_guard.py:_BATCH": (
        "contextvar открытого батча инвайта: живёт в контексте одной задачи "
        "asyncio, между процессами не делится и делиться не должен"),
    "services/poller_pulse.py:_born": (
        "Время старта ЭТОГО процесса для отсрочки готовности исполнителя: "
        "у каждой реплики своё, общим быть не должно (ROADMAP R2)."),
    "services/poller_pulse.py:_last_round": (
        "Последний круг цикла op_worker ЭТОГО процесса: /health/ready роли "
        "worker спрашивает именно о своём цикле. Общий по флоту признак — "
        "operation_bus.mark_poller_alive в БД."),
    "services/chat_service_cleanup.py:_previews": (
        "Одноразовый предпросмотр на 90 секунд: другая реплика или рестарт "
        "откажет в подтверждении, не удаляя сообщения; нужен новый предпросмотр."
    ),
    "services/content_safety.py:_ENABLED": (
        "Тумбрер защиты контента для тестов/доработки. Процессный намеренно: "
        "выключение на время проверки фильтра не должно ждать соседние реплики "
        "и не должно сохраняться в БД — в проде всегда включён."),
    "services/content_safety.py:_disabled_logged": (
        "Отметка «о выключении уже писали в лог» — чтобы не спамить каждым "
        "scan_text; никакого значения вне процесса."),
    "services/next_actions.py:_contacts_jobs": (
        "текущий фоновый пересчёт «кто ждёт ответа» на владельца внутри "
        "процесса; другой процесс посчитает сам"),
    "services/next_actions.py:_state_locks": (
        "замок «один расчёт состояния на владельца» внутри процесса; другой "
        "процесс посчитает сам — это лишняя работа, а не расхождение данных"),
    "services/factory_dispatch_hint.py:_current": (
        "Необязательный сигнал внутри процесса для уже записанной задачи. "
        "При отсутствии сигнала PostgreSQL остаётся источником истины, штатный опрос не меняется."),
    "services/op_submit_wake.py:_event": (
        "Будильник исполнителя на постановку, привязан к циклу событий процесса. "
        "Не дошёл (роли web+worker, другая реплика) — операцию берёт обычный круг "
        "поллера, строка в PostgreSQL остаётся источником истины."),
    "services/op_submit_wake.py:_loop": (
        "Цикл, к которому привязан будильник выше; при смене цикла событие "
        "заводится заново. Ничего не значит за пределами процесса."),
    "services/owner_health_hint.py:_mailboxes": (
        "Одноразовые asyncio-сигналы, ограниченные текущим пулом и окном простоя. "
        "При потере сигнала строка остаётся в PostgreSQL для обычного опроса."),
    "services/mass_rollout.py:_recent": (
        "окно последних пакетных батчей инвайта для предохранителя. Каждый "
        "процесс судит по своим батчам и выключает пакет у себя — так и "
        "задумано: срабатывание в одном процессе не должно ждать соседей"),
    "services/mass_rollout.py:_open_until": (
        "до какого момента предохранитель держит пакетный инвайт выключенным в "
        "этом процессе; разойдётся — значит, сосед ещё идёт пакетом, пока его "
        "собственное окно не наберёт флудов (общий откат — platform_settings)"),
    "services/mass_rollout.py:_last_cap_logged": (
        "последний залогированный потолок не-лидера — только чтобы не писать "
        "одну и ту же строку лога каждые 10 секунд"),
    "services/account_manager.py:_send_code_log": (
        "квота запросов кода входа на владельца (час). Разойдётся между "
        "ролями web/worker — значит, у владельца по квоте на процесс: вход "
        "с экрана идёт через web, авторег — через воркер. Потолок мягкий, "
        "его цель — не дать одному владельцу залить общие ключи приложения"),
    "services/replica_guard.py:_local_lease_windows": (
        "Подтверждения запросов и остановка только этого процесса; "
        "сами сроки и владельцы аренд хранятся в PostgreSQL."),
    "services/replica_guard.py:_lease_held_by": (
        "последняя достоверная правда ЭТОГО процесса о том, его ли аренда "
        "исполнителя; нужна только чтобы на сбое запроса повторить её, а не "
        "выдумать. Делить нечего: правда о себе у каждого процесса своя, а "
        "общая живёт в таблице executor_lease"),
    "services/replica_guard.py:_lease_confirmed_at": (
        "когда ЭТОТ процесс в последний раз достоверно продлил свою аренду: "
        "fail-open держателя на сбое живёт, только пока срок в базе не мог "
        "истечь. Время монотонных часов процесса — делить нечего"),
    "services/pacing_store.py:_failing_since": (
        "когда обмен темпом ЭТОГО процесса с базой перестал проходить — "
        "только чтобы сказать владельцу о долгом сбое один раз за эпизод. "
        "Время монотонных часов процесса, делить нечего"),
    "services/pacing_store.py:_stall_reported": (
        "сказали ли уже об эпизоде сбоя обмена ЭТОГО процесса; у каждого "
        "процесса свой обмен и свой эпизод"),
    "services/pacing_store.py:_cycle_failed": (
        "был ли сбой на текущем круге обмена ЭТОГО процесса; живёт один круг"),
    "services/service_supervisor.py:_RUNNING": (
        "задачи присматриваемых сервисов ЭТОГО процесса для сторожа зависаний; "
        "задача живёт в цикле событий процесса, делить её нечего"),
    "services/service_supervisor.py:_RESTART_REQUESTED": (
        "отметки перезапуска конкретных дочерних задач ЭТОГО процесса: "
        "ставятся перед child.cancel(), снимаются при выходе этой задачи "
        "в том же цикле событий; не привязаны к имени сервиса"),
    "services/auto_responder.py:_poll_tasks": (
        "сильные ссылки на задачи опроса ботов ЭТОГО процесса. Один процесс "
        "с фоновыми циклами — это РАСКЛАДКА, а не запрет: replica_guard про "
        "вторую реплику только громко пишет в лог (см. _bot_busy ниже)"),
    "services/auto_responder.py:_delayed_replies": (
        "сильные ссылки на отложенные авто-ответы ЭТОГО процесса (пауза перед "
        "ответом): задача живёт в цикле событий процесса, делить её нечего"),
    "services/loop_lag.py:_state": (
        "задержка цикла событий ЭТОГО процесса и время его последнего пульса: "
        "у каждого процесса свой цикл, и делить тут нечего по смыслу"),
    "services/auto_responder.py:_bot_busy": (
        "какие боты ЭТОТ процесс опрашивает прямо сейчас: полный и быстрый "
        "проходы опроса идут в одном процессе, и два getUpdates одного бота "
        "разом обработали бы пакет дважды. МЕЖПРОЦЕССНЫЙ случай закрыт не "
        "здесь: право на опрос у держателя аренды исполнителя "
        "(auto_responder._poll_allowed → replica_guard.holds_executor_lease), "
        "и процесс без аренды не запускает опрос вовсе. Прежде этой защиты не "
        "было, и два процесса all/worker читали один оффсет и отвечали "
        "клиенту дважды — см. tests/test_one_updates_poller.py"),
    "services/auto_responder.py:_poll_lease_log_at": (
        "когда ЭТОТ процесс последний раз написал в лог, что опрос достался "
        "другому. Нужно только чтобы не писать одно и то же каждую секунду; "
        "разойдётся между процессами — каждый напишет про себя, и это ровно "
        "то, что нужно"),
    "services/workflow_runtime.py:_hot": (
        "боты, которых опрос берёт раз в секунду, пока сценарий ждёт "
        "нажатия, ответа или оплаты. Пишет исполнитель сценариев, читает опрос "
        "ботов — оба фоновые циклы одной роли (all/worker), то есть один "
        "процесс. Расхождение стоит только скорости: бот опрашивается раз в "
        "10 секунд вместо секунды"),
    "services/workflow_runtime.py:_wake": (
        "будильник цикла исполнителя ЭТОГО процесса: нажатие кнопки будит "
        "его раньше тика. Без будильника шаг уйдёт на следующем тике (3 с)"),
    "services/ai_gateway.py:_POOL": (
        "ссылка на пул БД ЭТОГО процесса для учёта расхода ИИ: сам учёт лежит "
        "в llm_owner_usage, а у каждого процесса свой пул — расходиться нечему"),
    "services/payment_checker.py:_api_fail_streak": (
        "счётчик подряд идущих отказов платёжного API в цикле ЭТОГО процесса: "
        "цикл автопроверки у каждого процесса свой, а повтор алерта админу "
        "держит notify_dedup в БД — расхождение даёт лишь иной момент алерта"),
    "services/metrics.py:_shutting_down": (
        "признак плановой остановки ЭТОГО процесса: по нему "
        "note_write_cancelled отличает потерю защитной записи на штатном "
        "выпуске (тревоги быть не может — деплой на каждый пуш) от потери при "
        "передаче очереди или снятии зависшего прогона. Делить нечего: "
        "останавливается всегда конкретный процесс, и чужая остановка к нашим "
        "потерям отношения не имеет"),
    "services/owner_guard.py:_REDACT_FAILURE_LOGS": (
        "ContextVar задачи: редактирует только текст ошибки в явно выбранном "
        "контексте ручной подсказки; сбрасывается в finally, не меняет допуск или PIN"),
    "services/va_catalog.py:_render_receipt_at": (
        "троттл служебной записи о локальной отрисовке только этого процесса; "
        "рестарт или другая реплика могут писать чаще, итог публикации им не определяется"),
    "services/logger.py:_correlation_id": (
        "contextvars.ContextVar: значение принадлежит ЗАДАЧЕ, а не процессу, и "
        "в общей БД ему места нет — это сквозной идентификатор записи в логе"),
    "services/logger.py:_op_id": (
        "contextvars.ContextVar с id операции для записей в логе: живёт ровно "
        "столько, сколько задача, которая эту операцию ведёт"),
    "services/logger.py:_user_id": (
        "contextvars.ContextVar с id владельца для записей в логе: задаётся на "
        "входе в задачу и умирает вместе с ней"),
    "services/mini_app_api.py:_sse_streams": (
        "счётчик ЖИВЫХ SSE-соединений по владельцу: соединение физически "
        "существует в этом процессе и умирает вместе с ним, поэтому считать "
        "его в общей БД бессмысленно. Расхождение реплик означает лишь, что "
        "потолок применяется на каждую реплику отдельно — это и есть нужное "
        "поведение: защищаем процесс от сотни вечных соединений"),
    "services/account_manager.py:_pending": "клиент Telethon на время логина — объект процесса",
    "services/account_manager.py:_pending_device": "то же, профиль устройства входа",
    "services/account_manager.py:_pending_qr": "то же, QR-логин",
    "services/account_manager.py:_session_inuse": "мьютекс коннекта; межпроцессный арбитр — аренда в БД",
    "services/account_warmer.py:_plan_locks": "asyncio.Lock",
    "services/account_warmer.py:_session_locks": "asyncio.Lock",
    "services/auto_responder.py:_inactivity_sweep_task": "asyncio.Task",
    "services/auto_responder.py:_sales_followup_task": "asyncio.Task",
    "services/auto_responder.py:_cloud_reconcile_task": "asyncio.Task",
    "services/bot_event_notify.py:_buckets": "окно анти-накрутки уведомлений «запустили бота»/«заявка» по источнику; в двух процессах — максимум два сообщения в минуту вместо одного, события не теряются",
    "services/bot_event_notify.py:_timers": "ссылки на таймеры сводок, чтобы их не собрал GC",
    "services/flood_guard.py:_windows": "скользящее окно скорости новых подписчиков по боту (детектор всплеска); process-local, потеря при рестарте безвредна",
    "services/flood_guard.py:_config_cache": "TTL-кэш конфига защиты по боту; расхождение реплик безвредно (кэш истекает за 30с, источник правды — БД)",
    "services/restrict_bot_usage.py:_proven_cache": "кэш доказанных людей по боту (RBU); расхождение реплик безвредно — не нашёл в кэше, читает bot_users.proven_human, источник правды — БД",
    "services/restrict_bot_usage.py:_desc_state": "кэш желаемого состояния описания бота (RBU); источник правды — bot_flood_config.rbu_description_blanked, при неизвестном читается из БД; расхождение реплик безвредно, описание всё равно гасит тот процесс, что поллит бота",
    "services/bg_tasks.py:_bg_tasks": "ссылки на задачи, чтобы их не собрал GC",
    "services/bot_api.py:_semaphore": "asyncio.Semaphore",
    "services/broadcaster.py:_running": "asyncio.Task запущенных рассылок",
    "services/deploy_notifier.py:_REPO_ROOT": "путь на диске этого контейнера",
    "services/error_monitor.py:_default_monitor": "синглтон процесса",
    "services/error_reporting.py:_default_reporter": "синглтон процесса",
    "services/managed_bot_webhooks.py:_locks": (
        "asyncio.Lock на бота: обновления одного бота разбираются по одному в "
        "процессе, который принимает HTTP; порядок между процессами держит "
        "max_connections=1 у вебхука"),
    "services/op_worker.py:_active_op_ids": "операции, выполняемые ЭТИМ процессом",
    "services/op_worker.py:_owner_semaphores": (
        "местная подстраховка потолка параллельности на владельца. Сам потолок "
        "держит SQL поллера (owner_running считает 'running' по ВСЕЙ очереди, "
        "то есть по всем процессам) — семафор только блокирует и пропустить "
        "лишнее не может. Раньше числился в KNOWN_DIVERGENCE как «N× по "
        "репликам», но после переноса гейта в SQL это уже неправда"),
    "services/op_worker.py:_declared_pause_until": (
        "дедлайны ОСОЗНАННЫХ пауз прогона: их объявляет пауза, читает сторож "
        "застоя, и оба живут в одном процессе с самой задачей операции. "
        "Делить не с кем и нечего: после рестарта ни задачи, ни паузы нет."),
    "services/op_worker.py:_active_op_tasks": "asyncio.Task этого процесса",
    "services/op_worker.py:_maintenance_timeouts": (
        "серия таймаутов шагов обслуживания ЭТОГО процесса: сторожей водит "
        "только держатель аренды, а счётчик тревоги тоже в памяти процесса"),
    "services/op_worker.py:_op_awaiting_child_cleanup": (
        "свои задачи дочерней очистки, ждущие завершения; "
        "после рестарта процесса их нет и делить нечего"),
    "services/op_worker.py:_active_health_shutdown_claims": "Журнал Task этого процесса; доступ к строке проверяет PostgreSQL.",
    "services/op_worker.py:_owner_interrupts": (
        "какие задачи ЭТОГО процесса сейчас снимаются по кнопке владельца; "
        "намерение (pause_requested/cancelled/restart_pass) живёт в БД"),
    "services/op_worker.py:_owner_interrupt_tasks": "ссылки на свои задачи доводки",
    "services/op_worker.py:_stale_mode": (
        "ContextVar режима особого прохода сторожа зависших (только свои / "
        "операции умерших исполнителей); живёт в пределах одного вызова, "
        "делить между процессами нечего"),
    "services/op_worker.py:_daily_provisional_leases": (
        "Необязательные локальные токены незавершённого дневного захвата; "
        "не продлевают аренду, источник решения остаётся PostgreSQL."),
    "services/op_worker.py:_daily_releases_in_flight": (
        "Блокирует новый дневной захват до подтверждения запущенного освобождения."),
    "services/op_worker.py:_daily_uncertain_releases": (
        "Не начинаем новую фоновую сессию после неподтверждённого SQL освобождения."),
    "services/op_worker.py:_daily_uncertain_release_overflow": (
        "При переполнении локального списка неопределённости дневной захват закрыт."),
    "services/op_worker.py:_accounts_in_use": "быстрый локальный фильтр; арбитр — аренда в БД",
    "services/op_worker.py:_op_account_demand": "спрос операции к фоновым циклам ЭТОГО процесса (прогрев уступает сессию); арбитр — аренда в БД, расхождение = прогрев уступит позже",
    "services/op_worker.py:_operation_account_locks": "то же, привязка операция→аккаунты",
    "services/op_worker.py:_op_started_mono": (
        "когда операция ЭТОГО процесса стартовала (monotonic) — только для "
        "делителя честной доли, который и так считает лишь свои живые операции"),
    "services/op_worker.py:_claim_ledger": (
        "кого операция просила и кого получила за прогон — живёт столько же, "
        "сколько её задача в этом процессе, и снимается в finally _run_op_task"),
    "services/op_worker.py:_op_shares": (
        "сколько операций ЭТОГО процесса делят аккаунт; аренда в БД одна на "
        "процесс, поэтому счётчик по смыслу локален"),
    "services/op_worker.py:_listener_shares": (
        "какие аккаунты слушатель входящих ЭТОГО процесса держит долей в _op_shares; "
        "аренда в БД одна на процесс, после рестарта слушатель берёт доли заново"),
    "services/op_worker.py:_db_pool_generation": (
        "Поколение локального пула: после его замены старая доставка освобождения недействительна. "
        "Не даёт права на аренду и не хранит межпроцессный статус."),
    "services/op_worker.py:_quick_health_handoff": (
        "ContextVar только для быстрой проверки владельца; включает ожидание локального "
        "события, но PostgreSQL повторно сверяет попытку, владельца и параметры перед захватом."),
    "services/op_worker.py:_quick_health_release_waiters": (
        "Ожидающие подтверждение освобождения Future этого процесса; при рестарте пропадают. "
        "Другие реплики не ждут их и используют тот же арбитр аренды PostgreSQL."),
    "services/op_worker.py:_background_release_receipts": (
        "Future освобождения фонового держателя этого процесса. Запись живёт до ответа "
        "освобождения, затем удаляется; другую реплику не блокирует. Подтверждение "
        "не выдаёт аренду: PostgreSQL заново проверяет попытку и право на захват."),
    "services/op_worker.py:_current_dispatch_attempt": (
        "контекст точной попытки внутри задачи и её детей; владелец, процесс и время "
        "старта сверяются с PostgreSQL перед поздним захватом, между процессами не делится"),
    "services/op_worker.py:_current_op": (
        "ContextVar: какая операция идёт в задаче — живёт в пределах задачи"),
    "services/shared_sessions.py:_entries": (
        "живые подключения Telethon этого процесса — сокеты не делятся между процессами"),
    "services/shared_sessions.py:_db_mode": (
        "кэш режима из platform_settings; каждый процесс перечитывает раз в 30 с"),
    "services/shared_sessions.py:_db_owners": "то же — владельцы режима канарейки",
    "services/shared_sessions.py:_soft": (
        "мягкие держатели общих подключений этого процесса (keep_online): как и "
        "_entries, подключение Telegram живёт только в своём процессе"),
    "services/shared_sessions.py:_db_read_at": "момент последнего чтения режима",
    "services/shared_sessions.py:_forced": (
        "переключатель флага для тестов; в проде флаг читается из окружения"),
    "services/op_worker.py:_db_pool": "пул asyncpg привязан к циклу событий",
    "services/op_worker.py:_shutting_down": (
        "ЭТОТ процесс получил SIGTERM и сворачивается (op_worker.shutdown). "
        "Делить нечего и НЕ НУЖНО: флаг означает «я сейчас умру», и сосед, "
        "который жив, обязан продолжать забирать операции из очереди — "
        "разошедшись, он поступит правильно. Общий флаг, наоборот, остановил "
        "бы разбор очереди на всей платформе из-за рестарта одной реплики. "
        "Потеря при рестарте безвредна: новый процесс поднимается с False, и "
        "это ровно то, что нужно"),
    "services/op_circuit_breaker.py:_db_pool": "пул asyncpg привязан к циклу событий",
    "services/organism/spine.py:_SUBS": "подписчики внутрипроцессной шины",
    "services/pacing_engine.py:_engine": (
        "синглтон процесса; окно решений собирается из fleet_pacing_events "
        "всех процессов (services/pacing_store.py), в памяти — очередь записи "
        "и последнее прочитанное окно"),
    "services/relay.py:_offsets": "offset getUpdates: один бот опрашивает один процесс",
    "services/session_pool.py:_check_lock": "asyncio.Lock",
    "services/session_pool.py:_registry": "живые клиенты Telethon — объекты процесса",
    "services/task_registry.py:_registry": "asyncio.Task этого процесса",
    "services/token_vault.py:_last_decrypt_warn": "троттл лога сбоя расшифровки; каждая реплика предупреждает независимо — расхождение безвредно",
    "services/token_vault.py:_key_warned": "флаг «уже предупредили о запасном ключе» — один раз на процесс; каждая реплика предупреждает сама, и это желаемое поведение: предупреждение должно быть в логе КАЖДОГО процесса",
    "services/token_vault.py:_dek": "развёрнутый KMS ключ данных в памяти процесса; каждая реплика разворачивает его сама при старте — это ключ, а не общее состояние",
    "services/token_vault.py:_dek_previous": "прежние ключи данных (только на чтение) этого процесса; разворачиваются при старте вместе с текущим",
    "services/token_vault.py:_dek_loaded": "флаг «KMS уже опрошен в этом процессе» — кэш однократного разворота DEK, на процесс",
}

# Производное состояние: расхождение стоит лишней работы или устаревшего
# показания на экране, но не корректности и не доступа.
CACHE: dict[str, str] = {
    "services/ai_gateway.py:_FARM_MANUAL_RATE_CACHE": (
        "проверенный публичный список zero-rate моделей канонического маршрута "
        "на 15 минут, без владельцев и запросов; разница реплик означает отдельное "
        "обновление метаданных или иной возраст снимка, не гарантию цены счёта. "
        "Дневной допуск и сеанс проверяются в БД до внешнего вызова"),
    "services/community_emoji.py:_STATE": (
        "карта своих эмодзи Infragram (getStickerSet) и время последнего отказа; "
        "разойдётся между процессами — худшее: пост уйдёт с обычными эмодзи или лишний getStickerSet"),
    "services/bot_sales_persona.py:_client_msgs": (
        "сообщения клиента за минуту для лимита «сообщений в минуту»; в другом "
        "процессе счёт свой — лимит мягче, сообщение всё равно ложится в историю"),
    "services/notify_topics.py:_settings_cache": (
        "настройки тем уведомлений на 60 с; истина — notification_topic_settings, "
        "другой процесс увидит смену режима не позже минуты"),
    "services/notify_topic_icons.py:_CACHE": (
        "список значков тем Telegram на 6 ч; другой процесс спросит его сам, "
        "расхождение — тема на время останется с цветным кружком"),
    "services/notify_topics.py:_create_failed_until": (
        "пауза 10 мин на повтор создания темы после отказа Telegram; в другом процессе "
        "одна лишняя попытка, уведомление при отказе всё равно уходит в личку"),
    "services/mini_app_notify_topics.py:_dm_cache": (
        "флаг getMe.has_topics_enabled главного бота на 5 мин; расхождение — подпись "
        "на экране; если флаг устарел, темы не создадутся и уведомления уйдут в личку"),
    "services/account_sales.py:_scope_cache": (
        "персона аккаунта на 20 с; ответ перечитывает её из БД (fresh=True)"),
    "services/crm_next_step.py:_cache": (
        "ответ ИИ «Что сделать дальше» по отпечатку контекста на 6 часов; в другом "
        "процессе промах — лишний вызов ИИ, не неверный шаг"),
    "services/pace_guard.py:_BOT_IDS": (
        "id ботов из ответов Telegram; флаг bot не меняется, после рестарта "
        "набирается заново при первом же resolve"),
    "services/mini_app_api.py:_SEC_SEEN": (
        "когда по паре (номер, закрытый раздел) последний раз писали в журнал "
        "нарушений доступа; окно в минуту, чтобы отказ нельзя было превратить "
        "в наполнение таблицы. Расхождение между репликами стоит ЛИШНЕЙ записи "
        "в журнале (по одной на реплику), а не пропущенной: сам отказ эту "
        "память не спрашивает вовсе"),
    "services/mini_app_notify_routes.py:_bot_username_cache": "@username главного бота для ссылки «добавить в канал»; одинаков во всех процессах",
    "services/mass_rollout.py:_settings_cache": (
        "ключи канарейки из platform_settings на 30 секунд; источник правды — "
        "база, расхождение между процессами не дольше TTL"),
    "services/chat_warmup.py:_SEEN_PHOTOS": (
        "описания уже просмотренных фото чата; другая реплика посмотрит ту же "
        "картинку ещё раз — лишний вызов модели, а не ошибка"),
    "services/bot_widgets.py:_main_missing_until": (
        "отметка «основной Bot API ещё без методов виджетов» на 10 минут, чтобы "
        "не стучаться дважды; другая реплика сама получит 404 и уйдёт на бету"),
    "services/managed_bot_webhooks.py:_probe_cache": (
        "итог проверки «на угаданном адресе отвечает наш приёмник вебхуков» "
        "(час / 10 мин); на другой реплике проверка просто повторится"),
    "services/miniapp_brotli.py:_br_cache": (
        "brotli-тело страницы и скриптов мини-аппа на текущую версию файла; "
        "производное от файла на диске, другая реплика сожмёт своё"),
    "services/miniapp_assets.py:_TOKENS": (
        "отпечаток содержимого файла мини-аппа на его состояние (mtime, размер, "
        "inode); производное от файла на диске — другая реплика с тем же "
        "образом посчитает тот же отпечаток"),
    "services/miniapp_brotli.py:_br_pending": (
        "сжатия, уже идущие в ЭТОМ процессе, — чтобы не запускать одно дважды"),
    "services/miniapp_brotli.py:_br_tasks": (
        "ссылки на фоновые задачи сжатия ЭТОГО процесса, чтобы их не собрал GC"),
    "services/infra_memory.py:_health_summary_cache": (
        "сводка пульса здоровья флота на владельца, 10 с; источник правды — "
        "restriction_events/account_flood_log/tg_accounts в БД. На другой "
        "реплике сводка отстаёт не больше чем на 10 с, вердикт по аккаунту "
        "(is_account_quarantined) этим кэшем не пользуется"),
    "services/infra_memory.py:_health_summary_inflight": (
        "расчёт сводки, который уже идёт в ЭТОМ процессе, — чтобы одновременные "
        "запросы главной ждали его, а не считали флот заново; живёт доли "
        "секунды, делить между процессами нечего"),
    "services/http_metrics.py:_window_max": (
        "максимум времени ответа ручки за минуту для метрики ЭТОГО процесса; "
        "метрики per-process по замыслу, расхождение — только в показании"),
    "services/platform_ban.py:_cache": (
        "TTL-кэш флага is_banned (30 с), источник правды — platform_users в БД; "
        "на другой реплике бан вступает в силу не позже чем через 30 с"),
    "services/google_sheets.py:_token_cache": (
        "токен доступа Google на час: производное от ключа владельца в "
        "sheets_connections; у другого процесса свой токен — расхождение стоит "
        "лишнего обмена JWT, а не корректности"),
    "services/mini_app_admin.py:_ADMIN_STATS_CACHE": (
        "сводные счётчики платформы для экрана админа на 30 с; в другом процессе "
        "они посчитаются из БД заново, расхождение — только в свежести цифр"),
    "services/onboarding.py:_recorded_steps": (
        "какие шаги чеклиста этот процесс уже записал в onboarding_step_log; "
        "запись идемпотентна (ON CONFLICT DO NOTHING), промах кэша — лишняя "
        "запись, а не расхождение"),
    "services/next_actions.py:_contacts_cache": (
        "кэш счётчиков «кто ждёт ответа / клиенты под риском» на 10 минут; "
        "источник истины — inbox_messages, vault_messages и база клиентов"),
    "services/next_actions.py:_state_cache": (
        "состояние владельца для подсказок «Что дальше» на 45 с: в другом процессе "
        "подсказки посчитаются заново из БД, расхождение — только в свежести "
        "подсказки, а не в данных"),
    "services/ton_rate.py:_cache": (
        "последний рыночный курс TON/USD на 10 минут: каждый процесс спрашивает "
        "рынок сам, а цена в TON фиксируется в строке payments в момент "
        "выставления счёта, поэтому разные курсы в двух процессах дают лишь "
        "разные суммы у разных счетов, а не расхождение одного счёта"),
    "services/broadcaster.py:_broadcast_result_cache": (
        "результат рассылки на 5 минут (TTLCache): истина — в таблице рассылок, "
        "кэш только избавляет повторный просмотр от пересчёта"),
    "services/broadcaster.py:_user_map_cache": (
        "соответствие пользователь->данные на 2 минуты (TTLCache): "
        "перечитывается из БД по истечении, расхождение реплик означает лишь "
        "лишний запрос, а не другой ответ"),
    "services/proxy_selector.py:_proxy_health_cache": (
        "здоровье прокси на 3 минуты (TTLCache): истина — в таблице прокси, "
        "кэш гасит шквал проверок при подборе"),
    "services/proxy_selector.py:_proxy_pool_stats_cache": (
        "сводка по пулу прокси на 2 минуты (TTLCache): считается из БД, "
        "по истечении пересчитывается"),
    "services/account_health.py:_health_cache": "здоровье аккаунта, пересчитывается",
    "services/account_manager.py:_ACC_TRANSPORT": (
        "релей/прокси аккаунта; истина в tg_accounts, авторитетно перечитывается "
        "на старте операции — добирает поля, которых нет в выборке вызывающего"),
    "services/account_manager.py:_SESSION_ACC": (
        "ключ сессии → id аккаунта; истина в tg_accounts, перечитывается вместе "
        "с картой транспорта — опознаёт аккаунт, когда в словаре вызывающего нет id"),
    "services/account_manager.py:_ACC_DEVICE": (
        "сохранённое устройство аккаунта из tg_accounts, перечитывается вместе с "
        "картой транспорта — добирает устройство, которого нет в выборке"),
    "services/account_manager.py:_ACC_SESSION": (
        "обратная сторона _SESSION_ACC: по ней снимается старый ключ при смене сессии"),
    "services/account_gate.py:_STATUS": (
        "копия tg_accounts.acc_status для двери к Telegram; перечитывается "
        "account_manager.prime_account_transport на каждой реплике"),
    "services/account_gate.py:_peer_flood_unsaved": (
        "очередь записи спам-блока, замеченного на входе, в tg_accounts "
        "(pacing_store.flush_peer_floods), как _dirty"),
    "services/account_gate.py:_ban_unsaved": (
        "очередь записи блокировки аккаунта, замеченной на входе, в tg_accounts "
        "(pacing_store.flush_bans), как _dirty"),
    "services/account_gate.py:_direct_unsaved": (
        "очередь записи действий мимо очереди операций в operation_audit "
        "(pacing_store.flush_direct_actions), как _dirty"),
    "services/account_manager.py:_OWNER_IPV6_SUBNET": "праймится из БД на старте операции",
    "services/account_manager.py:_OWNER_PROXY_POLICY": "праймится из БД на старте операции",
    "services/account_manager.py:_proxy_stats": "статистика прокси; сводная — в infra_memory",
    "services/brand_injection.py:_plan_cache": "тариф бота, читается из БД",
    "services/brand_injection.py:_user_plan_cache": "тариф пользователя, читается из БД",
    "services/broadcaster.py:_bot_tier_cache": "тариф бота с TTL",
    "services/contacts_hub/search_engine.py:_cache": "кэш результатов поиска",
    "services/fleet_governor.py:_CACHE": "множитель темпа с TTL",
    "services/mass_inviter_engine.py:_ENTITY_CACHE": (
        "разрешённая сущность группы по (acc_id, group_ref) — чтобы уже вступивший "
        "аккаунт не дёргал флуд-лимитированный CheckChatInviteRequest на каждый батч; "
        "best-effort, access_hash пер-аккаунтный и стабильный, потеря при рестарте "
        "безвредна (перерезолвится)"),
    "services/op_worker.py:_DISPATCH": (
        "таблица «op_type → исполнитель»; собирается один раз из кода модуля и "
        "дальше только читается — расходиться между процессами нечему"),
    "services/geo_tempo.py:_CC_TZ": "страна→таймзона, справочник",
    "services/geo_tempo.py:_ZONE_WARNED": "де-дуп WARN о нерезолвящейся зоне, process-local",
    "services/audience_listener.py:_listening": "acc_id->TelegramClient подключённых слушателей, "
        "process-local; корректность держит op_worker.try_claim_account/release_accounts (в БД), "
        "не этот словарь — при рестарте переустановится со следующего tick()",
    "services/audience_listener.py:_paused": (
        "acc_id -> операции проверки этого процесса, поставившие приём на паузу; "
        "пауза касается только клиентов слушателя этого же процесса и гаснет, когда "
        "операции уходят из op_worker._active_op_ids; после рестарта пуста, вреда нет"),
    "services/audience_listener.py:_last_state": (
        "последнее записанное в tg_accounts состояние приёма, только чтобы не писать "
        "одно и то же раз в минуту; правда — в БД (schema_v502), после рестарта первая "
        "запись повторится, вреда нет"),
    "services/invite_engine.py:_link_cache": "инвайт-ссылки, перевыпускаются",
    "services/mini_app_api.py:_bot_username_cache": "имя бота, неизменно",
    "services/mini_app_api.py:_cache": "ответы API с TTL",
    "services/mini_app_api.py:_cache_life": (
        "срок жизни записей _cache с запасом (stale); живёт и умирает вместе "
        "с ними в этом же процессе"),
    "services/mini_app_api.py:_cache_gen": (
        "поколение кэша владельца: не даёт расчёту, начатому до его действия, "
        "лечь в _cache ЭТОГО процесса; другой процесс держит свой кэш и своё "
        "поколение, расхождение стоит только лишнего расчёта"),
    "services/mini_app_api.py:_cache_inflight": (
        "идущие расчёты ответа (одиночный полёт); между процессами общий расчёт "
        "не нужен — каждый просто посчитает свой"),
    "services/mini_app_api.py:_cache_refreshes": (
        "ссылки на фоновые обновления _cache, чтобы их не снял сборщик мусора"),
    "services/op_worker.py:_cancel_cache": "флаг отмены с коротким TTL; истина в БД",
    "services/op_worker.py:_cb_explained_until": (
        "троттлинг объяснения про открытый предохранитель по владельцу; сама "
        "цепь общая и живёт в БД (op_circuit_breaker), здесь лишь «этому "
        "владельцу уже написали». Расхождение реплик стоит одного лишнего "
        "сообщения, потеря при рестарте — тоже"),
    "services/organism/runner.py:_last_prune": "троттл ретеншена журнала",
    "services/proxy_selector.py:_datacenter_ip_cache": "признак датацентрового IP",
    "services/railway_api.py:_discovered": "id сервисов Railway, читаются по API",
}

# Память — только кэш; истина лежит в БД и перечитывается.
DB_BACKED: dict[str, str] = {
    "services/owner_sessions.py:_REVOKED": (
        "завершённые входы владельца: истина — owner_sessions.revoked_at, цикл "
        "run_revocation_sync сверяет память с базой раз в 15 с во всех ролях"),
    "services/ecosystem_copilot.py:_snooze_until": "platform_settings, перечитывается циклом",
    "services/infra_copilot.py:_snooze_until": "platform_settings, перечитывается циклом",
    "services/flood_engine.py:_flood_state": "гидрируется из БД на старте операции",
    "services/flood_engine.py:_hydrated": "отметка «уже гидрировали» для _flood_state",
    "services/flood_engine.py:_hydrated_at": (
        "когда аккаунт гидрировали: состояние перечитывается из базы не реже "
        "раза в минуту, чтобы аккаунт после соседнего процесса пришёл свежим"),
    "services/flood_engine.py:_dirty": (
        "очередь записи обучаемого состояния в account_pacing_state "
        "(services/pacing_store.py), как _dirty_account_keys у infra_memory"),
    "services/flood_engine.py:_request_floor": (
        "нижний порог паузы Telegram по (аккаунт, вид запроса), замеченный "
        "клиентом аккаунта; пауза аккаунта из него дописывается в tg_accounts "
        "через _floor_unsaved → pacing_store.flush_flood_floor"),
    "services/flood_engine.py:_floor_unsaved": (
        "очередь записи паузы аккаунта в tg_accounts (pacing_store), как _dirty"),
    "services/infra_memory.py:_account_memory": "infra_memory_accounts, флаш приростом",
    "services/infra_memory.py:_proxy_memory": "infra_memory_proxies, флаш приростом",
    "services/infra_memory.py:_dirty_account_keys": "очередь флаша",
    "services/infra_memory.py:_dirty_proxy_keys": "очередь флаша",
    "services/op_circuit_breaker.py:_circuit_breaker_state": "op_circuit_breaker, решение под блокировкой строки",
    "services/llm_gate.py:_STATE": "llm_cooldowns, кэш пауз перечитывается раз в 30 с",
    "services/pace_guard.py:_WINDOWS": (
        "окна лимитов темпа по (аккаунт, вид): свои действия уходят в "
        "account_pace_events, чужие дочитываются циклом pacing_store раз в 5 с"),
    "services/pace_guard.py:_NEXT_AT": (
        "минимальный интервал до следующего действия; после рестарта "
        "восстанавливается по последнему действию окна не точнее интервала"),
    "services/pace_guard.py:_UNSAVED": "очередь записи в account_pace_events (pacing_store)",
    "services/pace_guard.py:_POLICIES": "account_pace_policy, перечитывается раз в 30 с",
    "services/platform_switches.py:_OVERRIDE": "platform_settings, перечитывается раз в 30 с",
    "services/platform_switches.py:_STATE": "пул и время последнего перечитывания platform_settings",
    "services/pace_guard.py:_LIMITS_CACHE": "производное от _POLICIES",
    "services/pace_guard.py:_hydrated": "отметка «окна уже дочитаны из базы за сутки» этим процессом",
    "services/pace_guard.py:_last_seen_id": "до какой строки account_pace_events дочитаны чужие действия",
    "services/pace_guard.py:_last_policy_at": "троттл перечитывания account_pace_policy",
    "services/pace_guard.py:_last_prune_at": "троттл уборки хвоста account_pace_events",
    "services/pace_guard.py:_SELF_IMPOSED": (
        "отметка «эту паузу выписал предохранитель» на 2 минуты, читается тем "
        "же процессом сразу после отказа двери; сама пауза пишется в tg_accounts"),
}

# Расхождение реально стоит качества, но пока принято. СПИСОК НЕ ДОЛЖЕН РАСТИ.
KNOWN_DIVERGENCE: dict[str, str] = {
    "services/recovery_engine.py:_last_account_recovery":
        "троттл восстановления: реплики могут повторить попытку",
    "services/recovery_engine.py:_last_proxy_recovery": "то же для прокси",
    "services/auto_responder.py:_cycle_rule_counts": "лимит срабатываний правила за круг → N×",
    "services/auto_responder.py:_dead_token_cooldown": "пауза по мёртвому токену → повторные попытки",
    "services/chat_guard.py:_FLOOD": "антифлуд чата считается по процессу → порог мягче",
    "services/resource_selector.py:_account_usage": "равномерность ротации аккаунтов",
    "services/session_simulator.py:_adaptive_data": "адаптация поведения, копится заново",
    "services/ai_providers.py:_KEY_OVERRIDES": "ключ, заданный в рантайме, виден одному процессу",
    "services/metrics.py:_counters": "метрики процесса; агрегируются на стороне сборщика",
    "services/metrics.py:_gauges": "то же: значения процесса, суммирует сборщик",
    "services/metrics.py:_sums": "то же: гистограммы процесса, суммирует сборщик",
    "services/draft_stream.py:_UNSUPPORTED": (
        "токены, для которых Telegram не знает sendMessageDraft; разойдётся — "
        "каждый процесс узнает это сам, одним лишним запросом за ответ"),
    "services/ask_friends.py:_NO_MEDIA": (
        "боты, чей Bot API не принял медиа в вариантах опроса; разойдётся — "
        "каждый процесс узнает это сам, одним лишним запросом на опрос"),
    "services/proxy_scraper.py:_pool_updated_at": "остаток удалённого free-pool",
    "services/proxy_scraper.py:_valid_pool": "остаток удалённого free-pool",
}

REGISTRY: dict[str, str] = {}
for _group in (PROCESS_LOCAL, CACHE, DB_BACKED, KNOWN_DIVERGENCE):
    REGISTRY.update(_group)


# ── Тесты ─────────────────────────────────────────────────────────────────────

def test_every_mutable_global_is_classified():
    """Храповик: новый изменяемый глобал обязан получить группу и причину."""
    unknown = sorted(detect() - set(REGISTRY))
    assert not unknown, (
        "новое состояние в памяти процесса без классификации:\n  "
        + "\n  ".join(unknown)
        + "\n\nОтветьте на один вопрос: что случится, если это разойдётся между "
          "процессами (роли web/worker, несколько реплик)?\n"
          "  • корректность/доступ  → в БД, как platform_admin_sessions и "
          "op_circuit_breaker;\n"
          "  • иначе                → впишите в PROCESS_LOCAL / CACHE / "
          "DB_BACKED / KNOWN_DIVERGENCE в этом файле с причиной."
    )


def test_registry_has_no_stale_entries():
    """Реестр не должен превращаться в кладбище: удалили глобал — уберите запись."""
    found = detect()
    stale = sorted(k for k in REGISTRY if k not in found)
    assert not stale, (
        "в реестре есть записи о том, чего в коде уже нет:\n  " + "\n  ".join(stale))


def test_every_entry_carries_a_reason():
    empty = sorted(k for k, v in REGISTRY.items() if len(v.strip()) < 10)
    assert not empty, f"записи без внятной причины: {empty}"


def test_no_duplicate_classification():
    """Один глобал — одна группа: иначе классификация ничего не значит."""
    seen: dict[str, str] = {}
    dupes = []
    for gname, group in (("PROCESS_LOCAL", PROCESS_LOCAL), ("CACHE", CACHE),
                         ("DB_BACKED", DB_BACKED),
                         ("KNOWN_DIVERGENCE", KNOWN_DIVERGENCE)):
        for key in group:
            if key in seen:
                dupes.append(f"{key}: {seen[key]} и {gname}")
            seen[key] = gname
    assert not dupes, dupes


def test_known_divergence_does_not_grow():
    """Принятый долг не должен расти: новое состояние с ценой — сразу в БД."""
    assert len(KNOWN_DIVERGENCE) <= 15, (
        f"список принятых расхождений вырос до {len(KNOWN_DIVERGENCE)}. "
        "Это не место для новых записей — выносите состояние в БД. "
        "Уменьшили список? Опустите и порог, чтобы храповик не откатывался."
    )


def test_db_backed_entries_really_touch_the_database():
    """Пометка DB_BACKED — обещание. Проверяем, что модуль правда ходит в БД."""
    liars = []
    for key in DB_BACKED:
        rel, _name = key.rsplit(":", 1)
        src = open(os.path.join(ROOT, rel), encoding="utf-8", errors="ignore").read()
        if not any(w in src for w in ("pool.execute", "pool.fetch", "conn.execute",
                                      "conn.fetch", "set_platform_setting")):
            liars.append(key)
    assert not liars, (
        "помечено как «истина в БД», но обращений к БД в модуле нет: " + str(liars))


def test_detector_actually_detects():
    """Детектор, который ничего не находит, — зелёный и бесполезный."""
    found = detect()
    assert len(found) > 40, f"детектор нашёл всего {len(found)} — похоже, он сломан"
    assert "services/op_circuit_breaker.py:_circuit_breaker_state" in found
    assert "services/infra_memory.py:_account_memory" in found


def test_detector_ignores_constants_and_locals():
    """Ложные срабатывания обесценивают храповик: его начнут обходить."""
    tree = ast.parse(
        "X = {}\n"
        "LIMIT = 5\n"
        "def f():\n"
        "    y = {}\n"
        "    y['a'] = 1\n"
        "    return LIMIT\n"
        "def g():\n"
        "    X = {}\n"          # локальная тень — не мутация глобала
        "    X['a'] = 1\n")
    assert _mutated_in_functions(tree, _module_globals(tree)) == set()

    tree2 = ast.parse("X = {}\ndef f():\n    X['a'] = 1\n")
    assert _mutated_in_functions(tree2, _module_globals(tree2)) == {"X"}


# ── Обещание защиты в причине — тоже обещание ─────────────────────────────────
#
# Запись реестра читают как документацию: следующий человек (или агент) верит
# ей и НЕ идёт проверять. Поэтому причина, которая говорит «от беды между
# процессами защищает такой-то модуль», обязана быть правдой.
#
# Как раз на этом реестр и соврал: у `auto_responder._poll_tasks` стояло «от
# двойного опроса одного бота между процессами защищает replica_guard», а
# `replica_guard` вторую реплику не запрещает — он про неё только пишет
# log.critical, и в самом `auto_responder` нет ни одной ссылки на него.

_GUARD_CLAIM = re.compile(
    r"(?<!не )(?:защищает|запрещает|гарантирует)\s+replica_guard"
    r"|replica_guard\s+(?:защищает|запрещает|гарантирует)")


def _guard_claims(reason: str) -> bool:
    """Утверждает ли причина, что от беды защищает `replica_guard`."""
    return bool(_GUARD_CLAIM.search(" ".join(reason.split())))


def test_the_measurer_tells_a_claim_from_a_denial():
    """Сначала проверяем измеритель: отрицание — не обещание.

    Без этой проверки правка-исправление (которая тоже упоминает модуль, но
    чтобы сказать «он НЕ защищает») выглядела бы для храповика таким же
    враньём, как и само вранье, — и храповик начали бы обходить.
    """
    assert _guard_claims(
        "сильные ссылки на задачи опроса ботов ЭТОГО процесса; от двойного "
        "опроса одного бота между процессами защищает replica_guard")
    assert _guard_claims("вторую реплику с циклами запрещает replica_guard")
    assert not _guard_claims(
        "replica_guard вторую реплику не запрещает, а только пишет log.critical")
    assert not _guard_claims(
        "Один процесс с фоновыми циклами — это РАСКЛАДКА, а не запрет: "
        "replica_guard про вторую реплику только громко пишет в лог")
    assert not _guard_claims("задача живёт в цикле событий процесса")


def test_a_reason_claiming_a_guard_is_checked_against_the_code():
    """Причина обещает защиту модулем — значит модуль хотя бы упомянут в файле."""
    liars = []
    for group in (PROCESS_LOCAL, CACHE, DB_BACKED, KNOWN_DIVERGENCE):
        for key, reason in group.items():
            if not _guard_claims(reason):
                continue
            rel, _name = key.rsplit(":", 1)
            src = open(os.path.join(ROOT, rel), encoding="utf-8",
                       errors="ignore").read()
            if "replica_guard" not in src:
                liars.append(key)
    assert not liars, (
        "причина обещает защиту replica_guard, но в модуле нет ни одной "
        "ссылки на него — обещание ложное: " + str(liars))

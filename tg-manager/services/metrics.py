"""Метрики процесса в формате Prometheus — без новых зависимостей.

Находка аудита №6: в проекте не было ни метрик, ни трассировки, ни агрегации
ошибок — единственным инструментом наблюдения оставались логи. Для платформы,
выполняющей необратимые массовые действия чужими аккаунтами, это означает, что о
деградации узнаёшь из жалобы клиента. Симптом виден в истории самого продукта:
диагноз «работали 0 из 28» ставился по скриншотам отчёта, а не по графику.

Почему свой модуль, а не prometheus_client: зависимости в проекте курируются
(requirements.txt со сроком ревизии), а нужного здесь — четыре счётчика и
текстовый вывод — на 100 строк. Формат совместим с любым Prometheus-совместимым
сборщиком, так что переезд на библиотеку потом ничего не сломает.

Всё считается В ПАМЯТИ ПРОЦЕССА и это ОСОЗНАННО: метрики per-process — норма для
Prometheus (сборщик сам агрегирует по инстансам). Важное следствие для ROLE:
у процесса-воркера своего HTTP нет, его метрики отдаёт только собственный
endpoint, если его поднимут; пока воркер не выделен, всё видно на web.
"""
from __future__ import annotations

import logging
import threading
import time

_lock = threading.Lock()

# {(имя, (метки...)) -> число}
_counters: dict[tuple, float] = {}
# {(имя, (метки...)) -> [сумма, количество]} — для средних (задержка операций)
_sums: dict[tuple, list] = {}
# {имя -> значение} — мгновенные показатели (насыщение пула)
_gauges: dict[tuple, float] = {}

_HELP = {
    # HTTP мини-аппа (services/http_metrics.py): route — шаблон пути.
    "infragram_http_requests_total": "HTTP-запросы к мини-аппу по шаблону пути, методу и классу статуса",
    "infragram_http_request_seconds_sum": "Суммарное время ответа HTTP-ручек, сек",
    "infragram_http_request_seconds_count": "Число ответов HTTP-ручек",
    "infragram_http_request_max_seconds": "Самый долгий ответ ручки за минуту, сек",
    # Сторож цикла событий (services/loop_lag.py): насколько опаздывает любой
    # ответ процесса — бот, мини-апп и операции делят один цикл.
    "infragram_event_loop_lag_seconds": "Последняя задержка цикла событий, сек",
    "infragram_event_loop_lag_max_seconds": "Максимальная задержка цикла событий за минуту, сек",
    "infragram_service_stalled_seconds": "Сколько фоновый сервис стоит на одном и том же ожидании, сек (0 — работает или в простое)",
    "infragram_service_stalls_total": "Зависания фоновых сервисов (одно ожидание дольше порога)",
    "infragram_service_restarts_total": "Авто-перезапуски зависших фоновых сервисов сторожем (снят повисший проход)",
    "infragram_event_loop_stalls_total": "Замирания цикла событий дольше порога (весь процесс не отвечал)",
    "infragram_operations_total": "Операции по типу и исходу",
    # Локальное распознавание речи (services/local_stt.py): text, empty (тишина), fail.
    "infragram_stt_total": "Распознавания голосовых локальной моделью по исходу (text, empty, fail)",
    # Канарейка массовых возможностей (services/mass_rollout.py).
    "infragram_invite_bulk_decisions_total": "Решения о пакетном инвайте на операцию: путь (bulk/single) и причина (kill, explicit, global, canary_owner, canary_pct, off)",
    "infragram_invite_bulk_batches_total": "Пакетные батчи инвайта по исходу (ok, fallback, peer_flood, flood_wait, fatal)",
    "infragram_invite_bulk_skipped_total": "Батчи, ушедшие поштучно вопреки решению о пакете (breaker, batch_too_big)",
    "infragram_invite_bulk_breaker_trips_total": "Срабатывания предохранителя пакетного инвайта (пакет выключен в процессе на остывание)",
    "infragram_invite_bulk_breaker_open": "Пакетный инвайт выключен предохранителем в этом процессе (1/0)",
    "infragram_executor_follower_cap": "Потолок операций процесса без лидерства при горизонтальном исполнителе",
    # Исполнитель сценариев (services/workflow_runtime.py).
    "infragram_workflow_runs_finished_total": "Завершённые прогоны сценариев по исходу (completed, failed, expired…)",
    "infragram_workflow_steps_claimed_total": "Прогоны сценариев, взятые исполнителем на шаг",
    "infragram_workflow_step_lag_seconds": "Опоздание самого просроченного шага сценария в последней пачке, сек",
    "infragram_operation_seconds_sum": "Суммарная длительность операций, сек",
    "infragram_operation_seconds_count": "Число завершённых операций",
    "infragram_flood_events_total": "События FloodWait/PeerFlood",
    "infragram_rbu_frozen_total": (
        "Заморозки подписчиков механизмом Restrict Bot Usage "
        "(services/restrict_bot_usage): неподтверждённый человек отсечён от "
        "бота во время всплеска /start"),
    "infragram_rbu_description_blanked_total": (
        "Переключения описания бота механизмом Restrict Bot Usage по метке "
        "action (blank — обнулено на время всплеска, restore — восстановлено)"),
    "infragram_pacing_sync_errors_total": (
        "Сбои обмена темпом флота с базой (services/pacing_store): пока они "
        "идут, процесс решает по своим исходам, а соседи его флудов не видят"),
    "infragram_pacing_sync_stalled_total": (
        "Обмен темпом флота с базой не проходит дольше минуты подряд (одна "
        "запись на эпизод): накопленные флуды и осторожность аккаунтов ждут в "
        "памяти и потеряются, если процесс перезапустится раньше базы"),
    # Механизмы надёжности очереди. Без этих счётчиков их срабатывания видны
    # только в логах: снаружи операция просто «не доехала», и понять, почему
    # именно — прервана по времени, отложена платформой или остановлена как
    # ядовитая — можно было лишь чтением логов постфактум.
    "infragram_op_timeouts_total": "Операции, прерванные по потолку прогона",
    "infragram_op_revives_total": "Возвраты операции в очередь после падения/зависания воркера",
    "infragram_op_poisoned_total": "Операции, остановленные по исчерпании бюджета живучести",
    "infragram_op_flood_defers_total": "Операции, отложенные до конца длинной флуд-паузы",
    "infragram_alert_channel_expiry_warnings_total":
        "Предупреждения владельцу о том, что получатель защитных тревог скоро истечёт",
    "infragram_op_ceiling_resumes_total": "Здоровые длинные операции, продолженные повтором после потолка прогона",
    "infragram_flood_sleep_truncated_total": "Флуд-паузы, урезанные внутри прогона",
    "infragram_journal_read_failures_total":
        "Отказов прочитать журнал целей: операция отложена, чтобы не повторить сделанное",
    "infragram_account_lease_renew_drift_total":
        "Аккаунтов, у которых аренду снял кто-то другой, пока операция ими работала",
    "infragram_account_lease_regained_total":
        "Аккаунтов, чья пропавшая аренда взята заново до истечения TTL",
    "infragram_op_close_write_failures_total":
        "Сбои записи финала операции (исход не сохранён, строка осталась running)",
    "infragram_maintenance_step_failures_total":
        "Сбои шагов обслуживания воркера (сторожа, уборка, оповещения)",
    "infragram_broadcast_stop_write_failures_total":
        "Сбои записи остановки рассылки (риск воскрешения после рестарта)",
    "infragram_long_flood_stops_total":
        "Аккаунт закончил прогон из-за паузы Telegram длиннее допустимой",
    "infragram_recurring_chains_repaired_total":
        "Продолженные расписания, оборвавшиеся на закрытии круга",
    "infragram_invite_dedup_read_failures_total":
        "Сбои чтения журнала приглашений (дедуп на прогоне не действует)",
    "infragram_opt_out_read_failures_total":
        "Сбои чтения реестра «не писать» (фильтр на прогоне не действует)",
    "infragram_daily_limit_read_failures_total":
        "Сбои чтения суточного счёта действий (лимит на прогон не сработает)",
    "infragram_flood_pause_cut_by_cancel_total":
        "Флуд-паузы, прерванные отменой владельца (флот освободился раньше)",
    "infragram_op_fleet_starved_total":
        "Операции, закрытые из-за того, что свободных аккаунтов так и не стало",
    "infragram_executor_lease_errors_total":
        "Сбоев запроса аренды исполнителя (держатель в пределах срока работает "
        "дальше, не-держатель очередь не берёт)",
    "infragram_executor_lease_lost_total":
        "Держатель не смог продлить аренду исполнителя дольше её срока и "
        "отпустил очередь — операции стояли, пока база не ответила",
    "infragram_executor_lease_denied_total":
        "Кругов цикла, на которых процесс НЕ разбирал очередь: аренда у другого",
    "infragram_executor_standdowns_total":
        "Сдач аренды на ходу: процесс гасил идущие операции и отпускал аккаунты",
    "infragram_executor_fenced_ops_total":
        "Операций, погашенных исполнителем, потому что их уже выполняет другой "
        "процесс (этот считали умершим — цикл стоял дольше окна хартбита)",
    "infragram_owner_interrupts_total":
        "Идущих проходов, остановленных по кнопке владельца (метка reason: "
        "pause — пауза на ходу, accounts — снят аккаунт, cancel — исполнитель "
        "не ответил на отмену и задача снята силой)",
    "infragram_op_cancel_orphans_closed_total":
        "Отменённых операций, итог которым дописал сторож (воркер умер между "
        "отменой и сворачиванием)",
    "infragram_notifications_undelivered_total":
        "Недоставленные уведомления владельцу: ОКОНЧАТЕЛЬНО — очередь доставки "
        "не взяла их или сутки повторов не помогли",
    "infragram_notifications_deferred_total":
        "Уведомления, которые Telegram не принял с первых попыток и которые "
        "ушли в очередь доставки (services/notify_outbox) — ещё не потеря",
    "infragram_notifications_redelivered_total":
        "Проходы очереди доставки, на которых отложенные уведомления дошли",
    "infragram_notifications_recipient_gone_total":
        "Уведомления, которые Telegram отклонил навсегда (получатель заблокировал "
        "бота, не нажимал /start или удалил аккаунт) — не сбой доставки",
    "infragram_notifications_bad_content_total":
        "Отчёт не приняли из-за самого текста (битый HTML или длина >4096): "
        "аварийная отправка простым текстом тоже не прошла — чинить формат отчёта",
    "infragram_budget_write_failures_total":
        "Потерянные записи суточного счёта действий (аккаунт могут взять сверх лимита)",
    "infragram_strike_history_write_failures_total":
        "Потерянные записи истории ударов (интервал повтора по цели перестаёт действовать)",
    "infragram_restriction_write_failures_total":
        "Потерянные сигналы об ограничении аккаунта (карантин и защита от волны банов его не увидят)",
    "infragram_op_report_after_close_total":
        "Падения отчёта об УЖЕ закрытой операции (исход в БД верный, сообщение или график могли не уйти)",
    "infragram_requeue_write_failures_total":
        "Сбои записи решения о повторе операции (операция осталась закрытой, хотя ошибка была ретраевой)",
    "infragram_anti_storm_arm_write_failures_total":
        "Незаписанные включения защиты от волны банов (флот продолжает работать в полном темпе во время чистки)",
    "infragram_anomaly_check_failures_total":
        "Сбои проверок разбора аномалий по метке detector (ослепший глаз неотличим от здорового продукта)",
    "infragram_dm_campaign_relaunch_merged_total":
        "Повторные нажатия «запустить кампанию ЛС», слитые в одну кампанию "
        "(иначе те же люди получили бы то же письмо дважды)",
    "infragram_gp_plan_relaunch_merged_total":
        "Повторные нажатия «запустить план присутствия», слитые в один план по "
        "метке asset_type (иначе флот создал бы те же каналы, группы и ботов "
        "по второму разу)",
    "infragram_submit_deduped_total":
        "Повторные постановки операции, слитые в одну по метке op_type (двойной "
        "тап и повтор клиента после таймаута). Ноль по типу, который владелец "
        "запускает кнопкой, значит дедуп по нему слеп, а не что тапов не было",
    "infragram_queue_frozen_check_failures_total":
        "Сбои проверки «очередь не разбирается» (детектор остановки исполнителя ослеп, "
        "и остановка выглядит обычным ожиданием)",
    "infragram_executor_standdown_tasks_left_total":
        "Задачи операций, не свернувшиеся за отведённое время при передаче "
        "очереди другому процессу (их сессии могут достаться двум процессам "
        "сразу)",
    "infragram_unplanned_write_cancel_failures_total":
        "Защитные записи, потерянные НЕ на плановой остановке: передача "
        "очереди другому процессу или снятие зависшего прогона",
    "infragram_shield_apply_write_failures_total":
        "Решения Account Shield (охлаждение, пауза), которые не удалось "
        "записать: аккаунт признан опасным и остался активным",
    "infragram_protective_write_cancelled_total":
        "Защитные записи, не состоявшиеся из-за остановки процесса (деплой, "
        "передача очереди): потеря настоящая, но это не отказ базы",
    "infragram_journal_write_failures_total":
        "Потерянные строки успеха в журнале целей (повтор сделает цель второй раз)",
    "infragram_account_cooldown_write_failures_total":
        "Потерянные записи паузы аккаунта (аккаунт останется доступным сразу после флуда)",
    "infragram_account_rest_write_failures_total":
        "Потерянные записи отдыха аккаунта после тяжёлого прогона (после рестарта "
        "он снова выглядит отдохнувшим)",
    "infragram_broadcast_pin_write_failures_total":
        "Незакреплённые id рассылок (рассылка не запущена и снята, чтобы "
        "повтор операции не отправил сообщение всей аудитории второй раз)",
    "infragram_broadcast_twin_blocked_total":
        "Вторые залпы, которые не ушли: по боту уже идёт рассылка с тем же "
        "текстом на всю аудиторию, и эта снята, чтобы подписчики не получили "
        "сообщение дважды",
    "infragram_network_node_mark_write_failures_total":
        "Связка: сколько раз не удалось запомнить созданный узел. Операция "
        "закрывалась как частично выполненная: без отметки следующий прогон "
        "создал бы второй такой же канал",
    "infragram_gp_asset_mark_write_failures_total":
        "Global Presence: сколько раз не удалось записать id созданного канала "
        "или бота. Цель закрывалась на месте: без отметки разбор брошенных "
        "целей вернул бы её в очередь и аккаунт создал бы второй ресурс",
    "infragram_network_broadcast_mark_write_failures_total":
        "Сетевая рассылка: сколько раз не удалось закрепить бота за операцией. "
        "Рассылка по нему не запускалась: без отметки повтор прогона отправил бы "
        "сообщение всей аудитории бота второй раз",
    "infragram_broadcast_subset_write_failures_total":
        "Несохранённые списки получателей рассылок (рассылка не запущена и "
        "снята, чтобы докатка не отправила её всей аудитории бота)",
    "infragram_broadcast_dedup_read_failures_total":
        "Непрочитанные списки доставленных у рассылок (рассылка отложена, "
        "чтобы не отправить сообщение всей аудитории второй раз)",
    "infragram_broadcast_send_exceptions_total":
        "Отправки рассылки бота, упавшие исключением. Получатель считается "
        "недоставленным, рассылка идёт дальше; рост — сбой шлюза или сессии",
    "infragram_broadcast_outage_waits_total":
        "Рассылки, которые на старте не достучались до Telegram и ждут его в "
        "своём процессе, перепроверяя связь, а не до перезапуска",
    "infragram_dm_dedup_write_failures_total":
        "Непоставленные метки дедупа ЛС (сообщение не отправлено, чтобы не "
        "написать человеку второй раз)",
    "infragram_dm_unmark_failures_total":
        "Не снятые предзаписи ЛС (человек числится получившим сообщение, "
        "хотя Telegram его не рассматривал)",
    "infragram_dm_settle_write_failures_total":
        "Незаписанные исходы ЛС (счёт по статусам кампании расходится с тем, "
        "что реально произошло)",
    "infragram_invite_dedup_write_failures_total":
        "Потерянные записи дедупа инвайта (следующий прогон может пригласить повторно)",
    "infragram_invite_unmark_failures_total":
        "Не снятые предзаписи инвайта (цели помечены приглашёнными, хотя их "
        "Telegram не рассматривал — больше их не позовут)",
    "infragram_growth_dedup_read_failures_total":
        "Непрочитанные списки отработанных групп Growth Agent (операция отложена "
        "на повтор, чтобы промо не ушло в те же группы второй раз)",
    "infragram_background_writes_dropped_total":
        "Фоновые записи (телеметрия, журнал соответствия, конверсии), не "
        "успевшие лечь до остановки процесса и отменённые — они потеряны",
    "infragram_protective_alerts_no_recipient_total":
        "Оповещения о сбое защитных записей, которые отправлять некому "
        "(ADMIN_IDS пуст) — о поломке защиты не узнаёт никто",
    "infragram_growth_dedup_write_failures_total":
        "Незаписанные группы Growth Agent (поста в такую группу не было: иначе "
        "следующий запуск отправил бы туда промо второй раз)",
    "infragram_recurring_reschedule_failures_total":
        "Повторяющиеся операции, у которых не удалось поставить следующий запуск",
    "infragram_op_owner_sem_defers_total":
        "Операции, возвращённые в очередь: место на владельца не освободилось",
    "infragram_op_physics_samples_omitted_total": (
        "Не переданные в риск-модель записи: итог операции не подтверждает исход аккаунта"
    ),
    "infragram_op_stalls_total": "Операции, о застревании которых предупредили владельца",
    "infragram_op_shared_account_joins_total": (
        "Аккаунты, которые операция взяла поверх уже идущей на них операции "
        "(совместная работа, FLEET_SHARED_SESSIONS)"),
    "infragram_shared_session_acquires_total": (
        "Взятия общего подключения аккаунта: connected — новое подключение, "
        "reused — уже открытое"),
    "infragram_shared_session_closes_total": (
        "Закрытия общего подключения аккаунта по причине: idle, dead, dropped, poisoned, stalled, "
        "yield (держатель присутствия уступил сессию отдельному подключению)"),
    "infragram_keep_online_pings_total": (
        "Отметки «в сети» (account.updateStatus) от держателя присутствия флота"),
    "infragram_keep_online_drops_total": (
        "Сбои держателя присутствия: подключение или отметка «в сети» не прошли"),
    "infragram_keep_online_reconnects_total": (
        "Переподключения держателя присутствия после потери подключения"),
    "infragram_keep_online_floods_total": (
        "FloodWait, полученные держателем присутствия (аккаунт уходит на паузу)"),
    "infragram_keep_online_yields_total": (
        "Сессии, которые держатель присутствия уступил отдельному подключению"),
    "infragram_shared_session_paced_total": (
        "Запросы, задержанные общим темпом аккаунта, пока его делят несколько дел"),
    "infragram_shared_session_stalls_total": (
        "Общие подключения аккаунта, признанные зависшими: запрос не получил "
        "ответа, и ни один другой запрос не получил ответа за то же время — "
        "подключение закрыто, следующий держатель получит новое"),
    "infragram_tg_connect_retry_total": (
        "Повторы подключения к Telegram после сетевого сбоя тем же транспортом: "
        "retry — повтор начат, recovered — связь восстановлена повтором, "
        "failed — попытки кончились, ошибка ушла в операцию"),
    "infragram_tg_link_probe_total": (
        "Сторож связи с Telegram: пинг молчащего подключения. alive — живо, "
        "dead — переподключение тем же транспортом, recovered — запрос выполнен "
        "после переподключения"),
    "infragram_shared_session_detached_total": (
        "Держатели общего подключения, ушедшие в отдельный клиент (обращение до connect)"),
    "infragram_session_deaths_total": "Смерти сессий (auth key убит)",
    "infragram_account_identity_completed_total": (
        "Клиент аккаунта собран по неполному словарю: id, устройство или прокси "
        "добраны по сессии на общем входе"),
    "infragram_pace_guard_total": (
        "Предохранитель темпа аккаунтов (services/pace_guard): waited — дверь "
        "выждала интервал между действиями, refused — лимит в час или в "
        "сутки исчерпан, запрос до Telegram не дошёл"),
    "infragram_flood_floor_events_total": (
        "Паузы Telegram на общем входе: noted — замечена, refused — запрос "
        "остановлен до истечения паузы и до Telegram не дошёл"),
    "infragram_restricted_account_refusals_total": (
        "Запросы, не отправленные с аккаунта под спам-блоком или заморозкой"),
    "infragram_db_pool_connections": "Соединения пула БД",
    "infragram_db_pool_waiters": "Сколько обращений ждут соединения пула БД прямо сейчас",
    "infragram_db_pool_acquire_wait_seconds_sum": "Суммарное ожидание соединения пула БД, сек",
    "infragram_db_pool_acquire_wait_seconds_count": "Число взятий соединения пула БД",
    "infragram_db_pool_slow_acquires_total": "Взятий соединения пула БД с ожиданием дольше 100 мс",
    "infragram_db_pool_acquire_wait_max_seconds": "Худшее ожидание соединения пула БД за минуту, сек",
    "infragram_bot_stale_updates_skipped_total":
        "Личные сообщения боту, пропущенные как устаревшие: пролежали у Telegram "
        "дольше STALE_UPDATE_MAX_AGE_SEC, пока бот не работал",
}


def _key(name: str, labels: dict | None) -> tuple:
    if not labels:
        return (name, ())
    return (name, tuple(sorted((str(k), str(v)) for k, v in labels.items())))


def inc(name: str, labels: dict | None = None, value: float = 1.0) -> None:
    """Увеличить счётчик. Никогда не бросает — метрика не должна ронять работу."""
    try:
        with _lock:
            k = _key(name, labels)
            _counters[k] = _counters.get(k, 0.0) + float(value)
    except Exception:
        pass


def observe(name: str, seconds: float, labels: dict | None = None) -> None:
    """Записать длительность (сумма+количество → среднее на стороне сборщика)."""
    try:
        with _lock:
            k = _key(name, labels)
            cur = _sums.setdefault(k, [0.0, 0.0])
            cur[0] += float(seconds)
            cur[1] += 1.0
    except Exception:
        pass


def gauge(name: str, value: float, labels: dict | None = None) -> None:
    """Мгновенный показатель (перезаписывается)."""
    try:
        with _lock:
            _gauges[_key(name, labels)] = float(value)
    except Exception:
        pass


def _fmt_labels(labels: tuple) -> str:
    if not labels:
        return ""
    inner = ",".join(f'{k}="{_escape(v)}"' for k, v in labels)
    return "{" + inner + "}"


def _escape(v: str) -> str:
    return str(v).replace("\\", "\\\\").replace('"', '\\"').replace("\n", " ")


def render() -> str:
    """Текст в экспозиционном формате Prometheus."""
    with _lock:
        counters = dict(_counters)
        sums = dict(_sums)
        gauges = dict(_gauges)

    lines: list[str] = []
    seen_help: set[str] = set()

    def _emit(name: str, labels: tuple, value: float, kind: str) -> None:
        if name not in seen_help:
            seen_help.add(name)
            if name in _HELP:
                lines.append(f"# HELP {name} {_HELP[name]}")
            lines.append(f"# TYPE {name} {kind}")
        lines.append(f"{name}{_fmt_labels(labels)} {value:g}")

    for (name, labels), v in sorted(counters.items()):
        _emit(name, labels, v, "counter")
    for (name, labels), (s, c) in sorted(sums.items()):
        _emit(f"{name}_sum", labels, s, "counter")
        _emit(f"{name}_count", labels, c, "counter")
    for (name, labels), v in sorted(gauges.items()):
        _emit(name, labels, v, "gauge")

    lines.append(f"infragram_metrics_scrape_timestamp {time.time():.0f}")
    return "\n".join(lines) + "\n"


def snapshot() -> dict:
    """Срез для тестов и отладки."""
    with _lock:
        return {
            "counters": {f"{n}{_fmt_labels(l)}": v for (n, l), v in _counters.items()},
            "sums": {f"{n}{_fmt_labels(l)}": tuple(v) for (n, l), v in _sums.items()},
            "gauges": {f"{n}{_fmt_labels(l)}": v for (n, l), v in _gauges.items()},
        }


def reset() -> None:
    """Только для тестов."""
    with _lock:
        _counters.clear()
        _sums.clear()
        _gauges.clear()



# Плановая ли остановка процесса. Ставится один раз из `op_worker.shutdown`
# (SIGTERM на деплое) и больше не снимается: процесс после этого умирает.
# Нужен, чтобы отличить потерю защитной записи на штатном выпуске от потери
# при передаче очереди или снятии зависшего прогона — первое случается на
# каждый пуш и тревогой быть не может, второе редко и обязано ею быть.
_shutting_down = False


def set_shutting_down(value: bool = True) -> None:
    """Отметить плановую остановку процесса. Зовётся из `op_worker.shutdown`."""
    global _shutting_down
    _shutting_down = bool(value)

def note_write_cancelled(
    module: str, where: str, ctx: str = "", lost: str = "",
) -> None:
    """Защитная запись не состоялась из-за ОТМЕНЫ задачи, а не отказа БД.

    Писатели защиты по всему проекту построены одинаково: попытка, пауза,
    вторая попытка, затем `log.error` и счётчик потери. Ловят они
    `except Exception`, а `asyncio.CancelledError` с Python 3.8 не
    `Exception` — то есть отмена проходила сквозь них без лога и без счётчика,
    и слепы они оказывались ровно к нашим собственным остановкам: SIGTERM на
    деплое и передача очереди другому процессу. Дороже всего это для отметок,
    которые пишутся ПОСЛЕ действия: остановка возвращает операции в очередь,
    то есть повторный прогон не «возможен», а гарантирован, и он сделает цель
    второй раз.

    Дверь одна: иначе у каждого писателя завёлся бы свой текст и свой счётчик,
    и общая картина «сколько защиты съели наши рестарты» не собиралась бы
    нигде.

    ОТМЕНУ ВЫЗЫВАЮЩИЙ ОБЯЗАН ПРОБРОСИТЬ (`raise` сразу после этого вызова):
    задача, не заметившая отмены, продолжает работать сессией, аренда которой
    уже снята, — это AUTH_KEY_DUPLICATED.

    Счётчик намеренно НЕ `*_failures_total` и НЕ в
    `op_worker._PROTECTIVE_FAILURE_COUNTERS`: деплой — штатное и частое
    событие, а тревога, приходящая владельцу на каждый выпуск, перестанет
    читаться, и в этом шуме потеряется настоящий сбой защиты.
    """
    try:
        logging.getLogger(module).warning(
            "%s: защитная запись не состоялась — задачу отменили%s (%s). "
            "Это остановка процесса, а не отказ базы, но потеря настоящая",
            str(module).rsplit(".", 1)[-1], ctx or "", lost or "неизвестно",
        )
    except Exception:
        pass
    planned = bool(_shutting_down)
    try:
        inc("infragram_protective_write_cancelled_total",
            {"where": str(where) or "unknown",
             "planned": "1" if planned else "0"})
    except Exception:
        pass
    if not planned:
        # НЕ плановая остановка — значит это не деплой, а передача очереди
        # другому процессу или снятие зависшего прогона сторожем живучести.
        # Такое случается редко, поэтому тревога владельцу здесь шума не даёт,
        # а потеря ровно та же: повторный прогон сделает цель второй раз.
        try:
            inc("infragram_unplanned_write_cancel_failures_total",
                {"where": str(where) or "unknown"})
        except Exception:
            pass

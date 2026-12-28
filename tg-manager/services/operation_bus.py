"""
Operation Bus — универсальный механизм постановки операций в очередь.

Заменяет прямые INSERT INTO operation_queue в 20+ handler-файлах.
Предоставляет единый API: submit / cancel / get_status / list_active.

Контракт:
  - Все op_type из OP_REGISTRY проходят через этот модуль
  - Прямые INSERT INTO operation_queue в новых handler'ах — запрещены
  - Существующие прямые INSERT — оставить как есть (инкрементальная миграция)
"""

from __future__ import annotations

import asyncio
import contextlib
import json
from datetime import datetime, timezone
import logging
from typing import Any, Optional

import asyncpg

from services import farm_standing_op, op_status
from services.factory_launch_receipts import FactoryLaunch, find_factory_receipt, lock_factory_launch

log = logging.getLogger(__name__)

def _dedup_status_sql() -> str:
    """Статусы, внутри которых повторный сабмит считается ТЕМ ЖЕ сабмитом.

    Берётся из единственного источника статусов (`services/op_status.py`), а не
    переписывается здесь руками. Здесь лежал ровно такой рукописный список — и
    это та же мина, на которой уже подрывались копии в `bot/handlers`: они не
    знали про 'partial', 'paused' и 'waiting_approval', появившиеся позже.
    Цена промаха именно в ЭТОМ месте выше всех: не знает дедуп про новый
    «в полёте» статус — двойной тап даёт ДВЕ операции, то есть двойной расход
    аккаунтов и удвоенный риск бана на самой баноопасной операции продукта.

    Почему `done` входит, а `partial`, `failed` и `cancelled` — нет: окно
    закрывает гонку «первый запрос уже успел завершиться УСПЕШНО», и повторный
    тап в эти секунды значит «я не увидел ответа», а не «сделай ещё раз».
    Операция, которая не доехала, повторного запуска владельцу не запрещает.
    """
    from services import op_status as _ost

    return "('" + "','".join(sorted(_ost.IN_FLIGHT | {_ost.DONE})) + "')"


# Окно идемпотентности постановки операции (сек). См. submit(dedup_window_sec).
# 20с покрывает и двойной тап (<1с), и retry клиента после таймаута, но слишком
# коротко, чтобы подавить намеренный повторный запуск позже.
DEFAULT_DEDUP_WINDOW_SEC = 20

# Окно для операций, чей дубль НЕЛЬЗЯ отменить: сообщение ушло подписчикам,
# инвайт отправлен, пост опубликован.
#
# 20 секунд не покрывали главный сценарий, ради которого окно и заводилось, —
# «повтор клиента после таймаута». Мини-апп ждёт ответа 30 секунд
# (FETCH_TIMEOUT_MS), потом показывает «сервер не отвечает», а владелец жмёт
# снова. Его второй тап приходит ПОЗЖЕ тридцатой секунды, то есть за пределами
# двадцатисекундного окна, — хотя первый запрос сервер уже обработал и
# операцию поставил. Окно, которое короче, чем клиент ждёт ответа, не может
# поймать повтор после таймаута по построению.
#
# 90 = 30 секунд ожидания клиента + минута на то, чтобы владелец увидел ошибку
# и нажал заново.
#
# ПОЧЕМУ НЕ ВСЕМ ТИПАМ. Длинное окно — это и подавление НАМЕРЕННОГО повтора:
# второй сабмит вернёт id первого, то есть второе действие молча не
# выполнится. Для рассылки по той же аудитории тем же текстом это именно то,
# что нужно. Для операции, где повтор — отдельное полезное действие (перевод
# подарка, заказ накрутки), молчаливое подавление было бы потерей действия,
# то есть лечением хуже болезни. Поэтому окно расширено точечно.
IRREVERSIBLE_DEDUP_WINDOW_SEC = 90

# Ключи params, которые НЕ являются частью личности операции: указатель на
# сообщение владельца с прогресс-баром. Это сообщение создаётся ДО постановки,
# поэтому у каждого тапа оно СВОЁ, и, попав в дедуп-идентичность, оно её ломает
# навсегда: params двух тапов не совпадут никогда, и окно идемпотентности не
# сработает ни разу. Цена промаха — вторая массовая публикация в канал от всех
# аккаунтов (или второй проход по профилям), то есть удвоенный риск бана.
# Префикс `_progress_` выбран намеренно: ключ с таким именем не может оказаться
# ЦЕЛЬЮ операции (а `chat_id`/`message_id` — могут, и вычёркивать их было бы
# опаснее самой болезни: два разных адресата слиплись бы в одну операцию).
DEDUP_COSMETIC_KEYS = ("_progress_chat_id", "_progress_message_id")

# ТА ЖЕ БОЛЕЗНЬ, ДРУГАЯ ПРИЧИНА: значение, которое вызывающий берёт из
# `random` на каждый вызов. `seed_shift` пакетного применения оформления
# (`_submit_bulk`) — ровно такое: без него повтор дал бы те же аватарки и те
# же кандидаты username, поэтому сдвиг там нужен. Но в личности операции он
# означает, что params двух тапов не совпадут НИКОГДА, и дедуп по этому типу
# слеп полностью: два тапа «Аватар» перерисовывают профили всему проекту
# дважды — удвоенная правка профилей на тех же аккаунтах.
#
# Вычёркиваем из личности, но ОСТАВЛЯЕМ в params: исполнителю сдвиг нужен, а
# намеренный повтор позже окна по-прежнему получит свой новый сдвиг и
# перерисует честно. Поэтому лечится именно вычёркиванием, а не отказом от
# случайного значения.
DEDUP_VOLATILE_KEYS = ("seed_shift",)

# Ключи, которые в сравнение идентичности не входят ни с какой стороны.
_DEDUP_EXCLUDED_KEYS = DEDUP_COSMETIC_KEYS + DEDUP_VOLATILE_KEYS


def quantized_schedule_iso(minutes: float, *, now: object = None) -> str:
    """Время отложенного запуска, одинаковое у двух тапов подряд.

    Окно идемпотентности `operation_bus.submit` сравнивает `scheduled_for`
    ТОЧНО. Время, посчитанное как «сейчас + N минут», у двух тапов различается
    микросекундами, поэтому дедуп не срабатывает НИ РАЗУ: в очередь встают две
    отложенные операции — две рассылки по той же аудитории, два одинаковых
    поста в тот же канал. Выполняются они с разницей в секунду, то есть и
    запрет живого двойника в исполнителе может не успеть помочь: первая на
    маленькой аудитории успеет закончиться раньше, чем начнётся вторая.

    Этим помощником обязано пользоваться КАЖДОЕ место, считающее время запуска
    от «сейчас» (сторож:
    tests/test_two_taps_on_a_timed_broadcast_are_one_send_postgres.py).

    Округляем ВВЕРХ до целой минуты. Вверх, а не вниз: округление вниз сдвинуло
    бы запуск раньше, чем владелец просил (для «через минуту» — почти на
    минуту), а отложенная рассылка, ушедшая раньше срока, — отдельная беда.
    Цена округления — меньше минуты задержки, и она владельцу не видна.
    """
    from datetime import datetime as _dt_q, timedelta as _td_q, timezone as _tz_q

    base = (now or _dt_q.now(_tz_q.utc)) + _td_q(minutes=float(minutes))
    if base.second or base.microsecond:
        base = base.replace(second=0, microsecond=0) + _td_q(minutes=1)
    return base.isoformat()


def _dedup_identity_params(stored: dict[str, Any],
                           excluded: tuple[str, ...] = _DEDUP_EXCLUDED_KEYS,
                           ) -> dict[str, Any]:
    """params без косметических и переменных ключей — то, по чему сравниваются
    два сабмита."""
    return {k: v for k, v in stored.items() if k not in excluded}

# ── Служебные строки журнала целей ───────────────────────────────────────────
# В operation_log исполнитель инвайта пишет не только цели, но и ШАГИ: выдачу
# админки ('promote'), промоут-трюк ('promote_trick'), фолбэк ссылкой в ЛС
# ('link_fallback'). Это строки о работе, а не о людях, и считать их целями
# нельзя — иначе:
#   * прогресс обгоняет аудиторию: «16 из 15» при 15 приглашённых;
#   * размер повтора считается как «всего минус закрытые» и выходит меньше
#     остатка — до трёх настоящих целей не пробуются повторно НИКОГДА;
#   * `collect_failed_targets` возвращает «promote_trick» как цель, и повтор
#     пытается пригласить пользователя с таким именем.
# Знание об этом уже жило в одном месте (`_dm_invite_followup` в op_worker,
# и даже там без 'link_fallback'); остальные пять читателей журнала считали
# служебные строки целями. Правда одна — здесь.
#
# Ещё три строки о работе, а не о людях (22.12): сверка админов флота
# ('reconcile'), переход в канал резерва ('overflow') и отказ АККАУНТУ — флуд,
# PeerFlood, нет прав приглашать ('account_error'). Последнюю раньше писали
# с целью «account error», и карточка считала флуд аккаунта второй упавшей
# целью, а повтор пробовал пригласить пользователя с таким именем.
SERVICE_TARGETS: tuple[str, ...] = (
    "promote", "promote_trick", "link_fallback", "reconcile", "overflow", "account_error")
# Подписи служебных строк для владельца: в журнале операции он видит не
# внутреннее имя («account_error»), а что это за строка.
SERVICE_TARGET_LABELS: dict[str, str] = {
    "promote": "Повышение до администратора",
    "promote_trick": "Повышение до администратора (обходной путь)",
    "link_fallback": "Приглашение ссылкой",
    "reconcile": "Сверка администраторов",
    "overflow": "Переход в резервный канал",
    "account_error": "Отказ аккаунту",
}
assert set(SERVICE_TARGET_LABELS) == set(SERVICE_TARGETS)
# Готовый фрагмент для SQL: без параметров, чтобы вставлять в любой запрос, не
# перенумеровывая $1..$N у вызывающего.
REAL_TARGET_SQL = (
    " AND target NOT IN (" + ", ".join(f"'{t}'" for t in SERVICE_TARGETS) + ") ")


class PlanRequiredError(PermissionError):
    """Операция требует платной подписки, а у владельца её нет.

    Централизует enforcement OP_REGISTRY[op]['min_plan'] в submit(): раньше
    min_plan только объявлялся, но проверялся исключительно в хендлерах — если
    хендлер забывал гейт, free-юзер мог поставить платную операцию.
    """

    def __init__(self, op_type: str, required_plan: str, *, quota_spent: bool = False) -> None:
        self.op_type = op_type
        self.required_plan = required_plan
        # Текст исключения — это РОВНО то, что увидит человек: сорок с лишним
        # хендлеров мини-аппа отдают его как `_err(str(exc), 403)`. Пока он был
        # английским («operation 'mass_invite' requires plan 'paid'»), владелец,
        # который по-английски не читает, получал непонятную техническую строку.
        # Хуже того, единый маркер пейволла в `_err` ставится по слову
        # «подписка» — без него отказ показывался сухим тостом вместо экрана
        # оформления, то есть в лучшей точке конверсии путь к оплате обрывался.
        # Тип операции и требуемый тариф остаются полями исключения — для логов.
        what = (OP_REGISTRY.get(op_type) or {}).get("description") or op_type
        self.quota_spent = quota_spent
        if quota_spent:
            from services import free_quota
            super().__init__(
                f"Бесплатные {free_quota.monthly_limit()} операций в этом месяце "
                f"закончились. Операция «{what}» доступна по подписке")
        else:
            super().__init__(f"Операция «{what}» доступна по подписке")


class ImmunityBlockedError(PermissionError):
    """Тип операции временно приостановлен предохранителем Ban Weather.

    Взводится автоматически, когда паттерн прямо сейчас массово убивает
    аккаунты владельца (immunity_engine, шторм). Наследник PermissionError —
    middleware мини-аппа уже отдаёт такие ошибки чистым 403 с текстом причины,
    а не «внутренней ошибкой». Снимается автоматически по истечении cooldown.
    """

    def __init__(self, op_type: str, reason: str, until=None) -> None:
        self.op_type = op_type
        self.reason = reason
        self.until = until
        super().__init__(reason)


async def _enforce_immunity(pool, owner_id: int, op_type: str) -> None:
    """Спросить предохранитель Ban Weather перед постановкой операции.

    Fail-open: любая ошибка проверки НЕ должна мешать работе — иммунитет это
    страховка, а не критический путь (тот же принцип, что у проверки плана).
    """
    try:
        from services import immunity_engine

        policy = await immunity_engine.check_policy(pool, owner_id, op_type)
    except Exception:
        log.warning(
            "operation_bus: immunity check errored for op=%s owner=%s — allowing (fail-open)",
            op_type, owner_id, exc_info=True,
        )
        return
    if policy and policy.get("action") == "block":
        raise ImmunityBlockedError(op_type, policy.get("reason") or
                                   "Тип операции временно приостановлен", policy.get("until"))


async def _enforce_min_plan(pool, owner_id: int, op_type: str, meta: dict,
                            *, consume_quota: bool = False) -> bool:
    """Проверить подписку владельца против min_plan операции.

    Fail-open: если сам механизм проверки недоступен/упал — НЕ блокируем (лучше
    пропустить, чем сломать масс-операцию из-за бага в проверке). Блокируем
    только при однозначно недостаточном тарифе. Админы и free-mode пропускаются
    внутри require_plan.

    consume_quota=True (только постановка в submit): владельцу без подписки,
    у которого кончился или не положен триал, операция списывается из
    месячной квоты бесплатного тарифа (services/free_quota.py). Возвращает
    True, если пропустила именно квота — тогда submit вернёт единицу, если
    операция дальше не встанет.
    """
    min_plan = meta.get("min_plan")
    if not min_plan:
        return False
    try:
        from bot.utils.subscription import require_plan, coerce_plan
    except Exception:
        log.warning("operation_bus: subscription module unavailable — skip plan gate", exc_info=True)
        return False
    if coerce_plan(min_plan) == "free":
        return False
    try:
        allowed = await require_plan(pool, owner_id, min_plan)
    except Exception:
        log.warning(
            "operation_bus: plan check errored for op=%s owner=%s — allowing (fail-open)",
            op_type, owner_id, exc_info=True,
        )
        return False
    if not allowed:
        # Новичок с живым аккаунтом ещё не брал пробный период — выдаём его
        # здесь, в момент первого платного действия (services/trial.py), а не
        # показываем пейволл раньше, чем он увидел результат.
        try:
            from services import trial
            if await trial.maybe_grant(pool, owner_id):
                allowed = await require_plan(pool, owner_id, min_plan)
        except Exception:
            log.warning("operation_bus: trial grant errored owner=%s", owner_id, exc_info=True)
    if allowed:
        return False
    if consume_quota:
        from services import free_quota
        if await free_quota.consume(pool, owner_id, op_type):
            return True
        if free_quota.covers(op_type):
            raise PlanRequiredError(op_type, coerce_plan(min_plan), quota_spent=True)
    raise PlanRequiredError(op_type, coerce_plan(min_plan))


async def enforce_gates(pool, owner_id: int, op_type: str) -> None:
    """Те же гейты, что в submit(): тариф (min_plan) и предохранитель Ban Weather.

    Для путей, которые делают работу операции БЕЗ постановки операции в шину.
    Прогрев так и устроен: план в account_warmup_plans исполняет фоновый цикл
    run_warmup_loop, а submit('account_warmup') — лишь один из шести входов.
    Гейт стоял только в submit, поэтому массовый прогрев мини-аппа и три пути
    бота заводили план без подписки, а цикл грел его и после её окончания.
    Теперь гейт спрашивают и при создании плана, и перед каждым днём прогрева.

    Бросает PlanRequiredError / ImmunityBlockedError (оба — PermissionError с
    русским текстом для человека). Fail-open внутри, как и в submit.
    """
    if op_type not in OP_REGISTRY:
        raise ValueError(f"operation_bus: unknown op_type={op_type!r}")
    await _enforce_min_plan(pool, owner_id, op_type, OP_REGISTRY[op_type])
    await _enforce_immunity(pool, owner_id, op_type)


# ── Registry всех типов операций ─────────────────────────────────────────────
# Ключ: op_type (совпадает с op_worker dispatch)
# description: отображается пользователю в очереди
# min_plan: минимальная подписка для выполнения (или None)
# max_retries: количество автоматических повторов при временной ошибке
# timeout_sec: потолок ОДНОГО прогона операции (необязательный). Объявляется
#     только там, где тип заведомо выбивается из общего потолка: либо работает
#     дольше (массовый инвайт с пейсингом на часы), либо обязан падать быстро
#     (обслуживающая операция, которой нечего ждать). Остальные берут
#     op_worker._OP_TIMEOUT_DEFAULT_S.
# retry_targets: описание точечного повтора упавших ЦЕЛЕЙ (необязательное):
#     {"param": "<поле params со списком целей>",
#      "prefix": "<префикс в operation_log.target, если есть>",
#      "kind": "int" | "str"}
#     "match_key": "<ключ>" — список целей состоит не из идентификаторов, а из
#         ОБЪЕКТОВ (пара «канал + аккаунт»). Тогда повтор не собирает список
#         заново, а ОТБИРАЕТ из исходного те элементы, у которых по этому ключу
#         стоит упавшая цель: иначе повтор потерял бы остальные поля пары
#         (какой аккаунт правит канал, заголовок) и ушёл бы в отказ «неверный
#         формат».
#     "per_account": True — цель отрабатывает КАЖДЫЙ аккаунт операции, то есть
#         одна и та же цель попадает в лог несколько раз, по разу на аккаунт.
#         Тогда успех одного аккаунта НЕ закрывает цель: у остальных работа
#         осталась. Без этого признака повтор молча терял такие цели.
#     Объявляется ТОЛЬКО когда operation_log.target однозначно обратим в
#     элемент этого списка. У большинства операций в лог пишется исполнитель
#     («acc#123») или человекочитаемая метка (заголовок канала) — повторять по
#     ним нельзя: это либо не цель, либо необратимо в идентификатор. Молчаливо
#     угадывать здесь опаснее, чем не давать кнопку: повтор ушёл бы не по тем
#     целям, а операция отчиталась бы об успехе.
OP_REGISTRY: dict[str, dict] = {
    "mass_publish": {
        "dedup_window_sec": IRREVERSIBLE_DEDUP_WINDOW_SEC,
        "description": "Массовая публикация",
        "min_plan": "starter",
        "max_retries": 2,
        "icon": "📤",
        # target = str(dialog["id"]) — id канала, одинаково в успехе и в
        # ошибке. В канал публикует ОДИН аккаунт (первый здоровый из тех, кто
        # им управляет), поэтому успех закрывает цель окончательно —
        # per_account здесь был бы вреден: повтор дал бы второй пост.
        # Пустой channel_ids означает «во все управляемые каналы»; повтор
        # проставляет список упавших и тем самым сужает операцию.
        "retry_targets": {"param": "channel_ids", "kind": "int"},
    },
    "bulk_seo_apply": {
        "description": "Применение SEO по сетке",
        "min_plan": "starter",
        "max_retries": 1,
        "icon": "🔍",
        # op_worker пишет target=f"ch#{chan_id}" — префикс + числовой id.
        "retry_targets": {"param": "channel_ids", "prefix": "ch#", "kind": "int"},
        # Повтор после таймаута клиента выполнил бы её второй раз: правка оформления видна подписчикам.
        "dedup_window_sec": IRREVERSIBLE_DEDUP_WINDOW_SEC,
    },
    "bulk_join": {
        "description": "Массовое вступление в каналы",
        "min_plan": "starter",
        "max_retries": 3,
        "icon": "📥",
        # target = сама ссылка-приглашение, как она пришла в params.
        # per_account: вступают ВСЕ аккаунты операции, и в лог по одной ссылке
        # идёт строка на каждый. Успех одного аккаунта не означает, что вступили
        # остальные.
        # untouched: журнал пишет ссылку ровно как в params, поэтому ссылка без
        # единой строки итога — та, до которой операция не дошла (R3).
        "retry_targets": {"param": "links", "kind": "str", "alt_params": ["targets"],
                          "per_account": True, "untouched": True},
    },
    "bulk_leave": {
        "description": "Массовый выход из каналов",
        "min_plan": "starter",
        "max_retries": 2,
        "icon": "📤",
        # target = str(channel) — элемент списка channels как есть.
        # per_account: выходят ВСЕ аккаунты операции (цикл accounts × channels),
        # поэтому на один канал приходится строка на каждый аккаунт.
        "retry_targets": {"param": "channels", "kind": "str", "per_account": True},
    },
    "find_contact": {
        "description": "Поиск потерянного контакта",
        "min_plan": "starter",
        "max_retries": 1,
        "icon": "🔎",
    },
    "bulk_bot_edit": {
        "description": "Массовое редактирование ботов",
        "min_plan": "pro",
        "max_retries": 2,
        "icon": "🤖",
    },
    "bulk_bot_profile": {
        "description": "Массовое изменение профиля ботов (имя/описание/приветствие)",
        "min_plan": "pro",
        "max_retries": 2,
        "icon": "🤖",
        # Точечный повтор упавших целей НЕ объявляем намеренно: операция
        # идемпотентна (setMy* и замена приветствия приводят к тому же
        # состоянию), а повтор в пределах одного прогона уже пропускает
        # сделанное по operation_log (completed_targets в исполнителе).
        # Повтор после таймаута клиента выполнил бы её второй раз: правка профиля ботов видна снаружи.
        "dedup_window_sec": IRREVERSIBLE_DEDUP_WINDOW_SEC,
    },
    "bulk_bot_profile_rollback": {
        "description": "Откат массового изменения профиля ботов",
        "min_plan": "pro",
        "max_retries": 2,
        "icon": "↩️",
    },
    # ── Ферма отлёжки (services/resource_farm*) ──────────────────────────────
    # Прогон каждой из трёх укладывается в бюджет исполнителя (≤ 50 минут),
    # дальше работу подхватывает следующий прогон от фонового цикла фермы.
    "farm_create": {
        "description": "Ферма: создание каналов, групп и ботов",
        "min_plan": "pro",
        "max_retries": 2,
        "icon": "🌾",
        "timeout_sec": 2 * 3600,
    },
    "farm_tend": {
        "description": "Ферма: отлёжка (публикации и активность)",
        "min_plan": "pro",
        "max_retries": 1,
        "icon": "🌾",
        "timeout_sec": 2 * 3600,
    },
    "farm_transfer": {
        "description": "Ферма: передача владельца по заказу",
        "min_plan": "pro",
        "max_retries": 2,
        "icon": "🎁",
        "timeout_sec": 2 * 3600,
    },
    # Активность в своих ресурсах (S1, services/activity_turn.py): один день
    # сессии; ставит фоновый цикл активности, повтора нет.
    "resource_activity": {
        "description": "Активность в своих ресурсах: день",
        # Сессии активности тарифом не ограничены; плановый день не должен
        # тратить месячную квоту бесплатного тарифа.
        "min_plan": "free",
        "max_retries": 0,
        "icon": "🌱",
        "timeout_sec": 6 * 3600,
    },
    # Сетка контента (S1, services/content_mesh_turn.py): созревшие доставки
    # одной сетки; ставит цикл сетки, повтора нет — недоставленное уйдёт в
    # следующей операции.
    "content_mesh": {
        "description": "Сетка контента: доставки",
        "min_plan": "free",
        "max_retries": 0,
        "icon": "🕸",
        "timeout_sec": 2 * 3600,
    },
    # Прогрев в чатах (S1, services/chat_warmup_turn.py): один ход сессии.
    # Ставит диспетчер прогрева; повтора нет — следующий ход поставит он же.
    "chat_warmup": {
        "description": "Прогрев в чате: ход",
        # Сессии прогрева тарифом не ограничены; плановый ход не должен
        # тратить месячную квоту бесплатного тарифа.
        "min_plan": "free",
        "max_retries": 0,
        "icon": "💬",
        "timeout_sec": 15 * 60,
    },
    # Автопостинг отложенными публикациями Telegram (services/scheduled_fill):
    # один вход в сессию на канал ставит посты на весь срок. Повтор не плодит
    # дублей: слоты операции заняты в channel_scheduled_posts до отправки.
    "scheduled_fill": {
        "description": "Отложенные публикации в каналы",
        "min_plan": "pro",
        "max_retries": 1,
        "icon": "🗓",
        "timeout_sec": 2 * 3600,
        "dedup_window_sec": IRREVERSIBLE_DEDUP_WINDOW_SEC,
    },
    "bulk_create_channels": {
        "description": "Массовое создание каналов",
        "min_plan": "pro",
        "max_retries": 1,
        "icon": "📡",
    },
    "bot_factory": {
        "description": "Создание ботов через BotFather",
        "min_plan": "pro",
        "max_retries": 1,
        "icon": "🤖",
    },
    "global_presence_channel": {
        "description": "Global Presence — каналы",
        "min_plan": "pro",
        "max_retries": 2,
        "icon": "🌍",
    },
    "global_presence_group": {
        "description": "Global Presence — группы",
        "min_plan": "pro",
        "max_retries": 2,
        "icon": "🌍",
    },
    "global_presence_bot": {
        "description": "Global Presence — бот",
        "min_plan": "pro",
        "max_retries": 2,
        "icon": "🌍",
    },
    "global_presence_package": {
        "description": "Global Presence — пакет",
        "min_plan": "pro",
        "max_retries": 2,
        "icon": "🌍",
    },
    # Проект Гео-сети (services/geo_os/sync.py): правки созданных каналов и
    # групп и проверка в Telegram. Повтор безопасен: меняется только то, что
    # ещё отличается от подтверждённого.
    "geo_sync": {
        "description": "Проект сети: правки и проверка",
        "min_plan": "pro",
        "max_retries": 2,
        "icon": "🧭",
    },
    "gp_bulk_apply": {
        "description": "Проект — пакетное применение оформления",
        "min_plan": "pro",
        "max_retries": 2,
        "icon": "🧰",
        # Правка профилей всему проекту необратима и видна снаружи: два тапа
        # подряд означают два прохода по тем же каналам.
        "dedup_window_sec": IRREVERSIBLE_DEDUP_WINDOW_SEC,
    },
    "global_presence_full_package": {
        "description": "Global Presence — полный пакет",
        "min_plan": "enterprise",
        "max_retries": 2,
        "icon": "🌍",
    },
    "strike": {
        "description": "Массовые жалобы — эшелонированная жалоба",
        "min_plan": "pro",
        "max_retries": 1,
        "icon": "⚡",
        # Повтор после таймаута клиента выполнил бы её второй раз: жалобы уходят эшелонами от флота.
        "dedup_window_sec": IRREVERSIBLE_DEDUP_WINDOW_SEC,
    },
    "gift_transfer": {
        "description": "Передача Telegram-подарков",
        "min_plan": "starter",
        "max_retries": 2,
        "icon": "🎁",
    },
    "instagram_sync": {
        "description": "Синхронизация истории Instagram",
        "min_plan": "free",
        "max_retries": 0,
        "icon": "📷",
    },
    "instagram_campaign": {
        "dedup_window_sec": IRREVERSIBLE_DEDUP_WINDOW_SEC,
        "description": "Рассылка в диалоги Instagram",
        "min_plan": "starter",
        "max_retries": 0,
        "icon": "📷",
    },
    "dm_campaign": {
        "dedup_window_sec": IRREVERSIBLE_DEDUP_WINDOW_SEC,
        "description": "DM-кампания",
        "min_plan": "enterprise",
        "max_retries": 1,
        "icon": "📨",
    },
    "network_broadcast": {
        "dedup_window_sec": IRREVERSIBLE_DEDUP_WINDOW_SEC,
        "description": "Сетевая рассылка",
        "min_plan": "enterprise",
        "max_retries": 1,
        "icon": "📢",
    },
    "seed_presence_pack": {
        "description": "Посев постов в Presence Pack",
        "min_plan": "starter",
        "max_retries": 2,
        "icon": "🌱",
        # Повтор после таймаута клиента выполнил бы её второй раз: посев постов уходит в каналы пакета.
        "dedup_window_sec": IRREVERSIBLE_DEDUP_WINDOW_SEC,
    },
    "promote_presence_pack": {
        "description": "Назначение бота администратором Presence Pack",
        "min_plan": "starter",
        "max_retries": 1,
        "icon": "👑",
    },
    "bulk_edit_channels": {
        "description": "Массовое редактирование каналов",
        "min_plan": "starter",
        "max_retries": 1,
        "icon": "✏️",
    },
    "group_import_all": {
        "description": "Импорт групп со всех аккаунтов",
        "min_plan": "starter",
        "max_retries": 1,
        "icon": "📥",
    },
    "group_announce": {
        "dedup_window_sec": IRREVERSIBLE_DEDUP_WINDOW_SEC,
        "description": "Объявление во все группы аккаунта",
        "min_plan": "starter",
        "max_retries": 1,
        "icon": "📢",
    },
    "bulk_dm_adhoc": {
        "dedup_window_sec": IRREVERSIBLE_DEDUP_WINDOW_SEC,
        "description": "Рассылка личных сообщений",
        "min_plan": "starter",
        "max_retries": 1,
        "icon": "📨",
    },
    "bulk_post_to_channel": {
        "dedup_window_sec": IRREVERSIBLE_DEDUP_WINDOW_SEC,
        "description": "Массовая публикация в канал",
        "min_plan": "starter",
        "max_retries": 2,
        "icon": "📤",
    },
    "pin_last_post": {
        "description": "Закрепить последний пост канала",
        "min_plan": "starter",
        "max_retries": 1,
        "icon": "📌",
    },
    "bulk_update_profile": {
        "description": "Массовое обновление профилей",
        "min_plan": "starter",
        "max_retries": 1,
        "icon": "✏️",
        # Повтор после таймаута клиента выполнил бы её второй раз: правка профилей аккаунтов видна снаружи.
        "dedup_window_sec": IRREVERSIBLE_DEDUP_WINDOW_SEC,
    },
    "bulk_chan_exec": {
        "description": "Массовые действия с каналами",
        "min_plan": "starter",
        "max_retries": 1,
        "icon": "✏️",
        # Журнал пишет channel_id упавшего канала, а список целей — это пары
        # «канал + аккаунт»: повтор отбирает из исходных пар упавшие.
        "retry_targets": {"param": "channel_acc_pairs", "kind": "int",
                          "match_key": "channel_id"},
    },
    "bulk_post_chans": {
        "dedup_window_sec": IRREVERSIBLE_DEDUP_WINDOW_SEC,
        "description": "Публикация поста в каналы аккаунта",
        "min_plan": "starter",
        "max_retries": 2,
        "icon": "📤",
        # Журнал пишет Telegram ID, collect_failed_targets находит выбранный PK.
        # Постит один аккаунт (acc_id в params), цель отрабатывается один раз:
        # per_account здесь не нужен.
        "retry_targets": {"param": "channel_ids", "kind": "int"},
    },
    "channel_import_all": {
        "description": "Импорт каналов со всех аккаунтов",
        "min_plan": "starter",
        "max_retries": 1,
        "icon": "📡",
    },
    "check_accounts_health": {
        "description": "Проверка статуса всех аккаунтов",
        "min_plan": "starter",
        "max_retries": 1,
        "icon": "🔍",
    },
    "check_owned_restrictions": {
        "description": "Проверка каналов/чатов/ботов на ограничения и теневой бан",
        "min_plan": "starter",
        "max_retries": 1,
        "icon": "🛡",
    },
    "check_bot_geoban": {
        "description": "Гео-доступность каналов, чатов и ботов по странам",
        "min_plan": "starter",
        "max_retries": 1,
        "icon": "🌍",
    },
    "scan_owned_resources": {
        "description": "Сканирование собственных каналов/групп",
        "min_plan": "starter",
        "max_retries": 1,
        "icon": "🔎",
    },
    "check_channel_rankings": {
        "description": "Замер позиций каналов/чатов в поиске по ключам",
        "min_plan": "starter",
        "max_retries": 1,
        "icon": "📈",
    },
    "scan_owned_bots": {
        "description": "Поиск ботов на аккаунтах флота (@BotFather)",
        "min_plan": "starter",
        "max_retries": 1,
        "icon": "🤖",
    },
    "connect_discovered_bots": {
        "description": "Подключение найденных на флоте ботов (токены от @BotFather)",
        "min_plan": "starter",
        "max_retries": 1,
        "icon": "🔌",
    },
    "enable_bot_to_bot": {
        "description": "Включение режима bot-to-bot у сети ботов (@BotFather)",
        "min_plan": "starter",
        "max_retries": 1,
        "icon": "🕸",
    },
    "enable_bot_settings_b2b": {
        "description": "Включение bot-to-bot через официальный Bot API",
        "min_plan": "starter",
        "max_retries": 0,
        "icon": "🕸",
    },
    "reclassify_channels": {
        "description": "Переопределение моей инфраструктуры (убрать чужие каналы)",
        "min_plan": "starter",
        "max_retries": 1,
        "icon": "🔄",
    },
    "promote_all_admins": {
        "description": "Назначение всех аккаунтов администраторами канала",
        "min_plan": "starter",
        "max_retries": 1,
        "icon": "👑",
    },
    "boost_views": {
        "description": "Накрутка просмотров постов",
        "min_plan": "starter",
        "max_retries": 2,
        "icon": "👁",
    },
    "boost_reactions": {
        "description": "Накрутка реакций на посты",
        "min_plan": "starter",
        "max_retries": 2,
        "icon": "❤️",
    },
    "boost_stories": {
        "description": "Накрутка просмотров историй",
        "min_plan": "starter",
        "max_retries": 2,
        "icon": "📖",
    },
    "boost_subscribers": {
        "description": "Накрутка подписчиков/участников",
        "min_plan": "starter",
        "max_retries": 2,
        "icon": "👥",
    },
    "boost_bot_starts": {
        "description": "Накрутка стартов в ботах",
        "min_plan": "starter",
        "max_retries": 2,
        "icon": "🚀",
    },
    "contacts_push": {
        # Выгрузка хранилища контактов в книгу аккаунта «как с устройства» —
        # ставится сама при подключении аккаунта (services/contacts_hub/device_sync).
        "description": "Синхронизация контактов с устройства",
        "max_retries": 1,
        "icon": "📲",
    },
    "business_bot_connect": {
        # Бот Infragram в «Чат-боты» Telegram Business аккаунта — ставится сам
        # при подключении аккаунта (services/account_business_bot).
        "description": "Подключение бота Infragram как бизнес-бота",
        "max_retries": 1,
        "icon": "🤖",
    },
    "contacts_sync": {
        # Синхронизация контактов флота в единый хаб. Фоновая, т.к. 20+ аккаунтов
        # инлайн в HTTP-запросе не укладываются в таймаут и обрываются на середине.
        "description": "Синхронизация контактов аккаунтов",
        "max_retries": 1,
        "icon": "🔄",
    },
    "contacts_import": {
        # Импорт базы контактов из файла в хранилище. Фоновый по той же причине:
        # большая база (тысячи строк) инлайн в HTTP-запросе не укладывается в
        # таймаут, запрос обрывается, и в хранилище не попадает ничего.
        "description": "Импорт базы контактов из файла",
        "max_retries": 1,
        "icon": "📥",
    },
    "mass_invite": {
        "dedup_window_sec": IRREVERSIBLE_DEDUP_WINDOW_SEC,
        "description": "Массовый инвайт участников в группы",
        "min_plan": "pro",
        "max_retries": 2,
        "icon": "📨",
    },
    # Контракты и журнал событий (services/direct_invite). Повтор не нужен:
    # следующий запуск сам решает по журналу, сверять или отправлять.
    "direct_invite": {
        "dedup_window_sec": IRREVERSIBLE_DEDUP_WINDOW_SEC,
        "description": "Прямые приглашения",
        "min_plan": "pro",
        "max_retries": 0,
        "icon": "🤝",
        "timeout_sec": 2 * 3600,
    },
    "create_chatlist_folder": {
        "description": "Сборка общей папки и экспорт chatlist-ссылки",
        "min_plan": "starter",
        # Экспорт не идемпотентен (каждый прогон плодит ссылку) — без ретраев.
        "max_retries": 0,
        "icon": "📁",
    },
    "bulk_set_profile": {
        "description": "Массовая установка профилей аккаунтов",
        "min_plan": "starter",
        "max_retries": 1,
        "icon": "🖼",
        # Повтор после таймаута клиента выполнил бы её второй раз: правка профилей аккаунтов видна снаружи.
        "dedup_window_sec": IRREVERSIBLE_DEDUP_WINDOW_SEC,
    },
    "mass_report": {
        "description": "Массовая жалоба на контент",
        "min_plan": "pro",
        "max_retries": 1,
        "icon": "🚩",
        # Повтор после таймаута клиента выполнил бы её второй раз: жалоба уходит в Телеграм от всего флота.
        "dedup_window_sec": IRREVERSIBLE_DEDUP_WINDOW_SEC,
    },
    "content_clone": {
        "description": "Клонирование контента между каналами",
        "min_plan": "starter",
        "max_retries": 2,
        "icon": "📋",
        # target = сама ссылка на канал-приёмник, как она пришла в params.
        # На цель приходится одно действие (аккаунт выбирается внутри), поэтому
        # успех закрывает её окончательно.
        "retry_targets": {"param": "target_refs", "kind": "str", "untouched": True},
        # Повтор после таймаута клиента выполнил бы её второй раз: посты копируются в канал.
        "dedup_window_sec": IRREVERSIBLE_DEDUP_WINDOW_SEC,
    },
    "niche_scan": {
        "description": "Радар ниши — поиск ресурсов по нише",
        "min_plan": "starter",
        "max_retries": 1,
        "icon": "🔭",
    },
    "niche_presence": {
        # Действия по живым чужим чатам: вступление, комментарий, реакция.
        # Повтор после таймаута клиента сделал бы их второй раз.
        "dedup_window_sec": IRREVERSIBLE_DEDUP_WINDOW_SEC,
        "description": "Присутствие в нише — вступление, комментарии, реакции",
        "min_plan": "starter",
        "max_retries": 1,
        "icon": "🤝",
    },
    "niche_growth_post": {
        "dedup_window_sec": IRREVERSIBLE_DEDUP_WINDOW_SEC,
        "description": "Growth Agent — постинг промо-контента в нишевых группах",
        "min_plan": "starter",
        "max_retries": 1,
        "icon": "🌱",
    },
    # ── Op-типы с исполнителями в op_worker, ранее не заведённые в реестр ──────
    # Раньше list_active/get_status показывали для них сырой op_type и generic ⚙️
    # вместо человекочитаемого лейбла, а любая постановка через operation_bus.submit
    # падала бы ValueError (см. контракт модуля). Реестр приведён в паритет с
    # диспетчером op_worker (регресс: tests/test_op_registry_dispatch_parity.py).
    "account_warmup": {
        "description": "Прогрев аккаунтов",
        "min_plan": "starter",
        "max_retries": 1,
        "icon": "🔥",
    },
    "auto_register": {
        "description": "Авторегистрация аккаунтов",
        "min_plan": "pro",
        "max_retries": 1,
        "icon": "📲",
    },
    "reg_check": {
        "description": "Проверка номеров на регистрацию в Telegram",
        "min_plan": "starter",
        "max_retries": 1,
        "icon": "✅",
    },
    # Полный разбор объекта (шесть страниц отчёта). Только чтение публичных
    # данных Telegram, ничего наружу не меняет — поэтому повтор безопасен.
    "entity_analysis": {
        "description": "Полный разбор канала или пользователя",
        "min_plan": "starter",
        "max_retries": 1,
        "icon": "📋",
    },
    "phone_check": {
        "description": "Проверка номеров телефонов",
        "min_plan": "starter",
        "max_retries": 1,
        "icon": "☎️",
    },
    # Поиск аккаунтов по нику/почте (модуль blackbird). Только чтение
    # публичных страниц с сервера: аккаунты Telegram не участвуют.
    "osint_search": {
        "description": "Поиск аккаунтов по нику или почте",
        "min_plan": "starter",
        "max_retries": 1,
        "icon": "🕵️",
    },
    "parse_audience": {
        "description": "Парсинг аудитории",
        "min_plan": "starter",
        "max_retries": 1,
        "icon": "👥",
    },
    "profile_setter": {
        "description": "Настройка профиля аккаунтов",
        "min_plan": "starter",
        "max_retries": 1,
        "icon": "👤",
        # Повтор после таймаута клиента выполнил бы её второй раз: правка профилей аккаунтов видна снаружи.
        "dedup_window_sec": IRREVERSIBLE_DEDUP_WINDOW_SEC,
    },
    "create_channel": {
        "description": "Создание канала",
        "min_plan": "starter",
        "max_retries": 2,
        "icon": "📡",
    },
    "create_group": {
        "description": "Создание группы",
        "min_plan": "starter",
        "max_retries": 2,
        "icon": "👥",
    },
    "channel_add": {
        "description": "Добавление канала под управление",
        "min_plan": "starter",
        "max_retries": 1,
        "icon": "➕",
    },
    "quick_post": {
        "description": "Быстрая публикация поста",
        "min_plan": "starter",
        "max_retries": 2,
        "icon": "📝",
        # Тот же исполнитель, что у mass_publish: target = str(channel_id).
        "retry_targets": {"param": "channel_ids", "kind": "int"},
        # Повтор после таймаута клиента выполнил бы её второй раз: пост публикуется в канале.
        "dedup_window_sec": IRREVERSIBLE_DEDUP_WINDOW_SEC,
    },
    "run_broadcast": {
        "dedup_window_sec": IRREVERSIBLE_DEDUP_WINDOW_SEC,
        # Немедленная рассылка заводит строку `broadcasts` ДО постановки, и её
        # id у каждого тапа свой: в личности он делал дедуп слепым, и двойной
        # тап слал всей аудитории дважды. Вызывающий, получив чужую операцию,
        # снимает свою строку (broadcaster.adopt_submitted_broadcast).
        "dedup_ignore_keys": ("broadcast_id",),
        "description": "Рассылка по аудитории",
        "min_plan": "starter",
        "max_retries": 1,
        "icon": "📢",
    },
    "ai_comment": {
        # Повтор после таймаута клиента — второй такой же комментарий флота
        # под теми же постами: снаружи это выглядит как спам.
        "dedup_window_sec": IRREVERSIBLE_DEDUP_WINDOW_SEC,
        "description": "AI-комментирование",
        "min_plan": "pro",
        "max_retries": 1,
        "icon": "💬",
    },
    "self_promo_blast": {
        "dedup_window_sec": IRREVERSIBLE_DEDUP_WINDOW_SEC,
        "description": "Самопродвижение — рассылка промо",
        "min_plan": "starter",
        "max_retries": 1,
        "icon": "📣",
    },
    "clone_adapt": {
        "description": "Клонирование с адаптацией контента",
        "min_plan": "starter",
        "max_retries": 2,
        "icon": "🧬",
        # Повтор после таймаута клиента выполнил бы её второй раз: посты копируются в канал.
        "dedup_window_sec": IRREVERSIBLE_DEDUP_WINDOW_SEC,
    },
    # Откат клона — тот же исполнитель, что откат массовой правки профиля
    # (снимки в одной таблице), но на тарифе самого клона: иначе владелец
    # «starter» клонировать может, а вернуть как было — нет.
    "clone_adapt_rollback": {
        "description": "Откат клонирования профиля ботов",
        "min_plan": "starter",
        "max_retries": 2,
        "icon": "↩️",
    },
    "ad_intel_scan": {
        "description": "Разведка рекламы конкурентов",
        "min_plan": "pro",
        "max_retries": 1,
        "icon": "🕵️",
    },
    "compliance_scan": {
        "description": "Проверка ресурсов на соответствие правилам",
        "min_plan": "starter",
        "max_retries": 1,
        "icon": "🛡️",
    },
    "gift_scan": {
        "description": "Сканирование подарков",
        "min_plan": "starter",
        "max_retries": 1,
        "icon": "🎁",
    },
    "report_peer": {
        "description": "Жалоба на объект",
        "min_plan": "pro",
        "max_retries": 1,
        "icon": "🚩",
        # Повтор после таймаута клиента выполнил бы её второй раз: жалоба уходит в Телеграм.
        "dedup_window_sec": IRREVERSIBLE_DEDUP_WINDOW_SEC,
    },
    "leave_all_chats": {
        "description": "Выход из всех чатов",
        "min_plan": "starter",
        "max_retries": 1,
        "icon": "🚪",
    },
    "read_all_dialogs": {
        "description": "Прочитать все диалоги",
        "min_plan": "starter",
        "max_retries": 1,
        "icon": "👁",
    },
    "delete_private_dialogs": {
        "description": "Удаление личных диалогов",
        "min_plan": "starter",
        "max_retries": 1,
        "icon": "🗑",
    },
    "delete_contacts": {
        "description": "Удаление контактов",
        "min_plan": "starter",
        "max_retries": 1,
        "icon": "🗑",
    },
    "deploy_network": {
        "description": "Развернуть связку",
        "min_plan": "starter",
        "max_retries": 1,
        "icon": "🔗",
        # Повтор после таймаута клиента выполнил бы её второй раз: связка разворачивается на живых каналах.
        "dedup_window_sec": IRREVERSIBLE_DEDUP_WINDOW_SEC,
    },
    "crosspost_run": {
        "description": "Кросспостинг",
        "min_plan": "starter",
        "max_retries": 1,
        "icon": "🔁",
        # Повтор после таймаута клиента выполнил бы её второй раз: посты уходят в каналы сети.
        "dedup_window_sec": IRREVERSIBLE_DEDUP_WINDOW_SEC,
    },
    "community_add_channel": {
        "description": "Канал ноды-сообщества",
        "min_plan": "starter",
        "max_retries": 1,
        "icon": "🖥",
    },
    "community_create_group": {
        "description": "Создание группы сообщества",
        "min_plan": "starter",
        "max_retries": 1,
        "icon": "🏛",
        # Создание супергруппы через аккаунт владельца необратимо: повтор после
        # таймаута клиента создал бы вторую группу. Исполнитель держит отметку
        # создания (cb_create_receipts) и второй группы не делает.
        "dedup_window_sec": IRREVERSIBLE_DEDUP_WINDOW_SEC,
    },
    "community_deploy": {
        "description": "Развёртывание сообщества",
        "min_plan": "starter",
        "max_retries": 1,
        "icon": "🏛",
        # Повтор после таймаута клиента запустил бы второй прогон по той же
        # группе; журнал cb_deploy_items не даст дублей, но второй прогон — лишние
        # вызовы Telegram и путаница в отчёте.
        "dedup_window_sec": IRREVERSIBLE_DEDUP_WINDOW_SEC,
    },
    "community_publish": {
        "description": "Публикация в сообщество",
        "min_plan": "starter",
        "max_retries": 1,
        "icon": "📣",
        "dedup_window_sec": IRREVERSIBLE_DEDUP_WINDOW_SEC,
    },
    "community_club_invites": {
        "description": "Приглашения в закрытый клуб",
        "min_plan": "starter",
        "max_retries": 1,
        "icon": "🔐",
        "dedup_window_sec": IRREVERSIBLE_DEDUP_WINDOW_SEC,
    },
    "community_core": {
        "description": "Ядро сообщества",
        "min_plan": "starter",
        "max_retries": 1,
        "icon": "🏅",
        # Повтор после таймаута исключил бы людей вторым прогоном подряд.
        "dedup_window_sec": IRREVERSIBLE_DEDUP_WINDOW_SEC,
    },
    "community_liven": {
        "description": "Оживление ноды флотом",
        "min_plan": "starter",
        "max_retries": 1,
        "icon": "🏛",
        # Повтор после таймаута клиента выполнил бы её второй раз: сообщения и реакции уходят в ноду от флота.
        "dedup_window_sec": IRREVERSIBLE_DEDUP_WINDOW_SEC,
    },
    "community_set_staff": {
        "description": "Роли ноды-сообщества",
        "min_plan": "starter",
        "max_retries": 1,
        "icon": "🛡",
    },
}


def _coerce_scheduled_for(value):
    """ISO-строка или datetime → tz-aware datetime. None остаётся None.

    ПОЧЕМУ ЭТО НУЖНО. Параметр объявлен как строка, а в запросе стоит
    `$5::timestamptz`. Каст выглядит достаточной защитой, но asyncpg выводит тип
    параметра ИЗ ЗАПРОСА: увидев timestamptz, он требует объект datetime и на
    строке падает `invalid input for query argument $5` ещё до похода в
    Postgres. То есть парсить строку было НЕКОМУ.

    Из-за этого молча не создавалась КАЖДАЯ отложенная операция: запланированные
    посты (`mini_app_api.schedule_post`), отложенные рассылки (`broadcaster`),
    массовая публикация по расписанию (`bot/handlers/mass_publish`) и
    автопродолжение инвайта. Все они передают `.isoformat()`. Обнаружено прогоном
    по настоящей базе — на заглушках пула этого не видно вообще.

    Наивный datetime считаем UTC: `scheduled_for` сравнивается с `now()` в
    timestamptz-колонке, и молчаливый сдвиг на часовой пояс сервера — отдельный
    класс ошибок (см. свод, класс 10).
    """
    if value is None or isinstance(value, datetime):
        if isinstance(value, datetime) and value.tzinfo is None:
            return value.replace(tzinfo=timezone.utc)
        return value
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except (TypeError, ValueError) as exc:
        raise ValueError(
            f"operation_bus: scheduled_for={value!r} — ожидается ISO-8601 или datetime"
        ) from exc
    return parsed.replace(tzinfo=timezone.utc) if parsed.tzinfo is None else parsed


_PRESENCE_CREATION_TYPES = (
    "global_presence_channel", "global_presence_group", "global_presence_bot",
    "global_presence_package", "global_presence_full_package",
)


async def get_presence_creation_operation(conn, owner_id: int, plan_id: int | str):
    """The accepted creation's owner-scoped receipt, including legacy unlinked plans."""
    from services.op_status import IN_FLIGHT

    return await conn.fetchrow(
        """SELECT id, status FROM operation_queue
           WHERE owner_id=$1 AND params->>'plan_id'=$2 AND op_type=ANY($3::text[])
           ORDER BY (status=ANY($4::text[])) DESC, id DESC LIMIT 1""",
        owner_id, str(plan_id), list(_PRESENCE_CREATION_TYPES), sorted(IN_FLIGHT),
    )


async def _active_presence_launch(conn, owner_id: int, plan_id: str) -> int | None:
    from services.op_status import IN_FLIGHT

    await conn.execute(
        "SELECT pg_advisory_xact_lock(hashtextextended($1, 0))",
        f"global-presence|{owner_id}|{plan_id}",
    )
    return await conn.fetchval(
        """SELECT id FROM operation_queue
           WHERE owner_id=$1 AND params->>'plan_id'=$2
             AND op_type=ANY($3::text[]) AND status=ANY($4::text[])
           ORDER BY id LIMIT 1""",
        owner_id, plan_id, list(_PRESENCE_CREATION_TYPES), sorted(IN_FLIGHT),
    )


PROJECT_PUBLISH_REVIEW_MESSAGE = "Заново откройте предпросмотр публикации проекта и подтвердите цели."


CATALOG_PUBLICATION_TYPES = frozenset({"mass_publish", "quick_post", "bulk_post_chans"})
CATALOG_PUBLISH_REVIEW_MESSAGE = "Заново откройте публикацию и подтвердите актуальный список каналов."

# Причина отказа «нужна сверка» бывает РАЗНОЙ, и подменять её одной фразой
# значит называть владельцу неверную причину. `ProjectPublishReviewRequired`
# несёт текст той проверки, которая отказала: список каналов изменился, работа
# восстановлена из резервной копии, копия уже идёт. Обработчики повтора и копии
# раньше отвечали ОДНОЙ константой «по типу, а не по тексту» — осторожность
# была верной (вычисленный текст однажды окажется англоязычным сообщением
# библиотеки), а цена — неверная причина на экране: человек шёл в предпросмотр
# публикации проекта, которого у операции нет вовсе. Поэтому текст берётся
# свой, но только из ЗАКРЫТОГО списка русских констант движка
# (14.12.2026, найдено сверкой /editable и /clone: одна ручка называла причину
# честно, вторая — нет).
def review_refusal_message(exc: BaseException) -> str:
    """Русская причина отказа «нужна сверка» — своя, если она известна."""
    from services import op_status as _ost

    known = {
        PROJECT_PUBLISH_REVIEW_MESSAGE,
        CATALOG_PUBLISH_REVIEW_MESSAGE,
        _ost.RESTORE_REVIEW_MESSAGE,
        "Копия или повтор этой операции уже идёт. Дождитесь итога.",
    }
    text = str(exc)
    return text if text in known else PROJECT_PUBLISH_REVIEW_MESSAGE


DEAD_LETTER_RECEIPT_PENDING_MESSAGE = (
    "Операция остановлена, но её итог ещё не сохранён. Дождитесь результата."
)


class DeadLetterReceiptPending(RuntimeError):
    def __init__(self) -> None:
        super().__init__(DEAD_LETTER_RECEIPT_PENDING_MESSAGE)


DEAD_LETTER_SOURCE_BUSY_MESSAGE = (
    "Не удалось подтвердить источник повтора. Повтор не запущен; попробуйте позже."
)


class DeadLetterSourceBusy(RuntimeError):
    def __init__(self) -> None:
        super().__init__(DEAD_LETTER_SOURCE_BUSY_MESSAGE)


# Одна дверь на всех, кто ловит оба отказа сразу. Текст берётся по ТИПУ
# исключения, а не из `str(exc)`: через текст исключения однажды придёт
# английская фраза библиотеки с `<…>`, и Telegram отвергнет HTML целиком
# (храповик tests/test_no_raw_exception_text_in_bot_replies.py). Раньше выбор
# из двух констант повторялся в каждом месте — и расходился при правке.
def dead_letter_message(exc: BaseException) -> str:
    """Русская причина отказа мёртвого письма по типу исключения."""
    return (DEAD_LETTER_RECEIPT_PENDING_MESSAGE
            if isinstance(exc, DeadLetterReceiptPending)
            else DEAD_LETTER_SOURCE_BUSY_MESSAGE)


# Only consulted after observing an exact owner's pending receipt. Walking
# ancestors lets us compare roots without enumerating every ordinary sibling.
_PENDING_RECEIPT_MARKER_LIMIT = 16
_PENDING_RECEIPT_LOOKUP_S = 2.0
_PENDING_RECEIPT_SQL = (
    "status='failed' AND result IS NULL AND dead_letter_receipt_due_at IS NOT NULL"
)


async def _guard_observed_retry_holds(
    pool, owner_id: int, direct: list[int], retry_sources: list[int],
) -> None:
    """Refuse a known unfinished retry family, before quota charging.

    This is a preflight snapshot, not the write-time serialization protocol.
    v426 still guards direct references; a future marker writer must not be
    activated on this evidence alone.
    """
    fields = "id, op_type, params ? 'retry_of_op' AS linked, params->>'retry_of_op' AS parent"
    try:
        async with asyncio.timeout(_PENDING_RECEIPT_LOOKUP_S):
            async with pool.acquire() as conn, conn.transaction(isolation="repeatable_read", readonly=True):
                if await conn.fetchval(
                    "SELECT EXISTS (SELECT 1 FROM operation_queue WHERE owner_id=$1 "
                    "AND id=ANY($2::int[]) AND " + _PENDING_RECEIPT_SQL + ")",
                    owner_id, direct,
                ):
                    raise DeadLetterReceiptPending()
                sources = await conn.fetch(
                    "SELECT " + fields + " FROM operation_queue WHERE owner_id=$1 AND id=ANY($2::int[])",
                    owner_id, retry_sources,
                )
                if not sources:
                    return
                types = sorted({row["op_type"] for row in sources})
                pending = await conn.fetch(
                    "SELECT " + fields + " FROM operation_queue WHERE owner_id=$1 "
                    "AND op_type=ANY($2::text[]) AND " + _PENDING_RECEIPT_SQL + " LIMIT $3::int",
                    owner_id, types, _PENDING_RECEIPT_MARKER_LIMIT + 1,
                )
                if not pending:
                    return
                if len(pending) > _PENDING_RECEIPT_MARKER_LIMIT:
                    raise DeadLetterSourceBusy()
                known = {row["id"]: row for row in [*sources, *pending]}

                async def _root(seed):
                    row = seed
                    seen = {row["id"]}
                    for _ in range(RETRY_CHAIN_MAX + 1):
                        if row["op_type"] != seed["op_type"]:
                            break
                        if not row["linked"]:
                            return row["id"]
                        value = row["parent"]
                        if (not isinstance(value, str) or not value.isascii() or not value.isdecimal()
                                or len(value) > 10 or value.startswith("0") or int(value) > 2147483647):
                            break
                        parent = int(value)
                        if parent in seen:
                            break
                        seen.add(parent)
                        row = known.get(parent)
                        if row is None:
                            row = await conn.fetchrow(
                                "SELECT " + fields + " FROM operation_queue WHERE owner_id=$1 AND id=$2",
                                owner_id, parent,
                            )
                            if row is None:
                                break
                            known[parent] = row
                    raise DeadLetterSourceBusy()

                roots = {await _root(row) for row in sources}
                for marker in pending:
                    if await _root(marker) in roots:
                        raise DeadLetterReceiptPending()
    except (DeadLetterReceiptPending, DeadLetterSourceBusy):
        raise
    except Exception as exc:
        log.warning("operation bus: retry receipt preflight unavailable (%s)", type(exc).__name__)
        raise DeadLetterSourceBusy() from None


COMMUNITY_PUBLICATION_REVIEW_MESSAGE = (
    "Итог публикации не подтверждён. Сверьте публикацию в сообществе перед новым запуском."
)


class ProjectPublishReviewRequired(PermissionError):
    def __init__(self, message: str = PROJECT_PUBLISH_REVIEW_MESSAGE) -> None:
        super().__init__(message)


async def _check_project_publish_derivation(
    pool, owner_id: int, params: dict, source_id: int, *, catalog_since: str,
) -> None:
    from services.network_builder import (
        project_pilot_enabled, project_publish_channels, project_publish_scope_was_detached,
    )
    from services.security import selection_ids, validate_integer

    project_id = validate_integer(str(params["project_id"]), min_val=1, max_val=2**31 - 1)
    if project_id is None or not project_pilot_enabled(owner_id):
        raise ProjectPublishReviewRequired
    source = await pool.fetchrow(
        """SELECT params->>'project_id' AS project_id,
                  params->'channel_ids' AS channel_ids,
                  (result->>'project_publish_scope_refused' IS NOT NULL
                   OR result->>'recurring_stop_reason' IS NOT NULL) AS review_required
             FROM operation_queue
            WHERE id=$1 AND owner_id=$2 AND op_type IN ('mass_publish','quick_post')""",
        source_id, owner_id,
    )
    if not source or source["project_id"] != str(params["project_id"]) or source["review_required"]:
        raise ProjectPublishReviewRequired
    original = source["channel_ids"]
    if isinstance(original, str):
        original = json.loads(original)
    confirmed, _ = selection_ids({"channel_ids": original}, "channel_ids")
    requested, _ = selection_ids(params, "channel_ids")
    if not confirmed or not requested or not set(requested).issubset(confirmed):
        raise ProjectPublishReviewRequired
    available = await project_publish_channels(pool, owner_id, project_id)
    if not set(requested).issubset(row["channel_id"] for row in available):
        raise ProjectPublishReviewRequired
    if await project_publish_scope_was_detached(
        pool, owner_id, project_id, requested, source_id, since=catalog_since,
    ):
        raise ProjectPublishReviewRequired
    params["_project_scope_since"] = catalog_since


async def check_catalog_publish_derivation(
    pool, owner_id: int, op_type: str, params: dict, source_id: int, *, copying: bool,
) -> str:
    """Дата исходного выбора для копии и повторов публикации."""
    from services.op_status import is_terminal
    from services.security import selection_ids, tg_id, validate_integer

    rejected = ProjectPublishReviewRequired(CATALOG_PUBLISH_REVIEW_MESSAGE)
    seen = set()
    original = None
    since = None
    parent_id = source_id
    for _ in range(RETRY_CHAIN_MAX):
        if parent_id in seen:
            raise rejected
        seen.add(parent_id)
        row = await pool.fetchrow(
            """SELECT params, created_at, status FROM operation_queue
               WHERE id=$1 AND owner_id=$2 AND op_type=$3""",
            parent_id, owner_id, op_type,
        )
        if not row:
            raise rejected
        source = json.loads(row["params"]) if isinstance(row["params"], str) else row["params"]
        if not isinstance(source, dict) or row["created_at"] is None:
            raise rejected
        if original is None:
            if copying and not is_terminal(row["status"]):
                raise rejected
            original = source
        since = min(since, row["created_at"]) if since is not None else row["created_at"]
        dates = [source[key] for key in ("_publication_catalog_since", "_project_scope_since")
                 if source.get(key) is not None]
        if dates:
            try:
                inherited = [datetime.fromisoformat(value) for value in dates]
            except (TypeError, ValueError):
                raise rejected from None
            if any(value.tzinfo is None for value in inherited):
                raise rejected
            since = min(since, *inherited)
            break
        parent = source.get("retry_of_op") or source.get("cloned_from_op")
        if parent is None:
            break
        parent_id = validate_integer(str(parent), min_val=1, max_val=2**63 - 1)
        if parent_id is None:
            raise rejected
    else:
        raise rejected

    if any(params.get(key) != original.get(key)
           for key in ("project_id", "target", "account_ids", "acc_id")):
        raise rejected
    confirmed, confirmed_error = selection_ids(original, "channel_ids")
    requested, requested_error = selection_ids(params, "channel_ids")
    if confirmed_error or requested_error or not requested or any(tg_id(x) is None for x in requested):
        raise rejected
    if confirmed:
        if not set(requested).issubset(confirmed) or (copying and set(requested) != set(confirmed)):
            raise rejected
    elif copying or not set(requested).issubset(
        await collect_failed_targets(pool, source_id, op_type)
    ):
        raise rejected

    if copying:
        column = "id" if op_type == "bulk_post_chans" else "channel_id"
        rows = await pool.fetch(
            f"""SELECT DISTINCT channel_id, {column} AS selected_id FROM managed_channels
                WHERE owner_id=$1 AND {column}=ANY($2::bigint[])
                  AND ($3::bigint IS NULL OR acc_id=$3)""",
            owner_id, requested, original.get("acc_id") if op_type == "bulk_post_chans" else None,
        )
        if {row["selected_id"] for row in rows} != set(requested) or await pool.fetchval(
            """SELECT EXISTS(
                   SELECT 1 FROM resource_selection_invalidations
                   WHERE owner_id=$1 AND scope=ANY($2::text[]) AND changed_at >= $3
               )""",
            owner_id, [f"channel:{row['channel_id']}" for row in rows], since,
        ):
            raise rejected
    cutoff = since.isoformat()
    if params.get("project_id") is not None and op_type != "bulk_post_chans":
        await _check_project_publish_derivation(pool, owner_id, params, source_id, catalog_since=cutoff)
    return cutoff


def is_ordinary_quick_owner_health(params: dict[str, Any]) -> bool:
    """Recognize the exact quick own-health shape, not an authorization verdict."""
    ids = params.get("account_ids")
    return (
        params.keys() <= {"account_ids", "check_spambot", "cross_owner"}
        and params.get("cross_owner", False) is False
        and params.get("check_spambot") is False
        and type(ids) is list
        and 1 <= len(ids) <= 32
        and all(type(acc_id) is int and 0 < acc_id < 2**63 for acc_id in ids)
    )


async def _lock_community_draft(conn, owner_id, params, sched) -> int | None:
    """Lock one owned draft; return only the exact durable admission receipt."""
    cid, did = params["community_id"], params["id"]
    draft = await conn.fetchrow(
        """SELECT d.status,d.op_id,d.scheduled_for,d.tg_message_id,d.published_at
             FROM cb_ai_drafts d JOIN cb_communities c ON c.id=d.community_id
            WHERE c.owner_id=$1 AND c.id=$2 AND d.id=$3 FOR UPDATE OF d""",
        owner_id, cid, did,
    )
    if draft is None or draft["status"] == "rejected":
        raise ValueError("Черновик не найден или отозван")
    identity = """owner_id=$1 AND op_type='community_publish' AND params->>'target'='draft'
                  AND params->>'community_id'=$2 AND params->>'id'=$3"""
    if draft["op_id"] is not None:
        receipt = await conn.fetchrow(
            f"SELECT id,status,scheduled_for FROM operation_queue WHERE {identity} AND id=$4",
            owner_id, str(cid), str(did), draft["op_id"],
        )
        if (receipt and receipt["status"] in op_status.IN_FLIGHT | {op_status.DONE}
                and draft["status"] in {"approved", "scheduled", "published"}
                and draft["scheduled_for"] == receipt["scheduled_for"] == sched):
            return int(receipt["id"])
        raise ValueError("Проверьте существующую публикацию в истории операций")
    if (draft["status"] != "draft" or draft["scheduled_for"] is not None
            or draft["tg_message_id"] is not None or draft["published_at"] is not None
            or await conn.fetchval(f"SELECT EXISTS (SELECT 1 FROM operation_queue WHERE {identity})",
                                   owner_id, str(cid), str(did))):
        raise ValueError("Не удалось подтвердить прошлую публикацию. Проверьте историю операций")
    return None


async def _reopen_farm_operation(conn, op_id: int, params_json: str, label: str) -> None:
    """Новый проход фермы в её постоянной операции. Строку запер farm_standing_op.admit.

    created_at — начало текущего прохода: по нему очередь справедлива к другим
    операциям владельца, а список показывает строку на своём месте. Незакрытую
    или отменённую строку не трогаем: отказ откатывает всю постановку.
    """
    reopened = await conn.execute(
        """UPDATE operation_queue
              SET status='pending', params=$2::jsonb, label=$3, result=NULL,
                  created_at=now(), started_at=NULL, finished_at=NULL, scheduled_for=NULL,
                  done_items=0, error_msg=NULL, last_error=NULL, retry_count=0,
                  revive_count=0, revive_mark=0, revive_total=0, acct_wait_since=NULL,
                  notified_at=NULL, claimed_by=NULL, journal_pruned=FALSE,
                  requires_approval=FALSE, pause_requested=FALSE
            WHERE id=$1 AND status IN ('done','partial','failed')""",
        op_id, params_json, label)
    if reopened != "UPDATE 1":
        raise RuntimeError("farm standing operation was not reopened")


async def submit(
    pool: asyncpg.Pool,
    owner_id: int,
    op_type: str,
    params: dict[str, Any],
    *,
    total_items: int = 0,
    scheduled_for: Optional[object] = None,   # ISO-строка или datetime
    template_id: Optional[int] = None,
    max_retries: Optional[int] = None,
    label: Optional[str] = None,
    bypass_plan_check: bool = False,
    dedup_window_sec: int | None = None,
    replay_presence_creation: bool = False,
    factory_launch: "FactoryLaunch | None" = None,
    geo_series_step: tuple[str, int] | None = None,
    receipt_source_op_id: int | None = None,
    community_draft_actor: str | None = None,
) -> int:
    """Поставить операцию в очередь. Возвращает op_id.

    Параметры:
      pool         — asyncpg pool
      owner_id     — telegram user_id владельца
      op_type      — тип операции (из OP_REGISTRY)
      params       — словарь параметров операции
      total_items  — общее количество элементов (для прогресс-бара)
      scheduled_for — ISO timestamp запуска (NULL = немедленно)
      template_id  — id шаблона (если применимо)
      max_retries  — переопределить количество повторов (None = из OP_REGISTRY)
      label        — человекочитаемая метка операции в очереди (None = описание
                     из OP_REGISTRY). Нужна, чтобы миграция прямых INSERT на шину
                     не теряла label, который они писали (см. Волна S/1A).
      dedup_window_sec — окно идемпотентности постановки (сек). None (по
                     умолчанию) = окно типа операции из OP_REGISTRY, иначе
                     DEFAULT_DEDUP_WINDOW_SEC; явное значение сильнее обоих.
                     Повторный сабмит идентичной операции
                     (owner+op_type+params+scheduled_for; косметические ключи
                     params из DEDUP_COSMETIC_KEYS и DEDUP_VOLATILE_KEYS
                     в сравнение не входят),
                     пока прежняя ещё в работе либо только что успешно
                     завершилась, вернёт её op_id вместо создания дубля.
                     Защищает от двойного тапа и retry после таймаута, включая
                     гонку «первый запрос уже успел завершиться». 0 = отключить
                     (для намеренных серий идентичных операций).
      replay_presence_creation — для исходного запуска из Mini App: вернуть
                     даже завершённый запуск того же плана. Явный повтор
                     упавших целей в боте не использует этот режим.

    Raises:
      ValueError — если op_type не зарегистрирован в OP_REGISTRY
      PlanRequiredError — если у владельца нет подписки под min_plan операции
    """
    if op_type not in OP_REGISTRY:
        raise ValueError(
            f"operation_bus: unknown op_type={op_type!r}. Register in OP_REGISTRY first."
        )

    community_draft = community_draft_actor is not None
    if community_draft and (
        op_type != "community_publish" or params.keys() != {"community_id", "target", "id"}
        or params["target"] != "draft" or total_items != 1 or bypass_plan_check
        or any(type(params[k]) is not int or not 0 < params[k] <= 2**63 - 1 for k in ("id", "community_id"))
    ):
        raise ValueError("Неверные параметры публикации черновика")

    # Предпросмотр (services/op_preview.py): обработчик дошёл до постановки с
    # готовыми параметрами — отдаём, что встало бы, и ничего не ставим.
    from services import op_preview as _op_preview
    if _op_preview.active():
        raise _op_preview.OperationPreview(await _op_preview.summarize(
            pool, owner_id, op_type, params, total_items=total_items,
            label=label, scheduled_for=scheduled_for))

    # A user already waiting for stored evidence should not consume a quota
    # unit just to learn that their next submission cannot be admitted. The
    # database guard remains authoritative for exact direct references only.
    lineage = []
    retry_sources = []
    if receipt_source_op_id is not None:
        if type(receipt_source_op_id) is not int or not 0 < receipt_source_op_id <= 2147483647:
            raise ValueError("invalid receipt source identifier")
        lineage.append(receipt_source_op_id)
        retry_sources.append(receipt_source_op_id)
    for key in ("retry_of_op", "cloned_from_op"):
        value = params.get(key)
        text = str(value) if isinstance(value, (int, str)) else ""
        if (text and len(text) <= 10 and text[0] != "0"
                and text.isascii() and text.isdecimal() and int(text) <= 2147483647):
            lineage.append(int(text))
            if key == "retry_of_op":
                retry_sources.append(int(text))
    if lineage:
        # Fast path: no pending marker observed and no traversal. A clone is
        # a fresh operation; preserve its existing exact-source-only guard.
        source_scope = "" if retry_sources else " AND id=ANY($2::int[])"
        try:
            async with asyncio.timeout(_PENDING_RECEIPT_LOOKUP_S):
                pending = await pool.fetchval(
                    "SELECT EXISTS (SELECT 1 FROM operation_queue WHERE owner_id=$1"
                    + source_scope + " AND " + _PENDING_RECEIPT_SQL + ")",
                    owner_id, *(() if retry_sources else (lineage,)),
                )
        except Exception as exc:
            log.warning("operation bus: receipt marker lookup unavailable (%s)", type(exc).__name__)
            raise DeadLetterSourceBusy() from None
        if pending:
            if not retry_sources:
                raise DeadLetterReceiptPending()
            await _guard_observed_retry_holds(pool, owner_id, lineage, retry_sources)

    if lineage and op_type == "community_publish":
        # Do not let a generic retry or clone treat unconfirmed publication as
        # missing work. A deliberate new publication still uses its normal path.
        try:
            async with asyncio.timeout(_PENDING_RECEIPT_LOOKUP_S):
                held = await pool.fetchval(
                    """SELECT EXISTS (
                         SELECT 1 FROM operation_queue WHERE owner_id=$1 AND id=ANY($2::int[])
                           AND op_type='community_publish'
                           AND result->'community_publication_unconfirmed'='true'::jsonb
                       )""", owner_id, lineage,
                )
        except Exception as exc:
            log.warning("operation bus: community receipt lookup unavailable (%s)", type(exc).__name__)
            raise DeadLetterSourceBusy() from None
        if held:
            raise ProjectPublishReviewRequired(COMMUNITY_PUBLICATION_REVIEW_MESSAGE)

    if lineage and await pool.fetchval(
        """SELECT EXISTS (
             SELECT 1 FROM operation_queue WHERE owner_id=$1 AND id=ANY($2::int[])
               AND starts_with(COALESCE(error_msg, ''), $3::text)
           )""", owner_id, lineage, op_status.RESTORE_REVIEW_MESSAGE,
    ):
        raise ProjectPublishReviewRequired(op_status.RESTORE_REVIEW_MESSAGE)

    if factory_launch:
        if op_type not in ("bulk_create_channels", "bot_factory"):
            raise ValueError("factory receipt on unsupported operation")

    publication_source = None
    publication_copy = False
    if op_type in CATALOG_PUBLICATION_TYPES:
        source = params.get("retry_of_op") or params.get("cloned_from_op")
        if source is not None:
            from services.security import validate_integer

            publication_source = validate_integer(str(source), min_val=1, max_val=2**63 - 1)
            if publication_source is None:
                raise ProjectPublishReviewRequired(CATALOG_PUBLISH_REVIEW_MESSAGE)
            publication_copy = params.get("retry_of_op") is None
            params["_publication_catalog_since"] = await check_catalog_publish_derivation(
                pool, owner_id, op_type, params, publication_source, copying=publication_copy,
            )

    meta = OP_REGISTRY[op_type]
    # Окно идемпотентности: своё у типа операции, если объявлено, иначе общее.
    # Явное значение от вызывающего сильнее обоих — в том числе 0, которым
    # намеренные серии идентичных операций отключают дедуп.
    if dedup_window_sec is None:
        dedup_window_sec = int(meta.get("dedup_window_sec")
                               or DEFAULT_DEDUP_WINDOW_SEC)
    # Централизованный тариф-гейт (defense-in-depth поверх гейтов в хендлерах):
    # объявленный min_plan становится авторитетным — free-юзер не поставит
    # платную операцию, даже если какой-то хендлер забыл проверку.
    _by_quota = False
    deferred_plan_error = None
    if not bypass_plan_check:
        if factory_launch or community_draft:
            try:
                await _enforce_min_plan(pool, owner_id, op_type, meta)
            except PlanRequiredError as exc:
                # A simultaneous replay must not fail because the original
                # request used the last free unit. Charge only after the
                # receipt lookup, in the same transaction as the insert.
                deferred_plan_error = exc
        else:
            _by_quota = await _enforce_min_plan(pool, owner_id, op_type, meta,
                                               consume_quota=geo_series_step is None)

    deferred_immunity_error = None
    try:
        await _enforce_immunity(pool, owner_id, op_type)
    except ImmunityBlockedError as exc:
        if factory_launch or community_draft:
            deferred_immunity_error = exc
        else:
            if _by_quota:
                from services import free_quota
                await free_quota.refund(pool, owner_id)
            raise
    except Exception:
        if _by_quota:
            from services import free_quota
            await free_quota.refund(pool, owner_id)
        raise

    retries = max_retries if max_retries is not None else meta.get("max_retries", 3)
    op_label = label or meta.get("description") or op_type

    from services.operation_secrets import seal_operation_params

    # Отпечаток чувствительных params считается БЕЗ косметических ключей —
    # иначе указатель на прогресс-бар менял бы отпечаток на каждом тапе, и
    # дедуп по отпечатку был бы так же слеп, как дедуп по целому params.
    # Свои для типа ключи вне личности (`dedup_ignore_keys` в OP_REGISTRY):
    # id записи, которую вызывающий заводит ДО постановки, у каждого тапа свой.
    _excluded = _DEDUP_EXCLUDED_KEYS + tuple(meta.get("dedup_ignore_keys") or ())
    if op_type == "bulk_create_channels":
        from services.factory_roster import PRIVATE_ROSTER_VERSION_KEY, is_private_roster_candidate

        # Existing journal step numbers used selector order. Opt in only on
        # new paid private confirmations; never reinterpret an in-flight plan.
        _excluded += (PRIVATE_ROSTER_VERSION_KEY,)
        if (factory_launch and not bypass_plan_check and deferred_plan_error is None
                and is_private_roster_candidate(params)):
            params = {**params, PRIVATE_ROSTER_VERSION_KEY: True}
    _outside_identity = {k: params[k] for k in _excluded
                         if k in params}
    stored_params, sensitive_params_fp = seal_operation_params(
        _dedup_identity_params(params, _excluded))
    stored_params.update(_outside_identity)
    params_json = json.dumps(stored_params, ensure_ascii=False)
    dedup_params_json = json.dumps(
        _dedup_identity_params(stored_params, _excluded), ensure_ascii=False)
    sched = _coerce_scheduled_for(scheduled_for)
    ordinary_owner_health = (
        op_type == "check_accounts_health"
        and not bypass_plan_check
        and scheduled_for is None
        and template_id is None
        and max_retries is None
        and factory_launch is None
        and geo_series_step is None
        and not replay_presence_creation
        and is_ordinary_quick_owner_health(stored_params)
        and type(total_items) is int
        and total_items == len(stored_params["account_ids"])
    )
    owner_health_committed = False

    # The interactive kick and periodic Farm check submit the same job using
    # different notification flags. Keep the guard on those exact entry
    # shapes; do not bypass separate retry/lineage checks or reorder schedules.
    farm_job_id = params.get("job_id")
    ordinary_farm_create = (
        op_type == "farm_create" and sched is None and scheduled_for is None
        and template_id is None and max_retries is None and receipt_source_op_id is None
        and factory_launch is None and geo_series_step is None and not replay_presence_creation
        and type(farm_job_id) is int and 0 < farm_job_id <= 2**63 - 1
        and (params.keys() == {"job_id"} or
             (params.keys() == {"job_id", "scheduled"} and params["scheduled"] is True))
    )
    farm_reused = False
    # Проход фермы продолжает свою постоянную операцию, а не заводит новую
    # (services/farm_standing_op.py). Отложенные, шаблонные и повторные
    # постановки идут обычным путём.
    farm_scope = None
    farm_reopened = False
    if (op_type in farm_standing_op.KEYS and sched is None and template_id is None
            and max_retries is None and receipt_source_op_id is None):
        farm_scope = farm_standing_op.scope(op_type, params)

    # Идемпотентность постановки. Двойной тап кнопки или retry клиента после
    # таймаута НЕ должны плодить дубль-операцию: 82 вызова submit() идут через
    # этот choke point, поэтому дедуп здесь защищает весь продукт от двойного
    # исполнения (двойная стоимость расходников, удвоенный риск для аккаунтов).
    # pg_advisory_xact_lock сериализует одновременные идентичные сабмиты (закрывает
    # TOCTOU без изменения схемы); внутри окна ищем ещё-в-полёте идентичную
    # операцию. Отличающиеся params (в т.ч. per-account циклы) не дедупятся —
    # ложных слияний нет. Отключается dedup_window_sec=0.
    try:
        reused = False
        async with pool.acquire() as conn:
            async with conn.transaction():
                factory_replay = False
                if factory_launch:
                    await lock_factory_launch(conn, owner_id, factory_launch.key)
                    receipt = await find_factory_receipt(
                        conn, owner_id, op_type, factory_launch.key, factory_launch.digest,
                    )
                    if receipt:
                        op_id, reused = receipt["op_id"] or 0, True
                        factory_replay = True
                    elif deferred_immunity_error:
                        raise deferred_immunity_error
                if community_draft:
                    adm = await _lock_community_draft(conn, owner_id, params, sched)
                    if adm is not None:
                        op_id, reused = adm, True
                    elif deferred_immunity_error:
                        raise deferred_immunity_error
                if op_type == "instagram_sync":
                    from services.instagram_sync import find_submitted_sync
                    sync_op = await find_submitted_sync(conn, owner_id, params)
                    if sync_op is not None:
                        op_id, reused = int(sync_op), True
                if publication_source is not None:
                    from services.op_status import IN_FLIGHT

                    await conn.execute(
                        "SELECT pg_advisory_xact_lock(hashtextextended($1, 0))",
                        f"publication-derivation|{owner_id}|{publication_source}",
                    )
                    if await conn.fetchval(
                        """SELECT id FROM operation_queue WHERE owner_id=$1 AND op_type=$2
                             AND status=ANY($4::text[]) AND (
                                params->>'cloned_from_op'=$3
                                OR ($5 AND params->>'retry_of_op'=$3)) LIMIT 1""",
                        owner_id, op_type, str(publication_source), sorted(IN_FLIGHT), publication_copy,
                    ):
                        raise ProjectPublishReviewRequired("Копия или повтор этой операции уже идёт. Дождитесь итога.")
                # Один активный запуск на план, независимо от входа и возраста
                # операции. Параметры бота и Mini App могут отличаться.
                if op_type in _PRESENCE_CREATION_TYPES and params.get("plan_id"):
                    active = await _active_presence_launch(conn, owner_id, str(params["plan_id"]))
                    if active is not None:
                        op_id = int(active)
                        reused = True
                    elif replay_presence_creation:
                        # Под тем же lock: операция может закончиться между
                        # первоначальным чтением Mini App и постановкой.
                        receipt = await get_presence_creation_operation(conn, owner_id, params["plan_id"])
                        if receipt:
                            op_id, reused = int(receipt["id"]), True
                        else:
                            from services.geo_destination import lock_geo_launch_destination

                            await lock_geo_launch_destination(conn, owner_id, params["plan_id"],
                                                              params.get("confirmed_destination"))
                geo_series_family = None
                if not reused and op_type == "global_presence_channel" and params.get("plan_id"):
                    from services.geo_channel_rollout import guard_wave_launch

                    geo_series_family = await guard_wave_launch(conn, owner_id, params["plan_id"], geo_series_step)
                if op_type == "deploy_network" and params.get("instance_id") is not None:
                    await conn.execute(
                        "SELECT pg_advisory_xact_lock(hashtextextended($1, 0))",
                        f"deploy-network|{owner_id}|{params['instance_id']}",
                    )
                    from services import op_status as _deploy_status
                    if params.get("approval_digest"):
                        confirmed = await conn.fetchval(
                            """SELECT id FROM operation_queue WHERE owner_id=$1 AND op_type='deploy_network'
                               AND params->>'instance_id'=$2 AND params->>'approval_digest'=$3
                               ORDER BY id LIMIT 1""",
                            owner_id, str(params["instance_id"]), params["approval_digest"],
                        )
                        if confirmed:
                            op_id, reused = int(confirmed), True
                    if not reused:
                        active = await conn.fetchrow(
                            """SELECT id, params->>'topology_digest' AS digest,
                                      params->>'account_id' AS executor,
                                      params->>'approval_digest' AS approval,
                                      scheduled_for
                               FROM operation_queue
                               WHERE owner_id=$1 AND op_type='deploy_network'
                                 AND params->>'instance_id'=$2
                                 AND status=ANY($3::text[]) ORDER BY id LIMIT 1""",
                            owner_id, str(params["instance_id"]), sorted(_deploy_status.IN_FLIGHT),
                        )
                        if active:
                            # Окно HTTP-дедупликации отвечает лишь за близкие
                            # повторы, а развёртывание может идти часами.
                            # Устаревший вход без токена тоже занимает проект.
                            executor = params.get("account_id")
                            executor = str(executor) if executor is not None else None
                            if (active["digest"] != params.get("topology_digest")
                                    or active["executor"] != executor
                                    or active["approval"] != params.get("approval_digest")
                                    or active["scheduled_for"] != sched):
                                raise PermissionError("Для этого проекта уже идёт другое развёртывание")
                            op_id, reused = int(active["id"]), True
                if ordinary_farm_create and not reused:
                    await conn.execute(
                        "SELECT pg_advisory_xact_lock(hashtextextended($1, 0))",
                        f"farm-create|{owner_id}|{farm_job_id}",
                    )
                    active = await conn.fetchval(
                        """SELECT id FROM operation_queue
                           WHERE owner_id=$1 AND op_type='farm_create'
                             AND params->>'job_id'=$2 AND status=ANY($3::text[])
                           ORDER BY id LIMIT 1""",
                        owner_id, str(farm_job_id), sorted(op_status.IN_FLIGHT),
                    )
                    if active is not None:
                        op_id, reused, farm_reused = int(active), True, True
                if farm_scope is not None and not reused:
                    admitted = await farm_standing_op.admit(conn, owner_id, op_type, farm_scope)
                    if admitted is not None:
                        op_id, farm_reopened = admitted
                        reused = farm_reused = not farm_reopened
                        if farm_reopened:
                            await _reopen_farm_operation(conn, op_id, params_json, op_label)
                if (not reused and not farm_reopened and not community_draft
                        and dedup_window_sec and dedup_window_sec > 0):
                    dedup_identity = sensitive_params_fp or dedup_params_json
                    _dedup_statuses = _dedup_status_sql()
                    await conn.execute(
                        "SELECT pg_advisory_xact_lock(hashtextextended($1, 0))",
                        f"opbus|{owner_id}|{op_type}|{dedup_identity}|{sched}",
                    )
                    if sensitive_params_fp:
                        existing = await conn.fetchval(
                            f"""SELECT id FROM operation_queue
                               WHERE owner_id = $1 AND op_type = $2
                                 AND status IN {_dedup_statuses}
                                 AND params->>'_sealed_params_fp' = $3
                                 AND scheduled_for IS NOT DISTINCT FROM $4::timestamptz
                                 AND created_at > NOW() - make_interval(secs => $5)
                               ORDER BY id DESC LIMIT 1""",
                            owner_id, op_type, sensitive_params_fp, sched,
                            dedup_window_sec,
                        )
                    else:
                        existing = await conn.fetchval(
                            f"""SELECT id FROM operation_queue
                               WHERE owner_id = $1 AND op_type = $2
                                 AND status IN {_dedup_statuses}
                                 AND params - $6::text[] = $3::jsonb
                                 AND scheduled_for IS NOT DISTINCT FROM $4::timestamptz
                                 AND created_at > NOW() - make_interval(secs => $5)
                               ORDER BY id DESC LIMIT 1""",
                            owner_id, op_type, dedup_params_json, sched,
                            dedup_window_sec, list(_excluded),
                        )
                    if existing is not None:
                        op_id = int(existing)
                        reused = True
                if not reused and not farm_reopened:
                    # Some legacy retry surfaces deliberately insert no lineage
                    # into params. Honor their explicit source without changing
                    # dedup keys, worker target logic or journal inheritance.
                    if receipt_source_op_id is not None:
                        source_pending = await conn.fetchval(
                            "SELECT _lock_dead_letter_receipt_source($1,$2,$3)",
                            receipt_source_op_id, owner_id, op_type,
                        )
                        if source_pending is None:
                            raise ValueError("receipt source is no longer available")
                        if source_pending:
                            raise DeadLetterReceiptPending()
                    if deferred_plan_error:
                        from services import free_quota as _factory_quota
                        if not await _factory_quota.consume(conn, owner_id, op_type):
                            if _factory_quota.covers(op_type):
                                raise PlanRequiredError(op_type, deferred_plan_error.required_plan, quota_spent=True)
                            raise deferred_plan_error
                    row = await conn.fetchrow(
                        """INSERT INTO operation_queue
                               (owner_id, op_type, status, params,
                                total_items, done_items,
                                scheduled_for, template_id, max_retries, label, created_at)
                           VALUES ($1, $2, 'pending', $3::jsonb,
                                   $4, 0,
                                   $5::timestamptz, $6, $7, $8, NOW())
                           RETURNING id""",
                        owner_id, op_type,
                        (json.dumps({**stored_params, "geo_series_private": True}, ensure_ascii=False)
                         if geo_series_family else params_json), total_items, sched,
                        template_id, retries, op_label,
                    )
                    op_id = int(row["id"])
                    if community_draft:
                        bound = await conn.fetchval(
                            """UPDATE cb_ai_drafts SET status=$3,scheduled_for=$4,op_id=$5
                               WHERE id=$1 AND community_id=$2 RETURNING id""",
                            params["id"], params["community_id"],
                            "scheduled" if sched is not None else "approved", sched, op_id,
                        )
                        if bound != params["id"]:
                            raise RuntimeError("draft operation binding was not recorded")
                    if geo_series_family:
                        from services.geo_channel_series import record_claim

                        await record_claim(conn, owner_id, geo_series_family, op_id)
                if factory_launch and not factory_replay:
                    await conn.execute(
                        """INSERT INTO factory_launch_receipts
                           (owner_id, request_id, op_type, payload_sha256, op_id, resource_count)
                           VALUES($1, $2, $3, $4, $5, $6)""",
                        owner_id, factory_launch.key, op_type, factory_launch.digest, op_id, total_items,
                    )
                if op_type == "instagram_sync":
                    from services.instagram_sync import record_submitted_sync
                    await record_submitted_sync(conn, owner_id, params, op_id)
            if ordinary_owner_health and not reused:
                try:
                    # asyncpg's inner transaction could be a savepoint if a
                    # wrapped pool supplied a connection already in a transaction.
                    owner_health_committed = conn.is_in_transaction() is False
                except Exception:
                    # An unconfirmed commit can still be handled by the regular poll.
                    pass
    except Exception as exc:
        if _by_quota:
            from services import free_quota
            await free_quota.refund(pool, owner_id)
        if (isinstance(exc, asyncpg.CheckViolationError) and
                exc.constraint_name == "operation_queue_dead_letter_receipt_ready"):
            raise DeadLetterReceiptPending() from exc
        if (isinstance(exc, asyncpg.LockNotAvailableError) and
                exc.constraint_name == "operation_queue_dead_letter_source_busy"):
            raise DeadLetterSourceBusy() from exc
        raise
    if reused and _by_quota:
        # Двойной тап: операция уже стоит, вторую единицу квоты не берём.
        from services import free_quota
        await free_quota.refund(pool, owner_id)

    if reused:
        log.info(
            "operation_bus: дедуп повторного сабмита op_type=%s owner=%d "
            "(%s) → переиспользую op_id=%d",
            op_type, owner_id, "активная операция Фермы" if farm_reused else f"окно {dedup_window_sec}с", op_id,
        )
        # СЧЁТЧИК, А НЕ ТОЛЬКО ЛОГ. Дедуп, который не срабатывает ни разу,
        # снаружи выглядит ровно как работающий: защита на месте, тесты
        # зелёные, логов владелец не читает. Так и жили два места, где в
        # дедуп-ключ попадало значение, своё у каждого тапа, — ноль
        # срабатываний на графике был бы виден сразу. Счётчик вспомогателен:
        # его сбой не повод терять операцию.
        try:
            from services import metrics as _m

            _m.inc("infragram_submit_deduped_total", {"op_type": op_type})
        except Exception:
            pass
        return op_id

    if (factory_launch and not bypass_plan_check and deferred_plan_error is None
            and sched is None and op_type == "bulk_create_channels"):
        try:
            from services.factory_dispatch_hint import offer

            offer(pool, op_type, stored_params, op_id, total_items)
        except Exception:
            # It is already committed; the next regular scan still sees it.
            log.debug("operation_bus: optional Factory hint unavailable", exc_info=True)
    log.info(
        "operation_bus: " + ("reopened" if farm_reopened else "submitted")
        + " op_id=%d op_type=%s owner=%d total_items=%d",
        op_id,
        op_type,
        owner_id,
        total_items,
    )
    # Единый choke point: КАЖДАЯ новая операция попадает в память организма
    # (событие op_queued). Пара к op_done из op_worker — полный ЖЦ операции виден
    # мозгу без правки 20 эндпоинтов. Дедуп-повторы op_queued НЕ эмитят (событие
    # только для реально созданной операции). Fail-open — шина не блокер.
    try:
        from services.organism import spine
        await spine.emit(pool, owner_id, "op_queued",
                         {"op_id": op_id, "op_type": op_type,
                          "label": op_label, "total_items": total_items})
    except Exception:
        pass

    # Avoid racing the submit-side lifecycle event with the idle worker.
    if owner_health_committed:
        try:
            from services.owner_health_hint import offer

            offer(op_id, pool=pool)
        except Exception:
            # It is already committed; the next regular scan still sees it.
            log.debug("operation_bus: optional owner-health hint unavailable", exc_info=True)

    # Разбудить исполнителя: операция «на сейчас» стартует сразу, а не через
    # остаток 10-секундного сна поллера (services/op_submit_wake.py). Только
    # после коммита — будильник до вставки строки разбудил бы пустой разбор.
    # Отложенную будить незачем: поллер не возьмёт её раньше срока.
    if sched is None:
        try:
            from services import op_submit_wake

            op_submit_wake.poke()
        except Exception:
            log.debug("operation_bus: будильник исполнителя недоступен", exc_info=True)

    if community_draft:
        try:
            from services import community_society

            await community_society.mod_log(pool, params["community_id"], community_draft_actor,
                                            "draft_publish", None, f"черновик №{params['id']}")
        except Exception as exc:
            log.warning("community draft admission: audit unavailable (%s)", type(exc).__name__)

    return op_id


# Из каких состояний операцию можно отменить — по умолчанию из ЛЮБОГО
# нетерминального. Раньше дверь по умолчанию знала только ('pending',
# 'running'), а поверхности расширяли набор каждая по-своему: мини-апп — ещё
# 'paused', экран отчётов — 'paused' и 'waiting_approval', кнопка бота в
# «Массовых операциях» и отмена из планировщика — ничего. Отмена
# приостановленной или запланированной операции из бота отвечала «уже
# завершена», операция оставалась живой и после «▶️ Возобновить всё» или в
# своё время запускалась — владелец видел, как СИСТЕМА ПОВТОРЯЕТ ОТМЕНЁННОЕ.
# Сужать набор поверхность по-прежнему может (апрув — только
# 'waiting_approval'); расширять больше некуда.
CANCELLABLE = ("pending", "running", "paused", "scheduled", "waiting_approval")


async def _savepoint_step(pool, step):
    """Дополнительный шаг отмены, который не должен ронять её транзакцию.

    `cancel` зовут ВНУТРИ чужой транзакции (instagram_campaign.control_campaign
    держит conn.transaction()). Сбой побочного шага — нет таблицы broadcasts,
    журнал недоступен — помечает транзакцию aborted, и уже выставленный
    finished_at откатывается, а дверь к тому моменту уже вернула True:
    владелец видит «отменена», операция остаётся pending. SAVEPOINT откатывает
    только шаг; сама отмена фиксируется.
    """
    try:
        in_tx = bool(pool.is_in_transaction())
    except Exception:
        in_tx = False
    if not in_tx:
        try:
            return await step()
        except Exception as e:
            log.warning("operation_bus: побочный шаг отмены не выполнен: %s", e)
            return None
    await pool.execute("SAVEPOINT op_cancel_optional")
    try:
        result = await step()
    except Exception as e:
        try:
            await pool.execute("ROLLBACK TO SAVEPOINT op_cancel_optional")
        except Exception:
            pass
        log.warning("operation_bus: побочный шаг отмены не выполнен: %s", e)
        return None
    # Шаг мог ПРОГЛОТИТЬ SQL-ошибку (log_exc_swallow) — транзакция уже
    # aborted, RELEASE тогда падает. Откатываем savepoint и не топим отмену.
    try:
        await pool.execute("RELEASE SAVEPOINT op_cancel_optional")
    except Exception:
        try:
            await pool.execute("ROLLBACK TO SAVEPOINT op_cancel_optional")
        except Exception:
            pass
    return result


async def cancel(
    pool: asyncpg.Pool, op_id: int, owner_id: int,
    allow: "tuple[str, ...]" = CANCELLABLE,
) -> bool:
    """Отменить операцию. Возвращает True если операция найдена и отменена.

    ЕДИНСТВЕННАЯ ДВЕРЬ ОТМЕНЫ — как submit() для постановки. Раньше её не было:
    отмена жила пятью сырыми UPDATE по разным поверхностям (мини-апп, два экрана
    бота, экран апрува, массовые операции), и каждая расходилась с остальными:

      * три из пяти не ставили `finished_at` вовсе — у отменённой операции не
        было времени завершения, то есть «сколько шла» и «когда закончилась» не
        мог ответить никто;
      * одна не фильтровала статус совсем и могла отменить уже завершённую;
      * ни одна не дописывала `result` и не объявляла исход, поэтому отмена из
        очереди не попадала ни на график исходов, ни в подписанный аудит-трейл,
        ни в память организма — хотя `op_queued` из submit() обещает полный
        жизненный цикл.

    `allow` — из каких состояний отмена разрешена этой поверхности; сужать и
    расширять набор можно, но проверка статуса остаётся внутри запроса, а не на
    стороне вызывающего (между SELECT и UPDATE операция успевает стартовать).

    Проверяет owner_id для защиты от несанкционированной отмены.
    """
    row = await transition_cancel(pool, op_id, owner_id, allow)
    if row is None:
        return False
    await finalize_committed_cancel(pool, op_id, owner_id, row)
    return True


async def transition_cancel(
    pool: asyncpg.Pool | asyncpg.Connection, op_id: int, owner_id: int,
    allow: tuple[str, ...],
) -> asyncpg.Record | None:
    """The durable write only; callers with a transaction must commit before finalizing."""
    # Старый статус нужен, чтобы знать, успел ли воркер взять операцию. CTE с
    # FOR UPDATE делает это в том же запросе: отдельным SELECT'ом до UPDATE
    # ответ мог бы устареть ровно в ту миллисекунду, когда поллер её подхватил.
    return await pool.fetchrow(
        """WITH before AS (
               SELECT id, status FROM operation_queue
                WHERE id = $1 AND owner_id = $2
                  FOR UPDATE
           )
           UPDATE operation_queue q
              SET status = 'cancelled', finished_at = NOW()
             FROM before b
            WHERE q.id = b.id
              AND b.status = ANY($3::text[])
        RETURNING b.status AS was_status, q.op_type, q.params, q.finished_at""",
        op_id,
        owner_id,
        [str(x) for x in allow],
    )


async def finalize_committed_cancel(
    pool: asyncpg.Pool, op_id: int, owner_id: int, row: asyncpg.Record,
) -> None:
    """Complete best-effort effects from a confirmed commit, outside its transaction."""
    log.info("operation_bus: op_id=%d cancelled by owner=%d", op_id, owner_id)
    # Рассылки, которые операция уже завела, гасим ЗДЕСЬ, а не только в
    # исполнителе: у строки `broadcasts` свой статус, и старт процесса
    # (`broadcaster.resume_interrupted`) поднимает всё, что стоит в
    # ('pending','running'). Отменённая до запуска операция исполнителя не
    # видит никогда, а запущенная может не дожить до своей проверки отмены
    # (SIGTERM на деплое) — и в обоих случаях ближайший деплой отправлял
    # ОТМЕНЁННУЮ рассылку живым людям.
    await _savepoint_step(
        pool, lambda: stop_linked_broadcasts(pool, op_id, owner_id))
    # Итог запущенной операции пишет сам воркер, а ожидающей — эта дверь.
    # Если журнал временно недоступен, статус всё равно сохранён: сторож
    # сможет дописать итог, когда получит подтверждённые счётчики.
    if str(row["was_status"]) == "running":
        return
    await _savepoint_step(pool, lambda: _close_cancelled_pending(
        pool, op_id, owner_id,
        str(row["op_type"] or "unknown"), row["params"],
        finished_at=row["finished_at"]))


def stopped_account_ids(raw) -> list[int]:
    """Список снятых владельцем аккаунтов из `params.stopped_account_ids`
    (jsonb приходит строкой либо уже списком). Мусор пропускается."""
    if isinstance(raw, str):
        try:
            raw = json.loads(raw or "[]")
        except (TypeError, ValueError):
            return []
    out: list[int] = []
    for x in (raw if isinstance(raw, (list, tuple)) else []):
        try:
            v = int(x)
        except (TypeError, ValueError):
            continue
        if v > 0 and v not in out:
            out.append(v)
    return out


async def stop_accounts(
    pool: asyncpg.Pool, op_id: int, owner_id: int, account_ids,
) -> dict:
    """Снять аккаунты с операции, не останавливая её целиком.

    Дверь одна на все поверхности, как `cancel`. Что делает:

      * дописывает аккаунты в `params.stopped_account_ids` — их больше не
        выдаёт ни один захват этой операции (op_worker.try_claim_accounts и
        _claim_available_accounts читают список при каждом захвате, то есть и
        после рестарта процесса, и в другом процессе);
      * у ИДУЩЕЙ операции ставит `params.restart_pass` — исполнитель снимает
        текущий проход так же, как деплой, и возвращает строку в очередь;
        следующий проход идёт уже без снятых аккаунтов, а сделанное не
        повторяет (цели отмечены до действия);
      * если сняты ВСЕ явно выбранные аккаунты операции — работать ей нечем, и
        это честная отмена всей операции, а не вечное «ждёт свободный флот».

    Повторный запрос по уже снятым аккаунтам не прерывает новый проход,
    но не отменяет восстановление незавершённой отмены всей операции.
    Рассылки ботом аккаунтов не используют — для них отказ с причиной.
    Возвращает {"ok", "status", "stopped", "restarting", "cancelled"} или
    {"ok": False, "error"}.
    """
    from services import op_status as _ost

    want: list[int] = []
    for x in (account_ids or []):
        try:
            v = int(x)
        except (TypeError, ValueError):
            continue
        if v > 0 and v not in want:
            want.append(v)
    if not want:
        return {"ok": False, "error": "Не выбраны аккаунты"}
    async with pool.acquire() as conn:
        async with conn.transaction():
            row = await conn.fetchrow(
                "SELECT status, op_type, params FROM operation_queue "
                "WHERE id=$1 AND owner_id=$2 FOR UPDATE", op_id, owner_id)
            if not row:
                return {"ok": False, "error": "Операция не найдена"}
            status = str(row["status"] or "")
            if _ost.is_terminal(status):
                return {"ok": False, "error": "Операция уже завершена"}
            if str(row["op_type"]) in _ost.PAUSE_AT_PASS_END_OPS:
                return {"ok": False,
                        "error": "Рассылка ботом идёт без аккаунтов — снимать "
                                 "нечего. Её можно приостановить или отменить."}
            params = row["params"]
            if isinstance(params, str):
                try:
                    params = json.loads(params or "{}")
                except (TypeError, ValueError):
                    params = {}
            if not isinstance(params, dict):
                params = {}
            stopped = stopped_account_ids(params.get("stopped_account_ids"))
            added = [v for v in want if v not in stopped]
            stopped.extend(added)
            chosen = stopped_account_ids(params.get("account_ids"))
            if not chosen and params.get("account_id") is not None:
                chosen = stopped_account_ids([params.get("account_id")])
            all_gone = bool(chosen) and set(chosen) <= set(stopped)
            if not added and not all_gone:
                return {"ok": True, "status": status, "stopped": stopped,
                        "unchanged": True, "restarting": False, "cancelled": False}
            restarting = status == _ost.RUNNING and not all_gone
            if added:
                patch = {"stopped_account_ids": stopped}
                if restarting:
                    patch["restart_pass"] = True
                await conn.execute(
                    "UPDATE operation_queue SET params = COALESCE(params, "
                    "'{}'::jsonb) || $2::jsonb WHERE id=$1",
                    op_id, json.dumps(patch))
    if all_gone:
        # Между сохранением списка и общей дверью операция могла завершиться.
        # Нельзя подтверждать отмену, которую общая дверь не записала.
        if not await cancel(pool, op_id, owner_id):
            return {"ok": False, "error": "Отмена не подтверждена. Обновите карточку операции."}
        return {"ok": True, "status": _ost.CANCELLED, "stopped": stopped,
                "restarting": False, "cancelled": True}
    log.info("operation_bus: op_id=%d — владелец %d снял аккаунты %s",
             op_id, owner_id, want)
    return {"ok": True, "status": status, "stopped": stopped,
            "restarting": restarting, "cancelled": False}


def linked_broadcast_ids(params) -> list[int]:
    """Строки `broadcasts`, которые везёт операция: `broadcast_id` одиночной
    рассылки и `launched_bc_ids` сетевой. Мусор в params пропускается."""
    if isinstance(params, str):
        try:
            params = json.loads(params or "{}")
        except (TypeError, ValueError):
            return []
    if not isinstance(params, dict):
        return []
    raw = [params.get("broadcast_id")] + list(params.get("launched_bc_ids") or [])
    out: list[int] = []
    for x in raw:
        try:
            v = int(x)
        except (TypeError, ValueError):
            continue
        if v > 0 and v not in out:
            out.append(v)
    return out


async def stop_linked_broadcasts(pool: asyncpg.Pool, op_id: int, owner_id: int) -> int:
    """Stop only broadcasts durably bound to this cancelled owned operation."""
    from database import db

    for attempt in range(2):
        try:
            ids = await db.cancel_operation_broadcast_rows(pool, op_id, owner_id)
            break
        except Exception:
            if attempt == 0:
                await asyncio.sleep(0.5)
    else:
        # A later startup can reconcile the durable operation cancellation.
        log.warning("operation_bus: linked broadcast stop not confirmed op=%s", op_id)
        try:
            from services import metrics
            metrics.inc("infragram_broadcast_stop_write_failures_total")
        except Exception:
            pass
        return 0
    if not ids:
        return 0
    try:
        from services import broadcaster as _bc
        for bc_id in ids:
            try:
                _bc.cancel(bc_id)
            except Exception:
                pass
    except Exception:
        pass
    return len(ids)


async def _close_cancelled_pending(
    pool: asyncpg.Pool, op_id: int, owner_id: int, op_type: str, params,
    *, finished_at: datetime,
) -> None:
    """Дописать итог отменённой ОЖИДАЮЩЕЙ операции. Никогда не бросает.

    Счётчики берём из журнала целей: «ожидающая» не значит «ничего не делала».
    Операция возвращается в очередь после флуд-паузы, рестарта воркера и
    занятого флота, поэтому на момент отмены у неё могут быть взятые цели — и
    для владельца именно их число отвечает на вопрос «продолжать ли с нуля».
    При недоступном журнале не сохраняем мнимые нули; сторож сможет
    восстановить итог отдельно от уже принятой отмены.
    """
    phase = "cancel_receipt_read_failed"
    try:
        from services import op_worker as _ow

        if isinstance(params, str):
            try:
                params = json.loads(params)
            except (ValueError, TypeError):
                params = None
        if not isinstance(params, dict):
            params = {}
        ok_n, failed_n = await _ow._journal_counters(
            pool, op_id, recovery_owner_id=owner_id, terminal_cancelled=True,
        )
        if ok_n:
            summary = f"🚫 Отменена из очереди, успело {ok_n}"
        elif failed_n:
            summary = "🚫 Отменена из очереди. В журнале нет подтверждённых успехов"
        else:
            summary = "🚫 Отменена из очереди. В журнале нет подтверждённых результатов"
        result = {"status": op_status.CANCELLED, "ok": ok_n, "failed": failed_n,
                  "total": ok_n + failed_n, "summary": summary,
                  "duration_s": 0.0, "op_type": op_type}
        # If acknowledgement is lost, the write may still have committed.
        phase = "cancel_receipt_write_unconfirmed"
        written = await pool.execute(
            "UPDATE operation_queue SET result=$2::jsonb, acct_wait_since=NULL "
            "WHERE id=$1 AND status='cancelled' AND owner_id=$3 "
            "AND finished_at=$4 AND result IS NULL",
            op_id, json.dumps(result, ensure_ascii=False), owner_id, finished_at,
        )
        if written != "UPDATE 1":
            return
        # Failure outside the queue does not invalidate a confirmed receipt.
        phase = "cancel_receipt_publish_failed"
        await _ow._announce_op_outcome(
            pool, op_id, owner_id, op_type, params, op_status.CANCELLED,
            ok_n, failed_n, summary)
    except Exception as e:
        log.warning("operation_bus: %s op=%d error_type=%s", phase, op_id, type(e).__name__)


async def get_status(pool: asyncpg.Pool, op_id: int) -> dict | None:
    """Получить статус операции.

    Возвращает dict с полями: id, op_type, status, done_items, total_items,
    created_at, started_at, finished_at, error_msg, result или None если не найдено.
    """
    row = await pool.fetchrow(
        """SELECT id, owner_id, op_type, status,
                  done_items, total_items,
                  created_at, started_at, finished_at,
                  error_msg, result, retry_count, last_error
           FROM operation_queue
           WHERE id = $1""",
        op_id,
    )
    if not row:
        return None

    meta = OP_REGISTRY.get(row["op_type"], {})
    return {
        **dict(row),
        "description": meta.get("description", row["op_type"]),
        "icon": meta.get("icon", "⚙️"),
    }


async def list_active(
    pool: asyncpg.Pool,
    owner_id: int,
    limit: int = 20,
) -> list[dict]:
    """Список активных операций (pending + running) для владельца."""
    rows = await pool.fetch(
        """SELECT id, op_type, status, done_items, total_items,
                  created_at, started_at, scheduled_for
           FROM operation_queue
           WHERE owner_id = $1
             AND status IN ('pending', 'running')
           ORDER BY created_at DESC
           LIMIT $2""",
        owner_id,
        limit,
    )
    result = []
    for row in rows:
        meta = OP_REGISTRY.get(row["op_type"], {})
        result.append(
            {
                **dict(row),
                "description": meta.get("description", row["op_type"]),
                "icon": meta.get("icon", "⚙️"),
            }
        )
    return result


async def list_recent(
    pool: asyncpg.Pool,
    owner_id: int,
    limit: int = 10,
) -> list[dict]:
    """Список завершённых/отменённых операций для истории.

    `partial` обязан быть в списке. Это терминальный статус недоведённой работы
    (services/op_status.py), и без него операция, взявшая часть целей, не
    попадала НИКУДА: в активных её нет (не pending/running), в истории тоже —
    владелец видел, как операция просто исчезает.
    """
    rows = await pool.fetch(
        """SELECT id, op_type, status, done_items, total_items,
                  created_at, started_at, finished_at,
                  error_msg, retry_count
           FROM operation_queue
           WHERE owner_id = $1
             AND status IN ('done', 'partial', 'failed', 'cancelled', 'skipped')
           ORDER BY finished_at DESC NULLS LAST, created_at DESC
           LIMIT $2""",
        owner_id,
        limit,
    )
    result = []
    for row in rows:
        meta = OP_REGISTRY.get(row["op_type"], {})
        result.append(
            {
                **dict(row),
                "description": meta.get("description", row["op_type"]),
                "icon": meta.get("icon", "⚙️"),
            }
        )
    return result


def describe(op_type: str) -> str:
    """Вернуть человекочитаемое описание типа операции."""
    meta = OP_REGISTRY.get(op_type, {})
    icon = meta.get("icon", "⚙️")
    desc = meta.get("description", op_type)
    return f"{icon} {desc}"


# ── Точечный повтор упавших целей ────────────────────────────────────────────
#
# Частичный провал массовой операции без этого механизма означает перезапуск
# ВСЕЙ операции: лишний расход лимитов аккаунтов и повторная обработка уже
# успешных целей (дубли постов, повторные вступления). Данные для точечного
# повтора уже есть — op_worker пишет per-target результат в operation_log.
#
# Ограничение честное и намеренное: механизм работает только для op_type,
# объявивших `retry_targets`. У остальных operation_log.target — это либо
# исполнитель («acc#123»), либо человекочитаемая метка, из которой цель не
# восстановить. Угадывать нельзя: повтор ушёл бы не по тем целям и отчитался
# бы об успехе.


def timeout_for(op_type: str, default: int) -> int:
    """Потолок одного прогона операции в секундах.

    Зачем вообще потолок: исполнитель, зависший на ответе Telegram, держал слот
    параллельности и арендованные аккаунты БЕСКОНЕЧНО. Сторож зависших его не
    трогает (операция числится активной в этом процессе), алерт о застрявших —
    тоже, так что снаружи это невидимо и лечится только рестартом.

    Мусор в реестре не должен снимать защиту: нечитаемое или неположительное
    значение трактуется как «потолка нет в реестре» и берётся общий.
    """
    meta = OP_REGISTRY.get(op_type) or {}
    try:
        value = int(meta.get("timeout_sec") or 0)
    except (TypeError, ValueError):
        return default
    return value if value > 0 else default


# Насколько глубоко идём по цепочке повторов в каждую сторону, и сколько
# операций одной семьи читаем максимум. Пределы нужны на случай битых данных,
# чтобы обход не стал бесконечным.
RETRY_CHAIN_MAX = 10
RETRY_FAMILY_MAX = 50
# Пауза перед вторым чтением цепочки. Блип к БД лечится повтором, а стоит он
# здесь ничего: это один запрос на прогон, а не на цель. Близнец этого числа —
# op_worker._JOURNAL_READ_RETRY_DELAY_S, у двери журнала та же логика.
_CHAIN_READ_RETRY_DELAY_S = 0.5


class RetryChainUnreadable(RuntimeError):
    """Цепочку повторов не прочитали — состав семьи неизвестен.

    Бросается только в строгом режиме (`strict=True`), которым читают ключи
    идемпотентности: для них неполная семья означает «работы не было», то есть
    дубль реального действия. Остальным читателям цепочки (отказ в повторе по
    убранному журналу, список целей для точечного повтора) неполнота не
    опасна, и для них функция по-прежнему ничего не бросает.
    """


class RetryAncestorMissing(RetryChainUnreadable):
    """В строгом чтении отсутствует строка явно указанного предка."""


async def retry_family_ids(
    pool: asyncpg.Pool, op_id: int, *, strict: bool = False,
) -> list[int]:
    """Операции, чей журнал относится к этой работе: сама, её предки и их потомки.

    ЗАЧЕМ ПРЕДКИ. Ключи идемпотентности исполнителя читают operation_log по
    op_id, а кнопка «Повторить» ставит НОВУЮ операцию с новым id: журнал у неё
    пустой, и без ссылки на предка исполнитель прошёл бы весь список целей
    заново. Ссылка — `retry_of_op` в params.

    ЗАЧЕМ ПОТОМКИ. Исходная операция остаётся недоведённой НАВСЕГДА: её статус
    не меняется от того, что повтор доделал работу, и кнопка повтора на её
    экране никуда не девается. Второе нажатие ставило повтор, который видел
    только журнал предка и ничего не знал о работе ПЕРВОГО повтора — каналы,
    опубликованные первым, получали второй пост. По дереву семьи оба повтора
    видят работу друг друга.

    Порядок: сама операция, затем предки снизу вверх, затем потомки.

    ЧТЕНИЕ С ПОВТОРОМ И ДВА РЕЖИМА ОТКАЗА. Каждое чтение идёт с одним
    повтором: блип к БД лечится именно им, а стоит он здесь ничего — это один
    запрос на прогон, а не на цель.

    Что делать, если и повтор не прошёл, зависит от читателя:

      • `strict=False` (по умолчанию) — возвращаем часть, которую прочитали.
      • `strict=True` — `RetryChainUnreadable`. Так читают предварительный
        запрет повтора и КЛЮЧИ ИДЕМПОТЕНТНОСТИ (`op_worker.journal_op_ids`):
        сами двери давно
        fail-closed (`_journal_fetch` бросает, не прочитав журнал), но список
        id, по которому они читают, собирался здесь fail-open — и неполная
        семья давала дверям ПУСТОЙ журнал без всякой ошибки. Для повтора
        рассылки на 380 адресатов это второе сообщение 203 людям, которые уже
        получили первое; дверь при этом отработала честно, а ключ соврал.
    """
    family = [int(op_id)]
    seen = {int(op_id)}
    cur = int(op_id)
    declared_parent = False

    for _ in range(RETRY_CHAIN_MAX):
        row, err = None, None
        for _attempt in (1, 2):
            try:
                row = await pool.fetchrow(
                    "SELECT params->>'retry_of_op' AS src FROM operation_queue WHERE id=$1",
                    cur,
                )
                err = None
                break
            except Exception as e:
                err = e
                if _attempt == 1:
                    await asyncio.sleep(_CHAIN_READ_RETRY_DELAY_S)
        if err is not None:
            log.warning("operation_bus: цепочка повторов op=%s не прочитана (%s)", cur, err)
            if strict:
                raise RetryChainUnreadable(
                    f"цепочка повторов op={op_id} не прочитана") from err
            return family
        if not row:
            if strict and declared_parent:
                raise RetryAncestorMissing(f"строка предка повтора op={op_id} отсутствует")
            break
        try:
            source = row["src"]
            parent = int(source)
        except (KeyError, TypeError, ValueError, IndexError):
            break
        if parent in seen:
            break
        seen.add(parent)
        family.append(parent)
        cur = parent
        # The canonical positive INTEGER spelling matches the queue trigger.
        # Older, noncanonical links keep their existing traversal semantics.
        declared_parent = source == str(parent) and 0 < parent <= 2_147_483_647

    frontier = list(family)
    for _ in range(RETRY_CHAIN_MAX):
        if not frontier or len(family) >= RETRY_FAMILY_MAX:
            break
        rows, err = None, None
        for _attempt in (1, 2):
            try:
                rows = await pool.fetch(
                    "SELECT id FROM operation_queue "
                    " WHERE params->>'retry_of_op' = ANY($1::text[]) ORDER BY id",
                    [str(i) for i in frontier],
                )
                err = None
                break
            except Exception as e:
                err = e
                if _attempt == 1:
                    await asyncio.sleep(_CHAIN_READ_RETRY_DELAY_S)
        if err is not None:
            log.warning("operation_bus: повторы op=%s не прочитаны (%s)", op_id, err)
            if strict:
                raise RetryChainUnreadable(
                    f"повторы op={op_id} не прочитаны") from err
            break
        nxt: list[int] = []
        for r in (rows or []):
            try:
                child = int(r["id"])
            except (KeyError, TypeError, ValueError, IndexError):
                continue
            if child in seen:
                continue
            seen.add(child)
            family.append(child)
            nxt.append(child)
            if len(family) >= RETRY_FAMILY_MAX:
                break
        frontier = nxt

    return family


def retry_targets_meta(op_type: str) -> dict | None:
    """Описание точечного повтора для op_type. None — повтор не поддержан."""
    meta = (OP_REGISTRY.get(op_type) or {}).get("retry_targets")
    return meta if isinstance(meta, dict) and meta.get("param") else None


def supports_retry_failed(op_type: str) -> bool:
    return retry_targets_meta(op_type) is not None


def parse_log_target(raw: str, meta: dict):
    """`operation_log.target` → элемент списка целей. None — не разобрано.

    Строгий разбор: значение, не соответствующее объявленному формату, ОТБРАСЫВАЕТСЯ.
    Мусор в списке целей хуже, чем более короткий список: исполнитель либо
    молча ничего не сделает, либо ударит не по тому объекту.
    """
    val = (raw or "").strip()
    if not val:
        return None
    prefix = meta.get("prefix") or ""
    if prefix:
        if not val.startswith(prefix):
            return None
        val = val[len(prefix):]
    if meta.get("kind") == "int":
        neg = val.startswith("-")
        digits = val[1:] if neg else val
        if not digits.isdigit():
            return None
        return int(val)
    return val


async def collect_failed_targets(pool: asyncpg.Pool, op_id: int, op_type: str,
                                 outcomes: tuple[str, ...] | None = None) -> list:
    """Упавшие цели операции, в формате элементов params. Порядок сохраняется.

    Без `outcomes` берутся ТОЛЬКО status='error'. С `outcomes` (коды итога из
    services/outcome_codes, R3) — цели, чей итог входит в этот набор: так
    владелец пускает в повтор, например, только паузы Telegram и не трогает
    «не найден». Успешные цели в повтор не попадают ни в каком режиме.

    Что считать «уже сделанной» целью, зависит от того, КТО её отрабатывает.

    Операция вида «одна цель — одно действие» (публикация, SEO по сетке): цель,
    у которой есть хотя бы одна успешная запись, исключается. Один и тот же
    канал мог упасть на одном аккаунте и пройти на другом — повторять его
    значит сделать вторую публикацию.

    Операция вида «каждый аккаунт отрабатывает каждую цель» (bulk_join,
    bulk_leave — цикл accounts × targets): то же правило ТЕРЯЕТ РАБОТУ. Если из
    пяти аккаунтов в канал вступил один, а четверо упали, канал считался
    закрытым и в повтор не попадал — четыре аккаунта так и оставались снаружи,
    причём операция отчитывалась, что повторять нечего. Такие типы помечены
    per_account, и успех одного аккаунта у них цель не закрывает.
    """
    meta = retry_targets_meta(op_type)
    if not meta:
        return []
    # Журнал берём по ВСЕЙ семье повторов, а не по одному op_id: работу могла
    # сделать как исходная операция, так и любой из её повторов (см.
    # retry_family_ids). Иначе второе нажатие «Повторить» на исходной операции
    # отдавало бы цели, которые первый повтор уже закрыл.
    try:
        from services import outcome_codes as _outcomes
        rows = await pool.fetch(
            f"SELECT target, status, {_outcomes.sql_outcome()} AS outcome FROM operation_log "
            " WHERE op_id = ANY($1::bigint[]) AND target IS NOT NULL "
            + REAL_TARGET_SQL +
            " ORDER BY step_num, id",
            await retry_family_ids(pool, op_id),
        )
    except Exception:
        log.warning("operation_bus: чтение operation_log op=%s не удалось", op_id, exc_info=True)
        return []

    per_account = bool(meta.get("per_account"))

    succeeded: set = set()
    failed_ordered: list = []
    seen: set = set()
    for r in rows:
        parsed = parse_log_target(r["target"], meta)
        if parsed is None:
            continue
        key = str(parsed)
        if r["status"] == "ok":
            succeeded.add(key)
        elif key in seen:
            continue
        elif (r.get("outcome") in outcomes if outcomes else r["status"] == "error"):
            seen.add(key)
            failed_ordered.append((key, parsed))
    if per_account:
        # Успех одного аккаунта не закрывает цель для остальных: повторяем всё,
        # что где-то упало. Дубль здесь безобиден — аккаунт, который уже вступил
        # или вышел, получает no-op, а тот, что упал, доделывает работу.
        return [val for _key, val in failed_ordered]
    failed = [val for key, val in failed_ordered if key not in succeeded]
    if op_type != "bulk_post_chans" or not failed:
        return failed
    # Журнал старого пакета пишет Telegram ID, исполнитель читает PK каталога.
    # Переводим только цели исходной операции для того же владельца и аккаунта.
    bindings = await pool.fetch(
        """SELECT mc.id, mc.channel_id FROM operation_queue q
           JOIN managed_channels mc ON mc.owner_id=q.owner_id AND mc.acc_id::text=q.params->>'acc_id'
           WHERE q.id=$1 AND q.op_type='bulk_post_chans' AND mc.channel_id=ANY($2::bigint[])
             AND mc.id::text IN (
                 SELECT jsonb_array_elements_text(CASE WHEN jsonb_typeof(q.params->'channel_ids')='array'
                     THEN q.params->'channel_ids' ELSE '[]'::jsonb END))""",
        op_id, failed,
    )
    row_ids = {row["channel_id"]: row["id"] for row in bindings}
    return [row_ids[channel_id] for channel_id in failed if channel_id in row_ids]


def _param_targets(params: dict, meta: dict) -> list:
    """Список целей операции из params — то поле, которое читает исполнитель."""
    for name in (meta["param"], *(meta.get("alt_params") or ())):
        val = params.get(name)
        if isinstance(val, list) and val:
            return val
    return []


async def collect_untouched_targets(pool: asyncpg.Pool, op_id: int, op_type: str,
                                    params: dict) -> list:
    """Цели из params, по которым в журнале семьи повторов нет ни одного итога.

    Так выглядит остаток операции, которую остановили, отменили или оборвал
    перезапуск: до этих целей дело не дошло, и «повтор упавших» их не видит —
    упавшими они не были. Строка без итога (started, info) целью не считается
    отработанной.

    Только для типов с `untouched` в retry_targets: у них журнал пишет цель
    ровно в том виде, в каком она стоит в params. У остальных формат разный
    (Telegram ID против номера в каталоге), и сравнение объявило бы
    «нетронутыми» уже опубликованные каналы — повтор дал бы дубль постов.
    """
    meta = retry_targets_meta(op_type)
    if not meta or not meta.get("untouched"):
        return []
    from services import outcome_codes as _outcomes
    rows = await pool.fetch(
        "SELECT DISTINCT target FROM operation_log "
        " WHERE op_id = ANY($1::bigint[]) AND target IS NOT NULL "
        + REAL_TARGET_SQL +
        f" AND {_outcomes.sql_outcome()} IS NOT NULL",
        await retry_family_ids(pool, op_id),
    )
    touched = set()
    for r in rows:
        parsed = parse_log_target(r["target"], meta)
        if parsed is not None:
            touched.add(str(parsed))
    plain = {**meta, "prefix": ""}
    out: list = []
    seen: set = set()
    for item in _param_targets(params, meta):
        parsed = parse_log_target(str(item), plain)
        if parsed is None:
            continue
        key = str(parsed)
        if key in touched or key in seen:
            continue
        seen.add(key)
        out.append(item)
    return out


# Ключи params, которые делают операцию ПОВТОРЯЮЩЕЙСЯ: интервал круга, остаток
# кругов и счётчик неудач подряд. Повтор обязан их выбрасывать — см.
# params_for_retry.
RECURRENCE_KEYS: tuple[str, ...] = (
    "repeat_interval_min",
    "repeat_count",
    "_recurring_fail_streak",
)


def params_for_retry(src_op_id: int, params: dict | None) -> dict:
    """params для операции-повтора: ссылка на журнал предка, без клона расписания.

    Ссылка `retry_of_op` нужна, чтобы исполнитель увидел журнал уже сделанной
    работы — он лежит под СТАРЫМ id (op_worker.journal_op_ids). Без неё повтор
    начинает со свежим пустым журналом и честно проходит весь список целей
    заново: рассылка, вставшая на 203 адресатах из 380, присылает этим 203
    второе одинаковое сообщение.

    Расписание повтор НЕ наследует, и это вторая половина дела. Повтор копировал
    params целиком, вместе с `repeat_interval_min`, поэтому каждое нажатие
    «Повторить» на круге автопостинга заводило ВТОРУЮ цепочку с тем же
    интервалом: первая продолжала идти сама (неудачный круг её больше не
    обрывает — op_worker._reschedule_recurring), а повтор запускал параллельную.
    Каналы получали посты вдвое чаще, следующее нажатие — вчетверо, и остановить
    это можно было только вручную, отменяя операции по одной. Массовый повтор
    «перезапустить все недоведённые» берёт до 25 операций за раз, то есть один
    тап мог размножить расписание в 25 цепочек: для флота это прямой путь в бан,
    ровно та частота публикаций, от которой оберегает весь пейсинг продукта.

    Смысл кнопки — «сделай эту работу ещё раз», а не «заведи новое расписание».
    Живое расписание в повторе не нуждается: неудачный круг его не обрывает.
    Отменённое расписание не воскрешаем намеренно — отмена означает «стоп», и
    возвращать его должен владелец там, где он его заводил.

    Счётчик неудач подряд тоже не наследуется: он описывает историю ТОЙ цепочки,
    а не этой работы, и с ним повтор мог упереться в потолок серии с первого
    круга.

    Исходный словарь не меняется: вызывающий обычно держит его, чтобы ответить
    владельцу.
    """
    out = dict(params or {})
    out["retry_of_op"] = int(src_op_id)
    for key in RECURRENCE_KEYS:
        out.pop(key, None)
    return out


def drops_recurrence(params: dict | None) -> bool:
    """Было ли у операции собственное расписание — то есть повтор его отбросит.

    Нужно, чтобы сказать владельцу правду: он нажал «Повторить» на круге
    автопостинга и получит ОДИН запуск, а не новое расписание. Нечитаемое
    значение интервала расписанием не считается.
    """
    try:
        return int((params or {}).get("repeat_interval_min") or 0) > 0
    except (TypeError, ValueError):
        return False


def _retry_subset(original, failed, match_key: str) -> list:
    """Отобрать из исходного списка целей-ОБЪЕКТОВ те, что упали.

    Повтор массовой правки каналов обязан сохранить пару «канал + аккаунт»:
    канал правит конкретный аккаунт (он в нём админ), и список из одних
    channel_id исполнитель отбил бы как неверный формат. Порядок исходного
    списка сохраняется — он и есть порядок работы.
    """
    if not isinstance(original, list):
        return []
    want = {str(t) for t in failed}
    out = []
    for item in original:
        if not isinstance(item, dict):
            continue
        if str(item.get(match_key)) in want:
            out.append(item)
    return out


@contextlib.asynccontextmanager
async def _retry_submit_lock(pool, owner_id: int, src_op_id: int):
    """Два нажатия «Повторить» подряд не должны поставить два одинаковых повтора.

    Проверка «такой повтор уже идёт» и постановка идут под одной сессионной
    advisory-блокировкой на (владелец, исходная операция). У заглушки пула в
    тестах соединений нет — тогда без блокировки.
    """
    if not hasattr(pool, "acquire"):
        yield
        return
    key = f"retry-failed|{owner_id}|{src_op_id}"
    async with pool.acquire() as conn:
        await conn.execute("SELECT pg_advisory_lock(hashtextextended($1, 0))", key)
        try:
            yield
        finally:
            await conn.execute("SELECT pg_advisory_unlock(hashtextextended($1, 0))", key)


async def _live_retry_duplicate(
    pool, owner_id: int, op_type: str, src_op_id: int, outcomes: tuple[str, ...],
) -> dict | None:
    """Ответ «тот же повтор уже стоит», если он есть, иначе None.

    Тот же — повтор этой исходной операции с тем же набором кодов итога,
    ещё не завершённый. Ошибка чтения — None: проверку дальше держат
    retry_blocker и окно двойного тапа в submit.
    """
    try:
        existing = await pool.fetchrow(
            "SELECT id, total_items FROM operation_queue WHERE owner_id=$1 AND op_type=$2 "
            " AND params->>'retry_of_op' = $3 AND status = ANY($4::text[]) "
            " AND COALESCE(params->'retry_outcomes', '[]'::jsonb) = $5::jsonb "
            " ORDER BY id DESC LIMIT 1",
            owner_id, op_type, str(src_op_id), sorted(op_status.IN_FLIGHT),
            json.dumps(list(outcomes)))
    except Exception as exc:
        log.warning("operation_bus: не прочитан идущий повтор op=%s: %s", src_op_id, exc)
        return None
    if not existing or not existing.get("id"):
        return None
    return {"ok": True, "op_id": existing["id"], "count": int(existing.get("total_items") or 0),
            "reason": "", "duplicate": True, "outcomes": list(outcomes)}


async def submit_retry_failed(
    pool: asyncpg.Pool, owner_id: int, src_op_id: int,
    outcomes: tuple[str, ...] | None = None, *, reuse_live: bool = False,
) -> dict:
    """Поставить операцию-повтор только по упавшим целям исходной.

    `outcomes` — коды итога (services/outcome_codes), цели с которыми идут в
    повтор; без них — все цели с ошибкой, как раньше. С `reuse_live` (кнопка
    мини-аппа) повторное нажатие, пока такой же повтор ещё не завершён,
    возвращает его же с "duplicate": True; без него — отказ 409, как раньше
    (бот и «повторить все» показывают «повтор уже идёт»).

    Возвращает {"ok": bool, "op_id": int|None, "count": int, "reason": str}.
    Причина отказа возвращается текстом, а не скрывается: «повторять нечего» и
    «повтор не поддержан для этого типа» — разные ответы для пользователя.
    """
    row = await pool.fetchrow(
        f"SELECT owner_id, op_type, params, status, {op_status.sql_error_reason()} AS error_msg, "
        "       (result IS NOT NULL AND result <> 'null'::jsonb) AS stop_confirmed, "
        "       (dead_letter_receipt_due_at IS NOT NULL AND result IS NULL) AS receipt_pending, "
        "       (result->>'project_publish_scope_refused' IS NOT NULL "
        "        OR result->>'recurring_stop_reason' IS NOT NULL) AS review_required "
        "FROM operation_queue WHERE id=$1", src_op_id
    )
    if not row or row["owner_id"] != owner_id:
        return {"ok": False, "op_id": None, "count": 0, "reason": "Операция не найдена"}

    op_type = row["op_type"]
    meta = retry_targets_meta(op_type)
    if not meta:
        return {
            "ok": False, "op_id": None, "count": 0,
            "reason": "Для этого типа операции точечный повтор не поддержан",
        }

    outcomes = tuple(outcomes or ())
    if "ok" in outcomes:
        return {"ok": False, "op_id": None, "count": 0,
                "reason": "Успешные цели не повторяются"}

    try:
        params = row["params"] if isinstance(row["params"], dict) else json.loads(row["params"] or "{}")
    except (TypeError, ValueError):
        params = {}

    # Замок на (владелец, исходная операция): два одновременных нажатия
    # проходят проверку ниже по очереди, и второе видит повтор первого.
    async with _retry_submit_lock(pool, owner_id, src_op_id):
        blocked = await retry_blocker(pool, src_op_id, row)
        if blocked:
            # Повторное нажатие той же кнопки, пока такой же повтор ещё в
            # очереди или идёт, — не ошибка: отвечаем тем же op_id. Иной
            # идущий повтор семьи — по-прежнему отказ 409 (две операции по
            # одним целям параллельно).
            if reuse_live and blocked.get("live_op_id"):
                same = await _live_retry_duplicate(pool, owner_id, op_type, src_op_id, outcomes)
                if same and same["op_id"] == blocked["live_op_id"]:
                    return same
            return {"ok": False, "op_id": None, "count": 0, "code": 409, **blocked}

        from services.outcome_codes import UNTOUCHED
        logged = tuple(c for c in outcomes if c != UNTOUCHED)
        failed = (await collect_failed_targets(pool, src_op_id, op_type, logged or None)
                  if logged or not outcomes else [])
        if UNTOUCHED in outcomes:
            if not meta.get("untouched"):
                return {"ok": False, "op_id": None, "count": 0, "reason": (
                    "Для этого типа операции повтор целей без итога пока не поддержан")}
            have = {str(t) for t in failed}
            failed = failed + [t for t in await collect_untouched_targets(
                pool, src_op_id, op_type, params) if str(t) not in have]
        if not failed:
            return {"ok": False, "op_id": None, "count": 0, "reason": (
                "Целей с выбранными итогами не осталось" if outcomes
                else "Неудавшихся целей не осталось")}

        # Поле целей заменяется, остальные параметры (текст, задержки, аккаунты)
        # переносятся как есть — повтор обязан повторять ту же операцию.
        new_params = params_for_retry(src_op_id, params)
        if meta.get("match_key"):
            failed = _retry_subset(params.get(meta["param"]), failed, meta["match_key"])
            if not failed:
                # Журнал назвал упавшие цели, но в параметрах операции их уже нет
                # (список целей перезаписан повтором целиком). Честный отказ лучше
                # повтора по пустому списку, который отчитался бы об успехе.
                return {"ok": False, "op_id": None, "count": 0,
                        "reason": "Упавшие цели не найдены в параметрах операции"}
        new_params[meta["param"]] = failed
        if outcomes:
            new_params["retry_outcomes"] = list(outcomes)
        else:
            new_params.pop("retry_outcomes", None)
        for alt in meta.get("alt_params") or ():
            # Исполнитель может читать альтернативное имя поля первым: если оставить
            # старое значение, повтор пойдёт по ПОЛНОМУ списку целей.
            new_params.pop(alt, None)

        try:
            op_id = await submit(pool, owner_id, op_type, new_params, total_items=len(failed))
        except PlanRequiredError:
            raise
        except (ProjectPublishReviewRequired, DeadLetterReceiptPending) as exc:
            return {"ok": False, "op_id": None, "count": 0, "code": 409, "reason": str(exc)}
        except DeadLetterSourceBusy as exc:
            return {"ok": False, "op_id": None, "count": 0, "code": 503, "reason": str(exc)}
        except Exception as exc:
            log.error("operation_bus: повтор op=%s не поставлен: %s", src_op_id, exc)
            return {"ok": False, "op_id": None, "count": len(failed), "reason": "Не удалось поставить операцию"}

        log.info(
            "operation_bus: retry_failed src=%s → op=%s targets=%d type=%s",
            src_op_id, op_id, len(failed), op_type,
        )
        return {"ok": True, "op_id": op_id, "count": len(failed), "reason": "",
                "outcomes": list(outcomes)}


async def closed_targets_count(pool: asyncpg.Pool, op_id: int) -> int:
    """Сколько РАЗНЫХ целей уже закрыто успехом по всей семье повторов.

    Нужно, чтобы повтор целиком получил ЧЕСТНЫЙ размер работы. Без этого он
    наследовал `total_items` предка: операция на 380 целей, где 203 уже сделаны,
    получала повтор с потолком 380, закрывала оставшиеся 177 — и по недобору
    прогресса (177 из 380) объявлялась «частично выполненной», хотя сделала всё.
    Дальше её снова предлагали повторить: круг из ложных «недоведено».

    Цели, закрытые ОШИБКОЙ, незакрытыми и считаются: их повтор как раз и должен
    попробовать снова.

    0 — журнала нет (этот тип операции его не пишет) или чтение не удалось;
    вызывающий тогда остаётся при размере предка, как было раньше.
    """
    try:
        ids = await retry_family_ids(pool, op_id)
        row = await pool.fetchrow(
            "SELECT count(DISTINCT target) AS n FROM operation_log "
            " WHERE op_id = ANY($1::bigint[]) AND target IS NOT NULL "
            + REAL_TARGET_SQL +
            "   AND status = 'ok'",
            [int(i) for i in ids] or [int(op_id)])
        return int(row["n"] or 0) if row else 0
    except Exception as exc:
        log.debug("closed_targets_count op=%s: %s", op_id, exc)
        return 0


async def _retry_total_items(pool: asyncpg.Pool, op_id: int, src_total) -> int:
    """Размер повтора: сколько целей предка ещё не закрыто успехом."""
    try:
        total = int(src_total or 0)
    except (TypeError, ValueError):
        total = 0
    if total <= 0:
        return total
    done = await closed_targets_count(pool, op_id)
    return max(0, total - done) if done else total


async def has_pending_dead_letter_receipt(pool, owner_id: int, hours: int) -> bool:
    """Есть ли у владельца сорвавшаяся операция, чей разбор ещё не пришёл.

    Фейлится ЗАКРЫТО (False) намеренно: это подсказка к ответу «повторять
    нечего», а не замок перед необратимым действием. Блип базы здесь ронял весь
    `resubmit_unfinished` уже ПОСЛЕ того, как повторять было нечего, — и
    владелец получал «не удалось повторить» там, где верный ответ «нечего
    повторять». Наоборот — объявить разбор ожидающимся на сбое — хуже: это
    запрещает повтор, которого никто не запрещал.
    """
    try:
        return bool(await pool.fetchval(
            """SELECT EXISTS (
                SELECT 1 FROM operation_queue WHERE owner_id=$1 AND status='failed'
                  AND dead_letter_receipt_due_at IS NOT NULL AND result IS NULL
                  AND created_at > now() - ($2 * INTERVAL '1 hour')
            )""", owner_id, hours,
        ))
    except Exception as exc:
        log.warning("has_pending_dead_letter_receipt owner=%s: %s", owner_id, exc)
        return False


async def has_restore_review_hold(pool, owner_id: int, hours: int) -> bool:
    """Объяснить уже стоящий замок, не делая восстановленное пригодным.

    Фейлится ЗАКРЫТО (False) ровно по той же причине, что соседняя подсказка
    `has_pending_dead_letter_receipt`: её спрашивают, когда повторять УЖЕ
    нечего, и блип базы здесь ронял весь `resubmit_unfinished` — владелец
    получал «не удалось повторить» там, где верный ответ «нечего повторять».
    Наоборот (объявить замок на сбое) хуже: это запрещает повтор, которого
    никто не запрещал.
    """
    try:
        return bool(await pool.fetchval(
            """SELECT EXISTS (
                SELECT 1 FROM operation_queue WHERE owner_id=$1 AND status='failed'
                  AND created_at > now() - ($2 * INTERVAL '1 hour')
                  AND starts_with(COALESCE(error_msg, ''), $3::text)
            )""", owner_id, hours, op_status.RESTORE_REVIEW_MESSAGE,
        ))
    except Exception as exc:
        log.warning("has_restore_review_hold owner=%s: %s", owner_id, exc)
        return False


async def resubmit_unfinished(
    pool: asyncpg.Pool, owner_id: int, hours: int = 24, limit: int = 100
) -> dict:
    """Перепоставить недоведённые операции владельца за последние `hours` часов.

    Единственная дверь для «повторить упавшие» на ВСЕХ поверхностях. Бот делал
    это сырым UPDATE: `status='pending', retry_count=0, done_items=0` прямо по
    `operation_queue`. Такой сброс — это постановка операции в работу (поллер
    тут же её забирает), но мимо гейта тарифа, предохранителя Ban Weather и
    дедупа двойного тапа; храповик сырых INSERT'ов его не ловил, потому что
    INSERT'а там нет. Вторая кнопка делала это сразу по ВСЕМ упавшим операциям
    владельца без потолка — включая `mass_invite`, самую баноопасную операцию
    продукта. Заодно `done_items=0` стирал память о сделанном: журнал целей
    оставался, и операция навсегда показывала «обработано меньше, чем сделано».

    Повтор безопасен: дедуп инвайта живёт по (owner_id, group_key), а не по
    номеру операции, поэтому уже приглашённые второй раз не получат инвайт.
    `mass_publish` пропускаем — его безопасный повтор только по упавшим каналам
    делается точечно, иначе успешные каналы получили бы дубль поста.

    Возвращает {"ok": True, "retried": int, "skipped": int}.
    """
    from services import op_status as _ost

    rows = await pool.fetch(
        f"""SELECT id, op_type, params, label, total_items FROM operation_queue
           WHERE owner_id=$1 AND status IN {_ost.sql_unfinished_list()}
             AND NOT (op_type='community_publish' AND
               result->'community_publication_unconfirmed' IS NOT DISTINCT FROM 'true'::jsonb)
             AND created_at > NOW() - ($2 * INTERVAL '1 hour')
             AND (dead_letter_receipt_due_at IS NULL OR result IS NOT NULL)
             AND NOT starts_with(COALESCE(error_msg, ''), $3::text)
             -- Операции с убранным журналом целей не предлагаем вообще:
             -- повтор по ним сделал бы всю работу заново (см. resubmit_one).
             -- Окно здесь в часах, так что в норме таких тут и не бывает;
             -- условие стоит затем, что окно задаёт вызывающий.
             AND COALESCE(journal_pruned, FALSE) = FALSE
             -- Только ПОСЛЕДНЕЕ звено цепочки повторов. Операция, у которой
             -- уже есть повтор, эту работу передала: повтор либо ещё идёт,
             -- либо сам лежит в этом же списке. Раньше перепоставлялись оба
             -- звена (упавшая и её упавший повтор) — две операции шли
             -- ПАРАЛЛЕЛЬНО по одним и тем же нетронутым целям, то есть
             -- одним людям уходило по два приглашения или сообщения.
             AND NOT EXISTS (
                 SELECT 1 FROM operation_queue c
                  WHERE c.owner_id = $1
                    AND c.params->>'retry_of_op' = operation_queue.id::text)
           ORDER BY created_at DESC LIMIT {int(limit)}""",
        owner_id, hours, _ost.RESTORE_REVIEW_MESSAGE)
    retried, skipped, dropped, plan_blocked = 0, 0, 0, 0
    pending = busy = False
    for r in (rows or []):
        if r["op_type"] == "mass_publish":
            skipped += 1
            continue
        params = r["params"]
        if isinstance(params, str):
            try:
                params = json.loads(params or "{}")
            except (TypeError, ValueError):
                params = {}
        if not isinstance(params, dict):
            params = {}
        # params ТОЛЬКО через params_for_retry: он добавляет ссылку на журнал
        # предка (иначе повтор пройдёт весь список заново и пришлёт уже
        # обработанным целям второе такое же сообщение) и выбрасывает расписание
        # (иначе один тап по «повторить» заводит ВТОРУЮ цепочку автопостинга с
        # тем же интервалом — каналы получают посты вдвое чаще, а для флота это
        # прямой путь в бан).
        had_schedule = drops_recurrence(params)
        try:
            _left = await _retry_total_items(pool, int(r["id"]), r["total_items"])
            await submit(pool, owner_id, r["op_type"],
                         params_for_retry(int(r["id"]), params),
                         total_items=_left, label=r["label"])
            retried += 1
            if had_schedule:
                dropped += 1
        except DeadLetterReceiptPending:
            pending = True
        except DeadLetterSourceBusy:
            busy = True
        except PlanRequiredError:
            # Отдельно от skipped: «нечего повторять» и «тариф не пускает» — это
            # разные ответы. Поверхность, которая их смешивала, говорила «нет
            # неудачных операций» владельцу, у которого они есть.
            plan_blocked += 1
            skipped += 1
        except Exception as exc:
            log.debug("resubmit_unfinished op_type=%s: %s", r["op_type"], exc)
    if not retried and not pending and not busy:
        pending = await has_pending_dead_letter_receipt(pool, owner_id, hours)
    restore_hold = False
    if not retried and not plan_blocked and not pending and not busy:
        restore_hold = await has_restore_review_hold(pool, owner_id, hours)
    return {"ok": True, "retried": retried, "skipped": skipped,
            "recurrence_dropped": dropped, "plan_blocked": plan_blocked,
            "receipt_pending": pending, "receipt_source_busy": busy,
            "restore_review_required": restore_hold}


def retry_stop_blocker(operation) -> str | None:
    """A cancel request is not proof that the previous attempt stopped."""
    evidence = dict(operation)
    if op_status.needs_restore_review(evidence.get("error_msg")):
        return op_status.RESTORE_REVIEW_MESSAGE
    if evidence.get("status") == "failed" and evidence.get("receipt_pending") is True:
        return DEAD_LETTER_RECEIPT_PENDING_MESSAGE
    if evidence.get("status") == "cancelled" and evidence.get("stop_confirmed") is not True:
        return "Остановка ещё не подтверждена. Дождитесь результата перед повтором."
    return None


async def retry_blocker(pool: asyncpg.Pool, op_id: int, operation) -> dict | None:
    """Почему эту операцию сейчас НЕЛЬЗЯ повторять, или None.

    Общая проверка всех поверхностей повтора одной операции (бот — через
    `resubmit_one`, мини-апп — `mini_app_operations.retry_operation`). Пока она
    жила только в `resubmit_one`, мини-апп повторял операцию с убранным
    журналом целиком заново. Возвращает {"reason": str, ...}.
    """
    evidence = dict(operation)
    stop = retry_stop_blocker(evidence)
    if stop:
        return {"reason": stop}
    status = evidence.get("status")
    if not isinstance(status, str) or status not in op_status.TERMINAL:
        # A failed journal row may be superseded while the source is still
        # working. Do not inspect targets or admit any direct retry until
        # the source has a recognized final outcome.
        return {"reason": (
            "Исходная операция ещё не завершена или её итог не подтверждён. "
            "Дождитесь результата перед повтором."
        )}
    if evidence.get("op_type") == "community_publish" and evidence.get("publication_hold") is True:
        return {"reason": COMMUNITY_PUBLICATION_REVIEW_MESSAGE}
    if evidence.get("review_required"):
        return {"reason": PROJECT_PUBLISH_REVIEW_MESSAGE}
    if operation["op_type"] == "deploy_network":
        params = operation["params"]
        if isinstance(params, str):
            params = json.loads(params)
        if isinstance(params, dict) and "topology_digest" in params:
            return {"reason": "Сверьте результат и заново откройте план развёртывания проекта"}

    # Журнал целей убран уборкой — повторять НЕЛЬЗЯ. Идемпотентность
    # исполнителя стоит на `operation_log`: пустой журнал означает «ничего не
    # сделано», и повтор прошёл бы ВСЕ цели заново — те же приглашения тем же
    # людям (риск бана), второй пост в канал, второе сообщение человеку.
    # Отметку ставит уборка (db_maintenance._prune_operation_log) и только у
    # завершённых операций старше срока хранения. Проверяем всю семью повторов:
    # у свежего повтора журнал свой, но идемпотентность он берёт из журнала
    # ПРЕДКА — если убран он, молчаливый дубль даёт ровно тот же результат.
    # То же решение, что у рассылок: `broadcasts.delivery_log_pruned` плюс
    # отказ в «отправить недоставленным».
    try:
        family = await retry_family_ids(pool, op_id, strict=True)
    except RetryAncestorMissing:
        return {"reason": (
            "Часть истории повтора отсутствует. Новая операция не создана. Сверьте исходный результат."
        )}
    except RetryChainUnreadable:
        return {"reason": (
            "Не удалось проверить историю повторов. Новая операция не создана; "
            "попробуйте позже.")}
    try:
        _pruned = await pool.fetchval(
            "SELECT COUNT(*) FROM operation_queue "
            " WHERE id = ANY($1::bigint[]) AND journal_pruned",
            family)
    except Exception:
        # Непрочитанный журнал не равен доступному: повтор вслепую может
        # заново выполнить уже сделанную работу.
        log.warning("resubmit_one: не прочитана отметка journal_pruned op=%s", op_id)
        return {"reason": (
            "Не удалось проверить сохранность журнала операции. "
            "Новая операция не создана; попробуйте позже.")}
    if int(_pruned or 0):
        return {
            "reason": (
                "Журнал целей этой операции уже убран (ей больше месяца), "
                "поэтому повтор сделал бы всю работу заново — те же "
                "приглашения, посты и сообщения второй раз. Поставьте новую "
                "операцию с нужными целями."),
        }

    from services import op_status as _ost_live

    # Повтор этой же работы уже стоит в очереди или идёт. Второй повтор
    # пошёл бы ПАРАЛЛЕЛЬНО первому по тем же нетронутым целям: журнал семьи
    # каждый из них читает до действия, и пока первый не записал цель, второй
    # её тоже берёт — двойное приглашение, второе сообщение тому же человеку.
    # Типичный путь — повторное нажатие «Повторить» на исходной операции:
    # её статус от повтора не меняется, и кнопка остаётся на месте.
    try:
        _live = await pool.fetchval(
            "SELECT id FROM operation_queue "
            " WHERE id = ANY($1::bigint[]) AND id <> $2 "
            "   AND status = ANY($3::text[]) "
            " ORDER BY id DESC LIMIT 1",
            family, op_id, sorted(_ost_live.IN_FLIGHT))
    except Exception:
        log.warning("resubmit_one: не прочитаны живые повторы op=%s", op_id)
        return {"reason": (
            "Не удалось проверить, запущен ли уже повтор. "
            "Новая операция не создана; попробуйте позже.")}
    if _live:
        return {"live_op_id": int(_live),
                "reason": (f"Повтор этой операции уже идёт (операция #{int(_live)}). "
                           "Дождитесь его итога — второй повтор прошёл бы те же "
                           "цели параллельно.")}
    return None


async def resubmit_one(pool: asyncpg.Pool, owner_id: int, op_id: int) -> dict:
    """Повторить одну недоведённую операцию — единственная дверь для всех поверхностей.

    До этого повтор одной операции был написан ТРИ раза: в мини-аппе (самый
    полный вариант), в двух бот-хендлерах (сырой сброс строки очереди) и здесь.
    Каждая знала не всё: бот не умел повторять публикацию по упавшим каналам, не
    снимал метку расписания «↻» и считал повторяемой только `failed`, хотя
    «упавшая» для человека — это недоведённая работа, в том числе `done` с
    недобором и `cancelled`.

    Порядок решений:
      1. можно ли повторять вообще — `operation_retry.can_retry` (он же объясняет
         отказ словами, которые видит владелец);
      2. публикация — ТОЛЬКО упавшие каналы, иначе успешные получат дубль поста;
      3. тип с точечным повтором — только упавшие цели;
      4. остальное — операция целиком, размером в ОСТАТОК работы.

    Возвращает {"ok", "op_id", "count", "kind", "reason", "code",
    "dropped_recurrence", "note"}. `kind` — что именно повторяется: "channels"
    (упавшие каналы публикации), "targets" (упавшие цели) или "whole" (операция
    целиком); поверхность по нему подписывает цифру. `code` — чтобы поверхность отдала честный ответ: 404 нет операции,
    409 повторять нечего, 400 нечего повторять у публикации или тип убран из
    реестра.

    PlanRequiredError и ImmunityBlockedError НЕ перехватываются: отказ по тарифу
    и предохранитель Ban Weather обязаны дойти до поверхности как есть (403), а
    не превратиться в «не удалось повторить».
    """
    from services import operation_retry as _oretry

    row = await pool.fetchrow(
        f"SELECT owner_id, op_type, params, label, status, total_items, done_items, "
        f"{op_status.sql_error_reason()} AS error_msg, "
        "       (result IS NOT NULL AND result <> 'null'::jsonb) AS stop_confirmed, "
        "       (dead_letter_receipt_due_at IS NOT NULL AND result IS NULL) AS receipt_pending, "
        "       (result->>'project_publish_scope_refused' IS NOT NULL "
        "        OR result->>'recurring_stop_reason' IS NOT NULL) AS review_required, "
        "       (result->'community_publication_unconfirmed'='true'::jsonb) AS publication_hold, "
        "       (SELECT COUNT(*) FROM operation_log ol "
        "          WHERE ol.op_id = operation_queue.id AND ol.status='error'"
        + REAL_TARGET_SQL + ") AS err_cnt "
        "  FROM operation_queue WHERE id=$1", op_id)
    if not row or int(row["owner_id"]) != int(owner_id):
        return {"ok": False, "op_id": None, "count": 0, "code": 404,
                "reason": "Операция не найдена"}

    # Через dict и .get: не доехала колонка — решение всё равно принимается, а
    # не падает KeyError на нажатии кнопки. can_retry трактует пустые счётчики
    # как «не подтверждено выполненной», то есть в пользу владельца.
    info = dict(row)
    _can, _why = _oretry.can_retry(
        info.get("status"), info.get("done_items"),
        info.get("total_items"), info.get("err_cnt"))
    if not _can:
        return {"ok": False, "op_id": None, "count": 0, "code": 409,
                "reason": f"Повтор невозможен: {_why}"}

    _blocked = await retry_blocker(pool, op_id, info)
    if _blocked:
        return {"ok": False, "op_id": None, "count": 0, "code": 409, **_blocked}

    params = info.get("params")
    if isinstance(params, str):
        try:
            params = json.loads(params or "{}")
        except (TypeError, ValueError):
            params = {}
    if not isinstance(params, dict):
        params = {}

    _dropped = drops_recurrence(params)
    # Метку «↻» ставит планировщик кругов; у разового повтора расписания нет, и
    # метка врала бы владельцу прямо в очереди.
    _label = info.get("label")
    if _dropped and isinstance(_label, str) and _label.endswith(" ↻"):
        _label = _label[:-2].rstrip()
    _note = ("Повтор запущен один раз — расписание исходной операции не "
             "копируется.") if _dropped else ""

    async def _submit(op_type, new_params, total_items, label):
        """Поставить повтор, переведя исчезнувший тип операции в понятный отказ."""
        try:
            return await submit(pool, owner_id, op_type, new_params,
                                total_items=total_items, label=label), None
        except (ProjectPublishReviewRequired, DeadLetterReceiptPending) as exc:
            return None, {"code": 409, "reason": str(exc)}
        except DeadLetterSourceBusy as exc:
            return None, {"code": 503, "reason": str(exc)}
        except ValueError:
            # Тип переименован или убран из реестра. Копирование строки очереди
            # раньше воскрешало такую операцию, и она навсегда зависала
            # 'pending': воркер её не знает.
            return None, {"code": 400, "reason": (
                f"Тип операции «{op_type}» больше не поддерживается — повтор невозможен")}

    # Публикация: только упавшие каналы. Список собирает collect_failed_targets —
    # он исключает цели, закрывшиеся успехом позже (канал упал на первой попытке
    # и опубликовался на второй), и строго разбирает формат target.
    _op_type = info.get("op_type") or ""
    if _op_type in ("mass_publish", "quick_post"):
        failed_ids = [int(x) for x in await collect_failed_targets(
            pool, op_id, _op_type)]
        if not failed_ids:
            return {"ok": False, "op_id": None, "count": 0, "code": 400,
                    "reason": "Нет неудавшихся каналов для повтора"}
        base = params_for_retry(op_id, params)
        base["channel_ids"] = failed_ids
        new_id, err = await _submit(
            _op_type, base, len(failed_ids),
            f"Повтор неудавшихся ({len(failed_ids)})")
        if err:
            return {"ok": False, "op_id": None, "count": 0, **err}
        return {"ok": True, "op_id": new_id, "count": len(failed_ids),
                "kind": "channels", "reason": "",
                "dropped_recurrence": _dropped, "note": _note}

    # Точечный повтор — только если упавшие цели ЕСТЬ. Их отсутствие не значит
    # «повторять нечего»: недоведённая операция могла остановиться до того, как
    # дошла до остальных целей (кончились аккаунты, флуд, лимит) — тогда у неё
    # ноль упавших и сотня нетронутых, и продолжить её нужно целиком. Повтор
    # целиком безопасен: уже взятые цели исполнитель пропустит по журналу предка.
    if retry_targets_meta(_op_type):
        res = await submit_retry_failed(pool, owner_id, op_id)
        if res.get("ok"):
            res.setdefault("dropped_recurrence", _dropped)
            res.setdefault("note", _note)
            res.setdefault("kind", "targets")
            return res
        if res.get("code") in (409, 503):
            return res

    # Размер повтора — остаток, а не потолок предка: иначе повтор, доделавший
    # всё, объявлялся бы «частично выполненным» по недобору прогресса.
    total = await _retry_total_items(pool, op_id, info.get("total_items"))
    try:
        _src_total = int(info.get("total_items") or 0)
    except (TypeError, ValueError):
        _src_total = 0
    if _src_total > 0 and total == 0:
        return {"ok": False, "op_id": None, "count": 0, "code": 409,
                "reason": "Повторять нечего: все цели уже закрыты"}
    new_id, err = await _submit(
        _op_type, params_for_retry(op_id, params), total, _label)
    if err:
        return {"ok": False, "op_id": None, "count": 0, **err}
    return {"ok": True, "op_id": new_id, "count": total, "kind": "whole",
            "reason": "", "dropped_recurrence": _dropped, "note": _note}


# ── Признак жизни исполнителя операций ───────────────────────────────────────
#
# ЧТО ЛОМАЛОСЬ. Остановку исполнителя операций не замечал НИКТО. Поллер живёт в
# `op_worker.run`, и присмотр за ним (`service_supervisor.supervise`) при падении
# пишет строку в лог и через 30 секунд пробует снова — вечно. Если падение
# повторяемое (сорванная миграция, недоступная колонка, исчерпанный пул), продукт
# оказывается в таком состоянии: процесс жив, бот отвечает, мини-апп открывается,
# хартбит процесса (`process_heartbeats`) исправно обновляется отдельным
# сервисом — а очередь не разбирается вообще. Для владельца это выглядит так:
# каждая запущенная операция навсегда остаётся «ожидает», без причины и без
# срока. Ровно то, про что код флуд-паузы прямо пишет, что молчание обходится
# дороже сообщения: владелец начинает отменять, перезапускать и ставить новые
# операции — то есть наращивать очередь, которую некому разобрать.
#
# Своего сторожа у воркера для этого случая нет по определению: `_watchdog_alerts`
# живёт внутри того же цикла и умирает вместе с ним. Проверено на 29.09.2026:
# ни один сервис вне `op_worker` не смотрел, разбирается ли очередь
# (`account_monitor`, `infra_advisor`, `anomaly_detector`, `fleet_doctor` считают
# только количества и возраст строк, а не факт исполнения).
#
# ПОЧЕМУ ХАРТБИТ, А НЕ ВЫВОД ПО ОЧЕРЕДИ. Соблазн определить остановку по самим
# данным («есть готовые pending, но ни одна не в running») не работает: очередь
# честно стоит и при полном потолке параллельности, и при достигнутом лимите на
# владельца, и при открытом предохранителе, а осиротевшие строки в 'running'
# после падения процесса наоборот маскируют остановку навсегда. Отличить это от
# мёртвого исполнителя по одной таблице нельзя, поэтому поллер сам отмечается:
# отметка есть и свежая — исполнитель работает, какой бы длинной ни была очередь.
#
# Отметка живёт в platform_settings (key-value), а не в новой таблице: рост схемы
# и без того помечен техдолгом, а признак ровно один и глобальный. Возраст
# считается по `updated_at` на стороне БД — часы процесса в расчёт не входят.

POLLER_MARK_KEY = "op_worker_poll_at"

# Сколько молчания поллера считать остановкой. Цикл воркера — 10 секунд, отметка
# обновляется раз в ~30 секунд, значит пять минут это десять пропущенных отметок:
# столько подряд не теряется ни на паузе GC, ни на медленном запросе.
POLLER_SILENCE_S = 5 * 60


async def mark_poller_alive(pool, worker_id: str = "") -> None:
    """Отметить, что цикл исполнителя операций только что прошёл круг.

    Никогда не бросает: признак жизни не имеет права уронить сам цикл, который
    он описывает. Значение — id процесса, чтобы по отметке было видно, КТО её
    поставил (при разносе ролей web/worker поллер только один).
    """
    try:
        await pool.execute(
            """INSERT INTO platform_settings (key, value, updated_at)
                    VALUES ($1, $2, now())
               ON CONFLICT (key) DO UPDATE SET value = $2, updated_at = now()""",
            POLLER_MARK_KEY,
            str(worker_id or "")[:200],
        )
    except Exception as exc:
        log.debug("operation_bus: отметка жизни поллера не записана: %s", exc)


async def queue_frozen(pool, silence_s: int = 0) -> Optional[dict]:
    """«Очередь не разбирается»: работа готова к запуску, а исполнитель молчит.

    Возвращает None, когда всё в порядке, иначе словарь:

        {"silence_s": float|None,   # сколько молчит поллер (None — отметки нет)
         "pending":   int,          # сколько операций ждут дольше порога
         "oldest_min": int,         # сколько минут ждёт самая старая
         "owners":    {owner_id: count}}

    Условие срабатывания — И, а не ИЛИ: отметка поллера старше порога (или её
    нет вовсе) И при этом есть хотя бы одна операция, которая дольше того же
    порога ГОТОВА к запуску. Второе условие обязательно: мёртвый исполнитель при
    пустой очереди никому пока не мешает, а сообщение о нём было бы шумом на
    каждом деплое. Вместе они дают утверждение, которое нельзя оспорить: работа
    ждёт десять минут, и за это время никто ни разу не заглянул в очередь.

    «Готова к запуску» — ровно те условия, по которым операцию берёт поллер
    (см. _process_pending): pending, срок наступил, подтверждение не требуется.
    Отложенная операция (флуд-пауза, «продолжим завтра», повтор после cooldown)
    ждёт своего `scheduled_for` и остановкой не считается.

    Отсутствие отметки трактуется как молчание, а не как «неизвестно»: иначе
    исполнитель, который не поднялся НИ РАЗУ (неверная роль процесса, падение на
    первой же строке `run`), остался бы невидимым навсегда. Ложной тревоги это не
    даёт — здоровый поллер ставит отметку в первые полминуты работы, то есть
    задолго до того, как какая-нибудь операция прождёт пять минут.

    Fail-open: любая ошибка запроса → None. Сломанный детектор не имеет права
    объявить аварию, которой нет.
    """
    limit_s = int(silence_s or POLLER_SILENCE_S)
    try:
        rows = await pool.fetch(
            """
            WITH mark AS (
                SELECT EXTRACT(EPOCH FROM (now() - updated_at)) AS silence_s
                  FROM platform_settings WHERE key = $1
            ),
            due AS (
                SELECT owner_id,
                       COUNT(*) AS cnt,
                       MAX(EXTRACT(EPOCH FROM (now() - GREATEST(created_at,
                           COALESCE(scheduled_for, created_at))))) AS wait_s
                  FROM operation_queue
                 WHERE status = 'pending'
                   AND requires_approval IS NOT TRUE
                   AND GREATEST(created_at, COALESCE(scheduled_for, created_at))
                       < now() - make_interval(secs => $2)
                 GROUP BY owner_id
            )
            SELECT due.owner_id, due.cnt, due.wait_s,
                   (SELECT silence_s FROM mark) AS silence_s
              FROM due
            """,
            POLLER_MARK_KEY,
            float(limit_s),
        )
    except Exception as exc:
        # НЕ `log.debug`: это не «ничего не нашли», а «посмотреть не смогли».
        # Отсюда детектор возвращает None, то есть «всё в порядке», и ослепший
        # запрос становится неотличим от здоровой очереди. А детектор этот —
        # единственный, кто говорит «не исполняется НИ ОДНА операция продукта»:
        # на экране владельца остановка выглядит обычным «ожидает». Поэтому
        # предупреждение в лог и счётчик в набор ослепших защит.
        log.warning("operation_bus: проверка разбора очереди не удалась: %s", exc)
        try:
            from services import metrics as _m

            _m.inc("infragram_queue_frozen_check_failures_total", {})
        except Exception:
            pass
        return None

    if not rows:
        return None
    silence = rows[0]["silence_s"]
    if silence is not None and float(silence) < limit_s:
        return None

    owners = {int(r["owner_id"]): int(r["cnt"] or 0) for r in rows}
    return {
        "silence_s": None if silence is None else float(silence),
        "pending": sum(owners.values()),
        "oldest_min": int(max(float(r["wait_s"] or 0) for r in rows) // 60),
        "owners": owners,
    }

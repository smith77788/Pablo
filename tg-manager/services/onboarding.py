"""Онбординг-чеклист активации: путь новичка от нуля до первого результата.

Проблема конверсии: новый пользователь открывает мини-апп и видит стену из
десятков модулей — не понимает, с чего начать, и уходит, не активировавшись
(а значит и не покупает подписку). Чеклист сводит старт к нескольким шагам с
действием в один тап и исчезает, когда пользователь получил ПЕРВЫЙ РЕЗУЛЬТАТ.

ЧТО СЧИТАЕТСЯ РЕЗУЛЬТАТОМ. Раньше «активирован» значило «в operation_queue есть
хоть одна строка». Но подключение аккаунта само ставит `contacts_push`
(device_sync.schedule_for_new_account), поэтому чеклист гас сразу после первого
шага и показывал «активирован» человеку, который ничего не запускал (D8). И даже
запущенная им операция — ещё не результат: она могла упасть или ничего не
сделать. Теперь:

  * «первое действие» — операция, которую запустил сам владелец: без
    системных (`SYSTEM_OP_TYPES`, их ставит платформа) и служебных проверок
    (`SERVICE_OP_TYPES`, они ничего не делают для владельца);
  * «первый результат» — такая операция, закрытая продуктивно
    (op_status.PRODUCTIVE: done/partial) и взявшая хотя бы одну цель, либо
    пройденный день прогрева (прогрев идёт планом, а не одной операцией).

Активация липкая: первый результат записывается в `onboarding_progress`
(когда, какой операцией). Ветерану чеклист не возвращается, даже если потом
все его аккаунты умрут, а у владельца есть след, когда и чем он активировался.

build_checklist — чистая функция (тестируется без БД): по снимку состояния
собирает шаги. load_state читает снимок из базы, load_checklist — то и другое
вместе; им пользуются и мини-апп, и бот.
"""
from __future__ import annotations

import asyncio
import logging
from typing import Any, Optional

from services.account_status import DEAD_STATUSES

log = logging.getLogger(__name__)

# Ставит сама платформа, без участия владельца (выгрузка контактов «как с
# устройства» сразу после подключения аккаунта и её периодический повтор).
SYSTEM_OP_TYPES = frozenset({"contacts_push", "contacts_sync", "business_bot_connect"})

# Служебные проверки и импорты: полезны, но для владельца ничего не делают —
# «проверил аккаунты» не то, ради чего он пришёл. Не считаются ни первым
# действием, ни результатом.
SERVICE_OP_TYPES = frozenset({
    "check_accounts_health",
    "check_owned_restrictions",
    "check_bot_geoban",
    "scan_owned_resources",
    "scan_owned_bots",
    "channel_import_all",
    "group_import_all",
    "reclassify_channels",
})

NOT_A_RESULT = tuple(sorted(SYSTEM_OP_TYPES | SERVICE_OP_TYPES))

# Мёртвые статусы — единый словарь account_status (не пересказываем).
_DEAD = tuple(sorted(DEAD_STATUSES))

# Цель новичка. Лидеры (ManyChat, Salebot) первым вопросом спрашивают, ЗАЧЕМ
# человек пришёл, и ведут каждого своим путём. У нас путь был один —
# «аккаунт → прокси → подписка → операция», — и продавцу, пришедшему ради
# бота с ИИ-менеджером, первым шагом предлагали подключать аккаунт и прокси.
#
# Порядок — порядок кнопок выбора. «outreach» — исходный путь: он же
# действует, пока цель не выбрана, чтобы старые клиенты и бот не ломались.
GOALS: tuple[tuple[str, str, str], ...] = (
    ("sell_bot", "🛍 Продавать в Telegram",
     "Магазин из вашего канала за минуту: бот отвечает и принимает заказы"),
    ("crm", "📇 Вести клиентов в CRM",
     "Контакты из ваших аккаунтов, стадии сделок, напоминания"),
    ("outreach", "📨 Собрать аудиторию и написать ей",
     "Сбор аудитории, прогрев аккаунтов, инвайт и рассылки"),
)
GOAL_KEYS = frozenset(k for k, _t, _d in GOALS)
DEFAULT_GOAL = "outreach"


def goals_payload() -> list[dict]:
    return [{"key": k, "title": t, "desc": d} for k, t, d in GOALS]


def _n(v) -> int:
    try:
        return max(0, int(v or 0))
    except (TypeError, ValueError):
        return 0


def _op_title(op: Optional[dict]) -> str:
    if not op:
        return ""
    label = (op.get("label") or "").strip()
    if label:
        return label[:80]
    try:
        from services.operation_bus import OP_REGISTRY
        desc = (OP_REGISTRY.get(op.get("op_type") or "") or {}).get("description")
    except Exception:
        desc = None
    return (desc or "операция")[:80]


# Хранилище диалогов — одна из главных фишек продукта, и раньше в онбординге
# его не было вовсе: подключить можно было только из экрана Хранилища или
# командой /vault, о которых новичок не знает. Шаг есть в КАЖДОМ пути цели, но
# он рекомендуемый: это не путь к первому результату цели, и держать
# активацию он не должен. Показывается всем одинаково — подключать бота к
# личным чатам Telegram теперь даёт и без Premium (решение владельца 21.11.2026).
VAULT_STATES = frozenset({"never", "disabled", "on"})


def vault_step(vault_state: Optional[str]) -> Optional[dict]:
    """Шаг «Хранилище диалогов». None — состояние не прочитали (таблицы нет,
    сбой базы): лучше без шага, чем с ложным «не подключено»."""
    if vault_state not in VAULT_STATES:
        return None
    on = vault_state == "on"
    step = {
        "id": "vault",
        "title": "Хранилище диалогов подключено" if on else "Подключить Хранилище диалогов",
        "hint": ("Бот сохраняет все ваши личные переписки — даже если собеседник "
                 "удалил сообщение или весь диалог, и сообщает об этом. Поиск по "
                 "всей истории и ответ прямо из архива. Подключение — минута."),
        "done": on,
        "optional": True,
        # Не обязателен для активации, но это главная фишка: подпись
        # «рекомендуем», а не «необязательно».
        "recommended": True,
        "cta": "Подключить",
        "action": {"kind": "vault_connect"},
    }
    if vault_state == "disabled":
        step["title"] = "Хранилище отключено — переподключить"
        step["hint"] = ("Подключение было, но сейчас выключено: бота убрали из "
                        "«Чат-ботов» или Telegram сбросил связь. Новые сообщения "
                        "не сохраняются, уже сохранённое на месте.")
        step["cta"] = "Переподключить"
    return step


def _with_vault(steps: list, vault_state: Optional[str], after: str) -> list:
    """Вставить шаг хранилища сразу за шагом ``after`` (или в конец)."""
    st = vault_step(vault_state)
    if st is None:
        return steps
    out = list(steps)
    idx = next((i for i, s in enumerate(out) if s["id"] == after), len(out) - 1)
    out.insert(idx + 1, st)
    return out


def build_checklist(
    *,
    accounts: int,
    accounts_alive: Optional[int] = None,
    accounts_with_proxy: int = 0,
    proxies: int = 0,
    plan_paid: bool = True,
    user_ops: int = 0,
    inflight_op: Optional[dict] = None,
    last_failed_op: Optional[dict] = None,
    first_result: Optional[dict] = None,
    warmup_days: int = 0,
    activated_at: Any = None,
    trial: Optional[dict] = None,
    trial_available: bool = False,
    goal: Optional[str] = None,
    bots: int = 0,
    personas_bound: int = 0,
    shops: int = 0,
    sales_dialogs: int = 0,
    sales_orders: int = 0,
    contacts: int = 0,
    deals: int = 0,
    vault_state: Optional[str] = None,
) -> dict:
    """Собрать чеклист из снимка состояния владельца.

    Путь зависит от цели (``goal``, см. GOALS). Пока цель не выбрана, чеклист
    идёт исходным путём «outreach», а в ответе ``needs_goal`` — экран сначала
    спрашивает цель.

    Обязательные шаги: живой аккаунт, подписка (операции платные), первое
    действие, первый результат. Прокси — рекомендуемый (без него аккаунт идёт
    с IP сервера), активацию не блокирует.

    activated=True только с первым результатом — тогда поверхность прячет
    чеклист и показывает итог. Аргументы *_op — словари {id, op_type, label,
    status, done_items, total_items, reason}.
    """
    accounts = _n(accounts)
    alive = accounts if accounts_alive is None else min(_n(accounts_alive), accounts)
    has_proxy = _n(proxies) > 0 or _n(accounts_with_proxy) > 0
    plan_paid = bool(plan_paid)
    has_op = _n(user_ops) > 0
    warmup_days = _n(warmup_days)
    has_result = bool(first_result) or warmup_days > 0 or activated_at is not None

    acc_step = {
        "id": "accounts",
        "title": "Подключить аккаунт",
        "hint": "Импортируйте сессию или войдите по номеру/QR — без аккаунта "
                "ничего не работает.",
        "done": alive > 0,
        "optional": False,
        "cta": "Подключить",
        "action": {"kind": "import_accounts"},
    }
    if alive > 0:
        acc_step["title"] = f"Аккаунты подключены: {alive}"
    elif accounts > 0:
        # Аккаунты есть, но ни один не может действовать: «✓ подключено» тут
        # было бы той же ложью, только на первом шаге.
        acc_step["hint"] = (f"Подключено {accounts}, но ни один не рабочий: бан, "
                            "спамблок или сессия отозвана. Подключите рабочий "
                            "аккаунт или переподключите эти.")

    steps = [
        acc_step,
        {
            "id": "proxy",
            "title": "Задать прокси",
            "hint": "Рекомендуется: свой прокси = стабильный IP и меньше рисков. "
                    "Без прокси аккаунт идёт напрямую с IP сервера.",
            "done": has_proxy,
            "optional": True,
            "cta": "Добавить прокси",
            "action": {"kind": "proxy"},
        },
        {
            "id": "plan",
            "title": "Оформить подписку",
            "hint": "Запуск действий — прогрев, сбор аудитории, инвайт, рассылки — "
                    "доступен в подписке. Без неё аккаунт подключён, но работать "
                    "не может.",
            "done": plan_paid,
            "optional": False,
            "cta": "Оформить",
            "action": {"kind": "billing"},
        },
    ]
    plan_step = steps[-1]
    if plan_paid and trial:
        # Идёт пробный период: шаг закрыт, но человек должен видеть, сколько
        # осталось, — иначе конец триала станет для него «всё сломалось».
        days_left = _n(trial.get("days_left")) or 1
        plan_step["title"] = f"Пробный период: осталось {days_left} дн."
        plan_step["hint"] = "Все функции открыты. Оформите подписку до конца срока — дни триала не сгорят."
        plan_step["cta"] = "Оформить"
    elif not plan_paid and trial_available:
        plan_step["title"] = "Пробный период"
        plan_step["hint"] = ("Подключите рабочий аккаунт — и все функции откроются "
                             "бесплатно на пробный период.")
        plan_step["cta"] = None
        plan_step["action"] = None

    chosen = goal if goal in GOAL_KEYS else None
    # Активирован раньше (строка onboarding_progress): итог берётся оттуда,
    # если счётчики пути цели его не дают — например, первым результатом была
    # операция, а цель выбрана позже.
    stored = ({"op_id": first_result.get("id"), "title": _op_title(first_result),
               "ok": _n(first_result.get("ok"))} if first_result else None)
    if chosen == "sell_bot":
        if shops or not _n(bots):
            return _shop_checklist(shops=shops, dialogs=sales_dialogs, orders=sales_orders,
                                   activated_at=activated_at, trial=trial, stored=stored, vault_state=vault_state)
        return _sell_bot_checklist(plan_step, bots=bots, personas_bound=personas_bound,
                                   dialogs=sales_dialogs, orders=sales_orders,
                                   activated_at=activated_at, trial=trial, stored=stored,
                                   vault_state=vault_state)
    if chosen == "crm":
        return _crm_checklist(acc_step, alive=alive, contacts=contacts, deals=deals,
                              activated_at=activated_at, trial=trial, stored=stored,
                              vault_state=vault_state)

    op_step = {
        "id": "first_op",
        "title": "Запустить первое действие",
        "hint": "Прогрев, сбор аудитории, инвайт или рассылка — выберите, с чего "
                "начать.",
        "done": has_op,
        "optional": False,
        "cta": "Выбрать",
        "action": {"kind": "first_action"},
    }
    res_step = {
        "id": "first_result",
        "title": "Получить первый результат",
        "hint": "Результат — действие, которое что-то сделало: пригласило, "
                "отправило, собрало или прогрело хотя бы одну цель.",
        "done": has_result,
        "optional": False,
        "cta": None,
        "action": None,
    }
    if has_result:
        if first_result:
            ok = _n(first_result.get("ok"))
            res_step["title"] = (f"Первый результат: {_op_title(first_result)}"
                                 + (f" — {ok}" if ok else ""))
        elif warmup_days:
            res_step["title"] = "Первый результат: пройден день прогрева"
    elif inflight_op:
        done_i, total_i = _n(inflight_op.get("done_items")), _n(inflight_op.get("total_items"))
        prog = f" · {done_i} из {total_i}" if total_i else ""
        res_step["hint"] = f"Идёт «{_op_title(inflight_op)}»{prog}. Итог появится здесь."
        res_step["cta"] = "Открыть"
        res_step["action"] = {"kind": "operation", "param": int(inflight_op["id"])}
    elif last_failed_op:
        try:
            from services.secret_masking import redact_secrets
            reason = redact_secrets(last_failed_op.get("reason") or "", 200)
        except Exception:
            reason = ""
        reason = (reason or "").strip() or "ни одна цель не взята"
        res_step["hint"] = (f"«{_op_title(last_failed_op)}» не дала результата: "
                            f"{reason[:160]}. Откройте операцию — там причина по "
                            "каждой цели и повтор.")
        res_step["cta"] = "Разобрать"
        res_step["action"] = {"kind": "operation", "param": int(last_failed_op["id"])}
    elif has_op:
        res_step["hint"] = "Операция ещё не дала итога. Запустите действие ещё раз."
        res_step["cta"] = "Выбрать"
        res_step["action"] = {"kind": "first_action"}
    steps += [op_step, res_step]
    steps = _with_vault(steps, vault_state, after="accounts")

    done_count = sum(1 for s in steps if s["done"])
    # Следующий незакрытый обязательный шаг — на нём фокус (подсветка).
    next_step = next((s["id"] for s in steps if not s["done"] and not s["optional"]), None)

    return {
        "goal": chosen or DEFAULT_GOAL,
        "needs_goal": chosen is None and not has_result,
        "goals": goals_payload(),
        "activated": has_result,
        "steps": steps,
        "done": done_count,
        "total": len(steps),
        "next_step": next_step if not has_result else None,
        "first_result": (
            {"op_id": first_result.get("id"), "title": _op_title(first_result),
             "ok": _n(first_result.get("ok"))}
            if first_result else
            ({"op_id": None, "title": "Пройден день прогрева", "ok": warmup_days}
             if warmup_days else None)
        ),
        "activated_at": activated_at.isoformat() if hasattr(activated_at, "isoformat") else activated_at,
        "trial": (
            {"days_left": _n(trial.get("days_left")),
             "expires_at": (trial["expires_at"].isoformat()
                            if hasattr(trial.get("expires_at"), "isoformat") else trial.get("expires_at"))}
            if trial else None
        ),
    }


def _iso(v):
    return v.isoformat() if hasattr(v, "isoformat") else v


def _trial_out(trial):
    if not trial:
        return None
    return {"days_left": _n(trial.get("days_left")), "expires_at": _iso(trial.get("expires_at"))}


def _finish(goal: str, steps: list, has_result: bool, first_result, activated_at, trial) -> dict:
    """Общий хвост чеклиста цели: счёт, фокус, итог."""
    nxt = next((s["id"] for s in steps if not s["done"] and not s["optional"]), None)
    return {
        "goal": goal,
        "needs_goal": False,
        "goals": goals_payload(),
        "activated": has_result,
        "steps": steps,
        "done": sum(1 for s in steps if s["done"]),
        "total": len(steps),
        "next_step": None if has_result else nxt,
        "first_result": first_result if has_result else None,
        "activated_at": _iso(activated_at),
        "trial": _trial_out(trial),
    }


def _shop_checklist(*, shops, dialogs, orders, activated_at, trial, stored=None, vault_state=None) -> dict:
    """Путь продавца без своего бота (services/sales_shop): магазин → первый заказ.

    Раньше первым шагом был бот из @BotFather с токеном, и продавец терялся на нём."""
    shops, orders, dialogs = _n(shops), _n(orders), _n(dialogs)
    has_result = orders > 0 or dialogs > 0 or activated_at is not None
    steps = [
        {"id": "shop", "title": "Открыть магазин" if not shops else f"Магазин открыт: {shops}",
         "hint": "Пришлите боту ссылку на свой канал, прайс или его фото. Витрина соберётся сама, "
                 "свой бот не нужен.",
         "done": shops > 0, "optional": False, "cta": "Открыть", "action": {"kind": "open_shop"}},
        {"id": "first_result", "title": "Первый покупатель",
         "hint": "Выложите ссылку на магазин в канал и ответьте тем, кто уже спрашивал цену: "
                 "бот найдёт их в переписке.",
         "done": has_result, "optional": False, "cta": "К магазину" if shops else None,
         "action": {"kind": "open_shop"} if shops else None},
    ]
    fr = None
    if orders or dialogs:
        steps[-1]["title"] = f"Первый заказ получен — {orders}" if orders else "Первый покупатель написал"
        fr = {"op_id": None, "title": "Первый заказ в магазине" if orders else "Первый покупатель в магазине",
              "ok": orders or dialogs}
    elif activated_at is not None:
        fr = stored
    if has_result:
        steps[-1]["cta"] = steps[-1]["action"] = None
    return _finish("sell_bot", _with_vault(steps, vault_state, after="shop"), has_result, fr, activated_at, trial)


def _sell_bot_checklist(plan_step: dict, *, bots, personas_bound, dialogs, orders,
                        activated_at, trial, stored=None, vault_state=None) -> dict:
    """Путь продавца: бот → ИИ-менеджер на нём → подписка → первый диалог.

    Аккаунтов и прокси тут нет вовсе: боту продавца они не нужны, а были
    первым шагом единственного пути.
    """
    bots, personas_bound = _n(bots), _n(personas_bound)
    dialogs, orders = _n(dialogs), _n(orders)
    if not plan_step["done"] and plan_step["action"] is None:
        # Триал ещё положен: продавцу его открывает бот, а не аккаунт.
        plan_step = dict(plan_step, hint="Подключите бота — и ИИ-менеджер с «Входящими» "
                                         "откроются бесплатно на пробный период.")
    has_result = orders > 0 or dialogs > 0 or activated_at is not None
    steps = [
        {"id": "bot", "title": "Подключить бота" if not bots else f"Ботов подключено: {bots}",
         "hint": "Создайте бота в @BotFather и вставьте его токен — в этом боте "
                 "ИИ-менеджер будет отвечать вашим клиентам.",
         "done": bots > 0, "optional": False, "cta": "Подключить",
         "action": {"kind": "add_bot"}},
        {"id": "persona", "title": "Настроить ИИ-менеджера",
         "hint": "Выберите готовый пресет под нишу (кофейня, одежда, услуги, "
                 "электроника), впишите свои товары и привяжите менеджера к боту.",
         "done": personas_bound > 0, "optional": False, "cta": "Настроить",
         "action": {"kind": "sales_manager"}},
        plan_step,
        {"id": "first_result", "title": "Первый диалог с клиентом",
         "hint": "Откройте своего бота и напишите ему как клиент — менеджер "
                 "ответит, и диалог появится во «Входящих».",
         "done": has_result, "optional": False, "cta": None, "action": None},
    ]
    fr = None
    if orders:
        steps[-1]["title"] = f"Первый заказ получен — {orders}"
        fr = {"op_id": None, "title": "Первый заказ через ИИ-менеджера", "ok": orders}
    elif dialogs:
        steps[-1]["title"] = "Первый диалог с клиентом состоялся"
        fr = {"op_id": None, "title": "Первый диалог ИИ-менеджера с клиентом", "ok": dialogs}
    elif activated_at is not None:
        steps[-1]["title"] = "Первый результат получен"
        fr = stored
    elif personas_bound:
        steps[-1]["cta"] = "Входящие"
        steps[-1]["action"] = {"kind": "inbox"}
    steps = _with_vault(steps, vault_state, after="bot")
    return _finish("sell_bot", steps, has_result, fr, activated_at, trial)


def _crm_checklist(acc_step: dict, *, alive, contacts, deals, activated_at, trial,
                   stored=None, vault_state=None) -> dict:
    """Путь CRM: аккаунт → контакты собраны → первая сделка на доске."""
    contacts, deals = _n(contacts), _n(deals)
    has_result = deals > 0 or activated_at is not None
    steps = [
        acc_step,
        {"id": "contacts",
         "title": "Контакты собраны" + (f": {contacts}" if contacts else ""),
         "hint": "Контакты подтягиваются из ваших аккаунтов сами. Откройте хаб "
                 "контактов — там видно, кто откуда и о чём вы говорили.",
         "done": contacts > 0, "optional": False, "cta": "Открыть",
         "action": {"kind": "contacts"}},
        {"id": "first_result", "title": "Первая сделка в воронке",
         "hint": "Откройте контакт и задайте ему стадию — он встанет в колонку "
                 "канбана «Сделки».",
         "done": has_result, "optional": False, "cta": "Канбан",
         "action": {"kind": "deals"}},
    ]
    if not alive and not contacts:
        steps[1]["hint"] = "Сначала подключите аккаунт: контакты собираются из него."
    fr = None
    if has_result:
        steps[-1]["title"] = "Первая сделка в воронке" + (f" — {deals}" if deals else "")
        steps[-1]["cta"] = None
        steps[-1]["action"] = None
        fr = ({"op_id": None, "title": "Первая сделка в воронке", "ok": deals}
              if deals or not stored else stored)
    steps = _with_vault(steps, vault_state, after="accounts")
    return _finish("crm", steps, has_result, fr, activated_at, trial)


# ── Чтение снимка из базы ────────────────────────────────────────────────────

_OK_SQL = ("CASE WHEN q.result ? 'ok' THEN "
           "(CASE WHEN (q.result->>'ok') ~ '^[0-9]+$' THEN (q.result->>'ok')::int ELSE 0 END) "
           "ELSE COALESCE(q.done_items, 0) END")


async def _plan_paid(pool, uid: int) -> bool:
    try:
        from bot.utils.subscription import require_plan
        return bool(await require_plan(pool, uid, "paid"))
    except Exception:
        # Не смогли узнать тариф — не рисуем ложный шаг «оформите подписку».
        log.warning("onboarding: plan check failed uid=%s", uid, exc_info=True)
        return True


async def _first_bot(pool, uid: int) -> Optional[int]:
    """Первый живой бот владельца (Telegram id) или None. Сбой — None:
    триал — подарок, чеклист из-за него не падает."""
    try:
        v = await pool.fetchval(
            "SELECT bot_id FROM managed_bots WHERE added_by=$1 AND is_active IS NOT FALSE "
            "ORDER BY added_at, id LIMIT 1", uid)
    except Exception:
        log.warning("onboarding: first bot read failed uid=%s", uid, exc_info=True)
        return None
    return int(v) if v else None


async def _plan_state(pool, uid: int, *, alive: bool) -> dict:
    """Тариф + пробный период. Новичку с живым аккаунтом триал выдаётся здесь:
    чеклист — первое место, где он его видит (services/trial.py).

    Продавцу аккаунт не нужен: без живого аккаунта триал открывает первый
    подключённый бот (один бот — один триал, см. trial.is_eligible)."""
    from services import trial as _trial
    paid = await _plan_paid(pool, uid)
    granted = None
    if not paid and alive:
        granted = await _trial.maybe_grant(pool, uid)
    elif not paid:
        bot_id = await _first_bot(pool, uid)
        if bot_id:
            granted = await _trial.maybe_grant(pool, uid, bot_id=bot_id)
    if granted:
        paid = await _plan_paid(pool, uid)
    info = available = None
    try:
        info = await _trial.active_trial(pool, uid) if paid else None
        available = (not paid) and await _trial.is_eligible(pool, uid, need_account=False)
    except Exception:
        log.warning("onboarding: trial state failed uid=%s", uid, exc_info=True)
    return {"plan_paid": paid, "trial": info, "trial_available": bool(available)}


async def load_goal(pool, uid: int) -> Optional[str]:
    """Выбранная цель или None. Нет таблицы (миграция v290 не накатилась) —
    тоже None: чеклист идёт исходным путём, а не падает."""
    try:
        g = await pool.fetchval("SELECT goal FROM onboarding_goals WHERE owner_id=$1", uid)
    except Exception:
        log.warning("onboarding: goal read failed uid=%s", uid, exc_info=True)
        return None
    return g if g in GOAL_KEYS else None


async def set_goal(pool, uid: int, goal: str) -> str:
    """Запомнить цель новичка. Чужое значение — ValueError, а не запись."""
    if goal not in GOAL_KEYS:
        raise ValueError(f"unknown onboarding goal: {goal!r}")
    await pool.execute(
        "INSERT INTO onboarding_goals(owner_id, goal) VALUES ($1, $2) "
        "ON CONFLICT (owner_id) DO UPDATE SET goal=EXCLUDED.goal, chosen_at=now()",
        uid, goal)
    return goal


async def _count(pool, sql: str, uid: int) -> int:
    try:
        return _n(await pool.fetchval(sql, uid))
    except Exception:
        # Таблица модуля не накатилась — шаг покажется незакрытым, это честнее
        # падения всего чеклиста.
        log.warning("onboarding: count failed uid=%s sql=%s", uid, sql[:60], exc_info=True)
        return 0


async def _goal_counts(pool, uid: int, goal: Optional[str]) -> dict:
    """Счётчики шагов пути цели. Читаются только для выбранной цели."""
    if goal == "sell_bot":
        sql = {
            "bots": "SELECT COUNT(*) FROM managed_bots WHERE added_by=$1",
            "shops": "SELECT COUNT(*) FROM sales_shops s JOIN bot_sales_personas p ON p.id=s.persona_id "
                     "WHERE p.owner_id=$1",
            "personas_bound": "SELECT COUNT(*) FROM bot_sales_personas "
                              "WHERE owner_id=$1 AND bot_id IS NOT NULL",
            "sales_dialogs": "SELECT COUNT(*) FROM bot_sales_dialogs WHERE owner_id=$1",
            "sales_orders": "SELECT COUNT(*) FROM bot_sales_orders WHERE owner_id=$1",
        }
    elif goal == "crm":
        sql = {
            "contacts": "SELECT COUNT(*) FROM unified_contacts WHERE owner_id=$1",
            "deals": "SELECT COUNT(*) FROM contact_crm WHERE owner_id=$1",
        }
    else:
        return {}
    # Счётчики независимы и каждый глушит свой сбой сам — разом, не подряд.
    vals = await asyncio.gather(*(_count(pool, q, uid) for q in sql.values()))
    return dict(zip(sql.keys(), vals))


async def load_vault_state(pool, uid: int) -> Optional[str]:
    """Состояние Хранилища владельца: 'on' | 'disabled' | 'never'; None — не
    прочитали (шаг тогда не показывается, а чеклист не падает)."""
    try:
        row = await pool.fetchrow(
            "SELECT bool_or(is_enabled) AS on_, COUNT(*) AS n "
            "FROM business_connections WHERE owner_id=$1", uid)
        if not row or not row["n"]:
            return "never"
        return "on" if row["on_"] else "disabled"
    except Exception:
        log.warning("onboarding: vault state read failed uid=%s", uid, exc_info=True)
        return None


def goal_result(state: dict) -> Optional[dict]:
    """Первый результат пути цели (не операции): заказ, диалог, сделка."""
    goal = state.get("goal")
    if goal == "sell_bot":
        if _n(state.get("sales_orders")):
            return {"label": "Первый заказ через ИИ-менеджера", "ok": _n(state["sales_orders"]),
                    "op_type": "bot_sales_order"}
        if _n(state.get("sales_dialogs")):
            return {"label": "Первый диалог ИИ-менеджера с клиентом",
                    "ok": _n(state["sales_dialogs"]), "op_type": "bot_sales_dialog"}
    if goal == "crm" and _n(state.get("deals")):
        return {"label": "Первая сделка в воронке", "ok": _n(state["deals"]),
                "op_type": "crm_deal"}
    return None


async def load_state(pool, uid: int) -> dict:
    """Снимок состояния владельца для build_checklist. Только чтение, кроме
    фиксации активации (см. record_activation)."""
    from services import op_status

    # Запросы ниже независимы и идут пачками разом, а не по одному: чеклист
    # грузится при каждом открытии мини-аппа, и десяток походов в базу подряд
    # был заметной частью времени главной. Цель нужна обеим веткам — читаем
    # её сразу вместе с отметкой активации.
    stored, goal = await asyncio.gather(
        pool.fetchrow(
            "SELECT activated_at, first_result_op_id, first_result_label, first_result_ok "
            "FROM onboarding_progress WHERE owner_id=$1", uid),
        load_goal(pool, uid),
    )
    if stored and stored["activated_at"] is not None:
        # Активирован раньше — остальное не читаем: чеклист ему не покажут.
        fr = None
        if stored["first_result_op_id"] is not None or stored["first_result_label"]:
            fr = {"id": stored["first_result_op_id"],
                  "label": stored["first_result_label"],
                  "ok": stored["first_result_ok"]}
        return {"accounts": 1, "first_result": fr,
                "activated_at": stored["activated_at"],
                "goal": goal}

    excl = list(NOT_A_RESULT)
    acc, proxies, user_ops, goal_counts, warmup_days, vault_st = await asyncio.gather(
        pool.fetchrow(
            "SELECT COUNT(*) AS total, "
            "COUNT(*) FILTER (WHERE is_active IS NOT FALSE "
            "  AND COALESCE(acc_status, 'active') <> ALL($2::text[])) AS alive, "
            "COUNT(*) FILTER (WHERE proxy_id IS NOT NULL) AS with_proxy "
            "FROM tg_accounts WHERE owner_id=$1 "
            "AND session_str IS NOT NULL AND session_str <> ''",
            uid, list(_DEAD)),
        pool.fetchval(
            "SELECT COUNT(*) FROM user_proxies WHERE owner_id=$1", uid),
        pool.fetchval(
            "SELECT COUNT(*) FROM operation_queue WHERE owner_id=$1 "
            "AND op_type <> ALL($2::text[])", uid, excl),
        _goal_counts(pool, uid, goal),
        # Нужен только без первого результата, но дешёвый и независимый —
        # читаем заранее в той же пачке, а не отдельным походом после.
        pool.fetchval(
            "SELECT COALESCE(MAX(current_day), 0) FROM account_warmup_plans "
            "WHERE owner_id=$1", uid),
        load_vault_state(pool, uid),
    )
    proxies = proxies or 0
    user_ops = user_ops or 0

    first_result = inflight = last_failed = None
    # План/пробный период нужен только «жив ли аккаунт» — считаем его
    # одновременно с операциями, а не после (база в другом регионе: каждый
    # круг ~145 мс, прод 17.12.2026).
    plan_task = asyncio.ensure_future(
        _plan_state(pool, uid, alive=bool(acc and acc["alive"])))
    if user_ops:
        # Три выборки по операциям владельца — одной пачкой. «В работе» и
        # «последняя завершённая» нужны только без первого результата; их
        # отбрасываем, если он есть.
        fr_row, if_row, lf_row = await asyncio.gather(
            pool.fetchrow(
                f"SELECT q.id, q.op_type, q.label, {_OK_SQL} AS ok "
                "FROM operation_queue q WHERE q.owner_id=$1 "
                "AND q.op_type <> ALL($2::text[]) AND q.status = ANY($3::text[]) "
                f"AND {_OK_SQL} > 0 "
                "ORDER BY q.finished_at NULLS LAST, q.id LIMIT 1",
                uid, excl, sorted(op_status.PRODUCTIVE)),
            pool.fetchrow(
                "SELECT q.id, q.op_type, q.label, q.status, q.done_items, q.total_items "
                "FROM operation_queue q WHERE q.owner_id=$1 "
                "AND q.op_type <> ALL($2::text[]) AND q.status = ANY($3::text[]) "
                "ORDER BY q.id DESC LIMIT 1",
                uid, excl, sorted(op_status.IN_FLIGHT)),
            pool.fetchrow(
                "SELECT q.id, q.op_type, q.label, q.status, "
                f"{op_status.sql_error_reason('q.')} AS reason "
                "FROM operation_queue q WHERE q.owner_id=$1 "
                "AND q.op_type <> ALL($2::text[]) AND q.status = ANY($3::text[]) "
                "ORDER BY q.id DESC LIMIT 1",
                uid, excl, sorted(op_status.TERMINAL)),
        )
        first_result = dict(fr_row) if fr_row else None
        if not first_result:
            inflight = dict(if_row) if if_row else None
            last_failed = dict(lf_row) if lf_row else None
            if last_failed and last_failed.get("status") == op_status.CANCELLED:
                last_failed["reason"] = last_failed.get("reason") or "отменена"

    warmup_days = 0 if first_result else (warmup_days or 0)

    return {
        "accounts": acc["total"] if acc else 0,
        "accounts_alive": acc["alive"] if acc else 0,
        "accounts_with_proxy": acc["with_proxy"] if acc else 0,
        "proxies": proxies,
        **(await plan_task),
        "user_ops": user_ops,
        "inflight_op": inflight,
        "last_failed_op": last_failed,
        "first_result": first_result,
        "warmup_days": warmup_days,
        "activated_at": None,
        "goal": goal,
        "vault_state": vault_st,
        **goal_counts,
    }


async def record_activation(pool, uid: int, state: dict) -> None:
    """Зафиксировать первый результат: один раз на владельца (аудит + липкость)."""
    fr = state.get("first_result") or {}
    gr = None if fr else goal_result(state)
    if gr:
        # Результат пути цели: операции за ним нет, есть заказ/диалог/сделка.
        op_id, op_type, label, ok = None, gr["op_type"], gr["label"], gr["ok"]
    else:
        label = _op_title(fr) if fr else ("Пройден день прогрева" if state.get("warmup_days") else None)
        op_id = fr.get("id")
        op_type = fr.get("op_type") or ("account_warmup" if not fr else None)
        ok = _n(fr.get("ok")) if fr else _n(state.get("warmup_days"))
    inserted = await pool.fetchval(
        "INSERT INTO onboarding_progress(owner_id, activated_at, first_result_op_id, "
        "first_result_op_type, first_result_label, first_result_ok) "
        "VALUES ($1, now(), $2, $3, $4, $5) "
        "ON CONFLICT (owner_id) DO NOTHING RETURNING activated_at",
        uid, op_id, op_type, label, ok)
    if inserted is not None:
        log.info("onboarding: owner=%s activated by op=%s (%s)", uid, fr.get("id"), label)
        state["activated_at"] = inserted


# Последний записанный в onboarding_step_log набор шагов владельца (в процессе).
_recorded_steps: dict[tuple[int, int], tuple[str, ...]] = {}


async def load_checklist(pool, uid: int) -> dict:
    """Снимок + чеклист; при первом результате фиксирует активацию."""
    state = await load_state(pool, uid)
    if state.get("activated_at") is None and (
            state.get("first_result") or state.get("warmup_days") or goal_result(state)):
        try:
            await record_activation(pool, uid, state)
        except Exception:
            # Фиксация — аудит и кеш; чеклист и без неё честный.
            log.warning("onboarding: record_activation failed uid=%s", uid, exc_info=True)
    checklist = build_checklist(**state)
    try:
        steps = tuple(steps_to_record(checklist))
        # Журнал пишет только первое время шага: тот же набор шагов повторно
        # ничего не меняет, а стоит круга до базы на каждое открытие экрана.
        if _recorded_steps.get((id(pool), int(uid))) != steps:
            await record_steps(pool, uid, checklist)
            if len(_recorded_steps) > 20000:
                _recorded_steps.clear()
            _recorded_steps[(id(pool), int(uid))] = steps
    except Exception:
        # Замер — для нас, не для человека: его сбой не мешает чеклисту.
        log.warning("onboarding: record_steps failed uid=%s", uid, exc_info=True)
    return checklist


def steps_to_record(checklist: dict) -> list[str]:
    """Какие шаги отметить в журнале: 'start' (чеклист открыт), каждый закрытый
    шаг и 'result', когда есть первый результат."""
    ids = ["start"] + [s["id"] for s in checklist.get("steps") or [] if s.get("done")]
    if checklist.get("activated"):
        ids.append("result")
    return list(dict.fromkeys(ids))


async def record_steps(pool, uid: int, checklist: dict) -> None:
    """Первое время, когда шаг увидели закрытым. Повторная запись ничего не
    меняет: время — первое, а не последнее."""
    await pool.execute(
        "INSERT INTO onboarding_step_log(owner_id, step_id, goal) "
        "SELECT $1, unnest($2::text[]), $3 ON CONFLICT DO NOTHING",
        uid, steps_to_record(checklist), checklist.get("goal"))


# Подписи шагов для отчёта: id → как шаг называется в чеклисте.
_STEP_TITLES = {
    "start": "Открыли чеклист", "accounts": "Подключили аккаунт",
    "proxy": "Задали прокси", "plan": "Оформили подписку",
    "first_op": "Запустили первое действие", "bot": "Подключили бота",
    "persona": "Настроили ИИ-менеджера", "contacts": "Собрали контакты",
    "vault": "Подключили Хранилище диалогов",
    "first_result": "Шаг «первый результат»", "result": "Первый результат",
}
_GOAL_TITLES = {k: t for k, t, _d in GOALS}


async def activation_report(pool, days: int = 30) -> dict:
    """Воронка онбординга за последние ``days`` дней: сколько начали, какая доля
    закрыла каждый шаг, и сколько времени ушло до первого результата (медиана).

    Когорта — те, кто впервые открыл чеклист в окне. Время до результата — от
    этого открытия до записи активации."""
    started = int(await pool.fetchval(
        "SELECT COUNT(*) FROM onboarding_step_log "
        "WHERE step_id='start' AND done_at >= now() - make_interval(days => $1)", days) or 0)
    rows = await pool.fetch(
        """SELECT l.step_id, COUNT(*) AS n
             FROM onboarding_step_log s
             JOIN onboarding_step_log l ON l.owner_id = s.owner_id
            WHERE s.step_id='start' AND s.done_at >= now() - make_interval(days => $1)
              AND l.step_id <> 'start'
            GROUP BY l.step_id ORDER BY n DESC, l.step_id""", days)
    t = await pool.fetchrow(
        """SELECT COUNT(*) AS n,
                  percentile_cont(0.5) WITHIN GROUP (
                      ORDER BY EXTRACT(EPOCH FROM (r.done_at - s.done_at))) AS median_s
             FROM onboarding_step_log s
             JOIN onboarding_step_log r ON r.owner_id = s.owner_id AND r.step_id = 'result'
            WHERE s.step_id='start' AND s.done_at >= now() - make_interval(days => $1)""", days)
    goals = await pool.fetch(
        """SELECT COALESCE(goal, '—') AS goal, COUNT(*) AS n FROM onboarding_step_log
            WHERE step_id='start' AND done_at >= now() - make_interval(days => $1)
            GROUP BY 1 ORDER BY 2 DESC""", days)
    steps = [{"id": r["step_id"], "title": _STEP_TITLES.get(r["step_id"], r["step_id"]),
              "done": int(r["n"]),
              "share": round(int(r["n"]) / started, 3) if started else 0.0}
             for r in rows]
    med = t["median_s"] if t else None
    return {"days": days, "started": started,
            "activated": int(t["n"]) if t else 0,
            "median_to_result_s": int(med) if med is not None else None,
            "steps": steps,
            "goals": [{"goal": r["goal"], "title": _GOAL_TITLES.get(r["goal"], "Цель не выбрана"),
                       "started": int(r["n"])} for r in goals]}


def _human_duration(sec: int | None) -> str:
    if sec is None:
        return "—"
    if sec < 3600:
        return f"{max(1, sec // 60)} мин"
    if sec < 86400:
        return f"{sec // 3600} ч {sec % 3600 // 60} мин"
    return f"{sec // 86400} дн {sec % 86400 // 3600} ч"


def format_activation_report(d: dict) -> str:
    """Текст отчёта для бота (HTML)."""
    lines = [f"📈 <b>Онбординг за {d['days']} дней</b>", ""]
    if not d["started"]:
        lines.append("Никто ещё не открывал чеклист в этом окне.")
        return "\n".join(lines)
    act = d["activated"]
    lines.append(f"Начали: <b>{d['started']}</b>")
    lines.append(f"Дошли до первого результата: <b>{act}</b> "
                 f"({round(100 * act / d['started'])}%)")
    lines.append(f"Время до первого результата (медиана): <b>{_human_duration(d['median_to_result_s'])}</b>")
    if d["steps"]:
        lines += ["", "<b>Доля дошедших по шагам</b>"]
        for st in d["steps"]:
            lines.append(f"• {st['title']}: {st['done']} ({round(100 * st['share'])}%)")
    if d["goals"]:
        lines += ["", "<b>Цели</b>"]
        for g in d["goals"]:
            lines.append(f"• {g['title']}: {g['started']}")
    return "\n".join(lines)

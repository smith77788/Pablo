"""«Что дальше» на карточке объекта: следующие шаги по состоянию самого объекта.

Разрыв, который это закрывает. Владелец (29.12.2026): «возможностей много, но
пользователю слишком тяжело ими пользоваться, они не связаны между собой, нет
подсказок, нет быстрых действий». Карточка канала несёт два десятка кнопок
(публикация, автопостинг, инвайт, сбор аудитории, виртуальный админ, права…),
карточка аккаунта — ещё больше. Все они на месте, но ни одна не говорит, какая
нужна ИМЕННО ЭТОМУ объекту сейчас. Канал без единой публикации и канал на
десять тысяч подписчиков с автопостингом видят одинаковую стену кнопок.

Здесь по реальному состоянию объекта (аккаунт, канал или группа, свой бот)
выбираются до трёх шагов в другие модули,
каждый — с причиной, взятой из того же состояния («В канале 12 участников»).
Карточка показывает их блоком «Что дальше» над остальными кнопками.

Чем это отличается от соседей:

* ``services/next_actions`` — подсказки по всему хозяйству владельца (главная);
* ``services/op_chain`` — шаги по итогу одной операции;
* здесь — шаги по одному объекту, на его карточке.

Шаг ничего не запускает и ничего не меняет: он ОТКРЫВАЕТ штатное окно модуля,
уже нацеленное на этот объект (``fn`` — имя функции мини-аппа, ``args`` —
простые значения). Предпросмотр, подтверждение, темп и проверки флота остаются
у самого модуля, как при нажатии его кнопки на карточке. Поэтому блок нельзя
использовать как обход: он ведёт туда же, куда и кнопка рядом.

Неизвестное не равно нулю: если счётчик не прочитался, шаг, построенный на нём,
не показывается (лучше промолчать, чем позвать «опубликовать первый пост» в
канал, где их сотни).

``account_steps``, ``channel_steps`` и ``bot_steps`` — чистые функции, проверяются без базы.
"""
from __future__ import annotations

import logging

from services.account_status import DEAD_STATUSES

log = logging.getLogger(__name__)

KINDS = ("account", "channel", "bot")
MAX_STEPS = 3

# Меньше стольких участников канал считается «пустым»: ему нужна аудитория
# раньше, чем всё остальное.
SMALL_CHANNEL = 100
# Столько участников в группе уже стоит собрать в свою базу.
PARSE_GROUP_FROM = 20


def _step(sid: str, label: str, reason: str, fn: str, *args) -> dict:
    return {"id": sid, "label": label, "reason": reason, "fn": fn, "args": list(args)}


def _plural(n: int, one: str, few: str, many: str) -> str:
    n = abs(int(n))
    if n % 10 == 1 and n % 100 != 11:
        return one
    if 2 <= n % 10 <= 4 and not 12 <= n % 100 <= 14:
        return few
    return many


def account_steps(acc_id: int, f: dict) -> list[dict]:
    """Шаги для аккаунта. ``f`` — факты из :func:`account_facts`.

    Мёртвому или выключенному аккаунту шагов роста нет: карточка сама ведёт
    его к восстановлению, а звать «создать канал» с забаненного — вредно.
    """
    status = str(f.get("acc_status") or "active").strip().lower()
    if not f.get("is_active") or status in DEAD_STATUSES:
        return []
    out: list[dict] = []
    transport = f.get("transport")
    if transport == "shared":
        out.append(_step(
            "acc_proxy", "🌐 Назначить прокси",
            "Аккаунт выходит в Telegram с общего адреса, а не со своего IP",
            "openAccProxy", acc_id, None))
    elif transport == "proxy_dead":
        out.append(_step(
            "acc_proxy", "🌐 Сменить прокси",
            "Прокси аккаунта не ответил при последней проверке",
            "openAccProxy", acc_id, f.get("proxy_id")))
    channels = f.get("channel_ids")
    if channels is not None:
        n = len(channels)
        if n == 0:
            if f.get("can_create_channel") is not False:
                out.append(_step(
                    "acc_new_channel", "📡 Создать канал",
                    "Аккаунт пока не ведёт ни одного канала или чата",
                    "openChannelFactory"))
        elif f.get("autopost_channels") == 0:
            out.append(_step(
                "acc_autopost", "🔁 Автопостинг в его каналах",
                f"У аккаунта {n} {_plural(n, 'канал', 'канала', 'каналов')}, "
                "и ни в одном не идёт автопостинг",
                "openChAutopost", list(channels)))
    return out[:MAX_STEPS]


def channel_steps(ch_id: int, f: dict) -> list[dict]:
    """Шаги для канала или группы. ``f`` — факты из :func:`channel_facts`.

    Канал, заблокированный Telegram, получает на карточке свою кнопку замены,
    а в канале, где наш аккаунт — рядовой участник, ни публиковать, ни
    приглашать нельзя: таким шагов нет.
    """
    if f.get("blocked"):
        return []
    role = f.get("role")
    if role not in ("owner", "admin"):
        return []
    is_channel = f.get("type") == "channel"
    members = f.get("members")
    out: list[dict] = []
    if is_channel and f.get("posts_published") == 0:
        out.append(_step(
            "ch_first_post", "📝 Первая публикация",
            "Через Infragram в канал ещё не вышло ни одного поста",
            "openChPostModal", ch_id))
    if isinstance(members, int) and members < SMALL_CHANNEL:
        out.append(_step(
            "ch_invite", "👥 Пригласить участников",
            f"Сейчас {'в канале' if is_channel else 'в группе'} {members} "
            f"{_plural(members, 'участник', 'участника', 'участников')}",
            "openMassInviteForChannel", ch_id))
    if is_channel and f.get("autopost") == 0:
        out.append(_step(
            "ch_autopost", "🔁 Включить автопостинг",
            "Посты по расписанию не настроены — канал молчит, пока вы не напишете сами",
            "openChAutopost", [ch_id]))
    if is_channel and f.get("va_enabled") is False:
        out.append(_step(
            "ch_va", "🧠 Отдать администратору",
            "Виртуальный администратор будет сам готовить посты в голосе канала — вы только одобряете",
            "openVaChannel", ch_id))
    if not is_channel and isinstance(members, int) and members >= PARSE_GROUP_FROM:
        out.append(_step(
            "ch_parse", "📊 Собрать участников в базу",
            f"{members} {_plural(members, 'участник', 'участника', 'участников')} группы — "
            "база для приглашений и рассылок по согласию",
            "openParserForChannel", ch_id))
    return out[:MAX_STEPS]


def bot_steps(bot_id: int, f: dict) -> list[dict]:
    """Шаги для своего бота. ``f`` — факты из :func:`bot_facts`.

    Выключенному боту шагов нет: его карточка сначала предлагает включить.
    Рассылка идёт только тем, кто сам запустил бота (``bot_users``).
    """
    if not f.get("is_active"):
        return []
    name = f.get("name") or "Бот"
    subs = f.get("subscribers")
    out: list[dict] = []
    if subs == 0:
        out.append(_step(
            "bot_links", "🔗 Ссылки для первых подписчиков",
            "У бота пока нет подписчиков — раздайте ссылку с меткой, откуда пришёл человек",
            "openDeeplinks", bot_id))
    if f.get("funnels") == 0:
        out.append(_step(
            "bot_funnel", "🔄 Первая воронка",
            "Бот отвечает на /start без цепочки сообщений — новичок не ведётся к покупке",
            "openBotFunnels", bot_id, name))
    if f.get("sales_persona") is False:
        out.append(_step(
            "bot_manager", "🧑‍💼 Назначить менеджера продаж",
            "У бота нет ИИ-менеджера, который отвечает клиентам и ведёт их к заказу",
            "openSalesManager", bot_id))
    if isinstance(subs, int) and subs > 0 and f.get("broadcasts_30d") == 0:
        out.append(_step(
            "bot_broadcast", f"📢 Рассылка подписчикам · {subs}",
            "За 30 дней подписчикам бота не ушло ни одной рассылки",
            "openBcastForBot", bot_id, name, subs))
    return out[:MAX_STEPS]


async def _val(pool, q: str, *args):
    """Значение или None, если запрос не прошёл (неизвестное ≠ 0)."""
    try:
        return await pool.fetchval(q, *args)
    except Exception as exc:  # noqa: BLE001 — один счётчик не роняет блок
        log.debug("object_next: query failed (%s)", type(exc).__name__)
        return None


async def account_facts(pool, owner_id: int, acc_id: int) -> dict | None:
    row = await pool.fetchrow(
        "SELECT is_active, COALESCE(acc_status, 'active') AS acc_status, proxy_id "
        "FROM tg_accounts WHERE id=$1 AND owner_id=$2", acc_id, owner_id)
    if not row:
        return None
    facts: dict = {"is_active": bool(row["is_active"]), "acc_status": row["acc_status"],
                   "proxy_id": row["proxy_id"]}
    facts["transport"] = await _transport(pool, owner_id, row["proxy_id"])
    try:
        ids = [int(r["channel_id"]) for r in await pool.fetch(
            "SELECT channel_id FROM managed_channels WHERE owner_id=$1 AND acc_id=$2 "
            "AND tg_blocked_at IS NULL AND (is_admin OR is_creator) "
            "ORDER BY channel_id LIMIT 200", owner_id, acc_id)]
    except Exception as exc:  # noqa: BLE001
        log.debug("object_next: channels failed (%s)", type(exc).__name__)
        ids = None
    facts["channel_ids"] = ids
    if ids:
        facts["autopost_channels"] = await _val(
            pool,
            "SELECT COUNT(*) FROM operation_queue WHERE owner_id=$1 "
            "AND status IN ('pending','scheduled','running','paused') "
            "AND op_type IN ('quick_post','mass_publish','bulk_post_to_channel','bulk_post_chans') "
            "AND COALESCE((params->>'repeat_interval_min')::int, 0) > 0 "
            "AND (params->>'channel_ref' = ANY($2::text[]) OR EXISTS (SELECT 1 FROM jsonb_array_elements_text("
            "CASE WHEN jsonb_typeof(params->'channel_ids')='array' THEN params->'channel_ids' "
            "ELSE '[]'::jsonb END) AS e(v) WHERE e.v = ANY($2::text[])))",
            owner_id, [str(i) for i in ids])
    facts["can_create_channel"] = await _val(
        pool, "SELECT can_create_channel FROM account_capabilities WHERE account_id=$1", acc_id)
    return facts


async def _transport(pool, owner_id: int, proxy_id) -> str | None:
    """Как аккаунт выходит в сеть — тем же правилом, что строка «Прокси / IP» карточки.

    proxy — свой живой прокси, proxy_dead — свой, но не ответил, ipv6 — свой
    IPv6 владельца, shared — общий адрес, None — не прочитали.
    """
    if proxy_id is not None:
        alive = await _val(pool, "SELECT is_alive FROM user_proxies WHERE id=$1 AND owner_id=$2",
                           proxy_id, owner_id)
        return "proxy_dead" if alive is False else "proxy"
    try:
        from database.db import get_ipv6_subnet
        return "ipv6" if await get_ipv6_subnet(pool, owner_id) else "shared"
    except Exception as exc:  # noqa: BLE001
        log.debug("object_next: ipv6 failed (%s)", type(exc).__name__)
        return None


async def channel_facts(pool, owner_id: int, ch_id: int) -> dict | None:
    row = await pool.fetchrow(
        "SELECT type, COALESCE(members_count, 0) AS members, is_admin, is_creator, tg_blocked_at "
        "FROM managed_channels WHERE channel_id=$1 AND owner_id=$2", ch_id, owner_id)
    if not row:
        return None
    from services.mini_app_api import managed_channel_role
    facts: dict = {
        "type": row["type"],
        "members": int(row["members"]),
        "role": managed_channel_role(dict(row)),
        "blocked": row["tg_blocked_at"] is not None,
    }
    try:
        from services import channel_service
        stats = await channel_service.get_channel_stats(pool, ch_id, owner_id)
        facts["posts_published"] = int(stats.get("posts_published") or 0)
    except Exception as exc:  # noqa: BLE001
        log.debug("object_next: posts failed (%s)", type(exc).__name__)
        facts["posts_published"] = None
    facts["autopost"] = await _val(
        pool,
        "SELECT COUNT(*) FROM operation_queue WHERE owner_id=$1 "
        "AND status IN ('pending','scheduled','running','paused') "
        "AND op_type IN ('quick_post','mass_publish','bulk_post_to_channel','bulk_post_chans') "
        "AND COALESCE((params->>'repeat_interval_min')::int, 0) > 0 "
        "AND (params->'channel_ids' @> jsonb_build_array($2::bigint) OR params->>'channel_ref' = $2::text)",
        owner_id, ch_id)
    # Нет строки — администратор не заведён (False); упал запрос — неизвестно (None).
    facts["va_enabled"] = await _val(
        pool, "SELECT COALESCE(bool_or(enabled), false) FROM va_channel_admin "
        "WHERE owner_id=$1 AND channel_id=$2", owner_id, ch_id)
    return facts


async def bot_facts(pool, owner_id: int, bot_id: int) -> dict | None:
    row = await pool.fetchrow(
        "SELECT is_active, username, first_name FROM managed_bots "
        "WHERE bot_id=$1 AND added_by=$2 AND deleted_at IS NULL", bot_id, owner_id)
    if not row:
        return None
    name = "@" + row["username"] if row["username"] else (row["first_name"] or "Бот")
    return {
        "is_active": bool(row["is_active"]),
        "name": name,
        "subscribers": await _val(
            pool, "SELECT COUNT(*) FROM bot_users WHERE bot_id=$1 AND is_active=true", bot_id),
        "funnels": await _val(
            pool, "SELECT COUNT(*) FROM funnels WHERE bot_id=$1 AND is_active=true", bot_id),
        "sales_persona": await _val(
            pool, "SELECT EXISTS(SELECT 1 FROM bot_sales_personas WHERE owner_id=$1 AND bot_id=$2)",
            owner_id, bot_id),
        "broadcasts_30d": await _val(
            pool, "SELECT COUNT(*) FROM broadcasts WHERE bot_id=$1 "
            "AND created_at > NOW() - INTERVAL '30 days'", bot_id),
    }


async def steps_for(pool, owner_id: int, kind: str, obj_id: int) -> list[dict] | None:
    """Шаги объекта владельца; None — объекта у владельца нет."""
    if kind == "account":
        facts = await account_facts(pool, owner_id, obj_id)
        return None if facts is None else account_steps(obj_id, facts)
    if kind == "channel":
        facts = await channel_facts(pool, owner_id, obj_id)
        return None if facts is None else channel_steps(obj_id, facts)
    if kind == "bot":
        facts = await bot_facts(pool, owner_id, obj_id)
        return None if facts is None else bot_steps(obj_id, facts)
    return None

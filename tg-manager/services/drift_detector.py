"""
Drift Detector — периодически проверяет managed_channels на изменения
title / username / about и записывает дрейф в restriction_events.

Также сравнивает обнаруженные изменения с asset templates владельца
для определения: ожидаемый дрейф (по шаблону) или неожиданный.
"""

import asyncio
import json
import logging
import re

import asyncpg

from database import db
from services import account_manager
from services import account_status as _acc_status
from services import tg_block
from services import tg_block_watch

log = logging.getLogger(__name__)

_INTERVAL = 4 * 3600  # 4 часа, когда обновлять больше нечего
# Осталась очередь — ждать четыре часа нечего: карточки и так показывают
# позавчерашние числа. При 167 каналах и прежних 10 за круг полный обход
# занимал бы под трое суток, и владелец никогда не видел актуальных данных.
_INTERVAL_BACKLOG = 15 * 60
# Каналов за одну сессию аккаунта (GetFullChannel — чтение). Было 40 при общем
# потолке круга в 200 строк: у владельца с сотнями каналов полный обход
# растягивался на сутки, и блокировка канала Telegram становилась видна через
# столько же. Теперь круг берёт ВСЕ каналы, у которых подошёл срок, а аккаунт
# читает за подключение до 200 своих — темп внутри пачки прежний (_PAUSE_BETWEEN),
# FloodWait обрывает пачку, остаток добирает следующий круг через 15 минут.
_BATCH_SIZE = 200
# Сколько аккаунтов сверяют свои каналы одновременно. Каждый — своя сессия и
# свои каналы, общего ресурса у них нет; последовательный обход сотни аккаунтов
# по паре минут на каждый и был той самой «проверкой на сутки».
_PARALLEL_ACCOUNTS = 4
# Пауза между запросами к Telegram. Теперь её выдерживает сама
# account_manager.get_channels_full_info — сверка ходит пачкой, а не по одному
# каналу на подключение; здесь константа остаётся её настройкой.
_PAUSE_BETWEEN = 3.0

# Проверка живости. Ответы Telegram, которые значат «канала для этого аккаунта
# больше нет»: канал удалён, либо аккаунт забанен/исключён (Telegram отвечает
# на оба случая одним CHANNEL_PRIVATE). Сеть, флуд и «не нашли сущность» сюда
# не входят — они ничего не доказывают.
_GONE_ERRORS = frozenset({"ChannelPrivateError", "ChannelInvalidError"})
# Сколько кругов подряд канал обязан ответить «недоступен», прежде чем его
# уберут из работы. Одна ошибка — ещё не приговор.
_GONE_CONFIRM_CHECKS = 2


async def run(pool: asyncpg.Pool, bot) -> None:
    while True:
        backlog = False
        try:
            backlog = bool(await _check_all(pool, bot))
        except asyncio.CancelledError:
            raise
        except Exception:
            log.exception("drift_detector cycle error")
        await asyncio.sleep(_INTERVAL_BACKLOG if backlog else _INTERVAL)


async def _compare_with_templates(
    pool: asyncpg.Pool, owner_id: int, changes: dict
) -> dict:
    """Сравнивает обнаруженные изменения с шаблонами активов владельца.

    Returns:
        dict с ключами:
        - matched_templates: list[dict] — шаблоны, которые совпадают с изменениями
        - verdict: "template_match" | "partial_match" | "unexpected" | "no_templates"
    """
    result = {
        "matched_templates": [],
        "verdict": "no_templates",
    }

    # Fetch all channel and group templates for this owner
    templates = await pool.fetch(
        """SELECT id, name, template
           FROM asset_templates
           WHERE owner_id = $1
             AND asset_type IN ('channel', 'group')""",
        owner_id,
    )
    if not templates:
        return result

    result["verdict"] = "unexpected"
    matched = []

    for tpl in templates:
        params = tpl["template"] or {}
        if not isinstance(params, dict):
            try:
                params = json.loads(params)
            except (json.JSONDecodeError, TypeError):
                params = {}

        tpl_title = (params.get("title") or "").strip()
        tpl_username = (params.get("username") or "").strip()
        tpl_desc = (params.get("description") or "").strip()

        score = 0
        total = 0
        details = []

        # Check title match (supports placeholders like {{CITY}}, {{COUNTRY}})
        if "title" in changes and tpl_title:
            total += 1
            new_title = changes["title"]["new"]
            # Compare ignoring placeholders - check if pattern matches
            pattern = re.escape(tpl_title)
            pattern = pattern.replace(r"\{\{CITY\}\}", r".+")
            pattern = pattern.replace(r"\{\{COUNTRY\}\}", r".+")
            pattern = pattern.replace(r"\{\{CITY_SLUG\}\}", r"[a-z0-9_-]+")
            pattern = pattern.replace(r"\{\{INDEX\}\}", r"\d+")
            pattern = pattern.replace(r"\{\{\w+\}\}", r"\S+")
            if re.match(f"^{pattern}$", new_title):
                score += 1
                details.append(f"title ✅ (по шаблону «{tpl['name']}»)")

        if "username" in changes and tpl_username:
            total += 1
            new_username = changes["username"]["new"]
            pattern = re.escape(tpl_username)
            pattern = pattern.replace(r"\{\{CITY_SLUG\}\}", r"[a-z0-9_-]+")
            pattern = pattern.replace(r"\{\{CITY\}\}", r"\w+")
            pattern = pattern.replace(r"\{\{INDEX\}\}", r"\d+")
            pattern = pattern.replace(r"\{\{\w+\}\}", r"\S+")
            if re.match(f"^{pattern}$", new_username):
                score += 1
                details.append(f"username ✅ (по шаблону «{tpl['name']}»)")

        # Check about/description match
        if "about" in changes and tpl_desc:
            total += 1
            new_about = changes["about"]["new"]
            pattern = re.escape(tpl_desc)
            pattern = pattern.replace(r"\{\{CITY\}\}", r".+")
            pattern = pattern.replace(r"\{\{COUNTRY\}\}", r".+")
            pattern = pattern.replace(r"\{\{CITY_SLUG\}\}", r"[a-z0-9_-]+")
            pattern = pattern.replace(r"\{\{\w+\}\}", r"\S+")
            if re.match(f"^{pattern}$", new_about):
                score += 1
                details.append(f"about ✅ (по шаблону «{tpl['name']}»)")

        if total > 0 and score > 0:
            match_ratio = score / total
            matched.append(
                {
                    "template_id": tpl["id"],
                    "template_name": tpl["name"],
                    "score": score,
                    "total": total,
                    "ratio": match_ratio,
                    "details": details,
                }
            )

    if matched:
        best = max(matched, key=lambda m: m["ratio"])
        result["matched_templates"] = matched
        if len(matched) == 1 and best["ratio"] == 1.0:
            result["verdict"] = "template_match"
        elif best["ratio"] >= 0.5:
            result["verdict"] = "partial_match"

    return result


async def _fallback_account(pool: asyncpg.Pool, owner_id: int) -> asyncpg.Record | None:
    """Любая живая сессия владельца — на случай, если «родной» аккаунт канала умер.

    Канал принадлежит владельцу, а не той сессии, через которую его когда-то
    завели. Привязка к acc_id была жёсткой, и смерть одного аккаунта замораживала
    карточки всех его каналов навсегда.
    """
    try:
        return await pool.fetchrow(
            """SELECT * FROM tg_accounts
                WHERE owner_id=$1 AND is_active=true AND session_str IS NOT NULL
                  AND """ + _acc_status.sql_not_dead() + """
                ORDER BY COALESCE(trust_score,0) DESC, id
                LIMIT 1""",
            owner_id,
        )
    except Exception as e:
        log.debug("drift_detector: запасной аккаунт владельца %s не найден: %s", owner_id, e)
        return None


async def _stamp_checked(pool: asyncpg.Pool, ids: list) -> None:
    """Пометить каналы осмотренными, ничего в них не меняя.

    Нужна, когда обновить карточку нечем: без отметки такие строки выбираются
    каждым циклом и вытесняют из выборки те, которые обновить МОЖНО.
    """
    if not ids:
        return
    try:
        await pool.execute(
            "UPDATE managed_channels SET last_drift_check=now() WHERE id = ANY($1::int[])",
            list(ids),
        )
    except Exception as e:
        log.debug("drift_detector: отметка осмотра не записана: %s", e)


async def _reset_gone(pool: asyncpg.Pool, ids: list) -> None:
    """Канал ответил — счётчик «недоступен подряд» обнуляется.

    tg_seen_at — время НАСТОЯЩЕГО ответа. last_drift_check для этого не годится:
    `_stamp_checked` ставит его и тогда, когда проверить было некому.
    """
    if not ids:
        return
    try:
        await pool.execute(
            "UPDATE managed_channels SET gone_streak=0, tg_seen_at=now() "
            "WHERE id = ANY($1::int[])",
            list(ids),
        )
    except Exception as e:
        log.debug("drift_detector: счётчик недоступности не сброшен: %s", e)


async def _note_gone(pool: asyncpg.Pool, bot, owner_id: int, candidates: list) -> int:
    """Канал ответил «недоступен». Подтверждённый — убрать из работы.

    Убирается так же, как при удалении владельцем (строка managed_channels
    уходит, причина остаётся в removed_channels), только с reason='gone': такой
    канал вернёт любой импорт, в котором он снова найдётся в диалогах.
    Возвращает число убранных.
    """
    removed = 0
    for ch, etype in candidates:
        try:
            streak = await pool.fetchval(
                "UPDATE managed_channels SET gone_streak = gone_streak + 1 "
                "WHERE id=$1 RETURNING gone_streak",
                ch["id"],
            )
        except Exception as e:
            log.debug("drift_detector: счётчик недоступности не записан: %s", e)
            continue
        if int(streak or 0) < _GONE_CONFIRM_CHECKS:
            continue
        detail = ("Канал удалён в Telegram или аккаунт потерял к нему доступ"
                  f" (бан или исключение). Ответ Telegram: {etype}.")
        try:
            ok = await db.remove_managed_channel(
                pool, owner_id, int(ch["channel_id"]),
                reason=db.REMOVED_GONE, detail=detail)
        except Exception as e:
            log.warning("drift_detector: недоступный канал %s не убран: %s",
                        ch["channel_id"], e)
            continue
        if not ok:
            continue
        removed += 1
        name = ch["title"] or (f"@{ch['username']}" if ch["username"] else f"#{ch['channel_id']}")
        log.info("drift_detector: канал %s владельца %s недоступен (%s) — убран из работы",
                 ch["channel_id"], owner_id, etype)
        try:
            await db.notify_if_enabled(
                pool, bot, owner_id, "restriction",
                f"🗑 <b>Канал недоступен и убран из работы</b>\n\n"
                f"<b>{_html_escape(name)}</b> — удалён в Telegram или аккаунт "
                f"потерял к нему доступ (бан или исключение). Рассылки, публикации "
                f"и администратор канала его больше не берут.\n\n"
                f"Если это ошибка — верните канал в мини-аппе: «Каналы» → "
                f"«🗑 Удалённые и недоступные».",
                dedup_key=f"channel_gone:{owner_id}:{ch['channel_id']}",
            )
        except Exception:
            log.debug("drift_detector: уведомление о канале %s не ушло", ch["channel_id"])
    return removed


def _channel_name(ch) -> str:
    return (ch["title"] or (f"@{ch['username']}" if ch["username"] else "")
            or f"#{ch['channel_id']}")


async def _announce_blocks(pool, bot, newly_blocked: dict, unblocked: dict,
                           touched_owners: set) -> None:
    """Сказать владельцам о блокировках этого круга.

    Несколько блокировок разом — это волна (или сбой Telegram), и десяток
    одиночных уведомлений её только прячет: тогда говорит одно сводное
    (tg_block_watch.check_wave). Одиночное — когда упал один-два канала.
    """
    for owner_id, items in newly_blocked.items():
        if len(items) >= tg_block.WAVE_MIN_RESOURCES:
            continue
        for ch, reason in items:
            try:
                await db.notify_if_enabled(
                    pool, bot, owner_id, "restriction",
                    tg_block.build_channel_alert(_channel_name(ch), reason),
                    dedup_key=f"channel_tg_blocked:{owner_id}:{ch['channel_id']}")
            except Exception:
                log.debug("drift_detector: уведомление о блокировке %s не ушло",
                          ch["channel_id"])
    for owner_id, items in unblocked.items():
        for ch in items:
            try:
                await db.notify_if_enabled(
                    pool, bot, owner_id, "restriction",
                    tg_block.build_unblock_alert(_channel_name(ch)),
                    dedup_key=f"channel_tg_unblocked:{owner_id}:{ch['channel_id']}",
                    # Хорошая новость без действия — только лента.
                    miniapp_feed_only=True)
            except Exception:
                log.debug("drift_detector: уведомление о разблокировке %s не ушло",
                          ch["channel_id"])
    for owner_id in set(newly_blocked) | set(touched_owners):
        try:
            await tg_block_watch.check_wave(pool, bot, owner_id)
        except Exception:
            log.exception("drift_detector: проверка волны владельца %s упала", owner_id)


def _html_escape(text) -> str:
    return (str(text or "").replace("&", "&amp;")
            .replace("<", "&lt;").replace(">", "&gt;"))


async def _check_all(pool: asyncpg.Pool, bot) -> bool:
    """Один круг обновления карточек. True — очередь не разобрана до конца.

    Возвращаемое значение решает, ждать ли четыре часа: пока очередь есть,
    ждать нечего — карточки показывают устаревшие числа.
    """
    # Channels not checked in last 3 hours (give margin before 4h interval)
    rows = await pool.fetch(
        """SELECT mc.id, mc.owner_id, mc.acc_id, mc.channel_id,
                  mc.title, mc.username, mc.about, mc.access_hash,
                  mc.tg_blocked_at
           FROM managed_channels mc
           WHERE mc.last_drift_check IS NULL
              OR mc.last_drift_check < now() - INTERVAL '3 hours'
           ORDER BY mc.owner_id, mc.acc_id"""
    )
    if not rows:
        log.debug("drift_detector: nothing to check")
        return False

    log.info("drift_detector: checking %d channels", len(rows))
    # Сколько строк круг не успел взять: группа режется по _BATCH_SIZE, и
    # остаток — это честная очередь, а не «всё обновлено».
    backlog = False

    # Group by (owner_id, acc_id) to minimise sessions opened
    # Блокировки Telegram собираются по владельцам за ВЕСЬ круг: каналы одного
    # владельца идут разными группами (по аккаунтам), а решение «волна или
    # одиночные уведомления» принимается по владельцу целиком.
    newly_blocked: dict[int, list] = {}
    unblocked: dict[int, list] = {}
    touched_owners: set[int] = set()

    groups: dict[tuple, list] = {}
    for r in rows:
        key = (r["owner_id"], r["acc_id"])
        groups.setdefault(key, []).append(r)

    sem = asyncio.Semaphore(_PARALLEL_ACCOUNTS)

    async def _one(owner_id, acc_id, channels) -> None:
        async with sem:
            await _check_group(owner_id, acc_id, channels)

    async def _check_group(owner_id, acc_id, channels) -> None:
        nonlocal backlog
        # owner_id в условии — не придирка: acc_id берётся из managed_channels, и
        # если он когда-нибудь разойдётся с владельцем канала (перенос канала,
        # правка строки руками, баг в заведении), цикл подключился бы ЧУЖОЙ
        # сессией — один владелец ходил бы в Telegram аккаунтом другого. Запасной
        # аккаунт ниже уже выбирается строго по owner_id, то есть замысел именно
        # такой; закрываем и основной путь.
        acc = await pool.fetchrow(
            "SELECT * FROM tg_accounts WHERE id=$1 AND owner_id=$2 AND is_active=true "
            "AND session_str IS NOT NULL AND COALESCE(in_operation, FALSE) = FALSE",
            acc_id, owner_id,
        )
        if not acc:
            # Аккаунт, которым канал заводили, умер (бан, выключен, сессия
            # вычищена). Раньше здесь стоял `continue` — и это была главная
            # причина «данные не обновляются, сколько ни проси»:
            #
            #   • эти каналы НЕ обновлялись никогда;
            #   • им не проставлялся last_drift_check, поэтому следующий цикл
            #     выбирал их СНОВА — и так вечно;
            #   • выборка ограничена 200 строками, и застрявшие занимали её
            #     целиком, вытесняя живые каналы. Один забаненный аккаунт
            #     останавливал обновление ВСЕГО списка владельца.
            #
            # Канал принадлежит владельцу, а не конкретной сессии: берём любой
            # живой аккаунт этого же владельца.
            acc = await _fallback_account(pool, owner_id)
            if not acc:
                # Живых сессий у владельца нет вовсе — обновлять нечем. Но
                # отметку ставим, иначе эти строки навсегда забьют очередь.
                await _stamp_checked(pool, [c["id"] for c in channels])
                log.info(
                    "drift_detector: у владельца %s нет живых сессий — %d каналов "
                    "отложены до следующего круга", owner_id, len(channels),
                )
                return
            log.info(
                "drift_detector: аккаунт %s недоступен — %d каналов владельца %s "
                "обновляем аккаунтом %s", acc_id, len(channels), owner_id, acc["id"],
            )
        acc_dict = dict(acc)
        # Живость канала проверяем только «родной» сессией: у запасного
        # аккаунта доступа к приватному каналу может не быть изначально, и его
        # отказ ничего не говорит о самом канале.
        _native = int(acc_dict["id"]) == int(acc_id)

        if len(channels) > _BATCH_SIZE:
            backlog = True

        # Живая сессия аккаунта — тот же живой ресурс, что и у операций/прогрева.
        # Без атомарного захвата цикл дрейфа мог бы коннектиться к аккаунту
        # РОВНО тогда, когда его держит операция — два коннекта на одном
        # auth-key = AUTH_KEY_DUPLICATED. Фильтр in_operation в SQL выше не
        # закрывает гонку (TOCTOU), только try_claim_account это делает.
        #
        # Захватываем ИМЕННО ту сессию, которой будем подключаться: при мёртвом
        # «родном» аккаунте это запасной аккаунт владельца, и acc_id указывал бы
        # на чужую строку — захват не защитил бы ничего.
        _use_acc_id = int(acc_dict["id"])
        from services import op_worker
        if not await op_worker.try_claim_account(_use_acc_id):
            # Аккаунт сейчас занят операцией (или запасной аккаунт уже сверяет
            # другую пачку этого владельца). Отметку НЕ ставим: канал не
            # осмотрен, пусть его возьмёт следующий круг.
            backlog = True
            return

        # Отметки осмотра собираем и пишем ОДНИМ запросом на пачку (ниже, в
        # finally): по строке это был отдельный round-trip на каждый канал —
        # до _BATCH_SIZE лишних обращений к базе за группу, причём в цикле,
        # который и без того держит захваченную сессию аккаунта.
        _seen: list = []
        _alive: list = []
        _gone: list = []
        _blocked: list = []     # (строка канала, причина) — закрыт Telegram
        _clear: list = []       # ответил без блокировки — снять отметку, если была
        _partial: dict = {}     # {channel_id: причина} — ограничен на отдельных платформах
        try:
            # Карточки всей пачки — за ОДНО подключение и с одним обходом
            # диалогов. Раньше здесь был get_full_channel_info на каждый канал:
            # это, во-первых, 40 подключений сессии подряд за круг, а во-вторых
            # — он искал канал голым get_entity(id), без access_hash и без
            # @username, которые тут же лежат в выборке. Для свежего клиента это
            # почти гарантированный провал: возвращался None, ставилась отметка
            # осмотра, и карточка не менялась НИКОГДА.
            _batch = channels[:_BATCH_SIZE]
            _errs: dict = {}
            _restr: dict = {}
            try:
                _infos = await account_manager.get_channels_full_info(
                    acc_dict["session_str"],
                    [c["channel_id"] for c in _batch],
                    _acc=acc_dict,
                    pause=_PAUSE_BETWEEN,
                    limit=_BATCH_SIZE,
                    errors=_errs,
                    restrictions=_restr,
                    known_hashes=({int(c["channel_id"]): int(c["access_hash"] or 0)
                                   for c in _batch if c["access_hash"]}
                                  if _native else None),
                )
            except Exception as e:
                log.warning("drift_detector: карточки пачки не прочитаны: %s", e)
                _infos = {}

            for ch in _batch:
                info = _infos.get(int(ch["channel_id"]))

                # Осмотрен — независимо от того, удалось ли прочитать карточку.
                _seen.append(ch["id"])

                if not info:
                    # Карточку не прочитали, но обход диалогов видел канал с
                    # флагом блокировки — это блокировка Telegram, а не «канал
                    # удалён/доступ потерян»: убирать его из списка нельзя.
                    _r = _restr.get(account_manager._normalize_channel_id(ch["channel_id"]))
                    _v = (tg_block.block_verdict(_r.get("restricted"),
                                                 _r.get("restriction_reasons"))
                          if _r else None)
                    if _v and _v["blocked"]:
                        _blocked.append((ch, _v["reason"]))
                        continue
                    _etype = _errs.get(int(ch["channel_id"]))
                    if _native and _etype in _GONE_ERRORS:
                        _gone.append((ch, _etype))
                    continue
                _alive.append(ch["id"])

                # Канал ответил — но ответ ещё не значит «жив». Заблокированный
                # за нарушение правил канал отдаёт карточку с флагом restricted:
                # именно так он и проходил сверку «живым».
                _v = tg_block.block_verdict(info.get("restricted"),
                                            info.get("restriction_reasons"))
                if _v["blocked"]:
                    _blocked.append((ch, _v["reason"]))
                else:
                    _clear.append(ch)
                    if _v["partial"]:
                        # Ограничен только на части платформ (например, iOS):
                        # из работы не убираем, но владелец это видит.
                        _partial[int(ch["channel_id"])] = _v["reason"]

                new_title = (info.get("title") or "").strip()
                new_username = (info.get("username") or "").strip()
                new_about = (info.get("about") or "").strip()

                old_title = (ch["title"] or "").strip()
                old_username = (ch["username"] or "").strip()
                old_about = (ch["about"] or "").strip()

                # Карточка приводится к текущему состоянию Telegram НА КАЖДОМ удачном
                # опросе, а не только когда сработал дрейф. Раньше запись жила внутри
                # `if changes:` и требовала, чтобы старое значение было непустым:
                # канал, переименованный не через Infragram, оставался в списке под
                # прежним именем, снятая ссылка висела вечно, а members_count не писал
                # никто вообще — отсюда «0 участников» у всех каналов.
                #
                # Ноль участников от Telegram означает «не сказали», а не «никого нет»,
                # поэтому известное число нулём не затирается. Пустой username, наоборот,
                # затирает: ссылку могли снять, и это правда.
                await pool.execute(
                    "UPDATE managed_channels SET "
                    "  title         = COALESCE($2, title), "
                    "  username      = $3, "
                    "  members_count = COALESCE($4, members_count) "
                    "WHERE id=$1",
                    ch["id"],
                    new_title or None,
                    new_username,
                    int(info.get("members_count") or 0) or None,
                )

                changes: dict = {}
                if old_title and new_title and new_title != old_title:
                    changes["title"] = {"old": old_title, "new": new_title}
                if old_username and new_username and new_username != old_username:
                    changes["username"] = {"old": old_username, "new": new_username}
                if old_about and new_about and new_about != old_about:
                    changes["about"] = {
                        "old": old_about[:200],
                        "new": new_about[:200],
                    }

                if changes:
                    log.info(
                        "drift_detector: channel %d changed — %s",
                        ch["channel_id"],
                        list(changes),
                    )

                    # Compare with templates
                    tpl_result = await _compare_with_templates(pool, owner_id, changes)
                    verdict = tpl_result["verdict"]
                    if verdict == "template_match":
                        severity = "info"
                    elif verdict == "partial_match":
                        severity = "warning"
                    else:
                        severity = "warning" if len(changes) > 1 else "info"

                    await pool.execute(
                        "INSERT INTO restriction_events"
                        "(owner_id, event_type, severity, details) "
                        "VALUES ($1, 'drift_detected', $2, $3)",
                        owner_id,
                        severity,
                        json.dumps(
                            {
                                "channel_id": ch["channel_id"],
                                "channel_title": old_title or new_title,
                                "changes": changes,
                                "template_verdict": verdict,
                                "matched_templates": [
                                    {"name": m["template_name"], "ratio": m["ratio"]}
                                    for m in tpl_result["matched_templates"]
                                ],
                            },
                            ensure_ascii=False,
                        ),
                    )
                    # title/username уже записаны выше — здесь остаётся описание.
                    await pool.execute(
                        "UPDATE managed_channels SET about=$2 WHERE id=$1",
                        ch["id"], new_about,
                    )
                    # Notify owner
                    ch_name = old_title or new_title or f"#{ch['channel_id']}"
                    change_lines = []
                    for field, diff in changes.items():
                        change_lines.append(
                            f"  <b>{field}</b>: «{diff['old']}» → «{diff['new']}»"
                        )

                    # Template verdict header
                    if verdict == "template_match":
                        header = "✅ <b>Дрейф канала (по шаблону)</b>"
                        tpl_note = (
                            "\n\n🟢 Изменения соответствуют шаблону «"
                            + tpl_result["matched_templates"][0]["name"]
                            + "» — <i>ожидаемо</i>"
                        )
                    elif verdict == "partial_match":
                        header = "⚠️ <b>Дрейф канала (частичное совпадение)</b>"
                        tpl_names = ", ".join(
                            f"«{m['template_name']}»"
                            for m in tpl_result["matched_templates"]
                        )
                        tpl_note = f"\n\n🟡 Частично совпадает с шаблонами: {tpl_names}"
                    elif verdict == "unexpected":
                        header = "🔴 <b>Неожиданный дрейф канала</b>"
                        tpl_note = (
                            "\n\n🔴 Не соответствует ни одному шаблону — <i>проверьте!</i>"
                        )
                    else:
                        header = "⚠️ <b>Дрейф канала</b>"
                        tpl_note = ""

                    msg = (
                        f"{header}\n\n"
                        f"<b>{ch_name}</b> изменился:\n"
                        + "\n".join(change_lines)
                        + tpl_note
                    )
                    # В Telegram — только неожиданная смена (не похожа ни на
                    # один шаблон: возможен чужой доступ к каналу). Смена по
                    # шаблону или частичная — ожидаемая работа, её место в
                    # ленте мини-аппа. Свой ключ на канал: иначе изменения
                    # разных каналов делили бы один слот анти-спама.
                    await db.notify_if_enabled(
                        pool, bot, owner_id, "restriction", msg,
                        dedup_key=f"drift:{ch['id']}",
                        miniapp_feed_only=(verdict != "unexpected"))
                elif not old_about and new_about:
                    # First-time about capture — just store it silently
                    await pool.execute(
                        "UPDATE managed_channels SET about=$2 WHERE id=$1",
                        ch["id"],
                        new_about,
                    )

        finally:
            # Отметка — в finally: при исключении посреди пачки осмотренные
            # строки иначе остались бы без отметки и забрали бы выборку
            # следующего круга себе.
            await _stamp_checked(pool, _seen)
            await _reset_gone(pool, _alive)
            for ch, reason in _blocked:
                if await tg_block_watch.mark_channel_blocked(
                        pool, owner_id, int(ch["channel_id"]), reason):
                    newly_blocked.setdefault(owner_id, []).append((ch, reason))
                    log.warning("drift_detector: канал %s владельца %s заблокирован "
                                "Telegram (%s)", ch["channel_id"], owner_id, reason)
            await tg_block_watch.sync_partial(
                pool, owner_id, _partial,
                [int(c["channel_id"]) for c in _clear
                 if int(c["channel_id"]) not in _partial])
            for ch in _clear:
                if ch.get("tg_blocked_at") and await tg_block_watch.clear_channel_blocked(
                        pool, owner_id, int(ch["channel_id"])):
                    unblocked.setdefault(owner_id, []).append(ch)
            if _gone:
                if await _note_gone(pool, bot, owner_id, _gone):
                    touched_owners.add(owner_id)
            # Освобождаем ту же сессию, что захватывали выше (при мёртвом
            # «родном» аккаунте это запасной — acc_id указывал бы на чужую).
            await op_worker.release_accounts([_use_acc_id])

    results = await asyncio.gather(
        *(_one(o, a, chs) for (o, a), chs in groups.items()), return_exceptions=True)
    for res in results:
        if isinstance(res, asyncio.CancelledError):
            raise res
        if isinstance(res, BaseException):
            log.error("drift_detector: пачка аккаунта упала: %r", res)
            backlog = True

    await _announce_blocks(pool, bot, newly_blocked, unblocked, touched_owners)
    return backlog

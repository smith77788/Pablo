"""Исполнители семейства «контент»: клонер контента, ИИ-комментарии, ниши и рост, адаптация клона.

Перенесено из services/op_worker.py без изменений логики (R7). Общие помощники
ядра берутся как _w.<имя> во время вызова, поэтому подмены в тестах
(monkeypatch op_worker.X) действуют как раньше.
"""
from __future__ import annotations

import aiohttp
import asyncio
import asyncpg
import json
import random

from services import outcome_codes as _outcomes


async def _exec_content_clone(
    pool: asyncpg.Pool,
    bot,
    op_id: int,
    owner_id: int,
    params: dict,
) -> dict:
    """Клонирует сообщения из канала-источника в список каналов-целей."""
    from services import clone_rules
    from services.content_cloner_engine import clone_to_channel, get_last_msg_ids

    source_ref: str = params.get("source_ref", "")
    target_refs: list[str] = params.get("target_refs", [])
    mode: str = params.get("mode", "forward")       # forward | copy
    msg_ids: list[int] = params.get("msg_ids", [])
    msg_count: int = int(params.get("msg_count", 10))
    account_ids: list[int] = params.get("account_ids", [])

    if not source_ref or not target_refs:
        return {"status": "failed", "summary": "⚠️ Не указан источник или цели"}
    # Правила клонирования (R9): замены, своя ссылка, пропуск, тема, перевод.
    try:
        rules = clone_rules.normalize_rules(params.get("rules"))
    except clone_rules.CloneRulesError as exc:
        return {"status": "failed", "summary": f"⚠️ {exc}"}
    if rules and mode != "copy":
        return {"status": "failed",
                "summary": "⚠️ Правила клонирования работают только при копировании"}
    translate = (clone_rules.make_translator(owner_id)
                 if rules.get("translate_to") else None)
    rule_skipped = 0

    accounts = await _w.resource_selector.select_all_active(
        pool, owner_id, include_ids=[int(_i) for _i in account_ids], min_trust_score=0.0)
    if not accounts:
        return {"status": "failed", "summary": "⚠️ Нет доступных аккаунтов"}

    # Захват под живые сессии: без него операция подключала бы аккаунты,
    # которые в этот момент ведут другую операцию или прогрев — две сессии
    # на одном auth-key дают AUTH_KEY_DUPLICATED и убивают сессию.
    # Освобождение — централизованно в finally _run_op_task по op_id.
    accounts = await _w._claim_available_accounts(op_id, accounts, owner_id)
    if not accounts:
        return {"status": "requeue",
                "summary": "⏳ Все аккаунты заняты другими операциями — попробуйте позже"}

    # Anti-detection (#7): отсеять аккаунты в карантине ПЕРЕД клонированием —
    # действие с флагнутого (флуд/ограничение) аккаунта = быстрый бан. Общий
    # гейт, fail-open (все в карантине → не обнуляем op, берём исходный список).
    accounts, _ = await _w._filter_quarantined_accounts(pool, op_id, accounts)

    acc = dict(accounts[0])

    # Если msg_ids не переданы — получаем последние msg_count сообщений
    if not msg_ids:
        msg_ids = await get_last_msg_ids(acc["session_str"], acc, source_ref, msg_count)
    if not msg_ids:
        return {"status": "failed", "summary": "⚠️ Не удалось получить сообщения источника"}

    total = len(target_refs)
    await _w._safe_execute(
            pool,
        "UPDATE operation_queue SET total_items=$1, done_items=0 WHERE id=$2",
        total, op_id,
    )

    ok_count = 0
    fail_count = 0
    skip_count = 0
    cloned_to: list[str] = []

    # Журнал по целям. Без него повтор клонировал содержимое ВТОРОЙ раз в
    # каналы, которые его уже получили. Причём повтор здесь не редкость, а
    # штатный ход: на FloodWait исполнитель сам возвращает 'requeue' с задержкой
    # (см. ниже), и следующий прогон начинал список сначала — половина каналов
    # получала дубль постов.
    async def _log_tgt(step: int, key: str, ok: bool, msg: str = "") -> None:
        await _w._journal_write(
            pool,
            "INSERT INTO operation_log(op_id, step_num, target, status, message, outcome) "
            "VALUES($1,$2,$3,$4,$5,$6)",
            op_id, step, key, "ok" if ok else "error", (_jm := msg or None), _outcomes.infer("ok" if ok else "error", _jm),
            log_ctx=f"[content_clone_log op={op_id}]",
        )

    _already = await _w.completed_targets(pool, op_id)
    if _already:
        _w.log.info("content_clone op=%d: повтор — %d целей уже получили содержимое",
                 op_id, len(_already))

    for idx, target_ref in enumerate(target_refs, 1):
        if await _w._is_cancelled(pool, op_id):
            return {"status": "cancelled", "summary": f"Отменено на {idx - 1}/{total}"}
        if str(target_ref) in _already:
            # Работа сделана прошлым прогоном: счётчик не должен проседать
            # только потому, что сделал её не этот прогон.
            ok_count += 1
            skip_count += 1
            cloned_to.append(target_ref)
            await _w._safe_execute(
                pool, "UPDATE operation_queue SET done_items=done_items+1 WHERE id=$1",
                op_id)
            continue
        try:
            res = await clone_to_channel(
                acc["session_str"], acc, source_ref, target_ref, msg_ids, mode,
                rules=rules, translate=translate,
            )
            rule_skipped += int(res.get("skipped") or 0)
            # Все посты пропущены правилом — цель не сломана, слать было нечего.
            if res["ok"] > 0 or (res.get("skipped") and not res["fail"]):
                ok_count += 1
                cloned_to.append(target_ref)
                await _log_tgt(idx, str(target_ref), True)
            else:
                fail_count += 1
                await _log_tgt(idx, str(target_ref), False,
                               "; ".join(str(e) for e in (res.get("errors") or [])[:2]))
                _w.log.warning(
                    "content_clone op=%d target=%s: ok=0 errors=%s",
                    op_id, target_ref, res["errors"][:2],
                )
            # Аккаунт упёрся во флуд — идти следующей целью ТЕМ ЖЕ аккаунтом
            # значит гарантированно получить флуд снова и приблизить бан.
            # Ставим cooldown и либо откладываем операцию, либо останавливаемся.
            _fw = int(res.get("flood_wait") or 0)
            if _fw or res.get("peer_flood"):
                try:
                    from services.flood_engine import record_flood

                    await record_flood(
                        pool, acc["id"], _fw or 3600, "content_clone", op_id)
                except Exception:
                    _w.log_exc_swallow(_w.log, "content_clone: record_flood failed")
                if res.get("peer_flood"):
                    return {
                        "status": "failed",
                        "ok": ok_count,
                        "failed": fail_count + (total - idx),
                        "summary": (
                            f"🚫 Аккаунт ограничен Telegram (флуд-ограничение) на {idx}/{total}.\n"
                            f"✅ Успели: {ok_count}"
                        ),
                    }
                if _fw > _w._FLOOD_INLINE_MAX_S:
                    # Тот же контракт, что у остальных исполнителей: откладывает
                    # операцию сам _run_op_task по defer_s, освобождая слот и флот.
                    return {
                        "status": "requeue",
                        "defer_s": _fw,
                        "reason": f"content_clone: FloodWait {_fw}s на {idx}/{total}",
                    }
                await _w.bounded_flood_sleep(_fw, "content_clone",
                                          pool=pool, op_id=op_id)
        except Exception as exc:
            _w.log.warning("content_clone op=%d target=%s: %s", op_id, target_ref, exc)
            fail_count += 1
            await _log_tgt(idx, str(target_ref), False, str(exc)[:200])

        await _w._safe_execute(
                pool,"UPDATE operation_queue SET done_items=done_items+1 WHERE id=$1", op_id)
        if idx < total:
            # межцелевой темп под губернатором (давление флота тормозит)
            await asyncio.sleep(await _w._governed_delay(pool, owner_id, 1.5))

    mode_label = "Пересылка" if mode == "forward" else "Копирование"
    summary = (
        f"📋 {mode_label} из {source_ref}\n"
        f"📨 Сообщений: {len(msg_ids)} → {total} {_w.plural(total, 'канал', 'канала', 'каналов')}\n"
        f"✅ Успешно: {ok_count}"
        # Пропущенные называем прямо: иначе повтор выглядит мгновенным успехом,
        # и непонятно, отправилось что-то заново или нет.
        + (f" (из них {skip_count} уже получили в прошлый раз)" if skip_count else "")
        + (f"\n🚫 Постов пропущено по правилу (есть ссылка): {rule_skipped}"
           if rule_skipped else "")
        + (f"\n⚠️ Ошибок: {fail_count}" if fail_count else "")
    )
    return {
        "status": "done",
        "ok": ok_count,
        "failed": fail_count,
        "cloned_to": cloned_to[:50],
        "summary": summary,
    }


async def _exec_ai_comment(
    pool: asyncpg.Pool, bot: _w.Bot, op_id: int, owner_id: int, params: dict
) -> dict:
    """AI Commenting: под каждым целевым каналом (его группой обсуждений) постит
    контекстный AI-комментарий к недавнему посту. Round-robin по аккаунтам,
    задержки, обработка FloodWait, content_safety-гард на нишу.
    params: {channels: [ref...], niche, tone, acc_count} + настройки
    `growth_agent_settings.comment_settings` (posts_per_channel, post_pick,
    max_post_age_hours, length, extra_instruction, join_discussion,
    skip_commented). Отсутствующее = прежнее поведение.

    Повтор под тем же ПОСТОМ закрыт таблицей `ai_comment_posts`: отметка
    ставится до отправки и переживает операцию, то есть второй запуск по тем
    же каналам не пишет второй комментарий под тот же пост.
    """
    from services import ai_comment_engine, account_manager, content_safety, persona_voice
    from services.growth_agent_settings import comment_settings
    from services import account_clearance as _clear

    channels = [str(c).strip() for c in (params.get("channels") or []) if str(c).strip()]
    niche = (params.get("niche") or "").strip()
    tone = (params.get("tone") or "neutral").strip()
    cfg = comment_settings(params)
    acc_count = cfg["acc_count"]
    if not channels:
        return {"status": "failed", "summary": "⚠️ Не указаны каналы"}

    from services import spintax_ai
    if spintax_ai.unavailable_reason():
        # До аккаунтов: иначе они вступали бы в чаты, чтобы ничего не написать.
        return {"status": "failed", "summary": "⚠️ " + spintax_ai.unavailable_reason()}

    # Гард безопасности контента (ниша — единственный пользовательский текст;
    # сам коммент генерит LLM под постом, но нишу проверяем как контекст-инструкцию).
    verdict = await content_safety.enforce(
        pool, owner_id, niche or "comment", cfg["extra_instruction"], surface="ai_comment")
    if verdict.blocked:
        return {"status": "failed", "summary":
                "⚠️ Контент заблокирован политикой платформы\n"
                f"Причина: {content_safety.explain_safe(verdict.rule)} (правило {verdict.rule})"}

    accounts = await _w.resource_selector.select_all_active(
        pool, owner_id, action_type="comment", respect_cooldown=True, op_class="group_message")
    if not accounts:
        return {"status": "failed", "summary": await _w._no_accounts_summary(
            pool, owner_id, "group_message", None)}

    # Захват под живые сессии: без него операция подключала бы аккаунты,
    # которые в этот момент ведут другую операцию или прогрев — две сессии
    # на одном auth-key дают AUTH_KEY_DUPLICATED и убивают сессию.
    # Освобождение — централизованно в finally _run_op_task по op_id.
    accounts = await _w._claim_available_accounts(op_id, accounts, owner_id)
    if not accounts:
        return {"status": "requeue",
                "summary": "⏳ Все аккаунты заняты другими операциями — попробуйте позже"}
    # Риск-пульс: коммент в канал с флагнутого аккаунта = быстрый бан (fail-open).
    accounts, _ = await _w._filter_quarantined_accounts(pool, op_id, accounts)
    accounts = accounts[:acc_count]

    channels = channels[:50]  # потолок против гигантских прогонов

    # Идемпотентность повтора. Повтор — и автоматический (_maybe_requeue после
    # сетевой ошибки, сброс зависшей операции, воскрешение после перезапуска
    # воркера), и ручной — запускает исполнителя заново с done_items=0, и тот
    # проходит ВЕСЬ список каналов сначала. Для комментинга это второй
    # AI-комментарий под тем же каналом: в обсуждении появляется пара похожих
    # реплик от аккаунтов одного владельца — самая заметная подпись накрутки,
    # а для аккаунта это лишнее действие в канале, где он уже отметился.
    _already_commented = await _w.completed_targets(pool, op_id)
    if _already_commented:
        _w.log.info("ai_comment op=%d: повтор — под %d каналами комментарий уже есть, пропускаем",
                 op_id, len(_already_commented))

    async def _mark_post(channel_id: int, post_id: int) -> bool:
        """Отметка поста — цена комментария. Не легла — комментария нет."""
        res = await _w._safe_execute(
            pool,
            "INSERT INTO ai_comment_posts(owner_id, channel_id, post_id, op_id) "
            "VALUES($1,$2,$3,$4) ON CONFLICT (owner_id, channel_id, post_id) DO NOTHING",
            owner_id, channel_id, post_id, op_id,
            log_ctx=f"[ai_comment_mark op={op_id}]")
        if res == "ERROR":
            return False  # отметка не легла — комментария не будет
        inserted = str(res or "").endswith(" 1")
        return inserted or not cfg["skip_commented"]

    ok_count, fail_count, comments_total = 0, 0, 0
    total = len(channels)
    for idx, ref in enumerate(channels, 1):
        if await _w._is_cancelled(pool, op_id):
            break
        if ref in _already_commented:
            # Работа сделана прошлым прогоном — счётчик не должен проседать
            # только потому, что сделал её не этот прогон.
            ok_count += 1
            await _w._safe_execute(
                pool, "UPDATE operation_queue SET done_items=done_items+1 WHERE id=$1", op_id)
            continue
        acc = accounts[idx % len(accounts)]
        try:
            # Персона аккаунта (экран «Профили → Персоны») задаёт голос
            # комментария: без неё весь флот пишет одним голосом. Голос несёт
            # и память персоны — что она уже говорила о себе — и после модели
            # доводит её манеру, а повтор сказанного не отправляет.
            _voice = await persona_voice.load(pool, int(acc["id"]))
            _persona = _voice.prompt
            res = await ai_comment_engine.post_ai_comment(
                acc["session_str"], dict(acc), ref, niche=niche, tone=tone,
                posts=cfg["posts_per_channel"], pick=cfg["post_pick"],
                max_age_hours=cfg["max_post_age_hours"], length=cfg["length"],
                extra_instruction=cfg["extra_instruction"],
                join_discussion=cfg["join_discussion"], mark=_mark_post,
                persona=_persona,
                polish=lambda t, _v=_voice: persona_voice.polish(t, _v))
            for _c in res.get("comments") or []:
                await persona_voice.remember(pool, _voice, "comment", _c.get("text") or "",
                                             entity=str(ref), owner_id=owner_id)
            if res.get("ok"):
                ok_count += 1
                comments_total += len(res.get("comments") or []) or 1
                # _safe_execute, а не pool.execute: комментарий уже опубликован,
                # и ронять операцию из-за сбоя записи в журнал нельзя. Ценой
                # служит возможный повтор по этому каналу при возобновлении —
                # это дешевле сорванной операции.
                await _w._journal_done(
                    pool,
                    op_id,
                    idx,
                    ref,
                    (res.get("comment") or "")[:200], acc_id=acc["id"])
            else:
                fail_count += 1
                err = (res.get("error") or "")
                await _w._journal_write(
                    pool,
                    "INSERT INTO operation_log(op_id, step_num, target, status, message, acc_id, outcome) "
                    "VALUES($1,$2,$3,'error',$4,$5,$6)", op_id, idx, ref, (_jm := err[:200]), int(acc["id"]), _outcomes.classify_message(_jm))
                if "FloodWait" in err or "flood" in err.lower():
                    await _w._pause_watching_for_cancel(pool, op_id, 30, "ai_comment_flood")
                # Спам-блок, которому Telegram закрыл ещё и публичные группы:
                # запоминаем признак (допуск больше не пустит аккаунт писать в
                # группы) и убираем его из ротации этого прогона — каждая
                # следующая попытка была бы тем же отказом.
                if (str(acc.get("acc_status") or "") == "spamblock"
                        and _clear.is_public_groups_ban_error(err)):
                    await _clear.record_groups_limited(
                        pool, owner_id, int(acc["id"]), source="ai_comment")
                    if len(accounts) > 1:
                        accounts = [a for a in accounts if int(a["id"]) != int(acc["id"])]
        except Exception as exc:
            fail_count += 1
            _w.log.warning("ai_comment op=%d ref=%s: %s", op_id, ref, exc)
        await _w._safe_execute(pool, "UPDATE operation_queue SET done_items=done_items+1 WHERE id=$1", op_id)
        if idx < total:
            await _w._pause_watching_for_cancel(
                pool, op_id, random.uniform(20, 45),
                "ai_comment_pace")  # органическая пауза между каналами

    summary = (f"💬 ИИ-комментинг\n✅ Каналов с комментарием: {ok_count}/{total}"
               f"\n💬 Комментариев: {comments_total}"
               + (f"\n⚠️ Без комментария: {fail_count} (причины — в журнале)"
                  if fail_count else ""))
    return {"status": "done", "ok": ok_count, "failed": fail_count,
            "comments": comments_total, "summary": summary}


def niche_asset_journal_row(op_id: int, step: int, asset: dict) -> tuple:
    """Строка журнала по одному найденному чату или каналу радара ниши. ЧИСТАЯ."""
    kind = "чат" if asset.get("kind") == "group" else "канал"
    title = " ".join(str(asset.get("title") or "").split())[:80]
    uname = str(asset.get("username") or "")
    target = f"@{uname}" if uname else (title or f"#{asset.get('tg_id')}")
    parts = [kind]
    if title and uname:
        parts.append(title)
    parts.append(f"участников: {int(asset.get('members') or 0)}")
    kw = " ".join(str(asset.get("keyword") or "").split())[:60]
    if kw:
        parts.append(f"по слову «{kw}»")
    return (int(op_id), int(step), target[:200], "ok", " · ".join(parts)[:300], _outcomes.OK)


async def _exec_niche_scan(
    pool: asyncpg.Pool, bot: _w.Bot, op_id: int, owner_id: int, params: dict
) -> dict:
    """Радар ниши: найти в Telegram МАКСИМУМ ресурсов по нише и пополнить каталог.

    Пять источников (services/niche_radar.py): поиск по словам, поиск по
    сообщениям, похожие каналы, чаты обсуждений каналов. Ищет ОДИН аккаунт:
    поиск расходует его лимиты, а каталог всё равно общий для владельца.
    params: {campaign_id, deep}
    """
    from services import niche_radar

    campaign = await niche_radar.get_campaign(pool, owner_id, params.get("campaign_id"))
    if not campaign:
        return {"status": "failed", "summary": "⚠️ Кампания ниши не найдена"}

    accounts = await _w.resource_selector.select_accounts(
        pool, owner_id, 1, action_type="parse")
    if not accounts:
        return {"status": "failed",
                "summary": "⚠️ Нет свободного аккаунта для поиска — добавьте или разгрузите флот"}
    accounts, _ = await _w._filter_quarantined_accounts(
        pool, op_id, accounts, op_class="read")
    if not accounts:
        return {"status": "requeue", "summary": "⏳ Аккаунты на карантине — повторим позже"}
    # Захват через _claim_available_accounts: он привязывает аккаунт к op_id,
    # и освобождение идёт в finally _run_op_task. Прежний голый низкоуровневый захват
    # держал аккаунт «занятым» до перезапуска процесса — и после удачного
    # поиска тоже (освобождения не было ни на одном пути).
    claimed = await _w._claim_available_accounts(op_id, accounts, owner_id)
    if not claimed:
        return {"status": "requeue", "summary": "⏳ Аккаунт занят другой операцией"}
    acc = claimed[0]
    if not acc.get("session_str"):
        return {"status": "failed", "summary": "⚠️ У аккаунта нет сессии"}

    keywords = list(campaign["keywords"] or [])
    ai_words = await niche_radar.ai_keywords(campaign["niche"], campaign["geo"])
    keywords = niche_radar.expand_keywords(campaign["niche"], campaign["geo"],
                                           keywords + ai_words)
    known = await niche_radar.known_ids(pool, owner_id)
    await _w._safe_execute(
        pool, "UPDATE operation_queue SET total_items=$1 WHERE id=$2", len(keywords), op_id)

    async def _progress(found: int, spent: int) -> None:
        await _w._safe_execute(
            pool, "UPDATE operation_queue SET done_items=$1 WHERE id=$2",
            min(spent, len(keywords)), op_id)

    async def _stop() -> bool:
        return await _w._is_cancelled(pool, op_id)

    try:
        assets = await niche_radar.scan(
            acc["session_str"], dict(acc), keywords,
            min_members=int(campaign["min_members"] or 0), known=known,
            deep=params.get("deep") is not False,
            on_progress=_progress, should_stop=_stop)
    except Exception as exc:
        _w.log.warning("niche_scan op=%d: поиск не удался: %s", op_id, exc)
        return {"status": "failed", "summary": f"⚠️ Поиск не удался: {str(exc)[:120]}"}

    saved = await niche_radar.save_assets(pool, owner_id, int(campaign["id"]), assets)
    # Журнал — выдача поиска, строка на найденный чат или канал. Поиск — чтение:
    # повтор операции стирает прошлую выдачу и пишет свежую, без дублей строк.
    await _w._safe_execute(pool, "DELETE FROM operation_log WHERE op_id=$1", op_id)
    if assets:
        await _w._journal_writemany(
            pool,
            "INSERT INTO operation_log(op_id, step_num, target, status, message, outcome) "
            "VALUES($1,$2,$3,$4,$5,$6)",
            [niche_asset_journal_row(op_id, i, a) for i, a in enumerate(assets, 1)],
            log_ctx=f"[niche_scan op={op_id}]", where="niche_scan")
    await _w._safe_execute(
        pool, "UPDATE niche_campaigns SET last_scan_at=NOW() WHERE id=$1", int(campaign["id"]))
    stats = await niche_radar.campaign_stats(pool, owner_id, int(campaign["id"]))
    if await _w._is_cancelled(pool, op_id):
        return {"status": "cancelled",
                "summary": f"🛑 Поиск остановлен, успели найти {saved}"}
    groups = sum(1 for a in assets if a["kind"] == "group")
    return {
        "status": "done", "ok": saved,
        "summary": (f"🔭 Радар ниши: найдено {saved} новых "
                    f"({groups} чатов, {len(assets) - groups} каналов). "
                    f"Всего в каталоге: {stats.get('found', 0)}."),
    }


# Сколько действий за один проход присутствия делает ОДИН аккаунт. Выше —
# сигнатура: живой человек не комментирует десять чужих чатов подряд.
_NICHE_PER_ACCOUNT = 4


_NICHE_COOLDOWN_H = 48


_NICHE_REACTIONS = ("👍", "🔥", "❤️", "👏", "🤔", "⚡")


async def _exec_niche_presence(
    pool: asyncpg.Pool, bot: _w.Bot, op_id: int, owner_id: int, params: dict
) -> dict:
    """Присутствие в нише: флот вступает в найденные ресурсы и действует в них.

    Действия: вступление, контекстный ИИ-комментарий под свежим постом (в чате
    обсуждений канала или в самой группе) и реакция. Очередь считает чистая
    `niche_radar.plan_round`: ресурс не трогаем чаще раза в двое суток, у
    аккаунта не больше нескольких действий за проход, аккаунты идут по кругу.
    params: {campaign_id, acc_count, actions: [join|comment|reaction], limit}
    """
    import random as _random
    from datetime import datetime, timezone

    from services import ai_comment_engine, account_manager, boost_engine, content_safety
    from services import niche_radar

    campaign = await niche_radar.get_campaign(pool, owner_id, params.get("campaign_id"))
    if not campaign:
        return {"status": "failed", "summary": "⚠️ Кампания ниши не найдена"}
    wanted = [a for a in (params.get("actions") or ["join", "comment", "reaction"])
              if a in ("join", "comment", "reaction")]
    if not wanted:
        return {"status": "failed", "summary": "⚠️ Не выбрано ни одного действия"}
    from services import spintax_ai
    no_ai = spintax_ai.unavailable_reason() if "comment" in wanted else ""
    if no_ai:
        # Вступления и реакции модели не требуют — делаем их, а не ничего.
        wanted = [a for a in wanted if a != "comment"]
        if not wanted:
            return {"status": "failed", "summary": "⚠️ " + no_ai}
    acc_count = max(1, min(int(params.get("acc_count") or 3), 10))

    verdict = await content_safety.enforce(
        pool, owner_id, campaign["niche"], campaign["promo_text"] or "", surface="niche_presence")
    if verdict.blocked:
        return {"status": "failed", "summary":
                "⚠️ Контент заблокирован политикой платформы\n"
                f"Причина: {content_safety.explain_safe(verdict.rule)} (правило {verdict.rule})"}

    accounts = await _w.resource_selector.select_all_active(
        pool, owner_id, action_type="comment", respect_cooldown=True, op_class="group_message")
    if not accounts:
        return {"status": "failed", "summary": await _w._no_accounts_summary(
            pool, owner_id, "group_message", None)}
    accounts = await _w._claim_available_accounts(op_id, accounts, owner_id)
    if not accounts:
        return {"status": "requeue", "summary": "⏳ Все аккаунты заняты — повторим позже"}
    accounts, _ = await _w._filter_quarantined_accounts(pool, op_id, accounts)
    accounts = accounts[:acc_count]
    if not accounts:
        return {"status": "requeue", "summary": "⏳ Аккаунты на карантине — повторим позже"}
    by_id = {int(a["id"]): a for a in accounts}

    # Вступление идёт первым: без него комментировать негде.
    rows = await pool.fetch(
        """SELECT * FROM niche_assets
            WHERE owner_id=$1 AND campaign_id=$2 AND status IN ('found', 'joined')
            ORDER BY (status='found') DESC, score DESC, members DESC LIMIT 200""",
        owner_id, int(campaign["id"]))
    assets = [dict(r) for r in rows]
    if not assets:
        return {"status": "done",
                "summary": "🔭 В каталоге нет ресурсов — сначала запустите поиск"}

    # Повтор операции (сетевой сбой, воскрешение после рестарта, ручной) ведёт
    # по тому же списку сначала. Без журнала целей аккаунт вступил бы в тот же
    # чат и написал бы туда второй комментарий — а это та самая сигнатура, от
    # которой защищают паузы. Цель — id ресурса; вопрос по ней закрыт и
    # успехом, и окончательным отказом (забанен, приватный).
    _settled = await _w.settled_targets(pool, op_id)
    if _settled:
        _w.log.info("niche_presence op=%d: повтор — по %d ресурсам вопрос уже закрыт",
                 op_id, len(_settled))

    limit = max(1, min(int(params.get("limit") or _w._NICHE_PER_ACCOUNT * len(accounts)), 60))
    plan = niche_radar.plan_round(
        assets, accounts=list(by_id), per_account=max(1, limit // max(1, len(accounts))),
        cooldown_hours=_w._NICHE_COOLDOWN_H, now=datetime.now(timezone.utc))
    if not plan:
        return {"status": "done",
                "summary": "🕒 Все ресурсы трогали недавно — присутствие вернётся позже"}
    await _w._safe_execute(
        pool, "UPDATE operation_queue SET total_items=$1 WHERE id=$2", len(plan), op_id)

    joined = comments = reactions = failed = 0
    cancelled = False
    for idx, (acc_id, asset) in enumerate(plan, 1):
        if await _w._is_cancelled(pool, op_id):
            cancelled = True
            break
        acc = by_id[acc_id]
        ref = "@" + asset["username"]
        aid = int(asset["id"])
        if str(aid) in _settled:
            await _w._safe_execute(
                pool, "UPDATE operation_queue SET done_items=done_items+1 WHERE id=$1", op_id)
            continue
        try:
            if asset["status"] == "found":
                if "join" not in wanted:
                    continue
                res = await account_manager.join_channel(acc["session_str"], ref, dict(acc))
                if res.get("error"):
                    err = str(res["error"])
                    bad = any(w in err.lower() for w in
                              ("banned", "private", "invalid", "not found", "forbidden"))
                    await pool.execute(
                        "UPDATE niche_assets SET status=$2, skip_reason=$3 WHERE id=$1",
                        aid, "banned" if bad else "failed", err[:200])
                    await niche_radar.log_action(pool, owner_id, aid, op_id=op_id, acc_id=acc_id,
                                                 kind="join", status="error", detail=err)
                    if bad:
                        # Забанен или приватный — повтор ничего не изменит.
                        await _w._journal_write(
                            pool,
                            "INSERT INTO operation_log(op_id, step_num, target, status, message, outcome) "
                            "VALUES($1,$2,$3,'skip',$4,$5)", op_id, idx, str(aid), err[:200], _outcomes.SKIPPED_DEDUP)
                    failed += 1
                    if "flood" in err.lower():
                        await _w._pause_watching_for_cancel(pool, op_id, 60, "niche_join_flood")
                else:
                    await pool.execute(
                        "UPDATE niche_assets SET status='joined', joined_acc_id=$2, joined_at=NOW()"
                        " WHERE id=$1", aid, acc_id)
                    await niche_radar.log_action(pool, owner_id, aid, op_id=op_id, acc_id=acc_id,
                                                 kind="join")
                    await _w._journal_done(pool, op_id, idx, str(aid), ref)
                    joined += 1
            else:
                kind = "comment" if "comment" in wanted else "reaction"
                if kind == "reaction" and "reaction" not in wanted:
                    continue
                if kind == "comment":
                    # Один вход и для канала (чат обсуждений), и для группы
                    # (ответ в ней самой): в нише групп больше, чем каналов.
                    # Голос персоны аккаунта и здесь: без него радар ниши
                    # писал безликим «живым участником», хотя тот же аккаунт
                    # в прогреве и в комментинге говорит своим характером.
                    from services import persona_voice
                    _voice = await persona_voice.load(pool, int(acc_id))
                    res = await ai_comment_engine.post_ai_comment_anywhere(
                        acc["session_str"], dict(acc), ref,
                        niche=campaign["niche"], tone=campaign["tone"],
                        persona=_voice.prompt,
                        polish=lambda t, _v=_voice: persona_voice.polish(t, _v))
                    if res.get("ok"):
                        comments += 1
                        await persona_voice.remember(
                            pool, _voice, "comment", res.get("comment") or "",
                            entity=str(ref), owner_id=owner_id)
                        await niche_radar.log_action(
                            pool, owner_id, aid, op_id=op_id, acc_id=acc_id, kind="comment",
                            detail=(res.get("comment") or "")[:200])
                        await _w._journal_done(pool, op_id, idx, str(aid),
                                            (res.get("comment") or "")[:200])
                    else:
                        failed += 1
                        err = str(res.get("error") or "")
                        await niche_radar.log_action(pool, owner_id, aid, op_id=op_id,
                                                     acc_id=acc_id, kind="comment",
                                                     status="error", detail=err)
                        if "flood" in err.lower():
                            await _w._pause_watching_for_cancel(pool, op_id, 60, "niche_comment_flood")
                elif "reaction" in wanted:
                    msg_id = await _w._niche_recent_msg(acc, ref)
                    if msg_id:
                        rr = await boost_engine.boost_reaction(
                            acc["session_str"], dict(acc), ref, msg_id,
                            _random.choice(_w._NICHE_REACTIONS))
                        if rr.get("ok"):
                            reactions += 1
                            await niche_radar.log_action(pool, owner_id, aid, op_id=op_id,
                                                         acc_id=acc_id, kind="reaction")
                            await _w._journal_done(pool, op_id, idx, str(aid), "реакция")
                        else:
                            failed += 1
                            await niche_radar.log_action(
                                pool, owner_id, aid, op_id=op_id, acc_id=acc_id, kind="reaction",
                                status="error", detail=str(rr.get("error") or ""))
        except Exception as exc:
            failed += 1
            _w.log.warning("niche_presence op=%d asset=%s: %s", op_id, aid, exc)
            await niche_radar.log_action(pool, owner_id, aid, op_id=op_id, acc_id=acc_id,
                                         kind="error", status="error", detail=str(exc)[:200])
        await _w._safe_execute(
            pool, "UPDATE operation_queue SET done_items=done_items+1 WHERE id=$1", op_id)
        if idx < len(plan):
            # Органическая пауза: ровный темп по чужим чатам — та же сигнатура.
            await _w._pause_watching_for_cancel(
                pool, op_id, _random.uniform(45, 110), "niche_presence_pace")

    done = joined + comments + reactions
    parts = []
    if joined:
        parts.append(f"вступили в {joined}")
    if comments:
        parts.append(f"комментариев {comments}")
    if reactions:
        parts.append(f"реакций {reactions}")
    summary = "🤝 Присутствие в нише: " + (", ".join(parts) if parts else "действий не вышло")
    if failed:
        summary += f"\n⚠️ Не удалось: {failed}"
    if no_ai:
        summary += f"\n💬 Комментарии пропущены. {no_ai}"
    if cancelled:
        return {"status": "cancelled", "ok": done, "failed": failed,
                "summary": "🛑 Остановлено. " + summary}
    if done == 0 and failed:
        return {"status": "failed", "ok": 0, "failed": failed, "summary": summary}
    return {"status": "done", "ok": done, "failed": failed, "summary": summary}


async def _niche_recent_msg(acc: dict, ref: str) -> int | None:
    """id свежего сообщения ресурса — цель для реакции. None — не достали."""
    from services.account_manager import _make_client

    client = _make_client(acc.get("session_str") or "", dict(acc))
    try:
        await asyncio.wait_for(client.connect(), timeout=15.0)
        msgs = await asyncio.wait_for(client.get_messages(ref, limit=5), timeout=20.0)
        ids = [int(m.id) for m in (msgs or []) if getattr(m, "id", None)]
        return ids[0] if ids else None
    except Exception as exc:
        _w.log.debug("niche_recent_msg %s: %s", ref, str(exc)[:120])
        return None
    finally:
        try:
            await client.disconnect()
        except Exception:
            _w.log.debug("niche_recent_msg: disconnect", exc_info=True)


async def _growth_record_outcome(pool, owner_id: int, group_id, outcome: str,
                                 *, msg_id=None, note: str = "") -> None:
    """Исход публикации Агента роста — в журнал обучения. Fail-soft: строка
    дедупа уже стоит (её поставили ДО поста), здесь только знание об исходе."""
    if not group_id:
        return
    await _w._safe_execute(
        pool,
        "UPDATE niche_growth_targets SET outcome=$3, msg_id=$4, outcome_note=$5, "
        "posted_at = CASE WHEN $3='posted' THEN now() ELSE posted_at END "
        "WHERE owner_id=$1 AND group_id=$2",
        owner_id, int(group_id), outcome,
        int(msg_id) if msg_id else None, (note or "")[:300] or None,
        log_ctx=f"[niche_growth_outcome owner={owner_id}]")


async def _growth_check_posts_due(pool, owner_id: int, accounts: list) -> int:
    """Узнать судьбу прошлых постов Агента роста: жив ли, просмотры.

    Пост, удалённый админами через пару часов, — самый честный сигнал, что
    здесь (и по этому запросу) промо считают спамом; раньше система о нём не
    узнавала никогда. Спрашиваем тем аккаунтом, который публиковал, и только
    если он сейчас в руках этого запуска (захвачен им): чужую сессию не
    трогаем. «Не смогли спросить» — не «удалён»: строку оставляем на потом.
    Возвращает, сколько постов проверено."""
    from services import account_manager
    from services.growth_learning import CHECK_AFTER_HOURS, CHECK_BATCH

    by_id = {int(a["id"]): a for a in accounts or []}
    if not by_id:
        return 0
    rows = await _w._safe_fetch(
        pool,
        "SELECT group_id, username, msg_id, acc_id FROM niche_growth_targets "
        "WHERE owner_id=$1 AND outcome='posted' AND msg_id IS NOT NULL "
        "AND checked_at IS NULL AND acc_id = ANY($2::bigint[]) "
        "AND posted_at < now() - make_interval(hours => $3) "
        "ORDER BY posted_at LIMIT $4",
        owner_id, list(by_id), CHECK_AFTER_HOURS, CHECK_BATCH)
    checked = 0
    for r in rows or []:
        acc = by_id.get(int(r["acc_id"]))
        ref = f"@{r['username']}" if r["username"] else int(r["group_id"])
        if not acc or not acc.get("session_str"):
            continue
        st = await account_manager.get_message_status(
            acc["session_str"], ref, [int(r["msg_id"])], _acc=acc)
        if st is None:
            continue
        info = st.get(int(r["msg_id"])) or {"alive": False, "views": 0}
        await _w._safe_execute(
            pool,
            "UPDATE niche_growth_targets SET checked_at=now(), alive=$3, views=$4 "
            "WHERE owner_id=$1 AND group_id=$2",
            owner_id, int(r["group_id"]), bool(info["alive"]), int(info["views"] or 0),
            log_ctx=f"[niche_growth_check owner={owner_id}]")
        checked += 1
        await asyncio.sleep(random.uniform(1.5, 3.0))
    return checked


async def _growth_proven_groups(pool, owner_id: int, niche: str, keywords: list,
                                limit: int) -> list[dict]:
    """Доказанные группы, куда пора повторить пост (growth_learning).

    Пост прошёл, проверка нашла его живым и с просмотрами, прошло не меньше
    REPOST_AFTER_DAYS. Та же ниша или тот же запрос — чужая тема не годится.
    Только с публичным ником: пост идёт по нику, access_hash не хранится.
    Fail-soft: сбой чтения = без повторов, то есть прежнее поведение (новых
    групп это не касается — их дедуп читается строго выше)."""
    from services.growth_learning import REPOST_AFTER_DAYS

    if limit <= 0:
        return []
    rows = await _w._safe_fetch(
        pool,
        "SELECT group_id, title, username, members, keyword FROM niche_growth_targets "
        "WHERE owner_id=$1 AND outcome='posted' AND alive AND COALESCE(views,0) > 0 "
        "AND username IS NOT NULL AND username <> '' "
        "AND posted_at < now() - make_interval(days => $2) "
        "AND (lower(niche) = lower($3) OR lower(keyword) = ANY($4::text[])) "
        "ORDER BY views DESC, posted_at LIMIT $5",
        owner_id, REPOST_AFTER_DAYS, niche or "",
        [str(k or "").lower() for k in keywords or []], int(limit),
        log_ctx=f"[niche_growth_proven owner={owner_id}]")
    return [{"id": int(r["group_id"]), "title": r["title"] or "",
             "username": r["username"], "join_ref": f"@{r['username']}",
             "members": int(r["members"] or 0), "keyword": r["keyword"],
             "access_hash": 0, "proven": True} for r in rows or []]


async def _growth_claim_proven(pool, owner_id: int, group_id: int, acc_id: int) -> bool:
    """Занять доказанную группу под повтор — атомарно и ДО поста.

    Условный UPDATE проходит ровно у одного запуска: строка уходит из
    'posted' в 'marked', и второй (параллельный или повтор после обрыва) её
    уже не видит доказанной. Сбой записи = поста нет, как и у новой группы."""
    from services.growth_learning import REPOST_AFTER_DAYS

    res = await _w._safe_execute(
        pool,
        "UPDATE niche_growth_targets SET outcome='marked', acc_id=$3, msg_id=NULL, "
        "posted_at=NULL, checked_at=NULL, alive=NULL, views=NULL, outcome_note=NULL "
        "WHERE owner_id=$1 AND group_id=$2 AND outcome='posted' AND alive "
        "AND posted_at < now() - make_interval(days => $4)",
        owner_id, int(group_id), int(acc_id), REPOST_AFTER_DAYS,
        log_ctx=f"[niche_growth_claim_proven owner={owner_id}]")
    return res == "UPDATE 1"


async def _exec_niche_growth_post(
    pool: asyncpg.Pool, bot: _w.Bot, op_id: int, owner_id: int, params: dict
) -> dict:
    """Growth Agent: ищет группы в нише → вступает → постит рекламный текст.

    Безопасный режим:
    - Не более 10 групп за один запуск (по умолчанию 5)
    - Темп «стандартный»: 3-8 минут между вступлением и постом, 10-20 минут
      между группами; «бережный» — вдвое дольше. Быстрее стандартного нельзя.
    - Round-robin по аккаунтам с обработкой FloodWait

    Настройки (все необязательны, отсутствующее = прежнее поведение) —
    `growth_agent_settings.growth_settings`: max_groups, min_members,
    max_members, keywords (свои запросы вместо подбора), exclude_words
    (стоп-слова в названии), pace, dry_run («только найти группы»: без
    вступления и постов, найденное ложится в журнал операции).
    """
    from services import niche_searcher, account_manager
    from services.growth_agent_settings import GROWTH_PACES, growth_settings
    # Anti-detection: свой вариант рекламного текста в каждую группу (spintax; no-op
    # без него) — иначе один и тот же promo_text в 5 групп = сигнатура координации.
    from services.dm_engine import expand_spintax as _expand_spintax

    niche: str = params.get("niche", "")
    geo: str = (params.get("geo") or "").strip()
    promo_text: str = params.get("promo_text", "")
    cfg = growth_settings(params)
    # Безопасный лимит групп за запуск (по умолчанию 5, потолок 10)
    max_groups: int = cfg["max_groups"]
    # Сколько аккаунтов задействовать (0/не задано → безопасный дефолт 3)
    acc_count: int = cfg["acc_count"]
    dry_run: bool = cfg["dry_run"]
    pace = GROWTH_PACES[cfg["pace"]]
    # Гео дописывается к нише как доп. контекст для генерации ключевых слов —
    # search_niche_groups сам не умеет фильтровать по гео (Telegram SearchRequest
    # глобальный), но "фитнес Москва" вместо "фитнес" даёт более локальные ключи.
    search_description = f"{niche} {geo}".strip() if geo else niche

    if not niche or (not promo_text and not dry_run):
        return {"status": "failed", "reason": "Нет ниши или рекламного текста",
                "summary": "⚠️ Не указана ниша или рекламный текст"}

    # Universal content-safety backstop — Growth Agent searches for and joins
    # groups matching `niche`, then posts `promo_text` into them, so both fields
    # need the same CSAM/terrorism guard every other text-distribution surface has.
    from services import content_safety

    _verdict = await content_safety.enforce(
        pool, owner_id, niche, promo_text, surface="growth_agent"
    )
    if _verdict.blocked:
        return {"status": "failed",
                "reason": "Контент заблокирован политикой платформы: "
                          f"{content_safety.explain_safe(_verdict.rule)} (правило {_verdict.rule})"}

    # Выбираем прогретые аккаунты для постинга (запрошенное количество, дефолт 3)
    accounts = await _w.resource_selector.select_accounts(pool, owner_id, acc_count, action_type="post")
    if not accounts:
        return {
            "status": "failed",
            "reason": "Нет активных аккаунтов",
            "summary": "❌ Нет активных аккаунтов для Growth Agent",
        }
    # Риск-пульс: не постим с аккаунтов под недавним серьёзным ограничением
    # (select_accounts учитывает flood/trust, но не единый is_account_quarantined).
    # fail-open: все в карантине → работаем всеми, чтобы не сорвать операцию.
    accounts, _ = await _w._filter_quarantined_accounts(pool, op_id, accounts)

    # Берём лучший аккаунт для поиска групп
    search_acc = accounts[0]
    session_str = search_acc.get("session_str", "")
    if not session_str:
        return {"status": "failed", "reason": "Аккаунт без сессии"}

    # Отказной захват всего пула: дальше аккаунты выбираются из него по ходу
    # (в т.ч. запасной при карантине), поэтому захватываем пул целиком.
    claimed_ids = await _w.try_claim_accounts([int(a["id"]) for a in accounts])
    if not claimed_ids:
        return {"status": "requeue",
                "reason": "Все аккаунты заняты другой операцией — попробуйте позже"}
    _busy = len(accounts) - len(claimed_ids)
    accounts = [a for a in accounts if int(a["id"]) in set(claimed_ids)]

    try:

        # Ключевые слова: свои запросы владельца — как есть; иначе подбор ИИ
        # с учётом гео (раньше ИИ не включался никогда, а гео шло отдельным
        # запросом и находило все чаты города подряд).
        if cfg["keywords"]:
            keywords = list(cfg["keywords"])
        else:
            try:
                keywords = await niche_searcher.generate_keywords(
                    niche, geo=geo, use_ai=True)
            except Exception as exc:
                _w.log.warning("niche_growth_post: keyword gen failed: %s", exc)
                keywords = []
            if not keywords:
                keywords = [search_description]
        _w.log.info("niche_growth_post op_id=%d: keywords=%s", op_id, keywords)

        # Группы, в которые этот владелец уже заходил через Growth Agent раньше —
        # исключаем, чтобы повторные запуски не заходили и не постили повторно в
        # те же группы (лишний риск спам-флага без дополнительного охвата).
        # ПОЧЕМУ ЭТО ЧТЕНИЕ ФЕЙЛИТСЯ ЗАКРЫТО. Пустой набор на сбое означает
        # «владелец не был нигде»: поиск отдаст те же группы, вступление пройдёт
        # как already_member, и промо уйдёт в группу ВТОРОЙ раз с того же
        # аккаунта — ровно та сигнатура спама, против которой написан весь
        # безопасный режим этой операции (5 групп за запуск, паузы в десятки
        # минут, свой spintax-вариант на группу). Повтор — штатное событие:
        # операция идёт часами, а деплой и сторож зависших поднимают её с
        # done_items=0. Отложенный повтор дешевле второго поста; тот же выбор
        # уже сделан для реестра «не писать» и для журнала сделанного.
        try:
            prior_rows = await pool.fetch(
                "SELECT group_id FROM niche_growth_targets WHERE owner_id=$1", owner_id
            )
            exclude_ids = {int(r["group_id"]) for r in prior_rows}
        except Exception as e:
            _w.log.error(
                "niche_growth_post op=%d: список уже отработанных групп не "
                "прочитался (%s) — операция отложена, иначе промо ушло бы в них "
                "второй раз", op_id, e,
            )
            _w._reliability_metric("infragram_growth_dedup_read_failures_total",
                                op_type="niche_growth_post")
            return {
                "status": "requeue",
                "reason": "Не удалось прочитать список уже обработанных групп — "
                          "повторим позже, чтобы не отправить промо дважды",
            }

        # ОБУЧЕНИЕ НА ИСХОДАХ (services/growth_learning). Сначала — судьба
        # прошлых постов: жив ли, сколько просмотров (аккаунтом, который
        # публиковал, если он в этом запуске). Потом — порядок запросов по их
        # отдаче: запрос, по которому трижды не вышло ни одной живой
        # публикации, больше не пробуется (кроме своих запросов владельца —
        # их только переупорядочиваем). Всё fail-soft: обучение — надстройка,
        # сбой не должен отменять запуск.
        _dropped_kws: list[str] = []
        _checked_posts = 0
        try:
            _checked_posts = await _w._growth_check_posts_due(pool, owner_id, accounts)
            from services import growth_learning as _gl
            _hist = await pool.fetch(
                "SELECT keyword, outcome, alive FROM niche_growth_targets "
                "WHERE owner_id=$1 AND keyword IS NOT NULL", owner_id)
            _stats = _gl.keyword_stats([dict(r) for r in _hist])
            if _stats:
                _ordered, _dead = _gl.order_keywords(keywords, _stats)
                if cfg["keywords"]:
                    keywords = _ordered + _dead
                else:
                    keywords, _dropped_kws = _ordered, _dead
                if _dropped_kws:
                    _w.log.info("niche_growth_post op=%d: по опыту отсеяны запросы %s",
                             op_id, _dropped_kws)
                # Организм: не только тасуем запросы локально, но и сообщаем
                # организму, когда отдача ниши обвалилась — чтобы мир-снимок,
                # мозг и сердцебиение увидели «рост выдыхается» и предупредили
                # владельца, а не жгли флот впустую. Fail-soft.
                try:
                    _ys = _gl.yield_summary(_stats)
                    if _gl.yield_is_low(_ys):
                        from services.organism import spine as _spine
                        await _spine.emit(pool, owner_id, "growth_yield_low",
                                          {"op_id": op_id, "dropped": _dropped_kws[:20],
                                           **_ys})
                except Exception:
                    _w.log_exc_swallow(_w.log, f"niche_growth_post op={op_id}: сигнал организму")
        except Exception:
            _w.log_exc_swallow(_w.log, f"niche_growth_post op={op_id}: обучение недоступно")

        # Ищем группы
        try:
            groups = await niche_searcher.search_niche_groups(
                session_str,
                keywords,
                min_members=cfg["min_members"],
                max_per_keyword=5 if not dry_run else 10,
                exclude_ids=exclude_ids,
                _acc=search_acc,
            )
        except Exception as exc:
            _w.log.warning("niche_growth_post: group search failed: %s", exc)
            return {
                "status": "failed",
                "reason": f"Поиск групп не удался: {exc}",
                "summary": "❌ Не удалось найти группы в нише",
            }

        # Группы, где писать нельзя (закрытый чат, заявка, запрет ссылок при
        # ссылке в промо), отсеиваются ДО вступления: см. posting_rights.
        _has_links = niche_searcher.text_has_links(promo_text)
        _found_n = len(groups or [])
        _closed_n = sum(1 for g in (groups or [])
                        if niche_searcher.postable(g, promo_has_links=_has_links))
        groups = niche_searcher.filter_groups(
            groups or [], max_members=cfg["max_members"],
            exclude_words=cfg["exclude_words"], promo_has_links=_has_links)
        # Сперва самые тематичные — и для превью, и для настоящего запуска.
        groups = niche_searcher.rank_groups(groups, keywords, geo=geo)

        # Повтор в ДОКАЗАННЫХ группах (пост жил и читался) — впереди новых, но
        # не больше доли запуска: охват растёт там, где он уже подтверждён, а
        # разведка новых групп не останавливается.
        _proven: list[dict] = []
        if not dry_run:
            from services.growth_learning import repost_slots
            _proven = await _w._growth_proven_groups(
                pool, owner_id, niche, keywords, repost_slots(max_groups))
            _pids = {g["id"] for g in _proven}
            groups = _proven + [g for g in groups if int(g.get("id") or 0) not in _pids]

        if not groups:
            # Correct total_items down from the submitted placeholder (bot handler
            # submits total_items=50 regardless of the real 5-group cap) so the
            # progress bar doesn't show a misleading "0/50" when nothing was found.
            await _w._safe_execute(
                    pool,
                "UPDATE operation_queue SET total_items=0 WHERE id=$1", op_id
            )
            return {
                "status": "done",
                "ok": 0,
                "fail": 0,
                "summary": (f"⚠️ Найдено {_found_n} групп, но писать участникам "
                            "нельзя ни в одной (закрытый чат, вступление по заявке "
                            "или запрет ссылок). Попробуйте другие запросы или "
                            "текст без ссылки." if _closed_n and _closed_n == _found_n else
                            "⚠️ Групп по нише не найдено. Попробуйте уточнить нишу, "
                            "свои запросы или снизить порог участников."),
                "keywords": keywords[:15],
            }

        if dry_run:
            # «Только найти группы»: ни вступления, ни поста. Список ложится
            # в журнал операции, чтобы владелец увидел, куда пошёл бы текст,
            # и поправил настройки ДО настоящего запуска.
            groups = groups[:30]
            await _w._safe_execute(
                pool, "UPDATE operation_queue SET total_items=$1, done_items=$1 "
                      "WHERE id=$2", len(groups), op_id)
            for i, g in enumerate(groups, 1):
                await _w._journal_write(
                    pool,
                    "INSERT INTO operation_log(op_id, step_num, target, status, message, outcome) "
                    "VALUES($1,$2,$3,'ok',$4,$5)", op_id, i,
                    g.get("join_ref") or str(g.get("id") or ""),
                    (f"найдена: {g.get('title') or ''} · участников: {int(g.get('members') or 0)}")[:200], _outcomes.OK,
                    log_ctx=f" op={op_id}", where="niche_growth_preview")
            lines = [f"• {g.get('title') or g.get('join_ref')} ({g.get('join_ref')}, "
                     f"{int(g.get('members') or 0)} уч.)" for g in groups[:15]]
            return {
                "status": "done",
                "ok": len(groups),
                "fail": 0,
                "groups_found": len(groups),
                "keywords": keywords[:15],
                "closed_skipped": _closed_n,
                "summary": (f"🔍 Найдено групп: {len(groups)} (публикаций не было)\n"
                            + (f"Отсеяно, где писать нельзя: {_closed_n}\n"
                               if _closed_n else "")
                            + f"Запросы: {', '.join(keywords[:8])}\n\n"
                            + "\n".join(lines)),
            }

        # Самые тематичные в пределах безопасного лимита (порядок — rank_groups).
        groups = groups[:max_groups]
        total = len(groups)
        await _w._safe_execute(
                pool,"UPDATE operation_queue SET total_items=$1 WHERE id=$2", total, op_id)

        ok_count = 0
        err_count = 0
        acc_idx = 0
        posted_titles: list[str] = []
        _reposted = 0

        for idx, grp in enumerate(groups):
            if await _w._is_cancelled(pool, op_id):
                return {
                    "status": "cancelled",
                    "ok": ok_count,
                    "fail": err_count,
                    "summary": f"Отменено. Опубликовано: {ok_count}/{total}",
                }

            # Round-robin по аккаунтам — среди тех, у кого сейчас НЕ местная
            # ночь. Вступление и промо в 3 часа ночи по времени аккаунта —
            # бот-сигнал, а пост в спящей группе к утру уйдёт под десятки
            # новых сообщений: охвата нет, риск есть. Ночь у всех — операция
            # откладывается до местного утра и продолжит с того же места
            # (отработанные группы уже в niche_growth_targets).
            from services import geo_tempo as _gt
            acc = None
            for _k in range(len(accounts)):
                _cand = accounts[(acc_idx + _k) % len(accounts)]
                if not _gt.is_local_night(_cand.get("geo_country")):
                    acc = _cand
                    acc_idx += _k + 1
                    break
            if acc is None:
                _waits = [w for w in (_gt.seconds_until_local_morning(a.get("geo_country"))
                                      for a in accounts) if w]
                _wait = int(min(_waits) if _waits else 6 * 3600) + random.randint(300, 2400)
                _why = (f"У всех аккаунтов сейчас местная ночь — Агент роста "
                        f"продолжит утром. Опубликовано в этот заход: {ok_count}")
                return {"status": "requeue", "defer_s": _wait,
                        "defer_cause": "local_night", "reason": _why, "summary": _why}

            join_ref = grp.get("join_ref", "")
            grp_id = grp.get("id", 0)
            grp_title = grp.get("title", "")
            username = grp.get("username", "")
            access_hash = grp.get("access_hash", 0)

            # Шаг 1: Вступить в группу
            try:
                join_result = await account_manager.join_channel(
                    acc["session_str"], join_ref, _acc=acc
                )
                if join_result.get("flood_wait"):
                    # Флуд — ответ Telegram АККАУНТУ, а не группе: следующая
                    # попытка вступить сразу же продлевает его. Раньше это
                    # считалось «не удалось вступить» и цикл шёл к следующей
                    # группе без паузы. Группа ещё не отмечена — повтор её найдёт.
                    await _w._note_flood_penalty(pool, int(acc["id"]),
                                              int(join_result["flood_wait"]), "join", op_id)
                    _why = (f"Telegram попросил паузу на вступления — Агент роста "
                            f"продолжит позже. Опубликовано в этот заход: {ok_count}")
                    return {"status": "requeue",
                            "defer_s": int(join_result["flood_wait"]) + random.randint(60, 300),
                            "defer_cause": "flood", "reason": _why, "summary": _why}
                if "error" in join_result and not join_result.get("already_member"):
                    _w.log.info(
                        "niche_growth_post: join failed grp=%s: %s",
                        join_ref, join_result.get("error"),
                    )
                    err_count += 1
                    await _w._journal_write(
                        pool,
                        "INSERT INTO operation_log(op_id, step_num, target, status, message, outcome) "
                        "VALUES($1,$2,$3,'error',$4,$5)", op_id, idx + 1, join_ref,
                        (_jm := (f"не удалось вступить: {join_result.get('error')}")[:200]), _outcomes.classify_message(_jm),
                        log_ctx=f" op={op_id}", where="niche_growth_join")
                    await _w._safe_execute(
                        pool,
                        "UPDATE operation_queue SET done_items=done_items+1 WHERE id=$1", op_id
                    )
                    continue
            except Exception as exc:
                exc_str = str(exc).lower()
                if "floodwait" in exc_str or "flood" in exc_str:
                    # При FloodWait останавливаем текущий аккаунт
                    _w.log.warning("niche_growth_post: FloodWait on join grp=%s: %s", join_ref, exc)
                    err_count += 1
                    await _w._safe_execute(
                            pool,
                        "UPDATE operation_queue SET done_items=done_items+1 WHERE id=$1", op_id
                    )
                    # Большая пауза при флуде — переключиться на следующий аккаунт
                    await _w._pause_watching_for_cancel(
                        pool, op_id, random.uniform(300, 600),
                        "niche_growth_flood_join")
                    continue
                _w.log.warning("niche_growth_post: join exc grp=%s: %s", join_ref, exc)
                err_count += 1
                await _w._safe_execute(
                        pool,
                    "UPDATE operation_queue SET done_items=done_items+1 WHERE id=$1", op_id
                )
                continue

            # НЕОБРАТИМОЕ ДЕЙСТВИЕ ОТМЕЧАЕТСЯ ДО НЕГО, И ЦЕНОЙ ЭТОГО ДЕЙСТВИЯ.
            # Пометка стоит между вступлением и постом: не записалась — поста
            # нет. Иначе пост уходит, а следующий запуск (или повтор этого же)
            # видит группу неотработанной и постит в неё второй раз. Группа без
            # id неотметима в принципе, поэтому поста для неё тоже нет:
            # вступление обратимо и дёшево, второй промо-пост — нет.
            _marked = False
            if grp_id and grp.get("proven"):
                _marked = await _w._growth_claim_proven(pool, owner_id, grp_id, int(acc["id"]))
            elif grp_id:
                # «INSERT 0 0» — строку уже поставил другой запуск: группа
                # занята им, второй пост отсюда был бы тем самым дублем.
                _marked = await _w._safe_execute(
                    pool,
                    "INSERT INTO niche_growth_targets(owner_id, group_id, title, "
                    "keyword, niche, username, members, acc_id, outcome) "
                    "VALUES($1,$2,$3,$4,$5,$6,$7,$8,'marked') "
                    "ON CONFLICT (owner_id, group_id) DO NOTHING",
                    owner_id, grp_id, grp_title,
                    (grp.get("keyword") or None), (niche or None)[:200] if niche else None,
                    (username or None), int(grp.get("members") or 0),
                    int(acc["id"]),
                    log_ctx=f"[niche_growth_mark op={op_id}]",
                ) == "INSERT 0 1"
            if not _marked:
                _w.log.error(
                    "niche_growth_post op=%d: группа %s (%r) не записалась в "
                    "отработанные — поста не будет, иначе повтор отправит промо "
                    "сюда второй раз", op_id, grp_id or join_ref, grp_title,
                )
                _w._reliability_metric("infragram_growth_dedup_write_failures_total",
                                    op_type="niche_growth_post")
                err_count += 1
                await _w._safe_execute(
                    pool,
                    "UPDATE operation_queue SET done_items=done_items+1 WHERE id=$1",
                    op_id,
                )
                continue

            # Пауза после вступления перед постом: 3-8 минут (имитирует органичное поведение)
            join_to_post_delay = random.uniform(*pace["join_to_post"])
            _w.log.debug("niche_growth_post: waiting %.0fs before posting to grp=%s", join_to_post_delay, join_ref)
            await _w._pause_watching_for_cancel(
                pool, op_id, join_to_post_delay,
                "niche_growth_join_to_post")

            if await _w._is_cancelled(pool, op_id):
                return {
                    "status": "cancelled",
                    "ok": ok_count,
                    "fail": err_count,
                    "summary": f"Отменено. Опубликовано: {ok_count}/{total}",
                }

            # Шаг 2: Опубликовать текст (свой spintax-вариант на эту группу)
            try:
                _promo = _expand_spintax(promo_text)
                post_result = await account_manager.post_to_channel(
                    acc["session_str"],
                    grp_id,
                    _promo,
                    access_hash=access_hash,
                    username=username,
                    _acc=acc,
                )
                if post_result.get("flood_wait"):
                    # Telegram пост не рассматривал: метка снимается (иначе
                    # группа сгорела бы навсегда без поста, а флуд записался бы
                    # в обучение как «здесь не публикуют» и отсеял бы запрос).
                    await _w._safe_execute(
                        pool, "DELETE FROM niche_growth_targets WHERE owner_id=$1 "
                              "AND group_id=$2 AND outcome='marked'",
                        owner_id, int(grp_id),
                        log_ctx=f"[niche_growth_unmark op={op_id}]")
                    await _w._note_flood_penalty(pool, int(acc["id"]),
                                              int(post_result["flood_wait"]), "post", op_id)
                    _why = (f"Telegram попросил паузу на публикации — Агент роста "
                            f"продолжит позже. Опубликовано в этот заход: {ok_count}")
                    return {"status": "requeue",
                            "defer_s": int(post_result["flood_wait"]) + random.randint(60, 300),
                            "defer_cause": "flood", "reason": _why, "summary": _why}
                if "error" in post_result:
                    _w.log.info(
                        "niche_growth_post: post failed grp=%s title=%r: %s",
                        join_ref, grp_title, post_result.get("error"),
                    )
                    await _w._growth_record_outcome(
                        pool, owner_id, grp_id, "post_failed",
                        note=str(post_result.get("error") or ""))
                    err_count += 1
                    await _w._journal_write(
                        pool,
                        "INSERT INTO operation_log(op_id, step_num, target, status, message, outcome) "
                        "VALUES($1,$2,$3,'error',$4,$5)", op_id, idx + 1, join_ref,
                        (_jm := (f"{grp_title}: публикация не прошла — "
                         f"{post_result.get('error')}")[:200]), _outcomes.classify_message(_jm),
                        log_ctx=f" op={op_id}", where="niche_growth_post")
                else:
                    ok_count += 1
                    posted_titles.append(grp_title or join_ref)
                    if grp.get("proven"):
                        _reposted += 1
                    await _w._growth_record_outcome(
                        pool, owner_id, grp_id, "posted",
                        msg_id=post_result.get("msg_id"))
                    _w.log.info(
                        "niche_growth_post: posted to grp=%s title=%r msg_id=%s",
                        join_ref, grp_title, post_result.get("msg_id"),
                    )
                    await _w._journal_done(
                        pool, op_id, idx + 1, join_ref,
                        (f"{grp_title}: опубликовано "
                         f"(аккаунт {acc.get('phone') or acc.get('id')})")[:200])
            except Exception as exc:
                exc_str = str(exc).lower()
                if "floodwait" in exc_str or "flood" in exc_str:
                    _w.log.warning("niche_growth_post: FloodWait on post grp=%s: %s", join_ref, exc)
                    await _w._pause_watching_for_cancel(
                        pool, op_id, random.uniform(300, 600),
                        "niche_growth_flood_post")
                else:
                    _w.log.warning("niche_growth_post: post exc grp=%s: %s", join_ref, exc)
                err_count += 1

            await _w._safe_execute(
                    pool,
                "UPDATE operation_queue SET done_items=done_items+1 WHERE id=$1", op_id
            )

            # Пауза между группами: 10-20 минут (критично для безопасности).
            # Под глобальным губернатором: при давлении флота темп замедляется
            # (множитель ≥1 — спокойный флот не ускоряем, рисковый — тормозим).
            if idx < total - 1:
                between_groups_delay = await _w._governed_delay(
                    pool, owner_id, random.uniform(*pace["between"]))
                _w.log.debug(
                    "niche_growth_post: waiting %.0fs before next group (%d/%d done)",
                    between_groups_delay, idx + 1, total,
                )
                await _w._pause_watching_for_cancel(
                    pool, op_id, between_groups_delay,
                    "niche_growth_between_groups")

        summary = (f"🌿 Агент роста: опубликовано {ok_count} из {total}"
                   + (f", ошибок {err_count}" if err_count else ""))
        if _dropped_kws:
            summary += (f"\nПо опыту прошлых запусков не пробовались запросы без "
                        f"отдачи: {', '.join(_dropped_kws[:5])}")
        if _checked_posts:
            summary += f"\nПроверена судьба прошлых постов: {_checked_posts}"
        if _reposted:
            summary += (f"\nПовтор в группах, где прошлый пост жил и читался: "
                        f"{_reposted}")
        if posted_titles:
            summary += "\n" + "\n".join(f"• {t}" for t in posted_titles[:10])
        return {
            "status": "done",
            "ok": ok_count,
            "fail": err_count,
            "groups_found": total,
            "summary": summary,
        }
    finally:
        await _w.release_accounts(claimed_ids)


async def _exec_clone_adapt(
    pool: asyncpg.Pool, bot: _w.Bot, op_id: int, owner_id: int, params: dict
) -> dict:
    """«Клон и адаптация»: профиль бота-источника → на один или много ботов.

    params: source_bot_id, target_bot_ids (список; старый формат —
    target_bot_id), fields (список или строка через запятую), settings
    (шаблон имени, замены, подмена упоминаний, языки, «только разница») —
    см. `services/clone_adapt_engine.py`.

    Раньше исполнитель читал токены из базы КАК ЕСТЬ, а они зашифрованы
    (token_vault): каждый вызов Telegram уходил с мусорным токеном, и клон из
    мини-аппа не срабатывал никогда. Теперь токены — через `fetch_bots`.

    По каждой цели: снимок «как было» (только тех полей, что изменятся) в
    bulk_edit_snapshots ДО изменения — на нём работает откат; затем поле за
    полем; итог — строка журнала операции (по ней повтор пропускает
    сделанных) и строка истории с «было → стало» по каждому полю.
    """
    from services import bot_api, bot_health
    from services import clone_adapt_engine as _ca
    from database.db import fetch_bots as _fetch_bots_ca

    try:
        source_bot_id = int(params.get("source_bot_id") or 0)
    except (TypeError, ValueError):
        source_bot_id = 0
    raw_targets = params.get("target_bot_ids")
    if raw_targets is None and params.get("target_bot_id"):
        raw_targets = [params.get("target_bot_id")]
    target_ids: list[int] = []
    for x in raw_targets or []:
        try:
            tid = int(x)
        except (TypeError, ValueError):
            continue
        if tid and tid != source_bot_id and tid not in target_ids:
            target_ids.append(tid)
    fields = _ca.normalize_fields(params.get("fields", "name,desc"))
    settings = _ca.normalize_settings(params.get("settings"))
    # Бот ставил суффикс к имени отдельным параметром — это шаблон «{name}…».
    if params.get("name_suffix") and settings["name_template"] == _ca.DEFAULT_NAME_TEMPLATE:
        settings["name_template"] = "{name}" + str(params["name_suffix"])[:32]

    if not source_bot_id or not target_ids or not fields:
        return {"status": "failed",
                "summary": "⚠️ Клон: не выбран источник, цели или поля"}

    src_rows = await _fetch_bots_ca(
        pool,
        "SELECT bot_id, token, username, first_name FROM managed_bots "
        "WHERE bot_id=$1 AND added_by=$2 AND is_active=TRUE",
        source_bot_id, owner_id,
    )
    if not src_rows:
        return {"status": "failed", "summary": "⚠️ Клон: бот-источник не найден"}
    src = src_rows[0]
    tgt_rows = await _fetch_bots_ca(
        pool,
        "SELECT bot_id, token, username, first_name FROM managed_bots "
        "WHERE added_by=$1 AND is_active=TRUE AND bot_id = ANY($2::bigint[])",
        owner_id, target_ids,
    )
    by_id = {int(r["bot_id"]): r for r in tgt_rows}
    targets = [by_id[t] for t in target_ids if t in by_id]
    if not targets:
        return {"status": "failed", "summary": "⚠️ Клон: боты-цели не найдены"}

    await _w._safe_execute(
        pool, "UPDATE operation_queue SET total_items=$1 WHERE id=$2", len(targets), op_id)
    already = await _w.completed_targets(pool, op_id)
    src_label = _w._bp_bot_label(src)
    settings_json = json.dumps({"fields": fields, **settings}, ensure_ascii=False)

    ok_count = fail_count = same_count = prev_ok = 0
    async with aiohttp.ClientSession() as sess:
        source = await _ca.read_profile(sess, src["token"], fields, settings["langs"],
                                        username=src.get("username") or "")
        photo = None
        if "photo" in fields:
            photo = await _ca.read_photo(sess, src["token"])
            source["has_photo"] = bool(photo)
        # Языки цели читаем ровно те, что переносим.
        langs = [lc for lc in _ca.effective_langs(settings, source) if lc]

        for step_no, t in enumerate(targets, start=1):
            if await _w._is_cancelled(pool, op_id):
                return {"status": "cancelled", "ok": prev_ok + ok_count, "failed": fail_count,
                        "summary": f"Отменено. Готово: {prev_ok + ok_count}, "
                                   f"ошибок: {fail_count}"}
            label = _w._bp_bot_label(t)
            if label in already:
                prev_ok += 1
                await _w._mark_progress(pool, op_id, step_no)
                continue

            target = await _ca.read_profile(sess, t["token"], fields, langs,
                                            username=t.get("username") or "")
            plan = _ca.build_plan(source, target, fields, settings, index=step_no)

            before = _ca.snapshot_before(plan)
            if before:
                try:
                    await pool.execute(
                        "INSERT INTO bulk_edit_snapshots(owner_id, op_id, entity_type, "
                        "target_id, before) VALUES($1,$2,'bot',$3,$4::jsonb)",
                        owner_id, op_id, int(t["bot_id"]),
                        json.dumps(before, ensure_ascii=False))
                except Exception as _se:  # noqa: BLE001 — снимок best-effort
                    _w.log.warning("clone_adapt: снимок для отката не снят bot=%s: %s",
                                t.get("bot_id"), _se)

            changes: list[dict] = []
            errors = 0
            applied = 0
            for st in plan:
                row = _ca.public_step(st)
                if st["same"]:
                    row["result"] = "same"
                    changes.append(row)
                    continue
                try:
                    data = await _ca.apply_step(sess, t["token"], st, photo)
                    # setMy* лимитированы сильнее прочих методов: короткий флуд
                    # отсыпаем и пробуем поле ещё раз.
                    if not data.get("ok") and bot_health.classify_error(
                            data.get("description", ""),
                            data.get("error_code")) == bot_health.FLOOD:
                        _ra = bot_api.retry_after_of(data) or 5
                        if _ra <= 30:
                            await _w.cancellable_pause(pool, op_id, _ra + 1, where="clone_adapt")
                            data = await _ca.apply_step(sess, t["token"], st, photo)
                except Exception as e:  # noqa: BLE001 — провал поля, не всей операции
                    data = None
                    row["result"] = "error"
                    row["reason"] = _w._bp_reason(st["label"], exc=e)
                    errors += 1
                if data is not None:
                    if data.get("ok"):
                        row["result"] = "ok"
                        applied += 1
                    else:
                        row["result"] = "error"
                        row["reason"] = _w._bp_reason(st["label"], data)
                        errors += 1
                changes.append(row)

            if errors and not applied:
                status = "error"
            elif errors:
                status = "partial"
            elif applied:
                status = "ok"
            else:
                status = "same"
            summary_line = (
                f"{src_label} → {label}: изменено {applied}, совпадало "
                f"{sum(1 for c in changes if c['result'] == 'same')}"
                + (f", ошибок {errors}" if errors else ""))

            try:
                await pool.execute(
                    "INSERT INTO clone_adapt_history (owner_id, source_bot_id, target_bot_id, "
                    "fields, status, details, op_id, changes, settings) "
                    "VALUES ($1,$2,$3,$4,$5,$6,$7,$8::jsonb,$9::jsonb)",
                    owner_id, source_bot_id, int(t["bot_id"]), ",".join(fields), status,
                    summary_line[:500], op_id, json.dumps(changes, ensure_ascii=False),
                    settings_json)
            except Exception as _he:  # noqa: BLE001 — история не стоит клона
                _w.log.warning("clone_adapt: история не записана bot=%s: %s",
                            t.get("bot_id"), _he)

            if status in ("ok", "same"):
                if status == "ok":
                    ok_count += 1
                else:
                    same_count += 1
                await _w._journal_done(pool, op_id, step_no, label, summary_line[:900])
            else:
                fail_count += 1
                reasons = "; ".join(c.get("reason", "") for c in changes if c.get("reason"))
                # Ошибка прошлого прогона по этой же цели устарела.
                await _w._safe_execute(
                    pool, "DELETE FROM operation_log WHERE op_id=$1 AND target=$2 "
                    "AND status='error'", op_id, label, log_ctx=f" clone_adapt op={op_id}")
                await _w._journal_write(
                    pool,
                    "INSERT INTO operation_log(op_id, step_num, target, status, message, outcome) "
                    "VALUES($1,$2,$3,'error',$4,$5)",
                    op_id, step_no, label, (_jm := f"{summary_line}. {reasons}"[:900]), _outcomes.classify_message(_jm),
                    log_ctx=f" clone_adapt op={op_id}")
            await _w._mark_progress(pool, op_id, step_no)
            # Пауза между ботами бережёт лимиты Bot API на setMy*; отмену
            # замечает и посреди паузы.
            if step_no < len(targets):
                await _w.cancellable_pause(pool, op_id, 1, where="clone_adapt")

    done = prev_ok + ok_count + same_count
    _prev = f" (из них {prev_ok} — в прошлых прогонах)" if prev_ok else ""
    _same = f", уже совпадало у {same_count}" if same_count else ""
    if fail_count:
        summary = (f"🔄 Клон {src_label}: готово {done} из {len(targets)}{_prev}{_same}, "
                   f"с ошибками: {fail_count} — причины в истории модуля")
    else:
        summary = f"🔄 Клон {src_label}: готово {done} из {len(targets)}{_prev}{_same}"
    return {"status": "done" if done else "failed",
            "ok": prev_ok + ok_count + same_count, "failed": fail_count,
            "summary": summary}


# Импорт ядра в конце модуля: op_worker сам импортирует этот модуль в конце своего,
# так что порядок импорта любой.
from services import op_worker as _w  # noqa: E402

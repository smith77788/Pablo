"""Исполнители семейства «рассылки и публикация»: DM-кампании и разовые рассылки, массовая публикация, рассылка по сети, объявления в группах (R7).

Перенесено из services/op_worker.py без изменений логики (R7). Общие помощники
ядра берутся как _w.<имя> во время вызова, поэтому подмены в тестах
(monkeypatch op_worker.X) действуют как раньше.
"""
from __future__ import annotations

import asyncio
import asyncpg
import json
import random
import time

from services import outcome_codes as _outcomes
from services.token_vault import decrypt_token


async def _exec_dm_campaign(
    pool: asyncpg.Pool, bot: _w.Bot, op_id: int, owner_id: int, params: dict
) -> dict:
    """Execute a DM campaign via dm_engine.run_campaign().

    Params:
      campaign_id (int) — id from dm_campaigns table.

    Progress is tracked in dm_campaigns table (sent_count/total_targets/status).
    The operation_queue entry tracks op-level completion only.
    Cancellation: setting dm_campaigns.status='paused' causes dm_engine inner loop to stop.
    """
    campaign_id = int(params.get("campaign_id", 0))
    if not campaign_id:
        return {
            "status": "failed",
            "summary": "⚠️ DM Campaign: campaign_id missing in params",
        }

    # Verify campaign exists and belongs to this owner
    campaign = await _w._safe_fetchrow(
        pool,
        "SELECT id, name, status, owner_id FROM dm_campaigns WHERE id=$1 AND owner_id=$2",
        campaign_id,
        owner_id,
        log_ctx=f"[dm_campaign_check op={op_id}]",
    )
    if not campaign:
        return {
            "status": "failed",
            "summary": f"⚠️ DM Campaign #{campaign_id} not found or wrong owner",
        }

    if await _w._is_cancelled(pool, op_id):
        # Cancelled before starting — mark campaign paused so user can resume later
        await _w._safe_execute(
                pool,
            "UPDATE dm_campaigns SET status='paused' WHERE id=$1", campaign_id
        )
        return {"status": "cancelled", "summary": "Operation cancelled before start"}

    from services import dm_engine as _dme
    from services.dm_engine import run_campaign

    try:
        _stopped_by = await run_campaign(pool, bot, campaign_id, op_id=op_id)
    except asyncio.CancelledError:
        # op_worker cancelled this asyncio task — mark campaign paused
        try:
            await pool.execute(
                "UPDATE dm_campaigns SET status='paused' WHERE id=$1", campaign_id
            )
        except Exception as e:
            _w.log.warning("dm_campaign pause on cancel failed for campaign %d: %s", campaign_id, e)
        raise

    # Кампания встала САМА — дневной лимит флота исчерпан или счёт за сегодня
    # не прочитался. Это не конец рассылки и не пауза владельца: та же
    # операция откладывается (до следующих суток или на пять минут) и
    # продолжит с того же места — журнал кампании не даст написать дважды.
    if _stopped_by in (_dme.CAMPAIGN_DAILY_CAP, _dme.CAMPAIGN_LIMIT_UNREADABLE):
        if _stopped_by == _dme.CAMPAIGN_DAILY_CAP:
            _wait = await _dme.seconds_until_next_day(pool)
            _why = ("Все аккаунты отправили сегодня свой лимит ЛС — кампания "
                    "продолжится завтра сама")
        else:
            _wait = 300
            _why = ("Не прочитался счёт ЛС за сегодня — кампания продолжится "
                    "через 5 минут, чтобы не превысить лимит")
        return {"status": "requeue", "defer_s": _wait, "defer_cause": _stopped_by,
                "reason": _why, "summary": _why}

    # Read final counts from dm_campaigns for the completion summary
    final = await _w._safe_fetchrow(
            pool,
        "SELECT status, sent_count, fail_count, total_targets FROM dm_campaigns WHERE id=$1",
        campaign_id,
    )
    if final:
        sent = final["sent_count"] or 0
        failed = final["fail_count"] or 0
        total = final["total_targets"] or 0
        name = campaign["name"] or f"#{campaign_id}"
        # Кампанию могли поставить на паузу (кнопкой или дневным лимитом) —
        # тогда операция «выполнена», но рассылка НЕ завершена. Раньше в панели
        # операций это выглядело одинаково с честным завершением.
        _paused = final["status"] == "paused"
        _tail = " · ⏸ на паузе, можно возобновить" if _paused else ""
        summary = (f"📨 DM «{name}»: ✅ {sent} отправлено, ❌ {failed} ошибок, "
                   f"📊 {total} всего{_tail}")
        return {
            "status": "done",
            "ok": sent,
            "failed": failed,
            "total": total,
            "paused": _paused,
            "summary": summary,
        }
    return {"status": "done", "summary": f"📨 DM campaign #{campaign_id} completed"}


async def _exec_mass_publish(
    pool: asyncpg.Pool, bot: _w.Bot, op_id: int, owner_id: int, params: dict
) -> dict:
    """Опубликовать сообщение во все управляемые каналы/группы владельца."""
    copy_review = await _w._review_queued_publication_copy(pool, owner_id, op_id, params)
    if copy_review:
        return {"status": "failed", "summary": copy_review}

    from services import account_manager, postbot

    target = params.get("target", "channels")
    if params.get("project_id") is not None:
        from services.network_builder import (
            project_pilot_enabled, project_publish_channels, project_publish_scope_was_detached,
        )
        from services.security import selection_ids, tg_id, validate_integer

        if not project_pilot_enabled(owner_id):
            return _w._project_publication_refused(params, "Доступ к публикациям проекта отозван.")
        project_id = validate_integer(str(params["project_id"]), min_val=1, max_val=2**31 - 1)
        channel_ids, error = selection_ids(params, "channel_ids", what="канал")
        if project_id is None or error or not channel_ids or any(tg_id(cid) is None for cid in channel_ids):
            return _w._project_publication_refused(
                params, "Некорректный список каналов проекта. Подтвердите новый список.")
        channels = await project_publish_channels(pool, owner_id, project_id)
        if not set(channel_ids).issubset({row["channel_id"] for row in channels}):
            return _w._project_publication_refused(
                params, "Каналы больше не доступны в проекте. Подтвердите новый список.")
        if await project_publish_scope_was_detached(
            pool, owner_id, project_id, channel_ids, op_id, since=params.get("_project_scope_since"),
        ):
            return _w._project_publication_refused(
                params, "Канал был отвязан после подтверждения. Подтвердите новый список.")
        target = "channels"

    mp_text = str(params.get("text") or params.get("mp_text") or "").strip()
    postbot_reference = postbot.parse_reference(mp_text)
    if postbot.has_explicit_intent(mp_text) and not postbot_reference:
        return {
            "status": "failed",
            "summary": "⚠️ Неверный формат: укажите @PostBot и один код публикации",
        }

    # Content safety backstop: запрещённый контент (CSAM / терроризм) не публикуется.
    try:
        from services import content_safety

        _v = content_safety.scan_text(mp_text)
        if _v.blocked:
            _w.log.warning(
                "_exec_mass_publish op=%d BLOCKED by content_safety: category=%s rule=%s",
                op_id, _v.category, _v.rule,
            )
            try:
                from services import compliance_engine
                await compliance_engine.record(
                    pool, owner_id, None,
                    op_type="content_block:mass_publish",
                    outcome="blocked", op_id=op_id,
                    params={"category": _v.category, "rule": _v.rule},
                )
            except Exception as e:
                _w.log.warning("compliance_engine record (content_block) failed for op %d: %s", op_id, e)
            # explain() — только оформление. Ошибка форматирования НЕ должна
            # выкидывать из ветки blocked: общий except ниже гасил исключение
            # и публикация запрещённого контента продолжалась.
            reason = f"правило {_v.rule}"
            try:
                reason = f"{content_safety.explain(_v.rule)} (правило {_v.rule})"
            except Exception:
                pass
            return {
                "status": "failed",
                "summary": (
                    "🚫 Публикация заблокирована: запрещённый контент\n"
                    f"Причина: {reason}"
                ),
            }
    except Exception as _cs_err:
        _w.log.debug("_exec_mass_publish content_safety check failed: %s", _cs_err)

    # Виртуальный администратор: авто-блокировка в неручном режиме. content_safety
    # выше ловит запрещённый контент; этот гейт — про КАЧЕСТВО канала (повтор,
    # голос бренда) и срабатывает, только если владелец сам включил semi/авто-
    # режим в «Правилах редактора». В manual-режиме (по умолчанию) не делает
    # ничего — на предпросмотре пост уже показывался с советами. Fail-open:
    # сбой самой проверки публикацию не рушит (см. autonomous_block).
    try:
        from services import editorial_review as _er

        # Публикация в ОДИН канал (так публикует администратор канала) идёт по
        # правилам этого канала; во все каналы — по общим правилам владельца.
        _one = [int(i) for i in (params.get("channel_ids") or [])]
        _ck = str(_one[0]) if len(_one) == 1 else None
        _blocked, _reasons = False, []
        if not postbot_reference:
            _blocked, _reasons = await _er.autonomous_block(pool, owner_id, mp_text, channel_key=_ck)
        if _blocked:
            _w.log.info(
                "_exec_mass_publish op=%d ЗАБЛОКИРОВАНО редактором: %s",
                op_id, "; ".join(_reasons[:3]),
            )
            _why = "\n".join(f"• {r}" for r in _reasons[:5])
            return {
                "status": "failed",
                "summary": (
                    "✍️ Публикация остановлена виртуальным администратором:\n"
                    f"{_why}\n"
                    "Режим редактора можно смягчить в «Каналы → 🧠 Виртуальный "
                    "администратор»."
                ),
            }
    except Exception as _ed_err:
        _w.log.debug("_exec_mass_publish editorial gate failed: %s", _ed_err)

    delay = int(params.get("delay_seconds") or params.get("delay") or 30)
    explicit_channel_ids = [int(i) for i in (params.get("channel_ids") or [])]
    # «Во все каналы» — это ОТСУТСТВИЕ списка. Список, переданный пустым, —
    # пустой выбор: публиковать некуда, а не «во все» (публикация необратима).
    if "channel_ids" in params and params.get("channel_ids") is not None \
            and not explicit_channel_ids:
        return {"status": "failed",
                "summary": "⚠️ Не выбран ни один канал — публикацию не запускали"}
    # Optional media attachment (from Quick Post Wizard step 3)
    media_file_id: str | None = params.get("media_file_id") or None
    media_type: str | None = params.get("media_type") or None
    if postbot_reference and (
        media_file_id or params.get("media_ref_from") or params.get("media_prompt")
        or params.get("media_catalog_token")
    ):
        return {
            "status": "failed",
            "summary": (
                "⚠️ PostBot-публикация уже содержит свои вложения. "
                "Удалите отдельно добавленное медиа"
            ),
        }
    # media_bytes: downloaded once before the loop, re-uploaded per channel via Telethon.
    # Bot API file_ids cannot be used directly by Telethon (different protocol),
    # so we download the file bytes first using the main bot token.
    media_bytes: bytes | None = None
    media_filename: str = "media"
    # Альбом из собственного медиа владельца (media_urls): список (bytes, имя).
    # При одном файле идёт общим одиночным путём (media_bytes); при нескольких —
    # уходит одной группой через post_to_channel(media_items=...).
    album_items: list[tuple[bytes, str]] = []
    if media_file_id and media_type:
        try:
            tg_file = await bot.get_file(media_file_id)
            file_url = tg_file.file_path
            if file_url and not file_url.startswith("http"):
                from config import BOT_TOKEN
                file_url = f"https://api.telegram.org/file/bot{BOT_TOKEN}/{file_url}"
            if file_url:
                import aiohttp as _aiohttp
                async with _aiohttp.ClientSession() as _sess:
                    async with _sess.get(file_url, timeout=_aiohttp.ClientTimeout(total=60)) as _resp:
                        if _resp.status == 200:
                            media_bytes = await _resp.read()
                            # Derive filename from path
                            import os as _os
                            media_filename = _os.path.basename(file_url) or "media"
                        else:
                            _w.log.warning(
                                "_exec_mass_publish op=%d: media download failed status=%d, posting text-only",
                                op_id, _resp.status,
                            )
        except Exception as _media_exc:
            _w.log.warning(
                "_exec_mass_publish op=%d: failed to download media (%s), posting text-only",
                op_id, _media_exc,
            )
            media_bytes = None

    # Своё медиа владельца по ссылкам (media_urls) — фото/видео/файл, одно или
    # альбомом. Скачиваем на исполнителе (SSRF-гард в _download_media обязателен:
    # fetch отложен от момента сабмита, адрес мог смениться). Fail-open, как и у
    # остального медиа: что не скачалось — пропускаем; не скачалось ничего — пост
    # уходит текстом, его не теряем.
    if media_bytes is None and not postbot_reference and params.get("media_urls"):
        from services.dm_engine import _download_media
        _urls = [str(u) for u in (params.get("media_urls") or []) if str(u).strip()][:10]
        for _url in _urls:
            try:
                _mb, _fn = await _download_media(_url)
                if _mb:
                    album_items.append((_mb, _fn or "media"))
            except Exception as _own_exc:
                _w.log.warning(
                    "_exec_mass_publish op=%d: media_url download failed (%s), пропускаю",
                    op_id, _own_exc,
                )
        if album_items:
            # Один файл идёт одиночным путём; тип Telethon определит по байтам/имени,
            # но ветка `media_bytes and media_type` требует непустой media_type.
            media_bytes, media_filename = album_items[0]
            media_type = media_type or "photo"
            if len(album_items) == 1:
                album_items = []
            _w.log.info("_exec_mass_publish op=%d: своё медиа владельца — %d файл(ов)",
                     op_id, len(_urls))

    # Иллюстрация вирт.администратора. Приоритет владельца: если в канале-
    # референсе есть фото — берём ЕГО, иначе генерируем своё (ИИ). И референс,
    # и ИИ дают БАЙТЫ, которые дальше идут общим media-путём (Telethon-переотправка
    # один раз скачанных байт). В очередь кладём только лёгкие подсказки
    # (media_ref_from — список @референсов, media_prompt — текст для ИИ).
    if media_bytes is None and params.get("media_ref_from"):
        try:
            media_bytes = await _w._reference_media_bytes(
                pool, owner_id, params.get("media_ref_from"),
                [int(a) for a in (params.get("account_ids") or [])])
            if media_bytes:
                media_type = media_type or "photo"
                media_filename = "ref_image.jpg"
                _w.log.info("_exec_mass_publish op=%d: фото из референса (%d байт)",
                         op_id, len(media_bytes))
        except Exception:
            _w.log_exc_swallow(_w.log, f"_exec_mass_publish op={op_id}: фото из референса")
            media_bytes = None
    # VA catalog token resolves locally only. Older queued VA private prompts
    # never cross the external image transport; separately requested manual raster
    # media keeps its pre-existing path.
    if media_bytes is None and params.get("source") == "virtual_admin":
        if params.get("media_catalog_token"):
            try:
                from services import va_catalog
                media_bytes = await va_catalog.resolve_bytes(pool, params["media_catalog_token"])
                if media_bytes:
                    media_type = media_type or "photo"
                    media_filename = "va_catalog.png"
            except Exception:
                _w.log.info("VA public catalogue image unavailable")
    elif media_bytes is None and params.get("media_prompt"):
        try:
            from services import va_image
            media_bytes = await va_image.generate_image_bytes(str(params["media_prompt"]))
            if media_bytes:
                media_type = media_type or "photo"
                media_filename = "ai_image.png"
                _w.log.info("_exec_mass_publish op=%d: сгенерирована ИИ-иллюстрация (%d байт)",
                             op_id, len(media_bytes))
        except Exception:
            _w.log_exc_swallow(_w.log, f"_exec_mass_publish op={op_id}: генерация ИИ-картинки")
            media_bytes = None

    from services.va_media import require_download
    media_failure = require_download(params, media_bytes)
    if media_failure:
        return media_failure

    # Brand injection: free-tier users get @MEXAHI3MBOT appended to every channel post
    try:
        from services import brand_injection as _bi
        if not postbot_reference and await _bi.is_user_free_tier(pool, owner_id):
            mp_text = _bi.add_promo(mp_text, html=True)
    except Exception as e:
        _w.log_exc_swallow(_w.log, f"mass_publish brand_injection failed for op {op_id}: {e}")

    if not mp_text:
        return {"status": "failed", "summary": "⚠️ Текст сообщения не указан"}

    # Канал без аккаунта ведёт сам бот; все проверки содержания выше уже пройдены.
    if params.get("via_bot"):
        from services.op_drivers import bot_channel
        if len(explicit_channel_ids) != 1:
            return {"status": "failed", "summary": "⚠️ Бот публикует только в один канал за раз"}
        return await bot_channel._deliver_by_bot(
            pool, bot, op_id, owner_id, explicit_channel_ids[0], mp_text,
            photo=media_bytes if media_type == "photo" else None, pillar=params.get("pillar"))

    # Анти-детект ссылок. Если в тексте есть ссылка/упоминание канала, публикация
    # его «бустит»: та же ссылка в десятки каналов залпом = сигнатура накрутки,
    # за которую Telegram сносит ЦЕЛЕВОЙ канал. Поднимаем межканальный разнос до
    # безопасного минимума (джиттер — ниже в цикле), а форму ссылки варьируем на
    # каждый канал (ниже, _ch_text). Без ссылки всё работает как раньше (no-op).
    from services import link_vary as _link_vary
    _has_channel_link = (
        False if postbot_reference else _link_vary.contains_channel_link(mp_text)
    )
    if _has_channel_link:
        delay = max(delay, _w._LINK_SAFE_MIN_DELAY_S)

    if target == "channels":
        type_filter = "(mc.type = 'channel' OR mc.type IS NULL)"
    elif target == "groups":
        type_filter = "mc.type IN ('megagroup', 'supergroup', 'group', 'chat')"
    else:
        type_filter = "TRUE"

    explicit_acc_ids = [int(i) for i in (params.get("account_ids") or [])]
    accounts_raw = await _w.resource_selector.select_all_active(
        pool,
        owner_id,
        include_ids=explicit_acc_ids or None,
        action_type="mass_publish",
        respect_daily_budget=True,  # долговечность: не грузим исчерпавшие лимит аккаунты
    )
    if not accounts_raw:
        return {"status": "failed",
                "summary": "⚠️ Нет активных аккаунтов (или все исчерпали суточный лимит действий)"}

    accounts_rows = await _w._claim_available_accounts(op_id, accounts_raw, owner_id)
    mp_used_acc_ids = [int(a["id"]) for a in accounts_rows]

    if not accounts_rows:
        return {
            "status": "requeue",
            "summary": "⏳ Mass Publish: флот занят другими операциями — операция в очереди",
        }

    # Account health awareness: filter out banned/restricted accounts before publishing
    try:
        from services import account_health as _ah

        healthy_acc_ids: set[int] = set()
        for _acc in accounts_rows:
            _h = _ah.get_health(_acc["id"])
            if _h.health_score >= 10.0:  # exclude only completely dead accounts
                healthy_acc_ids.add(_acc["id"])
        if healthy_acc_ids != {a["id"] for a in accounts_rows}:
            excluded = len(accounts_rows) - len(healthy_acc_ids)
            _w.log.warning(
                "_exec_mass_publish op=%d: excluded %d unhealthy accounts",
                op_id,
                excluded,
            )
            accounts_rows = [a for a in accounts_rows if a["id"] in healthy_acc_ids]
    except Exception:
        _w.log_exc_swallow(
            _w.log,
            f"_exec_mass_publish op={op_id}: health check failed, using all accounts",
        )

    # Риск-пульс (Волна S/1B, fail-open): дополнительно отсеиваем аккаунты с
    # недавним СЕРЬЁЗНЫМ ограничением (restriction_events) — второй иммунный
    # сигнал помимо account_health.health_score. Публикация с флагнутого аккаунта
    # = быстрый бан. Пустой результат НЕ обнуляет операцию (лучше рискнуть).
    try:
        # ОДИН запрос на весь список вместо запроса на аккаунт.
        _quar = await _w._infra_mem.quarantined_accounts(
            pool, [_acc["id"] for _acc in accounts_rows])
        _kept = [_acc for _acc in accounts_rows if int(_acc["id"]) not in _quar]
        if _kept and len(_kept) != len(accounts_rows):
            _w.log.info("_exec_mass_publish op=%d: пропущено %d аккаунтов в карантине",
                     op_id, len(accounts_rows) - len(_kept))
            accounts_rows = _kept
    except Exception:
        _w.log_exc_swallow(_w.log, f"_exec_mass_publish op={op_id}: quarantine check failed")

    acc_ids = [a["id"] for a in accounts_rows]
    chan_filter = (
        "AND mc.channel_id = ANY($3::bigint[])" if explicit_channel_ids else ""
    )
    fetch_params: list = [owner_id, acc_ids]
    if explicit_channel_ids:
        fetch_params.append(explicit_channel_ids)
    db_pairs = await _w._safe_fetch(
            pool,
        f"SELECT "
        f"mc.channel_id AS id, mc.title, mc.username, mc.access_hash, mc.type, "
        f"a.id AS acc_id, a.session_str, a.first_name, a.phone, "
        f"a.device_model, a.system_version, a.app_version, "
        f"a.lang_code, a.system_lang_code, a.cf_relay_url, a.proxy_id, p.proxy_url, p.geo_country "
        f"FROM managed_channels mc "
        f"JOIN tg_accounts a ON a.id = mc.acc_id AND a.is_active = TRUE AND a.session_str IS NOT NULL "
        f"LEFT JOIN user_proxies p ON p.id = a.proxy_id AND p.is_active = TRUE "
        f"WHERE mc.owner_id = $1 AND mc.acc_id = ANY($2::bigint[]) AND {type_filter} {chan_filter} "
        f"ORDER BY mc.channel_id, a.id",
        *fetch_params,
    )
    # Каналы, заблокированные Telegram, из публикации выпадают: пост в такой
    # канал не увидит никто, а попытка — лишнее действие аккаунта рядом с
    # забаненной сущностью. Отметку ставит сверка (drift_detector) и снимает,
    # когда Telegram блокировку убрал. Чтение fail-open: без отметок публикуем
    # как раньше — блокировка всё равно вернётся ошибкой по каналу.
    _tg_blocked_skipped = 0
    try:
        _tg_blocked = await _w._tg_blocked_channel_ids(
            pool, owner_id, [int(r["id"]) for r in db_pairs])
    except Exception:
        _tg_blocked = set()
        _w.log_exc_swallow(_w.log, f"_exec_mass_publish op={op_id}: отметки блокировок не прочитаны")
    if _tg_blocked:
        db_pairs = [r for r in db_pairs if int(r["id"]) not in _tg_blocked]
        _tg_blocked_skipped = len(_tg_blocked)
        _w.log.info("_exec_mass_publish op=%d: пропущено %d каналов, заблокированных Telegram",
                 op_id, _tg_blocked_skipped)

    try:
        stale_ids = await _w._channels_changed_after_queueing(
            pool, owner_id, ("mass_publish", "quick_post"), await _w.journal_op_ids(pool, op_id),
            sorted({int(row["id"]) for row in db_pairs} | set(explicit_channel_ids)),
            since=params.get("_publication_catalog_since"),
        )
    except (Exception, asyncio.CancelledError):
        await _w.release_accounts(mp_used_acc_ids)
        raise

    if not db_pairs and not stale_ids:
        await _w.release_accounts(mp_used_acc_ids)
        return {
            "status": "done",
            "ok": 0,
            "failed": 0,
            "summary": ("Нет каналов для рассылки: все выбранные заблокированы Telegram"
                        if _tg_blocked_skipped else "Нет каналов для рассылки"),
        }

    acc_map = {a["id"]: dict(a) for a in accounts_rows}
    target_map: dict[int, dict] = {}
    for row in db_pairs:
        acc = acc_map.get(row["acc_id"])
        if not acc:
            continue
        channel_id = int(row["id"])
        if channel_id not in target_map:
            target_map[channel_id] = {
                "dialog": {
                    "id": row["id"],
                    "title": row["title"],
                    "username": row["username"] or "",
                    "access_hash": row["access_hash"] or 0,
                    "type": row["type"] or "channel",
                },
                "accounts": [],
            }
        target_map[channel_id]["accounts"].append(acc)

    for channel_id in sorted(stale_ids - target_map.keys()):
        target_map[channel_id] = {"dialog": {"id": channel_id}, "accounts": []}
    targets = list(target_map.values())
    total = len(targets)
    await _w._safe_execute(
            pool,
        "UPDATE operation_queue SET total_items=$1 WHERE id=$2", total, op_id
    )

    # Pre-scan: for channels without access_hash AND without username,
    # do one full dialog scan per account to resolve missing hashes before the main loop.
    # Persists resolved hashes to DB so future runs use the fast path (Strategy 1).
    _needs_hash = [t for t in targets if t["dialog"]["id"] not in stale_ids
                   and not t["dialog"]["access_hash"] and not t["dialog"].get("username")]
    if _needs_hash:
        _prescan_accs: dict[int, dict] = {}
        for _t in _needs_hash:
            for _a in _t["accounts"]:
                if _a["id"] not in _prescan_accs:
                    _prescan_accs[_a["id"]] = _a
        _w.log.info("mass_publish op=%d: pre-scanning %d accounts for %d channels without access_hash",
                 op_id, len(_prescan_accs), len(_needs_hash))
        for _pa in _prescan_accs.values():
            try:
                _all_dlg = await account_manager.get_dialogs(_pa["session_str"], limit=None, _acc=_pa) or []
                _dlg_map: dict[int, int] = {
                    int(d["id"]): int(d["access_hash"])
                    for d in _all_dlg
                    if d.get("access_hash")
                }
                for _t in _needs_hash:
                    _d = _t["dialog"]
                    _cid = int(_d["id"])
                    if not _d["access_hash"] and _cid in _dlg_map:
                        _d["access_hash"] = _dlg_map[_cid]
                        try:
                            await pool.execute(
                                "UPDATE managed_channels SET access_hash=$1 "
                                "WHERE owner_id=$2 AND channel_id=$3 AND (access_hash IS NULL OR access_hash=0)",
                                _dlg_map[_cid], owner_id, _cid,
                            )
                        except Exception as e:
                            _w.log.warning("mass_publish pre-scan: persist access_hash failed for ch=%s: %s", _cid, e)
            except asyncio.CancelledError:
                raise
            except Exception as _pe:
                _w.log.warning("mass_publish op=%d: pre-scan failed for acc=%s: %s", op_id, _pa.get("id"), _pe)

    ok_count = 0
    fail_count = 0
    failed_channels: list[str] = []
    published_to: list[str] = []
    isolated_accounts: set[int] = set()
    # Spintax НА КАНАЛ: одинаковый текст во все каналы разом — палевная сигнатура
    # координации (Telegram это ловит). Если в тексте есть {A|B} — каждый канал
    # получает свой вариант; без spintax expand возвращает текст как есть (no-op).
    from services.dm_engine import expand_spintax as _expand_spintax

    # Идемпотентность повтора. Повтор (автоматический после FloodWait/сети или
    # ручной) запускает исполнителя заново с done_items=0, и он проходит ВЕСЬ
    # список каналов сначала — включая те, куда пост уже ушёл. Это вторая
    # публикация в канал: мусор у подписчиков, сожжённый лимит аккаунта и лишний
    # повод для флуда. На первом прогоне журнал пуст, поэтому множество пустое и
    # поведение не меняется.
    _already_published = await _w.completed_targets(pool, op_id)
    if _already_published:
        _w.log.info(
            "mass_publish op=%d: повтор — %d каналов уже опубликованы, пропускаем",
            op_id, len(_already_published),
        )

    for idx, target_entry in enumerate(targets, 1):
        dialog = target_entry["dialog"]
        if str(dialog["id"]) in _already_published:
            # Считаем успехом: цель операции достигнута на прошлом прогоне, и
            # итоговые счётчики должны описывать ВСЮ операцию, а не только
            # добор. Иначе повтор отчитывался бы «1 из 60» на выполненной работе.
            ok_count += 1
            await _w._safe_execute(
                pool,
                "UPDATE operation_queue SET done_items=done_items+1 WHERE id=$1",
                op_id,
            )
            continue
        if dialog["id"] in stale_ids:
            fail_count += 1
            failed_channels.append(str(dialog["id"]))
            await _w._record_stale_publication_target(pool, op_id, idx, dialog["id"])
            continue
        candidate_accounts = [
            _acc
            for _acc in target_entry["accounts"]
            if _acc["id"] not in isolated_accounts
        ]
        # Остывание после FloodWait — такая же причина не брать аккаунт, как
        # сетевая изоляция. Пауза назначена АККАУНТУ на метод публикации, а не
        # каналу: пост в окно паузы вернёт новый FloodWait и продлит штраф.
        # Этот канал нередко ведут несколько аккаунтов — берём отдохнувший;
        # если все остывают, короткий остаток досиживаем, а длинный ждём в
        # очереди (повтор пропустит уже опубликованные каналы).
        _ready_accounts = [
            _acc for _acc in candidate_accounts
            if _w._flood_cooldown_left(int(_acc["id"])) <= 0
        ]
        if candidate_accounts and not _ready_accounts:
            _cool_left = min(
                _w._flood_cooldown_left(int(_acc["id"])) for _acc in candidate_accounts)
            if _cool_left > _w._FLOOD_INLINE_MAX_S:
                _w.log.warning(
                    "mass_publish op=%d: все аккаунты канала %s под паузой ещё "
                    "%.0fс — откладываем операцию, слот и флот не держим",
                    op_id, dialog["id"], _cool_left)
                await _w.release_accounts(mp_used_acc_ids)
                return {
                    "status": "requeue",
                    "defer_s": int(_cool_left) + 60,
                    "reason": (
                        f"Telegram назначил паузу {int(_cool_left) // 60} мин — "
                        f"операция продолжится автоматически"),
                    "ok": ok_count,
                    "failed": fail_count,
                }
            await _w.bounded_flood_sleep(
                _cool_left + random.uniform(2, 8), "mass_publish_cooldown", pool=pool, op_id=op_id)
        else:
            candidate_accounts = _ready_accounts
        acc = candidate_accounts[0] if candidate_accounts else None
        if await _w._is_cancelled(pool, op_id):
            await _w.release_accounts(mp_used_acc_ids)
            return {
                "status": "cancelled",
                "ok": ok_count,
                "failed": fail_count,
                "failed_channels": failed_channels[:50],
                "summary": f"Отменено. Опубликовано: {ok_count}, ошибок: {fail_count}",
            }
        if acc is None:
            # Изолирован аккаунт ТОЛЬКО этого канала — пропускаем канал, но НЕ
            # обрываем операцию: остальные каналы управляются ДРУГИМИ аккаунтами
            # (mc.acc_id), многие здоровы. Каналы отсортированы по channel_id, т.е.
            # перемешаны по аккаунтам. Раньше здесь было fail_count+=remaining; break
            # — один изолированный аккаунт валил ВСЕ оставшиеся каналы, включая
            # управляемые здоровыми аккаунтами (симптом «3 успеха / 56 ошибок»).
            fail_count += 1
            ch_label = str(dialog.get("title") or dialog["id"])[:60]
            if ch_label not in failed_channels:
                failed_channels.append(ch_label)
            await _w._journal_write(
                    pool,
                "INSERT INTO operation_log(op_id, step_num, target, status, message, outcome) "
                "VALUES($1,$2,$3,'error',$4,$5)",
                op_id,
                idx,
                str(dialog["id"]),
                "Аккаунт временно изолирован после сетевого/прокси сбоя", _outcomes.classify_message("Аккаунт временно изолирован после сетевого/прокси сбоя"),
            )
            await _w._safe_execute(
                    pool,
                "UPDATE operation_queue SET done_items=done_items+1 WHERE id=$1",
                op_id,
            )
            continue
        flood_wait = 0
        _published = False
        last_error = ""
        # Use @username as channel ref if access_hash is 0 (faster than iter_dialogs)
        _ch_ref = (
            f"@{dialog['username']}"
            if not dialog["access_hash"] and dialog.get("username")
            else dialog["id"]
        )
        # Код PostBot атомарен: любая подстановка сделает его недействительным.
        if postbot_reference:
            _ch_text = mp_text
        else:
            _ch_text = _expand_spintax(mp_text)
        if _has_channel_link:
            # Форму ссылки варьируем на канал: один и тот же URL во всех постах —
            # самый явный паттерн накрутки. Адрес не меняется, ведёт туда же.
            _ch_text = _link_vary.vary_channel_links(_ch_text, int(dialog["id"]))
        for _attempt in range(2):  # per-item retry: 1 initial + 1 retry on FloodWait
            try:
                result = await account_manager.post_to_channel(
                    acc["session_str"],
                    _ch_ref,
                    _ch_text,
                    access_hash=dialog["access_hash"],
                    username=dialog.get("username") or "",
                    _acc=acc,
                    media_bytes=media_bytes,
                    media_type=media_type,
                    media_filename=media_filename,
                    media_items=album_items or None,
                )
                if result.get("proxy_error"):
                    raise ConnectionError(
                        str(result.get("error", "proxy/network error"))
                    )
                if "error" in result or result.get("banned"):
                    raise Exception(str(result.get("error", "publish error")))
                ok_count += 1
                _published = True
                _ch_title = str(dialog.get("title") or dialog.get("username") or dialog["id"])[:60]
                published_to.append(_ch_title)
                _w._infra_mem.record_account_op(acc["id"], "publish", success=True)
                # Сигнал активности канала: реальная публикация → last_post_at.
                # Кормит ecosystem auto_remove_dead_channels и аналитику (раньше
                # такого сигнала не было нигде). Best-effort — не рушим публикацию.
                try:
                    await pool.execute(
                        "UPDATE managed_channels SET last_post_at=now() "
                        "WHERE owner_id=$1 AND channel_id=$2",
                        owner_id, int(dialog["id"]),
                    )
                except Exception:
                    _w.log_exc_swallow(_w.log, "mass_publish: last_post_at update")
                # target = channel_id, как и в error-ветке ниже. Раньше успех
                # писал ЗАГОЛОВОК канала, а провал — id: сопоставить «уже
                # опубликовано» с «упало» было нечем, поэтому и повтор, и
                # проверка идемпотентности работали вслепую. Заголовок не
                # теряется — он уходит в message (экран деталей печатает
                # «target — message»).
                await _w._journal_write(
                    pool,
                    "INSERT INTO operation_log(op_id, step_num, target, status, message, outcome) "
                    "VALUES($1,$2,$3,'ok',$4,$5)",
                    op_id, idx, str(dialog["id"]), _ch_title, _outcomes.OK,
                    log_ctx=f" [mass_publish op={op_id}]",
                )
                # Content Memory: тело реально опубликованного поста → история канала.
                # Кормит антиповтор редактора (channel_brain.repetition_check): без неё
                # recent_texts брать неоткуда. Best-effort — не рушим публикацию.
                try:
                    from services import content_memory
                    await content_memory.record_published(
                        pool, owner_id, str(dialog["id"]), _ch_text, op_id=op_id,
                        pillar=params.get("pillar"),
                        msg_id=(result or {}).get("msg_id"),
                    )
                except Exception:
                    _w.log_exc_swallow(_w.log, "mass_publish: content_memory record failed")
                await _w._audit(
                    pool,
                    owner_id,
                    "publish",
                    "success",
                    operation_id=op_id,
                    account_id=acc["id"],
                    target=_ch_title,
                )
                try:
                    from services.flood_engine import record_success

                    await record_success(acc["id"], "publish")
                except Exception:
                    _w.log_exc_swallow(_w.log, "mass_publish: record_success failed")
                # Persist resolved access_hash so future publishes use fast path
                _resolved_hash = result.get("resolved_access_hash", 0)
                if _resolved_hash and not dialog.get("access_hash"):
                    try:
                        await pool.execute(
                            "UPDATE managed_channels SET access_hash=$1 "
                            "WHERE owner_id=$2 AND channel_id=$3 AND (access_hash IS NULL OR access_hash=0)",
                            _resolved_hash, owner_id, int(dialog["id"]),
                        )
                        dialog["access_hash"] = _resolved_hash
                    except Exception as e:
                        _w.log_exc_swallow(_w.log, f"mass_publish: persist resolved access_hash failed for ch={dialog['id']}: {e}")
                break  # success — stop retry loop
            except Exception as e:
                err_str = str(e)[:200]
                last_error = err_str
                flood_wait = _w.extract_flood_wait(e, err_str)
                if _w._is_network_or_proxy_error(err_str) or _w._is_dead_session_error(err_str):
                    isolated_accounts.add(acc["id"])
                    if _w._is_dead_session_error(err_str):
                        # Dead session — deactivate account immediately
                        try:
                            await pool.execute(
                                """UPDATE tg_accounts
                                   SET is_active=FALSE, acc_status='session_expired',
                                       status_reason=$2
                                   WHERE id=$1 AND is_active=TRUE""",
                                acc["id"],
                                f"Dead session (mass_publish): {err_str[:180]}",
                            )
                            _w.log.warning(
                                "mass_publish: deactivated dead session account_id=%d: %s",
                                acc["id"], err_str[:100],
                            )
                        except Exception:
                            _w.log_exc_swallow(_w.log, "mass_publish: dead session deactivate failed")
                    else:
                        try:
                            await _w._record_network_isolation(
                                pool,
                                acc["id"],
                                "publish",
                                op_id,
                                err_str,
                            )
                        except Exception:
                            _w.log_exc_swallow(_w.log, "mass_publish: network isolation failed")
                    for fallback_acc in candidate_accounts[1:]:
                        if fallback_acc["id"] in isolated_accounts:
                            continue
                        acc = fallback_acc
                        try:
                            fallback_result = await account_manager.post_to_channel(
                                fallback_acc["session_str"],
                                _ch_ref,
                                _ch_text,
                                access_hash=dialog["access_hash"],
                                username=dialog.get("username") or "",
                                _acc=fallback_acc,
                                media_bytes=media_bytes,
                                media_type=media_type,
                                media_filename=media_filename,
                                media_items=album_items or None,
                            )
                            if fallback_result.get("proxy_error"):
                                raise ConnectionError(
                                    str(
                                        fallback_result.get(
                                            "error", "proxy/network error"
                                        )
                                    )
                                )
                            if "error" in fallback_result or fallback_result.get(
                                "banned"
                            ):
                                raise Exception(
                                    str(
                                        fallback_result.get(
                                            "error", "publish fallback error"
                                        )
                                    )
                                )
                            acc = fallback_acc
                            ok_count += 1
                            _published = True
                            _w._infra_mem.record_account_op(
                                acc["id"], "publish", success=True
                            )
                            await _w._audit(
                                pool,
                                owner_id,
                                "publish",
                                "success",
                                operation_id=op_id,
                                account_id=acc["id"],
                                target=str(dialog.get("title") or dialog["id"])[:100],
                            )
                            try:
                                from services.flood_engine import record_success

                                await record_success(acc["id"], "publish")
                            except Exception:
                                _w.log_exc_swallow(
                                    _w.log, "mass_publish: record_success failed"
                                )
                            break
                        except Exception as fallback_exc:
                            err_str = str(fallback_exc)[:200]
                            last_error = err_str
                            if _w._is_network_or_proxy_error(err_str) or _w._is_dead_session_error(err_str):
                                isolated_accounts.add(fallback_acc["id"])
                                if _w._is_dead_session_error(err_str):
                                    try:
                                        await pool.execute(
                                            """UPDATE tg_accounts
                                               SET is_active=FALSE, acc_status='session_expired',
                                                   status_reason=$2
                                            WHERE id=$1 AND is_active=TRUE""",
                                            fallback_acc["id"],
                                            f"Dead session (mass_publish fallback): {err_str[:160]}",
                                        )
                                    except Exception as e:
                                        _w.log_exc_swallow(_w.log, f"mass_publish: fallback dead session deactivate failed: {e}")
                                else:
                                    try:
                                        await _w._record_network_isolation(
                                            pool,
                                            fallback_acc["id"],
                                            "publish",
                                            op_id,
                                            err_str,
                                        )
                                    except Exception:
                                        _w.log_exc_swallow(
                                            _w.log,
                                            "mass_publish: fallback network isolation failed",
                                        )
                                continue
                            break
                    break
                if flood_wait and _attempt == 0:
                    # FloodWait on first attempt — sleep and retry once
                    _w.log.warning(
                        "mass_publish: FloodWait %ds on %s, retrying once",
                        flood_wait,
                        dialog.get("title") or dialog["id"],
                    )
                    try:
                        from services.flood_engine import record_flood

                        await record_flood(
                            pool, acc["id"], flood_wait, "publish", op_id
                        )
                    except Exception:
                        _w.log_exc_swallow(_w.log, "mass_publish: record_flood failed")
                    if flood_wait > _w._FLOOD_INLINE_MAX_S:
                        # Длинную паузу пересиживать нельзя: прогон держал бы
                        # слот и арендованные аккаунты часами, ничего не делая.
                        # Откладываем операцию целиком — она возобновится, когда
                        # пауза истечёт, и пропустит уже опубликованные каналы
                        # (completed_targets), так что дублей не будет.
                        await _w.release_accounts(mp_used_acc_ids)
                        return {
                            "status": "requeue",
                            "defer_s": flood_wait + 60,
                            "reason": (
                                f"Telegram назначил паузу {flood_wait // 60} мин — "
                                f"операция продолжится автоматически"
                            ),
                            "ok": ok_count,
                            "failed": fail_count,
                        }
                    await asyncio.sleep(flood_wait + random.uniform(2, 8))
                    continue  # retry
                # Non-retryable failure or second attempt failed
                break

        if not _published:
            fail_count += 1
            err_str = (last_error or "unknown error")[:200]
            ch_label = str(dialog.get("title") or dialog["id"])[:60]
            if ch_label not in failed_channels:
                failed_channels.append(ch_label)
            _w._infra_mem.record_account_op(
                acc["id"], "publish", success=False, error=err_str[:100]
            )
            await _w._audit(
                pool,
                owner_id,
                "publish",
                "flood_wait" if flood_wait else "error",
                operation_id=op_id,
                account_id=acc["id"],
                target=ch_label,
                error_msg=err_str[:200],
                flood_wait_s=flood_wait if flood_wait else None,
            )
            if flood_wait:
                try:
                    from services.flood_engine import record_flood

                    await record_flood(pool, acc["id"], flood_wait, "publish", op_id)
                except Exception:
                    _w.log_exc_swallow(_w.log, "mass_publish: record_flood failed")
            await _w._journal_write(
                    pool,
                "INSERT INTO operation_log(op_id, step_num, target, status, message, outcome) "
                "VALUES($1,$2,$3,'error',$4,$5)",
                op_id,
                idx,
                str(dialog["id"]),
                err_str, _outcomes.classify_message(err_str),
            )

        await _w._safe_execute(
                pool,
            "UPDATE operation_queue SET done_items=done_items+1 WHERE id=$1", op_id
        )
        if delay > 0 and idx < total:
            if flood_wait:
                # Flood-пауза мандатная (Telegram) — не масштабируем губернатором,
                # но и не даём ей остановить весь прогон на часы: следующая цель
                # идёт через другой канал и часто через другой аккаунт.
                await _w.bounded_flood_sleep(
                    max(delay, float(flood_wait) + 5), "mass_publish",
                    pool=pool, op_id=op_id)
            else:
                # Базовый темп — под глобальным губернатором (давление флота).
                # Для публикаций со ссылкой добавляем джиттер: РОВНЫЙ шаг (каждые
                # N секунд ровно) сам по себе машинная сигнатура. Рваный интервал
                # +/- похож на живую редакцию.
                _step = delay
                if _has_channel_link:
                    _step = delay * random.uniform(0.7, 1.6)
                await _w._governed_sleep(pool, owner_id, _step)

    await _w.release_accounts(mp_used_acc_ids)

    # Обновляем прогресс цели в growth_goals (delta = успешных публикаций)
    goal_id_param = params.get("goal_id")
    if goal_id_param and ok_count > 0:
        try:
            await pool.execute(
                "UPDATE growth_goals SET current_value = current_value + $2, updated_at=NOW() WHERE id=$1",
                int(goal_id_param), ok_count,
            )
        except Exception as e:
            _w.log.warning("mass_publish: update growth_goals failed for goal %s: %s", goal_id_param, e)

    parts = [f"Опубликовано: {ok_count}", f"ошибок: {fail_count}"]
    _summary = ", ".join(parts)
    if _tg_blocked_skipped:
        _summary += (f". Пропущено каналов, заблокированных Telegram: "
                     f"{_tg_blocked_skipped}")
    if stale_ids:
        _summary += f". {_w._STALE_PUBLICATION_TARGET}"
    if _has_channel_link and ok_count > 0:
        # Владелец должен понимать природу риска: код снизил сигнатуру, но
        # окончательно сохранность целевого канала решают его прогретость и то,
        # не льётся ли ссылка отовсюду залпом.
        _summary += (
            "\n\n🔗 <b>В посте ссылка на канал — включён безопасный режим</b>\n"
            "Форма ссылки разнесена по каналам, паузы увеличены. Чтобы целевой "
            "канал не сняли за «накрутку»: не публикуйте ссылку сразу во все "
            "каналы, прогрейте целевой канал (посты, подписчики, возраст) и "
            "добавляйте ссылочную массу постепенно."
        )
    return {
        "status": "failed" if stale_ids and not ok_count else "done",
        "ok": ok_count,
        "failed": fail_count,
        "failed_channels": failed_channels[:50],
        "published_to": published_to[:50],
        "summary": _summary,
    }


async def _exec_network_broadcast(
    pool: asyncpg.Pool, bot: "_w.Bot", op_id: int, owner_id: int, params: dict
) -> dict:
    """Выполнить сетевую рассылку по сегменту через broadcaster."""
    from collections import defaultdict

    text: str = str(params.get("text") or "").strip()
    segment: str = str(params.get("segment") or "all_each")
    lang: str = str(params.get("lang") or "")
    selected_bot_ids: list[int] = [int(x) for x in (params.get("selected_bot_ids") or [])]
    cluster_name: str = str(params.get("cluster_name") or "")
    _bc_buttons = params.get("buttons") or None

    if not text:
        return {"status": "failed", "summary": "⚠️ Текст рассылки не указан"}

    bots_all = await _w.db.get_bots(pool, owner_id)
    if not bots_all:
        return {"status": "failed", "summary": "⚠️ Нет ботов для рассылки"}

    # Apply segment filter to bot list
    if segment == "selected_bots" and selected_bot_ids:
        bots = [b for b in bots_all if b["bot_id"] in set(selected_bot_ids)]
    elif segment == "cluster" and cluster_name:
        cluster_bot_rows = await _w._safe_fetch(
                pool,
            "SELECT bot_id FROM managed_bots WHERE added_by=$1 AND cluster=$2 AND is_active=TRUE",
            owner_id, cluster_name,
        )
        cluster_ids = {r["bot_id"] for r in cluster_bot_rows}
        bots = [b for b in bots_all if b["bot_id"] in cluster_ids]
    else:
        bots = list(bots_all)

    if not bots:
        return {"status": "failed", "summary": "⚠️ Нет ботов в выбранном сегменте"}

    total_started = 0
    total_users = 0
    # Боты, по которым рассылка НЕ пошла (не создалась строка, не записалась
    # отметка о запуске). Без этого счёта отказ был невидим: `_nb_launch`
    # возвращал False, ветка делала `continue`, и операция на сегменте с живой
    # аудиторией закрывалась словами «нет пользователей в выбранном сегменте».
    deferred: list[int] = []
    # Что УЖЕ заведено предыдущим прогоном этой же операции. Операция может быть
    # повторена (упал воркер на середине списка ботов, таймаут, ручной повтор), а
    # раньше повтор заводил по каждому боту НОВУЮ рассылку с новым id: журнал
    # доставок ведётся по id рассылки, поэтому вся аудитория уже обработанных
    # ботов получала сообщение второй раз. Теперь запущенные боты записываются в
    # params по ходу дела и на повторе пропускаются.
    try:
        _nb_already = {int(x) for x in (params.get("launched_bot_ids") or [])}
    except (TypeError, ValueError):
        _nb_already = set()
    try:
        launched_bc_ids: list[int] = [int(x) for x in (params.get("launched_bc_ids") or [])]
    except (TypeError, ValueError):
        launched_bc_ids = []

    await _w._safe_execute(
            pool,
        "UPDATE operation_queue SET total_items=$1 WHERE id=$2", len(bots), op_id
    )

    # Pass None for session — broadcaster.run() creates its own session per task
    # (avoids closed-session bug when ClientSession exits before background tasks start)
    if segment in ("all_each", "selected_bots", "cluster"):
        for b in bots:
            if await _w._is_cancelled(pool, op_id):
                await _w._stop_broadcasts(pool, op_id, owner_id)
                return {
                    "status": "cancelled",
                    "ok": total_started,
                    "summary": f"Отменено. Запущено {total_started} из {len(bots)} ботов",
                }
            try:
                rows = await pool.fetch(
                    "SELECT user_id FROM bot_users WHERE bot_id=$1 AND is_active=TRUE "
                    "AND is_blocked=FALSE AND suspect=FALSE", b["bot_id"]
                )
            except Exception:
                _w.log.warning("network_broadcast op=%d: fetch users failed bot=%s", op_id, b.get("bot_id"), exc_info=True)
                rows = []
            ids = [r["user_id"] for r in rows]
            if not ids:
                continue
            # Единица прогресса — ЗАПУЩЕННЫЕ БОТЫ (total_items=len(bots)), а не
            # получатели: прибавка len(ids) переполняла done_items выше total_items.
            if not await _w._nb_launch(
                pool, op_id, owner_id, b["bot_id"], b["token"], text, ids,
                _bc_buttons, subset=False, order=total_started,
                params=params, launched_bc_ids=launched_bc_ids, already=_nb_already,
                deferred=deferred, username=b.get("username"),
            ):
                continue
            total_started += 1
            total_users += len(ids)

    elif segment == "unique":
        users = await _w.db.get_unique_network_users(pool, owner_id)
        by_bot: dict = defaultdict(list)
        token_map: dict = {}
        username_map: dict = {x["bot_id"]: x.get("username") for x in bots_all}
        for u in users:
            by_bot[u["bot_id"]].append(u["user_id"])
            token_map[u["bot_id"]] = u["token"]
        for bid, ids in by_bot.items():
            if await _w._is_cancelled(pool, op_id):
                await _w._stop_broadcasts(pool, op_id, owner_id)
                return {
                    "status": "cancelled",
                    "ok": total_started,
                    "summary": f"Отменено. Запущено {total_started} ботов",
                }
            # Единица прогресса — ЗАПУЩЕННЫЕ БОТЫ (total_items=len(bots)), а не
            # получатели: прибавка len(ids) переполняла done_items выше total_items.
            if not await _w._nb_launch(
                pool, op_id, owner_id, bid, token_map[bid], text, ids,
                _bc_buttons, subset=True, order=total_started,
                params=params, launched_bc_ids=launched_bc_ids, already=_nb_already,
                deferred=deferred, username=username_map.get(bid),
            ):
                continue
            total_started += 1
            total_users += len(ids)

    elif segment in ("cold_all", "lost_all"):
        days_from = 30 if segment == "lost_all" else 7
        days_to = None if segment == "lost_all" else 30
        for b in bots:
            if await _w._is_cancelled(pool, op_id):
                await _w._stop_broadcasts(pool, op_id, owner_id)
                return {
                    "status": "cancelled",
                    "ok": total_started,
                    "summary": f"Отменено. Запущено {total_started} из {len(bots)} ботов",
                }
            ids = await _w.db.get_inactive_user_ids(pool, b["bot_id"], days_from, days_to)
            if not ids:
                continue
            # Единица прогресса — ЗАПУЩЕННЫЕ БОТЫ (total_items=len(bots)), а не
            # получатели: прибавка len(ids) переполняла done_items выше total_items.
            if not await _w._nb_launch(
                pool, op_id, owner_id, b["bot_id"], b["token"], text, ids,
                _bc_buttons, subset=True, order=total_started,
                params=params, launched_bc_ids=launched_bc_ids, already=_nb_already,
                deferred=deferred, username=b.get("username"),
            ):
                continue
            total_started += 1
            total_users += len(ids)

    elif segment == "lang":
        for b in bots:
            if await _w._is_cancelled(pool, op_id):
                await _w._stop_broadcasts(pool, op_id, owner_id)
                return {
                    "status": "cancelled",
                    "ok": total_started,
                    "summary": f"Отменено. Запущено {total_started} из {len(bots)} ботов",
                }
            try:
                rows = await pool.fetch(
                    "SELECT user_id FROM bot_users WHERE bot_id=$1 AND language_code=$2 "
                    "AND is_active=TRUE AND is_blocked=FALSE AND suspect=FALSE",
                    b["bot_id"], lang,
                )
            except Exception:
                _w.log.warning("network_broadcast op=%d: fetch lang users failed bot=%s", op_id, b.get("bot_id"), exc_info=True)
                rows = []
            ids = [r["user_id"] for r in rows]
            if not ids:
                continue
            # Единица прогресса — ЗАПУЩЕННЫЕ БОТЫ (total_items=len(bots)), а не
            # получатели: прибавка len(ids) переполняла done_items выше total_items.
            if not await _w._nb_launch(
                pool, op_id, owner_id, b["bot_id"], b["token"], text, ids,
                _bc_buttons, subset=True, order=total_started,
                params=params, launched_bc_ids=launched_bc_ids, already=_nb_already,
                deferred=deferred, username=b.get("username"),
            ):
                continue
            total_started += 1
            total_users += len(ids)

    if total_started == 0:
        if deferred:
            # Не «нет пользователей», а отказ защиты: аудитория была.
            return {
                "status": "failed",
                "ok": 0,
                "summary": (
                    f"⚠️ Рассылка не запущена: ни один бот не закреплён за "
                    f"операцией (пропущено {len(deferred)} из {len(bots)}). "
                    f"База не приняла отметку о запуске, а без неё повтор "
                    f"отправил бы сообщение той же аудитории второй раз. "
                    f"Попробуйте запустить ещё раз."
                ),
            }
        return {
            "status": "done",
            "ok": 0,
            "summary": "⚠️ Нет пользователей в выбранном сегменте — рассылка не запущена",
        }

    # Единица прогресса меняется на ПОЛУЧАТЕЛЕЙ: пока шёл цикл запуска, ею были
    # боты (`total_items=len(bots)`), а дальше операция сопровождает доставку, и
    # «сколько сделано» — это обработанные получатели по всем ботам. Так же
    # считает одиночная рассылка.
    await _w._safe_execute(
            pool,
        "UPDATE operation_queue SET total_items=$1, done_items=0 WHERE id=$2",
        total_users, op_id,
    )

    segment_labels = {
        "all_each": "Все боты → своей аудитории",
        "unique": "Уникальные пользователи",
        "cold_all": "Холодные (7–30 дн)",
        "lost_all": "Потерянные (30+ дн)",
        "lang": f"По языку: {lang}",
        "selected_bots": f"Выбранные боты ({total_started})",
        "cluster": f"Кластер «{cluster_name}» ({total_started} {_w.plural(total_started, 'бот', 'бота', 'ботов')})",
    }
    label = segment_labels.get(segment, segment)

    # Запуск задач — не исход. Операция сопровождает залп до конца: иначе она
    # закрывалась «готово, получателей 40 000» до первого отправленного
    # сообщения, остановить её было уже нельзя, а обрыв проходил как успех.
    res = await _w._await_network_broadcasts(pool, op_id, owner_id, launched_bc_ids, total_users)
    res["bots_started"] = total_started
    res["summary"] = (
        f"{res.get('summary') or ''}\n"
        f"Сегмент: {label}\n"
        f"Ботов: {total_started}, получателей: {format(total_users, ',').replace(',', ' ')}"
    ).strip()
    if deferred:
        # Работа была, но не доведена — это 'partial', а не «готово». Молчать
        # нельзя: аудитория пропущенных ботов сообщения не получила, и владелец
        # узнаёт об этом только отсюда.
        res["deferred_bots"] = len(deferred)
        if res.get("status") == "done":
            res["status"] = "partial"
        # Слово «partial» само до очереди НЕ доходит: исход считает
        # op_status.classify_final, и считает по счётчикам — при ok>0 и
        # failed=0 он скажет «выполнено». Пропущенный бот — это непройденная
        # единица работы, и он обязан попасть в failed. Единица здесь бот, а не
        # получатель (их считает total_items), поэтому число в сводке даётся
        # отдельной строкой — счётчик нужен исходу, а владельцу нужна правда о
        # ботах.
        res["failed"] = int(res.get("failed") or 0) + len(deferred)
        res["summary"] = (
            f"{res['summary']}\n"
            f"⚠️ Пропущено ботов: {len(deferred)} — их не удалось закрепить за "
            f"операцией, сообщение их аудитории не отправлено."
        )
    return res


def group_announce_cap(raw) -> int:
    """Потолок владельца (params.per_day) с безопасным дефолтом и потолком."""
    try:
        n = int(raw)
    except (TypeError, ValueError):
        n = 0
    if n <= 0:
        return _w.GROUP_ANNOUNCE_DAILY_CAP
    return min(n, _w.GROUP_ANNOUNCE_DAILY_CAP_MAX)


def announce_plan(total: int, cap: int, sent_today: int,
                  gap_s: tuple[float, float] | None = None) -> dict:
    """Что на самом деле произойдёт с объявлением: сегодня, завтра, сколько ждать.

    РАЗРЫВ, который это закрывает: исполнитель держит суточный потолок на
    аккаунт и продолжает назавтра, а экран говорил «Объявление запущено ·
    групп: 100» — то есть обещал сотню там, где сегодня уйдёт тридцать.
    """
    total = max(0, int(total or 0))
    cap = max(1, int(cap or 1))
    sent_today = max(0, int(sent_today or 0))
    left_today = max(0, cap - sent_today)
    today = min(total, left_today)
    rest = total - today
    # Дни считаем по полным суткам потолка: остаток идёт следующими сутками.
    days = 1 + (rest + cap - 1) // cap if rest else (1 if today else 0)
    lo, hi = gap_s or _w.GROUP_ANNOUNCE_GAP_S
    mid = (float(lo) + float(hi)) / 2
    minutes_today = int(round(today * mid / 60)) if today else 0
    return {"total": total, "cap": cap, "sent_today": sent_today,
            "today": today, "rest": rest, "days": days,
            "minutes_today": minutes_today,
            "gap_s": [int(lo), int(hi)]}


def announce_plan_words(plan: dict) -> str:
    """План объявления словами владельца — без обещаний, которых не будет."""
    total = int(plan.get("total") or 0)
    if not total:
        return "групп нет — отправлять некуда"
    today = int(plan.get("today") or 0)
    if not today:
        return (f"сегодня с этого аккаунта уже ушло {int(plan.get('sent_today') or 0)} "
                f"объявлений — потолок суток исчерпан, отправка начнётся завтра")
    bits = [f"сегодня уйдёт в {today} из {total}"]
    if plan.get("rest"):
        bits.append(f"остальные {int(plan['rest'])} — следующими сутками "
                    f"(всего {int(plan.get('days') or 1)} дн.)")
    bits.append(f"сегодняшняя часть займёт около {int(plan.get('minutes_today') or 0)} мин. "
                f"(пауза {plan['gap_s'][0]}–{plan['gap_s'][1]} с между группами)")
    return "; ".join(bits)


async def _group_announces_today(pool, owner_id: int, acc_id: int) -> int:
    """Сколько объявлений этот аккаунт уже отправил в группы за сутки (по часам
    базы), всеми рассылками владельца. Бросает на сбое: без счёта потолок не
    держится, и операция уходит на повтор, а не шлёт вслепую."""
    return int(await pool.fetchval(
        "SELECT count(*) FROM operation_log l JOIN operation_queue q ON q.id = l.op_id "
        "WHERE q.owner_id=$1 AND q.op_type='group_announce' "
        "AND q.params->>'acc_id' = $2::text AND l.status='ok' "
        "AND l.created_at >= date_trunc('day', now())",
        owner_id, str(int(acc_id))) or 0)


async def _exec_group_announce(
    pool: asyncpg.Pool, bot: _w.Bot, op_id: int, owner_id: int, params: dict
) -> dict:
    """Рассылка объявления во все группы выбранного аккаунта."""
    from services import account_manager
    # Anti-detection: свой вариант текста на каждую группу (spintax; no-op без него).
    from services.dm_engine import expand_spintax as _expand_spintax

    acc_id = int(params.get("acc_id", 0))
    text = params.get("text", "")
    if not acc_id or not text:
        return {"status": "failed", "reason": "Не указан аккаунт или текст"}

    row = await _w._safe_fetchrow(
            pool,
        "SELECT id, session_str, first_name, phone, device_model, system_version, app_version, "
        "lang_code, system_lang_code, "
        "(SELECT proxy_url FROM user_proxies up WHERE up.id=tg_accounts.proxy_id AND up.is_active=TRUE) AS proxy_url "
        "FROM tg_accounts WHERE id=$1 AND owner_id=$2 AND is_active=TRUE AND session_str IS NOT NULL",
        acc_id, owner_id,
    )
    if not row:
        return {"status": "failed", "reason": "Аккаунт не найден или неактивен"}
    acc = dict(row)

    # Отказной захват: объявление рассылается живой сессией этого аккаунта.
    if not await _w.try_claim_account(int(acc["id"])):
        return {"status": "requeue",
                "reason": "Аккаунт занят другой операцией — попробуйте позже"}
    _claimed_acc = int(acc["id"])

    try:

        # Риск-пульс: аккаунт под недавним серьёзным ограничением — рассылка объявлений
        # с него = быстрый бан. Останавливаем ради защиты (снимется автоматически, когда
        # ограничение устареет). fail-open: ошибка проверки не блокирует операцию.
        try:
            if await _w._infra_mem.is_account_quarantined(pool, acc["id"]):
                return {"status": "failed", "reason": "Аккаунт под риск-пульсом (недавнее "
                        "ограничение) — рассылка остановлена для защиты от бана. Повторите позже."}
        except Exception:
            _w.log_exc_swallow(_w.log, f"group_announce op={op_id}: quarantine check failed")

        # Пауза Telegram и мёртвый статус: аккаунт достаётся сырым SELECT по
        # id (владелец указал конкретный), то есть мимо фильтров единой двери
        # resource_selector — проверяем их здесь, иначе одиночные исполнители
        # работают по более слабым правилам, чем массовые.
        _parked = await _w._single_account_parked(pool, int(acc["id"]))
        if _parked:
            return _parked

        # Выбранные владельцем группы (кампания «💬 В чаты» → «Выбрать группы»)
        # берём из managed_channels этого аккаунта: там их id и access_hash.
        # Живой список диалогов тут не годится — он отдаёт первые 50 диалогов,
        # и выбранная группа ниже по списку молча выпала бы из рассылки.
        _picked = [int(x) for x in (params.get("chat_ids") or [])]
        if _picked:
            _rows = await _w._safe_fetch(
                pool,
                "SELECT channel_id AS id, title, access_hash FROM managed_channels "
                "WHERE owner_id=$1 AND acc_id=$2 AND channel_id = ANY($3::bigint[]) "
                "AND type IN ('megagroup','supergroup','group','chat','gigagroup')",
                owner_id, int(acc["id"]), _picked,
            )
            groups = [dict(r) for r in _rows]
            _missing = len(set(_picked)) - len(groups)
        else:
            dialogs = await account_manager.get_dialogs(acc["session_str"], _acc=acc) or []
            groups = [
                d for d in dialogs
                if d.get("type") in ("megagroup", "supergroup", "group", "chat")
            ]
            _missing = 0
        if not groups:
            return {"status": "done", "ok": 0, "fail": 0,
                    "summary": ("Выбранных групп у аккаунта больше нет" if _picked
                                else "Нет групп у аккаунта")}

        total = len(groups)
        await _w._safe_execute(
                pool,"UPDATE operation_queue SET total_items=$1 WHERE id=$2", total, op_id)

        ok_count = 0
        err_count = 0

        # Повтор операции (автоматический после сетевого сбоя/флуда, сброс
        # зависшей, ручной) запускает исполнителя заново с done_items=0, и он
        # идёт по ВСЕМУ списку сначала. Без журнала целей это вторая
        # публикация туда, где пост уже стоит: дубль у подписчиков, сожжённый
        # дневной лимит аккаунта и лишний повод для флуда.
        _already = await _w.completed_targets(pool, op_id)
        if _already:
            _w.log.info("group_announce op=%d: повтор — %d групп уже получили объявление",
                     op_id, len(_already))

        from services import dm_engine as _dme
        _cap = _w.group_announce_cap(params.get("per_day"))
        try:
            _sent_today = await _w._group_announces_today(pool, owner_id, int(acc["id"]))
        except Exception as e:
            _w.log.warning("group_announce op=%d: счёт за сутки не прочитался: %s", op_id, e)
            _why = "Не удалось прочитать, сколько объявлений уже ушло сегодня — повторим позже"
            return {"status": "requeue", "defer_s": 300, "defer_cause": "limit_unreadable",
                    "reason": _why, "summary": _why}

        async def _unmark(key: str) -> None:
            # Telegram цель не рассматривал (флуд, мёртвая сессия, сеть):
            # метка «отправляется» снимается, повтор отправит сюда снова.
            await _w._safe_execute(
                pool, "DELETE FROM operation_log WHERE op_id=$1 AND target=$2 "
                      "AND status='ok' AND message=$3",
                op_id, key, _w._GA_SENDING, log_ctx=f"[group_announce_unmark op={op_id}]")

        async def _settle(key: str, ok: bool, msg: str = "") -> None:
            await _w._safe_execute(
                pool, "UPDATE operation_log SET status=$3, message=$4 "
                      "WHERE op_id=$1 AND target=$2 AND status='ok' AND message=$5",
                op_id, key, "ok" if ok else "error", (msg or None), _w._GA_SENDING,
                log_ctx=f"[group_announce_settle op={op_id}]")

        _posted_now = 0
        for idx, grp in enumerate(groups):
            if await _w._is_cancelled(pool, op_id):
                return {
                    "status": "cancelled",
                    "ok": ok_count,
                    "fail": err_count,
                    "summary": f"Отменено. Отправлено: {ok_count}/{total}",
                }
            _key = str(grp["id"])
            if _key in _already:
                ok_count += 1
                await _w._safe_execute(
                        pool,"UPDATE operation_queue SET done_items=done_items+1 WHERE id=$1", op_id)
                continue
            if _sent_today >= _cap:
                # Потолок суток: та же операция продолжит завтра с этого места
                # (журнал целей не даст повторить уже отправленное).
                _why = (f"Суточный потолок аккаунта ({_cap} объявлений в группы) "
                        f"выбран — продолжим завтра. Отправлено в этот заход: {ok_count}")
                return {"status": "requeue", "defer_s": await _dme.seconds_until_next_day(pool),
                        "defer_cause": "daily_cap", "ok": ok_count, "fail": err_count,
                        "reason": _why, "summary": _why}
            if _posted_now:
                # Пауза между группами — ДО следующего поста, а не после
                # последнего; под губернатором флота и с отменой владельца.
                await _w.cancellable_pause(
                    pool, op_id,
                    await _w._governed_delay(pool, owner_id, random.uniform(*_w.GROUP_ANNOUNCE_GAP_S)),
                    "group_announce_gap")
                if await _w._is_cancelled(pool, op_id):
                    continue
            # НЕОБРАТИМОЕ ОТМЕЧАЕТСЯ ДО НЕГО: метка в журнале — цена поста.
            # Обрыв между постом и записью (деплой, SIGTERM) раньше давал
            # второе такое же объявление в ту же группу на повторе.
            if await _w._journal_write(
                    pool,
                    "INSERT INTO operation_log(op_id, step_num, target, status, message, outcome) "
                    "VALUES($1,$2,$3,$4,$5,$6)", op_id, idx, _key, "ok", (_jm := _w._GA_SENDING), _outcomes.infer("ok", _jm),
                    log_ctx=f"[group_announce_mark op={op_id}]",
                    where="group_announce_mark") == "ERROR":
                err_count += 1
                await _w._safe_execute(
                        pool,"UPDATE operation_queue SET done_items=done_items+1 WHERE id=$1", op_id)
                continue
            access_hash = grp.get("access_hash", 0) or 0
            _ann = _expand_spintax(text)  # свой вариант объявления в эту группу
            _posted_now += 1
            _sent_today += 1
            try:
                result = await account_manager.post_to_channel(
                    acc["session_str"], grp["id"], _ann, access_hash=access_hash, _acc=acc
                )
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                _w.log_exc_swallow(_w.log, "group_announce: post_to_channel grp=%s: %s", grp.get("id"), exc)
                result = {"error": str(exc)[:200]}
            _kind = _dme.classify_send_result(
                result if "error" in result or result.get("banned") else {"ok": True})
            if _kind == "sent":
                ok_count += 1
                await _settle(_key, True)
            elif _kind == "flood" or result.get("flood_wait"):
                await _unmark(_key)
                await _w._note_flood_penalty(pool, int(acc["id"]),
                                          int(result.get("flood_wait") or 600), "post", op_id)
                _wait = int(result.get("flood_wait") or 600) + random.randint(30, 180)
                _why = (f"Telegram попросил паузу (флуд-лимит) — объявления "
                        f"продолжатся позже. Отправлено в этот заход: {ok_count}")
                return {"status": "requeue", "defer_s": _wait, "defer_cause": "flood",
                        "ok": ok_count, "fail": err_count, "reason": _why, "summary": _why}
            elif _kind == "auth":
                await _unmark(_key)
                return {"status": "failed", "ok": ok_count, "fail": err_count,
                        "reason": "Сессия аккаунта недействительна — переподключите аккаунт",
                        "summary": (f"❌ Сессия аккаунта недействительна. Отправлено: "
                                    f"{ok_count} из {total}")}
            elif result.get("proxy_error"):
                await _unmark(_key)
                err_count += 1
            else:
                err_count += 1
                await _settle(_key, False, str(result.get("error") or "banned")[:200])

            await _w._safe_execute(
                    pool,"UPDATE operation_queue SET done_items=done_items+1 WHERE id=$1", op_id)

        return {
            "status": "done",
            "ok": ok_count,
            "fail": err_count,
            "summary": f"📢 Объявление: ✅ {ok_count} ❌ {err_count} из {total} групп"
                       + (f" · не найдено у аккаунта: {_missing}" if _missing else ""),
        }
    finally:
        await _w.release_accounts([_claimed_acc])


async def _exec_bulk_dm_adhoc(
    pool: asyncpg.Pool, bot: _w.Bot, op_id: int, owner_id: int, params: dict
) -> dict:
    """Рассылка личных сообщений по списку usernames с нескольких аккаунтов (round-robin)."""
    from services import account_manager
    from database import db as _db
    # Anti-detection: каждый получатель получает свой вариант текста (spintax);
    # без spintax expand возвращает текст как есть (no-op). Идентичные ЛС многим —
    # самая палевная сигнатура (PeerFlood/spam-репорт).
    from services.dm_engine import expand_spintax as _expand_spintax
    # Исходы отправки различаем общим классификатором: флуд-вейт, флаг PeerFlood,
    # мёртвая сессия и «получатель закрыл ЛС» требуют РАЗНОЙ реакции.
    from services.dm_engine import classify_send_result as _classify_send_result
    # Тот же отбор аккаунта по лимиту, что в кампаниях: чистая, отдельно
    # протестированная функция вместо второго кустарного round-robin.
    from services.dm_engine import pick_account_under_cap as _pick_acc

    # PeerFlood — флаг на аккаунте, а не на получателе: короткой паузы мало,
    # иначе следующая операция добьёт помеченный аккаунт (паритет с dm_engine).
    _PEER_FLOOD_COOLDOWN_S = 48 * 3600

    account_ids = [int(x) for x in (params.get("account_ids") or [])]
    usernames: list[str] = params.get("usernames") or []
    # Дубли в списке = два одинаковых ЛС одному человеку с разных аккаунтов —
    # самая заметная спам-сигнатура. Схлопываем, сохраняя порядок.
    if usernames:
        _seen_refs: set[str] = set()
        _uniq: list[str] = []
        for _u in usernames:
            _key = str(_u).lstrip("@").strip().lower()
            if not _key or _key in _seen_refs:
                continue
            _seen_refs.add(_key)
            _uniq.append(_u)
        usernames = _uniq
    text: str = params.get("text") or ""
    delay: float = float(params.get("delay") or 2.5)
    # Потолок сообщений с ОДНОГО аккаунта за эту рассылку. У кампаний дневной
    # лимит есть давно, у разовой рассылки не было ничего: 1000 получателей на
    # двух аккаунтах — это по 500 ЛС с каждого и почти верный бан.
    # Теперь это СУТОЧНЫЙ потолок и он есть всегда (dm_engine.effective_daily_cap):
    # не заданный — безопасный дефолт, а уже отправленное сегодня другими
    # рассылками и кампаниями засчитывается ниже. Прежний «потолок на эту
    # рассылку» давал полный лимит каждой новой рассылке того же дня.
    _explicit_cap = params.get("per_account_cap")

    # Медиа (опц.): файл лежит на диске контейнера, читаем один раз. С медиа
    # текст становится ПОДПИСЬЮ и может быть пустым.
    media_path = params.get("media_path")
    media_filename = params.get("media_filename") or "media"
    media_bytes: bytes | None = None
    if media_path:
        try:
            import os as _os
            if _os.path.exists(media_path):
                with open(media_path, "rb") as _f:
                    media_bytes = _f.read()
        except Exception:
            _w.log_exc_swallow(_w.log, f"bulk_dm_adhoc op={op_id}: media read failed")

    if not account_ids or not usernames or (not text and media_bytes is None):
        return {"status": "failed", "reason": "Не указаны аккаунты, получатели или текст/медиа"}

    # Реестр «не писать»: раньше применялся только в масс-инвайте, из-за чего
    # человек, явно попросивший не писать, получал разовую рассылку. Читаем
    # строго (strict): пустой набор на сбое означал бы «никто не отказывался»,
    # и сообщение ушло бы тому, кто прямо просил не писать. Отказ уводит
    # операцию на обычный повтор — отправим позже и уже с фильтром.
    _opt_out_skipped = 0
    try:
        from services import contact_opt_out as _coo
        from services.dm_engine import filter_opted_out_refs as _filter_refs

        _opted = await _coo.load_opted_out(pool, owner_id, strict=True)
        if _opted:
            usernames, _opt_out_skipped = _filter_refs(usernames, _opted)
            if _opt_out_skipped:
                _w.log.info("bulk_dm_adhoc op=%d: пропущено %d по реестру «не писать»",
                         op_id, _opt_out_skipped)
    except _w._coo_mod.OptOutUnreadable:
        # Единственное исключение, которое здесь НЕ глотается: без реестра
        # отправлять нельзя (см. выше). Остальное — поломка самого фильтра,
        # из-за неё рассылку не срываем.
        raise
    except Exception:
        _w.log_exc_swallow(_w.log, f"bulk_dm_adhoc op={op_id}: opt-out filter failed")
    if not usernames:
        return {"status": "done", "ok": 0, "fail": 0,
                "summary": f"🚫 Все {_opt_out_skipped} получателей в реестре «не писать» — отправлять некому"}

    rows = await _w.resource_selector.select_all_active(
        pool, owner_id, include_ids=[int(_i) for _i in account_ids], min_trust_score=0.0, op_class="dm")
    active_accounts = [dict(r) for r in rows]
    if not active_accounts:
        return {"status": "failed", "reason": "Нет активных аккаунтов"}
    # Аккаунты, которые уже «видели» получателя (источники контакта), — первыми:
    # только у них есть access_hash, без которого по голому ID не написать.
    _pref = [int(x) for x in (params.get("preferred_account_ids") or [])
             if str(x).lstrip("-").isdigit()]
    if _pref:
        _rank = {aid: n for n, aid in enumerate(_pref)}
        active_accounts.sort(key=lambda a: _rank.get(int(a["id"]), len(_rank)))
    # Известные access_hash по получателю ({"5422366449": 123…}) — подсказка
    # резолву; хэш проверяется перед отправкой (он свой у каждого аккаунта).
    _peer_hints: dict = {}
    for _k, _v in (params.get("peer_hints") or {}).items():
        try:
            _peer_hints[str(_k).lstrip("@").strip().lower()] = int(_v)
        except (TypeError, ValueError):
            continue
    # Глубокий поиск получателя по группам (исходные чаты парсинга + группы
    # аккаунта) — только для адресной ЛС одному человеку: в рассылке на
    # сотни получателей это сотни поисков участников и прямой путь к флуду.
    _peer_deep: dict = {}
    if len(usernames) <= 3:
        for _k, _v in (params.get("peer_deep") or {}).items():
            if isinstance(_v, dict):
                _peer_deep[str(_k).lstrip("@").strip().lower()] = _v

    # Риск-пульс (fail-open): не шлём ЛС с аккаунтов под недавним серьёзным
    # ограничением — рассылка с флагнутого аккаунта = быстрый бан. Если все в
    # карантине — работаем всеми (лучше рискнуть, чем обнулить операцию).
    _skipped_quar = 0
    try:
        _quar = await _w._infra_mem.quarantined_accounts(
            pool, [a["id"] for a in active_accounts])
        _kept = [a for a in active_accounts if int(a["id"]) not in _quar]
        if _kept and len(_kept) != len(active_accounts):
            _skipped_quar = len(active_accounts) - len(_kept)
            _w.log.info("bulk_dm_adhoc op=%d: пропущено %d аккаунтов в карантине",
                     op_id, _skipped_quar)
            active_accounts = _kept
    except Exception:
        _w.log_exc_swallow(_w.log, f"bulk_dm_adhoc op={op_id}: quarantine check failed")

    # Радар жалоб (schema_v399): опережающая защита. Аккаунт с высокой долей
    # блоков/peer_flood за сутки отводим ДО бана. Это не карантин по факту
    # ограничения, а предсказание по следу жалоб. Если бы отвелись все — лучше
    # не рисковать всем флотом сразу: операция ждёт следующих суток.
    _rested_radar = 0
    try:
        from services import complaint_radar, fleet_governor as _fg
        if await _fg.radar_enabled(pool, owner_id) and active_accounts:
            _sig = await complaint_radar.account_signals(
                pool, owner_id, [a["id"] for a in active_accounts])
            _rest = {aid for aid, info in _sig.items() if info.get("verdict") == "rest"}
            if _rest:
                _kept2 = [a for a in active_accounts if int(a["id"]) not in _rest]
                _rested_radar = len(active_accounts) - len(_kept2)
                for a in active_accounts:
                    if int(a["id"]) in _rest:
                        _w.log.info("bulk_dm_adhoc op=%d: радар жалоб отвёл акк %s (%s)",
                                 op_id, a["id"],
                                 complaint_radar.reason_ru(_sig.get(int(a["id"]), {})))
                if _kept2:
                    active_accounts = _kept2
                else:
                    _w.log.warning("bulk_dm_adhoc op=%d: радар жалоб отвёл весь флот — "
                                "операция отложена на сутки", op_id)
                    return {"status": "requeue", "defer_s": 6 * 3600,
                            "defer_cause": "complaint_radar",
                            "reason": "Радар жалоб: у всех аккаунтов высокая доля "
                                      "блоков — рассылка отложена, чтобы не словить баны"}
    except Exception:
        _w.log_exc_swallow(_w.log, f"bulk_dm_adhoc op={op_id}: complaint radar check failed")

    # Отказной захват — ПОСЛЕ фильтра карантина: нет смысла занимать аккаунты,
    # которые тут же отбросим. Каждый работает своей живой сессией.
    claimed_ids = await _w.try_claim_accounts([int(a["id"]) for a in active_accounts])
    if not claimed_ids:
        return {"status": "requeue",
                "reason": "Все аккаунты заняты другой операцией — попробуйте позже"}
    _busy = len(active_accounts) - len(claimed_ids)
    active_accounts = [a for a in active_accounts if int(a["id"]) in set(claimed_ids)]
    # Что рассылка держит ПРЯМО СЕЙЧАС. Отдельно от claimed_ids, потому что
    # дележ флота ниже возвращает часть аккаунтов в пул, и их почти сразу
    # берёт другая операция владельца. Освободить в finally список «как было
    # при захвате» значило бы снять аренду с чужой живой сессии: `_db_release`
    # сверяет владельца аренды по ВОРКЕРУ, а не по операции, и внутри одного
    # процесса такое снятие пройдёт. Дальше аккаунт выглядит свободным, его
    # законно берёт третий — это AUTH_KEY_DUPLICATED, самая дорогая поломка.
    _held_ids = {int(i) for i in claimed_ids}

    try:

        total = len(usernames)
        await _w._safe_execute(
                pool,"UPDATE operation_queue SET total_items=$1 WHERE id=$2", total, op_id)

        ok_count = 0
        err_count = 0
        skip_count = 0     # получатель недостижим (приватность/блок/удалён) — не наша ошибка
        unresolved_count = 0  # получатель по голому ID не известен ни одному аккаунту
        flood_wait_total = 0.0
        acc_idx = 0
        from services import dm_engine as _dme
        # Лимит у каждого аккаунта свой: явный владельца — общий, без него —
        # по возрасту, профилю и неделе истории ЛС (dm_engine.dm_caps_for).
        per_acc_cap = await _dme.dm_caps_for(
            pool, owner_id, [a["id"] for a in active_accounts], _explicit_cap)
        try:
            sent_by_acc: dict[int, int] = await _dme.dm_sent_today(pool, owner_id)
        except _dme.DailyCountUnreadable:
            _why = ("Не прочитался счёт ЛС за сегодня — рассылка продолжится "
                    "через 5 минут, чтобы не превысить суточный лимит")
            return {"status": "requeue", "defer_s": 300,
                    "defer_cause": _dme.CAMPAIGN_LIMIT_UNREADABLE,
                    "reason": _why, "summary": _why}
        _last_rebalance = time.monotonic()

        # Повтор операции (автоматический после сетевого сбоя, сброс зависшей,
        # ручной) поднимает исполнителя заново с done_items=0 и ведёт его по
        # ВСЕМУ списку получателей сначала. Пер-целевой журнал у этой рассылки
        # уже был, но никто его не читал — и человек, которому сообщение уже
        # ушло, получал ВТОРОЕ такое же. Это та самая спам-сигнатура, от которой
        # операция защищается внутри одного прогона, схлопывая дубли в списке:
        # на оси повтора защиты просто не было.
        _settled = {
            str(k).lstrip("@").strip().lower(): v
            for k, v in (await _w.settled_targets(pool, op_id)).items()
        }
        if _settled:
            _w.log.info("bulk_dm_adhoc op=%d: повтор — по %d получателям вопрос уже закрыт",
                     op_id, len(_settled))

        async def _log_step(step: int, target: str, status: str, message: str,
                            acc_id: int | None = None) -> None:
            """Построчный аудит в «📋 Лог» операции.

            Раньше разовая рассылка не писала НИ ОДНОЙ строки: пользователь
            видел только «✅ N ❌ M» и не мог узнать, кому именно не дошло.
            """
            await _w._journal_write(
                pool,
                "INSERT INTO operation_log(op_id, step_num, target, status, message, acc_id, outcome) "
                "VALUES($1,$2,$3,$4,$5,$6,$7)",
                op_id, step, str(target)[:64], status, (_jm := str(message)[:200]), acc_id, _outcomes.infer(status, _jm),
            )

        for i, username in enumerate(usernames):
            if await _w._is_cancelled(pool, op_id):
                return {
                    "status": "cancelled",
                    "ok": ok_count,
                    "fail": err_count,
                    "summary": f"Отменено. Отправлено: {ok_count}/{total}",
                }

            _prev = _settled.get(str(username).lstrip("@").strip().lower())
            if _prev:
                # Считаем тем же исходом, что и в прошлый раз: работа сделана, и
                # счётчик не должен проседать только потому, что сделал её
                # прошлый прогон.
                if _prev == "ok":
                    ok_count += 1
                else:
                    skip_count += 1
                await _w._safe_execute(
                        pool,
                    "UPDATE operation_queue SET done_items=done_items+1 WHERE id=$1", op_id
                )
                continue

            # ЧЕСТНЫЙ ДЕЛЁЖ НА ЛЕТУ. Эта рассылка держит флот часами (темп
            # между сообщениями — десятки секунд на аккаунт), а захватывает его
            # целиком: `try_claim_accounts` берёт всё, что дали. Другая операция
            # владельца, стартовавшая позже, не находит ни одного свободного
            # аккаунта и через _ACCT_WAIT_MAX_MIN падает с «все аккаунты N минут
            # были заняты другими операциями» — ровно та жалоба, из которой вырос
            # `_rebalance_claim` («постепенно-параллельно, не падая из-за занятого
            # флота»). Вызов стоял в одном исполнителе — массовом инвайте; здесь
            # он нужен не меньше.
            #
            # Аккаунт при этом в любой момент держит РОВНО одна живая сессия:
            # отдаём только те, которых больше нашей доли, и следующий получатель
            # берётся уже из обновлённого списка (`_pick_acc` читает его заново).
            if time.monotonic() - _last_rebalance >= _w._REBALANCE_EVERY_S:
                _last_rebalance = time.monotonic()
                _before_n = len(active_accounts)
                _before_ids = {int(a["id"]) for a in active_accounts}
                active_accounts = await _w._rebalance_claim(
                    op_id, owner_id, active_accounts)
                if len(active_accounts) < _before_n:
                    # Отданное больше не наше: из списка на освобождение — долой.
                    _held_ids -= _before_ids - {
                        int(a["id"]) for a in active_accounts}
                    _w.log.info(
                        "bulk_dm_adhoc op=%d: отдал %d аккаунт(ов) другой операции "
                        "владельца — обе идут параллельно",
                        op_id, _before_n - len(active_accounts))

            if not active_accounts:
                err_count += 1
                await _log_step(i + 1, username, "error", "не осталось рабочих аккаунтов")
                await _w._safe_execute(
                        pool,
                    "UPDATE operation_queue SET done_items=done_items+1 WHERE id=$1", op_id
                )
                continue

            # Явный вращающийся индекс вместо i % len: при выбывании аккаунта
            # из ротации модуль по счётчику получателей перескакивал через
            # оставшиеся аккаунты и грузил одни сильнее других.
            acc, acc_idx = _pick_acc(active_accounts, acc_idx, sent_by_acc, per_acc_cap)
            if acc is None:
                # Все аккаунты выбрали суточный лимит — это защита, а не ошибка,
                # и не конец рассылки. Раньше остаток списывался в «пропущено»
                # строкой журнала, то есть эти люди не получали сообщения уже
                # никогда. Теперь операция откладывается до следующих суток и
                # продолжит с этого места: отправленным журнал не даст написать
                # второй раз, а строки на неотправленных здесь НЕ пишутся —
                # иначе повтор счёл бы их закрытыми.
                _left = total - i
                _w.log.info("bulk_dm_adhoc op=%d: суточный лимит %s исчерпан, "
                         "осталось %d — продолжим завтра", op_id, per_acc_cap, _left)
                _why = (f"Аккаунты отправили сегодня свой лимит ЛС "
                        f"({sum(per_acc_cap.values())} на весь флот). "
                        f"Отправлено в этот заход: {ok_count}, осталось "
                        f"{_left} — рассылка продолжится завтра сама")
                return {"status": "requeue",
                        "defer_s": await _dme.seconds_until_next_day(pool),
                        "defer_cause": _dme.CAMPAIGN_DAILY_CAP,
                        "reason": _why, "summary": _why}
            _msg = _expand_spintax(text)  # свой вариант текста этому получателю
            _hint = _peer_hints.get(str(username).lstrip("@").strip().lower())
            _deep = _peer_deep.get(str(username).lstrip("@").strip().lower())

            try:
                # Получатель только с Telegram ID: адресовать его может лишь
                # аккаунт, который его «видел». Не знает этот — пробуем
                # следующий из ротации; сообщение при этом не уходило, поэтому
                # дубля не бывает и бюджет ЛС не тратится.
                _tried_ids: set[int] = set()
                while True:
                    if media_bytes is not None:
                        # Медиа с подписью — уникализируем под каждого (анти-детект).
                        try:
                            _sent = await account_manager.send_media_via_account(
                                acc["session_str"], username, caption=_msg, _acc=acc,
                                media_bytes=media_bytes, media_filename=media_filename,
                                uniquify=True, access_hash=_hint, deep=_deep)
                            result = {"ok": True} if _sent else {"error": "media send failed"}
                        except account_manager.PeerUnresolvedError as _pu:
                            result = {"error": str(_pu), "peer_unresolved": True}
                    else:
                        result = await account_manager.send_dm(
                            acc["session_str"], username, _msg, _acc=acc,
                            access_hash=_hint, deep=_deep,
                        )
                    kind = _classify_send_result(result)
                    if kind != "unresolved":
                        break
                    _tried_ids.add(int(acc["id"]))
                    _alt, _ = _pick_acc(
                        [a for a in active_accounts if int(a["id"]) not in _tried_ids],
                        0, sent_by_acc, per_acc_cap)
                    if _alt is None:
                        break
                    acc = _alt

                _err_text = str(result.get("error") or "")
                # Построчная запись ЛС: по ней дневной лимит ЛС-кампаний видит
                # и разовые рассылки (иначе аккаунт получал лимит дважды).
                # Неразрешённый ID — сообщение не отправлялось, бюджет не тратим.
                if kind != "unresolved":
                    await _w._record_budget_actions(pool, owner_id, int(acc["id"]), "dm",
                                                 result=kind, operation_id=op_id)

                if kind == "sent":
                    ok_count += 1
                    sent_by_acc[int(acc["id"])] = sent_by_acc.get(int(acc["id"]), 0) + 1
                    await _log_step(i + 1, username, "ok", f"отправлено · акк {acc['id']}", acc_id=(acc or {}).get("id"))
                elif kind == "flood":
                    # Флуд-вейт — ограничение КОНКРЕТНОГО аккаунта. Ставим cooldown
                    # и выводим его из ротации, иначе следующий получатель уйдёт с
                    # того же аккаунта и добьёт его.
                    fw = int(result.get("flood_wait") or 0)
                    flood_wait_total += fw
                    err_count += 1
                    # Одна дверь на запись паузы: только продлевает (минутный
                    # флуд не срезает суточную паузу за PeerFlood) и шумит в
                    # метрику, если запись потеряна.
                    from services import flood_engine as _fe_cd

                    await _fe_cd.apply_cooldown(
                        pool, acc["id"], min(max(fw, 60), 3600),
                        reason="bulk_dm flood_wait", bump_flood_count=True)
                    if len(active_accounts) > 1:
                        active_accounts = [a for a in active_accounts if a["id"] != acc["id"]]
                    await _log_step(i + 1, username, "error", f"FloodWait {fw}с · акк {acc['id']}", acc_id=(acc or {}).get("id"))
                    _w.log.info("bulk_dm_adhoc: flood_wait %ss acc=%s → выведен из ротации", fw, acc["id"])
                elif kind == "peer_flood":
                    # Аккаунт помечен Telegram за спам ВООБЩЕ. Продолжать им —
                    # гарантированная потеря аккаунта: длинный кулдаун и из ротации.
                    err_count += 1
                    from services import flood_engine as _fe_cd2

                    await _fe_cd2.apply_cooldown(
                        pool, acc["id"], _PEER_FLOOD_COOLDOWN_S,
                        reason="bulk_dm peer_flood", bump_flood_count=True)
                    active_accounts = [a for a in active_accounts if a["id"] != acc["id"]]
                    await _log_step(i + 1, username, "error", f"PeerFlood · акк {acc['id']} выведен", acc_id=(acc or {}).get("id"))
                    _w.log.warning("bulk_dm_adhoc: PeerFlood acc=%s — аккаунт выведен из рассылки", acc["id"])
                elif kind == "auth":
                    # Мёртвая сессия. Прежний код искал ключ 'banned', которого
                    # send_dm никогда не возвращает, — то есть не ловил это вообще.
                    await _db.deactivate_account(pool, acc["id"], "dead session in bulk_dm_adhoc")
                    # Отозванная сессия — не бан Telegram: губернатор и память
                    # организма нужны, а критический сигнал нет, иначе волна
                    # своих же мёртвых сессий усыпила бы флот как чистка.
                    await _w._on_account_banned(
                        pool, owner_id, acc["id"], "bulk_dm_adhoc", bot=bot,
                        event_type="session_dead", severity="warning")
                    active_accounts = [a for a in active_accounts if a["id"] != acc["id"]]
                    err_count += 1
                    await _log_step(i + 1, username, "error", f"сессия мертва · акк {acc['id']}", acc_id=(acc or {}).get("id"))
                    _w.log.info("bulk_dm_adhoc: dead session acc %s, removed from pool", acc["id"])
                elif kind == "unresolved":
                    # Ни один аккаунт не знает получателя по ID. Это не сбой
                    # флота: нужен @username, телефон или общий чат.
                    err_count += 1
                    unresolved_count += 1
                    await _log_step(
                        i + 1, username, "error",
                        f"нет доступа по ID ни у одного из {len(_tried_ids)} акк. "
                        f"(нет @username/общих чатов/переписки)")
                elif kind == "skip":
                    # Получатель недостижим навсегда (приватность/чёрный список/
                    # удалён). Аккаунт здоров — не трогаем его и не считаем это
                    # нашей ошибкой, иначе метрика «ошибок» врёт про здоровье флота.
                    skip_count += 1
                    await _log_step(i + 1, username, "skip", _err_text or "получатель недоступен", acc_id=(acc or {}).get("id"))
                else:
                    err_count += 1
                    await _log_step(i + 1, username, "error", _err_text or "unknown", acc_id=(acc or {}).get("id"))
                    _w.log.warning("bulk_dm_adhoc: failed @%s: %s", username, _err_text or "unknown")
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                _w.log_exc_swallow(_w.log, "bulk_dm_adhoc: send_dm @%s: %s", username, exc)
                err_count += 1
                await _log_step(i + 1, username, "error", str(exc), acc_id=(acc or {}).get("id"))

            await _w._safe_execute(
                    pool,
                "UPDATE operation_queue SET done_items=done_items+1 WHERE id=$1", op_id
            )

            # adaptive delay: базовый темп под губернатором + накопленный flood-wait
            # (flood мандатный — не масштабируем).
            wait = await _w._governed_delay(pool, owner_id, delay) + min(flood_wait_total, 30.0)
            flood_wait_total = max(0.0, flood_wait_total - delay)
            if i < total - 1:
                await _w.cancellable_pause(pool, op_id, wait, "bulk_dm_adhoc")

        # Медиа-файл больше не нужен — удаляем (диск контейнера эфемерный, но не
        # копим мусор при многих отправках).
        if media_path:
            try:
                import os as _os
                _os.unlink(media_path)
            except Exception:
                pass

        _quar_note = f" · 🛡 {_skipped_quar} аккаунтов пропущено (риск-пульс)" if _skipped_quar else ""
        _oo_note = f" · 🚫 {_opt_out_skipped} в реестре «не писать»" if _opt_out_skipped else ""
        # «Недоступен» ≠ «ошибка»: закрытые ЛС и удалённые аккаунты получателей
        # смешивались с настоящими сбоями и создавали ложную картину проблем флота.
        _skip_note = f" · 🔒 {skip_count} недоступны (закрытые ЛС/удалены)" if skip_count else ""
        if unresolved_count:
            _skip_note += (f" · 🆔 {unresolved_count} без доступа по ID: ни один выбранный "
                           f"аккаунт не знает получателя (нет @username, телефона, "
                           f"общего чата или переписки) — напишите с аккаунта, где он "
                           f"есть в диалогах/группах, или добавьте @username/телефон")
        return {
            "status": "done",
            "ok": ok_count,
            "fail": err_count,
            "skipped": skip_count,
            "opt_out_skipped": _opt_out_skipped,
            "summary": (f"📨 Рассылка ЛС: ✅ {ok_count} ❌ {err_count} из {total} получателей"
                        f"{_skip_note}{_quar_note}{_oo_note}"),
        }
    finally:
        # Только то, что держим сейчас: отданное дележом уже у другой операции.
        await _w.release_accounts(sorted(_held_ids))


async def _exec_run_broadcast(
    pool: asyncpg.Pool, bot: _w.Bot, op_id: int, owner_id: int, params: dict
) -> dict:
    """Запуск рассылки через broadcaster для одного бота.
    params: {bot_id: int, broadcast_id: int, text: str}
    """
    from services import broadcaster

    bot_id = params.get("bot_id")
    broadcast_id = params.get("broadcast_id")
    text = (params.get("text") or "").strip()
    buttons = params.get("buttons") or None
    silent = bool(params.get("silent"))
    segment = str(params.get("segment") or "all")

    if not bot_id or not text:
        return {"status": "failed", "summary": "⚠️ bot_id и text обязательны"}

    try:
        bot_row = await pool.fetchrow(
            "SELECT token, bot_id FROM managed_bots WHERE bot_id=$1 AND added_by=$2 AND is_active=TRUE",
            int(bot_id), owner_id,
        )
    except Exception as exc:
        return {"status": "failed", "summary": f"⚠️ Ошибка получения бота: {exc}"}

    if not bot_row:
        return {"status": "failed", "summary": "⚠️ Бот не найден"}
    # В managed_bots токен лежит зашифрованным (ENC:…, так пишет db.add_bot).
    # Сырой запрос его не расшифровывает: broadcaster получал «ENC:…», отклонял
    # формат и закрывал рассылку failed без единой отправки.
    bot_token = decrypt_token(bot_row["token"])

    # Явный список получателей (напр. повторная отправка недоставленным) —
    # если передан, используем его; иначе тянем аудиторию по сегменту.
    explicit_ids = params.get("user_ids")
    try:
        if isinstance(explicit_ids, list) and explicit_ids:
            user_ids = [int(x) for x in explicit_ids]
        else:
            # Условие сегмента — общая дверь broadcaster.broadcast_audience_ids:
            # второй список условий означал бы, что «Спящим» в двух местах
            # продукта — это две разные аудитории.
            from services.broadcaster import broadcast_audience_ids
            user_ids = await broadcast_audience_ids(pool, int(bot_id), segment)
    except Exception as exc:
        return {"status": "failed", "summary": f"⚠️ Ошибка получения подписчиков: {exc}"}

    if not user_ids:
        return {"status": "done", "summary": "📭 Нет активных подписчиков для рассылки"}

    total = len(user_ids)
    await _w._safe_execute(
            pool,"UPDATE operation_queue SET total_items=$1 WHERE id=$2", total, op_id)

    # Аудитория — ПОДМНОЖЕСТВО, когда её задал сегмент ИЛИ явный список
    # получателей (повтор недоставленным, вариант A/B-теста). Признак один на
    # обе ветки ниже: они уже разъезжались — ветка с готовым broadcast_id
    # считала подмножеством только сегмент, и список недоставленных в строку
    # рассылки не попадал вовсе.
    # «Это подмножество аудитории?» — спрашиваем у того же списка сегментов,
    # что и выборка: иначе ответ разъедется с тем, кого реально выбрали.
    # Спрашиваем ОБЩУЮ дверь, а не словарь сегментов: `is_subset_segment`
    # считает подмножеством и сегмент-ТЕГ (`tag:vip`), которого в
    # BROADCAST_SEGMENTS нет вовсе. Без этого рассылка по тегу считалась «всей
    # аудиторией», target_user_ids не записывался, и докатка после рестарта
    # уходила ВСЕМ подписчикам бота.
    from services.broadcaster import is_subset_segment as _is_subset_segment
    _is_subset = _is_subset_segment(segment) or bool(
        isinstance(explicit_ids, list) and explicit_ids)

    # Create/reuse broadcast record
    if not broadcast_id:
        from database import db as _db
        # target_user_ids обязателен для подмножества: resume после рестарта
        # читает именно его, и без него прерванная рассылка догонялась бы ВСЕЙ
        # аудиторией бота.
        _subset = user_ids if _is_subset else None
        broadcast_id = await _db.create_broadcast(
            pool, int(bot_id), text, total, owner_id,
            target_user_ids=_subset, buttons=buttons, silent=silent)
        # Созданный broadcast_id СРАЗУ уходит в params операции. Без этого любой
        # повторный прогон (таймаут, воскрешение после рестарта, ручной повтор)
        # читал params без broadcast_id, заводил ВТОРУЮ рассылку и отправлял её
        # всей аудитории заново — журнал доставок первой рассылки второй не
        # указ, он ведётся по её собственному id.
        params["broadcast_id"] = int(broadcast_id)
        # Закрепление — ЦЕНА запуска, а не пометка рядом с ним. Результат этой
        # записи раньше выбрасывался: не записалась — рассылка всё равно
        # уходила, а следующий прогон (таймаут, воскрешение после рестарта,
        # ручной повтор) читал params без broadcast_id и заводил ВТОРУЮ
        # рассылку на всю аудиторию, потому что журнал доставок первой второй
        # не указ. Поэтому: повтор, а при полной неудаче — снимаем только что
        # созданную строку рассылки (она ещё не отправляла) и отказываем. Не
        # отправить дешевле, чем отправить дважды.
        _pinned = False
        for _attempt in (1, 2):
            if await _w._safe_execute(
                pool,
                "UPDATE operation_queue SET params = COALESCE(params, '{}'::jsonb) || $1::jsonb "
                "WHERE id=$2",
                json.dumps({"broadcast_id": int(broadcast_id)}), op_id,
                log_ctx=f"[run_broadcast_pin op={op_id}]",
            ) != "ERROR":
                _pinned = True
                break
            if _attempt == 1:
                await asyncio.sleep(0.5)
        if not _pinned:
            _w.log.error(
                "run_broadcast op=%s: id рассылки %s НЕ закрепился в операции — "
                "рассылку не запускаем и снимаем, иначе повторный прогон завёл "
                "бы вторую и отправил её всей аудитории заново",
                op_id, broadcast_id)
            _w._reliability_metric("infragram_broadcast_pin_write_failures_total",
                                op_type="run_broadcast")
            await broadcaster.abandon_unstarted(pool, broadcast_id)
            return {
                "status": "failed",
                "summary": ("⚠️ Рассылка не запущена: не удалось запомнить её за "
                            "операцией. Запустите ещё раз — иначе повтор мог бы "
                            "отправить сообщение всей аудитории второй раз."),
            }
    elif _is_subset:
        # Рассылка по подмножеству: сохраняем целевой список, иначе resume после
        # рестарта отправит ВСЕЙ аудитории бота.
        #
        # Условие было `elif _seg_sql`, то есть только сегмент. А строку
        # рассылки заранее создают именно те пути, где аудитория задана списком:
        # «повтор недоставленным» (broadcaster.resend_undelivered) и варианты
        # A/B-теста. Их список не сохранялся НИКОГДА, и любой рестарт посреди
        # отправки — а он бывает на каждом деплое — догонял рассылку по всей
        # аудитории: люди, уже получившие исходное сообщение, получали его
        # второй раз. Ровно от этого `resend_undelivered` отказывается, когда у
        # исходной рассылки вычищен журнал доставки.
        #
        # Эта запись — тоже ЦЕНА запуска, и по той же причине, что закрепление
        # id выше. Её результат выбрасывался на пол (а `except` здесь к тому же
        # мёртвый: `_safe_execute` не бросает), то есть при сбое базы рассылка
        # уходила с ПУСТЫМ списком в строке. В самом прогоне список есть — он
        # передан в broadcaster.start, — но докатка после рестарта читает
        # именно строку, и на ближайшем деплое рассылка догонялась ВСЕЙ
        # аудиторией бота: люди, уже получившие исходное сообщение, получали
        # его второй раз. Повтор, а при полной неудаче — не запускаем.
        _subset_saved = False
        for _attempt in (1, 2):
            if await _w._safe_execute(
                pool,
                "UPDATE broadcasts SET target_user_ids=$1::jsonb WHERE id=$2",
                json.dumps(user_ids), broadcast_id,
                log_ctx=f"[run_broadcast_subset op={op_id}]",
            ) != "ERROR":
                _subset_saved = True
                break
            if _attempt == 1:
                await asyncio.sleep(0.5)
        if not _subset_saved:
            _w.log.error(
                "run_broadcast op=%s: список получателей рассылки %s НЕ "
                "сохранился — рассылку не запускаем и снимаем, иначе докатка "
                "после рестарта отправила бы её всей аудитории бота",
                op_id, broadcast_id)
            _w._reliability_metric("infragram_broadcast_subset_write_failures_total",
                                op_type="run_broadcast")
            await broadcaster.abandon_unstarted(pool, broadcast_id)
            return {
                "status": "failed",
                "summary": ("⚠️ Рассылка не запущена: не удалось сохранить список "
                            "получателей. Запустите ещё раз — иначе после "
                            "перезапуска она могла бы уйти всей аудитории бота."),
            }

    # ВТОРОЙ ЗАЛП ПО ТОЙ ЖЕ АУДИТОРИИ. Проверка выше (`is_running`) ловит
    # только повтор ЭТОЙ операции: она сравнивает один и тот же broadcast_id.
    # Но две разные рассылки по одному боту с одним текстом — это два разных
    # id и два разных журнала доставок, поэтому вторая уходит всей аудитории
    # заново, и подписчики получают сообщение дважды.
    #
    # Окно идемпотентности постановки (operation_bus.submit, 20 секунд) здесь
    # не работает вовсе, и не из-за окна: немедленная рассылка создаётся в два
    # шага — сперва строка в `broadcasts`, потом постановка операции с её id в
    # params. Дедуп сравнивает params целиком, а в них у каждого нажатия свой
    # broadcast_id, так что два сабмита не сольются никогда, даже сделанные
    # подряд. Путь к этому обычный: запрос ушёл, ответ не вернулся (деплой,
    # холодный старт, сеть), мини-апп показал ошибку, владелец нажал снова.
    #
    # Правило узкое, и у него две половины. Залп на ВСЮ аудиторию блокирует
    # живого двойника с тем же текстом. Подмножество (догонка недоставленным
    # через broadcaster.resend_undelivered, варианты A/B) сперва не
    # проверялось вовсе — а двойное нажатие по догонке вредит так же: два
    # нажатия подряд считают ОДИН И ТОТ ЖЕ список недоставленных (первая
    # отправка ещё никому не успела доставить), и эти люди получают сообщение
    # дважды. Поэтому для подмножества двойник — рассылка с тем же текстом и
    # тем же СПИСКОМ получателей.
    _twin = None
    _twin_unknown = False
    try:
        if _is_subset:
            # Подмножество: двойник — живая рассылка с тем же текстом и ТЕМ ЖЕ
            # списком получателей. Сравниваем МНОЖЕСТВА, а не текст столбца:
            # порядок id внутри списка ничем не обещан. Пересечение вместо
            # равенства брать нельзя — две честные рассылки по разным сегментам
            # пересекаются людьми, и правило запретило бы вторую.
            _twin = await pool.fetchrow(
                "SELECT id FROM broadcasts "
                " WHERE bot_id=$1 AND id <> $2 AND status='running' "
                "   AND message_text = $3 "
                "   AND jsonb_typeof(target_user_ids) = 'array' "
                "   AND (SELECT array_agg(v::bigint ORDER BY v::bigint) "
                "          FROM jsonb_array_elements_text(target_user_ids) v) "
                "       = $5::bigint[] "
                "   AND created_at > NOW() - make_interval(secs => $4) "
                " ORDER BY id DESC LIMIT 1",
                int(bot_id), int(broadcast_id), text, _w._TWIN_LOOKBACK_S,
                sorted({int(u) for u in user_ids}))
        else:
            _twin = await pool.fetchrow(
                "SELECT id FROM broadcasts "
                " WHERE bot_id=$1 AND id <> $2 AND status='running' "
                "   AND message_text = $3 AND target_user_ids IS NULL "
                "   AND created_at > NOW() - make_interval(secs => $4) "
                " ORDER BY id DESC LIMIT 1",
                int(bot_id), int(broadcast_id), text, _w._TWIN_LOOKBACK_S)
    except asyncpg.UndefinedColumnError:
        # Старая база без target_user_ids: считаем любого живого двойника
        # полным. Ошибиться в сторону «не отправить» здесь дешевле.
        try:
            _twin = await pool.fetchrow(
                "SELECT id FROM broadcasts "
                " WHERE bot_id=$1 AND id <> $2 AND status='running' "
                "   AND message_text = $3 "
                "   AND created_at > NOW() - make_interval(secs => $4) "
                " ORDER BY id DESC LIMIT 1",
                int(bot_id), int(broadcast_id), text, _w._TWIN_LOOKBACK_S)
        except Exception:
            _twin_unknown = True
    except Exception as _e:
        # Нечитаемая проверка — не повод ни отправить вслепую, ни потерять
        # сообщение: откладываем, решение примет следующий прогон.
        _w.log.warning("run_broadcast op=%s: проверка живого двойника не "
                    "прочиталась (%s) — возвращаю в очередь", op_id, _e)
        _twin_unknown = True
    if _twin_unknown:
        return {
            "status": "requeue",
            "broadcast_id": broadcast_id,
            "summary": ("⏳ Не удалось проверить, не идёт ли уже такая же "
                        "рассылка. Отправка отложена — чтобы подписчики не "
                        "получили сообщение дважды."),
            # Причина нужна отдельным ключом: по истечении предела ожидания
            # владельцу сообщают именно её. Без неё он получил бы готовый
            # текст про занятый флот и пошёл бы разгружать очередь вместо
            # того, чтобы смотреть на настоящую помеху — не прочиталась
            # проверка двойника.
            "reason": ("не удалось проверить, не идёт ли уже такая же "
                       "рассылка"),
        }
    # Из строки берём id ОСТОРОЖНО: блокировать залп по ответу, в котором
    # нет даже id двойника, значило бы верить непонятно чему.
    try:
        _twin_id = int((_twin or {})["id"])
    except (KeyError, TypeError, ValueError, IndexError):
        _twin_id = 0
    if _twin_id:
        _w.log.warning(
            "run_broadcast op=%s: по боту %s уже идёт рассылка %s с тем же "
            "текстом — эту не запускаем и снимаем, иначе вся аудитория "
            "получит сообщение дважды", op_id, bot_id, _twin_id)
        _w._reliability_metric("infragram_broadcast_twin_blocked_total",
                            op_type="run_broadcast",
                            scope="subset" if _is_subset else "all")
        await broadcaster.abandon_unstarted(pool, broadcast_id)
        return {
            "status": "failed",
            "broadcast_id": broadcast_id,
            "summary": (f"⚠️ Рассылка с этим же текстом по этому боту уже "
                        f"идёт (#{_twin_id}). Эта не отправлена, "
                        f"чтобы подписчики не получили сообщение дважды. "
                        f"Нужно отправить ещё раз — запустите после того, "
                        f"как первая закончит."),
        }

    # Повторный прогон этой же операции (таймаут, воскрешение после рестарта)
    # НЕ должен запускать вторую задачу на тот же broadcast_id: два цикла
    # отправки по одной аудитории гонятся за журнал доставок, и часть
    # подписчиков получает сообщение дважды.
    if broadcaster.is_running(broadcast_id):
        _w.log.info("run_broadcast op=%s: рассылка %s уже идёт — подключаюсь к ней",
                 op_id, broadcast_id)
    else:
        broadcaster.start(pool, None, broadcast_id, bot_token, int(bot_id),
                          text, None, user_ids, buttons, silent=silent, op_id=op_id)

    return await _w._await_broadcast(pool, op_id, owner_id, int(bot_id), broadcast_id, total,
                                  bot_token, text, user_ids, buttons, silent)


# Импорт ядра в конце модуля: op_worker сам импортирует этот модуль в конце своего,
# так что порядок импорта любой.
from services import op_worker as _w  # noqa: E402

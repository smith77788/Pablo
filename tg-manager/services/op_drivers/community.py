"""Исполнители семейства «сообщества и сеть»: развёртывание сети, сообщества и клубы, кросспост, админы, папки чатов (R7).

Перенесено из services/op_worker.py без изменений логики (R7). Общие помощники
ядра берутся как _w.<имя> во время вызова, поэтому подмены в тестах
(monkeypatch op_worker.X) действуют как раньше.
"""
from __future__ import annotations

import asyncio
import asyncpg
import random

from services import outcome_codes as _outcomes


async def _exec_deploy_network(
    pool: asyncpg.Pool, bot: _w.Bot, op_id: int, owner_id: int, params: dict, *, claimed_at=None
) -> dict:
    """Развернуть связку (Фаза 2): по плану создать недостающие узлы-каналы/группы
    через фабрику, записать их id обратно в узлы, и по рёбрам «admin» назначить
    бот-/аккаунт-узлы администраторами созданных каналов. Под губернатором.

    Боты автоматически не создаются (нужен @BotFather) — такие узлы помечаются как
    требующие ручного шага. Каждый узел/ребро изолирован (fail-open по элементу).
    Использует обычный безопасный путь аккаунт-сессии — новых параллельных
    подключений не вводит.
    """
    from services import network_builder as _nb, account_manager
    confirmed = "topology_digest" in params
    # Бренд-бот/промо — только free-tier (см. фабрику каналов и create_channel).
    try:
        from services import brand_injection as _bi_gate
        _brand_free = await _bi_gate.is_user_free_tier(pool, owner_id)
    except Exception:
        _brand_free = True
    try:
        instance_id = int(params.get("instance_id"))
    except (TypeError, ValueError):
        return {"status": "failed", "summary": "⚠️ Связка: не указан instance_id"}
    d = await _nb.get_instance_detail(pool, owner_id, instance_id)
    if not d:
        return {"status": "failed", "summary": "⚠️ Связка не найдена"}
    if confirmed:
        account_id = params.get("account_id")
        if not _nb.project_pilot_enabled(owner_id):
            return {"status": "failed", "summary": "Доступ к пилоту отозван"}
        if type(account_id) is not int or not await _nb.deployment_account(pool, owner_id, account_id):
            return {"status": "failed", "summary": "Выбранный аккаунт недоступен"}
    nodes, edges = d["nodes"], d["edges"]
    unresolved = any(n.get("status") == "creation_unconfirmed" and not n.get("ref_id") for n in nodes)
    if unresolved:
        if confirmed and claimed_at is not None:
            try:
                recovered = await _w._project_effect_gate(
                    pool,op_id,owner_id,claimed_at,
                    lambda conn: _w._restore_project_create_receipt(conn,owner_id,instance_id,op_id,account_id),
                )
            except _w._ProjectAttemptStopped:
                raise
            except Exception as exc:
                _w.log.warning("project local repair failed op=%s error=%s",op_id,type(exc).__name__)
                return {"status":"failed","summary":"Требуется сверка: не удалось записать подтверждённый ресурс."}
            if recovered is not None:
                left = sum(not n.get("ref_id") and n["id"] != recovered for n in nodes)
                left += sum((e.get("edge_type") or "").lower() not in ("ownership","partnership") for e in edges)
                note = "Созданный ресурс привязан по сохранённому ответу Telegram."
                return _w._LocallyRestoredProjectResult(
                    status="partial" if left else "done", created=1, ok=1, failed=left,
                    summary=note + (f" Осталось шагов: {left}. Откройте новый план." if left else ""),
                )
    # Earlier successful nodes can change the digest before a local-only
    # repair. An old digest is still never used to send further Telegram work.
    if confirmed and params["topology_digest"] != _nb.deployment_topology_digest(d):
        return {"status": "failed", "summary": "Топология изменилась. Сверьте результат и откройте новый предпросмотр."}
    if unresolved:
        return {"status": "failed", "summary": "Требуется сверка: откройте план проекта и привяжите уже созданный ресурс"}

    # Аккаунт-создатель: явный или первый живой с сессией.
    acc = None
    want_acc = params.get("account_id")
    if want_acc:
        # Оператор указал конкретный аккаунт — грузим ровно его (аккаунт уже
        # выбран, флуд-выбор не нужен). Каноническая загрузка по id даёт полный
        # транспорт (owner_id + cf_relay_url).
        from database import db as _db
        acc = await _db.get_account_for_telethon(pool, int(want_acc), owner_id)
    else:
        # Одна дверь: аккаунт не указан — берём через флуд-осознанный выбор,
        # а не первый попавшийся по id (мимо кулдауна/мёртвых статусов).
        from services import resource_selector as _rsel
        acc = await _rsel.select_account(pool, owner_id, min_trust_score=0.0)
    if not acc:
        return {"status": "failed", "summary": "⚠️ Связка: нет активного аккаунта с сессией"}

    # Отказной захват: операция работает живой сессией аккаунта. Без захвата он
    # мог параллельно вести другую операцию → две сессии на одном auth-key.
    if not await _w.try_claim_account(int(acc["id"])):
        return {"status": "requeue",
                "summary": "⏳ Аккаунт занят другой операцией — попробуйте позже"}
    _claimed_acc = int(acc["id"])
    progress_claim = ((owner_id, _w._WORKER_ID, claimed_at),) if claimed_at is not None else ()

    try:

        if confirmed:
            async def record_start(conn):
                return await conn.fetchval(
                    """INSERT INTO operation_log(op_id,step_num,target,status,message,outcome)
                       SELECT $1,0,'deploy_start','info','Начато развёртывание подтверждённого плана',NULL
                       WHERE NOT EXISTS (SELECT 1 FROM operation_log WHERE op_id=$1 AND target='deploy_start')
                       RETURNING id""", op_id)
            if claimed_at is None:
                async with pool.acquire() as conn, conn.transaction():
                    await conn.fetchval("SELECT id FROM operation_queue WHERE id=$1 FOR UPDATE", op_id)
                    started = await record_start(conn)
            else:
                started = await _w._project_effect_gate(pool, op_id, owner_id, claimed_at, record_start)
            if not started:
                return {"status": "failed", "summary": "Требуется сверка результата предыдущей попытки"}

        node_ref: dict[int, int] = {n["id"]: n["ref_id"] for n in nodes if n.get("ref_id")}
        node_type: dict[int, str] = {n["id"]: (n.get("node_type") or "").lower() for n in nodes}
        created = wired = 0
        # Узлы, чей объект создан, но отметка не записалась. Без этого счёта
        # отказ был невидим: прогон закрывался «готово», а следующий создавал
        # второй такой же канал.
        unmarked = 0
        manual: list[str] = []
        # Счётчик шагов общий на оба цикла: план (plan_deployment) считает шагом
        # каждый недостающий узел и каждое ребро, и total_items операции равен
        # именно этой сумме. Без отметок полоса стояла на нуле, хотя создание
        # одного канала занимает 30–60 секунд.
        _done_n = 0
        for n in nodes:
            if await _w._is_cancelled(pool, op_id):
                await _w._mark_progress(pool, op_id, _done_n, *progress_claim)
                return {"status": "cancelled", "created": created, "wired": wired,
                        "summary": f"Отменено. Создано {created}, связано {wired}."}
            if n.get("ref_id"):
                continue  # существующий узел шагом плана не был — счётчик не двигаем
            await _w._mark_progress(pool, op_id, _done_n, *progress_claim)
            _done_n += 1
            ntype = (n.get("node_type") or "").lower()
            label = (n.get("label") or "").strip() or "Объект"
            if ntype in ("channel", "group", "chat"):
                reserved = await _w._project_effect_gate(
                    pool, op_id, owner_id, claimed_at,
                    lambda conn: _nb.reserve_network_creation(conn, owner_id, instance_id,
                                                               n["id"], op_id, int(acc["id"])),
                )
                if not reserved:
                    return {"status": "partial" if created else "failed", "ok": created, "failed": 1,
                            "summary": f"План изменился или узел #{n['id']} требует сверки. Откройте новый план."}
                try:
                    res = await account_manager.create_channel(
                        acc["session_str"], label,
                        megagroup=ntype in ("group", "chat"), _acc=acc,
                        brand_promo=_brand_free and not confirmed)
                except Exception as exc:
                    _w.log.warning("network_create_uncertain op=%s node=%s kind=%s", op_id, n["id"], type(exc).__name__)
                    res = None
                ch_id = res.get("channel_id") if isinstance(res, dict) else None
                if not ch_id or res.get("error"):
                    if isinstance(res, dict) and res.get("creation_refused") is True:
                        await _nb.clear_refused_network_creation(pool, owner_id, instance_id, n["id"], op_id)
                        manual.append(f"{label}: Telegram отказал в создании")
                        continue
                    return {"status": "partial" if created else "failed", "ok": created, "failed": 1,
                            "summary": f"Требуется сверка создания узла #{n['id']}. Повтор до сверки остановлен."}
                fields = dict(
                    node_id=n["id"],ref_id=int(ch_id),title=label,owner_id=owner_id,acc_id=int(acc["id"]),
                    username=res.get("username") or None,access_hash=int(res.get("access_hash") or 0),
                    asset_type=res.get("type") or ("group" if ntype in ("group","chat") else "channel"),
                )
                receipt = (confirmed and claimed_at is not None
                           and await _w._store_project_create_receipt(pool,instance_id,op_id,fields))
                if not await _w._record_network_node(pool, **fields, **({"receipt_op":op_id} if receipt else {})):
                    if receipt:
                        message = "Ответ Telegram сохранён. Повторим только запись в каталог."
                        return {"status":"requeue","project_local_repair":True,"created":created,"ok":created,
                                "reason":message,"summary":message}
                    return {"status": "partial" if created else "failed", "ok": created, "failed": 1,
                            "unmarked": 1, "created": created, "wired": wired,
                            "summary": f"Требуется сверка узла #{n['id']}: Telegram вернул ID {ch_id}, но запись не подтвердилась."}
                node_ref[n["id"]] = ch_id
                created += 1
                await _w._governed_sleep(pool, owner_id, random.uniform(30, 60))
            elif ntype in ("node", "community"):
                # Нода-сообщество = форум-супергруппа + регистрация community_node.
                await _w._project_effect_gate(pool, op_id, owner_id, claimed_at)
                try:
                    res = await account_manager.create_forum_supergroup(
                        acc["session_str"], label, _acc=acc, brand_promo=not confirmed)
                except Exception as e:
                    manual.append(f"{label}: ошибка создания ноды ({str(e)[:60]})")
                    continue
                if confirmed and isinstance(res, dict) and res.get("requires_reconciliation"):
                    return {"status": "failed", "summary": f"Требуется сверка создания узла #{n['id']}"}
                ch_id = res.get("channel_id") if isinstance(res, dict) else None
                if not ch_id or res.get("error"):
                    manual.append(f"{label}: {str((res or {}).get('error') or 'нода не создана')[:60]}")
                    continue
                from services import nodes_engine as _ne
                cnode = await _ne.register_community_node(pool, owner_id, int(ch_id), label)
                # Аккаунт-создатель = владелец супергруппы → пишем его админом ноды,
                # чтобы назначение стаффа (community_set_staff) было кому промоутить.
                try:
                    await _ne.add_node_member(pool, int(cnode["id"]), int(acc["id"]), "admin")
                except Exception:
                    pass
                if not await _w._record_network_node(
                        pool, node_id=n["id"], ref_id=int(ch_id), title=label):
                    manual.append(
                        f"{label}: нода создана (id {ch_id}), но узел плана её "
                        f"не запомнил — свяжите вручную")
                    unmarked += 1
                    continue
                node_ref[n["id"]] = int(ch_id)
                created += 1
                await _w._governed_sleep(pool, owner_id, random.uniform(30, 60))
            elif ntype == "bot":
                manual.append(f"{label}: бота создайте через @BotFather (Manager Mode)")

        # Рёбра: admin — назначить узел-источник администратором узла-канала;
        # attach/link — прикрепить группу как чат обсуждений к каналу. Всё делает
        # аккаунт-создатель (владелец созданных объектов). crosspost — нативного API
        # нет, помечаем как ручной шаг.
        for e in edges:
            etype = (e.get("edge_type") or "").lower()
            if await _w._is_cancelled(pool, op_id):
                await _w._mark_progress(pool, op_id, _done_n, *progress_claim)
                return {"status": "cancelled", "created": created, "wired": wired,
                        "summary": f"Отменено. Создано {created}, связано {wired}."}
            if etype in ("ownership", "partnership"):
                continue  # local metadata, not a Telegram deployment step
            await _w._mark_progress(pool, op_id, _done_n, *progress_claim)
            _done_n += 1
            s_id, t_id = e.get("source_node_id"), e.get("target_node_id")
            src_ref, dst_ref = node_ref.get(s_id), node_ref.get(t_id)
            if etype == "admin":
                if not dst_ref or not src_ref:
                    continue
                await _w._project_effect_gate(pool, op_id, owner_id, claimed_at)
                try:
                    if await account_manager.promote_to_admin(
                            acc["session_str"], dst_ref, int(src_ref), _acc=acc):
                        wired += 1
                        await _w._governed_sleep(pool, owner_id, random.uniform(10, 25))
                except Exception as ex:
                    _w.log.debug("_exec_deploy_network admin op=%d: %s", op_id, ex)
            elif etype in ("attach", "link"):
                if not src_ref or not dst_ref:
                    continue
                # Канал = broadcast-узел, группа = megagroup-узел. Определяем по типу.
                if node_type.get(s_id) in ("group", "chat") and node_type.get(t_id) == "channel":
                    channel_ref, group_ref = dst_ref, src_ref
                else:
                    channel_ref, group_ref = src_ref, dst_ref
                await _w._project_effect_gate(pool, op_id, owner_id, claimed_at)
                try:
                    if await account_manager.set_discussion_group(
                            acc["session_str"], channel_ref, group_ref, _acc=acc):
                        wired += 1
                        await _w._governed_sleep(pool, owner_id, random.uniform(10, 25))
                except Exception as ex:
                    _w.log.debug("_exec_deploy_network attach op=%d: %s", op_id, ex)
            elif etype == "crosspost":
                # Нативного кросспоста нет — создаём правило пересылки src → dst.
                # Запускается по требованию/расписанию (op crosspost_run).
                if not src_ref or not dst_ref:
                    continue
                await _w._project_effect_gate(pool, op_id, owner_id, claimed_at)
                saved = await _w._safe_execute(
                    pool,
                    "INSERT INTO crosspost_links(owner_id, source_channel_id, target_channel_id, account_id) "
                    "VALUES($1,$2,$3,$4) ON CONFLICT (owner_id, source_channel_id, target_channel_id) "
                    "DO UPDATE SET enabled=TRUE, account_id=EXCLUDED.account_id",
                    owner_id, int(src_ref), int(dst_ref), acc["id"])
                if saved == "INSERT 0 1":
                    wired += 1

        try:
            from services.organism import spine
            await spine.emit(pool, owner_id, "network_deployed",
                             {"instance_id": instance_id, "created": created, "wired": wired})
        except Exception:
            pass
        await _w._mark_progress(pool, op_id, _done_n, *progress_claim)
        parts = [f"🔗 Создано {created}, настроено связей {wired}"]
        if unmarked:
            # Работа была, но не доведена: объекты созданы, а план их не знает.
            # Закрывать это как «готово» нельзя — повтор создаст их заново.
            parts.append(
                f"⚠️ Не запомнено узлов: {unmarked} — объекты созданы и есть в "
                f"каталоге, но план о них не знает")
        if manual:
            parts.append("Вручную: " + "; ".join(manual[:5]))
        # ok/failed — не украшение: classify_final судит по счётчикам, и
        # «partial» с пустыми счётчиками он превращает в «done». Незапомненный
        # узел — именно непройденная работа: объект создан, а план о нём не
        # знает, и повтор создаст его заново.
        failed = max(unmarked, _done_n - created - wired)
        status = "done" if not failed else ("partial" if created + wired else "failed")
        if failed:
            parts.append(f"Не выполнено шагов: {failed}")
        return {"status": status,
                "created": created, "wired": wired, "unmarked": unmarked,
                "ok": created + wired, "failed": failed,
                "manual": manual, "summary": " · ".join(parts)}
    finally:
        await _w.release_accounts([_claimed_acc])


async def _exec_community_add_channel(
    pool: asyncpg.Pool, bot: _w.Bot, op_id: int, owner_id: int, params: dict
) -> dict:
    """Ноды-комьюнити: создать канал (форум-топик) в ноде через Bot API.
    Выполняется в процессе бота (у mini_app нет bot-инстанса)."""
    from services import nodes_engine
    try:
        node_id = int(params.get("node_id"))
    except (TypeError, ValueError):
        return {"status": "failed", "summary": "⚠️ Канал ноды: не указан node_id"}
    names = (params.get("names") or ([params["name"]] if params.get("name") else []))[:20]
    await _w._declare_total_items(pool, op_id, len(names))
    # Повтор не должен создавать ВТОРОЙ комплект топиков: `create_forum_topic`
    # каждый раз выдаёт новый thread_id, одноимённые топики Телеграм не
    # склеивает, и `ON CONFLICT (node_id, tg_topic_id)` в фабрике не спасает.
    # Ключ — номер шага, а не имя: имена в списке могут повторяться, а позиция
    # в пакете устойчива (цикл всегда идёт по `names` в одном порядке).
    # Сбой чтения журнала — отказ (см. `completed_steps`), а не пустое
    # множество: неизвестность трактуем в пользу «уже сделано».
    _done_steps = await _w.completed_steps(pool, op_id)
    if _done_steps:
        _w.log.info("community_add_channel op=%d: повтор — %d каналов уже созданы",
                 op_id, len(_done_steps))
    created = 0
    # Топик создан, а отметка о нём не записалась. Такой случай нельзя просто
    # проглотить: повтор создаст этот топик второй раз (см. _exec_deploy_network,
    # где этот же счёт появился после ровно такого прогона «готово»).
    unmarked = 0
    failed_names = 0
    for _i, nm in enumerate(names):
        step = _i + 1
        if step in _done_steps:
            created += 1
            await _w._mark_progress(pool, op_id, created)
            continue
        if await _w._is_cancelled(pool, op_id):
            break
        res = await nodes_engine.create_community_channel(pool, bot, owner_id, node_id, str(nm))
        if not res:
            # Имя, на котором Телеграм отказал, обязано быть названо. Раньше
            # отказ не оставлял НИ СЛЕДА: сводка печатала «создано каналов 3»
            # из пяти, и какие два имени перезапускать — владелец не знал.
            # Строка цель не закрывает: повтор обязан попробовать это имя снова.
            failed_names += 1
            await _w._journal_error(
                pool, op_id, step, str(nm)[:128],
                "канал ноды не создан",
                log_ctx=f"[community_add_channel op={op_id}]",
                where="community_add_channel_error")
        if res:
            created += 1
            # Через общую дверь журнала, а не своим execute: по ЭТОЙ отметке
            # `completed_steps` выше решает, какие шаги повтор пропустит, а
            # создание топика необратимо.
            _marked = await _w._journal_done(
                pool, op_id, step, str(nm)[:128],
                f"topic_id={res.get('tg_topic_id')}")
            await _w._mark_progress(pool, op_id, created)
            if not _marked:
                unmarked += 1
                _w.log.error(
                    "community_add_channel op=%d: отметка о созданном топике "
                    "«%s» не записалась — повтор создаст его второй раз "
                    "(потерь в этом проходе: %d)", op_id, str(nm)[:64], unmarked)
                if unmarked >= _w._MAX_UNMARKED_PER_PASS:
                    # Две потери в одном проходе — дверь не работает, и каждый
                    # следующий топик добавит к повтору ещё одну копию.
                    _w.log.error(
                        "community_add_channel op=%d: журнал целей не пишет — "
                        "пачку останавливаем на %d-м имени", op_id, step)
                    break
            await asyncio.sleep(random.uniform(1.5, 3.5))
    _summary = f"🖥 Ноды: создано каналов {created}"
    if failed_names:
        # Честный счётчик: «создано 3» при пяти именах читалось как успех.
        _summary += f", не создано {failed_names} (имена — в журнале целей)"
    if unmarked:
        _summary += (f". Без отметки {unmarked} — повтор может создать их "
                     f"второй раз; остальные имена запустите заново")
    return {"status": "done" if created else "failed", "created": created,
            "fail": failed_names, "unmarked": unmarked, "summary": _summary}


async def _exec_community_create_group(
    pool: asyncpg.Pool, bot: _w.Bot, op_id: int, owner_id: int, params: dict
) -> dict:
    """Community Builder: создать супергруппу-форум аккаунтом владельца, ввести
    основной бот администратором и привязать сообщество по шаблону.

    Необратимое создание отмечается строкой cb_create_receipts ДО вызова
    Telegram (см. services/community_builder); повтор после обрыва второй группы
    не делает. После создания ставит в очередь развёртывание (community_deploy),
    чей журнал cb_deploy_items уже держит идемпотентность тем и сообщений."""
    from services import account_manager
    from services import community_builder as cb
    from services import community_templates as ct
    from services import community_i18n as ci
    from services import community_translate as ctr
    from services import community_society as soc
    from services import operation_bus
    from services import brand_injection

    template_key = str(params.get("template_key") or "infragram_society")
    lang = ci.norm_lang(params.get("lang"))
    title = str(params.get("title") or "").strip()[:ct.MAX_CHAT_TITLE]
    about = str(params.get("description") or "").strip()[:ct.MAX_CHAT_DESCRIPTION]
    want_acc = params.get("account_id")

    receipt = await cb.create_receipt(pool, op_id)
    if receipt and receipt.get("status") == "created" and receipt.get("community_id"):
        # Повтор уже успешной операции: группа есть, добиваем только очередь
        # развёртывания (её постановка идемпотентна по времени).
        await operation_bus.submit(pool, owner_id, "community_deploy",
                                   {"community_id": int(receipt["community_id"])})
        return {"status": "done", "ok": 1,
                "summary": "🏛 Группа уже создана, развёртывание в очереди"}
    if receipt and not receipt.get("tg_chat_id"):
        # Строка 'creating' без chat_id — обрыв между вызовом и записью. Была ли
        # группа создана, неизвестно; второй раз не создаём.
        return {"status": "failed", "failed": 1,
                "summary": "🏛 Создание группы было прервано. Проверьте список групп в Telegram "
                           "и запустите создание заново, если группы нет."}

    # Шаблон (при необходимости переведённый на язык сообщества) готовим ДО
    # создания группы: сбой перевода не должен оставить пустую группу.
    tpl = await cb.get_template(pool, owner_id, template_key)
    if not tpl:
        return {"status": "failed", "failed": 1, "summary": "⚠️ Шаблон сообщества не найден"}
    config = None
    if lang and ci.community_lang(tpl) != lang:
        try:
            config = await ctr.translate_template(pool, owner_id, tpl, lang)
        except ct.ConfigError as e:
            return {"status": "failed", "failed": 1, "summary": f"⚠️ Перевод шаблона: {e}"}
    cfg = ct.validate_config(config or tpl)
    if not title:
        title = cfg["group"]["title"] or "Сообщество"

    # Аккаунт владельца: выбранный или здоровый из его пула (карантин уважаем).
    accounts = await _w.resource_selector.select_all_active(
        pool, owner_id, include_ids=[int(want_acc)] if want_acc else None,
        action_type="create_channel", respect_quarantine=True)
    if not accounts:
        return {"status": "failed", "failed": 1,
                "summary": "⚠️ Нет доступного аккаунта для создания группы. "
                           "Добавьте аккаунт или снимите карантин и повторите."}
    claimed = await _w.try_claim_accounts([int(a["id"]) for a in accounts])
    acc = next((dict(a) for a in accounts if int(a["id"]) in set(claimed)), None)
    if not acc:
        return {"status": "requeue", "summary": "Аккаунт занят другой операцией — повторю позже"}

    sess, tg = await _w._community_tg()
    try:
        from config import BOT_TOKEN
        bot_id = int(str(BOT_TOKEN).split(":", 1)[0])
        try:
            me = await tg.call("getMe")
            bot_username = me.get("username") or ""
        except cb.TgError:
            bot_username = ""
        if not bot_username:
            return {"status": "failed", "failed": 1, "summary": "⚠️ Не удалось определить бота Infragram"}

        # Отметка создания ДО необратимого вызова.
        if not await cb.claim_create(pool, op_id, owner_id, int(acc["id"]), title):
            return {"status": "failed", "failed": 1, "summary": "🏛 Создание уже выполняется"}
        # Полоса из четырёх шагов: группа → форум и бот-админ → привязка →
        # очередь развёртывания. Создание идёт через несколько RPC Telegram и
        # занимает время — без движущейся полосы владелец не отличит работу от
        # зависания (см. _mark_progress).
        await _w._safe_execute(
            pool, "UPDATE operation_queue SET total_items=$1 WHERE id=$2", 4, op_id,
            log_ctx=f"[cb_create_group op={op_id}]")
        try:
            brand = await brand_injection.is_user_free_tier(pool, owner_id)
        except Exception:
            brand = False
        res = await account_manager.create_forum_supergroup(
            acc["session_str"], title, about=about, _acc=acc, brand_promo=brand)
        chat_id = res.get("channel_id") if isinstance(res, dict) else None
        if not chat_id or res.get("error"):
            await cb.settle_create(pool, op_id, error=str((res or {}).get("error") or "группа не создана"))
            return {"status": "failed", "failed": 1,
                    "summary": f"⚠️ Группа не создана: {str((res or {}).get('error') or 'ошибка Telegram')[:120]}"}
        # Супергруппа Telegram хранится как -100<channel_id> в Bot API.
        tg_chat_id = int(f"-100{chat_id}")
        await cb.settle_create(pool, op_id, tg_chat_id=tg_chat_id)
        await _w._mark_progress(pool, op_id, 1)

        if not res.get("forum"):
            # Форум не включился — без тем развернуть сообщество нельзя.
            await cb.settle_create(pool, op_id, tg_chat_id=tg_chat_id,
                                   error="форум-режим не включился")
            return {"status": "partial", "ok": 1, "failed": 1,
                    "summary": "🏛 Группа создана, но «Темы» не включились. Включите их в настройках "
                               "группы вручную, затем привяжите группу через «Проверить группу»."}

        admin = await account_manager.add_bot_as_forum_admin(
            acc["session_str"], chat_id, bot_username, _acc=acc)
        if not admin.get("ok"):
            await cb.settle_create(pool, op_id, tg_chat_id=tg_chat_id,
                                   error="бот не стал админом: " + str(admin.get("error"))[:120])
            return {"status": "partial", "ok": 1, "failed": 1,
                    "summary": "🏛 Группа создана, но бот не получил права администратора "
                               f"({str(admin.get('error'))[:80]}). Выдайте их вручную и привяжите группу."}
        await _w._mark_progress(pool, op_id, 2)

        chat_info = {"title": title, "description": about, "is_forum": True,
                     "created_by": "community_builder", "account_id": int(acc["id"])}
        com = await cb.create_community(pool, owner_id, tg_chat_id, template_key,
                                        chat_info=chat_info,
                                        overrides={"title": title, "description": about or None},
                                        config=config)
        await soc.kb_seed_from_config(pool, com["id"], com["config"])
        await cb.settle_create(pool, op_id, tg_chat_id=tg_chat_id, community_id=int(com["id"]))
        await _w._mark_progress(pool, op_id, 3)
        await operation_bus.submit(pool, owner_id, "community_deploy", {"community_id": int(com["id"])})
        await _w._mark_progress(pool, op_id, 4)
        return {"status": "done", "ok": 1, "community_id": int(com["id"]),
                "summary": f"🏛 Группа «{title}» создана, бот — администратор, развёртывание в очереди"}
    finally:
        await sess.close()
        await _w.release_accounts([int(acc["id"])])


async def _exec_community_deploy(
    pool: asyncpg.Pool, bot: _w.Bot, op_id: int, owner_id: int, params: dict
) -> dict:
    """Community Builder: развернуть/обновить инфраструктуру сообщества.

    Идемпотентность держит журнал `cb_deploy_items` (ключ элемента + отпечаток
    содержимого, занятие ключа ДО создания) — см. services/community_builder."""
    from services import community_builder as cb
    try:
        community_id = int(params.get("community_id"))
    except (TypeError, ValueError):
        return {"status": "failed", "summary": "⚠️ Сообщество: не указан id"}
    sess, tg = await _w._community_tg()
    try:
        from config import BOT_TOKEN
        bot_id = int(str(BOT_TOKEN).split(":", 1)[0])
        return await cb.run_deploy(
            pool, tg, owner_id=owner_id, community_id=community_id, op_id=op_id,
            bot_id=bot_id, hooks=_w._community_hooks(pool, op_id),
            only=params.get("only") or None, force_keys=params.get("force_keys") or None)
    finally:
        await sess.close()


async def _exec_community_publish(
    pool: asyncpg.Pool, bot: _w.Bot, op_id: int, owner_id: int, params: dict
) -> dict:
    """Публикация материала сообщества; отметка «опубликовано» — до отправки."""
    from services import community_builder as cb
    sess, tg = await _w._community_tg()
    try:
        return await cb.run_publish(pool, tg, owner_id=owner_id, params=params,
                                    hooks=_w._community_hooks(pool, op_id), op_id=op_id)
    finally:
        await sess.close()


async def _exec_community_club_invites(
    pool: asyncpg.Pool, bot: _w.Bot, op_id: int, owner_id: int, params: dict
) -> dict:
    """Персональные приглашения в закрытый клуб; строка приглашения — до ссылки."""
    from services import community_builder as cb
    sess, tg = await _w._community_tg()
    try:
        return await cb.run_club_invites(pool, tg, owner_id=owner_id, params=params,
                                         hooks=_w._community_hooks(pool, op_id))
    finally:
        await sess.close()


async def _exec_community_core(
    pool: asyncpg.Pool, bot: _w.Bot, op_id: int, owner_id: int, params: dict
) -> dict:
    """Ядро сообщества: метки, исключение не продливших, приглашение бывших."""
    from services import community_core
    sess, tg = await _w._community_tg()
    try:
        return await community_core.run_action(pool, tg, owner_id=owner_id, params=params,
                                               hooks=_w._community_hooks(pool, op_id))
    finally:
        await sess.close()


async def _node_members_already(pool, node_id: int) -> list[int]:
    """Кто в ноде УЖЕ состоит. Дверь идемпотентности оживления ноды.

    Вынесено в своё имя не ради красоты: реестр дверей
    (`tests/test_every_mutating_executor_is_idempotent.py`) узнаёт двери по
    тексту, и ключ по имени таблицы `community_node_members` совпадал бы и с
    `_exec_community_set_staff`, который эту таблицу только ЧИТАЕТ, чтобы знать
    кого промоутить. Там это не дверь, и реестр начал бы прятать настоящую
    находку. Имя функции такой двусмысленности не создаёт.
    """
    rows = await _w._safe_fetch(
        pool,
        "SELECT account_id FROM community_node_members WHERE node_id=$1",
        int(node_id), log_ctx=f"[node_members node={node_id}]")
    return sorted({int(r["account_id"]) for r in (rows or [])})


async def _exec_community_liven(
    pool: asyncpg.Pool, bot: _w.Bot, op_id: int, owner_id: int, params: dict
) -> dict:
    """Оживить ноду флотом: N аккаунтов вступают в её супергруппу и становятся
    участниками. Дальше их поддерживает ghost_engine (это их подписка). Под
    губернатором. Роль по умолчанию 'member'."""
    from services import account_manager, nodes_engine
    try:
        node_id = int(params.get("node_id"))
    except (TypeError, ValueError):
        return {"status": "failed", "summary": "⚠️ Оживление: не указан node_id"}
    node = await _w._safe_fetchrow(
        pool, "SELECT tg_chat_id FROM community_nodes WHERE id=$1 AND owner_id=$2 AND is_active",
        node_id, owner_id)
    if not node:
        return {"status": "failed", "summary": "⚠️ Нода не найдена"}
    try:
        count = max(1, min(int(params.get("count") or 5), 50))
    except (TypeError, ValueError):
        count = 5
    # ДВЕРЬ ИДЕМПОТЕНТНОСТИ: кто в ноде уже состоит. Повтор прогона здесь норма
    # (деплой на каждом пуше возвращает операцию в очередь и гонит её с начала),
    # а вступление необратимо и лимитируемо. Без этой двери повтор делал до
    # пятидесяти настоящих joinChannel по чату, где флот уже сидит, и — хуже —
    # выбор аккаунтов шёл заново и мог взять ДРУГИЕ: владелец просил пять, а
    # после одного воскрешения в ноде оказывалось десять.
    #
    # Поэтому задача читается как «довести ноду ДО count», а не «вступить count
    # раз»: свои исключаются из выбора, а остаток считается от фактического
    # числа участников.
    _in_node = await _w._node_members_already(pool, node_id)
    _need = max(0, count - len(_in_node))
    if _need <= 0:
        return {"status": "done", "joined": 0,
                "summary": (f"🏛 Оживление ноды: в ней уже {len(_in_node)} "
                            f"аккаунтов флота из запрошенных {count} — "
                            f"вступать некому")}
    # Одна дверь к аккаунту (шаг №1 аудита): выбор через флуд-осознанный слой
    # вместо сырого random() — не берём аккаунт в кулдауне/мёртвый по статусу и
    # получаем полный транспорт (owner_id + cf_relay_url). min_trust=0.0 —
    # порог доверия здесь не вводим, меняем только «какой аккаунт безопасно взять».
    from services import resource_selector as _rsel
    accs = await _rsel.select_accounts(
        pool, owner_id, _need, min_trust_score=0.0,
        exclude_ids=_in_node or None)
    chat_id = int(node["tg_chat_id"])
    # Пригласительная ссылка через бота (он админ ноды) — так вступают и в
    # приватную только что созданную супергруппу (по id без access_hash нельзя).
    invite_link = None
    try:
        inv = await bot.create_chat_invite_link(chat_id=chat_id)
        invite_link = getattr(inv, "invite_link", None)
    except Exception as e:
        _w.log.warning("_exec_community_liven invite link op=%d chat=%s: %s", op_id, chat_id, e)
    if not invite_link:
        return {"status": "failed",
                "summary": "⚠️ Оживление: бот не смог создать ссылку (нужен админ с правом приглашать)"}
    joined = 0
    busy = 0
    _done_n = 0
    for acc in (accs or []):
        if await _w._is_cancelled(pool, op_id):
            break
        # Полоса прогресса операции: без этой отметки done_items остаётся
        # нулём весь прогон и владелец видит «0 из N» всё время работы.
        await _w._mark_progress(pool, op_id, _done_n)
        _done_n += 1
        # Захват на КАЖДЫЙ аккаунт: вступает он своей живой сессией. Занятый
        # пропускаем, а не открываем на нём вторую сессию (AUTH_KEY_DUPLICATED).
        if not await _w.try_claim_account(int(acc["id"])):
            busy += 1
            await _w._journal_account_outcome(
                pool, op_id, _done_n, dict(acc), ok=False, skipped=True,
                message="занят другой операцией")
            continue
        _claimed_acc = int(acc["id"])
        try:
            res = await account_manager.join_channel(
                acc["session_str"], invite_link, _acc=dict(acc))
        except Exception as e:
            _w.log.debug("_exec_community_liven join op=%d acc=%s: %s", op_id, acc["id"], e)
            await _w._journal_account_outcome(
                pool, op_id, _done_n, dict(acc), ok=False,
                message=f"не вступил: {str(e)[:200] or type(e).__name__}")
            continue
        finally:
            # join_channel закрывает сессию сам — держать аккаунт дольше незачем.
            await _w.release_accounts([_claimed_acc])
        if isinstance(res, dict) and (not res.get("error") or res.get("already_member")):
            # «Уже в чате» — тоже член сообщества: засчитываем, не теряем аккаунт.
            await nodes_engine.add_node_member(pool, node_id, int(acc["id"]), "member")
            joined += 1
            await _w._journal_account_outcome(
                pool, op_id, _done_n, dict(acc), ok=True,
                message=("уже в ноде" if res.get("already_member") else "вступил в ноду"))
            await _w._governed_sleep(pool, owner_id, random.uniform(20, 45))
        else:
            _err = res.get("error") if isinstance(res, dict) else None
            await _w._journal_account_outcome(
                pool, op_id, _done_n, dict(acc), ok=False,
                message=f"не вступил: {str(_err or 'нет ответа')[:200]}")
    await _w._mark_progress(pool, op_id, _done_n)
    # Просили N аккаунтов, а свободных нашлось меньше — операция закончится с
    # полосой ниже ста процентов, и владелец должен прочитать почему, а не
    # гадать, оборвалась она или нет.
    # Нехватка считается от ОСТАТКА, а не от исходного count: часть ноды уже
    # набрана прошлым прогоном, и «нашлось 2 из 5» на доборе двоих было бы
    # неправдой.
    _short = len(accs or []) < _need
    return {"status": "done", "joined": joined,
            "summary": (f"🏛 Оживление ноды: вступило {joined} аккаунтов флота"
                        + (f" (в ноде было {len(_in_node)})" if _in_node else "")
                        + (f" · свободных аккаунтов нашлось {len(accs or [])} из {_need}"
                           if _short else "")
                        + (f" · пропущено занятых: {busy}" if busy else ""))}


async def _exec_community_set_staff(
    pool: asyncpg.Pool, bot: _w.Bot, op_id: int, owner_id: int, params: dict
) -> dict:
    """Назначить участников-флот ноды модераторами/админами (роли): промоут в
    супергруппе через владельца ноды + запись роли. account_ids + role."""
    from services import account_manager, nodes_engine
    try:
        node_id = int(params.get("node_id"))
    except (TypeError, ValueError):
        return {"status": "failed", "summary": "⚠️ Роли: не указан node_id"}
    role = params.get("role")
    role = role if role in ("moderator", "admin") else "moderator"
    node = await _w._safe_fetchrow(
        pool, "SELECT tg_chat_id FROM community_nodes WHERE id=$1 AND owner_id=$2 AND is_active",
        node_id, owner_id)
    if not node:
        return {"status": "failed", "summary": "⚠️ Нода не найдена"}
    acc_ids = [int(x) for x in (params.get("account_ids") or []) if str(x).isdigit()]
    if not acc_ids:
        return {"status": "failed", "summary": "⚠️ Роли: не выбраны аккаунты"}
    # Промоутить может только владелец/админ супергруппы (с правом add_admins).
    # Берём аккаунт-члена ноды с ролью admin (это создатель супергруппы); только
    # если такого нет — откатываемся на любой активный (может не иметь прав).
    owner_acc = await _w._safe_fetchrow(
        pool, "SELECT a.id, a.session_str, a.device_model, a.system_version, a.app_version, "
        "a.lang_code, a.system_lang_code, a.proxy_id FROM community_node_members m "
        "JOIN tg_accounts a ON a.id=m.account_id "
        "WHERE m.node_id=$1 AND m.role='admin' AND a.is_active AND a.session_str IS NOT NULL "
        "ORDER BY m.joined_at LIMIT 1", node_id)
    if not owner_acc:
        # Одна дверь: фолбэк-промоутер — через флуд-осознанный выбор, а не первый
        # попавшийся по id (не берём аккаунт в кулдауне/мёртвый по статусу).
        from services import resource_selector as _rsel
        owner_acc = await _rsel.select_account(pool, owner_id, min_trust_score=0.0)
    if not owner_acc:
        return {"status": "failed", "summary": "⚠️ Роли: нет аккаунта-промоутера"}

    # Отказной захват: операция работает живой сессией этого аккаунта.
    # Без захвата он мог параллельно вести другую операцию (две сессии на
    # одном auth-key → AUTH_KEY_DUPLICATED).
    if not await _w.try_claim_account(int(owner_acc["id"])):
        return {"status": "requeue",
                "summary": "⏳ Аккаунт занят другой операцией — попробуйте позже"}
    _claimed_acc = int(owner_acc["id"])

    try:
        chat_id = int(node["tg_chat_id"])
        promoted = 0
        # Провалы считаются наравне с успехами. Исход операции решает
        # `op_status.classify_final` по счётчикам, и по тем же счётчикам судят
        # предохранители (circuit breaker, пейсинг, детектор вспышек банов).
        # Промоут не проходит ровно там, где у промоутера нет прав или он под
        # ограничением, — то есть в момент, когда защита обязана увидеть сбой.
        failed_n = 0
        _done_n = 0
        for aid in acc_ids:
            if await _w._is_cancelled(pool, op_id):
                break
            # Полоса прогресса операции: без отметки done_items остаётся нулём
            # весь прогон, а между промоутами проходит 10–25 секунд.
            await _w._mark_progress(pool, op_id, _done_n)
            _done_n += 1
            target = await _w._safe_fetchrow(
                pool, "SELECT tg_user_id FROM tg_accounts WHERE id=$1 AND owner_id=$2", aid, owner_id)
            uid_tg = target["tg_user_id"] if target else None
            if not uid_tg:
                failed_n += 1
                await _w._journal_account_outcome(
                    pool, op_id, _done_n, {"id": aid}, ok=False,
                    message="у аккаунта нет Telegram id — не найден у владельца")
                continue
            try:
                ok = await account_manager.promote_to_admin(
                    owner_acc["session_str"], chat_id, int(uid_tg), _acc=dict(owner_acc),
                    ban_users=True, delete_messages=True, pin_messages=True,
                    add_admins=(role == "admin"))
                if ok:
                    await nodes_engine.add_node_member(pool, node_id, aid, role)
                    promoted += 1
                    await _w._journal_account_outcome(
                        pool, op_id, _done_n, {"id": aid}, ok=True,
                        message=f"назначен: {role}")
                    await _w._governed_sleep(pool, owner_id, random.uniform(10, 25))
                else:
                    failed_n += 1
                    await _w._journal_account_outcome(
                        pool, op_id, _done_n, {"id": aid}, ok=False,
                        message="промоут не прошёл: у промоутера нет прав или он ограничен")
            except Exception as e:
                failed_n += 1
                await _w._journal_account_outcome(
                    pool, op_id, _done_n, {"id": aid}, ok=False,
                    message=f"промоут не прошёл: {str(e)[:200] or type(e).__name__}")
                # Не debug: отказ промоута — это либо нет прав у промоутера,
                # либо ограничение на аккаунте, и оба случая нужно видеть.
                _w.log.warning("_exec_community_set_staff op=%d acc=%s: %s", op_id, aid, e)
        await _w._mark_progress(pool, op_id, _done_n)
        _tail = f", не удалось {failed_n}" if failed_n else ""
        return {"status": "done", "ok": promoted, "failed": failed_n,
                "promoted": promoted,
                "summary": f"🛡 Роли ноды: назначено {promoted} ({role}){_tail}"}
    finally:
        await _w.release_accounts([_claimed_acc])


def crosspost_target(link) -> str:
    """Подпись связки кросспостинга в журнале: «канал A → канал B»."""
    return f"{link['source_channel_id']} → {link['target_channel_id']}"


async def _journal_crosspost(pool, op_id: int, step: int, link, status: str,
                             message: str, acc_id=None) -> None:
    """Строка журнала по связке кросспостинга (вкладки «Цели» и «Исполнители»)."""
    outcome = {"ok": _outcomes.OK, "skip": _outcomes.DEFERRED}.get(
        status) or _outcomes.classify_message(message)
    await _w._journal_write(
        pool,
        "INSERT INTO operation_log(op_id, step_num, target, status, message, acc_id, outcome) "
        "VALUES($1,$2,$3,$4,$5,$6,$7)",
        int(op_id), int(step), crosspost_target(link), status, message[:300],
        (int(acc_id) if acc_id else None), outcome,
        log_ctx=f"[crosspost_journal op={op_id}]", where="crosspost_run")


async def _exec_crosspost_run(
    pool: asyncpg.Pool, bot: _w.Bot, op_id: int, owner_id: int, params: dict
) -> dict:
    """Связки 2c: прогнать кросспостинг — переслать новые посты по всем активным
    правилам владельца (crosspost_links). Под губернатором. Один прогон = одна
    сессия на аккаунт-форвардер (безопасно), курсор last_msg_id двигается вперёд.
    """
    from services import account_manager
    only_id = params.get("link_id")
    if only_id:
        links = await _w._safe_fetch(
            pool, "SELECT * FROM crosspost_links WHERE owner_id=$1 AND id=$2 AND enabled",
            owner_id, int(only_id))
    else:
        links = await _w._safe_fetch(
            pool, "SELECT * FROM crosspost_links WHERE owner_id=$1 AND enabled "
            "ORDER BY COALESCE(last_run_at, to_timestamp(0)) ASC LIMIT 50", owner_id)
    if not links:
        return {"status": "done", "summary": "🔁 Кросспостинг: активных правил нет"}
    total_fwd = 0
    runs = 0
    _done_n = 0
    for lk in links:
        if await _w._is_cancelled(pool, op_id):
            break
        # Полоса прогресса операции: без этой отметки done_items остаётся
        # нулём весь прогон и владелец видит «0 из N» всё время работы.
        await _w._mark_progress(pool, op_id, _done_n)
        _done_n += 1
        acc = None
        if lk.get("account_id"):
            acc = await _w._safe_fetchrow(
                pool, "SELECT id, session_str, device_model, system_version, app_version, "
                "lang_code, system_lang_code, proxy_id FROM tg_accounts "
                "WHERE id=$1 AND owner_id=$2 AND is_active AND session_str IS NOT NULL",
                lk["account_id"], owner_id)
        if not acc:
            # Одна дверь: фолбэк-аккаунт для связки — через флуд-осознанный выбор
            # (не берём кулдаун/мёртвый по статусу), а не первый по id.
            from services import resource_selector as _rsel
            acc = await _rsel.select_account(pool, owner_id, min_trust_score=0.0)
        if not acc:
            await _journal_crosspost(pool, op_id, _done_n, lk, "skip",
                                     "нет доступного аккаунта-форвардера")
            continue
        # Захват на КАЖДУЮ связку: аккаунт здесь свой у каждой ссылки, поэтому
        # держим его ровно на время пересылки, а не на весь прогон.
        if not await _w.try_claim_account(int(acc["id"])):
            _w.log.info("_exec_crosspost_run: аккаунт %s занят — связка %s пропущена",
                     acc["id"], lk.get("id"))
            await _journal_crosspost(pool, op_id, _done_n, lk, "skip",
                                     "аккаунт занят другой операцией", acc_id=acc["id"])
            continue
        _claimed_acc = int(acc["id"])

        # Курсор двигаем ПОСЛЕ КАЖДОГО поста, а не по возврату пересылки.
        #
        # Пачка — до 20 постов с человеческими паузами, то есть минута-полторы
        # работы. Перезапуск контейнера случается на КАЖДОМ деплое рабочей
        # ветки, и раньше он приходился ровно на эту минуту так: посты уже
        # уехали в целевой канал, а курсор остался на месте, потому что его
        # записывали одной строкой в конце. Следующий прогон пересылал те же
        # посты ВТОРОЙ РАЗ — подписчики видели дубли, а Telegram видел повтор
        # одинакового содержимого с одного аккаунта.
        #
        # Защиты от повтора у этого исполнителя нет и не нужно: курсор связки
        # и ЕСТЬ его журнал — но только если он двигается по ходу работы.
        _lk_id = lk["id"]

        async def _advance_cursor(msg_id: int, _link_id=_lk_id) -> None:
            await _w._safe_execute(
                pool,
                "UPDATE crosspost_links "
                "   SET last_msg_id = GREATEST(COALESCE(last_msg_id, 0), $1), "
                "       forwarded_total = forwarded_total + 1 "
                " WHERE id = $2",
                int(msg_id), _link_id)

        try:
            res = await account_manager.forward_new_posts(
                acc["session_str"], lk["source_channel_id"], lk["target_channel_id"],
                since_msg_id=int(lk["last_msg_id"] or 0), _acc=dict(acc),
                on_forwarded=_advance_cursor)
        except Exception as e:
            _w.log.debug("_exec_crosspost_run link=%s: %s", lk.get("id"), e)
            await _journal_crosspost(pool, op_id, _done_n, lk, "error",
                                     f"пересылка не прошла: {str(e)[:200] or type(e).__name__}",
                                     acc_id=_claimed_acc)
            continue
        finally:
            # forward_new_posts закрывает сессию сам — держать аккаунт дольше незачем.
            await _w.release_accounts([_claimed_acc])
        fwd = int(res.get("forwarded") or 0)
        total_fwd += fwd
        runs += 1
        await _journal_crosspost(pool, op_id, _done_n, lk, "ok",
                                 f"переслано постов: {fwd}" if fwd else "новых постов нет",
                                 acc_id=_claimed_acc)
        # Счётчик пересланного и курсор уже подняты колбэком, поэтому здесь
        # только отметка прогона и подстраховка курсора для ветки «связка
        # новая»: там пересылки не было, но курсор надо поставить на «сейчас».
        await _w._safe_execute(
            pool, "UPDATE crosspost_links "
            "   SET last_msg_id = GREATEST(COALESCE(last_msg_id, 0), $1), "
            "       last_run_at = now() WHERE id=$2",
            int(res.get("last_msg_id") or lk["last_msg_id"] or 0), lk["id"])
        if fwd:
            await _w._governed_sleep(pool, owner_id, random.uniform(5, 12))
    await _w._mark_progress(pool, op_id, _done_n)
    return {"status": "done", "forwarded": total_fwd, "rules": runs,
            "summary": f"🔁 Кросспостинг: переслано {total_fwd} по {runs} правил."}


async def _exec_promote_all_admins(
    pool: asyncpg.Pool, bot: _w.Bot, op_id: int, owner_id: int, params: dict
) -> dict:
    """Назначить все аккаунты пользователя администраторами указанного канала.

    Использует сессию owner_acc_id как учётную запись с правами admin, которая
    повышает остальные аккаунты. Аккаунты должны уже быть участниками канала.
    """
    from services import account_manager
    from database import db as _db

    owner_acc_id = int(params.get("owner_acc_id", 0))
    channel_id = int(params.get("channel_id", 0))

    if not owner_acc_id or not channel_id:
        return {"status": "failed", "summary": "⚠️ promote_all_admins: не указаны owner_acc_id или channel_id"}

    owner_acc = await _db.get_account_for_telethon(pool, owner_acc_id, owner_id)
    if not owner_acc:
        return {"status": "failed", "summary": "⚠️ promote_all_admins: аккаунт-администратор не найден"}

    accounts = await _w._safe_fetch(
            pool,
        "SELECT id, phone, first_name, tg_user_id FROM tg_accounts "
        "WHERE owner_id=$1 AND is_active=TRUE AND tg_user_id IS NOT NULL AND id != $2",
        owner_id, owner_acc_id,
    )
    if not accounts:
        return {"status": "done", "ok": 0, "fail": 0, "summary": "👑 Нет других аккаунтов для назначения"}

    # Отказной захват: операция работает живой сессией этого аккаунта.
    # Без захвата он мог параллельно вести другую операцию (две сессии на
    # одном auth-key → AUTH_KEY_DUPLICATED).
    if not await _w.try_claim_account(int(owner_acc["id"])):
        return {"status": "requeue",
                "summary": "⏳ Аккаунт занят другой операцией — попробуйте позже"}
    _claimed_acc = int(owner_acc["id"])

    try:

        n = len(accounts)
        await _w._safe_execute(
                pool,"UPDATE operation_queue SET total_items=$1 WHERE id=$2", n, op_id)

        ok_count = 0
        fail_count = 0
        # Причина каждого отказа — в журнал операции и в итог. Раньше отказ был
        # голым False: «Ошибок: 42» без единого слова, почему, и владелец не мог
        # отличить «аккаунт не вступил в канал» от «у канала кончились места
        # админа» (Telegram держит их около 50).
        _why_ru = {
            "not_participant": "аккаунт не состоит в канале — сначала вступление",
            "no_add_admins": "у аккаунта-владельца нет права «Назначать админов»",
            "rights_forbidden": "аккаунт-владелец не может передать эти права — "
                                "админ выдаёт только те права, что есть у него самого",
            "admins_too_much": "у канала закончились места админа (лимит Telegram)",
            "flood": "Telegram попросил паузу",
        }
        _reasons: dict = {}
        _stop_reason = ""
        _not_reached = 0
        # Повтор (перезапуск на деплое, сброс зависшей) не промоутит заново
        # тех, кому права уже выданы: каждый лишний EditAdmin — запрос
        # промоутера, самого ценного аккаунта, к паузе Telegram.
        _done_before = await _w.completed_targets(pool, op_id)

        for idx, acc in enumerate(accounts):
            if _stop_reason:
                _not_reached += 1
                continue
            if await _w._is_cancelled(pool, op_id):
                return {
                    "status": "cancelled",
                    "ok": ok_count,
                    "fail": fail_count,
                    "summary": f"Отменено. Назначено: {ok_count}/{n}",
                }
            _target = acc.get("phone") or f"акк #{acc['id']}"
            if _target in _done_before:
                ok_count += 1
                await _w._safe_execute(
                    pool, "UPDATE operation_queue SET done_items=done_items+1 WHERE id=$1", op_id)
                continue
            try:
                ok, _why = await account_manager.promote_to_admin_ex(
                    owner_acc["session_str"], channel_id, acc["tg_user_id"],
                    _acc=dict(owner_acc), pool=pool,
                )
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                _w.log.warning("_exec_promote_all_admins op=%d acc=%s: %s", op_id, acc.get("id"), exc)
                ok, _why = False, "error"
            if ok:
                ok_count += 1
                await _w._journal_done(
                    pool,
                    op_id,
                    idx + 1,
                    _target,
                    "права выданы")
            else:
                fail_count += 1
                _txt = _why_ru.get(_why, "не удалось выдать права")
                _reasons[_txt] = _reasons.get(_txt, 0) + 1
                await _w._journal_write(
                    pool, "INSERT INTO operation_log(op_id, step_num, target, status, message, outcome) "
                    "VALUES($1,$2,$3,'error',$4,$5)", op_id, idx + 1, _target, _txt, _outcomes.classify_message(_txt))
                # Дальше этот отказ повторится у всех остальных — не жжём
                # запросы промоутера, а честно говорим, сколько не дошло.
                if _why in ("no_add_admins", "rights_forbidden", "admins_too_much", "flood"):
                    _stop_reason = _txt

            await _w._safe_execute(
                    pool,"UPDATE operation_queue SET done_items=done_items+1 WHERE id=$1", op_id)
            if idx < n - 1 and not _stop_reason:
                # межаккаунтный темп под губернатором (давление флота тормозит)
                await asyncio.sleep(await _w._governed_delay(pool, owner_id, 2.0))

        summary = (
            f"👑 Назначение администраторов канала\n"
            f"✅ Успешно: {ok_count}/{n}"
            + (f"\n⚠️ Ошибок: {fail_count}" if fail_count else "")
            + "".join(f"\n  • {t}: {c}" for t, c in _reasons.items())
            + (f"\n⏸ Не дошла очередь: {_not_reached} — остановлено: {_stop_reason}"
               if _not_reached else "")
        )
        if _not_reached:
            await _w._safe_execute(
                pool, "UPDATE operation_queue SET done_items=total_items WHERE id=$1", op_id)
        return {"status": "done", "ok": ok_count, "fail": fail_count, "total": n, "summary": summary}
    finally:
        await _w.release_accounts([_claimed_acc])


async def _exec_create_chatlist_folder(
    pool: asyncpg.Pool, bot: _w.Bot, op_id: int, owner_id: int, params: dict
) -> dict:
    """Собрать общую папку из своих чатов и экспортировать chatlist-ссылку.

    Инвайтинг «от обратного»: одна ссылка добавляет человеку сразу всю связку
    каналов+чат. Ссылку экспортирует сессия аккаунта-владельца — поэтому это
    операция, а не синхронный вызов из API (баноопасность/FloodWait/Premium-гейт
    решаются здесь, в защищённом слое).
    """
    from services import account_manager, chatlist_folders as cf
    from database import db as _db

    folder_id = params.get("folder_id")
    title = params.get("title") or "Подборка"
    chat_ids = [int(c) for c in (params.get("chat_ids") or [])]
    acc_id = params.get("acc_id")
    if not chat_ids:
        return {"status": "failed", "summary": "⚠️ В папке нет чатов"}

    # Идемпотентность повтора. Повтор здесь штатный: `_maybe_requeue` после
    # сетевой ошибки, сброс зависшей операции сторожем, перезапуск контейнера
    # (рабочая ветка едет на Railway, перезапуск — на каждом деплое). Исполнитель
    # пошёл бы сначала и СОЗДАЛ В TELEGRAM ВТОРУЮ ПАПКУ с тем же названием и
    # вторую chatlist-ссылку. Первая при этом осиротела бы: в базе хранится одна
    # ссылка на папку, и запись её затирает — отозвать потерянную владелец уже
    # не может, а папок у аккаунта конечное число.
    #
    # Журналом служит сама строка папки, как у кросспостинга — курсор связки.
    # Схема это и предполагала: комментарий к `filter_id` в
    # schema_v199_chatlist_folders.sql говорит «нужен для повторного экспорта той
    # же папки, а не создания новой при каждом клике», и `existing_filter_id` у
    # `create_shared_folder_link` для этого есть — просто никто его не передавал.
    _existing_filter_id = None
    if folder_id:
        _prev = await _w._safe_fetchrow(
            pool,
            "SELECT status, invite_link, filter_id FROM chatlist_folders "
            " WHERE id=$1 AND owner_id=$2",
            int(folder_id), owner_id,
            log_ctx=f"[chatlist_folder_resume op={op_id}]")
        if _prev and _prev["status"] == "ready" and _prev["invite_link"]:
            _w.log.info("chatlist folder op=%d: ссылка уже выдана прошлым прогоном "
                     "(folder=%s) — Telegram не трогаем", op_id, folder_id)
            return {"status": "done", "invite_link": _prev["invite_link"],
                    "summary": f"📁 Папка готова — ссылка: {_prev['invite_link']}"}
        if _prev and _prev["filter_id"]:
            # Папка в Telegram уже создана, сорвался только экспорт ссылки.
            # Переиспользуем её, иначе рядом встанет вторая такая же.
            _existing_filter_id = int(_prev["filter_id"])
            _w.log.info("chatlist folder op=%d: папка %s уже создана в Telegram "
                     "(filter_id=%s) — переиспользуем", op_id, folder_id,
                     _existing_filter_id)

    # Аккаунт-владелец сессии: либо указанный (загрузка одного по id), либо —
    # через единую флуд-осознанную дверь (resource_selector), а НЕ сырым SELECT
    # мимо неё: иначе можно взять аккаунт в кулдауне/на мёртвом прокси.
    if acc_id:
        acc = await _w._safe_fetchrow(pool,
            "SELECT id, session_str, first_name, phone, username, device_model, "
            "system_version, app_version, lang_code, system_lang_code, cf_relay_url, "
            "proxy_id FROM tg_accounts WHERE id=$1 AND owner_id=$2 "
            "AND is_active=TRUE AND session_str IS NOT NULL", int(acc_id), owner_id)
        if acc:
            # Тот же сырой SELECT, о котором предупреждает комментарий выше:
            # фильтры единой двери (пауза Telegram, мёртвый статус) к явно
            # указанному аккаунту применяются отдельной проверкой.
            _parked = await _w._single_account_parked(pool, int(acc["id"]))
            if _parked:
                return _parked
    else:
        from services import resource_selector as _rs

        _cands = await _rs.select_all_active(pool, owner_id, action_type="default")
        acc = _cands[0] if _cands else None
    if not acc:
        return {"status": "failed", "summary": "⚠️ Нет активного аккаунта с сессией"}

    claimed = await _w.try_claim_accounts([int(acc["id"])])
    if not claimed:
        return {"status": "requeue", "summary": "⚠️ Аккаунт занят другой операцией"}
    try:
        res = await account_manager.create_shared_folder_link(
            acc["session_str"], cf.clean_title(title), chat_ids, _acc=dict(acc),
            existing_filter_id=_existing_filter_id)
    finally:
        await _w.release_accounts([int(acc["id"])])

    if folder_id:
        try:
            await _db.set_chatlist_folder_result(pool, int(folder_id), owner_id, res)
        except Exception:
            _w.log.warning("chatlist folder: не удалось записать итог folder=%s", folder_id)

    if not res.get("ok"):
        kind = res.get("error_kind")
        if kind == "premium":
            msg = ("⚠️ Для общих папок Telegram требует Premium на аккаунте, "
                   "которым создаётся папка. Включите Premium или выберите другой аккаунт.")
        elif kind == "peer":
            msg = "⚠️ Аккаунт не админ ни в одном из выбранных чатов — папку не собрать."
        elif kind == "flood":
            # Пауза принадлежит аккаунту и переживает эту операцию: без записи
            # следующая взяла бы его первым как свободного.
            await _w._note_flood_penalty(
                pool, int(acc["id"]), res.get("flood_wait") or 0,
                "shared_folder", op_id)
            msg = f"⚠️ Telegram просит подождать: {res.get('error')}"
        elif kind == "auth":
            msg = "⚠️ Сессия аккаунта недействительна — переимпортируйте его."
        else:
            msg = f"⚠️ Не удалось создать папку: {res.get('error')}"
        return {"status": "failed", "summary": msg}

    return {"status": "done", "invite_link": res.get("invite_link"),
            "summary": f"📁 Папка готова — ссылка: {res.get('invite_link')}"}


def _select_reconcile_admin_targets(
    admins: list[dict], promoter_uid, fleet_uids: set
) -> list[int]:
    """Ядро сверки админов: из РЕАЛЬНОГО списка админов канала выбрать tg_user_id
    НАШИХ инвайтеров флота, которых надо снять. Чистая функция — ни сети, ни БД,
    поэтому тестируется изолированно (ошибка здесь = разжалование чужого админа
    или создателя канала, это дороже обычного бага).

    Возвращаем user_id, удовлетворяющий ОДНОВРЕМЕННО ВСЕМ условиям:
      • есть в флоте владельца (fleet_uids — его tg_accounts.tg_user_id);
      • НЕ создатель канала (is_creator) и НЕ сам промоутер (promoter_uid);
      • носит подпись нашего промоута инвайтера: invite_users=True И при этом
        НЕ может менять инфо (change_info) и НЕ может постить (post_messages).
    Последнее отсекает со-админов, которых владелец назначил вручную с полными
    правами, — их не трогаем. Создателя и чужих (не из флота) админов не
    возвращаем никогда."""
    pid = int(promoter_uid) if promoter_uid else 0
    out: list[int] = []
    for ad in admins or []:
        if ad.get("is_creator"):
            continue
        uid = int(ad.get("user_id") or 0)
        if not uid or uid == pid or uid not in fleet_uids:
            continue
        r = ad.get("rights") or {}
        if not r.get("invite_users"):
            continue
        if r.get("change_info") or r.get("post_messages"):
            continue
        out.append(uid)
    return out


# Импорт ядра в конце модуля: op_worker сам импортирует этот модуль в конце своего,
# так что порядок импорта любой.
from services import op_worker as _w  # noqa: E402

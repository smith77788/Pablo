"""Исполнители семейства «контакты и регистрация»: импорт, раздача и синхронизация контактов флота, авторегистрация, SEO-правка (R7).

Перенесено из services/op_worker.py без изменений логики (R7). Общие помощники
ядра берутся как _w.<имя> во время вызова, поэтому подмены в тестах
(monkeypatch op_worker.X) действуют как раньше.
"""
from __future__ import annotations

import asyncio
import asyncpg

from services import outcome_codes as _outcomes


async def _exec_bulk_seo_apply(
    pool: asyncpg.Pool, bot: _w.Bot, op_id: int, owner_id: int, params: dict
) -> dict:
    """Массовое применение AI SEO-предложений по всей сетке каналов.

    Переиспользует ЕДИНУЮ реализацию services.seo_apply.apply_seo_to_channel (та
    же, что инлайн-эндпоинт) — без дублирования. Изоляция сбоев по каналу,
    per-channel лог в operation_log, поддержка отмены.
    """
    from services.seo_apply import apply_seo_to_channel

    channel_ids = [int(x) for x in (params.get("channel_ids") or [])]
    # Jobs created by older clients did not carry fields and could rename a
    # whole network. Only descriptions are safe to mutate in bulk.
    fields = [field for field in (params.get("fields") or ["about"]) if field == "about"]
    if not channel_ids:
        return {"status": "failed", "summary": "⚠️ Нет каналов для применения SEO"}

    total = len(channel_ids)
    await _w._safe_execute(pool,
        "UPDATE operation_queue SET total_items=$1 WHERE id=$2", total, op_id)

    ok_count, fail_count = 0, 0
    for idx, chan_id in enumerate(channel_ids, 1):
        if await _w._is_cancelled(pool, op_id):
            break
        try:
            res = await apply_seo_to_channel(pool, owner_id, chan_id, fields)
        except Exception as exc:
            _w.log.warning("bulk_seo_apply op=%d chan=%s: %s", op_id, chan_id, exc)
            res = {"ok": False, "error": str(exc)[:200]}
        if res.get("ok"):
            ok_count += 1
            applied = ", ".join((res.get("applied") or {}).keys()) or "без изменений"
            await _w._journal_done(
                pool, op_id, idx, f"ch#{chan_id}", ("SEO: " + applied)[:200])
        else:
            fail_count += 1
            await _w._journal_write(pool,
                "INSERT INTO operation_log(op_id, step_num, target, status, message, outcome) "
                "VALUES($1,$2,$3,'error',$4,$5)",
                op_id, idx, f"ch#{chan_id}", (_jm := (res.get("error") or "не удалось")[:200]), _outcomes.classify_message(_jm))
        await _w._safe_execute(pool,
            "UPDATE operation_queue SET done_items=done_items+1 WHERE id=$1", op_id)
        if idx < total:
            await asyncio.sleep(2.0)

    summary = (f"🔍 SEO по сетке: применено {ok_count}/{total}"
               + (f"\n⚠️ Ошибок: {fail_count}" if fail_count else ""))
    return {"status": "done", "ok": ok_count, "failed": fail_count, "summary": summary}


async def _fleet_ids_with_session(pool: asyncpg.Pool, owner_id: int) -> list[int]:
    """id активных аккаунтов владельца, у которых есть сессия.

    Только выборка id: сессий здесь никто не открывает, поэтому захват не нужен.
    Вынесено из `_exec_contacts_import`: тот лишь ставит отдельную операцию
    contacts_push, а аккаунты захватывает уже её исполнитель
    (`_exec_contacts_push` → try_claim_account). Храповики захвата
    (test_executors_claim_sessions, test_one_session_is_never_used_by_two_operations)
    считают «открывает сессию» по упоминанию session_str в теле исполнителя.
    """
    rows = await _w._safe_fetch(pool,
        "SELECT id FROM tg_accounts WHERE owner_id=$1 "
        "AND session_str IS NOT NULL AND session_str <> '' AND is_active "
        "ORDER BY id", owner_id) or []
    return [int(r["id"]) for r in rows]


async def _exec_contacts_import(
    pool: asyncpg.Pool, op_id: int, owner_id: int, params: dict
) -> dict:
    """Импорт базы контактов из файла в хранилище — в ФОНЕ.

    Раньше разбор и запись шли инлайн в HTTP-запросе: большая база (тысячи
    строк) не укладывалась в таймаут шлюза, запрос обрывался, и в хранилище не
    попадало ничего. Теперь веб только сохраняет файл во временный, а разбор и
    запись (с дедупом по телефону) делает воркер без таймаута. По успеху —
    авто-выгрузка в книги всего флота (тот же contacts_push), чтобы владельцу
    хватило одного действия: «загрузить базу» → и хранилище, и книги флота.

    Повтор безопасен: дедуп по телефону сливает, а не задваивает.
    """
    import os as _os
    from services.contacts_hub import file_import as _fi

    path = str(params.get("path") or "")
    filename = str(params.get("filename") or "contacts")
    if not path or not _os.path.exists(path):
        return {"status": "failed",
                "summary": "⚠️ Файл базы не найден (устарел или уже обработан)."}
    try:
        with open(path, "rb") as f:
            data = f.read()
    except Exception as exc:
        return {"status": "failed",
                "summary": f"⚠️ Не удалось прочитать файл базы: {str(exc)[:80]}"}
    finally:
        # Временный файл больше не нужен ни при успехе, ни при сбое чтения.
        try:
            _os.unlink(path)
        except Exception:
            pass
    try:
        # Разбор файла — чистый CPU: xlsx на 50 тыс. строк это ~3 с, и на
        # цикле событий они останавливали бы весь процесс — бот, мини-апп и
        # остальные операции. Поэтому в поток.
        rows = await asyncio.to_thread(_fi.parse_contacts, filename, data)
    except Exception as exc:
        from services.document_reader import Unsupported
        if isinstance(exc, Unsupported):
            return {"status": "failed", "summary": f"⚠️ Файл не прочитан: {exc}."}
        _w.log.exception("contacts_import op=%d parse owner=%s", op_id, owner_id)
        return {"status": "failed",
                "summary": "⚠️ Не удалось разобрать файл. Поддерживаются Excel "
                           "(.xlsx, все листы), CSV, OpenOffice (.ods), vCard, Word, "
                           "PDF, HTML, JSON, SQLite, текст и архив .zip с ними."}
    if not rows:
        return {"status": "done", "ok": 0, "failed": 0,
                "summary": "📥 В файле не нашлось ни телефонов, ни имён — "
                           "в хранилище ничего не добавлено."}
    try:
        summary = await _fi.import_contacts(pool, owner_id, rows, source="импорт")
    except Exception:
        _w.log.exception("contacts_import op=%d import owner=%s", op_id, owner_id)
        return {"status": "failed", "summary": "⚠️ Ошибка записи контактов в хранилище."}
    added = int(summary.get("created", 0)) + int(summary.get("updated", 0))
    tail = ""
    # По успеху — авто-выгрузка в книги всего флота (одно действие владельца).
    if added:
        try:
            _acc_ids = await _w._fleet_ids_with_session(pool, owner_id)
            if _acc_ids:
                from services import operation_bus
                _pid = await operation_bus.submit(
                    pool, owner_id, "contacts_push", {"account_ids": _acc_ids},
                    total_items=len(_acc_ids),
                    label=f"Контакты → книги флота: {len(_acc_ids)} акк.",
                    bypass_plan_check=True)
                tail = (f"\n📲 Запущена выгрузка в книги флота "
                        f"({len(_acc_ids)} акк., операция #{_pid}).")
        except Exception:
            _w.log.warning("contacts_import op=%d: авто-push не поставлен owner=%s",
                        op_id, owner_id, exc_info=True)
            tail = "\n⚠️ Контакты в хранилище, но выгрузку в книги флота запустите кнопкой «📲 В книги флота»."
    return {
        "status": "done",
        "ok": added,
        "failed": int(summary.get("skipped", 0)),
        "summary": (f"📥 База загружена в хранилище: разобрано "
                    f"{summary.get('total', 0)}, новых {summary.get('created', 0)}, "
                    f"обновлено {summary.get('updated', 0)}"
                    + (f", пропущено {summary['skipped']}" if summary.get('skipped') else "")
                    + tail)}


async def _exec_contacts_push(
    pool: asyncpg.Pool, op_id: int, owner_id: int, params: dict
) -> dict:
    """Синхронизация с устройства: хранилище контактов → книга аккаунта.

    Повтор безопасен: аккаунт сначала читает свою книгу и шлёт только
    недостающих (services/contacts_hub/device_sync). После выгрузки книга
    читается обратно в хранилище, чтобы оно знало, у кого какие контакты.
    """
    from database import db as _db
    from services.contacts_hub import device_sync
    from services.contacts_hub.sync_service import sync_account

    acc_ids = [int(i) for i in (params.get("account_ids") or [])]
    contacts = await device_sync.hub_contacts(pool, owner_id)
    if not contacts:
        return {"status": "done", "ok": 0, "failed": 0,
                "summary": "📲 В хранилище нет контактов с номером — выгружать нечего."}
    lines: list[str] = []
    total_sent = total_imp = total_left = 0
    failed = 0
    from services.op_drivers.profile import _journal_account_outcome as _jacc

    for step, acc_id in enumerate(acc_ids, 1):
        # «Остановить» здесь не слышали вовсе: выгрузка идёт по аккаунтам, у
        # каждого push_contacts плюс обратное чтение книги (до 600с), и на
        # флоте это часы. Владелец останавливал операцию, а она продолжала
        # заливать контакты аккаунт за аккаунтом; узнавал он об этом по тому,
        # что книга менялась после стопа.
        if await _w._is_cancelled(pool, op_id):
            summary = (f"⏹ Остановлено: добавлено {total_imp} из {total_sent} "
                       f"отправленных\n" + "\n".join(lines[:20]))
            return {"status": "cancelled", "ok": total_imp, "failed": failed,
                    "summary": summary}
        acc = await _db.get_account_for_telethon(pool, acc_id, owner_id)
        label = (acc or {}).get("phone") or f"#{acc_id}"
        # Журнал по аккаунту: аккаунт — цель и исполнитель выгрузки.
        _jrow = {"id": acc_id, "first_name": (acc or {}).get("first_name"),
                 "phone": (acc or {}).get("phone")}
        if not acc or not acc.get("session_str"):
            failed += 1
            lines.append(f"• {label}: сессия недоступна")
            await _jacc(pool, op_id, step, _jrow, ok=False, message="сессия недоступна")
            continue
        if await _w._infra_mem.is_account_quarantined(pool, acc_id):
            lines.append(f"• {label}: аккаунт в карантине — синхронизация отложена")
            await _jacc(pool, op_id, step, _jrow, ok=False, skipped=True,
                        message="аккаунт в карантине — синхронизация отложена")
            continue
        if not await _w.try_claim_account(acc_id):
            return {"status": "requeue",
                    "summary": "⏳ Аккаунт занят другой операцией — синхронизация позже"}
        try:
            r = await device_sync.push_contacts(acc["session_str"], dict(acc), contacts)
        finally:
            await _w.release_accounts([acc_id])
        if r.get("flood_wait"):
            try:
                from services.flood_engine import record_flood
                await record_flood(pool, acc_id, int(r["flood_wait"]), "contacts", op_id)
            except Exception:
                _w.log_exc_swallow(_w.log, f"contacts_push: пауза не записана acc={acc_id}")
        if r.get("error"):
            failed += 1
            lines.append(f"• {label}: не удалось — {r['error'][:80]}")
            await _jacc(pool, op_id, step, _jrow, ok=False,
                        message=f"не удалось — {r['error'][:200]}")
            continue
        total_sent += r["sent"]
        total_imp += r["imported"]
        total_left += r["left"]
        lines.append(
            f"• {label}: добавлено {r['imported']} (отправлено {r['sent']}, "
            f"уже было {r['already']})"
            + (f", не дошла очередь {r['left']}" if r["left"] else "")
            + (" — Telegram попросил паузу" if r.get("flood_wait") else ""))
        await _jacc(pool, op_id, step, _jrow, ok=True, message=lines[-1].lstrip("• "))
        try:
            await asyncio.wait_for(sync_account(pool, owner_id, acc_id), timeout=600)
        except Exception:
            _w.log_exc_swallow(_w.log, f"contacts_push: обратное чтение книги acc={acc_id}")
    await _w._safe_execute(
        pool, "UPDATE operation_queue SET done_items=total_items WHERE id=$1", op_id)
    summary = (f"📲 Синхронизация контактов с устройства: добавлено {total_imp} "
               f"из {total_sent} отправленных\n" + "\n".join(lines[:20]))
    if total_left:
        summary += (f"\n⏸ Не дошла очередь: {total_left} — доедут при следующей "
                    "синхронизации")
    return {"status": "done" if not failed or failed < len(acc_ids) else "failed",
            "ok": total_imp, "failed": failed, "summary": summary}


def _sync_acc(d: dict) -> dict:
    """Аккаунт из детали синхронизации: имя без «#id»-заглушки."""
    lbl = str(d.get("account") or "")
    return {"id": d.get("account_id"), "first_name": None if lbl.startswith("#") else lbl}


def _sync_message(d: dict) -> str:
    if d.get("ok"):
        return f"контактов собрано: {int(d.get('synced') or 0)}"
    return f"не синхронизирован: {str(d.get('reason') or 'причина неизвестна')[:200]}"


async def _exec_contacts_sync(
    pool: asyncpg.Pool, op_id: int, owner_id: int, params: dict
) -> dict:
    """Фоновая синхронизация контактов флота в единый хаб.

    Инлайн в HTTP-запросе 20+ аккаунтов не укладывались в таймаут шлюза и
    обрывались (клиент отключался → gather отменялся → в БД попадала лишь часть
    или НИЧЕГО). В фоне op_worker таймаута нет: sync_all_accounts проходит весь
    флот с внутренней конкуренцией и пишет контакты по мере обработки. Именно так
    «28 аккаунтов с контактами» перестают показывать пустой хаб.
    """
    from services.contacts_hub.sync_service import sync_all_accounts

    # Ограничение по времени: зависший на сети аккаунт не должен держать
    # единственный слот воркера бесконечно (уже записанные контакты сохранятся —
    # sync_account коммитит по контакту). 20 минут — с запасом на первичный полный
    # сбор большого флота (тысячи диалогов на аккаунт).
    try:
        res = await asyncio.wait_for(sync_all_accounts(pool, owner_id), timeout=1200)
    except asyncio.TimeoutError:
        # 'partial', а не 'done'. Работа была, но не доведена — ровно для этого
        # случая существует отдельный терминальный статус (см. его разбор выше).
        # С 'done' синхронизация стояла в списке операций как успешная, и о
        # срыве владелец узнавал только если открывал текст итога; всё, что
        # считает неудачи по статусу (сводки, здоровье, разбор «что не доехало»),
        # срыва не видело вовсе. Прогресс тоже больше не дописывается до конца:
        # до конца он не дошёл, а N из N — это обещание, которого не было.
        _w.log.warning(
            "contacts_sync op=%d owner=%s: прервана по таймауту (20 мин) — "
            "часть контактов сохранена, операция закрывается как неполная",
            op_id, owner_id)
        _w._reliability_metric("infragram_op_timeouts_total", op_type="contacts_sync")
        return {"status": "partial", "ok": 0, "failed": 0,
                "summary": "⏳ Синхронизация прервана по таймауту (20 мин) — часть "
                           "контактов сохранена. Запустите ещё раз, чтобы дособрать."}
    # Журнал целей: строка на аккаунт — кто сколько контактов отдал и почему нет.
    # Пачкой и после сбора: работа уже сделана, здесь только её запись.
    _details = list(res.get("details") or [])
    if _details:
        await _w._journal_writemany(
            pool,
            "INSERT INTO operation_log(op_id, step_num, target, status, message, acc_id, outcome) "
            "VALUES($1,$2,$3,$4,$5,$6,$7)",
            [_w.account_outcome_row(op_id, _step, _sync_acc(d), bool(d.get("ok")),
                                    _sync_message(d))
             for _step, d in enumerate(_details, 1)],
            log_ctx=f"[contacts_sync op={op_id}]", where="contacts_sync")
    synced = int(res.get("total_synced", 0) or 0)
    created = int(res.get("total_created", 0) or 0)
    found = int(res.get("accounts_found", 0) or 0)
    errs = res.get("errors") or []
    await _w._safe_execute(
        pool, "UPDATE operation_queue SET total_items=$1, done_items=$1 WHERE id=$2",
        max(found, 1), op_id)
    if synced:
        summary = (f"✅ Синхронизировано контактов: {synced} (новых {created}) "
                   f"с {found} аккаунтов")
    else:
        # Честная причина из sync_all_accounts (различает системный сбой транспорта
        # и изолированные проблемы), а не гадание «устаревшие сессии».
        summary = "⚠️ " + (res.get("message") or f"Контакты не получены с {found} аккаунтов")
    return {"status": "done", "ok": synced, "failed": len(errs), "summary": summary}


async def _exec_auto_register(
    pool: asyncpg.Pool, bot: _w.Bot, op_id: int, owner_id: int, params: dict
) -> dict:
    """Батч-регистрация Telegram-аккаунтов через SMS-сервис (5sim/sms-activate).
    params: {count:int, country:str}. Ключи SMS-сервиса берутся из platform_settings."""
    from bot.handlers.auto_registrar import _get_sms_client, _do_batch_register

    try:
        cnt = max(1, min(50, int(params.get("count") or 1)))
    except (TypeError, ValueError):
        cnt = 1
    country = str(params.get("country") or "RU")

    sms_client, service = await _get_sms_client(pool)
    if not sms_client:
        return {"status": "failed",
                "summary": f"⚠️ Не задан API-ключ SMS-сервиса ({service}). "
                           "Админ платформы задаёт ключ в настройках бота."}

    await pool.execute("UPDATE operation_queue SET total_items=$1 WHERE id=$2", cnt, op_id)

    async def _progress(i, ok, failed):
        try:
            await pool.execute(
                "UPDATE operation_queue SET done_items=$1 WHERE id=$2", ok + failed, op_id)
        except Exception as e:
            _w.log.warning("auto_register progress update failed for op %d: %s", op_id, e)
        return not await _w._is_cancelled(pool, op_id)

    try:
        res = await _do_batch_register(pool, owner_id, country, cnt, sms_client, None,
                                       progress_cb=_progress)
    except Exception as exc:
        _w.log.exception("auto_register op=%d owner=%d", op_id, owner_id)
        return {"status": "failed", "summary": f"⚠️ Ошибка авторегистрации: {str(exc)[:120]}"}

    ok_n = len(res.get("ok", []))
    fail_n = len(res.get("failed", []))
    stopped = str(res.get("stopped") or "")
    await pool.execute("UPDATE operation_queue SET done_items=$1 WHERE id=$2", ok_n + fail_n, op_id)
    if stopped.startswith("⏹"):
        status = "cancelled"
    else:
        status = "done" if ok_n else "failed"
    # Первая причина пропуска — в итог: «0/10» без причины не говорит владельцу,
    # что делать (пополнить сервис номеров, сменить страну, ждать).
    first_fail = (res.get("failed") or [""])[0]
    return {
        "status": status,
        "ok": ok_n,
        "failed": fail_n,
        "summary": (f"📱 Авторег {country}: ✅ {ok_n}/{cnt}" + (f" ⚠️ {fail_n}" if fail_n else "")
                    + (f"\n{stopped}" if stopped
                       else (f"\nПервая причина: {first_fail}" if fail_n and first_fail else ""))),
        # Связка модулей: новые аккаунты сразу в прогрев/проверку (services/op_chain).
        "handoff": {"account_ids": list(res.get("account_ids") or [])},
    }


# Импорт ядра в конце модуля: op_worker сам импортирует этот модуль в конце своего,
# так что порядок импорта любой.
from services import op_worker as _w  # noqa: E402

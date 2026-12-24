"""Исполнители семейства «чистка аккаунта»: выход из чатов, прочтение диалогов, удаление личных диалогов и контактов, с общими настройками и пробным прогоном.

Перенесено из services/op_worker.py без изменений логики (R7). Общие помощники
ядра берутся как _w.<имя> во время вызова, поэтому подмены в тестах
(monkeypatch op_worker.X) действуют как раньше.
"""
from __future__ import annotations

import asyncio
import asyncpg


def _cleaner_opts(params: dict) -> dict:
    """Настройки очистки из params операции, с безопасными значениями.

    Старые операции и массовое «выйти из всех» из списка аккаунтов приходят
    только с account_id — для них действуют умолчания: свои каналы и чаты,
    где аккаунт админ, НЕ трогаются.
    """
    from services import account_cleaner as _ac

    kinds = str(params.get("kinds") or "all")
    try:
        inactive = max(0, min(3650, int(params.get("inactive_days") or 0)))
    except (TypeError, ValueError):
        inactive = 0
    mode = str(params.get("contacts_mode") or "all")
    return {
        "kinds": kinds if kinds in _ac.CLEANER_KINDS else "all",
        "keep_own": params.get("keep_own", True) is not False,
        "whitelist": _ac.parse_whitelist(params.get("whitelist") or []),
        "inactive_days": inactive,
        "keep_bots": bool(params.get("keep_bots")),
        "contacts_mode": mode if mode in _ac.CONTACT_MODES else "all",
        "dry_run": bool(params.get("dry_run")),
    }


def _cleaner_dry_summary(head: str, picked: list, note: str) -> str:
    names = [str(getattr(d, "name", "") or getattr(d, "first_name", "") or "")
             for d in picked[:10]]
    names = [n for n in names if n]
    out = f"🧪 Пробный прогон, ничего не удалено. {head}: {len(picked)}"
    if note:
        out += f"\n{note}"
    if names:
        out += "\nНапример: " + ", ".join(names) + (" и др." if len(picked) > 10 else "")
    return out


def _dialog_target(d) -> str:
    """Как чат или собеседник называется в журнале операции. ЧИСТАЯ.

    @username, если он есть, иначе имя с id: одна цель — одна строка журнала,
    и имя без id у двух одноимённых чатов слилось бы в одну цель.
    """
    ent = getattr(d, "entity", d)
    uname = str(getattr(ent, "username", "") or "").strip().lstrip("@")
    if uname:
        return "@" + uname
    did = getattr(d, "id", None) or getattr(ent, "id", None)
    name = " ".join(str(
        getattr(d, "name", "") or getattr(ent, "title", "")
        or " ".join(x for x in (getattr(ent, "first_name", None),
                                getattr(ent, "last_name", None)) if x)
        or "").split())[:60]
    if name and did is not None:
        return f"{name} · {did}"
    return name or (str(did) if did is not None else "без имени")


def _cleanup_error_row(op_id: int, step: int, target: str, acc_id: int,
                       what: str, exc: BaseException) -> tuple:
    """Строка журнала об упавшей цели чистки: аккаунт и код итога. ЧИСТАЯ."""
    from services import outcome_codes as _oc

    err = " ".join(str(exc).split())[:150] or type(exc).__name__
    return (int(op_id), int(step), str(target), f"{what}: {err}",
            int(acc_id), _oc.classify_exception(exc))


async def _journal_cleanup_error(pool, op_id: int, step: int, target: str,
                                 acc_id: int, what: str, exc: BaseException) -> None:
    """Упавшую цель — в журнал с аккаунтом; громко, как остальные отметки."""
    await _w._journal_write(
        pool,
        "INSERT INTO operation_log(op_id, step_num, target, status, message, acc_id, outcome) "
        "VALUES($1,$2,$3,'error',$4,$5,$6)",
        *_cleanup_error_row(op_id, step, target, acc_id, what, exc),
        log_ctx=f"[cleanup op={op_id}]", where="account_cleanup")


async def _own_channel_ids(pool: asyncpg.Pool, owner_id: int, account_id: int) -> list:
    """Каналы и группы, которые этот аккаунт ведёт в системе (каталог)."""
    try:
        rows = await pool.fetch(
            "SELECT channel_id FROM managed_channels WHERE owner_id=$1 AND acc_id=$2",
            owner_id, account_id)
    except Exception as exc:
        # Отказ чтения — не «своих нет»: без каталога остаются признаки
        # создателя и админа на самой сущности, они защищают своё и так.
        _w.log_exc_swallow(_w.log, f"cleaner: managed_channels read failed acc {account_id}: {exc}")
        return []
    return [r["channel_id"] for r in rows]


async def _exec_leave_all_chats(
    pool: asyncpg.Pool, bot: _w.Bot, op_id: int, owner_id: int, params: dict
) -> dict:
    """Выход из групп и каналов аккаунта с отбором.

    params: {account_id, kinds?, keep_own?, whitelist?, inactive_days?, dry_run?}
    Отбор — `account_cleaner.pick_chats_to_leave`, один с ботом.
    """
    from services import account_manager
    from services import account_cleaner as _ac

    opts = _w._cleaner_opts(params)
    acc, err = await _w._claim_single_account(pool, owner_id, params, op_class="leave")
    if err:
        return err
    account_id = int(acc["id"])

    client = account_manager._make_client(acc["session_str"], dict(acc))
    left = 0
    failed = 0
    note = ""
    try:
        await asyncio.wait_for(client.connect(), timeout=15)
        # wait_for: мёртвый прокси/half-open сокет иначе подвешивает операцию навсегда.
        dialogs = await asyncio.wait_for(client.get_dialogs(limit=500), timeout=90)
        own_ids = await _w._own_channel_ids(pool, owner_id, account_id) if opts["keep_own"] else []
        chats, skipped = _ac.pick_chats_to_leave(
            dialogs, kinds=opts["kinds"], keep_own=opts["keep_own"], own_ids=own_ids,
            whitelist=opts["whitelist"], inactive_days=opts["inactive_days"])
        note = _ac.skipped_note(skipped)
        if opts["dry_run"]:
            return {"status": "done", "ok": 1, "would_leave": len(chats), "skipped": skipped,
                    "summary": _w._cleaner_dry_summary("Вышел бы из чатов", chats, note)}
        total = len(chats)
        await pool.execute("UPDATE operation_queue SET total_items=$1 WHERE id=$2", total, op_id)
        # Журнал по каждому чату с аккаунтом: без него карточка операции
        # показывала «по журналу 0» и пустые «Цели» и «Исполнители».
        for step, d in enumerate(chats, 1):
            if await _w._is_cancelled(pool, op_id):
                break
            target = _dialog_target(d)
            try:
                await asyncio.wait_for(client.delete_dialog(d.entity), timeout=30)
                left += 1
                await _w._journal_done(pool, op_id, step, target, "вышел", acc_id=account_id)
            except Exception as exc:
                _w.log.debug("leave_all_chats: skip %s: %s", getattr(d.entity, "id", "?"), exc)
                failed += 1
                await _journal_cleanup_error(pool, op_id, step, target, account_id,
                                             "не вышел", exc)
            await pool.execute("UPDATE operation_queue SET done_items=done_items+1 WHERE id=$1", op_id)
            await _w.cancellable_pause(pool, op_id, 1.5, "leave_all_chats")
    finally:
        try:
            await client.disconnect()
        except Exception as e:
            _w.log_exc_swallow(_w.log, f"leave_all_chats: client disconnect failed for acc {account_id}: {e}")
        await _w.release_accounts([account_id])

    return {
        # `ok` обязателен: итог операции считается по СЧЁТЧИКАМ
        # (op_status.classify_final), а не по слову исполнителя.
        "status": "done",
        "ok": left,
        "left": left,
        "failed": failed,
        "summary": f"🚪 Выход из чатов: ✅ {left} успешно" + (f" ❌ {failed}" if failed else "")
                   + (f"\n{note}" if note else ""),
    }


async def _exec_read_all_dialogs(
    pool: asyncpg.Pool, bot: _w.Bot, op_id: int, owner_id: int, params: dict
) -> dict:
    """Пометить все диалоги аккаунта прочитанными (send_read_acknowledge).
    Естественное «дочитывание» непрочитанного — снижает риск-сигналы у аккаунта.
    params: {account_id: int}
    """
    from services import account_manager

    acc, err = await _w._claim_single_account(pool, owner_id, params, op_class="read")
    if err:
        return err
    account_id = int(acc["id"])

    client = account_manager._make_client(acc["session_str"], dict(acc))
    read = 0
    failed = 0
    try:
        await asyncio.wait_for(client.connect(), timeout=15)
        # wait_for: мёртвый прокси/half-open сокет иначе подвешивает операцию навсегда.
        dialogs = await asyncio.wait_for(client.get_dialogs(limit=300), timeout=60)
        # Только непрочитанные — не трогаем то, что уже прочитано.
        unread = [d for d in dialogs if getattr(d, "unread_count", 0)]
        total = len(unread)
        await pool.execute("UPDATE operation_queue SET total_items=$1 WHERE id=$2", total, op_id)
        for step, d in enumerate(unread, 1):
            if await _w._is_cancelled(pool, op_id):
                break
            target = _dialog_target(d)
            try:
                await asyncio.wait_for(client.send_read_acknowledge(d.entity), timeout=30)
                read += 1
                await _w._journal_done(pool, op_id, step, target, "прочитан", acc_id=account_id)
            except Exception as exc:
                _w.log.debug("read_all_dialogs: skip %s: %s", getattr(d, "id", "?"), exc)
                failed += 1
                await _journal_cleanup_error(pool, op_id, step, target, account_id,
                                             "не прочитан", exc)
            await pool.execute("UPDATE operation_queue SET done_items=done_items+1 WHERE id=$1", op_id)
            await asyncio.sleep(0.8)
    finally:
        try:
            await client.disconnect()
        except Exception as e:
            _w.log_exc_swallow(_w.log, f"read_all_dialogs: client disconnect failed for acc {account_id}: {e}")
        await _w.release_accounts([account_id])

    return {
        # `ok` обязателен: итог операции считается по СЧЁТЧИКАМ
        # (op_status.classify_final), а не по слову исполнителя. Без него
        # прогон, где часть целей взята, а часть нет, приходил как
        # ok=0 / failed>0 и закрывался ПОЛНЫМ провалом, да ещё и шёл в
        # предохранитель как сбой.
        "status": "done",
        "ok": read,
        "read": read,
        "failed": failed,
        "summary": f"📖 Прочитано диалогов: ✅ {read}" + (f" ❌ {failed}" if failed else ""),
    }


async def _exec_delete_private_dialogs(
    pool: asyncpg.Pool, bot: _w.Bot, op_id: int, owner_id: int, params: dict
) -> dict:
    """Удалить личные диалоги аккаунта — очистка списка ЛС.
    Комплемент к leave_all_chats (тот уходит из групп/каналов). «Избранное» и
    служебный чат Telegram с кодами входа не трогаются никогда.
    params: {account_id, inactive_days?, keep_bots?, dry_run?}
    """
    from services import account_manager
    from services import account_cleaner as _ac

    opts = _w._cleaner_opts(params)
    acc, err = await _w._claim_single_account(pool, owner_id, params, op_class="cleanup")
    if err:
        return err
    account_id = int(acc["id"])

    client = account_manager._make_client(acc["session_str"], dict(acc))
    deleted = 0
    failed = 0
    note = ""
    try:
        await asyncio.wait_for(client.connect(), timeout=15)
        dialogs = await asyncio.wait_for(client.get_dialogs(limit=500), timeout=90)
        private, skipped = _ac.pick_private_dialogs(
            dialogs, inactive_days=opts["inactive_days"], keep_bots=opts["keep_bots"])
        note = _ac.skipped_note(skipped)
        if opts["dry_run"]:
            return {"status": "done", "ok": 1, "would_delete": len(private), "skipped": skipped,
                    "summary": _w._cleaner_dry_summary("Удалил бы личных диалогов", private, note)}
        total = len(private)
        await pool.execute("UPDATE operation_queue SET total_items=$1 WHERE id=$2", total, op_id)
        for step, d in enumerate(private, 1):
            if await _w._is_cancelled(pool, op_id):
                break
            target = _dialog_target(d)
            try:
                await asyncio.wait_for(client.delete_dialog(d.entity), timeout=30)
                deleted += 1
                await _w._journal_done(pool, op_id, step, target, "удалён", acc_id=account_id)
            except Exception as exc:
                _w.log.debug("delete_private_dialogs: skip %s: %s", getattr(d, "id", "?"), exc)
                failed += 1
                await _journal_cleanup_error(pool, op_id, step, target, account_id,
                                             "не удалён", exc)
            await pool.execute("UPDATE operation_queue SET done_items=done_items+1 WHERE id=$1", op_id)
            await _w.cancellable_pause(pool, op_id, 1.0, "delete_private_dialogs")
    finally:
        try:
            await client.disconnect()
        except Exception as e:
            _w.log_exc_swallow(_w.log, f"delete_private_dialogs: client disconnect failed for acc {account_id}: {e}")
        await _w.release_accounts([account_id])

    return {
        # `ok` обязателен: итог операции считается по СЧЁТЧИКАМ
        # (op_status.classify_final), а не по слову исполнителя.
        "status": "done",
        "ok": deleted,
        "deleted": deleted,
        "failed": failed,
        "summary": f"🗑 Удалено личных диалогов: ✅ {deleted}" + (f" ❌ {failed}" if failed else "")
                   + (f"\n{note}" if note else ""),
    }


async def _exec_delete_contacts(
    pool: asyncpg.Pool, bot: _w.Bot, op_id: int, owner_id: int, params: dict
) -> dict:
    """Удаление контактов аккаунта: всех или только невзаимных.
    params: {account_id, contacts_mode?: all|non_mutual, dry_run?}
    """
    from services import account_manager
    from telethon.tl.functions.contacts import GetContactsRequest, DeleteContactsRequest
    from services import account_cleaner as _ac

    opts = _w._cleaner_opts(params)

    acc, err = await _w._claim_single_account(pool, owner_id, params, op_class="cleanup")
    if err:
        return err
    account_id = int(acc["id"])

    client = account_manager._make_client(acc["session_str"], dict(acc))
    deleted = 0
    total = 0
    try:
        await asyncio.wait_for(client.connect(), timeout=15)
        contacts = await asyncio.wait_for(client(GetContactsRequest(hash=0)), timeout=30)
        all_users = list(getattr(contacts, "users", []) or [])
        users = _ac.pick_contacts(all_users, opts["contacts_mode"])
        total = len(users)
        if opts["dry_run"]:
            kept = len(all_users) - total
            return {"status": "done", "ok": 1, "would_delete": total,
                    "summary": _w._cleaner_dry_summary(
                        "Удалил бы контактов", users,
                        f"оставлено взаимных {kept}" if kept else "")}
        await pool.execute("UPDATE operation_queue SET total_items=$1 WHERE id=$2", total, op_id)
        if users:
            try:
                await asyncio.wait_for(client(DeleteContactsRequest(id=users)), timeout=60)
                deleted = total
                # Одна пачка — одна запись журнала на всех удалённых, с аккаунтом.
                from services import outcome_codes as _oc
                await _w._journal_writemany(
                    pool,
                    "INSERT INTO operation_log(op_id, step_num, target, status, message, acc_id, outcome) "
                    "VALUES($1,$2,$3,'ok','удалён из контактов',$4,$5)",
                    [(int(op_id), i, _dialog_target(u), account_id, _oc.OK)
                     for i, u in enumerate(users, 1)],
                    log_ctx=f"[delete_contacts op={op_id}]", where="account_cleanup")
            except Exception as exc:
                _w.log.warning("delete_contacts bulk failed: %s — trying one by one", exc)
                for step, u in enumerate(users, 1):
                    if await _w._is_cancelled(pool, op_id):
                        break
                    target = _dialog_target(u)
                    try:
                        await asyncio.wait_for(client(DeleteContactsRequest(id=[u])), timeout=_w._OP_REQUEST_TIMEOUT)
                        deleted += 1
                        await _w._journal_done(pool, op_id, step, target,
                                               "удалён из контактов", acc_id=account_id)
                    except Exception as e:
                        _w.log_exc_swallow(_w.log, f"delete_contacts: single contact delete failed for user {getattr(u, 'id', '?')}: {e}")
                        await _journal_cleanup_error(pool, op_id, step, target, account_id,
                                                     "не удалён из контактов", e)
                    await pool.execute("UPDATE operation_queue SET done_items=done_items+1 WHERE id=$1", op_id)
                    await _w.cancellable_pause(pool, op_id, 0.5, "delete_contacts")
        await pool.execute("UPDATE operation_queue SET done_items=$1 WHERE id=$2", deleted, op_id)
    finally:
        try:
            await client.disconnect()
        except Exception as e:
            _w.log_exc_swallow(_w.log, f"delete_contacts: client disconnect failed for acc {account_id}: {e}")
        await _w.release_accounts([account_id])

    return {
        # `ok`/`failed` — счётчики, по которым итог судит
        # op_status.classify_final; без них он судил только по слову «done».
        "status": "done",
        "ok": deleted,
        "deleted": deleted,
        "failed": max(0, total - deleted),
        "summary": f"🗑 Удаление контактов: ✅ {deleted} из {total} удалено",
    }


# Импорт ядра в конце модуля: op_worker сам импортирует этот модуль в конце своего,
# так что порядок импорта любой.
from services import op_worker as _w  # noqa: E402

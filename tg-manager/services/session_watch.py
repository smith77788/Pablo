"""Дозор чужих сеансов: кто ещё вошёл в аккаунт флота.

Аккаунт теряется не только баном. Продавец купленного аккаунта оставляет себе
сеанс и через сутки выкидывает наш; угонщик, получивший код, входит рядом;
старый вход из прошлой панели живёт месяцами. Всё это видно в
account.getAuthorizations задолго до того, как наша сессия умрёт, — а когда
она умерла, вернуть аккаунт уже нечем.

Фоновая проверка сессий (`account_manager._check_all_sessions`, раз в 6 часов
по всему флоту) снимает список чужих авторизаций тем же соединением и отдаёт
его сюда. Здесь:

* счётчик и отпечатки чужих сеансов ложатся в аккаунт (v340) — их видят
  карточка и дашборд;
* о НОВОМ сеансе владелец узнаёт сразу; подробности открываются в защищённой
  карточке сеансов нужного аккаунта. Уже показанные сеансы тревогу не
  повторяют — иначе владелец через сутки перестанет её читать.

Закрыть чужие сеансы — существующая операция оформления «Закрыть чужие
сеансы» (`profile_setter_engine.close_other_sessions`); после неё счётчик
обнуляется.

Ограничение платформы: Telegram не даёт закрывать чужие сеансы из сеанса
моложе 24 часов (FRESH_RESET_AUTHORISATION_FORBIDDEN). Свежекупленный
аккаунт сутки уязвим, и обойти это нельзя ничем — только знать и успеть
закрыть, как только сутки прошли.
"""
from __future__ import annotations

import asyncio
import html
import logging
import secrets
import time
from datetime import datetime, timezone

log = logging.getLogger(__name__)

_MAX_LISTED = 3


def new_sessions(foreign: list[dict], known_hashes) -> list[dict]:
    """Сеансы, которых не было в прошлый раз."""
    known = {int(h) for h in (known_hashes or []) if h is not None}
    return [f for f in foreign if int(f.get("hash") or 0) not in known]


def trusted_hashes(acc: dict) -> set[int]:
    """Отпечатки сеансов, помеченных владельцем «это я» (v371)."""
    return {int(h) for h in (acc.get("trusted_session_hashes") or ()) if h is not None}


def drop_trusted(foreign: list[dict] | None, acc: dict) -> list[dict]:
    """Убрать из списка чужих сеансов доверенные — их владелец считает своими.

    Один аккаунт, открытый на телефоне владельца и на втором устройстве, иначе
    висел бы вечной тревогой «чужой сеанс», а автозащита закрыла бы собственный
    вход владельца.
    """
    if not foreign:
        return []
    trust = trusted_hashes(acc)
    if not trust:
        return list(foreign)
    return [f for f in foreign if int(f.get("hash") or 0) not in trust]


def _when(ts: int, zone=None) -> str:
    """Час входа в поясе владельца; без пояса — UTC с пометкой (owner_time)."""
    if not ts:
        return "дата неизвестна"
    try:
        at = datetime.fromtimestamp(int(ts), tz=timezone.utc)
        if zone is None:
            return at.strftime("%d.%m.%Y %H:%M UTC")
        from services import owner_time as _ot
        return _ot.fmt_local(at, zone) + " " + _ot.zone_hint(zone)
    except (TypeError, ValueError, OverflowError, OSError):
        return "дата неизвестна"


def describe_session(s: dict, zone=None) -> str:
    """Одна строка о сеансе — для человека, без внутренних полей."""
    what = " · ".join(x for x in (s.get("device"), s.get("app")) if x) or "неизвестное устройство"
    where = " · ".join(x for x in (s.get("country"), s.get("ip")) if x)
    out = what + (f" ({where})" if where else "")
    return f"{out}, вход {_when(int(s.get('created') or 0), zone)}"


def build_alert(account_id: int, new_count: int, total: int) -> str:
    """Alert preview contains no device details, location or account profile."""
    return "\n".join([
        "🚨 <b>В аккаунт вошли с другого устройства</b>",
        "",
        f"Аккаунт: <b>#{account_id}</b>",
        f"Новых чужих сеансов: <b>{new_count}</b> (всего чужих: {total})",
        "",
        "Проверьте список сеансов аккаунта в Infragram. "
        "Если кнопка недоступна, найдите аккаунт по его номеру в разделе «Аккаунты».",
    ])


def _account_sessions_button(account_id: int):
    """Private bot Web App navigation only; never an action on a session."""
    from urllib.parse import urlsplit, urlunsplit

    try:
        from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup, WebAppInfo
        from bot.handlers.botmother_menu import _valid_mini_app_url
        from config import MINI_APP_URL

        url = urlsplit(_valid_mini_app_url(MINI_APP_URL))
        if (url.scheme != "https" or not url.hostname or url.username is not None
                or url.password is not None or url.query):
            return None
        target = urlunsplit(url._replace(fragment=f"account_sessions:{account_id}"))
        return InlineKeyboardMarkup(inline_keyboard=[[
            InlineKeyboardButton(text="Проверить сеансы", web_app=WebAppInfo(url=target)),
        ]])
    except Exception:
        return None


async def record(pool, acc: dict, foreign: list[dict] | None, bot=None, *,
                 unsettled=None, twofa_on: bool | None = None,
                 own_created: int = 0) -> dict:
    """Записать чужие сеансы аккаунта и предупредить о новых. Не бросает.

    foreign=None — список узнать не удалось: ничего не трогаем (иначе сбой
    запроса обнулил бы счётчик и стёр отпечатки, и следующий же реальный
    сеанс снова считался бы «новым»).

    unsettled — отпечатки сеансов, которые автозащита закроет, но пока не
    может (наш сеанс моложе суток). Они не запоминаются как «уже показанные»:
    иначе на следующем проходе они перестали бы быть новыми, и автозащита их
    уже не тронула бы.

    twofa_on / own_created — факты того же соединения (есть ли пароль 2FA,
    когда создан наш сеанс); None/0 — не знаем, прежнее значение не трогаем.
    """
    if foreign is None:
        return {"skipped": True}
    acc_id, owner = acc.get("id"), acc.get("owner_id")
    if (type(acc_id) is not int or not 0 < acc_id < 2**53
            or type(owner) is not int or not 0 < owner < 2**52):
        return {"skipped": True}
    # Доверенные («это я») — не чужие: ни в счётчик, ни в тревогу, ни в
    # автозащиту. Снимаем их до всего остального.
    foreign = drop_trusted(foreign, acc)
    new = new_sessions(foreign, acc.get("foreign_session_hashes"))
    _hold = {int(h) for h in (unsettled or ())}
    hashes = sorted({int(f["hash"]) for f in foreign
                     if f.get("hash") and int(f["hash"]) not in _hold})
    own_at = None
    if own_created:
        try:
            own_at = datetime.fromtimestamp(int(own_created), tz=timezone.utc)
        except (TypeError, ValueError, OverflowError, OSError):
            own_at = None
    try:
        updated = await pool.execute(
            "UPDATE tg_accounts SET foreign_sessions=$1, foreign_session_hashes=$2, "
            "sessions_checked_at=now(), twofa_on=COALESCE($4, twofa_on), "
            "own_session_at=COALESCE($5, own_session_at) WHERE id=$3 AND owner_id=$6",
            len(foreign), hashes, acc_id, twofa_on, own_at, owner)
    except Exception as exc:
        # Без записи отпечатков тревога повторилась бы на каждом проходе —
        # не шлём её, пока запись не пройдёт.
        log.warning("session_watch: запись acc=%d не прошла: %s", acc_id, exc)
        return {"foreign": len(foreign), "new": len(new), "written": False}
    if updated != "UPDATE 1":
        return {"foreign": len(foreign), "new": len(new), "written": False}
    if new and bot is not None:
        try:
            from database import db
            sig = hash(tuple(sorted(int(s["hash"]) for s in new))) & 0xFFFFFFFF
            key = f"foreign_sess:{acc_id}:{sig:x}"
            if await db.notify_dedup_ok(pool, owner, key, 7 * 86400):
                delivered = await db.notify_if_enabled(
                    pool, bot, owner, "restriction",
                    build_alert(acc_id, len(new), len(foreign)),
                    reply_markup=_account_sessions_button(acc_id), dedup_key=key,
                    link={"fn": "openAccountSessions", "arg": acc_id})
                if delivered is False:
                    await db.notify_dedup_forget(pool, owner, key)
        except Exception as exc:
            log.warning("session_watch: не удалось отправить тревогу (%s)", type(exc).__name__)
    return {"foreign": len(foreign), "new": len(new), "written": True}


# ── Автозащита ───────────────────────────────────────────────────────────────
#
# Дозор выше только предупреждает, а угонщику, получившему код, хватает минут:
# он входит, ставит свой пароль и закрывает наш сеанс, пока владелец читает
# сообщение. Автозащита (включает владелец: «Щит → Автозащита») делает то же,
# что владелец сделал бы руками, — на том же соединении, что и обход флота:
#
# * закрывает НОВЫЕ чужие сеансы по одному (account.resetAuthorization), а не
#   все сразу: сеансы, которые владелец уже видел и оставил, — его решение;
# * ставит аккаунту без пароля 2FA свой случайный пароль; пароль сначала
#   ложится в базу (`db.remember_account_twofa`) и только потом ставится —
#   пароль, который никто не знает, хуже, чем никакого.
#
# Telegram разрешает и то и другое только из сеанса старше суток
# (FRESH_RESET_AUTHORISATION_FORBIDDEN). Пароль на свежем сеансе формально
# поставить можно, но смена пароля сразу после входа — признак угона для
# самой Telegram, поэтому тот же порог держим и для него.

_FRESH_S = 24 * 3600 + 15 * 60          # сутки и запас на расхождение часов
_TWOFA_PER_OWNER_SWEEP = 10             # паролей за проход на владельца
_GUARD_TIMEOUT = 20.0


def session_old_enough(own_created: int, now: float | None = None) -> bool:
    """Старше ли наш сеанс суток (по данным Telegram). 0 — не знаем: нет."""
    if not own_created:
        return False
    return (now if now is not None else time.time()) - int(own_created) >= _FRESH_S


async def _close_one(client, h: int) -> None:
    from telethon.tl.functions.account import ResetAuthorizationRequest
    await asyncio.wait_for(client(ResetAuthorizationRequest(hash=int(h))),
                           timeout=_GUARD_TIMEOUT)


async def _set_twofa(pool, client, owner: int, acc_id: int) -> str | None:
    """Поставить свой пароль 2FA. → None, если встал, иначе причина по-русски."""
    from database import db
    prev = None
    try:
        prev = await pool.fetchval(
            "SELECT twofa_enc FROM tg_accounts WHERE id=$1 AND owner_id=$2", acc_id, owner)
    except Exception as exc:
        log.warning("session_watch.guard: прежний пароль acc=%d не прочитан: %s", acc_id, exc)
        return "не удалось прочитать прежнюю запись пароля"
    pw = secrets.token_urlsafe(12)
    if not await db.remember_account_twofa(pool, owner, acc_id, pw):
        return "пароль не сохранился — ставить не стали"
    try:
        await asyncio.wait_for(client.edit_2fa(new_password=pw), timeout=_GUARD_TIMEOUT)
        return None
    except Exception as exc:
        # Ответ мог потеряться ПОСЛЕ того, как пароль встал: тогда запись
        # обязана остаться, иначе аккаунт с паролем, которого никто не знает.
        from services import account_manager as _am
        if await _am.twofa_enabled(client) is True:
            return None
        try:
            await pool.execute(
                "UPDATE tg_accounts SET twofa_enc=$1 WHERE id=$2 AND owner_id=$3",
                prev, acc_id, owner)
        except Exception as exc2:
            log.warning("session_watch.guard: откат записи пароля acc=%d: %s", acc_id, exc2)
        log.warning("session_watch.guard: 2FA acc=%d не встал: %s", acc_id, exc)
        return "Telegram не принял пароль"


async def guard(pool, client, acc: dict, profile: dict, cfg, budget: dict) -> dict:
    """Автозащита одного аккаунта на открытом соединении. Не бросает.

    Меняет profile: закрытые сеансы убираются из `authorizations`, после
    поставленного пароля `twofa_on` = True. Возвращает, что сделано:
    {"closed": [...], "unsettled": {hash, ...}, "twofa": "set"|"<причина>"|None}.
    budget — общий на проход обхода: {owner_id: паролей уже поставлено}.
    """
    out: dict = {"closed": [], "unsettled": set(), "twofa": None, "reserve": None}
    try:
        acc_id, owner = int(acc["id"]), int(acc["owner_id"])
    except (KeyError, TypeError, ValueError):
        return out
    if cfg is None or acc_id in {int(x) for x in (getattr(cfg, "exempt_account_ids", None) or [])}:
        return out
    old_enough = session_old_enough(int(profile.get("own_session_created") or 0))
    # Доверенные сеансы владельца автозащита не трогает — иначе закрыла бы его
    # собственный вход на втором устройстве.
    foreign = drop_trusted(profile.get("authorizations"), acc)
    if getattr(cfg, "guard_sessions", False) and foreign:
        new = new_sessions(foreign, acc.get("foreign_session_hashes"))
        if new and not old_enough:
            out["unsettled"] = {int(s["hash"]) for s in new}
        for s in (new if old_enough else []):
            try:
                await _close_one(client, int(s["hash"]))
                out["closed"].append(s)
            except Exception as exc:
                log.warning("session_watch.guard: сеанс acc=%d не закрылся: %s", acc_id, exc)
        if out["closed"]:
            gone = {int(s["hash"]) for s in out["closed"]}
            profile["authorizations"] = [f for f in foreign if int(f["hash"]) not in gone]
    if (getattr(cfg, "guard_twofa", False) and profile.get("twofa_on") is False
            and old_enough and budget.get(owner, 0) < _TWOFA_PER_OWNER_SWEEP):
        budget[owner] = budget.get(owner, 0) + 1
        try:
            why = await _set_twofa(pool, client, owner, acc_id)
        except Exception as exc:
            log.warning("session_watch.guard: 2FA acc=%d: %s", acc_id, exc)
            why = "сбой при установке пароля"
        out["twofa"] = "set" if why is None else why
        if why is None:
            profile["twofa_on"] = True
    # Запасной ключ — после пароля: только что поставленный пароль уже в базе,
    # и новый сеанс войдёт с ним.
    if (getattr(cfg, "guard_reserve", False) and not acc.get("has_reserve") and old_enough
            and budget.get(("reserve", owner), 0) < _RESERVE_PER_OWNER_SWEEP):
        budget[("reserve", owner)] = budget.get(("reserve", owner), 0) + 1
        try:
            out["reserve"] = await _make_reserve(pool, client, acc, profile, owner, acc_id)
        except Exception as exc:
            log.warning("session_watch.guard: запасной ключ acc=%d: %s", acc_id, exc)
            out["reserve"] = "сбой при заведении ключа"
        if out["reserve"] == "skip":
            # Нет сохранённого пароля 2FA — молча, это не ошибка (см.
            # ReserveKeyNeedsPasswordError). Попытка в бюджет прохода не идёт.
            out["reserve"] = None
            budget[("reserve", owner)] -= 1
    return out


def drop_own_reserve(profile: dict, acc: dict) -> None:
    """Запасной ключ — НАШ сеанс: из списка чужих он убирается до всего
    остального, иначе дозор тревожил бы о нём, а автозащита его закрыла бы."""
    h = acc.get("reserve_auth_hash")
    auths = profile.get("authorizations")
    if h and auths:
        profile["authorizations"] = [f for f in auths if int(f.get("hash") or 0) != int(h)]


_RESERVE_PER_OWNER_SWEEP = 10


async def _make_reserve(pool, client, acc: dict, profile: dict, owner: int, acc_id: int) -> str:
    """Завести и записать запасной ключ. → "made" или причина по-русски."""
    from services import account_manager as am
    from services.token_vault import decrypt_token, encrypt_plaintext_token
    pw = None
    if profile.get("twofa_on") is not False:
        try:
            enc = await pool.fetchval(
                "SELECT twofa_enc FROM tg_accounts WHERE id=$1 AND owner_id=$2", acc_id, owner)
            pw = decrypt_token(enc) if enc else None
        except Exception as exc:
            log.warning("session_watch: пароль 2FA acc=%d не прочитан: %s", acc_id, exc)
    if profile.get("twofa_on") is True and not pw:
        # Пароль 2FA есть, а сохранённого нет: второй сеанс не войдёт. Не
        # дёргаем Telegram входом-выходом на каждом обходе и не пишем
        # владельцу — шаг просто не выполняется.
        return "skip"
    try:
        sess, h = await am.mint_reserve_session(client, acc, pw)
    except am.ReserveKeyNeedsPasswordError:
        return "skip"
    except am.ReserveKeyError as exc:
        return str(exc)
    enc = encrypt_plaintext_token(sess)
    for _attempt in (1, 2):
        try:
            await pool.execute(
                "UPDATE tg_accounts SET reserve_session_enc=$1, reserve_auth_hash=$2, "
                "reserve_made_at=now(), reserve_checked_at=now() WHERE id=$3 AND owner_id=$4",
                enc, int(h), acc_id, owner)
            return "made"
        except Exception as exc:
            log.warning("session_watch: запасной ключ acc=%d не записан (%d): %s",
                        acc_id, _attempt, exc)
    # Незаписанный ключ — безымянный вход в аккаунт: закрываем его сами.
    try:
        await _close_one(client, int(h))
    except Exception as exc:
        log.warning("session_watch: незаписанный запасной сеанс acc=%d не закрыт: %s",
                    acc_id, exc)
    return "ключ не записался в базу — сеанс закрыт"


def acc_label(acc: dict) -> str:
    return (f"@{acc['username']}" if acc.get("username")
            else (acc.get("first_name") or acc.get("phone") or f"#{acc.get('id')}"))


def build_guard_report(rows: list[tuple[str, dict]], zone=None) -> str | None:
    """Отчёт за проход: что автозащита сделала. None — нечего.

    Уходит только в ленту мини-аппа (send_guard_report): всё здесь система
    уже сделала сама, будить владельца в Telegram незачем.
    """
    closed = [(lbl, r) for lbl, r in rows if r.get("closed")]
    twofa = [(lbl, r) for lbl, r in rows if r.get("twofa") == "set"]
    failed = [(lbl, r) for lbl, r in rows if r.get("twofa") not in (None, "set")]
    reserve = [(lbl, r) for lbl, r in rows if r.get("reserve") == "made"]
    no_reserve = [(lbl, r) for lbl, r in rows if r.get("reserve") not in (None, "made")]
    if not (closed or twofa or failed or reserve or no_reserve):
        return None
    lines = ["🛡 <b>Автозащита флота</b>", ""]
    if closed:
        n = sum(len(r["closed"]) for _l, r in closed)
        lines.append(f"Закрыто чужих сеансов: <b>{n}</b> на {len(closed)} акк.")
        for lbl, r in closed[:_MAX_LISTED]:
            lines.append(f"• {html.escape(lbl)}: " + html.escape(describe_session(r["closed"][0], zone))
                         + (f" и ещё {len(r['closed']) - 1}" if len(r["closed"]) > 1 else ""))
        if len(closed) > _MAX_LISTED:
            lines.append(f"• …и ещё {len(closed) - _MAX_LISTED} акк.")
        lines.append("")
    if twofa:
        lines.append(f"Поставлен пароль 2FA: <b>{len(twofa)}</b> акк. — у каждого свой, "
                     "они в «Профили → Пароли 2FA».")
        lines.append("")
    if failed:
        lines.append(f"Пароль не встал: {len(failed)} акк.")
        for lbl, r in failed[:_MAX_LISTED]:
            lines.append(f"• {html.escape(lbl)}: {html.escape(str(r['twofa']))}")
        lines.append("")
    if reserve:
        lines.append(f"Заведён запасной ключ: <b>{len(reserve)}</b> акк. — если основная "
                     "сессия умрёт, флот поднимет аккаунт сам.")
        lines.append("")
    if no_reserve:
        lines.append(f"Запасной ключ не завёлся: {len(no_reserve)} акк.")
        for lbl, r in no_reserve[:_MAX_LISTED]:
            lines.append(f"• {html.escape(lbl)}: {html.escape(str(r['reserve']))}")
        lines.append("")
    lines.append("<i>Выключить: «Щит → Автозащита».</i>")
    return "\n".join(lines)


async def send_guard_report(pool, bot, owner_id: int, rows: list[tuple[str, dict]]) -> None:
    from services import owner_time as _ot
    text = build_guard_report(rows, await _ot.owner_zone(pool, int(owner_id)))
    if not text:
        return
    try:
        from database import db
        # Только лента: сеансы закрыты, пароль и запасной ключ заведены —
        # система сделала это сама, действий от владельца не нужно.
        await db.notify_if_enabled(pool, bot, int(owner_id), "restriction", text,
                                   dedup_key=f"guard:{int(time.time())}",
                                   miniapp_feed_only=True)
    except Exception as exc:
        log.warning("session_watch: отчёт автозащиты owner=%s не ушёл: %s", owner_id, exc)


async def forget(pool, owner_id: int, account_id: int) -> None:
    """Чужие сеансы закрыты — обнулить счётчик (fail-soft)."""
    try:
        await pool.execute(
            "UPDATE tg_accounts SET foreign_sessions=0, foreign_session_hashes=NULL, "
            "sessions_checked_at=now() WHERE id=$1 AND owner_id=$2",
            account_id, owner_id)
    except Exception as exc:
        log.warning("session_watch.forget acc=%s: %s", account_id, exc)


async def drop_one(pool, owner_id: int, account_id: int, h: int) -> None:
    """Один чужой сеанс закрыт с карточки — убрать его из счётчика (fail-soft).

    Счётчик — денормализованный кэш для списка; живой список сеансов карточка
    всё равно берёт прямым запросом к Telegram. Но на строке списка цифра
    должна осесть сразу, а не ждать следующего фонового прохода.
    """
    try:
        await pool.execute(
            "UPDATE tg_accounts SET "
            "foreign_sessions=GREATEST(COALESCE(foreign_sessions,0)-1, 0), "
            "foreign_session_hashes=array_remove(foreign_session_hashes, $3::bigint), "
            "sessions_checked_at=now() WHERE id=$1 AND owner_id=$2",
            account_id, owner_id, int(h))
    except Exception as exc:
        log.warning("session_watch.drop_one acc=%s: %s", account_id, exc)


async def set_trust(pool, owner_id: int, account_id: int, h: int, on: bool) -> None:
    """Пометить сеанс своим / снять пометку (fail-soft).

    Помечая сеанс своим, его же убираем из счётчика чужих и из «уже показанных»
    (иначе он остался бы в цифре до следующего прохода). Снимая пометку, счётчик
    не трогаем: вернётся сам на ближайшем фоновом проходе, если сеанс ещё жив.
    """
    try:
        if on:
            # Счётчик уменьшаем только если сеанс РЕАЛЬНО числился чужим: иначе
            # повторная пометка уже доверенного (кнопка-переключатель от двойного
            # тапа) увела бы цифру ниже правды.
            await pool.execute(
                "UPDATE tg_accounts SET "
                "trusted_session_hashes=(SELECT ARRAY(SELECT DISTINCT unnest("
                "  COALESCE(trusted_session_hashes, '{}'::bigint[]) || $3::bigint))), "
                "foreign_sessions=CASE WHEN $3::bigint = ANY(COALESCE(foreign_session_hashes, '{}'::bigint[])) "
                "  THEN GREATEST(COALESCE(foreign_sessions,0)-1, 0) ELSE COALESCE(foreign_sessions,0) END, "
                "foreign_session_hashes=array_remove(foreign_session_hashes, $3::bigint) "
                "WHERE id=$1 AND owner_id=$2",
                account_id, owner_id, int(h))
        else:
            await pool.execute(
                "UPDATE tg_accounts SET "
                "trusted_session_hashes=array_remove(trusted_session_hashes, $3::bigint) "
                "WHERE id=$1 AND owner_id=$2",
                account_id, owner_id, int(h))
    except Exception as exc:
        log.warning("session_watch.set_trust acc=%s on=%s: %s", account_id, on, exc)


# Подпись берём из словаря продукта (services/account_status.ru_label): свой
# набор слов говорил «аккаунт заблокирован» там, где весь продукт говорит
# «забанен», и владелец не мог понять, одно это состояние или разные.
def _lost_ru(status: str) -> str:
    from services import account_status

    return account_status.ru_label(status)


def build_lost_alert(label: str, status: str, foreign: int, twofa_saved: bool) -> str:
    lines = [
        "🔴 <b>Аккаунт выпал из флота</b>",
        "",
        f"Аккаунт: <b>{html.escape(label)}</b>",
        f"Что случилось: <b>{html.escape(_lost_ru(status))}</b>",
    ]
    if foreign and status == "session_expired":
        lines += ["", f"⚠️ До этого на аккаунте были чужие сеансы ({foreign}) — "
                      "похоже на угон: тот, кто вошёл, выкинул сеанс Infragram."]
    if status == "session_expired":
        lines += ["", "Вернуть: войдите в аккаунт заново (Аккаунты → Добавить) "
                      "и закройте чужие сеансы."]
        if twofa_saved:
            lines.append("Пароль 2FA этого аккаунта сохранён — он в «Профили → Пароли 2FA».")
    return "\n".join(lines)


# Both checks bind the notice to the verdict and to the authorization
# that actually failed, including when the owner did not change.
_CURRENT_LOST = """
    FROM tg_accounts a
    WHERE a.id=$1 AND a.owner_id=$2 AND a.health_state_revision=$3
      AND a.acc_status=$4 AND a.is_active IS TRUE
"""
_RESERVE_LOST_NOTICE = """
    INSERT INTO notification_dedup(user_id, dedup_key, last_sent)
    SELECT a.owner_id, $5, clock_timestamp()
""" + _CURRENT_LOST + """
    ON CONFLICT (user_id, dedup_key) DO UPDATE SET last_sent=EXCLUDED.last_sent
    WHERE notification_dedup.last_sent < EXCLUDED.last_sent - interval '1 day'
    RETURNING last_sent
"""
_IS_LOST_CURRENT = "SELECT EXISTS (SELECT 1 " + _CURRENT_LOST + ")"


async def notify_lost(pool, acc: dict, status: str, bot=None, *, confirmed_revision: int) -> None:
    """Сообщить владельцу о подтверждённой потере аккаунта, раз в сутки."""
    if (bot is None or not acc.get("owner_id")
            or type(confirmed_revision) is not int or not 0 <= confirmed_revision < 2**63):
        return
    try:
        from database import db
        account_id, owner = int(acc["id"]), int(acc["owner_id"])
        key = f"sess_expired:{account_id}"
        scope = (account_id, owner, confirmed_revision, status)
        stamp = await pool.fetchval(_RESERVE_LOST_NOTICE, *scope, key, timeout=0.5)
        if stamp is None:
            return
        label = (f"@{acc['username']}" if acc.get("username")
                 else (acc.get("first_name") or acc.get("phone") or f"#{account_id}"))
        foreign = len(acc.get("foreign_session_hashes") or [])
        message = build_lost_alert(str(label), status, foreign, bool(acc.get("twofa_saved")))
        try:
            current = await pool.fetchval(_IS_LOST_CURRENT, *scope, timeout=0.5)
        except Exception:
            current = False
        if current is True:
            delivered = await db.notify_if_enabled(
                pool, bot, owner, "restriction", message, dedup_key=key)
            if delivered is not False:
                return
        # A newer claim would have a different timestamp. Don't remove it
        # when this delivery was not admitted or was explicitly declined.
        await pool.execute(
            "DELETE FROM notification_dedup WHERE user_id=$1 AND dedup_key=$2 AND last_sent=$3",
            owner, key, stamp, timeout=0.5,
        )
    except Exception as exc:
        log.warning("session_watch.notify_lost acc=%s: %s", acc.get("id"), type(exc).__name__)


# ── Запасной ключ: поднять аккаунт, чей основной сеанс умер ──────────────────

_KEEPER_PERIOD_S = 600
_KEEPER_BATCH = 20
_RESERVE_RECHECK_DAYS = 7


def build_revived_alert(label: str) -> str:
    return "\n".join([
        "♻️ <b>Аккаунт поднят из запасного ключа</b>",
        "",
        f"Аккаунт: <b>{html.escape(label)}</b>",
        "Основная сессия умерла, аккаунт вернулся в работу на запасной. Новый "
        "запасной ключ автозащита заведёт на ближайшем обходе.",
    ])


async def _clear_reserve(pool, acc_id: int, enc: str) -> None:
    try:
        await pool.execute(
            "UPDATE tg_accounts SET reserve_session_enc=NULL, reserve_auth_hash=NULL, "
            "reserve_made_at=NULL, reserve_checked_at=NULL "
            "WHERE id=$1 AND reserve_session_enc=$2", acc_id, enc)
    except Exception as exc:
        log.warning("session_watch: запасной ключ acc=%d не снят: %s", acc_id, exc)


async def revive_from_reserve(pool, acc: dict, bot=None) -> str:
    """Проверить запасной ключ аккаунта и, если основной сеанс мёртв, поднять.

    → "revived" | "alive" (ключ жив, основной тоже) | "dead" (ключ умер — снят)
    | "skip" (ничего не известно). Не бросает.
    """
    from services import account_manager as am
    try:
        acc_id = int(acc["id"])
        enc = acc["reserve_session_enc"]
    except (KeyError, TypeError, ValueError):
        return "skip"
    if not enc:
        return "skip"
    try:
        res = await am.check_account_status_full(enc, _acc=dict(acc), check_spambot=False)
    except Exception as exc:
        log.warning("session_watch: проверка запасного ключа acc=%d: %s", acc_id, exc)
        return "skip"
    st = res.get("status")
    if st == "session_expired":
        await _clear_reserve(pool, acc_id, enc)
        return "dead"
    if st != "active" or res.get("session_busy"):
        return "skip"
    if str(acc.get("acc_status") or "") != "session_expired":
        try:
            await pool.execute("UPDATE tg_accounts SET reserve_checked_at=now() "
                               "WHERE id=$1 AND reserve_session_enc=$2", acc_id, enc)
        except Exception as exc:
            log.warning("session_watch: отметка запасного ключа acc=%d: %s", acc_id, exc)
        return "alive"
    from services.token_vault import session_fingerprint
    try:
        row = await pool.fetchrow(
            "UPDATE tg_accounts SET session_str=reserve_session_enc, session_fp=$3, "
            "own_session_at=reserve_made_at, reserve_session_enc=NULL, "
            "reserve_auth_hash=NULL, reserve_made_at=NULL, reserve_checked_at=NULL, "
            "session_conflict_at=NULL, is_active=TRUE "
            "WHERE id=$1 AND reserve_session_enc=$2 AND acc_status='session_expired' "
            "RETURNING id", acc_id, enc, session_fingerprint(enc))
    except Exception as exc:
        log.warning("session_watch: подъём acc=%d не записан: %s", acc_id, exc)
        return "skip"
    if not row:
        return "skip"
    from services import account_status as _st
    await _st.set_status(pool, acc_id, "active",
                         reason="Основная сессия умерла — аккаунт поднят из запасного ключа",
                         source="reserve_key")
    log.info("session_watch: acc=%d поднят из запасного ключа", acc_id)
    if bot is not None and acc.get("owner_id"):
        try:
            from database import db
            # Только лента: аккаунт уже вернулся в работу сам.
            await db.notify_if_enabled(pool, bot, int(acc["owner_id"]), "restriction",
                                       build_revived_alert(acc_label(acc)),
                                       dedup_key=f"revived:{acc_id}:{int(time.time())}",
                                       miniapp_feed_only=True)
        except Exception as exc:
            log.warning("session_watch: сообщение о подъёме acc=%d: %s", acc_id, exc)
    return "revived"


async def keep_reserves(pool, bot=None) -> dict:
    """Один круг: поднять умершие аккаунты с запасным ключом и проверить
    давно не проверенные ключи живых. Аккаунт берётся в аренду у op_worker,
    как при любом коннекте."""
    from database.db import telethon_accounts_query as _tq
    extra = "a.reserve_session_enc"
    dead = await pool.fetch(
        _tq("a.acc_status = 'session_expired' AND a.reserve_session_enc IS NOT NULL "
            "ORDER BY a.id LIMIT $1", extra_cols=extra), _KEEPER_BATCH)
    stale = await pool.fetch(
        _tq("a.reserve_session_enc IS NOT NULL "
            "AND COALESCE(a.acc_status, 'active') <> 'session_expired' "
            "AND COALESCE(a.reserve_checked_at, 'epoch') < now() - make_interval(days => $2) "
            "ORDER BY a.reserve_checked_at NULLS FIRST LIMIT $1", extra_cols=extra),
        _KEEPER_BATCH, _RESERVE_RECHECK_DAYS)
    tally: dict = {}
    for acc in list(dead) + list(stale):
        try:
            from services import op_worker as _opw
            leased = await _opw.try_claim_account(int(acc["id"]))
        except Exception:
            _opw, leased = None, True
        if not leased:
            continue
        try:
            r = await revive_from_reserve(pool, dict(acc), bot=bot)
            tally[r] = tally.get(r, 0) + 1
        finally:
            if _opw is not None:
                try:
                    await _opw.release_accounts([int(acc["id"])])
                except Exception:
                    log.debug("reserve_keeper: release acc=%s", acc["id"])
    return tally


async def run_reserve_keeper(pool, bot=None) -> None:
    """Фоновый круг запасных ключей: раз в 10 минут."""
    await asyncio.sleep(120)
    while True:
        try:
            tally = await keep_reserves(pool, bot)
            if tally:
                log.info("reserve_keeper: %s", tally)
        except Exception as exc:
            log.error("reserve_keeper: %s", exc)
        await asyncio.sleep(_KEEPER_PERIOD_S)

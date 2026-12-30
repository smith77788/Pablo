"""Разбор открытого канала по @имени: польза до регистрации аккаунта и настройки.

Человек присылает @канал, а получает то, ради чего нанимают редактора: что
мешает каналу расти, в какие часы его читают, какой пост сработал лучше других и
три готовых поста в стиле этого канала. Дальше одна кнопка «Веди канал сам»:
просьба запоминается, и администратор берётся за канал, как только тот появится
среди каналов владельца.

Собрано из того, что уже есть: страница читается так же безопасно, как источник
менеджера продаж (sales_source), цифры считают va_references и channel_admin,
посты пишет тот же промпт, что и у виртуального администратора.

Читается только открытая веб-версия t.me/s/<канал>: без аккаунтов и вступлений.
Выводы делаются по правилам, а не моделью, поэтому в разборе нет выдуманных цифр.
"""
from __future__ import annotations

import html as _html
import json
import logging
import re
import secrets
import statistics
from datetime import datetime, timedelta, timezone
from typing import Any, Optional

log = logging.getLogger(__name__)

START_PREFIX = "ck_"      # /start по ссылке «поделиться»
PAGES = 3                 # страниц по 20 постов
DAILY_LIMIT = 10          # новых разборов на человека в сутки
CACHE_HOURS = 12          # столько разбор считается свежим
POSTS = 3
TZ_OFFSET = 3
MIN_SETTLED = 10          # постов старше суток, чтобы судить о просмотрах
_MAX_ATTEMPTS = 4
_KEEP_TEXTS = 12          # текстов канала в снимке: столько видит автор постов
_IMPORT_PAUSE_H = 6
_WAIT_DAYS = 30           # дольше просьбу «веди канал» не держим

_POST_SPLIT = re.compile(r'<div class="tgme_widget_message_wrap\b')
_POST_ID = re.compile(r'data-post="[^"/]+/(\d+)"')
_TEXT_OPEN = re.compile(r'<div class="tgme_widget_message_text\b[^>]*>')
_VIEWS = re.compile(r'class="tgme_widget_message_views">([^<]+)<')
_TIME = re.compile(r'<time[^>]*\bdatetime="([^"]+)"')
_COUNTER = re.compile(r'<span class="counter_value">([^<]+)</span>\s*'
                      r'<span class="counter_type">([^<]+)</span>')
_DIV = re.compile(r"<(/?)div\b[^>]*>", re.I)
_BR = re.compile(r"<br\s*/?>", re.I)
_TAG = re.compile(r"<[^>]+>")


class CheckupError(Exception):
    """Причина, понятная человеку."""


# ── Чтение открытой страницы ───────────────────────────────────────────────


def number(text: Any) -> int:
    """«1.2K», «3,4M», «12 345» → число; не число → 0."""
    m = re.fullmatch(r"([\d\s\u00a0.,]+)\s*([KMКМ]?)", str(text or "").strip(), re.I)
    if not m:
        return 0
    raw, unit = re.sub(r"[\s\u00a0]", "", m.group(1)), m.group(2).upper()
    mult = {"K": 1000, "К": 1000, "M": 1_000_000, "М": 1_000_000}.get(unit, 1)
    try:
        return int(float(raw.replace(",", ".")) * mult) if unit else int(re.sub(r"[.,]", "", raw))
    except ValueError:
        return 0


def _plain(fragment: str) -> str:
    text = _html.unescape(_TAG.sub("", _BR.sub("\n", fragment)))
    return re.sub(r"\n{3,}", "\n\n", re.sub(r"[ \t\u00a0]+", " ", text)).strip()


def _inside_div(page: str, start: int) -> str:
    """Содержимое <div>, открытого перед start: вложенные блоки (цитаты) не обрезают текст."""
    depth = 1
    for m in _DIV.finditer(page, start):
        depth += -1 if m.group(1) else 1
        if not depth:
            return page[start:m.start()]
    return page[start:]


def _block(page: str, css: str) -> str:
    m = re.search(rf'<div class="{css}\b[^>]*>', page)
    return _plain(_inside_div(page, m.end())) if m else ""


def parse_page(page: str) -> dict:
    """Страница t.me/s/<канал> → снимок в том же виде, что у аккаунта. ЧИСТАЯ."""
    counters = {kind.strip().lower(): number(value) for value, kind in _COUNTER.findall(page or "")}
    posts = []
    for chunk in _POST_SPLIT.split(page or "")[1:]:
        pid, at = _POST_ID.search(chunk), _TIME.findall(chunk)
        if not pid or not at:
            continue
        try:
            when = datetime.fromisoformat(at[-1].replace("Z", "+00:00"))
        except ValueError:
            continue
        if when.tzinfo is None:
            when = when.replace(tzinfo=timezone.utc)
        # У ответа на пост цитата тоже размечена как текст: свой текст — последний.
        opened = list(_TEXT_OPEN.finditer(chunk))
        views = _VIEWS.search(chunk)
        posts.append({"id": int(pid.group(1)), "date": when,
                      "text": _plain(_inside_div(chunk, opened[-1].end())) if opened else "",
                      "views": number(views.group(1)) if views else 0})
    return {
        "title": _block(page or "", "tgme_channel_info_header_title"),
        "about": _block(page or "", "tgme_channel_info_description"),
        "members_count": next((v for k, v in counters.items() if k.startswith("subscriber")), 0),
        "recent": posts,
    }


async def read(username: str) -> dict:
    """Последние посты открытого канала, новые первыми."""
    from services import sales_source

    snap: dict = {}
    posts: dict[int, dict] = {}
    before = 0
    for n in range(PAGES):
        url = f"https://t.me/s/{username}" + (f"?before={before}" if before else "")
        try:
            page = parse_page(await sales_source.fetch_html(url))
        except sales_source.SourceError:
            if n:
                break  # начало уже прочитано — разбираем то, что есть
            raise CheckupError("Telegram сейчас не отдал страницу канала. Попробуйте через минуту")
        if not n:
            snap = page
            if not snap["title"]:
                raise CheckupError(
                    "Открытого канала с таким именем не нашёл. Нужен публичный канал: "
                    "например, @durov. Закрытые каналы, боты и личные страницы разобрать нельзя")
        fresh = [p for p in page["recent"] if p["id"] not in posts]
        if not fresh:
            break
        posts.update({p["id"]: p for p in fresh})
        before = min(posts)
        if before <= 1:
            break
    snap["username"] = username
    snap["recent"] = sorted(posts.values(), key=lambda p: -p["id"])
    if not any(p["text"] for p in snap["recent"]):
        raise CheckupError("В этом канале пока нет постов с текстом, разбирать нечего")
    return snap


# ── Выводы ─────────────────────────────────────────────────────────────────


def _days(n: int) -> str:
    tail = "день" if n % 10 == 1 and n % 100 != 11 else (
        "дня" if n % 10 in (2, 3, 4) and n % 100 not in (12, 13, 14) else "дней")
    return f"{n} {tail}"


def _num(n: float) -> str:
    return f"{int(n):,}".replace(",", " ")


def analyze(snap: dict, *, now: Optional[datetime] = None) -> dict:
    """Снимок → {цифры, сильные стороны, что исправить}. Только то, что видно по данным."""
    from services import channel_admin as ca
    from services import channel_brain as cb
    from services import va_references

    now = now or datetime.now(timezone.utc)
    posts = snap["recent"]
    stats = va_references.compute_stats(snap, TZ_OFFSET)
    # Свежий пост ещё набирает просмотры: сравнивать его со старыми нечестно.
    settled = [p for p in posts if p["views"] and p["date"] <= now - timedelta(hours=24)]
    typical = int(statistics.median([p["views"] for p in settled])) if settled else 0
    good: list[str] = []
    fix: list[tuple[int, str]] = []       # (важность, текст)

    silent = (now - posts[0]["date"]).days
    dates = [p["date"] for p in posts]
    gaps = [(a - b).total_seconds() / 86400 for a, b in zip(dates, dates[1:])]
    if silent >= 3:
        fix.append((95, f"Канал молчит {_days(silent)}. Чем дольше пауза, тем меньше людей "
                        "увидят следующий пост."))
    elif gaps and max(gaps) >= 4:
        fix.append((70, f"Посты выходят неровно: был перерыв {_days(int(max(gaps)))}. "
                        "Ровный график удерживает читателей лучше редких всплесков."))
    elif len(posts) >= MIN_SETTLED:
        good.append("Посты выходят регулярно, без долгих пауз.")

    if len(settled) >= MIN_SETTLED:
        half = len(settled) // 2
        new = statistics.median([p["views"] for p in settled[:half]])
        old = statistics.median([p["views"] for p in settled[half:]])
        # У старых постов просмотров больше и потому, что их дольше видели,
        # поэтому падением считаем только заметную разницу.
        if new <= old * 0.7:
            fix.append((90, f"Просмотры снижаются: раньше пост обычно собирал {_num(old)}, "
                            f"сейчас {_num(new)}."))
        elif new >= old * 1.2:
            good.append(f"Просмотры растут: было {_num(old)} на пост, стало {_num(new)}.")

        peaks = ca.peak_hours([(p["date"], p["views"]) for p in settled], TZ_OFFSET, 0, 24)
        by_hour: dict[int, list[int]] = {}
        for p in settled:
            hour = (p["date"].astimezone(timezone.utc) + timedelta(hours=TZ_OFFSET)).hour
            by_hour.setdefault(hour, []).append(p["views"])
        for h in peaks:
            views = by_hour[h]
            gain = round(100 * (statistics.median(views) / typical - 1)) if typical else 0
            if len(views) >= 3 and gain >= 15:
                stats["best_hour"] = h
                share = len(views) / len(settled)
                note = f"в {h}:00–{h + 1}:00 по Москве посты собирают на {gain}% больше обычного"
                if share < 0.4:
                    fix.append((80, f"Лучшее время используется редко: {note}, а выходит в этот час "
                                    f"только {len(views)} из {len(settled)}."))
                else:
                    good.append(note[0].upper() + note[1:] + ".")
                break

    about = snap.get("about") or ""
    if not about:
        fix.append((85, "У канала нет описания. Новый человек не понимает, зачем подписываться."))
    elif not re.search(r"@\w{3,}|https?://|t\.me/|\+?\d[\d\s()\-]{8,}", about):
        fix.append((40, "В описании нет контакта: читатель, готовый написать вам, не узнает куда."))

    texts = [p["text"] for p in posts if p["text"]]
    if len(texts) >= MIN_SETTLED:
        if stats.get("question_pct", 0) < 10:
            fix.append((50, "Канал почти не задаёт вопросов читателям, поэтому им не на что ответить."))
        if stats.get("link_pct", 0) > 60:
            fix.append((60, f"Ссылки стоят в {stats['link_pct']}% постов: канал чаще уводит читателя, "
                            "чем удерживает."))
        worn = cb.worn_phrases(texts, min_posts=4)
        if worn:
            fix.append((55, "Посты начинают звучать одинаково, повторяются обороты: "
                            + ", ".join(f"«{w}»" for w in worn[:3]) + "."))
        hint = {"длинные посты читают лучше": "Подробные посты здесь читают охотнее коротких.",
                "короткие посты читают лучше": "Короткие посты здесь читают охотнее длинных."
                }.get(stats.get("length_hint", ""))
        if hint:
            good.append(hint)

    best = max((p for p in settled if p["text"]), key=lambda p: p["views"], default=None)
    top = None
    if best and typical and best["views"] >= typical * 1.5:
        first = next((ln for ln in best["text"].splitlines() if ln.strip()), "")
        top = {"url": f"https://t.me/{snap['username']}/{best['id']}", "views": best["views"],
               "times": round(best["views"] / typical, 1), "text": first[:120]}
    return {
        "title": snap["title"], "username": snap["username"],
        "members": int(snap.get("members_count") or 0), "posts": len(posts), "views": typical,
        "per_day": stats.get("per_day"), "reach_pct": stats.get("reach_pct"),
        "best_hour": stats.get("best_hour"), "top": top, "good": good[:2],
        "fix": [text for _, text in sorted(fix, key=lambda f: -f[0])[:4]],
    }


def report_text(r: dict) -> str:
    """Разбор для сообщения бота (HTML)."""
    esc = _html.escape
    lines = [f"🔎 <b>Разбор канала «{esc(r['title'])}»</b>"]
    facts = []
    if r["members"]:
        facts.append(f"подписчиков {_num(r['members'])}")
    if r["views"]:
        facts.append(f"обычный пост видят {_num(r['views'])}")
    if facts:
        lines.append(", ".join(facts).capitalize() + f". Изучил последних постов: {r['posts']}.")
    if r["fix"]:
        lines.append("\n<b>Что мешает расти</b>\n" + "\n".join(f"• {esc(x)}" for x in r["fix"]))
    if r["good"]:
        lines.append("\n<b>Что уже хорошо</b>\n" + "\n".join(f"• {esc(x)}" for x in r["good"]))
    if r["top"]:
        t = r["top"]
        lines.append(f"\n<b>Лучший пост</b>\n<a href=\"{esc(t['url'], quote=True)}\">"
                     f"{esc(t['text']) or 'Открыть'}</a>\nСобрал в {str(t['times']).replace('.', ',')} раза больше "
                     "обычного. Стоит продолжить эту тему.")
    if not r["fix"] and not r["good"]:
        lines.append("\nПостов пока мало для выводов о просмотрах, зато уже можно писать дальше.")
    return "\n".join(lines)


# ── Готовые посты ──────────────────────────────────────────────────────────

_CARE = ("Это примеры для знакомства с владельцем. Не выдумывай цены, скидки, акции, отзывы, "
         "истории клиентов, цифры и события: опирайся на посты и описание канала, а в остальном "
         "давай общую пользу по теме.")


def _snapshot_out(snap: dict, best_id: Optional[int]) -> dict:
    texts = [p["text"][:1500] for p in snap["recent"] if p["text"]][:_KEEP_TEXTS]
    best = next((p["text"][:1500] for p in snap["recent"] if p["id"] == best_id), "")
    return {"title": snap["title"], "about": snap["about"], "username": snap["username"],
            "members_count": snap["members_count"], "recent": [{"text": t} for t in texts],
            "best": best}


async def write_posts(snap: dict, *, complete=None) -> list[str]:
    """Посты в стиле канала. [] — канал новостной: новости выдумывать нельзя."""
    from services import channel_admin as ca
    from services import content_safety

    complete = complete or ca._default_complete()
    if ca.is_news_channel({"title": snap["title"], "about": snap["about"], "topic": snap["about"]}):
        return []
    try:
        profile = ca.parse_profile(await ca._ask(complete, *ca.build_profile_prompt(snap)))
    except ca.AiBusy:
        raise
    except ca.ChannelAdminError:
        profile = None
    profile = profile or ca.fallback_profile(snap)
    if ca.is_news_channel({**profile, "title": snap["title"]}):
        return []
    recent = [p["text"] for p in snap["recent"]]
    pillars = [name for name, _w in sorted(profile["pillars"], key=lambda p: -p[1])]
    pillars = (pillars + [p for p, _ in ca.DEFAULT_PILLARS if p not in pillars])[:POSTS]
    lang = next((code for code in ("uk", "ru", "en")
                 if not ca.wrong_language("\n".join(recent[:5]), code)), "")
    system, user = ca.build_post_prompt(
        {**profile, "title": snap["title"], "lang": lang, "notes": _CARE},
        pillar=pillars[0], recent_texts=recent,
        best_texts=[snap["best"]] if snap.get("best") else [],
        tasks=[(p, "") for p in pillars])
    texts = [ca.clean_generated(t, 1500)
             for t in ca.parse_batch(await ca._ask(complete, system, user), POSTS)]
    out = [t for t in texts if t and not ca.looks_unfinished(t)
           and not content_safety.scan_text(t).blocked]
    if not out:
        raise ca.ChannelAdminError("ИИ не вернул готовых постов")
    return out


# ── База ───────────────────────────────────────────────────────────────────


def _row(r) -> Optional[dict]:
    if not r:
        return None
    d = dict(r)
    for key in ("report", "snapshot", "posts"):
        if isinstance(d.get(key), str):
            d[key] = json.loads(d[key])
    return d


async def get(pool, checkup_id: int, user_id: int) -> Optional[dict]:
    return _row(await pool.fetchrow(
        "SELECT * FROM channel_checkups WHERE id=$1 AND user_id=$2", int(checkup_id), int(user_id)))


async def recent(pool, user_id: int, limit: int = 30) -> list[dict]:
    """Прошлые разборы человека, свежие первыми — для ЛЮБОГО интерфейса.

    Бот показывал разбор сразу после `/check` и к старым не возвращался. В
    мини-аппе (docs/INTENT.md, замысел 3) история нужна: владелец смотрит,
    что говорил разбор месяц назад, и сравнивает. Выборка по `user_id` —
    чужой разбор сюда не попадает.
    """
    rows = await pool.fetch(
        "SELECT * FROM channel_checkups WHERE user_id=$1 "
        "ORDER BY created_at DESC, id DESC LIMIT $2", int(user_id), int(limit))
    return [d for r in rows if (d := _row(r))]


async def shared(pool, token: str) -> Optional[dict]:
    """Разбор по ссылке «поделиться»: в нём только открытые данные канала."""
    return _row(await pool.fetchrow("SELECT * FROM channel_checkups WHERE token=$1", str(token)))


async def make(pool, user_id: int, raw: Any) -> dict:
    """Разобрать канал. Посты пишутся отдельно (posts), чтобы разбор пришёл сразу."""
    from services import content_safety
    from services.tg_ref import public_username

    username = public_username(raw)
    if not username:
        raise CheckupError("Пришлите имя открытого канала, например @durov, или ссылку на него")
    cached = _row(await pool.fetchrow(
        "SELECT * FROM channel_checkups WHERE user_id=$1 AND username=$2 "
        "AND created_at > now() - make_interval(hours => $3) ORDER BY id DESC LIMIT 1",
        int(user_id), username.lower(), CACHE_HOURS))
    if cached:
        return cached
    used = await pool.fetchval(
        "SELECT count(*) FROM channel_checkups WHERE user_id=$1 "
        "AND created_at > now() - interval '24 hours'", int(user_id))
    if int(used or 0) >= DAILY_LIMIT:
        raise CheckupError(f"За сутки можно разобрать до {DAILY_LIMIT} каналов. Продолжим завтра")
    snap = await read(username)
    if content_safety.scan_many(snap["title"], snap["about"],
                                *[p["text"] for p in snap["recent"][:_KEEP_TEXTS]]).blocked:
        raise CheckupError("Этот канал разобрать не могу: в нём материалы, с которыми сервис не работает")
    report = analyze(snap)
    best_id = int(report["top"]["url"].rsplit("/", 1)[1]) if report["top"] else None
    return _row(await pool.fetchrow(
        "INSERT INTO channel_checkups(token, user_id, username, report, snapshot, next_try_at) "
        "VALUES($1,$2,$3,$4::jsonb,$5::jsonb, now() + interval '5 minutes') RETURNING *",
        secrets.token_urlsafe(9), int(user_id), username.lower(),
        json.dumps(report, ensure_ascii=False),
        json.dumps(_snapshot_out(snap, best_id), ensure_ascii=False)))


async def posts(pool, checkup: dict, *, complete=None) -> tuple[str, list[str]]:
    """Дописать посты к разбору → (статус, тексты). 'pending' — ИИ занят, допишу позже,
    'taken' — посты уже отправил параллельный вызов."""
    from services import channel_admin as ca

    if checkup["posts_status"] != "pending":
        return checkup["posts_status"], checkup["posts"]
    try:
        texts = await write_posts(checkup["snapshot"], complete=complete)
        status = "ready" if texts else "none"
    except ca.ChannelAdminError as e:
        texts = []
        # Лимит ИИ — не попытка; иной сбой повторяем ограниченное число раз.
        busy = isinstance(e, ca.AiBusy)
        status = await pool.fetchval(
            "UPDATE channel_checkups SET attempts=attempts+$2, "
            "next_try_at=now() + interval '10 minutes', "
            "posts_status=CASE WHEN attempts+$2 >= $3 THEN 'failed' ELSE 'pending' END "
            "WHERE id=$1 AND posts_status='pending' RETURNING posts_status",
            checkup["id"], 0 if busy else 1, _MAX_ATTEMPTS)
        return status or "pending", []
    won = await pool.fetchval(
        "UPDATE channel_checkups SET posts=$2::jsonb, posts_status=$3 "
        "WHERE id=$1 AND posts_status='pending' RETURNING id",
        checkup["id"], json.dumps(texts, ensure_ascii=False), status)
    # Фоновый шаг и сообщение человека могли писать одновременно: шлёт один из них.
    return (status, texts) if won else ("taken", [])


# ── «Веди канал сам» ───────────────────────────────────────────────────────


async def _install_if_ready(pool, checkup: dict) -> Optional[int]:
    """Поставить администратора, если канал уже есть у владельца. → channel_id."""
    from services import va_bot_door

    channel_id = await pool.fetchval(
        "SELECT channel_id FROM managed_channels WHERE owner_id=$1 AND lower(username)=$2 LIMIT 1",
        checkup["user_id"], checkup["username"])
    if channel_id is None:
        return None
    # Повторный вызов и второй процесс не должны ставить администратора дважды.
    if not await pool.fetchval(
            "UPDATE channel_checkups SET installed_at=now() WHERE id=$1 AND installed_at IS NULL "
            "RETURNING id", checkup["id"]):
        return int(channel_id)
    await va_bot_door.lead(pool, checkup["user_id"], int(channel_id))
    return int(channel_id)


async def waiting(pool, user_id: int, username: str) -> Optional[dict]:
    """Разбор этого канала, на котором человек уже попросил «веди канал сам»."""
    return _row(await pool.fetchrow(
        "SELECT * FROM channel_checkups WHERE user_id=$1 AND username=$2 AND wants_admin_at IS NOT NULL "
        "AND installed_at IS NULL ORDER BY id DESC LIMIT 1", int(user_id), str(username or "").lower()))


async def want_admin(pool, checkup: dict) -> tuple[str, Optional[int]]:
    """Нажали «Веди канал сам». → ('working', id) | ('searching', None) | ('need_account', None)."""
    asked = await pool.fetchval(
        "UPDATE channel_checkups SET wants_admin_at=now() WHERE id=$1 "
        "RETURNING import_asked_at > now() - interval '10 minutes'", checkup["id"])
    channel_id = await _install_if_ready(pool, checkup)
    if channel_id is not None:
        return "working", channel_id
    if asked:
        return "searching", None      # поиск уже идёт, повторное нажатие его не дублирует
    return ("searching" if await _ask_import(pool, checkup) else "need_account"), None


async def _ask_import(pool, checkup: dict) -> bool:
    """Поискать канал среди каналов аккаунтов владельца. False — аккаунтов ещё нет."""
    from services import operation_bus

    rows = await pool.fetch(
        "SELECT id FROM tg_accounts WHERE owner_id=$1 AND is_active AND session_str IS NOT NULL "
        "ORDER BY id", checkup["user_id"])
    if not rows:
        return False
    await pool.execute("UPDATE channel_checkups SET import_asked_at=now() WHERE id=$1", checkup["id"])
    try:
        await operation_bus.submit(
            pool, checkup["user_id"], "channel_import_all",
            {"account_ids": [int(r["id"]) for r in rows]}, total_items=len(rows),
            label=f"Ищу канал @{checkup['username']} в ваших аккаунтах")
    except Exception:
        # Например, пробный период ещё не открыт: повторим через несколько часов.
        log.warning("channel_checkup: поиск канала не поставлен, разбор %s", checkup["id"], exc_info=True)
    return True


async def tick(pool, bot) -> dict:
    """Фоновый шаг: довести начатое без участия человека."""
    done = {"posts": 0, "installed": 0}
    rows = await pool.fetch(
        "UPDATE channel_checkups SET next_try_at=now() + interval '10 minutes' WHERE id IN ("
        "SELECT id FROM channel_checkups WHERE posts_status='pending' AND next_try_at <= now() "
        "AND created_at > now() - interval '2 days' ORDER BY next_try_at LIMIT 3 "
        "FOR UPDATE SKIP LOCKED) RETURNING *")
    for r in rows or []:
        checkup = _row(r)
        try:
            status, texts = await posts(pool, checkup)
            if status in ("ready", "none", "failed"):
                done["posts"] += 1
                await send_posts(bot, checkup, status, texts)
        except Exception:
            log.exception("channel_checkup: посты разбора %s", checkup["id"])
    rows = await pool.fetch(
        "SELECT c.* FROM channel_checkups c WHERE c.wants_admin_at > now() - make_interval(days => $1) "
        "AND c.installed_at IS NULL AND (EXISTS (SELECT 1 FROM managed_channels m "
        "WHERE m.owner_id=c.user_id AND lower(m.username)=c.username) OR "
        "((c.import_asked_at IS NULL OR c.import_asked_at < now() - make_interval(hours => $2)) "
        "AND EXISTS (SELECT 1 FROM tg_accounts a WHERE a.owner_id=c.user_id AND a.is_active "
        "AND a.session_str IS NOT NULL))) ORDER BY c.wants_admin_at LIMIT 20",
        _WAIT_DAYS, _IMPORT_PAUSE_H)
    for r in rows or []:
        checkup = _row(r)
        try:
            if await _install_if_ready(pool, checkup) is None:
                await _ask_import(pool, checkup)
                continue
            done["installed"] += 1
            if bot is not None:
                await bot.send_message(checkup["user_id"], working_text(checkup), parse_mode="HTML")
        except Exception:
            log.exception("channel_checkup: просьба вести канал, разбор %s", checkup["id"])
    return done


def working_text(checkup: dict) -> str:
    title = _html.escape(checkup["report"]["title"])
    return (f"🧠 Берусь за канал «{title}». Изучу его, составлю план и начну публиковать сам, "
            "а раз в сутки пришлю отчёт.\n\nЕсли хотите одобрять каждый пост, включите это в "
            "настройках администратора канала.")


def share_url(link: str, checkup: dict) -> str:
    from urllib.parse import quote

    text = (f"Разбор канала «{checkup['report']['title']}»: что мешает расти и что уже хорошо. "
            "Свой канал можно разобрать там же, бесплатно")
    return f"https://t.me/share/url?url={quote(link, safe='')}&text={quote(text, safe='')}"


async def report_markup(bot, checkup: dict):
    """Кнопка «Поделиться»: по ссылке открывается этот же разбор."""
    from aiogram.utils.keyboard import InlineKeyboardBuilder

    me = await bot.me()
    kb = InlineKeyboardBuilder()
    kb.button(text="📤 Поделиться разбором", url=share_url(
        f"https://t.me/{me.username}?start={START_PREFIX}{checkup['token']}", checkup))
    return kb.as_markup()


def next_markup(checkup: dict):
    from aiogram.utils.keyboard import InlineKeyboardBuilder

    from bot.callbacks import CheckupCb

    kb = InlineKeyboardBuilder()
    kb.button(text="🧠 Веди канал сам", callback_data=CheckupCb(action="admin", id=checkup["id"]))
    kb.button(text="🔎 Разобрать другой канал", callback_data=CheckupCb(action="ask"))
    kb.adjust(1)
    return kb.as_markup()


_NEXT = {
    "ready": "Так я могу каждый день: сам придумываю темы, пишу и публикую в лучшие часы, "
             "а вам присылаю отчёт.",
    "none": "Канал новостной, поэтому примеры постов не пишу: новости выдумывать нельзя. "
            "Зато могу вести его сам по источникам, которые вы укажете.",
    "failed": "Посты сейчас написать не получилось, но вести канал могу: сам придумываю темы, "
              "пишу и публикую в лучшие часы.",
    "pending": "Готовые посты допишу и пришлю сюда сам, ждать не нужно.",
}


async def send_posts(bot, checkup: dict, status: str, texts: list[str]) -> None:
    """Посты отдельными сообщениями (их удобно копировать) и следующий шаг."""
    if bot is None or status not in _NEXT:
        return
    uid = checkup["user_id"]
    if texts:
        await bot.send_message(
            uid, f"✍️ <b>Готовые посты для «{_html.escape(checkup['report']['title'])}»</b>\n"
                 "Написал в стиле канала. Можно копировать и публиковать.", parse_mode="HTML")
        for text in texts:
            await bot.send_message(uid, text, parse_mode=None)
    await bot.send_message(uid, _NEXT[status], reply_markup=next_markup(checkup), parse_mode=None)

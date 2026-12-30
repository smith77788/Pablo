"""Фильтр мусорных подписчиков: приметы заявки и доля мусора по кампании.

ЗАЧЕМ. Рекламщик платит за подписчиков и видит только счётчик. Кампания, где
восемь заявок из десяти — накрутка, выглядит в счётчике лучше честной: мусора
всегда больше. Понять это по одной заявке нельзя — «свежий аккаунт без
аватара» бывает и у настоящего покупателя, купившего телефон на выходных.
Видно только в массе и только в разрезе ссылки приглашения.

КАК. На каждую заявку складываем приметы: нет аватара, аккаунт свежий (оценка
по номеру аккаунта, `seller_check.age_days`), пришёл в общей волне по одной
ссылке. Мусором считаем ТОЛЬКО совпадение примет: по одной примете — не мусор.
Доля считается по ссылке приглашения, потому что ссылка и есть кампания.

ЧЕГО НЕ ДЕЛАЕМ. Заявку не отклоняем и даже не советуем отклонить: решение
владельца, а примета — не вина человека. Пока заявок по ссылке мало, доли не
показываем вовсе: «100% мусора» из одной заявки — это не измерение. Текста
переписки здесь нет, только приметы самой заявки.
"""
from __future__ import annotations

import datetime as dt
import logging

log = logging.getLogger(__name__)

# Свежесть: месяц — это и правда новый аккаунт, но приметой он становится
# только вместе с другой. Полгода уже ничего не значит.
FRESH_DAYS = 30
# Волна: сколько заявок по ОДНОЙ ссылке за окно считается массовым заходом.
WAVE_WINDOW_MIN = 10
WAVE_SIZE = 20
# Меньше этого по ссылке — доли не показываем: это не измерение.
MIN_FOR_SHARE = 20
# Сколько примет делают заявку мусорной.
JUNK_MARKS = 2

NO_PHOTO = "без аватара"
FRESH = "аккаунт свежий"
WAVE = "пришёл в общей волне"
REASONS = (NO_PHOTO, FRESH, WAVE)


def marks(has_photo: bool | None, age_days: int | None, wave: int | None) -> list[str]:
    """Приметы заявки. ЧИСТАЯ.

    `None` значит «не узнали»: приметы из незнания не делаем. Аватар не
    проверился из-за ошибки сети — это не «без аватара».
    """
    out: list[str] = []
    if has_photo is False:
        out.append(NO_PHOTO)
    if age_days is not None and age_days < FRESH_DAYS:
        out.append(FRESH)
    if wave is not None and wave >= WAVE_SIZE:
        out.append(WAVE)
    return out


def is_junk(reasons) -> bool:
    """Мусор — только совпадение примет. ЧИСТАЯ.

    Одна примета — это обычный новый покупатель: свежий аккаунт без аватара
    заводят в день покупки телефона, и пометить его мусором значило бы
    выгнать клиента.
    """
    return len({r for r in (reasons or ()) if r in REASONS}) >= JUNK_MARKS


def share(total: int, junk: int) -> int | None:
    """Доля мусора в процентах, округление к ближайшему. ЧИСТАЯ.

    Пока заявок меньше MIN_FOR_SHARE — ответа нет вовсе.
    """
    total = int(total or 0)
    if total < MIN_FOR_SHARE:
        return None
    return int(round(100 * int(junk or 0) / total))


def link_name_of(cjr: dict) -> str:
    """Имя кампании = имя ссылки приглашения, иначе сама ссылка. ЧИСТАЯ."""
    link = (cjr or {}).get("invite_link") or {}
    name = str(link.get("name") or "").strip()
    if name:
        return name[:64]
    url = str(link.get("invite_link") or "").strip()
    return url[-64:] if url else ""


_WAVE_SQL = """
SELECT count(*) FROM join_request_marks
 WHERE owner_id = $1 AND link_name = $2
   AND link_name <> ''
   AND at >= now() - ($3::int * interval '1 minute')
"""


async def wave_size(pool, owner_id: int, link_name: str) -> int | None:
    """Сколько заявок по этой ссылке за последние минуты. Без ссылки — None."""
    if not link_name:
        return None
    try:
        return int(await pool.fetchval(_WAVE_SQL, int(owner_id), link_name,
                                       WAVE_WINDOW_MIN) or 0)
    except Exception:
        log.warning("junk_filter: волна не посчитана", exc_info=True)
        return None


async def has_photo(bot, user_id: int) -> bool | None:
    """Есть ли аватар. None — не узнали (закрытый профиль, ошибка сети).

    `bot` — либо объект aiogram (главный бот), либо пара (сессия, токен) для
    подключённого бота владельца: у них один и тот же метод Bot API, но
    разные способы его позвать, а примета нужна обоим.
    """
    try:
        if isinstance(bot, tuple):
            session, token = bot
            from services import bot_api
            got = await bot_api._call(session, token, "getUserProfilePhotos",
                                      user_id=int(user_id), limit=1)
            if not (got or {}).get("ok"):
                return None
            got = (got.get("result") or {})
        else:
            got = await bot.get_user_profile_photos(user_id=int(user_id), limit=1)
    except Exception:
        log.info("junk_filter: аватар не проверен user=%s", user_id, exc_info=True)
        return None
    total = getattr(got, "total_count", None)
    if total is None and isinstance(got, dict):
        total = got.get("total_count")
    return None if total is None else bool(int(total) > 0)


def note_text(reasons) -> str:
    """Строка о приметах для карточки владельцу. ЧИСТАЯ.

    Про заявку без примет не говорим ничего: «примет нет» на каждой карточке
    — шум, из-за которого перестают читать и настоящие.
    """
    good = [r for r in (reasons or ()) if r in REASONS]
    if not good:
        return ""
    head = "⚠️ Похоже на накрутку" if is_junk(good) else "Примета"
    return f"{head}: {', '.join(good)}"


async def note(pool, bot, owner_id: int, cjr: dict) -> dict:
    """Записать приметы заявки и вернуть их. Заявку НЕ трогает."""
    user = (cjr or {}).get("from") or (cjr or {}).get("from_user") or {}
    chat = (cjr or {}).get("chat") or {}
    try:
        user_id = int(user.get("id") or 0)
        chat_id = int(chat.get("id") or 0)
    except (TypeError, ValueError):
        return {}
    if not user_id or not chat_id:
        return {}
    link = link_name_of(cjr)
    from services.seller_check import age_days
    photo = await has_photo(bot, user_id)
    reasons = marks(photo, age_days(user_id), await wave_size(pool, owner_id, link))
    junk = is_junk(reasons)
    try:
        await pool.execute(
            """INSERT INTO join_request_marks(owner_id, chat_id, user_id,
                                              link_name, reasons, junk)
               VALUES($1, $2, $3, $4, $5::text[], $6)
               ON CONFLICT (owner_id, chat_id, user_id) DO UPDATE
                  SET at = now(), link_name = EXCLUDED.link_name,
                      reasons = EXCLUDED.reasons, junk = EXCLUDED.junk""",
            int(owner_id), chat_id, user_id, link, reasons, junk)
    except Exception:
        log.warning("junk_filter: приметы не записаны", exc_info=True)
    return {"reasons": reasons, "junk": junk, "link_name": link}


_BY_LINK_SQL = """
SELECT link_name,
       count(*) AS total,
       count(*) FILTER (WHERE junk) AS junk,
       max(at)  AS last_at
  FROM join_request_marks
 WHERE owner_id = $1 AND at >= now() - ($2::int * interval '1 day')
 GROUP BY link_name
 ORDER BY count(*) DESC
"""

PERIOD_DAYS = 30


async def by_campaign(pool, owner_id: int, days: int = PERIOD_DAYS) -> dict:
    """Доля мусора по кампаниям за период: для рекламщика."""
    try:
        rows = await pool.fetch(_BY_LINK_SQL, int(owner_id), int(days))
    except Exception:
        log.warning("junk_filter: доли по кампаниям не прочитаны", exc_info=True)
        return {"campaigns": [], "days": int(days), "min_for_share": MIN_FOR_SHARE}
    out = []
    for r in rows:
        total, junk = int(r["total"]), int(r["junk"])
        out.append({
            # Заявки без ссылки — не кампания, а прямой заход; так и назовём.
            "link_name": str(r["link_name"] or "") or "без ссылки",
            "named": bool(r["link_name"]),
            "total": total,
            "junk": junk,
            # None значит «заявок мало, доли не считаем» — экран скажет это
            # словом, а не нарисует 100% из одной заявки.
            "share": share(total, junk),
            "last_at": r["last_at"].isoformat() if isinstance(r["last_at"], dt.datetime) else None,
        })
    return {"campaigns": out, "days": int(days), "min_for_share": MIN_FOR_SHARE}


# Доля, с которой кампанию уже нельзя молча оставлять: половина заявок.
ALARM_SHARE = 50


def alarming(campaigns, threshold: int = ALARM_SHARE) -> list[dict]:
    """Кампании, о которых пора сказать владельцу. ЧИСТАЯ.

    Только НАЗВАННЫЕ ссылки: «без ссылки» — это прямые заходы, у них нет ни
    бюджета, ни того, кому о них говорить. Доли, которой нет (заявок мало),
    тревогой не становятся: порог считает `share`, а не эта функция.
    """
    out = [c for c in (campaigns or ())
           if c.get("named") and (c.get("share") or 0) >= int(threshold)]
    out.sort(key=lambda c: (-int(c.get("share") or 0), -int(c.get("total") or 0)))
    return out


CSV_HEADER = ["Ссылка (кампания)", "Заявок", "С приметами",
              "Доля мусора, %", "Последняя заявка"]


def csv_rows(campaigns) -> list[list]:
    """Строки файла по кампаниям. ЧИСТАЯ.

    Доли, которой нет (заявок меньше MIN_FOR_SHARE), в файле тоже нет: в
    таблице ноль и пустая клетка читаются по-разному, и «0%» там, где мы
    ничего не знаем, — это ложь, по которой рекламщик примет решение.
    """
    out = []
    for c in (campaigns or ()):
        share = c.get("share")
        out.append([
            str(c.get("link_name") or ""),
            int(c.get("total") or 0),
            int(c.get("junk") or 0),
            "" if share is None else int(share),
            str(c.get("last_at") or ""),
        ])
    return out

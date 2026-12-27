"""Каталог по фото полки: магазин за минуты, а не за вечер (изобретение №11).

Боль. Запуск упирается в прайс: вбить руками три десятка позиций — работа на
вечер, и продавец бросает на половине. Фото прайс-листа мы читать уже умели, но
у большинства маленьких продавцов прайса нет вовсе — есть полка, витрина или
вешалка.

Исторический сценарий (сейчас распознавание фото и речи недоступно).
Продавец снимает полку. Зрячая модель перечисляет, ЧТО она видит —
только названия, без выдуманных цен. Позиции заводятся в прайс выключенными:
товар без цены не продаётся ни при каком стечении обстоятельств. Дальше
продавец наговаривает цены голосом — «медовик полторы тысячи, эклеры по сто» —
и названные позиции включаются.
Сейчас подтверждённый локальный движок отсутствует: фото не читаются,
сохраняется только явно введённый текст и ранее созданные позиции.

Границы, намеренно узкие:
  * модель НЕ придумывает цены: её просят назвать только предметы, а цену ставит
    человек. Всё, что осталось без цены, остаётся выключенным;
  * голос разбирается по УЖЕ заведённым названиям: мы не заводим товар со слуха,
    чтобы оговорка не превратилась в позицию прайса;
  * ничего не удаляем и не переписываем: уже существующий товар с тем же
    названием не трогаем вовсе;
  * сколько позиций распознали, столько и показываем — без «и ещё много»;
  * очередь «ждут цену» — это сами товары с пометкой `attributes.shelf`, без
    отдельной таблицы: нулевая цена и выключенность и есть очередь.
"""
from __future__ import annotations

import re

MAX_ITEMS = 40
NAME_MAX = 60
# Retained recognition contract for a future verified local vision engine.
VISION_HINT = (
    "это фото полки или витрины магазина. Перечисли ТОЛЬКО товары, которые видно, "
    "каждый с новой строки, одним коротким названием. Не пиши цены, не придумывай "
    "ничего, чего нет на фото, не добавляй пояснений")

_NUM_WORDS = {
    "два": 2, "две": 2, "три": 3, "четыре": 4, "пять": 5, "шесть": 6, "семь": 7,
    "восемь": 8, "девять": 9, "десять": 10, "одиннадцать": 11, "двенадцать": 12,
    "пятнадцать": 15, "двадцать": 20, "тридцать": 30, "сорок": 40, "пятьдесят": 50,
    "шестьдесят": 60, "семьдесят": 70, "восемьдесят": 80, "девяносто": 90,
    "сто": 100, "двести": 200, "триста": 300, "четыреста": 400, "пятьсот": 500,
    "шестьсот": 600, "семьсот": 700, "восемьсот": 800, "девятьсот": 900,
}
_WORD = re.compile(r"[a-zа-яёіїєґ]+|\d+", re.I)


def _number_at(words: list[str]) -> int | None:
    """Число из речи: «1500», «полторы тысячи», «сто пятьдесят». ЧИСТАЯ.

    None — числа не прозвучало: тогда цену не ставим вовсе, а не угадываем.
    """
    total = 0.0
    cur = 0.0
    seen = False
    for w in words:
        lw = w.lower()
        if lw.isdigit():
            return int(lw)
        if lw in ("полторы", "полтора"):
            cur += 1.5
            seen = True
            continue
        if lw.startswith("тысяч") or lw in ("тыс", "к"):
            total += (cur or 1) * 1000
            cur = 0.0
            seen = True
            continue
        val = _NUM_WORDS.get(lw)
        if val is None:
            if seen:
                break          # число кончилось — дальше снова слова
            continue
        seen = True
        cur += val
    total += cur
    return int(total) if seen and total > 0 else None


def names_from_description(text: str) -> list[str]:
    """Строки зрячей модели → названия товаров. ЧИСТАЯ.

    Цены из описания НЕ берём, даже если модель их написала: цену ставит
    человек. Числа в конце строки отбрасываются вместе с валютой.
    """
    out: list[str] = []
    for raw in (text or "").splitlines():
        line = " ".join(raw.split()).strip(" •*-—:;.")
        if not line or len(line) < 2:
            continue
        line = re.sub(r"[-—:]?\s*\d[\d\s.,]*\s*(руб\w*|грн\w*|₴|₽|\$|usd|eur|uah)?\.?$", "",
                      line, flags=re.I).strip(" -—:;.")
        if not line or len(line) < 2 or line.lower().startswith(("фото", "на фото", "изображен")):
            continue
        name = line[:NAME_MAX]
        if name.lower() in {o.lower() for o in out}:
            continue
        out.append(name)
        if len(out) >= MAX_ITEMS:
            break
    return out


def voice_prices(text: str, names: list[str]) -> dict[str, int]:
    """Расшифровка речи + известные названия → {название: копейки}. ЧИСТАЯ.

    Разбираем только по УЖЕ заведённым названиям: со слуха новых товаров не
    заводим, чтобы оговорка не стала позицией прайса.
    """
    said = (text or "").lower()
    if not said or not names:
        return {}
    spots: list[tuple[int, str]] = []
    for name in names:
        key = str(name or "").lower().strip()
        head = key.split()[0][:8] if key else ""
        if not head:
            continue
        at = said.find(head)
        if at >= 0:
            spots.append((at, name))
    spots.sort()
    out: dict[str, int] = {}
    for i, (at, name) in enumerate(spots):
        end = spots[i + 1][0] if i + 1 < len(spots) else len(said)
        words = _WORD.findall(said[at:end])
        value = _number_at(words)
        if value and value > 0:
            out[name] = int(value) * 100
    return out


# ── запись в прайс ──────────────────────────────────────────────────────────

PHOTO_UNAVAILABLE = ("Локальное распознавание фото полки недоступно; "
                     "внешняя передача фото запрещена.")


class ShelfPhotoUnavailable(RuntimeError):
    """Фото не распознано: подтверждённого локального зрения нет."""


async def read_shelf(data: bytes, owner_id: int) -> list[str]:
    """Не читать приватное фото, пока нет подтверждённого локального зрения."""
    raise ShelfPhotoUnavailable(PHOTO_UNAVAILABLE)


async def add_drafts(pool, persona_id: int, owner_id: int, names: list[str]) -> list[dict]:
    """Завести позиции БЕЗ цены и выключенными. Уже существующие не трогаем.

    Очередь «ждут цену» — это сами товары с пометкой `attributes.shelf`: нулевая
    цена и выключенность дают очередь без отдельной таблицы, а пометка не даёт
    спутать их с товаром, который владелец выключил сам.
    """
    out = []
    for name in names[:MAX_ITEMS]:
        clean = str(name or "").strip()[:NAME_MAX]
        if not clean:
            continue
        exists = await pool.fetchval(
            """SELECT 1 FROM bot_sales_products
                WHERE persona_id=$1 AND lower(name)=lower($2)""",
            int(persona_id), clean)
        if exists:
            continue
        pid = await pool.fetchval(
            """INSERT INTO bot_sales_products(persona_id, owner_id, name, price_cents,
                                              in_stock, is_active, attributes)
               VALUES($1,$2,$3,0,TRUE,FALSE,jsonb_build_object('shelf', true))
               RETURNING id""",
            int(persona_id), int(owner_id), clean)
        out.append({"id": int(pid), "name": clean})
    return out


async def waiting(pool, persona_id: int, limit: int = MAX_ITEMS) -> list[dict]:
    """Позиции с полки, которым продавец ещё не назвал цену."""
    rows = await pool.fetch(
        """SELECT id AS product_id, name FROM bot_sales_products
            WHERE persona_id=$1 AND NOT is_active AND price_cents = 0
              AND attributes->>'shelf' = 'true'
            ORDER BY id LIMIT $2""", int(persona_id), int(limit))
    return [dict(r) for r in rows]


async def apply_prices(pool, persona_id: int, prices: dict[str, int]) -> int:
    """Поставить названные цены и включить эти товары. Возвращает число позиций.

    Трогаем только позиции с полки, ждущие цену: товар, который владелец выключил
    сам, голосом не включается.
    """
    done = 0
    for name, cents in (prices or {}).items():
        if int(cents or 0) <= 0:
            continue
        row = await pool.fetchrow(
            """UPDATE bot_sales_products
                  SET price_cents=$3, is_active=TRUE,
                      attributes = attributes - 'shelf', updated_at=now()
                WHERE persona_id=$1 AND lower(name)=lower($2)
                  AND attributes->>'shelf' = 'true' AND NOT is_active
                RETURNING id""",
            int(persona_id), str(name), int(cents))
        if row:
            done += 1
    return done


def report(added: list[dict], waiting_now: list[dict]) -> str:
    """Что получилось (HTML). ЧИСТАЯ. Счёт честный, без «и ещё много»."""
    import html
    if not added and not waiting_now:
        return ("На фото не удалось разобрать товары. Снимите полку ближе, "
                "одним кадром — или пришлите прайс текстом.")
    out = []
    if added:
        out.append(f"📸 <b>С полки: {len(added)} позиций</b>")
        out += ["• " + html.escape(a["name"]) for a in added]
    if waiting_now:
        out += ["", f"Ждут цену: {len(waiting_now)}. Напишите цены текстом, например: "
                    "«медовик 1500, эклеры 100».",
                "Пока цены нет, товар выключен и не продаётся."]
    return "\n".join(out)

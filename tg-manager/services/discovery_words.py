"""Поиск по «Разделам» учится словам, которыми люди ищут функции.

РАЗРЫВ. Синонимы поиска (MODULE_KEYWORDS) пишут разработчики, а ищут люди
своими словами. Человек набрал «архив», ничего не нашёл, пролистал каталог и
открыл «Хранилище» — и следующий так же уйдёт ни с чем: связь «архив →
Хранилище» нигде не остаётся.

Механизм. Мини-апп запоминает неудачный поиск и, если человек в ближайшие
две минуты открыл плитку каталога, присылает пару «слово → плитка». Пара
пишется один раз на владельца. Свои пары работают у человека сразу; общими
слово становится, только когда ту же пару независимо прислали несколько
владельцев (WORD_MIN_OWNERS), так что случайное или личное слово к другим
не попадает. Плитки берутся из генома (functional_genome.json): привязать
слово к несуществующей функции нельзя.
"""
from __future__ import annotations

import functools
import json
import pathlib
import re

GENOME = pathlib.Path(__file__).resolve().parents[1] / "functional_genome.json"
WORD_MIN_OWNERS = 3
WORD_MAX_LEN = 40
_LETTER = re.compile(r"[a-zа-яё]", re.IGNORECASE)
_DIGIT = re.compile(r"\d")


def _call(onclick: str) -> str:
    """Тот же вид вызова, что у генома и мини-аппа: без пробелов и «;»."""
    return re.sub(r"\s+", "", onclick or "").rstrip(";")


@functools.lru_cache(maxsize=1)
def catalogue_entries() -> dict[str, str]:
    """Вызов плитки каталога → её название (из генома)."""
    try:
        data = json.loads(GENOME.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    out: dict[str, str] = {}
    for f in data.get("features", {}).values():
        if isinstance(f, dict) and f.get("kind") == "catalogue_tile" and f.get("entry"):
            out[_call(f["entry"])] = f.get("title", "")
    return out


def normalize_word(q: object) -> str | None:
    """Слово поиска в общем виде или None, если его хранить нельзя.

    Не храним то, что похоже на личные данные: адреса почты, @-имена,
    телефоны и номера (четыре цифры и больше), ссылки.
    """
    if not isinstance(q, str):
        return None
    w = " ".join(q.lower().split())
    if not (2 <= len(w) <= WORD_MAX_LEN) or not _LETTER.search(w):
        return None
    if "@" in w or "/" in w or len(_DIGIT.findall(w)) >= 4:
        return None
    return w


def validate(q: object, entry: object) -> tuple[str, str] | str:
    """(слово, вызов) или причина отказа по-русски."""
    w = normalize_word(q)
    if w is None:
        return "Это слово поиск не запоминает"
    if not isinstance(entry, str) or _call(entry) not in catalogue_entries():
        return "Такой плитки в каталоге нет"
    return w, _call(entry)


async def record(pool, owner_id: int, word: str, entry: str) -> bool:
    """Записать пару один раз на владельца. True — впервые."""
    row = await pool.fetchrow(
        "INSERT INTO discovery_words (owner_id, word, entry) VALUES ($1, $2, $3) "
        "ON CONFLICT DO NOTHING RETURNING owner_id",
        int(owner_id), word, entry)
    return row is not None


async def words_for(pool, owner_id: int) -> dict[str, list[str]]:
    """Вызов плитки → слова: свои пары и общие (от WORD_MIN_OWNERS владельцев)."""
    rows = await pool.fetch(
        "SELECT entry, word FROM discovery_words GROUP BY entry, word "
        "HAVING COUNT(*) >= $2 OR bool_or(owner_id = $1) "
        "ORDER BY entry, word LIMIT 2000",
        int(owner_id), WORD_MIN_OWNERS)
    known = catalogue_entries()
    out: dict[str, list[str]] = {}
    for r in rows:
        if r["entry"] in known:
            out.setdefault(r["entry"], []).append(r["word"])
    return out


async def report(pool, limit: int) -> dict:
    """Для админа: какими словами чаще всего ищут плитки, которых поиск не знал.

    top — первые limit пар по числу владельцев, total — сколько пар всего,
    чтобы экран мог сказать «показаны 20 из N».
    """
    rows = await pool.fetch(
        "SELECT word, entry, COUNT(*) AS owners, COUNT(*) OVER () AS total "
        "FROM discovery_words GROUP BY word, entry "
        "ORDER BY owners DESC, word LIMIT $1", int(limit))
    known = catalogue_entries()
    top = [{"word": r["word"], "title": known.get(r["entry"], ""), "owners": int(r["owners"]),
            "shared": int(r["owners"]) >= WORD_MIN_OWNERS}
           for r in rows if r["entry"] in known]
    return {"top": top, "total": int(rows[0]["total"]) if rows else 0}

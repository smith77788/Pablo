"""Лаборатория публикаций: проверка черновика и одобрение, привязанное к точному тексту.

Одобрение — это отпечаток текста И условий, для которых его читали (назначение, тема, язык). Изменилось
любое из них — отпечаток не совпадает, и текст не выйдет без нового одобрения.
"""
from __future__ import annotations

import re

from services.resource_farm import FARM_POST_MAX_CHARS, visible_text
from services.resource_lifecycle import genome

# Черновик лаборатории выходит в канал или группу фермы, а пост фермы — не длиннее
# FARM_POST_MAX_CHARS видимых символов (слово владельца 29.12.2026, повторено 01.01.2027).
TEXT_LIMIT = FARM_POST_MAX_CHARS
_SENTENCE = re.compile(r"[^.!?…\n]+[.!?…]*")
_CLAIM_RULES = (
    (re.compile(r"\d+(?:[.,]\d+)?\s?(?:%|процент|percent)", re.I), "доля"),
    (re.compile(r"\d[\d\s]*(?:[.,]\d+)?\s?(?:₽|руб|\$|€|₴|грн|долл|евро|млн|млрд|тыс)", re.I), "сумма или количество"),
    (re.compile(r"\b(?:19|20)\d{2}\b"), "дата"),
    (re.compile(r"по данным|согласно|исследовани|учёны|статистик|according to|study|research", re.I),
     "ссылка на источник"),
    (re.compile(r"гарантир|№\s?1\b|самый лучший|лучший в|единственный в|guarantee|the best", re.I), "обещание"),
)
_LINK = re.compile(r"https?://\S+", re.I)
_SPIN = re.compile(r"\{[^{}]*\|[^{}]*\}")
_CYRILLIC = {"ru", "uk"}


def _norm(text: str) -> str:
    return " ".join(re.sub(r"[^\w%№$€₽₴]+", " ", text.lower()).split())


def claims(text: str) -> list[dict]:
    """Проверяемые утверждения текста: каждое требует источника или слова владельца."""
    out, seen = [], set()
    for m in _SENTENCE.finditer(_LINK.sub(" ", text)):
        sentence = m.group().strip()
        kinds = [name for rule, name in _CLAIM_RULES if rule.search(sentence)]
        key = genome.digest({"claim": _norm(sentence)})[:16]
        if kinds and key not in seen:
            seen.add(key)
            out.append({"id": key, "text": sentence[:300], "kinds": kinds})
    return out


def context(values: dict) -> dict:
    return {k: values.get(k) for k in ("purpose", "topic", "language")}


def context_hash(values: dict) -> str:
    return genome.digest(context(values))


def approval_hash(text: str, values: dict) -> str:
    return genome.digest({"text": text, "context": context(values)})


def review(text: str, values: dict, proofs: dict[str, str], recent: list[str]) -> dict:
    """Замечания к черновику. blocking — без исправления одобрить нельзя."""
    issues: list[dict] = []

    def add(code: str, message: str, blocking: bool = True) -> None:
        issues.append({"code": code, "text": message, "blocking": blocking})

    body = text.strip()
    if not body:
        add("empty", "Текст пустой")
    shown = len(visible_text(body))
    if shown > TEXT_LIMIT:
        add("long", f"Пост фермы — до {TEXT_LIMIT} символов, сейчас {shown}. Сократите текст")
    if _SPIN.search(body):
        add("spin", "В тексте остались варианты {а|б}: читатель увидит скобки")
    found = claims(body)
    for c in found:
        c["proof"] = (proofs.get(c["id"]) or "").strip()
    open_claims = [c for c in found if not c["proof"]]
    if open_claims:
        add("claims", f"Утверждений без источника: {len(open_claims)}")
    letters = [ch for ch in body if ch.isalpha()]
    if letters:
        cyr = sum("\u0400" <= ch <= "\u04ff" for ch in letters) / len(letters)
        language = values.get("language", "ru")
        if (language in _CYRILLIC and cyr < 0.3) or (language not in _CYRILLIC and cyr > 0.3):
            add("language", f"Язык ресурса — {genome.LANGUAGES.get(language, language)}, текст на другом", False)
    head = _norm(body)[:120]
    if head and any(head[:80] == _norm(x)[:80] for x in recent if x):
        add("repeat", "Публикация с таким началом уже была")
    if values.get("purpose") == "archive":
        add("archive", "Ресурс на хранении не публикует")
    return {"issues": issues, "claims": found, "can_approve": not any(i["blocking"] for i in issues),
            "length": shown, "limit": TEXT_LIMIT}

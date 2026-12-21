"""Продавец без лишних токенов: ответить из базы и шаблонов, прежде чем звать модель.

ЗАЧЕМ. Каждая реплика клиента стоила вызов модели с длинным промптом: прайс,
база знаний, история. А заметная часть сообщений — «здравствуйте»,
«спасибо» и вопросы, на которые в базе знаний уже лежит точный ответ
владельца. Их можно ответить без модели: быстрее, бесплатно и ровно теми
словами, которые одобрил владелец.

Правила осторожные: если есть сомнение — отвечает модель, как раньше.
  • приветствие или благодарность целиком, без вопроса → шаблон;
  • короткий вопрос, который уверенно и однозначно совпал с одним ответом
    базы знаний → этот ответ;
  • при открытом заказе, передаче человеку или чём-то сложнее — модель.
Ещё модуль задаёт, сколько прайса и базы знаний класть в промпт: подбор под
вопрос уже идёт (sales_guard.rank_by_relevance), поэтому хвост каталога модели
не нужен.
"""
from __future__ import annotations

import re

PROMPT_PRODUCTS = 30   # позиций прайса в промпте (было 60): подбор под вопрос — сверху
PROMPT_FAQS = 15       # ответов базы знаний в промпте (было 40)
MAX_DIRECT_LEN = 160   # длиннее — это уже не один короткий вопрос

_CLEAN = re.compile(r"[^\wа-яё ]+", re.I)
_GREETING = re.compile(
    r"^(привет\w*|здравствуй\w*|здрасте|добр\w+ (утро|день|вечер|ночи)|доброго \w+|"
    r"хай|hello|hi|салют|приветики|ку)( (всем|вам|ребята|друзья))?$", re.I)
_THANKS = re.compile(
    r"^(спасибо|спс|благодарю|спасибки|thanks|thank you|thx|мерси)"
    r"( (большое|огромное|вам|за помощь|за ответ))*$", re.I)
_WORD = re.compile(r"[а-яёa-z0-9]+", re.I)


def _norm(text: str) -> str:
    return re.sub(r"\s+", " ", _CLEAN.sub(" ", (text or "").lower())).strip()


def small_talk(text: str) -> str | None:
    """'greeting' | 'thanks' | None — только если сообщение целиком такое. ЧИСТАЯ."""
    t = _norm(text)
    if not t or "?" in (text or ""):
        return None
    if _GREETING.match(t):
        return "greeting"
    if _THANKS.match(t):
        return "thanks"
    return None


def template_reply(kind: str, persona: dict, prefix: str = "") -> str:
    """Ответ на приветствие или благодарность. ЧИСТАЯ."""
    if kind == "thanks":
        return "Пожалуйста! Если появятся вопросы — пишите 🙂"
    greet = (persona.get("greeting") or "").strip()
    if greet:
        return greet
    head = prefix or "Здравствуйте"
    return f"{head}! Чем могу помочь?"


def _terms(text: str) -> set[str]:
    return {w for w in _WORD.findall((text or "").lower()) if len(w) >= 4}


def _hit(word: str, t: str) -> bool:
    if word in t:
        return True
    return (len(word) > 5 and word[:-1] in t) or (len(word) > 6 and word[:-2] in t)


def _score(faq: dict, t: str) -> tuple[float, int]:
    """(доля слов вопроса базы, найденных в тексте; число найденных ключевых слов)."""
    terms = _terms(faq.get("question") or "")
    cover = (sum(1 for w in terms if _hit(w, t)) / len(terms)) if len(terms) >= 2 else 0.0
    kws = [w.strip() for w in re.split(r"[,\n]+", (faq.get("keywords") or "").lower())
           if len(w.strip()) >= 3]
    return cover, sum(1 for w in kws if _hit(w, t))


def confident_faq(text: str, faqs: list[dict]) -> dict | None:
    """Ответ базы знаний, если вопрос клиента уверенно и однозначно про него. ЧИСТАЯ.

    Уверенно: вопрос короткий, в нём один вопрос, и либо 75% слов вопроса из
    базы нашлись в тексте, либо сработало ключевое слово и половина слов.
    Однозначно: второй по силе ответ заметно слабее. Иначе — None, отвечает
    модель."""
    raw = (text or "").strip()
    if not raw or len(raw) > MAX_DIRECT_LEN or raw.count("?") > 1:
        return None
    t = raw.lower()
    scored = []
    for f in faqs or []:
        if not f.get("is_active", True) or not (f.get("answer") or "").strip():
            continue
        cover, kw = _score(f, t)
        if cover >= 0.75 or (kw and cover >= 0.5):
            scored.append((cover + 0.25 * kw, f))
    if not scored:
        return None
    scored.sort(key=lambda x: -x[0])
    if len(scored) > 1 and scored[1][0] >= scored[0][0] - 0.25:
        return None
    return scored[0][1]


def answer_without_model(persona: dict, text: str, faqs: list[dict], *,
                         prefix: str = "", order_open: bool = False) -> tuple[str, str] | None:
    """(ответ, источник 'template'|'faq') или None — тогда отвечает модель. ЧИСТАЯ."""
    if order_open:
        return None
    kind = small_talk(text)
    if kind:
        return template_reply(kind, persona, prefix), "template"
    f = confident_faq(text, faqs)
    if f:
        return f["answer"].strip(), "faq"
    return None

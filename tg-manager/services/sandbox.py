"""Изобретение №28 «Песочница изменений».

Правку продавца — новое правило, новый запрет, другую длину ответа — обычно
выкатывают сразу в бой: на живых клиентах и сразу всем. Здесь правка сначала
**прогоняется на прошлых диалогах** и показывает, чего она коснулась бы, и
только потом применяется нажатием владельца.

Что здесь честно:

* правка **не сохраняется** до нажатия «Применить». До него она живёт в
  черновике и ни один клиент её не видит;
* показывается **настоящая разница промпта**: те самые строки, которые
  появятся у продавца и исчезнут из его инструкции, а не пересказ;
* на прошлых ответах считается ровно то, что можно посчитать: запрет слова и
  ограничение длины. Экран прямо говорит, что **как именно продавец ответит
  по-новому — посчитать нельзя**, и предлагает настоящий прогон на нескольких
  диалогах;
* прогон идёт **через ту же модель и тот же промпт**, что и боевой ответ, и
  показывает старый ответ рядом с новым. Он помечен числом диалогов: три — это
  три, а не сто;
* правку, из которой ничего не понято, песочница так и называет
  непроверяемой: её последствия она измерить не может;
* ни прогон, ни проверка ничего не отправляют клиентам.
"""
from __future__ import annotations

import json
import logging
import re
from html import escape
from typing import Any, Optional

log = logging.getLogger(__name__)

SETTING = "sandbox:%s"
FIELD = "guardrails"        # куда ложится правка словами
PAST = 100                  # на скольких прошлых ответах считаем
TRIAL = 3                   # сколько диалогов прогоняем через модель
EXAMPLES = 3
QUOTE_MAX = 200
CB = "sb:"
LOCAL_UNAVAILABLE = "Локальная модель недоступна; внешняя передача запрещена."
TRIAL_SCOPE_UNAVAILABLE = "Персона или история прогона не подтверждены."

# Правка «отвечай короче, 2 предложения» → ограничение длины.
_SENTENCES = re.compile(r"(\d+)\s*(?:предложен|фраз)", re.IGNORECASE)
_SHORT = ("короче", "покороче", "короткими", "кратко")
# Правка «не пиши “прилетит”», «без слова “отлично”» → запрет слов.
_BAN_HEAD = re.compile(
    r"(?:не\s+(?:пиши|говори|используй|употребляй)|без\s+слов\w*|убери|запрет\w*)",
    re.IGNORECASE)
_QUOTED = re.compile(r"[«\"'“”]([^«»\"'“”]{2,40})[»\"'“”]")
_EMOJI_WORDS = ("эмодзи", "смайл", "emoji")
# Эмодзи считаем по диапазонам, а не по списку: список всегда неполон.
_EMOJI = re.compile(
    "[\U0001F300-\U0001FAFF\U00002600-\U000027BF\U0001F1E6-\U0001F1FF\u2764\u2b50]")


def _history(raw: Any) -> list[dict]:
    hist = raw
    if isinstance(hist, str):
        try:
            hist = json.loads(hist or "[]")
        except ValueError:
            return []
    return [t for t in hist if isinstance(t, dict)] if isinstance(hist, list) else []


def _sentences(text: str) -> int:
    parts = [p for p in re.split(r"[.!?]+\s|\n+", str(text or "")) if p.strip()]
    return len(parts)


def understand(said: str) -> dict:
    """Правка словами → то, что в ней можно проверить на прошлых ответах.

    ЧИСТАЯ. Возвращает {kind, words, sentences}: kind — 'ban' (запрет слов),
    'emoji', 'length' или '' , если проверяемого в правке нет. Непонятое
    НЕ достраивается: правка всё равно применима, просто её последствия
    песочница измерить не может — и так и говорит.
    """
    low = " ".join(str(said or "").lower().replace("ё", "е").split())
    out: dict[str, Any] = {"kind": "", "words": [], "sentences": None}
    if not low:
        return out
    bans = _BAN_HEAD.search(low)
    if bans and any(w in low for w in _EMOJI_WORDS):
        out["kind"] = "emoji"
        return out
    if bans:
        words = [w.strip().lower() for w in _QUOTED.findall(str(said or ""))]
        words = [w for w in words if w]
        if words:
            out["kind"] = "ban"
            out["words"] = words
            return out
    m = _SENTENCES.search(low)
    if m and (any(w in low for w in _SHORT) or "не больше" in low or "до " in low):
        try:
            n = int(m.group(1))
        except ValueError:
            n = 0
        if 1 <= n <= 20:
            out["kind"] = "length"
            out["sentences"] = n
    return out


def hits(check: dict, reply: str) -> bool:
    """Задела бы правка этот прошлый ответ? ЧИСТАЯ."""
    text = str(reply or "")
    kind = check.get("kind")
    if kind == "ban":
        low = text.lower().replace("ё", "е")
        return any(w.replace("ё", "е") in low for w in check.get("words") or [])
    if kind == "emoji":
        return bool(_EMOJI.search(text))
    if kind == "length":
        limit = check.get("sentences") or 0
        return bool(limit) and _sentences(text) > limit
    return False


def touched(check: dict, replies: list[str]) -> dict:
    """Сколько прошлых ответов правка задела бы и примеры. ЧИСТАЯ."""
    found = [r for r in replies if hits(check, r)]
    return {"n": len(found), "of": len(replies), "examples": found[:EXAMPLES]}


async def persona_of(pool, owner_id: int) -> Optional[dict]:
    """Активная персона владельца; её инструкцию и правит песочница."""
    from services import bot_sales_persona as bsp
    personas = await bsp.list_personas(pool, int(owner_id))
    active = [p for p in personas if p.get("is_active")]
    return (active or personas or [None])[0]


def proposed(persona: dict, said: str) -> dict:
    """Персона с правкой. Оригинал НЕ меняется: правка живёт в копии."""
    after = dict(persona or {})
    current = str((persona or {}).get(FIELD) or "").strip()
    add = " ".join(str(said or "").split())
    after[FIELD] = (current + "\n" + add).strip() if current else add
    return after


def prompt_diff(before: dict, after: dict, products: list[dict] | None = None) -> dict:
    """Настоящая разница системного промпта: что появится и что исчезнет."""
    from services import bot_sales_persona as bsp
    was = bsp.build_system_prompt(before or {}, products or [])
    now = bsp.build_system_prompt(after or {}, products or [])
    old_lines = [ln for ln in was.splitlines() if ln.strip()]
    new_lines = [ln for ln in now.splitlines() if ln.strip()]
    return {"added": [ln for ln in new_lines if ln not in old_lines],
            "removed": [ln for ln in old_lines if ln not in new_lines]}


async def past_replies(pool, owner_id: int, limit: int = PAST) -> list[str]:
    """Последние ответы продавца в диалогах владельца."""
    rows = await pool.fetch(
        "SELECT history FROM bot_sales_dialogs WHERE owner_id=$1 "
        "ORDER BY last_at DESC LIMIT 60", int(owner_id))
    out: list[str] = []
    for row in rows:
        for turn in _history(dict(row).get("history")):
            if str(turn.get("role") or "").lower() != "assistant":
                continue
            text = str(turn.get("content") or "").strip()
            if text:
                out.append(text)
        if len(out) >= limit:
            break
    return out[:limit]


async def trial_persona(pool, owner_id: int, persona_id: int) -> Optional[dict]:
    """The trial must use the exact persona of this owner's displayed draft."""
    from services import bot_sales_persona as bsp
    persona = await bsp.get_persona(pool, int(persona_id))
    if (not persona or persona.get("owner_id") != int(owner_id)
            or persona.get("id") != int(persona_id)):
        return None
    return persona


async def trial_pairs(pool, owner_id: int, limit: int = TRIAL) -> list[dict]:
    """Настоящие пары владельца со следом области доступа; только локальный прогон."""
    uid = int(owner_id)
    rows = await pool.fetch(
        "SELECT id, owner_id, history FROM bot_sales_dialogs WHERE owner_id=$1 "
        "ORDER BY last_at DESC LIMIT 40", uid)
    pairs: list[dict] = []
    for row in rows:
        row = dict(row)
        if row.get("owner_id") != uid or type(row.get("id")) is not int or row["id"] <= 0:
            raise ValueError(TRIAL_SCOPE_UNAVAILABLE)
        hist = _history(row.get("history"))
        question, answer = "", ""
        for turn in reversed(hist):
            role = str(turn.get("role") or "").lower()
            content = str(turn.get("content") or "").strip()
            if not content:
                continue
            if role == "assistant" and not answer:
                answer = content
                continue
            if role == "user" and answer:
                question = content
                break
        if question and answer:
            pairs.append({"dialog_id": row["id"], "owner_id": uid,
                          "question": question, "was": answer})
        if len(pairs) >= limit:
            break
    return pairs


async def run_trial(persona: dict, pairs: list[dict], *, owner_id: int | None = None) -> dict:
    """Compare historic answers locally; never infer a public provenance.

    The raw old question and answer are returned only for the owner's local
    comparison. A manually supplied generic dict is also unverified input, not
    permission to send it to a third party.
    """
    from services import ai_gateway, bot_sales_persona as bsp
    result = {"pairs": [], "error": ""}
    if not isinstance(persona, dict):
        return {**result, "error": TRIAL_SCOPE_UNAVAILABLE}
    if owner_id is not None and (type(owner_id) is not int or owner_id <= 0
                                 or persona.get("owner_id") != owner_id):
        return {**result, "error": TRIAL_SCOPE_UNAVAILABLE}
    if not isinstance(pairs, list) or any(
            not isinstance(pair, dict)
            or not isinstance(pair.get("question"), str)
            or not isinstance(pair.get("was"), str)
            or ("dialog_id" in pair and
                (owner_id is None or pair.get("owner_id") != owner_id
                 or type(pair["dialog_id"]) is not int or pair["dialog_id"] <= 0))
            for pair in pairs):
        return {**result, "error": TRIAL_SCOPE_UNAVAILABLE}
    if not pairs:
        return result
    if ai_gateway.local_model_available() is not True:
        return {**result, "error": LOCAL_UNAVAILABLE}
    system = bsp.build_system_prompt(persona or {}, [])
    for pair in pairs:
        messages = [{"role": "system", "content": system},
                    {"role": "user", "content": pair["question"]}]
        try:
            txt, info = await bsp._run_completion(persona or {}, messages, force_local=True)
        except Exception:
            log.warning("sandbox: local trial unavailable")
            txt, info = None, {}
        if (not isinstance(info, dict) or info.get("privacy_blocked")
                or info.get("limited") or not isinstance(txt, str) or not txt.strip()):
            result["error"] = (LOCAL_UNAVAILABLE if isinstance(info, dict)
                               and info.get("privacy_blocked")
                               else "Локальная модель не вернула подтверждённый ответ.")
            break
        result["pairs"].append({"question": pair["question"], "was": pair["was"], "now": txt})
    return result


def _cut(text: str, limit: int = QUOTE_MAX) -> str:
    said = " ".join(str(text or "").split())
    return said if len(said) <= limit else said[:limit - 1] + "…"


def screen_text(said: str, check: dict, counted: dict | None,
                diff: dict | None, trial: dict | None = None) -> str:
    """Экран песочницы. Говорит ровно то, что проверено."""
    L = ["<b>🧪 Песочница: правка ещё не применена</b>", "",
         "Правка: <i>" + escape(_cut(said)) + "</i>", ""]
    added = (diff or {}).get("added") or []
    removed = (diff or {}).get("removed") or []
    if added or removed:
        L.append("<b>Что изменится в инструкции продавца</b>")
        for line in added[:5]:
            L.append("+ " + escape(_cut(line, 160)))
        for line in removed[:5]:
            L.append("− " + escape(_cut(line, 160)))
        L.append("")
    if check.get("kind") and counted:
        n, of = counted.get("n", 0), counted.get("of", 0)
        L.append(f"<b>Прошлые ответы</b>: правка задела бы {n} из последних {of}.")
        if not n and of:
            L.append("Ни одного — похоже, правка ничего не меняет в том, "
                     "как продавец уже отвечает.")
        for ex in counted.get("examples") or []:
            L.append("• <i>" + escape(_cut(ex, 160)) + "</i>")
        L.append("")
    else:
        L.append("<b>Прошлые ответы</b>: эту правку посчитать нельзя — она не о "
                 "запрете слова, эмодзи или длине ответа. Применить её можно, но "
                 "сколько ответов она задела бы, я не знаю.")
        L.append("")
    if trial is not None:
        if trial.get("error"):
            L.append("<b>Прогон на локальной модели</b> не вышел: "
                     + escape(_cut(trial["error"], 160)))
        elif trial.get("pairs"):
            L.append(f"<b>Прогон на {len(trial['pairs'])} диалогах</b> "
                     "(настоящие вопросы клиентов, ответы клиентам НЕ уходили):")
            for pair in trial["pairs"]:
                L.append("• <i>" + escape(_cut(pair["question"], 120)) + "</i>")
                L.append("  было: " + escape(_cut(pair["was"], 140)))
                L.append("  локальный ответ: " + escape(_cut(pair["now"], 140)))
        else:
            L.append("<b>Прогон</b>: прошлых диалогов с вопросом и ответом пока нет.")
        L.append("")
    L.append("Нажмите «Применить» — правка уйдёт в работу. Пока она ни на что "
             "не влияет.")
    return "\n".join(L)


def buttons(persona_id: int | None, trial_done: bool = False) -> list[list[dict]]:
    """Кнопки песочницы: прогон, применить, отменить."""
    if not persona_id:
        return []
    rows: list[list[dict]] = []
    if not trial_done:
        rows.append([{"text": f"🧪 Прогнать на {TRIAL} диалогах",
                      "callback_data": f"{CB}try:{int(persona_id)}"}])
    rows.append([{"text": "✅ Применить",
                  "callback_data": f"{CB}apply:{int(persona_id)}"}])
    rows.append([{"text": "✖️ Отменить правку",
                  "callback_data": f"{CB}drop:{int(persona_id)}"}])
    return rows


def parse_cb(data: str) -> tuple[str, int]:
    """'sb:apply:7' → ('apply', 7). ЧИСТАЯ."""
    raw = str(data or "")
    if not raw.startswith(CB):
        return "", 0
    parts = raw[len(CB):].split(":")
    if len(parts) != 2 or parts[0] not in ("try", "apply", "drop"):
        return "", 0
    try:
        return parts[0], int(parts[1])
    except ValueError:
        return "", 0


async def load(pool, owner_id: int) -> dict:
    """Черновик правки владельца. Пока он здесь — клиенты его не видят."""
    from database import db
    raw = await db.get_platform_setting(pool, SETTING % int(owner_id))
    if not raw:
        return {}
    try:
        data = json.loads(raw)
    except ValueError:
        return {}
    return data if isinstance(data, dict) else {}


async def save(pool, owner_id: int, draft: dict) -> None:
    from database import db
    await db.set_platform_setting(pool, SETTING % int(owner_id),
                                 json.dumps(draft, ensure_ascii=False))


async def drop(pool, owner_id: int) -> None:
    from database import db
    await db.set_platform_setting(pool, SETTING % int(owner_id), "")


async def stage(pool, owner_id: int, said: str) -> dict:
    """Правка в черновик + всё, что о ней можно узнать, НЕ применяя её."""
    persona = await persona_of(pool, int(owner_id))
    if not persona:
        return {"persona": None, "said": said}
    after = proposed(persona, said)
    check = understand(said)
    counted = None
    if check.get("kind"):
        counted = touched(check, await past_replies(pool, int(owner_id)))
    diff = prompt_diff(persona, after, [])
    await save(pool, int(owner_id), {"persona_id": int(persona["id"]),
                                     "said": " ".join(str(said or "").split())})
    return {"persona": persona, "after": after, "said": said, "check": check,
            "counted": counted, "diff": diff}


async def apply(pool, owner_id: int, persona_id: int) -> bool:
    """Применить правку из черновика. Только своя персона, только своя правка."""
    from services import bot_sales_persona as bsp
    draft = await load(pool, int(owner_id))
    if not draft or int(draft.get("persona_id") or 0) != int(persona_id):
        return False
    persona = await bsp.get_persona(pool, int(persona_id))
    if not persona or int(persona.get("owner_id") or 0) != int(owner_id):
        return False
    after = proposed(persona, draft.get("said") or "")
    await bsp.update_persona(pool, int(persona_id), int(owner_id),
                             **{FIELD: after[FIELD]})
    await drop(pool, int(owner_id))
    return True

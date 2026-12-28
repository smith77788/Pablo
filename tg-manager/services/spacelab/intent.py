"""Намерение словами → проект, где у каждого компонента есть причина.

Сборщик без ИИ и без случайности: одно описание всегда даёт один проект.
Каждый компонент помнит слова владельца, из которых он появился, либо
компонент, которому он понадобился. Непонятые куски описания возвращаются
владельцу, а не теряются; исключённое явно («без вакансий») не добавляется,
даже если его требуют другие части, — вместо этого показано противоречие.
"""
from __future__ import annotations

import re
from typing import Any

from services import community_i18n as ci
from services.spacelab import check
from services.spacelab import model as md
from services.spacelab import registry as rg

MIN_TEXT, MAX_TEXT = 10, 3000
_NEG = re.compile(r"\b(?:без|нет|никак\w+|не нуж\w+|не надо|кроме|исключ\w+|запре[тщ]\w*)\b", re.I)
# «отзывы и вакансии не нужны»: отрицание стоит после, до ближайшего знака.
_NEG_AFTER = re.compile(r"^(?:\s+[\w-]+){0,4}?\s+(?:не\s+(?:нуж\w+|надо|будет)|запрещ\w+)\b", re.I)
# Отрицание действует до конца предложения или до слова, которое начинает новое желание.
_NEG_END = re.compile(r"[.;:!?\n]|\b(?:но|нуж(?:ен|на|но|ны)|хочу|есть|добав\w*|сделай\w*|плюс|также|зато|с)\b", re.I)
_LIMIT = re.compile(r"(?:не больше|не более|до|максимум)\s+(\d{1,2})\s+(?:раздел|тем)\w*", re.I)

# Пожелания к защите и правам: (выражение, правки, что понято)
_WISHES: tuple[tuple[str, tuple[tuple[str, str, Any], ...], str], ...] = (
    (r"спам\w*|реклам\w*", (("guard", "captcha", True), ("guard", "antispam_forward", True), ("guard", "antiflood", True)),
     "защита от спама"),
    (r"ссыл(?:ок|ки|кам\w*)", (("guard", "antispam_links", True),), "запрет ссылок"),
    (r"флуд\w*|оффтоп\w*", (("guard", "antiflood", True),), "защита от флуда"),
    (r"бот(?:ов|ы)\b", (("guard", "captcha", True),), "проверка новичков"),
    (r"голосов\w*", (("access", "can_send_voice_notes", False),), "запрет голосовых"),
    (r"опрос\w*", (("access", "can_send_polls", False),), "запрет опросов"),
    (r"стикер\w*|гифок|gif", (("access", "can_send_other_messages", False),), "запрет стикеров"),
)
_CLOSED = re.compile(r"\b(?:закрыт\w+|приватн\w+|частн\w+)\s+(?:клуб\w*|сообществ\w*|групп\w*|чат\w*)", re.I)
_STOP = set("и а но в во на с со для о об от до по из к у же бы ли что это как где чтобы или также ещё еще нужен нужна "
            "нужно нужны хочу есть будет будут должен должна должно быть раздел раздела разделы разделов тема темы тем "
            "сообщество сообщества группа группы клуб чат телеграм telegram наш наша мой моя свой свои они мы я "
            "не больше более максимум без пожалуйста сделай сделать создай создать можно людей люди человек".split())


def _clauses(text: str) -> list[tuple[int, int]]:
    out, start = [], 0
    for m in re.finditer(r"[.,;:!?\n()]+|\s+(?:и|а также|но)\s+", text):
        out.append((start, m.start()))
        start = m.end()
    return [(a, b) for a, b in [*out, (start, len(text))] if text[a:b].strip()]


def _negated(text: str, a: int, b: int) -> bool:
    if _NEG_AFTER.match(text[b:b + 80]):
        return True
    for m in _NEG.finditer(text, 0, a):
        tail = text[m.end():a]
        if m.group(0).lower().startswith("не ") and "," in tail:
            continue                      # «вакансии не нужны, кейсы»: отрицание смотрит назад
        if not _NEG_END.search(tail) and not (m.group(0).lower().startswith("не ") and _is_after(text, m.start())):
            return True
    return False


def _is_after(text: str, pos: int) -> bool:
    """«X не нужны»: слово перед «не» уже отвечает за отрицание."""
    left = re.split(r"[.,;:!?\n]", text[:pos])[-1].strip()
    return bool(left)


def _title(text: str) -> str:
    m = re.search(r"[«\"“]([^»\"”]{2,60})[»\"”]", text)
    if m:
        return m.group(1).strip()
    first = re.split(r"[.,;:!?\n]", text.strip())[0]
    first = re.sub(r"^(?:я\s+)?(?:хочу|нужн\w+|сделай\w*|создай\w*|создать|сделать|мне)\s+(?:создать\s+|сделать\s+)?", "",
                   first, flags=re.I)
    words = first.split()
    cut = words[:7]
    while cut and cut[-1].lower() in _STOP:
        cut.pop()
    t = " ".join(cut) or "Моё сообщество"
    return (t[0].upper() + t[1:])[:60]


def _where(text: str, a: int, b: int) -> str:
    """Кусок описания вокруг найденного слова — его и показываем как причину."""
    for x, y in _clauses(text):
        if x <= a < y:
            return text[x:max(y, b)].strip()[:160]
    return text[a:b]


# Своя тема — короткое название, а не действие («соседи помогают»), не признак
# («дружелюбный») и не пожелание к настройкам («строгая модерация», «фото»).
_VERB = re.compile(r"\b(?!как|вкус|цен|мат|чат|сад)\w{2,}(?:ют|ут|ат|ят|ет|ёт|ит|им|ем|ать|ять|ить|еть|уть|ться|тся|емся|имся)\b", re.I)
_NOT_TOPIC = re.compile(r"спам|реклам|флуд|оффтоп|ссыл|запре[щт]|модерац|модератор|строг|фото|видео|язык|стил[ьея]|дизайн|оформлен|участник|уютн|атмосфер|"
                        r"^(?:раз|кажд|по|без|не|очень|чтоб|если|когда|только|всё|все|бесплатн|платн)\b", re.I)
_ADJ = re.compile(r"^\w+(?:ый|ий|ой|ая|яя|ое|ее|ые|ие)$", re.I)
MAX_OWN = 12


def _short_name(raw: str, most: int) -> str:
    """Слова владельца, если их можно поставить названием раздела, иначе пусто."""
    name = re.sub(r"^(?:(?:и|а|ещё|еще|также|плюс|есть|где|раздел\w*|тем[аы]|про|хочу|нужн\w+)\s+)+", "", raw.strip(), flags=re.I)
    name = re.sub(r"\s+(?:раздел|тема|чат)$", "", name, flags=re.I).strip(" -—«»\"")
    words = name.split()
    if not 1 <= len(words) <= most or not 3 <= len(name) <= 48 or _NOT_TOPIC.search(name) or _VERB.search(name):
        return ""
    if name.isdigit() or (len(words) == 1 and _ADJ.match(name)):
        return ""
    return name[0].upper() + name[1:]


def _own_topics(space: dict[str, Any], text: str, used: list[tuple[int, int]]) -> None:
    """Перечисленное владельцем, но не похожее на известные разделы, — его собственные темы."""
    limit = space["meta"]["max_sections"]
    n = 0
    for a, b in _clauses(text)[1:]:
        if n >= MAX_OWN or any(x < b and a < y for x, y in used):
            continue
        name = _short_name(text[a:b], 5)
        if not name or _negated(text, a, b):
            continue
        # Общий чат добавится сам, поэтому место под него оставляем.
        if limit and len(md.children(space, "section")) + 1 >= limit:
            break
        n += 1
        used.append((a, b))
        space["nodes"][f"s:own_{n}"] = check.section_node("topic", f"own_{n}", 50.0 + n, "intent", f"ваша тема: «{text[a:b].strip()}»")
        space["nodes"][f"s:own_{n}"].update(title=name, purpose=f"Обсуждаем: {name[0].lower() + name[1:]}.")


def compile_text(text: str, lang: str = "") -> dict[str, Any]:
    """→ {space, unclear, conflicts, assumed}. Ничего не сохраняет."""
    text = (text or "").replace("\x00", "").strip()
    if len(text) < MIN_TEXT:
        raise md.SpaceError("Опишите подробнее: для кого сообщество и что люди будут в нём делать")
    if len(text) > MAX_TEXT:
        raise md.SpaceError(f"Описание длиннее {MAX_TEXT} знаков")
    space = md.blank("community", _title(text))
    space["meta"]["goal"] = text
    space["meta"]["lang"] = ci.norm_lang(lang, ci.DEFAULT_LANG)
    nodes = space["nodes"]
    used: list[tuple[int, int]] = []
    found: dict[str, tuple[int, str]] = {}
    banned: dict[str, str] = {}
    roles: dict[str, tuple[int, str]] = {}
    m = _LIMIT.search(text)
    if m:
        space["meta"]["max_sections"] = int(m.group(1))
        used.append(m.span())
    # Длинное совпадение важнее короткого: «частые вопросы» — не «вопросы».
    hits: list[tuple[int, int, str]] = []
    for key, f in rg.FUNCS.items():
        if f.stems:
            hits += [(x.start(), x.end(), key) for x in re.finditer(rf"\b(?:{f.stems})", text, re.I)]
    hits.sort(key=lambda h: (h[0] - h[1], h[0]))
    taken: list[tuple[int, int]] = []
    for a, b, key in hits:
        if any(a < y and x < b for x, y in taken):
            continue
        taken.append((a, b))
        used.append((a, b))
        # «разборы проектов»: второе слово поясняет первое, это не отдельный раздел.
        if any(y < a and not text[y:a].strip() for _, y, _ in hits) and not key == "chat":
            continue
        if _negated(text, a, b):
            banned.setdefault(key, _where(text, a, b))
        elif key not in found or a < found[key][0]:
            found[key] = (a, _where(text, a, b))
    for key in list(banned):
        found.pop(key, None)
    for key, p in rg.PERSONAS.items():
        x = re.search(rf"\b(?:{p.stems})", text, re.I)
        if x and not any(x.start() < y and s < x.end() for s, y in taken):
            used.append(x.span())
            if not _negated(text, *x.span()):
                roles[key] = (x.start(), _where(text, *x.span()))
    for pat, sets, label in _WISHES:
        x = re.search(rf"\b(?:{pat})", text, re.I)
        if x and _negated(text, *x.span()):
            used.append(x.span())
            for nid, field, value in sets:
                nodes[nid][field] = value
                nodes[nid]["why"] = {"src": "intent", "text": f"{label}: «{_where(text, *x.span())}»"}
    x = _CLOSED.search(text)
    if x:
        used.append(x.span())
        nodes["access"]["can_invite_users"] = False
        nodes["access"]["why"] = {"src": "intent", "text": f"вход только по приглашению владельца: «{x.group(0)}»"}
    roles.setdefault("newcomer", (-1, ""))

    order = sorted(found, key=lambda k: found[k][0])
    lead = [k for k in ("rules", "news") if k in order]
    first = (_clauses(text) or [(0, 0)])[0][1]      # первый кусок — о чём сообщество, а не раздел
    taken_names: set[str] = set()
    if "chat" in order:
        order.remove("chat")
        order.append("chat")
    for pos, key in enumerate(lead + [k for k in order if k not in lead], 1):
        skey = "hq" if key == "rules" else key
        nodes[f"s:{skey}"] = check.section_node(key, skey, float(pos), "intent", f"«{found[key][1]}»")
        # Называем раздел словами владельца: «барахолка», а не «Предложения».
        own = "" if key in ("rules", "chat") or found[key][0] < first else _short_name(found[key][1], 3)
        if own and own.lower() not in taken_names:
            nodes[f"s:{skey}"]["title"] = own
            taken_names.add(own.lower())
    for i, (key, (_, quote)) in enumerate(sorted(roles.items(), key=lambda r: r[1][0]), 1):
        why = {"src": "intent", "text": f"«{quote}»"} if quote else \
            {"src": "derived", "text": "новички есть в любом сообществе"}
        nodes[f"r:{key}"] = md.make_node("persona", key=key, pos=float(i), why=why, role=key)
    _own_topics(space, text, used)
    conflicts = _close(space, banned)
    title = space["meta"]["title"]
    nodes["group"]["title"] = title
    nodes["group"]["description"] = re.sub(r"\s+", " ", text)[:255]
    nodes["rules"]["text"] = check.default_rules(space)
    nodes["welcome"]["text"] = check.default_welcome(space)
    for nid, note in (("group", "название и описание взяты из ваших слов"), ("rules", "короткие правила — отредактируйте под себя"),
                      ("welcome", "приветствие ведёт к навигации"), ("nav", "чтобы раздел находился в два нажатия"),
                      ("commands", "через команды подают заявки")):
        nodes[nid]["why"] = {"src": "derived", "text": note}
    for nid in ("guard", "access"):
        if nodes[nid]["why"]["src"] == "owner":
            nodes[nid]["why"] = {"src": "derived", "text": "обычные настройки, вы о них не писали"}
    space = md.validate(space)
    return {"space": space, "unclear": _unclear(text, used), "conflicts": conflicts,
            "assumed": [{"id": i, "title": md.node_title(space, i), "why": n["why"]["text"]}
                        for i, n in space["nodes"].items() if n["why"]["src"] == "derived" and n["type"] in ("section", "persona")]}


def _close(space: dict[str, Any], banned: dict[str, str]) -> list[dict[str, str]]:
    """Замкнуть потребности: добавить недостающих поставщиков, пока есть что закрывать."""
    conflicts: list[dict[str, str]] = []
    told: set[tuple[str, str]] = set()
    if not any(n["general"] for _, n in check.live_sections(space)) and "chat" not in banned:
        op = check.add_section_op(space, "chat", "derived", "общий раздел в Telegram есть всегда")
        space["nodes"][op["id"]] = op["node"]
    for _ in range(len(rg.CAPS)):
        wants = [(f"роли «{rg.PERSONAS[n['role']].title}»", c) for _, n in md.children(space, "persona")
                 for c in rg.PERSONAS[n["role"]].goals]
        wants += [(f"разделу «{n['title']}»", c) for _, n in check.live_sections(space) for c in rg.FUNCS[n["func"]].needs]
        # Правила текстом появятся всегда; их раздел отдельно не навязываем.
        gap = next(((who, c) for who, c in wants if c != "rules" and not check.providers(space, c) and (who, c) not in told), None)
        if not gap:
            break
        who, cap = gap
        givers = [k for k, f in rg.FUNCS.items() if cap in f.gives and k != "topic"]
        ok = next((k for k in givers if k not in banned), None)
        if ok:
            op = check.add_section_op(space, ok, "derived", f"нужен {who}: {rg.CAPS[cap]}")
            space["nodes"][op["id"]] = op["node"]
        else:
            told.add(gap)
            conflicts.append({"title": f"Нужно {who}: {rg.CAPS[cap]}",
                              "why": f"Но вы это исключили: «{banned[givers[0]]}». Раздел не добавлен — решите, что важнее."})
    return conflicts


def _unclear(text: str, used: list[tuple[int, int]]) -> list[str]:
    """Куски описания, из которых ничего не получилось. Первый — о чём сообщество."""
    out = []
    for n, (a, b) in enumerate(_clauses(text)):
        if n == 0 or any(x < b and a < y for x, y in used):
            continue
        words = [w for w in re.findall(r"[\w-]+", text[a:b].lower()) if w not in _STOP and len(w) > 2 and not w.isdigit()]
        if words:
            out.append(text[a:b].strip()[:160])
    return out[:20]

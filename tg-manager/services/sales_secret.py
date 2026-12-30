"""Тайные намерения: бот знает, чего хочет каждый, и открывает только совпадение.

ЗАЧЕМ. Часть договорённостей не случается, потому что опасен сам вопрос: «мне
дорого» стыдно, «пойду, только если пойдёт Аня» неловко, «хочу продать долю»
портит отношения. Посредник, которому каждый говорит лично, снимает это. Круг
запускает кто угодно, в любом чате, через @бот:

  • «тихо ужин: пицца 800, суши 1500» — ТИХОЕ СОГЛАСИЕ. Каждый лично отмечает,
    что нельзя и какой у него потолок. Чат видит один вариант, который подошёл всем.
  • «если поход в субботу» — РЕШАТЕЛЬ «ЕСЛИ». Каждый лично ставит условие: «если
    нас будет трое», «если пойдёт Аня». Бот находит наибольший состав, в котором
    выполнены условия всех сразу, и называет только его.
  • «тайно» — ТАЙНОЕ СОВПАДЕНИЕ. Каждый лично говорит, чего хотел бы и с кем из
    круга. Узнают только двое и только если захотели оба.

ЧТО ДЕРЖИТ КОД.
* В чат уходит число ответивших, и ничего больше: ни промежуточных итогов (по
  разнице между ними видно, чей ответ всё изменил), ни причин отказа.
* «Тихо» и «если» подводятся один раз и не меньше чем по трём ответам: по двум
  каждый вычислил бы второго.
* Ответы в базе зашифрованы и удаляются, как только круг закрыт.
* «Тайно»: не больше трёх желаний на круг и назад их не взять. Перебрать все,
  чтобы выведать чужое, нельзя, а совпавшее желание второй увидит как ваше.
* Бот пишет лично только тем, кто сам открыл его и ответил.
"""
from __future__ import annotations

import html
import json
import logging
import re
import secrets
from typing import Optional

log = logging.getLogger(__name__)

START = "sr-"
CARD_CALLBACK = "src:"
CALLBACK_PREFIX = "sr:"
RESULT_PREFIX = "sr-"
MIN_PEOPLE = 3
MAX_OPTIONS = 8
MAX_WISHES = 3
MAX_CARDS = 10
HOURS = {"choice": 24, "if": 72, "match": 168}
OPEN_PER_PERSON = 20

# Желание → с каким желанием второго оно сходится.
WISHES = {
    "work": ("Делать дело вместе", "work"),
    "sell": ("Продать свою долю", "buy"),
    "buy": ("Купить чужую долю", "sell"),
    "end": ("Мирно закончить общее дело", "end"),
    "swap": ("Поменяться: сменой, местом, вещью", "swap"),
    "lend": ("Дать взаймы", "borrow"),
    "borrow": ("Взять взаймы", "lend"),
    "peace": ("Помириться", "peace"),
    "meet": ("Встретиться вдвоём", "meet"),
}


# ── Решение: ЧИСТЫЕ функции ──────────────────────────────────────────────────

def fits(option: dict, answers: list[dict]) -> bool:
    price = option.get("price")
    return all(option["n"] not in a.get("no", []) and (
        price is None or a.get("max") is None or price <= a["max"]) for a in answers)


def solve_choice(options: list[dict], answers: list[dict]) -> Optional[dict]:
    """Вариант, который подошёл всем: сперва больше «хочу», потом дешевле. ЧИСТАЯ."""
    good = [o for o in options if fits(o, answers)]
    if not good:
        return None
    return min(good, key=lambda o: (-sum(o["n"] in a.get("yes", []) for a in answers),
                                    o.get("price") or 0, o["n"]))


def solve_if(answers: dict[int, dict]) -> set[int]:
    """Наибольший состав, где условия каждого выполнены. ЧИСТАЯ.

    Условия только «не меньше» и «вместе с»: чем больше людей, тем легче им
    выполниться. Поэтому наибольший состав один, и его находит простое
    вычёркивание тех, чьё условие не сошлось, пока вычёркивать некого."""
    team = {i for i, a in answers.items() if not a.get("out")}
    while True:
        keep = {i for i in team if len(team) >= int(answers[i].get("min") or 1)
                and set(answers[i].get("with", [])) <= team}
        if keep == team:
            return team if len(team) >= 2 else set()
        team = keep


def matches_for(me: int, answers: dict[int, dict]) -> list[tuple[int, str]]:
    """(человек, моё желание), где второй захотел ответного. ЧИСТАЯ."""
    out = []
    for other, wish in answers.get(me, {}).get("wishes", []):
        want = [me, WISHES[wish][1]] if wish in WISHES else None
        if want in answers.get(other, {}).get("wishes", []):
            out.append((other, wish))
    return out


# ── Запуск словами ───────────────────────────────────────────────────────────

def _clip(s: str, n: int) -> str:
    return " ".join((s or "").split())[:n]


def _options(raw: str) -> list[dict]:
    out: list[dict] = []
    for part in re.split(r"[,;\n]", raw):
        m = re.fullmatch(r"(.*?)(?:[\s—–-]+(\d{1,3}(?: \d{3})+|\d{1,9})\s*(?:₽|р\.?|руб\w*|\$|€|₴|грн\w*|₸)?)?", part.strip())
        name = _clip(m.group(1) if m else part, 40)
        if name and all(o["name"].casefold() != name.casefold() for o in out):
            price = int(m.group(2).replace(" ", "")) if m and m.group(2) else None
            out.append({"n": len(out), "name": name, "price": price})
    return out[:MAX_OPTIONS]


def parse(query: str) -> Optional[dict]:
    """Запрос «@бот …» → {kind, title, options}; hint — чего не хватает. ЧИСТАЯ."""
    q = (query or "").strip()
    m = re.match(r"(тихо|если|тайно)(?:[\s:,]+|$)", q, re.I)
    if not m:
        return None
    word, rest = m.group(1).lower(), q[m.end():].strip()
    if word == "тайно":
        return {"kind": "match", "title": _clip(rest, 80) or "Чего вы хотите, но не скажете вслух", "options": []}
    if word == "если":
        if len(rest) < 3:
            return {"kind": "if", "hint": "Допишите, что затеваете: «если поход в субботу»"}
        return {"kind": "if", "title": _clip(rest, 80), "options": []}
    title, _, tail = rest.partition(":")
    opts = _options(tail)
    if not title.strip() or len(opts) < 2:
        return {"kind": "choice", "hint": "Допишите варианты: «тихо ужин: пицца 800, суши 1500»"}
    return {"kind": "choice", "title": _clip(title, 80), "options": opts}


# ── Тексты ───────────────────────────────────────────────────────────────────

def _num(n: int) -> str:
    return f"{n:,}".replace(",", " ")


def _opt(o: dict) -> str:
    return o["name"] + (f" — {_num(o['price'])}" if o.get("price") is not None else "")


def card_text(r: dict) -> str:
    """Карточка в чате: вопрос, правило и сколько ответили. ЧИСТАЯ."""
    t, n = html.escape(r["title"]), int(r["answered"])
    if r["kind"] == "match":
        return (f"🤐 <b>Тайное совпадение</b>\n{t}\n\nСкажите боту лично, чего хотели бы и с кем из участников. "
                "Узнаете только вы двое и только если захотели оба. Больше никто, даже этот чат."
                + ("\n\n⏳ Круг закрыт." if r["status"] != "open" else f"\n\nВ круге: {n}"))
    if r["status"] != "open":
        res = r.get("result") or {}
        if r["kind"] == "choice":
            tail = (f"✅ Подходит всем: <b>{html.escape(_opt(res['option']))}</b>" if res.get("option")
                    else "Варианта, который подошёл бы всем, среди этих нет. Попробуйте другие.")
        else:
            tail = (f"✅ Сошлось: <b>{html.escape(', '.join(res['names']))}</b>" if res.get("names")
                    else "Пока не складывается: условия не сошлись.")
        if res.get("few"):
            tail = "⏳ Время вышло: ответили меньше трёх, поэтому итога нет."
        return f"🤫 <b>{t}</b>\n\n{tail}\n\n<i>Кто что ответил, не узнает никто: ответы удалены.</i>"
    if r["kind"] == "choice":
        rule = ("Лично боту отметьте, что вам не подходит и какой у вас потолок. Чат увидит только вариант, "
                "который устроил всех.")
        body = "\n".join("• " + html.escape(_opt(o)) for o in r["options"]) + "\n\n"
    else:
        rule = ("Лично боту поставьте условие: «если нас будет трое», «если пойдёт Аня». Бот найдёт состав, "
                "где сошлись условия каждого.")
        body = ""
    return f"🤫 <b>{t}</b>\n{body}{rule}\n\nОтветили: {n}" + (f" (итог — от {MIN_PEOPLE})" if n < MIN_PEOPLE else "")


def card_buttons(r: dict) -> list[list[dict]]:
    if r["status"] != "open":
        return [[{"text": "🤫 Спросить так же у своих", "switch": {"choice": "тихо ", "if": "если ", "match": "тайно"}[r["kind"]]}]]
    return [[{"text": "🤐 Сказать боту" if r["kind"] == "match" else "🤫 Ответить тайно",
              "callback": f"{CARD_CALLBACK}{r['token']}"}]]


def private_view(r: dict, me: dict, people: list[dict]) -> tuple[str, list[list[dict]]]:
    """Личный экран: (текст, кнопки). ЧИСТАЯ. people — [{id, name}] круга без меня."""
    a, tok, rows = me["body"], r["token"], []
    title = html.escape(r["title"])
    if r["status"] != "open":
        return card_text(r), []

    def cb(action: str, arg="") -> str:
        return f"{CALLBACK_PREFIX}{action}:{tok}" + (f":{arg}" if arg != "" else "")
    if r["kind"] == "choice":
        for o in r["options"]:
            mark = "❤️" if o["n"] in a.get("yes", []) else "🚫" if o["n"] in a.get("no", []) else "👌"
            rows.append([{"text": f"{mark} {_opt(o)}", "callback": cb("o", o["n"])}])
        prices = sorted({o["price"] for o in r["options"] if o.get("price") is not None})
        if prices:
            lim = a.get("max")
            row = [{"text": ("✅ " if lim == p else "") + f"до {_num(p)}", "callback": cb("b", p)} for p in prices]
            rows += [row[i:i + 3] for i in range(0, len(row), 3)]
            rows.append([{"text": ("✅ " if lim is None else "") + "Цена не важна", "callback": cb("b", "x")}])
        text = (f"🤫 <b>{title}</b>\n\nНажимайте на вариант: 👌 согласен, ❤️ хочу, 🚫 не подходит."
                + ("\nНиже — ваш потолок цены." if prices else ""))
    elif r["kind"] == "if":
        k = int(a.get("min") or 1)
        rows.append([{"text": ("✅ " if k == 1 and not a.get("out") else "") + "Я в деле без условий", "callback": cb("n", 1)}])
        row = [{"text": ("✅ " if k == n and not a.get("out") else "") + f"если нас от {n}", "callback": cb("n", n)}
               for n in (3, 4, 5, 6, 8, 10)]
        rows += [row[:3], row[3:]]
        for p in people[:20]:
            on = p["id"] in a.get("with", []) and not a.get("out")
            rows.append([{"text": ("✅ " if on else "") + f"только если {p['name']}", "callback": cb("w", p["id"])}])
        rows.append([{"text": ("✅ " if a.get("out") else "") + "Не смогу", "callback": cb("x")}])
        text = (f"🤫 <b>{title}</b>\n\nВыберите своё условие. Можно и число людей, и конкретного человека."
                + ("" if people else "\nКогда ответят другие, здесь появятся их имена."))
    else:
        done = a.get("wishes", [])
        names = {p["id"]: p["name"] for p in people}
        text = (f"🤐 <b>{title}</b>\n\nС кем и чего вы хотели бы? Не больше {MAX_WISHES} желаний, назад их не взять. "
                "Человек узнает о вашем, только если сам захотел ответного.\n\n"
                + ("\n".join(f"• {html.escape(names.get(i, 'участник'))}: {WISHES[w][0].lower()}" for i, w in done)
                   or "Пока вы ничего не выбрали.")
                + ("" if people else "\n\nВ круге пока только вы. Имена появятся, когда откроют бота другие."))
        if len(done) < MAX_WISHES:
            rows += [[{"text": f"👤 {p['name']}", "callback": cb("p", p["id"])}] for p in people[:40]]
        return text, rows + [[{"text": "🔄 Обновить список", "callback": cb("r")}]]
    if me["done"]:
        text += "\n\n✅ Ответ принят. До итога его можно поменять."
    rows.append([{"text": "✅ Готово" if not me["done"] else "💾 Сохранено", "callback": cb("d")}])
    if int(me["user_id"]) == int(r["creator_id"]) and int(r["answered"]) >= MIN_PEOPLE:
        rows.append([{"text": "🏁 Подвести итог", "callback": cb("c")}])
    return text, rows


def wish_rows(token: str, person: int) -> list[list[dict]]:
    return [[{"text": t, "callback": f"{CALLBACK_PREFIX}i:{token}:{person}:{k}"}] for k, (t, _) in WISHES.items()] + \
        [[{"text": "← Назад", "callback": f"{CALLBACK_PREFIX}r:{token}"}]]


# ── База ─────────────────────────────────────────────────────────────────────

def _seal(body: dict) -> str:
    from services.token_vault import encrypt_plaintext_token
    return encrypt_plaintext_token(json.dumps(body, ensure_ascii=False))


def _open(enc: str) -> dict:
    from services.token_vault import try_decrypt
    try:
        d = json.loads(try_decrypt(enc or "") or "{}")
        return d if isinstance(d, dict) else {}
    except ValueError:
        return {}


def _round(row) -> Optional[dict]:
    if not row:
        return None
    r = dict(row)
    for k in ("options", "result"):
        if isinstance(r[k], str):
            r[k] = json.loads(r[k])
    return r


async def by_token(pool, token: str) -> Optional[dict]:
    if not re.fullmatch(r"[0-9a-f]{12}", token or ""):
        return None
    return _round(await pool.fetchrow(
        "SELECT r.*, (SELECT COUNT(*) FROM secret_answers a WHERE a.round_id=r.id AND (a.done OR r.kind='match')) "
        "AS answered FROM secret_rounds r WHERE r.token=$1", token))


async def draft(pool, creator_id: int, p: dict) -> Optional[str]:
    """Черновик круга для строки меню. Тот же текст — тот же круг, пока им не
    воспользовались: иначе каждая буква запроса плодила бы строки."""
    opts = json.dumps(p["options"], ensure_ascii=False)
    old = await pool.fetchval(
        "SELECT token FROM secret_rounds WHERE creator_id=$1 AND kind=$2 AND title=$3 AND options=$4::jsonb "
        "AND used_at IS NULL AND created_at > now() - INTERVAL '10 minutes' LIMIT 1",
        int(creator_id), p["kind"], p["title"], opts)
    if old:
        return old
    if int(await pool.fetchval("SELECT COUNT(*) FROM secret_rounds WHERE creator_id=$1 AND status='open' "
                               "AND used_at IS NOT NULL", int(creator_id)) or 0) >= OPEN_PER_PERSON:
        return None
    return await pool.fetchval(
        "INSERT INTO secret_rounds(token, kind, title, options, creator_id) VALUES($1,$2,$3,$4::jsonb,$5) "
        "RETURNING token", secrets.token_hex(6), p["kind"], p["title"], opts, int(creator_id))


async def articles(pool, uid: int, query: str) -> Optional[list[dict]]:
    """Строки меню «@бот тихо/если/тайно». None — запрос не об этом."""
    p = parse(query)
    if p is None:
        return None
    if p.get("hint"):
        return []
    token = await draft(pool, uid, p)
    r = await by_token(pool, token) if token else None
    if not r:
        return []
    name = {"choice": "🤫 Тихое согласие", "if": "🤫 Договориться через «если»", "match": "🤐 Тайное совпадение"}[p["kind"]]
    return [{"id": f"{RESULT_PREFIX}{token}", "title": f"{name}: {p['title']}"[:100],
             "description": "Каждый отвечает боту лично, чат видит только итог" if p["kind"] != "match"
             else "Узнают только двое и только если захотели оба",
             "text": card_text(r), "buttons": card_buttons(r)}]


async def use(pool, r: dict, inline_message_id: Optional[str] = None) -> None:
    """Карточка в чате: срок пошёл, адрес карточки запомнен."""
    await pool.execute("UPDATE secret_rounds SET used_at=now(), closes_at=now() + make_interval(hours => $2) "
                       "WHERE id=$1 AND used_at IS NULL", r["id"], HOURS[r["kind"]])
    if inline_message_id:
        await pool.execute(
            "INSERT INTO secret_cards(inline_message_id, round_id) SELECT $1, $2 "
            "WHERE (SELECT COUNT(*) FROM secret_cards WHERE round_id=$2) < $3 ON CONFLICT DO NOTHING",
            inline_message_id, r["id"], MAX_CARDS)


async def _answers(pool, round_id: int, *, only_done: bool) -> dict[int, dict]:
    rows = await pool.fetch("SELECT * FROM secret_answers WHERE round_id=$1 AND (done OR NOT $2) ORDER BY id",
                            int(round_id), only_done)
    return {int(r["id"]): {**dict(r), "body": _open(r["body_enc"])} for r in rows}


async def screen(pool, r: dict, user_id: int, name: str) -> tuple[str, list[list[dict]]]:
    """Личный экран участника; первый вход заводит его ответ."""
    if r["status"] == "open":
        await pool.execute("INSERT INTO secret_answers(round_id, user_id, name) VALUES($1,$2,$3) "
                           "ON CONFLICT (round_id, user_id) DO NOTHING",
                           r["id"], int(user_id), _clip(name, 40) or "Без имени")
    # В «если» и «тайно» имена видны участникам круга: без них нельзя выбрать человека.
    everyone = await _answers(pool, r["id"], only_done=False)
    me = next((a for a in everyone.values() if a["user_id"] == int(user_id)), None)
    if not me:
        return card_text(r), []
    people = [{"id": a["id"], "name": a["name"]} for a in everyone.values()
              if a["id"] != me["id"] and (a["done"] or r["kind"] == "match")]
    return private_view(r, me, people)


def change(r: dict, body: dict, action: str, args: list[str], people: set[int]) -> Optional[dict]:
    """Ответ после нажатия. None — нажатие не про этот круг. ЧИСТАЯ."""
    b = json.loads(json.dumps(body))
    num = int(args[0]) if args and args[0].isdecimal() and args[0].isascii() and len(args[0]) < 19 else None
    kind = r["kind"]
    if kind == "choice" and action == "o" and num is not None and any(o["n"] == num for o in r["options"]):
        yes, no = b.setdefault("yes", []), b.setdefault("no", [])
        if num in yes:
            yes.remove(num)
            no.append(num)
        elif num in no:
            no.remove(num)
        else:
            yes.append(num)
    elif kind == "choice" and action == "b" and (args == ["x"] or any(o.get("price") == num for o in r["options"])):
        b["max"] = None if args == ["x"] else num
    elif kind == "if" and action == "n" and num and num <= 100:
        b.pop("out", None)
        b["min"] = num
        if num == 1:
            b["with"] = []
    elif kind == "if" and action == "w" and num in people:
        b.pop("out", None)
        b["with"] = [i for i in b.get("with", []) if i != num] if num in b.get("with", []) else [*b.get("with", []), num]
    elif kind == "if" and action == "x":
        b = {"out": True}
    elif kind == "match" and action == "i" and num in people and len(args) == 2 and args[1] in WISHES:
        wishes = b.setdefault("wishes", [])
        if [num, args[1]] not in wishes and len(wishes) < MAX_WISHES:
            wishes.append([num, args[1]])
    else:
        return None
    return b


async def press(pool, token: str, user_id: int, action: str, args: list[str]) -> Optional[dict]:
    """Нажатие на личном экране. {round, changed, matches, closed} или None."""
    async with pool.acquire() as con:
        async with con.transaction():
            r = _round(await con.fetchrow("SELECT *, 0 AS answered FROM secret_rounds WHERE token=$1 FOR UPDATE", token))
            if not r:
                return None
            everyone = await _answers(con, r["id"], only_done=False)
            me = next((a for a in everyone.values() if a["user_id"] == int(user_id)), None)
            if not me or r["status"] != "open":
                return {"round": await by_token(con, token), "changed": False, "matches": []}
            out: dict = {"changed": False, "matches": []}
            if action == "d":
                await con.execute("UPDATE secret_answers SET done=TRUE, updated_at=now() WHERE id=$1", me["id"])
                out["changed"] = not me["done"]
            elif action not in ("c", "r"):
                body = change(r, me["body"], action, args, {i for i in everyone if i != me["id"]})
                if body is None:
                    return None
                await con.execute("UPDATE secret_answers SET body_enc=$2, updated_at=now() WHERE id=$1",
                                  me["id"], _seal(body))
                if r["kind"] == "match":
                    everyone[me["id"]]["body"] = body
                    out["matches"] = await _fresh_matches(con, r, me["id"], everyone)
            out["creator"] = int(r["creator_id"]) == int(user_id)
            out["round"] = await by_token(con, token)
    return out


async def _fresh_matches(con, r: dict, me: int, everyone: dict[int, dict]) -> list[dict]:
    """Новые совпадения: кому и что сказать. Каждое — один раз."""
    out = []
    for other, wish in matches_for(me, {i: a["body"] for i, a in everyone.items()}):
        key = "-".join(map(str, sorted((me, other)))) + ":" + "+".join(sorted((wish, WISHES[wish][1])))
        if not await con.fetchval("INSERT INTO secret_matches(round_id, pair_key) VALUES($1,$2) "
                                  "ON CONFLICT DO NOTHING RETURNING 1", r["id"], key):
            continue
        for who, whom, w in ((me, other, wish), (other, me, WISHES[wish][1])):
            out.append({"chat_id": everyone[who]["user_id"], "with_id": everyone[whom]["user_id"],
                        "name": everyone[whom]["name"], "mine": WISHES[w][0], "theirs": WISHES[WISHES[w][1]][0]})
    return out


def match_text(m: dict) -> str:
    return (f"🎉 <b>Совпало!</b>\n<a href=\"tg://user?id={int(m['with_id'])}\">{html.escape(m['name'])}</a> тоже этого хочет.\n\n"
            f"Вы: {html.escape(m['mine'].lower())}\nВторая сторона: {html.escape(m['theirs'].lower())}\n\n"
            "Об этом знаете только вы двое.")


async def finish(pool, round_id: int, *, by_time: bool = False) -> Optional[dict]:
    """Подвести итог один раз и стереть ответы. None — рано или уже подведён."""
    async with pool.acquire() as con:
        async with con.transaction():
            r = _round(await con.fetchrow("SELECT *, 0 AS answered FROM secret_rounds WHERE id=$1 AND status='open' "
                                          "FOR UPDATE", int(round_id)))
            if not r:
                return None
            answers = await _answers(con, r["id"], only_done=True)
            res: dict = {}
            if r["kind"] != "match" and len(answers) < MIN_PEOPLE:
                if not by_time:
                    return None
                res = {"few": True}
            elif r["kind"] == "choice":
                res = {"option": solve_choice(r["options"], [a["body"] for a in answers.values()])}
            elif r["kind"] == "if":
                team = solve_if({i: a["body"] for i, a in answers.items()})
                res = {"names": [answers[i]["name"] for i in sorted(team)]}
            await con.execute("UPDATE secret_rounds SET status='closed', closed_at=now(), result=$2::jsonb WHERE id=$1",
                              r["id"], json.dumps(res, ensure_ascii=False))
            await con.execute("DELETE FROM secret_answers WHERE round_id=$1", r["id"])
            done = await by_token(con, r["token"])
    done["people"] = [a["user_id"] for a in answers.values()]
    return done


KIND_LABEL = {"choice": "Тихое согласие", "if": "Договор через «если»",
              "match": "Тайное совпадение"}


def outcome(r: dict) -> str:
    """Чем кончился круг — ТОЛЬКО то, что и так видит чат. ЧИСТАЯ.

    Ничьего ответа здесь нет и быть не может: ответы стёрты при подведении
    итога, а в «тайном совпадении» итога нет вовсе — совпадение знают лишь
    двое, и создатель круга не исключение.
    """
    if r.get("status") == "open":
        return ""
    if r.get("kind") == "match":
        return "Круг закрыт. Кто с кем совпал, не знает никто, кроме них двоих."
    res = r.get("result") or {}
    if res.get("few"):
        return f"Время вышло: ответили меньше {MIN_PEOPLE}, поэтому итога нет."
    if r.get("kind") == "choice":
        return (f"Подошло всем: {_opt(res['option'])}" if res.get("option")
                else "Варианта, который подошёл бы всем, среди этих не нашлось.")
    return (f"Сошлось: {', '.join(res['names'])}" if res.get("names")
            else "Условия не сошлись: состава, где всем подходит, не нашлось.")


async def mine(pool, creator_id: int, limit: int = 20) -> list[dict]:
    """Круги, которые человек сам запустил. Только чтение.

    РАЗРЫВ. Круг живёт в чужом чате: запустил, ушёл — и больше нигде не
    видно ни сколько ответило, ни чем кончилось. Неиспользованные черновики
    (used_at IS NULL) сюда не идут: это строки меню, а не круги.
    """
    rows = await pool.fetch(
        "SELECT r.id, r.kind, r.title, r.status, r.result, r.closes_at,"
        "       r.closed_at, r.created_at,"
        "       (SELECT COUNT(*) FROM secret_answers a"
        "         WHERE a.round_id=r.id AND (a.done OR r.kind='match')) AS answered"
        "  FROM secret_rounds r"
        " WHERE r.creator_id=$1 AND r.used_at IS NOT NULL"
        " ORDER BY r.created_at DESC LIMIT $2",
        int(creator_id), int(max(1, limit)))
    out = []
    for row in rows:
        r = dict(row)
        if isinstance(r["result"], str):
            try:
                r["result"] = json.loads(r["result"])
            except ValueError:
                r["result"] = {}
        out.append({
            "kind": r["kind"],
            "kind_label": KIND_LABEL.get(r["kind"], r["kind"]),
            "title": _clip(str(r["title"] or ""), 80),
            "open": r["status"] == "open",
            "answered": int(r["answered"] or 0),
            "enough": r["kind"] == "match" or int(r["answered"] or 0) >= MIN_PEOPLE,
            "outcome": outcome(r),
            "closes_at": r["closes_at"].isoformat() if r.get("closes_at") else "",
            "closed_at": r["closed_at"].isoformat() if r.get("closed_at") else "",
            "at": r["created_at"].isoformat() if r.get("created_at") else "",
        })
    return out


def telegram_rows(rows: list[list[dict]]) -> list[list[dict]]:
    """Кнопки в виде Bot API. ЧИСТАЯ."""
    return [[{"text": b["text"][:64], **({"callback_data": b["callback"]} if b.get("callback")
              else {"switch_inline_query": b["switch"]})} for b in row] for row in rows]


async def refresh_cards(pool, http, r: dict) -> None:
    from services import bot_api, sales_desk
    token = sales_desk._main_token()
    if not token:
        return
    for c in await pool.fetch("SELECT inline_message_id FROM secret_cards WHERE round_id=$1", r["id"]):
        try:
            await bot_api._call(http, token, "editMessageText", inline_message_id=c["inline_message_id"],
                                text=card_text(r), parse_mode="HTML",
                                reply_markup={"inline_keyboard": telegram_rows(card_buttons(r))})
        except Exception:
            log.warning("sales_secret: карточка не обновлена", exc_info=True)


async def announce(pool, http, r: dict) -> None:
    """Итог — на карточки в чатах и лично каждому ответившему."""
    from services import bot_api, sales_desk
    await refresh_cards(pool, http, r)
    token = sales_desk._main_token()
    if not token or r["kind"] == "match":
        return
    kb = {"inline_keyboard": telegram_rows(card_buttons(r))}
    for uid in r.get("people") or []:
        try:
            await bot_api.send_message(http, token, int(uid), card_text(r), reply_markup=kb)
        except Exception:
            log.warning("sales_secret: итог не ушёл участнику", exc_info=True)


async def run_sweep(pool, http) -> int:
    """Срок вышел — итог сам; неиспользованные черновики и старые круги — прочь."""
    n = 0
    for row in await pool.fetch("SELECT id FROM secret_rounds WHERE status='open' AND closes_at <= now() LIMIT 100"):
        try:
            r = await finish(pool, row["id"], by_time=True)
            if r:
                await announce(pool, http, r)
                n += 1
        except Exception:
            log.warning("sales_secret: круг %s не закрыт", row["id"], exc_info=True)
    await pool.execute("DELETE FROM secret_rounds WHERE (used_at IS NULL AND created_at < now() - INTERVAL '1 day') "
                       "OR closed_at < now() - INTERVAL '30 days'")
    return n

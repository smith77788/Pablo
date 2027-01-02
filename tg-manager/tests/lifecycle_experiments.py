"""Эксперименты жизненного цикла ресурсов: прежнее и новое правило на одних синтетических сценариях.

Запуск: `python -m tests.lifecycle_experiments` из tg-manager. Те же числа проверяет
tests/test_resource_lifecycle_experiments.py. «Прежнее правило» — действовавший код фермы до
schema_v560; где функция сохранилась (resource_farm.readiness), вызывается она сама.
"""
from __future__ import annotations

import itertools
from datetime import datetime, timedelta, timezone

from services import resource_farm as rf
from services.resource_lifecycle import diagnosis, executor, genome, history, passport, readiness, staging

T0 = datetime(2026, 5, 1, 12, tzinfo=timezone.utc)
ACCOUNT = {"id": 1, "ok": True, "why": ""}
CONTENT = {"published": 3, "unconfirmed": 0, "approved": 0}


def fact(value, outcome="confirmed", at=T0, reason="") -> dict:
    return {"value": value, "outcome": outcome, "source": "Эксперимент", "reason": reason, "at": at}


def decoration() -> dict:
    """H1. Каждый из трёх шагов оформления: успех, отказ, пустой таймаут, исключение, перезапуск."""
    results = ("ok", "refused", "silent_timeout", "crash", "restart")
    out = {"scenarios": 0, "old_false_done": 0, "new_false_done": 0, "old_no_trace": 0, "new_no_trace": 0}
    for combo in itertools.product(results, repeat=3):
        truth = all(r == "ok" for r in combo)
        # Прежде: ответы шагов не читались; только исключение или перезапуск не давали отметить «оформлен».
        old_done = not any(r in ("crash", "restart") for r in combo)
        facts, reached_end = {}, True
        for field, result in zip(("avatar", "public", "discussion"), combo):
            facts[field] = passport.newer(None, fact(None, "attempting"))
            if result == "restart":
                reached_end = False
                break
            error = {"ok": "", "refused": "PHOTO_INVALID", "silent_timeout": "TimeoutError",
                     "crash": "ConnectionError"}[result]
            facts[field] = passport.newer(facts[field], fact(True, executor.outcome_of(error), reason=error))
            if result == "crash":
                reached_end = False
                break
        later = T0 + timedelta(hours=1)
        states = {f: passport.state_of(facts.get(f), later)[0] for f in ("avatar", "public", "discussion")}
        new_done = reached_end and all(s == "confirmed" for s in states.values())
        out["scenarios"] += 1
        out["old_false_done"] += old_done and not truth
        out["new_false_done"] += new_done and not truth
        out["old_no_trace"] += not truth  # прежде исход шага не сохранялся нигде
        out["new_no_trace"] += not truth and all(s == "confirmed" for s in states.values())
    return out


def verdicts() -> dict:
    """H2. Ресурс 40 дней с ежедневными постами; перебор состояний пяти свойств.

    Истинный ответ: готов — всё подтверждено; не готов — есть доказанное нарушение; иначе неизвестно.
    """
    now = T0 + timedelta(hours=1)
    values = {**genome.defaults("channel"), "public": True, "avatar": True, "title": "Космос"}
    options = {"alive": (True, "refused", None), "control": (True, False, None), "title": ("Космос", "Чужое", None),
               "public": (True, False, None), "avatar": (True, "refused", None)}
    out = {"scenarios": 0, "old_wrong": 0, "new_wrong": 0, "checks_naive": 0, "checks_planned": 0}
    old_ready = rf.readiness(40, 21, 1.0)[1]
    for combo in itertools.product(*options.values()):
        facts, bad, unsure = {}, False, False
        for key, seen in zip(options, combo):
            if seen is None:
                unsure = True
            elif seen == "refused":
                bad, facts[key] = True, fact(None, "refused")
            else:
                bad = bad or seen != options[key][0]
                facts[key] = fact(seen)
        truth = "not_ready" if bad else "unknown" if unsure else "ready"
        got = readiness.assess("channel", values, facts, {"creator": ACCOUNT, "backup": None, "content": CONTENT}, now)
        out["scenarios"] += 1
        out["old_wrong"] += old_ready != (truth == "ready")
        out["new_wrong"] += got["verdict"] != truth
        out["checks_naive"] += unsure
        out["checks_planned"] += len(got["probes"])
    return out


def concurrent_edits() -> dict:
    """H3. Два окна открыли одну версию и меняют любые подмножества трёх полей."""
    base = {"topic": "a", "ai_share": 10, "language": "ru"}
    left, right = {"topic": "b", "ai_share": 20, "language": "en"}, {"topic": "c", "ai_share": 30, "language": "ru"}
    subsets = [s for n in range(4) for s in itertools.combinations(base, n)]
    out = {"scenarios": 0, "old_lost": 0, "new_lost": 0, "asked": 0, "merged": 0}
    for a, b in itertools.product(subsets, repeat=2):
        first = {**base, **{k: left[k] for k in a}}
        second = {**base, **{k: right[k] for k in b}}
        changed = [k for k in a if first[k] != base[k]]
        out["scenarios"] += 1
        out["old_lost"] += any(second[k] != first[k] for k in changed)  # последний сохранивший писал всё целиком
        merged, clash = history.merge(base, second, first)
        named = {c["field"] for c in clash}
        out["new_lost"] += any(merged[k] != first[k] and k not in named for k in changed)
        out["asked"] += bool(clash)
        out["merged"] += not clash
    return out


def approvals() -> dict:
    """H4. После одобрения меняется текст, назначение, тема, язык, посторонняя настройка или ничего."""
    text = "Как выбрать первый телескоп: на что смотреть и чего не бояться новичку."
    values = {"purpose": "publish", "topic": "космос", "language": "ru", "preset": "slow"}
    signed = staging.approval_hash(text, values)
    cases = {"ничего": (text, values, False), "текст": (text + " Добавлено.", values, True),
             "назначение": (text, {**values, "purpose": "archive"}, True),
             "тема": (text, {**values, "topic": "рыбалка"}, True),
             "язык": (text, {**values, "language": "en"}, True),
             "частота": (text, {**values, "preset": "fast"}, False)}
    out = {"scenarios": len(cases), "flag_leaks": 0, "hash_leaks": 0, "needless": 0}
    for body, config, must_ask in cases.values():
        same = staging.approval_hash(body, config) == signed
        out["flag_leaks"] += must_ask            # простой признак «одобрено» пропускает любое изменение
        out["hash_leaks"] += must_ask and same
        out["needless"] += not must_ask and not same
    return out


def fleet() -> dict:
    """H5. 60 ресурсов, три настоящие причины: мёртвый аккаунт, пустая ферма текстов, отказ в адресе."""
    now = T0 + timedelta(hours=1)
    dead = {"id": 7, "ok": False, "why": "аккаунт #7 отключён"}
    resources, symptoms = [], 0
    for i in range(60):
        values = {**genome.defaults("channel"), "public": True, "avatar": True}
        facts = {k: fact(True) for k in ("alive", "control", "public", "avatar")}
        run = {"creator": ACCOUNT, "backup": None, "content": CONTENT}
        if i < 40:
            facts, run = {}, {**run, "creator": dead}
        elif i < 50:
            values["ai_share"] = 0
        else:
            facts["public"] = fact(None, "refused", reason="CHANNELS_ADMIN_PUBLIC_TOO_MUCH")
        got = readiness.assess("channel", values, facts, run, now)
        symptoms += sum(r["ok"] is not True for r in got["requirements"])
        resources.append({"key": f"farm:{i}", "assessment": got})
    causes = diagnosis.root_causes(resources)
    return {"resources": 60, "symptoms": symptoms, "causes": len(causes),
            "covered": len({k for c in causes for k in c["resources"]}),
            "top": [(c["cause"], len(c["resources"])) for c in causes]}


def delivery_orders() -> dict:
    """H6. Все порядки прихода и повторы пяти наблюдений одного свойства."""
    seen = [fact("А", "confirmed", T0), fact(None, "attempting", T0 + timedelta(minutes=1)),
            fact("Б", "confirmed", T0 + timedelta(minutes=2)), fact(None, "refused", T0 + timedelta(minutes=3)),
            fact(None, "unknown", T0 + timedelta(minutes=4))]
    out = {"orders": 0, "old_states": set(), "new_states": set(), "value_lost": 0}
    for size in (3, 4, 5):
        for order in itertools.permutations(seen, size):
            if seen[4] not in order or seen[2] not in order:
                continue
            state = None
            for obs in (*order, order[0]):  # первое наблюдение приходит дважды
                state = passport.newer(state, obs) or state
            out["orders"] += 1
            out["old_states"].add(order[0]["outcome"])  # «кто последний записал, тот и прав»
            out["new_states"].add(state["outcome"])
            out["value_lost"] += state["value"] is None
    return {**out, "old_states": len(out["old_states"]), "new_states": len(out["new_states"])}


ALL = {"H1 предзапись шага": decoration, "H2 трёхзначный вывод": verdicts, "H3 слияние по полям": concurrent_edits,
       "H4 одобрение по отпечатку": approvals, "H5 общая причина": fleet, "H6 порядок доставки": delivery_orders}

if __name__ == "__main__":
    for name, run in ALL.items():
        print(name, run())

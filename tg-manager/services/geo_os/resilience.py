"""Радиус отказа: сколько сети пропадёт вместе с одним аккаунтом или прокси.

Создатель объекта в Telegram один, поэтому потеря аккаунта — это потеря
управления всеми его ресурсами. Модель считает потерю ДО создания и предлагает
распределение, при котором худший случай меньше.
"""
from __future__ import annotations

from collections import Counter

from services.geo_os import compiler, model, twin


def holders(design: dict, facts: dict, plan: dict) -> dict[str, tuple[int, bool]]:
    """Ресурс → (аккаунт, уже существует)."""
    planned = {c["address"]: c["account"] for c in plan["changes"] if c["action"] == "create" and c["account"]}
    days, out = model.fresh_days(design), {}
    for r in model.expand(design):
        binding = facts["bindings"].get(r.address)
        obj = (binding or {}).get("object")
        if obj and obj["acc_id"] and twin.observe(binding, facts["observed_at"], days)["state"] in ("exists", "confirmed"):
            out[r.address] = (obj["acc_id"], True)
        elif r.address in planned:
            out[r.address] = (planned[r.address], False)
    return out


def blast(design: dict, facts: dict, plan: dict) -> dict:
    held = holders(design, facts, plan)
    total = len(held)
    country = {r.address: model.country_of(r.place) for r in model.expand(design)}
    in_country = Counter(country[a] for a in held)
    domains: dict[tuple[str, int], list[str]] = {}
    for address, (account, _) in held.items():
        domains.setdefault(("account", account), []).append(address)
        proxy = facts["accounts"].get(str(account), {}).get("proxy")
        if proxy:
            domains.setdefault(("proxy", proxy), []).append(address)
    rows = []
    for (kind, key), addresses in domains.items():
        lost = Counter(country[a] for a in addresses)
        users = sorted({held[a][0] for a in addresses})
        if kind == "proxy" and len(users) < 2:
            continue  # прокси одного аккаунта — тот же самый отказ, что и аккаунт
        rows.append({
            "kind": kind, "id": key, "lost": len(addresses), "share": round(100 * len(addresses) / total),
            "label": compiler.account_label(facts, key) if kind == "account" else f"Прокси №{key}",
            "accounts": len(users),
            "countries_lost": sorted(c for c, n in lost.items() if n == in_country[c]),
        })
    rows.sort(key=lambda r: (-r["lost"], r["kind"], r["id"]))
    return {"total": total, "domains": rows, "worst": rows[0] if rows else None}


def _worst(design: dict, facts: dict) -> int:
    return max((int(n) for n in compiler.compile_plan(design, facts)["load"].values()), default=0)


def rebalance(design: dict, facts: dict, plan: dict) -> dict | None:
    """Закрепить ещё не созданные ресурсы так, чтобы худшая потеря стала меньше.

    Существующие ресурсы не двигаются: сменить создателя план не может.
    None — улучшить нечем.
    """
    held = holders(design, facts, plan)
    load = Counter(a for a, done in held.values() if done)
    roles = {r["key"]: r["accounts"] for r in design["roles"]}
    only = next(iter(roles)) if len(roles) == 1 else ""
    pins: dict[str, int] = {}
    for r in model.expand(design):
        if r.address not in held or held[r.address][1]:
            continue
        accounts = [a for a in roles.get(r.settings.get("role") or only, [])
                    if facts["accounts"].get(str(a), {}).get("usable")]
        if not accounts:
            continue
        code = r.place["country_code"].upper()
        chosen = min(accounts, key=lambda a: (load[a], facts["accounts"][str(a)]["country"] != code, a))
        load[chosen] += 1
        if chosen != held[r.address][0]:
            pins[r.address] = chosen
    if not pins:
        return None
    # Закрепить нужно ВСЕ новые ресурсы: иначе автоматический выбор остальных
    # подвинется вслед за закреплёнными, и равновесие снова уедет.
    fixed = {a: pins.get(a, account) for a, (account, done) in held.items() if not done}
    improved = with_pins(design, fixed)
    before, after = max(Counter(a for a, _ in held.values()).values()), _worst(improved, facts)
    if after >= before:
        return None
    return {"design": improved, "moved": len(pins), "before": before, "after": after, "total": len(held)}


def with_pins(design: dict, pins: dict[str, int]) -> dict:
    overrides = dict(design["overrides"])
    for address, account in pins.items():
        row = overrides.get(address, {})
        overrides[address] = {**row, "settings": {**row.get("settings", {}), "account": account}}
    return {**design, "overrides": overrides}

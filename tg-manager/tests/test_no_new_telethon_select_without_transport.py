"""Храповик: собственные SELECT аккаунтов для Telethon-клиента не теряют поля транспорта.

Клиент выбирает выход (релей, прокси, подсеть владельца) по полям словаря
аккаунта: cf_relay_url, proxy_id, owner_id. Выборка без них раньше уводила
сессию на прямой адрес хоста, пока другие подсистемы шли через релей, — одна
сессия с двух адресов, AUTH_KEY_DUPLICATED. Сейчас `_make_client` добирает
недостающее из карты транспорта и пишет предупреждение; в проде 30.12–02.01 их
было около сотни в сутки, почти все — от проверки здоровья (account_health и
fleet_checks), это починено.

Остальные места перечислены числом: новое не добавляется, починенное уменьшает
число. Чинить — брать колонки из database.repos.accounts.telethon_accounts_query.
"""
from __future__ import annotations

import pathlib
import re

ROOT = pathlib.Path(__file__).resolve().parent.parent
# Столько выборок без полей транспорта было 02.01.2027 после починки проверки
# здоровья. Только уменьшать.
BASELINE = 59
FIXED = ("services/account_health.py", "services/op_drivers/fleet_checks.py")
_SELECT = re.compile(r"SELECT\b(.{0,900}?)\bFROM\s+tg_accounts\b", re.S | re.I)


def _offenders() -> list[str]:
    out = []
    for f in sorted(ROOT.rglob("*.py")):
        rel = f.relative_to(ROOT).as_posix()
        if rel.startswith("tests/"):
            continue
        s = f.read_text(errors="ignore")
        for m in _SELECT.finditer(s):
            cols = m.group(1)
            if "session_str" not in cols or "device_model" not in cols:
                continue
            missing = [k for k in ("cf_relay_url", "proxy_id", "owner_id") if k not in cols]
            if missing:
                out.append(f"{rel}:{s[:m.start()].count(chr(10)) + 1} без {', '.join(missing)}")
    return out


def test_health_checks_select_the_transport_fields():
    bad = [o for o in _offenders() if o.startswith(FIXED) and "cf_relay_url" in o]
    assert not bad, bad


def test_no_new_select_without_transport_fields():
    found = _offenders()
    assert len(found) <= BASELINE, (
        f"выборок без полей транспорта стало {len(found)} (было {BASELINE}); "
        "берите колонки из telethon_accounts_query:\n" + "\n".join(found))

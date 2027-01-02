"""S4: у одного аккаунта одно здоровье на всех экранах мини-аппа.

Здоровье аккаунта владелец видит в шести местах: строка списка аккаунтов,
карточка аккаунта, экран «Здоровье», главная («здоровье флота»), командный
центр («Здоровье сетки») и плитка «Под риском» в аналитике. Правило проекта —
все они читают единый пульс (`infra_memory.get_account_health`). Тест на живом
Postgres собирает флот из девяти аккаунтов в разных состояниях (здоров,
предупреждение, бан, флуды, низкое и среднее доверие, снятый риск, кулдаун,
спам-блок) и спрашивает настоящие маршруты мини-аппа:

  * у каждого аккаунта статус и балл пульса одни и те же в списке, в карточке
    и на экране «Здоровье», и метка (Работает / Пауза / …) в списке та же,
    что в карточке;
  * счётчики экрана «Здоровье» равны счётчикам командного центра и плитке
    аналитики, средний балл — «здоровью флота» на главной;
  * аккаунт, который пульс держит в карантине, нигде не называется
    «Работает».

Второй тест — найденное расхождение (22.12.2026, передано B): блок «Риск бана
за сутки» в той же карточке считается отдельно (`behavioral_engine`) и не
видит ни ограничений из restriction_events, ни FloodWait из
account_flood_log. Аккаунт с баном час назад, который карточка тут же
называет «Пауза», получает «🟢 Низкий · 0/100, поводов не нашлось». Тест
отмечен xfail(strict): когда расхождение уберут, он станет зелёным и xfail
надо снять.

Данные синтетические, аккаунты без настоящих сессий.
"""
from __future__ import annotations

import asyncio
import os

import pytest

DSN = os.getenv("INFRAGRAM_TEST_DSN", "")
OWNER = 996_041
_PHONE = "+1000099604{}"

pytestmark = pytest.mark.skipif(not DSN, reason="нужен INFRAGRAM_TEST_DSN (живой Postgres)")

# имя → (trust_score, acc_status, cooldown_active)
_FLEET = {
    "healthy": (1.0, "active", False),
    "warn": (1.0, "active", False),
    "ban": (1.0, "active", False),
    "flood": (1.0, "active", False),
    "lowtrust": (0.1, "active", False),
    "midtrust": (0.35, "active", False),
    "cleared": (1.0, "active", False),
    "cooldown": (1.0, "cooldown", True),
    "spamblock": (1.0, "spamblock", False),
}


async def _cleanup(pool) -> None:
    await pool.execute("DELETE FROM operation_audit WHERE owner_id=$1", OWNER)
    await pool.execute("DELETE FROM restriction_events WHERE owner_id=$1", OWNER)
    await pool.execute(
        "DELETE FROM account_flood_log WHERE account_id IN "
        "(SELECT id FROM tg_accounts WHERE owner_id=$1)", OWNER)
    await pool.execute("DELETE FROM tg_accounts WHERE owner_id=$1", OWNER)


async def _seed(pool) -> dict[str, int]:
    ids: dict[str, int] = {}
    for n, (name, (trust, status, cd)) in enumerate(_FLEET.items(), start=1):
        ids[name] = await pool.fetchval(
            "INSERT INTO tg_accounts(owner_id, phone, session_str, is_active, acc_status, "
            "trust_score, first_name, cooldown_until) "
            "VALUES($1, $2, 'synthetic', TRUE, $3, $4, $5, "
            "CASE WHEN $6 THEN NOW() + INTERVAL '2 hours' END) RETURNING id",
            OWNER, _PHONE.format(n), status, trust, f"S4 {name}", cd)
    ev = ("INSERT INTO restriction_events(owner_id, account_id, event_type, severity, created_at) "
          "VALUES($1, $2, $3, $4, NOW() - ($5::text)::interval)")
    await pool.execute(ev, OWNER, ids["warn"], "peer_flood", "warning", "1 hour")
    await pool.execute(ev, OWNER, ids["ban"], "account_banned", "critical", "1 hour")
    # Бан был, но владелец снял риск после него — пульс обязан считать здоровым.
    await pool.execute(ev, OWNER, ids["cleared"], "account_banned", "critical", "2 hours")
    await pool.execute(
        "UPDATE tg_accounts SET risk_cleared_at = NOW() - INTERVAL '1 hour' WHERE id=$1",
        ids["cleared"])
    for _ in range(3):
        await pool.execute(
            "INSERT INTO account_flood_log(account_id, operation, flood_seconds, created_at) "
            "VALUES($1, 'invite', 600, NOW() - INTERVAL '1 hour')", ids["flood"])
    # Немного обычной работы за сутки: блоку «Риск бана» есть что считать.
    for name in ("ban", "flood", "spamblock", "lowtrust"):
        for _ in range(4):
            await pool.execute(
                "INSERT INTO operation_audit(owner_id, account_id, action, result) "
                "VALUES($1, $2, 'join', 'ok')", OWNER, ids[name])
    return ids


def _read_screens() -> tuple[dict[str, int], dict]:
    import asyncpg
    from aiohttp import web
    from aiohttp.test_utils import TestClient, TestServer
    from services import infra_memory
    from services import mini_app_api as M
    from services.analytics_dashboard import get_dashboard_stats

    async def go():
        pool = await asyncpg.create_pool(DSN, min_size=1, max_size=4)
        try:
            await _cleanup(pool)
            ids = await _seed(pool)
            infra_memory.drop_health_summary(OWNER)
            orig = M._get_uid
            M._get_uid = lambda r: OWNER
            out: dict = {"detail": {}, "ban_risk": {}}
            try:
                app = web.Application()
                M.setup_routes(app, pool)
                async with TestClient(TestServer(app)) as client:
                    async def get(path):
                        resp = await client.get(path)
                        assert resp.status == 200, (path, resp.status, await resp.text())
                        return await resp.json()

                    out["list"] = await get("/api/miniapp/accounts")
                    out["health"] = await get("/api/miniapp/accounts/health")
                    out["dashboard"] = await get("/api/miniapp/dashboard")
                    out["visual"] = await get("/api/miniapp/dashboard/visual")
                    for name, acc_id in ids.items():
                        out["detail"][name] = await get(f"/api/miniapp/account/{acc_id}")
                        out["ban_risk"][name] = await get(
                            f"/api/miniapp/account/{acc_id}/ban_risk")
            finally:
                M._get_uid = orig
            infra_memory.drop_health_summary(OWNER)
            out["analytics"] = await get_dashboard_stats(pool, OWNER)
            return ids, out
        finally:
            await _cleanup(pool)
            infra_memory.drop_health_summary(OWNER)
            await pool.close()

    return asyncio.run(go())


_SCREENS: tuple[dict[str, int], dict] | None = None


def _screens():
    global _SCREENS
    if _SCREENS is None:
        _SCREENS = _read_screens()
    return _SCREENS


def test_every_screen_shows_the_same_pulse_for_each_account():
    ids, out = _screens()
    name_of = {v: k for k, v in ids.items()}
    rows = {r["id"]: r for r in out["list"]["accounts"] if r["id"] in name_of}
    pulse = {a["account_id"]: a for a in out["health"]["accounts"]}
    assert set(rows) == set(ids.values()), "список показывает не все аккаунты владельца"
    assert set(pulse) == set(ids.values()), "экран «Здоровье» показывает не все аккаунты"

    # Сам флот собран так, чтобы были все три состояния пульса.
    status = {name_of[i]: pulse[i]["status"] for i in pulse}
    assert status["healthy"] == "healthy" and status["cleared"] == "healthy", status
    assert status["ban"] == "quarantine" and status["spamblock"] == "quarantine", status
    for name in ("warn", "flood", "lowtrust", "midtrust", "cooldown"):
        assert status[name] == "at_risk", (name, status)

    for acc_id, p in pulse.items():
        name = name_of[acc_id]
        row = rows[acc_id]
        card = out["detail"][name]
        card_health = card.get("health") or {}
        assert (row.get("health_status"), row.get("health_score")) == (p["status"], p["score"]), (
            f"{name}: список «{row.get('health_status')}» {row.get('health_score')}, "
            f"экран «Здоровье» «{p['status']}» {p['score']}")
        assert (card_health.get("status"), card_health.get("score")) == (p["status"], p["score"]), (
            f"{name}: карточка «{card_health.get('status')}», экран «Здоровье» «{p['status']}»")
        row_v = (row.get("verdict") or {}).get("level")
        card_v = (card.get("verdict") or {}).get("level")
        assert row_v and row_v == card_v, f"{name}: метка в списке {row_v}, в карточке {card_v}"
        if p["status"] == "quarantine":
            assert row_v != "ok", f"{name}: пульс держит в карантине, а метка «Работает»"


def test_fleet_tiles_count_the_same_accounts_as_the_health_screen():
    _ids, out = _screens()
    summary = out["health"]["summary"]
    assert summary == {"healthy": 2, "at_risk": 5, "quarantine": 2, "total": 9}, summary

    visual = out["visual"]["health"]
    assert (visual["good"], visual["warn"], visual["bad"]) == (
        summary["healthy"], summary["at_risk"], summary["quarantine"]), (
        f"командный центр {visual}, экран «Здоровье» {summary}")

    scores = [a["score"] for a in out["health"]["accounts"]]
    avg = round(100 * sum(scores) / len(scores))
    assert out["dashboard"]["acc_health"] == avg, (
        f"главная {out['dashboard']['acc_health']}%, средний балл пульса {avg}%")
    assert visual["avg"] == avg, f"командный центр {visual['avg']}%, пульс {avg}%"

    assert out["analytics"]["health"]["accounts_at_risk"] == summary["at_risk"], (
        f"плитка «Под риском» {out['analytics']['health']['accounts_at_risk']}, "
        f"экран «Здоровье» {summary['at_risk']}")


@pytest.mark.xfail(strict=True, reason=(
    "расхождение S4, передано B 22.12.2026: «Риск бана за сутки» в карточке не "
    "читает restriction_events и account_flood_log — аккаунт с баном и аккаунт "
    "с тремя FloodWait получают «Низкий 0/100» рядом с «Пауза» и «Под риском»"))
def test_ban_risk_on_the_card_does_not_call_a_paused_account_safe():
    _ids, out = _screens()
    calm = []
    for name in ("ban", "flood", "cooldown"):
        risk = out["ban_risk"][name]
        if risk["risk_level"] == "low" and not risk["reasons"]:
            card = out["detail"][name]
            calm.append(f"{name}: пульс «{(card.get('health') or {}).get('status')}» "
                        f"({(card.get('health') or {}).get('reason')}), риск бана "
                        f"«{risk['risk_label']}» {risk['risk_score']}/100 без причин")
    assert not calm, "карточка противоречит сама себе:\n" + "\n".join(calm)

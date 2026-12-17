"""Заработанную комиссию можно получить, а не только увидеть числом.

Реферальная программа работала наполовину: комиссия начислялась
(`commission_ledger`), тир считался, экран показывал «Заработано $N» — а
получить эти деньги было НЕЛЬЗЯ. Заявку на выплату создавала одна функция
(`database.db.create_payout_request`), которую не звал НИКТО, а таблицу
`payout_requests` не читал никто вовсе. То есть вся программа заканчивалась
числом на экране: ни заявки, ни состояния, ни решения владельца платформы.

Это тот же класс, что пустой `trust_score` и неиспользованные `stars_events`:
механизм написан, дверей к нему нет, и проверка «работает ли код» этого не
видит.

Здесь проверяется то, что владелец получает:

  * заявку нельзя завести на деньги, которых нет, и нельзя завести дважды;
  * решение «выплачено» гасит начисления ОДИН раз, даже если нажать дважды;
  * ручки заявок скоупятся: свои — по uid, входящие — только администратору;
  * экран показывает доступную сумму, состояние заявки и причину отказа.
"""
from __future__ import annotations

import os
import re

from tests.miniapp_source import api_function, api_routes, miniapp_source

HTML = miniapp_source()
CREATE = api_function("referral_payout_create")
LIST = api_function("referral_payouts")
ADMIN_LIST = api_function("admin_payouts")
DECIDE = api_function("admin_payout_decide")


def _code(body: str) -> str:
    """Код без ПЕРВОГО докстринга и без комментариев.

    Первая версия вырезала все строки с тройными кавычками — и съедала SQL,
    который в этом слое пишут ровно так. Проверка на захват строки по статусу
    покраснела на коде, где захват есть. Докстринг у функции один и стоит
    первым: этого достаточно, и SQL остаётся на месте.
    """
    lines = [ln for ln in body.splitlines() if not ln.lstrip().startswith("#")]
    out, i = [], 0
    # Пропускаем объявление (оно может занимать несколько строк) и докстринг.
    while i < len(lines) and not lines[i].rstrip().endswith(":"):
        out.append(lines[i])
        i += 1
    if i < len(lines):
        out.append(lines[i])
        i += 1
    while i < len(lines) and not lines[i].strip():
        out.append(lines[i])
        i += 1
    if i < len(lines) and lines[i].lstrip().startswith('"""'):
        first = lines[i].strip()
        i += 1
        if not (first.endswith('"""') and len(first) > 3):
            while i < len(lines) and '"""' not in lines[i]:
                i += 1
            i += 1
    return "\n".join(out + lines[i:])

def test_the_doors_exist():
    # api_routes() отдаёт ПУТИ, а метод стережёт слепок маршрутов — обе
    # половины нужны: путь без нужного метода отвечает 405.
    paths = api_routes()
    for p in ("/api/miniapp/referral/payout",
              "/api/miniapp/referral/payouts",
              "/api/miniapp/admin/payouts",
              "/api/miniapp/admin/payouts/{req_id}"):
        assert p in paths, f"нет маршрута: {p}"
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    snap = open(os.path.join(root, "tests", "miniapp_routes_snapshot.txt"),
                encoding="utf-8").read()
    for r in ("POST /api/miniapp/referral/payout",
              "GET /api/miniapp/referral/payouts",
              "GET /api/miniapp/admin/payouts",
              "POST /api/miniapp/admin/payouts/{req_id}"):
        assert r in snap, f"маршрута нет в слепке: {r}"


def test_the_dead_function_is_now_the_only_door():
    """Заявку заводит та самая функция, а не второй INSERT рядом."""
    assert "create_payout_request" in CREATE, (
        "заявка создаётся не общей дверью")
    assert "INSERT INTO payout_requests" not in _code(CREATE), (
        "в ручке появился свой INSERT — второй источник правды")


def test_a_request_cannot_exceed_what_was_earned():
    code = _code(CREATE)
    assert "bal[\"available\"]" in code or "bal['available']" in code, (
        "сумма не сверяется с доступной — выплатить можно больше заработанного")
    assert "_PAYOUT_MIN_USD" in code, "минимальная выплата не проверяется"
    # Доступное считается с вычетом уже висящих заявок, иначе одну комиссию
    # можно запросить дважды подряд.
    bal = api_function("_payout_balance")
    assert "status IN ('pending','approved')" in bal, (
        "висящие заявки не вычитаются из доступного")


def test_only_one_request_is_in_flight():
    code = _code(CREATE)
    assert "409" in code, "вторая заявка по тем же деньгам не отбивается"
    assert "status IN ('pending','approved')" in code, (
        "открытая заявка не ищется — заявок станет две")


def test_marking_paid_settles_the_ledger_exactly_once():
    """Захват строки — цена погашения: два нажатия не спишут комиссию дважды."""
    code = _code(DECIDE)
    assert "conn.transaction()" in code, (
        "погашение начислений идёт не одной транзакцией со сменой статуса")
    m = re.search(r"UPDATE payout_requests SET status='paid'.*?WHERE id=\$1 AND status IN \('pending','approved'\)",
                  code, re.S)
    assert m, "заявка не захватывается по статусу — повтор спишет комиссию дважды"
    assert "UPDATE commission_ledger" in code, "начисления не гасятся вовсе"
    assert "r.running <= $2" in code, (
        "гасится больше, чем выплачено: нет ограничения по накопленной сумме")


def test_rejection_must_carry_a_reason():
    code = _code(DECIDE)
    assert "Напишите причину отказа" in code, (
        "отказ без причины — получатель не узнает, что исправить")


def test_incoming_requests_are_admin_only():
    for name, body in (("admin_payouts", ADMIN_LIST),
                       ("admin_payout_decide", DECIDE)):
        code = _code(body)
        assert "_is_admin(uid)" in code, f"{name} открыта не только администратору"
        # Сам 403 отдаёт общая дверь отказа (deny_admin): она же пишет в журнал
        # нарушений. Требовать здесь текст «403» значило бы требовать, чтобы
        # отказ формировался на месте — ровно то, от чего дверь и избавляет.
        assert "deny_admin(pool, request, uid" in code, (
            f"{name} отказывает не общей дверью")


def test_own_requests_are_scoped_by_uid():
    code = _code(LIST)
    assert "WHERE user_id=$1" in code, "список заявок не скоупится по владельцу"
    assert "_page_meta" in code, "список заявок выдаёт страницу за весь ответ"


def test_errors_are_russian():
    """Владелец не читает по-английски — требование CLAUDE.md."""
    for body in (CREATE, DECIDE, ADMIN_LIST):
        for m in re.finditer(r'_err\(\s*(?:f?")([^"]{4,})"', _code(body)):
            msg = m.group(1)
            if msg in ("Unauthorized",):   # служебный код, не текст для экрана
                continue
            assert re.search(r"[А-Яа-яЁё]", msg), f"английская ошибка: {msg}"


def test_the_screen_shows_the_balance_and_the_request():
    i = HTML.index("async function loadRefPayouts(")
    assert "/api/miniapp/referral/payouts" in HTML[i:i + 600], (
        "экран не читает заявки")
    i = HTML.index("function refPayoutRender(")
    body = HTML[i:HTML.index("\nasync function", i)]
    for phrase in ("Можно запросить", "В заявках", "Уже выплачено"):
        assert phrase in body, f"экран не говорит «{phrase}»"
    assert "status_ru" in body, "состояние заявки показывается не по-русски"
    assert "admin_note" in body, "причина отказа не доходит до получателя"
    assert "openReferral" in HTML and "loadRefPayouts()" in HTML, (
        "блок выплат ни разу не грузится")


def test_the_platform_owner_has_a_way_in():
    assert "openAdminPayouts()" in HTML, "нет плитки «Заявки на выплату»"
    assert 'id="s-admin-payouts"' in HTML, "нет экрана заявок"
    i = HTML.index("async function admPoDecide(")
    body = HTML[i:HTML.index("\n// ", i)] if "\n// " in HTML[i:] else HTML[i:i + 2500]
    assert "askConfirm(" in body, (
        "«выплачено» нажимается без подтверждения, а начисления гасятся необратимо")
    assert "askPrompt(" in body, "отказ отправляется без причины"


def test_the_dead_function_registry_is_updated():
    """Функция перестала быть мёртвой — вместе с таблицей."""
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    db = open(os.path.join(root, "database", "db.py"), encoding="utf-8").read()
    assert "INSERT INTO payout_requests" in db, "запись заявки пропала"
    # Слой API берём через tests.miniapp_source, а не по пути монолита: ручка
    # однажды переедет в свой модуль, и проверка по пути ослепнет молча.
    from tests.miniapp_source import api_source
    api = api_source()
    assert "FROM payout_requests" in api, (
        "таблица заявок снова никем не читается")


# ── Доказательство вместо правила: деньги на живой базе ─────────────────────

import asyncio  # noqa: E402  (рядом с живой проверкой, а не в шапке)

import pytest  # noqa: E402

DSN = os.getenv("INFRAGRAM_TEST_DSN", "")
live = pytest.mark.skipif(not DSN, reason="нужен живой Postgres: INFRAGRAM_TEST_DSN")


def _sql_blocks() -> tuple[str, str]:
    """Захват заявки и погашение начислений — ИЗ кода ручки, не копией."""
    code = _code(DECIDE)
    claim = re.search(r'"""(UPDATE payout_requests SET status=\'paid\'.*?)"""',
                      code, re.S)
    settle = re.search(r'"""(WITH ranked AS.*?)"""', code, re.S)
    assert claim and settle, "SQL погашения изменил форму — проверка ослепла"
    return claim.group(1), settle.group(1)


@live
def test_postgres_settles_exactly_the_paid_amount_once():
    """Три начисления по $5, выплата $10: гасятся два, третье остаётся.

    И повтор не гасит ничего: захват заявки по статусу — цена погашения.
    """
    import asyncpg

    claim_sql, settle_sql = _sql_blocks()
    uid = 991779

    async def run():
        conn = await asyncpg.connect(DSN)
        try:
            await conn.execute("DELETE FROM commission_ledger WHERE referrer_id=$1", uid)
            await conn.execute("DELETE FROM payout_requests WHERE user_id=$1", uid)
            for n in range(3):
                await conn.execute(
                    """INSERT INTO commission_ledger(referrer_id, referred_id,
                           payment_amount, commission_pct, commission_usd, status,
                           created_at)
                       VALUES($1, $2, 50, 10, 5, 'pending', NOW() + make_interval(secs => $3))""",
                    uid, 500000 + n, n)
            req = await conn.fetchval(
                """INSERT INTO payout_requests(user_id, amount_usd, method, wallet, status)
                   VALUES($1, 10, 'usdt_trc20', 'TXXXXXXXXXXXXX', 'pending')
                   RETURNING id""", uid)

            async def settle():
                row = await conn.fetchrow(claim_sql, req, None)
                if not row:
                    return None
                await conn.execute(settle_sql, int(row["user_id"]),
                                   float(row["amount_usd"] or 0))
                return row

            first = await settle()
            paid1 = await conn.fetchval(
                "SELECT COALESCE(SUM(commission_usd),0) FROM commission_ledger "
                "WHERE referrer_id=$1 AND status='paid'", uid)
            second = await settle()
            paid2 = await conn.fetchval(
                "SELECT COALESCE(SUM(commission_usd),0) FROM commission_ledger "
                "WHERE referrer_id=$1 AND status='paid'", uid)
            left = await conn.fetchval(
                "SELECT COALESCE(SUM(commission_usd),0) FROM commission_ledger "
                "WHERE referrer_id=$1 AND status='pending'", uid)
            return first is not None, float(paid1), second, float(paid2), float(left)
        finally:
            await conn.execute("DELETE FROM commission_ledger WHERE referrer_id=$1", uid)
            await conn.execute("DELETE FROM payout_requests WHERE user_id=$1", uid)
            await conn.close()

    ok, paid1, second, paid2, left = asyncio.run(run())
    assert ok, "заявку не удалось захватить с первого раза"
    assert paid1 == 10.0, f"погашено {paid1} вместо ровно выплаченных 10"
    assert second is None, (
        "второе нажатие снова захватило заявку — комиссия спишется дважды")
    assert paid2 == 10.0, f"повтор догасил начисления: {paid2}"
    assert left == 5.0, f"остаток начислений {left} вместо 5"

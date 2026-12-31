"""Массовое удаление аккаунтов называет, что именно будет стёрто.

РАЗРЫВ. Подтверждение говорило одно число — «УДАЛИТЬ N аккаунтов
безвозвратно». Но состояние аккаунта проверяется не постоянно: среди
отмеченных мог оказаться ЖИВОЙ, у которого «мёртв» осталось со старой
проверки, — и владелец уничтожал рабочую сессию, не увидев об этом ни
слова. Удаление необратимо, восстановить сессию нечем.

Замыслы 2, 7 и 8 docs/INTENT.md.
"""
from __future__ import annotations

from pathlib import Path

from tests.miniapp_source import api_function, js_function

ROOT = Path(__file__).resolve().parents[1]


def test_predprosmotr_tolko_chitaet():
    fn = api_function("accounts_mass_preview")
    for forbidden in ("DELETE FROM", "UPDATE tg_accounts", "operation_bus"):
        assert forbidden not in fn, forbidden
    assert "owner_id=$1 AND id=ANY($2::bigint[])" in fn, (
        "чужие аккаунты не считаются и не называются")
    assert "_mass_cap()" in fn, "потолок выборки тот же, что у самой операции"


def test_zhivye_i_svezhest_proverki_nazvany():
    fn = api_function("accounts_mass_preview")
    assert "('banned','deactivated','session_expired')" in fn, (
        "«живой» определяется теми же статусами, что и в списке аккаунтов")
    assert "status_checked_at IS NULL" in fn and "oldest_days" in fn
    assert "живых по статусу нет" in fn, (
        "ноль живых — это честный ответ, а не отсутствие строки")
    assert "никогда не проверялись" in fn


def test_ischeznuvshie_akkaunty_eto_otkaz():
    fn = api_function("accounts_mass_preview")
    assert "Этих аккаунтов уже нет" in fn and "404" in fn
    assert '"found": found' in fn and '"asked": len(ids)' in fn, (
        "расхождение «отмечено» и «найдено» владелец должен видеть")
    snap = (ROOT / "tests" / "miniapp_routes_snapshot.txt").read_text("utf-8")
    assert "/api/miniapp/accounts/mass/preview" in snap


def test_ekran_sprashivaet_posle_podscheta():
    fn = js_function("runAccMass")
    i_prev = fn.index("accounts/mass/preview")
    i_ask = fn.index("askConfirm(confirmMsg")
    i_run = fn.index("'/api/miniapp/accounts/mass'")
    assert i_prev < i_ask < i_run, "сперва счёт, потом вопрос, потом удаление"
    assert "op === 'delete'" in fn, "лишний запрос перед проверкой не нужен"
    assert "Не удалось проверить, что будет стёрто" in fn, (
        "сбой подсчёта нельзя выдавать за согласие владельца")
    assert "сперва «Проверить»" in fn, (
        "при живых аккаунтах у владельца должен быть другой путь")

"""Массовое вступление показывает прогноз ДО подтверждения.

РАЗРЫВ. Подтверждение называло «Всего действий: N» и молчало о времени и
о риске флуд-вейтов, хотя бот перед таким запуском показывает прогноз
(services/capacity_planner): сколько займёт, сколько придётся на аккаунт,
какие аккаунты на кулдауне и сколько аккаунтов взять безопаснее.

Замыслы 2, 7 и 8 docs/INTENT.md.
"""
from __future__ import annotations

import inspect
from pathlib import Path

from services import capacity_planner as cp
from tests.miniapp_source import api_function, js_function

ROOT = Path(__file__).resolve().parents[1]


def _plan(**kw):
    base = dict(op_type="join", total_items=100, account_count=4,
                estimated_minutes=42.0, items_per_account=25,
                risk_level="low", warnings=[], recommended_accounts=2)
    base.update(kw)
    return cp.CapacityPlan(**base)


def test_slova_nazyvayut_vremya_i_risk():
    assert cp.plan_words(_plan()) == (
        "займёт около 42 мин; по 25 на аккаунт; риск низкий")


def test_chasy_a_ne_sotni_minut():
    words = cp.plan_words(_plan(estimated_minutes=200.0))
    assert "около 3,3 ч" in words


def test_bez_akkauntov_govorim_pryamo():
    words = cp.plan_words(_plan(account_count=0, warnings=["Нет активных аккаунтов"]))
    assert words == "активных аккаунтов нет — работать некому"


def test_preduprezhdeniya_i_sovet_popadayut_v_stroku():
    words = cp.plan_words(_plan(
        risk_level="high", account_count=2, recommended_accounts=9,
        warnings=["2 аккаунта на кулдауне",
                  "Очень высокая нагрузка на аккаунты — высокий риск флуд-вейтов"]))
    assert "риск высокий" in words
    assert "2 аккаунта на кулдауне" in words
    assert "безопаснее взять аккаунтов: 9" in words


def test_sovet_ne_dayotsya_kogda_akkauntov_i_tak_khvataet():
    words = cp.plan_words(_plan(risk_level="low", account_count=9,
                                recommended_accounts=2))
    assert "безопаснее взять" not in words


def test_predprosmotr_nichego_ne_stavit():
    fn = api_function("channels_bulk_membership_preview")
    assert "operation_bus" not in fn and "submit(" not in fn
    assert "capacity_planner.plan_operation" in fn
    assert "_READY_ACCOUNTS_SQL" in fn, (
        "прогноз обязан считать по тем же аккаунтам, что возьмёт запуск")
    assert "Не удалось рассчитать прогноз операции." in fn
    snap = (ROOT / "tests" / "miniapp_routes_snapshot.txt").read_text("utf-8")
    assert "/api/miniapp/channels/bulk_membership/preview" in snap


def test_zapusk_beret_tot_zhe_otbor():
    """Отбор аккаунтов живёт в одном месте, а не переписан рядом."""
    src = (ROOT / "services" / "mini_app_channels.py").read_text("utf-8")
    assert src.count("SELECT id FROM tg_accounts WHERE id = ANY($1::bigint[])") == 1, (
        "второй такой же запрос разойдётся с первым после любой правки")
    for name in ("_mass_membership_op", "channels_bulk_membership_preview"):
        assert "_READY_ACCOUNTS_SQL" in api_function(name), name
    assert "owner_id=$2" in src and "session_str IS NOT NULL" in src


def test_ekran_sprashivaet_posle_prognoza():
    fn = js_function("submitMassMembership")
    i_prev = fn.index("bulk_membership/preview")
    i_ask = fn.index("askConfirm")
    i_run = fn.index("bulk_join")
    assert i_prev < i_ask < i_run
    assert "plan.words" in fn and "plan.total_items" in fn
    assert "Не удалось рассчитать прогноз" in fn, (
        "сбой прогноза нельзя выдавать за согласие владельца")
    assert "Не возьмём аккаунтов" in fn, (
        "выключенные и без сессии молча пропадали из подтверждения")


def test_slova_ne_dublirujut_raschet():
    src = inspect.getsource(cp.plan_words)
    for mark in ("_OP_LIMITS", "normalize_trust_score", "estimated_minutes ="):
        assert mark not in src, "второй расчёт дал бы второе, другое число"

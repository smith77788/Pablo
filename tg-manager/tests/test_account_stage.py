"""Регрессия: CRM-статусы аккаунта (stage) — паритет бэкенд↔UI и проводка.

mini_app_api не импортируется в песочнице (нет asyncpg), поэтому проверяем на
уровне исходников: (1) whitelist ACCOUNT_STAGES на бэке и карта ACC_STAGES в UI
совпадают ключ-в-ключ — иначе UI предложит статус, который бэк отвергнет 400;
(2) set_stage реально пишет в БД со скоупом owner_id; (3) meta валидирует stage.
"""
from __future__ import annotations

import os
import re
from tests.miniapp_source import api_source
from tests.miniapp_source import miniapp_source

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

EXPECTED = {"new", "warming", "ready", "in_work", "resting", "frozen", "reserve"}


def _read(rel: str) -> str:
    with open(os.path.join(ROOT, rel), encoding="utf-8") as f:
        return f.read()


def test_backend_stage_whitelist_exact():
    # Список один — в домене аккаунтов; ручки мини-аппа берут тот же объект.
    src = _read("core/domain/accounts/model.py")
    m = re.search(r"ACCOUNT_STAGES\s*=\s*frozenset\(\{([^}]*)\}\)", src)
    assert m, "ACCOUNT_STAGES не найден"
    keys = set(re.findall(r'"([a-z_]+)"', m.group(1)))
    assert keys == EXPECTED, keys
    assert "from core.domain.accounts.model import ACCOUNT_STAGES" in api_source(), (
        "мини-апп завёл свой список стадий вместо доменного")


def test_ui_stage_map_matches_backend():
    ui = miniapp_source()
    m = re.search(r"const ACC_STAGES\s*=\s*\{(.*?)\n\};", ui, re.DOTALL)
    assert m, "ACC_STAGES в UI не найден"
    keys = set(re.findall(r"\n\s*([a-z_]+):\s*\{emoji", m.group(1)))
    assert keys == EXPECTED, keys


def test_set_stage_mass_scoped_write():
    src = api_source()
    assert 'op == "set_stage"' in src
    # запись должна быть скоупнута по owner_id и множеству id (не глобальный UPDATE)
    assert re.search(
        r"UPDATE tg_accounts SET stage=\$1 WHERE owner_id=\$2 AND id=ANY", src
    ), "set_stage пишет без скоупа owner_id/id"


def test_meta_validates_stage():
    src = api_source()
    assert 'if "stage" in body' in src
    assert "not in ACCOUNT_STAGES" in src, "meta не валидирует stage по whitelist"


def test_stage_stats_scoped_and_whitelisted():
    src = api_source()
    # разбивка by_stage должна считаться по owner_id и фильтроваться whitelist'ом
    assert '"by_stage"' in src, "нет разбивки by_stage в stats"
    # Скоуп по owner_id сохранён (нет межтенантной утечки разбивки стадий).
    # Запрос считает COALESCE(stage,'new'): аккаунты без стадии попадают в 'new',
    # чтобы сумма чипов сходилась со всем флотом, а не с подмножеством со стадией.
    assert "WHERE owner_id=$1 GROUP BY COALESCE(stage,'new')" in src, (
        "by_stage считается без скоупа owner_id или не покрывает весь флот (NULL→new)"
    )
    assert 'r.get("stage") in ACCOUNT_STAGES' in src, "by_stage не фильтрует по whitelist"


def test_stage_stats_cover_whole_fleet_not_just_staged():
    """Регресс: чип «Все» показывал сумму только аккаунтов со стадией (7 из 52) —
    владелец читал это как «всего 7 аккаунтов». Разбивка обязана покрывать ВЕСЬ
    флот: аккаунты без стадии считаются 'new', а не выбрасываются условием
    stage IS NOT NULL."""
    src = api_source()
    assert "stage IS NOT NULL GROUP BY stage" not in src, (
        "by_stage снова отбрасывает аккаунты без стадии — чип «Все» занизит флот")
    assert src.count("COALESCE(stage,'new')") >= 2, (
        "обе ветки by_stage (owner и admin) должны считать NULL-стадию как 'new'")
    # Фильтр по стадии 'new' обязан включать и аккаунты без стадии (stage IS NULL),
    # иначе клик по чипу «Новый N» откроет меньше, чем обещает счётчик.
    assert "stage = ${len(args)} OR stage IS NULL" in src, (
        "фильтр 'new' не включает аккаунты без стадии — счётчик и список разойдутся")


def test_ui_stage_filter_composes_with_health():
    ui = miniapp_source()
    # Фильтрация серверная: и health-фильтр, и CRM-статус попадают в один запрос
    # (_accQuery), поэтому комбинируются на сервере, а не клиентским дофильтром.
    m = re.search(r"function _accQuery\(offset\)\s*\{(.*?)\}", ui, re.DOTALL)
    assert m, "_accQuery не найден"
    body = m.group(1)
    assert "ACC_FILTER" in body and "p.set('filter'" in body, "health-фильтр не идёт в запрос"
    assert "ACC_STAGE_FILTER" in body and "p.set('stage'" in body, "CRM-статус не идёт в запрос"
    assert "renderStageChips" in ui


def test_stage_badge_does_not_look_like_a_health_state():
    """Этап у имени не похож на состояние аккаунта (02.12.2026).

    «✅ Готов» рядом с бейджем «🔧 Нужна починка» читался как противоречие:
    этап ставит владелец, а состояние считает сервер. Этап пишется словом
    «Этап:» и без значка — значки остаются только у состояния.
    """
    ui = miniapp_source()
    i = ui.index("function stageBadge(")
    body = ui[i:ui.index("\n}\n", i)]
    assert "Этап:" in body
    assert "s.emoji" not in body

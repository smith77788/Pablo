"""Регрессия: серверная пагинация/фильтрация списка аккаунтов (снят 100-лимит).

mini_app_api не импортируется в песочнице (нет asyncpg), поэтому проверяем на
уровне исходников ключевые инварианты: WHERE всегда скоупнут owner_id; фильтр
здоровья/статуса/поиск встроены серверно; ответ несёт page.has_more/filtered_total;
UI ушёл на серверный путь (reload/loadMore/search), а не дофильтрует клиентом.
"""
from __future__ import annotations

import os
import re
from tests.miniapp_source import api_function, api_source, miniapp_html, miniapp_source

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _read(rel: str) -> str:
    with open(os.path.join(ROOT, rel), encoding="utf-8") as f:
        return f.read()


def test_where_builder_scoped_by_owner():
    src = api_source()
    m = re.search(r"def _accounts_where\(.*?\n(.*?)\n    async def accounts", src, re.DOTALL)
    assert m, "_accounts_where не найден"
    body = m.group(1)
    # owner_id=$1 — первый и обязательный клауз
    assert 'clauses = ["owner_id=$1"]' in body, "WHERE не начинается со скоупа owner_id"
    # фильтры здоровья
    for token in ("active", "cooldown", "banned"):
        assert f'flt == "{token}"' in body, f"нет ветки фильтра {token}"
    # статус — только из whitelist
    assert "stage in ACCOUNT_STAGES" in body
    # поиск по телефону/имени/username через ILIKE
    assert "ILIKE" in body and "phone" in body and "username" in body


def test_pagination_params_and_response():
    acc = api_function("accounts")
    # лимит клампится (не даём выкачать всё одним запросом), offset неотрицателен
    assert "min(200, max(1, int(qs.get(\"limit\", 100)))" in acc.replace("'", '"')
    assert "max(0, int(qs.get(\"offset\", 0))" in acc.replace("'", '"')
    # ответ несёт блок пагинации
    assert '"has_more"' in acc and '"filtered_total"' in acc
    # filtered_total считается по тому же WHERE (срез по всей таблице)
    assert "SELECT COUNT(*) FROM tg_accounts WHERE {where}" in acc


def test_ui_switched_to_server_side():
    # Список аккаунтов переехал в `mini_app/screens/accounts_list.js`, поэтому
    # ОБЪЯВЛЕНИЯ ищем по всему мини-аппу (`miniapp_source`), а не в одном
    # index.html: иначе сторож краснеет от выноса экрана, а не от пропажи
    # функциональности. Отдельно от этого `renderLoadMore` в списке больше
    # нет вовсе — у экрана свой пейджер `_accListPager`, зовущий
    # `loadMoreAccounts()`, и имени мёртвой функции здесь пинить нельзя.
    src = miniapp_source()
    for fn in ("reloadAccounts", "loadMoreAccounts", "onAccSearch", "_accQuery"):
        assert re.search(r"function\s+" + re.escape(fn) + r"\s*\(", src), (
            f"нет функции {fn} в мини-аппе")
    # «Загрузить ещё» обязано существовать и звать серверную догрузку.
    assert "loadMoreAccounts()" in src, (
        "кнопка догрузки не зовёт loadMoreAccounts — страницы со второй не видно")
    ui = miniapp_html()
    # клиентский дофильтр убран: _accFiltered отдаёт CUR_ACCS как есть
    m = re.search(r"function _accFiltered\(\)\s*\{(.*?)\}", ui, re.DOTALL)
    assert m and "return CUR_ACCS" in m.group(1), "_accFiltered всё ещё фильтрует клиентом"
    # фильтр/статус дергают серверную перезагрузку, а не renderAccounts(_accFiltered())
    assert re.search(r"function filterAcc\(mode, btn\)\s*\{[^}]*reloadAccounts\(\)", ui, re.DOTALL)
    assert re.search(r"function filterStage\(stage\)\s*\{.*?reloadAccounts\(\)", ui, re.DOTALL)

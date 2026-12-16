"""Полный разбор объекта жил только в боте, а разметку отчёта писал Telegram.

РАЗРЫВ. `services/entity_analyzer.py` — полторы тысячи строк разбора канала и
пользователя: обзор, статистика, контент, сеть, SEO, администраторы. Единственной
дверью к нему был БОТ (`bot/handlers/reg_checker.py`). В мини-аппе из всего
модуля была доступна одна дата регистрации (`/api/miniapp/reg_check`), то есть
владелец, работающий с телефона, пяти страниц отчёта не видел вовсе.

ЛОВУШКА, которая делает это место опасным. Форматтеры писались для Telegram и
отдают ЕГО HTML (`<b>`, `<code>`, `<a href>`), а внутрь попадают название
канала и имена администраторов — текст из Telegram, то есть недоверенные
данные. Вставить такой текст в разметку мини-аппа как HTML — это внедрение
скрипта с токеном владельца. Поэтому теги снимает СЕРВЕР (один помощник в
исполнителе), а экран печатает текст через `esc()`.

Вторая ловушка — порядок снятия. Сначала теги, потом сущности: в обратном
порядке `&lt;b&gt;` развернулось бы в `<b>` и было бы снято как настоящий тег,
то есть текст, который Telegram показывал бы буквально, молча исчез бы.

Третья — разбор требует СВОБОДНОГО доверенного аккаунта и занимает до минуты,
поэтому он идёт операцией, а не внутри HTTP-запроса.
"""
from __future__ import annotations

import asyncio
import json
import os
import re
import subprocess

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

import sys  # noqa: E402

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from miniapp_source import (  # noqa: E402
    api_function, api_source, miniapp_source)

HTML = miniapp_source()
WORKER = open(os.path.join(ROOT, "services", "op_worker.py"),
              encoding="utf-8").read()
OPS = open(os.path.join(ROOT, "services", "mini_app_operations.py"),
           encoding="utf-8").read()
SUBMIT = api_function("entity_analysis_submit")


def _exec_body() -> str:
    i = WORKER.index("async def _exec_entity_analysis(")
    return WORKER[i:WORKER.index("\nasync def ", i + 10)]


# ── Операция заведена целиком ──────────────────────────────────────────────

def test_the_type_is_known_to_the_bus_and_the_dispatcher():
    from services import operation_bus

    assert "entity_analysis" in operation_bus.OP_REGISTRY, (
        "тип не в реестре: любая постановка через submit падала бы ValueError")
    assert '"entity_analysis": _exec_entity_analysis,' in WORKER, (
        "исполнителя нет в диспетчере — операция встала бы навсегда")


def test_the_route_submits_an_operation_and_not_a_long_request():
    # Источник API-слоя — общей дверью: прибитый путь монолита ослепнет при
    # первом же выносе ручки в свой модуль (храповик
    # tests/test_tests_do_not_pin_the_monolith.py).
    assert '"/api/miniapp/entity_analysis", entity_analysis_submit' in api_source()
    assert '_obus.submit(' in SUBMIT, (
        "разбор идёт внутри запроса: занятый флот держал бы соединение до "
        "таймаута")
    assert '"entity_analysis", {"target": target}' in SUBMIT
    assert "PermissionError" in SUBMIT, (
        "отказ по тарифу уйдёт пятисоткой вместо честной причины")
    assert "bad_body_response(request, exc)" in SUBMIT


def test_the_target_is_validated_before_it_becomes_a_label():
    assert 'validate_string(body.get("target")' in SUBMIT, (
        "цель уходит в операцию без проверки длины")
    assert '_err("Укажите канал, группу или пользователя", 400)' in SUBMIT


# ── Текст отчёта доходит плоским ───────────────────────────────────────────

def test_the_tags_are_stripped_on_the_server():
    body = _exec_body()
    assert "_plain_text(" in body, (
        "страницы уходят на экран с HTML Telegram внутри")
    assert "_plain_text(_ea.format_export(data))" in body


def test_the_entities_are_unescaped_after_the_tags_are_gone():
    """Порядок: сначала теги, потом сущности."""
    from services.op_worker import _plain_text

    assert _plain_text("<b>Канал</b> &lt;b&gt;не тег&lt;/b&gt;") == \
        "Канал <b>не тег</b>", (
        "порядок снятия обратный: буквальный текст Telegram исчезает")
    assert _plain_text("<a href='x'>ссылка</a>") == "ссылка"
    assert _plain_text(None) == ""
    assert _plain_text("Иван &amp; Пётр") == "Иван & Пётр"


def test_a_single_broken_page_does_not_lose_the_report():
    body = _exec_body()
    assert "Эта часть отчёта не собралась." in body, (
        "одна сломанная страница роняет весь отчёт")


def test_an_analysis_without_a_free_account_says_what_is_missing():
    body = _exec_body()
    assert "нужен свободный доверенный аккаунт" in body, (
        "пустой отчёт вместо причины: владелец ищет поломку там, где просто "
        "занят флот")
    assert 'data.get("entity_id")' in body


def test_a_numeric_target_goes_as_a_number():
    """По строке разбор ищет @имя, по числу считает дату по интерполяции id."""
    body = _exec_body()
    assert "cleaned.isdigit()" in body and "int(target_raw)" in body


def test_the_pages_are_bounded():
    body = _exec_body()
    assert "[:4000]" in body and "[:8000]" in body, (
        "страница без потолка: отчёт лежит в jsonb результата операции")


# ── Карточка операции отдаёт отчёт ─────────────────────────────────────────

def test_the_operation_card_passes_the_report_through():
    assert '_res.get("pages")' in OPS, "отчёт не доходит до экрана"
    assert 'd["report"]' in OPS
    assert "_pages[:12]" in OPS, "число страниц без потолка"


# ── Экран печатает отчёт как ДАННЫЕ ────────────────────────────────────────

def _opdetail() -> str:
    i = HTML.index("async function openOpDetail(")
    return HTML[i:HTML.index("\n}\n", i)]


def test_the_screen_escapes_the_report():
    body = _opdetail()
    assert "esc(pg.text||'')" in body, (
        "текст отчёта уходит в разметку как HTML: внутри имена из Telegram")
    assert "esc(pg.title" in body


def test_the_report_text_does_not_ride_in_an_attribute():
    body = _opdetail()
    assert "opCopyReport()" in body and "OPDET_REPORT = _rep.export" in body, (
        "килобайты чужого текста с кавычками в атрибуте обработчика порвали "
        "бы разметку")
    assert "opCopyReport(${" not in body


def test_a_partial_analysis_is_called_partial_on_the_screen():
    body = _opdetail()
    assert "_rep.partial" in body and "Разбор частичный" in body


def test_the_door_is_on_the_screen_and_the_script_is_there():
    assert 'onclick="openEntityAnalysisModal()"' in HTML, (
        "кнопки разбора нет ни на одном экране")
    assert "async function submitEntityAnalysis()" in HTML
    assert "entity_analysis:'Полный разбор объекта'" in HTML, (
        "в списке операций владелец увидит сырой тип операции")


def test_the_report_renders_in_node_with_a_hostile_name():
    """Название канала с тегом не должно стать разметкой."""
    js = r"""
const esc = s => String(s === null || s === undefined ? '' : s)
  .replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/>/g,'&gt;')
  .replace(/"/g,'&quot;').replace(/'/g,'&#39;');
const rep = {pages: [{title: "📊 Обзор",
                      text: "<img src=x onerror=alert(1)>Канал"}],
             export: "", partial: false};
let html = '';
html += '<div>' + rep.pages.map((pg, i) => `
  <details ${i===0?'open':''}><summary>${esc(pg.title||('Страница '+(i+1)))}</summary>
  <div>${esc(pg.text||'')}</div></details>`).join('') + '</div>';
console.log(JSON.stringify({html}));
"""
    out = subprocess.run(["node", "-e", js], capture_output=True, text=True,
                         timeout=30)
    assert out.returncode == 0, out.stderr
    html = json.loads(out.stdout)["html"]
    assert "onerror" in html, "проверка смотрит не на тот текст"
    assert "<img" not in html, "имя из Telegram стало разметкой"
    assert "&lt;img" in html


# ── Исполнитель на заглушках ───────────────────────────────────────────────

def test_the_executor_builds_six_pages_from_a_fake_analysis(monkeypatch):
    from services import entity_analyzer as ea
    from services import op_worker

    data = {"entity_id": 777, "entity_type": "channel", "title": "Канал <b>Х</b>",
            "created_at": None}

    async def fake(pool, owner_id, target):
        assert target == "@kanal"
        return data

    monkeypatch.setattr(ea, "analyze_telegram_object", fake)
    monkeypatch.setattr(ea, "PAGE_FORMATTERS",
                        {i: (lambda d, n=i: f"<b>страница {n}</b>")
                         for i in range(6)})
    monkeypatch.setattr(ea, "format_export", lambda d: "<b>выгрузка</b>")

    res = asyncio.run(op_worker._exec_entity_analysis(
        None, None, 1, 42, {"target": "@kanal"}))
    assert res["status"] == "done", res
    assert len(res["pages"]) == 6, res["pages"]
    assert res["pages"][0]["text"] == "страница 0", res["pages"][0]
    assert "<b>" not in json.dumps(res, ensure_ascii=False), (
        "теги Telegram доехали до результата операции")
    assert res["export"] == "выгрузка"
    assert "Канал" in res["summary"]


def test_an_empty_target_is_refused_by_the_executor():
    from services import op_worker

    res = asyncio.run(op_worker._exec_entity_analysis(None, None, 1, 42, {}))
    assert res["status"] == "failed"
    assert re.search(r"[А-Яа-я]", res["summary"]), (
        "причина отказа не по-русски")

"""Когда квота ИИ кончалась, ИИ замолкал молча — и причину не показывал никто.

РАЗРЫВ. `services/llm_gate` — диспетчер обращений к ИИ: ответ 429 ставит
модель (или весь провайдер на суточной квоте) на паузу до момента сброса,
паузы лежат в `llm_cooldowns`, переживают рестарт и видны всем процессам, а
`llm_usage` считает запросы, успехи и упоры в лимит по провайдерам и дням.

Для экрана у движка даже написаны две готовые двери: `usage_today()` с
docstring «(для экрана)» и `active_pauses()`. Их не звал НИКТО — ни бот, ни
мини-апп, ни один фоновый цикл (проверено поиском по репозиторию). То есть
когда квота кончалась, ИИ замолкал молча: виртуальный администратор не писал
посты, ИИ-менеджер не отвечал, и узнать причину можно было только из логов.
Это ровно тот класс, что описан в CLAUDE.md: мёртвая функция опасна не
строками, а тем, что ЖДЁТ вызова — и здесь она ждала его с готовым под экран
ответом.

ЧТО СТАЛО. `GET /api/miniapp/admin/llm_quota` и раздел «🧠 Квота ИИ» на
экране статистики сервиса: сначала паузы (это и есть ответ на «почему ИИ
молчит»), потом расход за сутки по провайдерам.

ПОЧЕМУ ТОЛЬКО ВЛАДЕЛЬЦУ ПЛАТФОРМЫ. У `llm_usage` ключ (day, provider) —
владельца в нём нет вовсе, потому что квота провайдера общая на всю
установку. Отдавать эти числа любому пользователю мини-аппа значило бы
показывать ему состояние чужой инфраструктуры.

ПОЧЕМУ ДОЛЯ УПОРОВ — ПО ВСЕМ ПРОВАЙДЕРАМ. Это та цифра, по которой видно,
что квоты уже не хватает. Посчитанная по одной показанной строке, она
занижалась бы ровно тогда, когда тревожнее всего.
"""
from __future__ import annotations

import os
import pathlib

ROOT = pathlib.Path(__file__).resolve().parents[1]

import sys  # noqa: E402

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from miniapp_source import api_function, api_routes, miniapp_source  # noqa: E402

HTML = miniapp_source()
GATE = (ROOT / "services" / "llm_gate.py").read_text(encoding="utf-8")
HANDLER = api_function("admin_llm_quota")


def _screen() -> str:
    i = HTML.index("async function loadAdminLlmQuota(")
    return HTML[i:i + 4200]


def test_the_door_exists():
    assert "/api/miniapp/admin/llm_quota" in api_routes(), (
        "квота ИИ снова видна только в логах")


def test_the_engines_own_doors_are_the_ones_used():
    """У движка готовый ответ под экран: второй такой же — второй источник."""
    assert "usage_today()" in HANDLER and "active_pauses()" in HANDLER, (
        "расход и паузы считаются не движком — второй источник правды")
    assert "FROM llm_usage" not in HANDLER, (
        "обработчик читает таблицу сам, минуя дверь движка")
    assert "async def usage_today(" in GATE and "async def active_pauses(" in GATE


def test_the_door_is_for_the_platform_owner_only():
    """У llm_usage ключ (day, provider) — владельца в нём нет вовсе."""
    assert "_is_admin(uid)" in HANDLER, (
        "состояние общей инфраструктуры отдаётся любому пользователю")
    assert "403" in HANDLER, "отказ по праву отдаётся не своим кодом"


def test_the_limited_share_covers_every_provider():
    assert '"limited_share"' in HANDLER
    i = HANDLER.index("limited = sum(")
    assert "for r in usage" in HANDLER[i:i + 120], (
        "доля упоров считается по показанной строке — она занизится ровно "
        "тогда, когда квоты не хватает")
    assert '"paused_now"' in HANDLER, "число пауз не отдаётся"


def test_the_pause_is_the_answer_and_comes_first():
    screen = _screen()
    pi = screen.index("Сейчас на паузе")
    ui = screen.index("За сегодня")
    assert pi < ui, (
        "расход показан раньше пауз, а пауза — это и есть ответ на «почему "
        "ИИ молчит»")
    assert "ни одного запроса" in screen, (
        "не сказано, что пауза останавливает запросы полностью")
    assert "Пауз по лимитам нет" in screen, (
        "отсутствие пауз показано пустотой, а это ответ")


def test_zero_calls_is_not_called_everything_is_fine():
    screen = _screen()
    assert "обращений к ИИ не было" in screen, (
        "ноль запросов за сутки показан как «всё хорошо», хотя это значит, "
        "что ИИ не звали вовсе или учёт не пишется")
    assert "errHtml(" in screen, "сбой запроса не отличается от «пауз нет»"


def test_the_section_is_on_the_screen_and_loads_with_it():
    assert 'id="admLlmQuota"' in HTML, "раздела нет в разметке"
    i = HTML.index("async function openAdminStats() {")
    body = HTML[i:HTML.index("async function loadAdminLlmQuota(", i)]
    assert "loadAdminLlmQuota()" in body, (
        "раздел не грузится при открытии экрана — он пуст всегда")
    assert "Квота ИИ" in HTML

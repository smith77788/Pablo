"""Статус аккаунта подписан одними словами на всех экранах.

РАЗРЫВ. Словарь подписей один на продукт (`account_status.RU_LABEL`) — так и
написано в самом словаре. Но экран диагностики держал свой набор слов и
печатал «заблокирован», «удалён», «сессия истекла» там, где остальной продукт
говорит «забанен», «аккаунт удалён», «сессия отозвана». Один и тот же аккаунт
читался по-разному на соседних экранах, и владелец не мог понять, одно это
состояние или разные.

ЧТО ТЕПЕРЬ. Снимок диагностики отдаёт подписи из словаря
(`account_status_ru`), а экран их предпочитает. Свои слова у экрана остались
только там, где словаря нет: живые и переходные состояния (в работе, прогрев,
остывание, карантин, пауза) — они не статусы «мёртвости» и в словаре не
живут.
"""
from __future__ import annotations

import re
from pathlib import Path

from services import account_status
from tests.miniapp_source import js_function

ROOT = Path(__file__).resolve().parents[1]
SCREEN = ROOT / "mini_app" / "screens" / "diagnostics.js"


def _front_map() -> dict[str, str]:
    src = SCREEN.read_text(encoding="utf-8")
    m = re.search(r"const DG_ACC_STATUS_RU = \{(.*?)\n\};", src, re.S)
    assert m, "словарь подписей на экране не найден"
    return dict(re.findall(r"(\w+)\s*:\s*'([^']*)'", m.group(1)))


def test_the_screen_keeps_no_second_word_for_a_known_status():
    clash = sorted(set(_front_map()) & set(account_status.RU_LABEL))
    assert not clash, (
        f"у этих статусов на экране свои слова: {clash} — тот же аккаунт "
        "читается иначе, чем во всём остальном продукте")


def test_the_screen_prefers_the_words_from_the_server():
    fn = js_function("dgAccStatusRu")
    assert "DG_ACC_STATUS_SRV" in fn, "подписи с сервера не используются"
    src = SCREEN.read_text(encoding="utf-8")
    assert "account_status_ru" in src, "экран не забирает подписи из снимка"


def test_the_snapshot_sends_the_words_from_the_one_dictionary():
    src = (ROOT / "services" / "analytics_dashboard.py").read_text(encoding="utf-8")
    assert '"account_status_ru"' in src, "снимок не отдаёт подписи"
    assert "_acc_status.ru_label(" in src, (
        "подписи собираются не из словаря — появится третий набор слов")


def test_the_screen_still_names_the_live_states():
    """Прогрев и остывание словарю не принадлежат: их подписи обязаны остаться."""
    front = _front_map()
    for code in ("warming", "cooldown", "active", "paused", "quarantine"):
        assert front.get(code), f"пропала подпись живого состояния «{code}»"


def test_no_python_module_keeps_its_own_words_for_a_known_status():
    """Второй набор слов на сервере — та же беда, что и на экране.

    `behavioral_engine` держал свой словарь и подписывал «деактивирован»,
    «сессия истекла», «удалён» там, где продукт говорит «аккаунт удалён»,
    «сессия отозвана», «аккаунт удалён в Telegram».
    """
    # ОСОЗНАННОЕ исключение: это не подписи, а объяснения причины выбытия
    # целыми предложениями («нужна повторная авторизация»). Они живут рядом с
    # подписями и заменить их подписью нельзя — иначе уведомление перестанет
    # говорить, что делать.
    allowed = {"account_monitor.py"}
    guilty = []
    for path in (ROOT / "services").glob("*.py"):
        if path.name == "account_status.py" or path.name in allowed:
            continue
        src = path.read_text(encoding="utf-8")
        for m in re.finditer(r"\{[^{}]{0,400}?\}", src, re.S):
            body = m.group(0)
            keys = set(re.findall(r"[\"']([a-z_]+)[\"']\s*:", body))
            known = keys & set(account_status.RU_LABEL)
            # Словарь считается вторым набором, если подписывает хотя бы два
            # статуса словаря русскими словами.
            if len(known) >= 2 and re.search(r"[А-Яа-яЁё]", body):
                line = src.count(chr(10), 0, m.start()) + 1
                guilty.append(f"{path.name}:{line} [{sorted(known)[:3]}]")
    assert not guilty, (
        "эти наборы подписывают статусы своими словами вместо "
        f"account_status.ru_label:\n  " + "\n  ".join(guilty))

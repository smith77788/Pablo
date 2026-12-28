"""Замысел продукта не может молча исчезнуть из поля зрения агентов.

09.08.2026 исходное ТЗ Infragram (`.botmother/*`) удалили «чтобы сэкономить
контекст и кредиты агентов» и вместе с ним убрали из CLAUDE.md строку, которая
указывала на него. Файлы вернули 04.09, указатель — нет. До 09.08 агенты
ссылались на ТЗ в 237 правках из 2235, после — в 11 из 6245, и продукт местами
ушёл не туда, куда задумывал владелец.

28.12.2026 владелец подтвердил замысел по пунктам: `docs/INTENT.md`. Здесь
проверяется, что файл на месте, что в нём все 13 пунктов с ответами владельца и
что CLAUDE.md — файл, который подставляется в каждую сессию агента, — указывает
на него. Убрать или переписать замысел можно только вместе с этим тестом, то
есть на виду, с разрешения владельца.
"""
from __future__ import annotations

import pathlib
import re

ROOT = pathlib.Path(__file__).resolve().parents[1]
INTENT = ROOT / "docs" / "INTENT.md"


def _rows() -> dict[int, tuple[str, str]]:
    rows = {}
    for line in INTENT.read_text(encoding="utf-8").splitlines():
        m = re.match(r"\|\s*(\d+)\s*\|(.+)\|(.+)\|\s*$", line)
        if m:
            rows[int(m.group(1))] = (m.group(2).strip(), m.group(3).strip())
    return rows


def test_the_intent_file_holds_all_thirteen_points_with_the_owners_answers():
    rows = _rows()
    assert sorted(rows) == list(range(1, 14)), sorted(rows)
    for n, (claim, answer) in rows.items():
        assert len(claim) > 20, f"пункт {n} пуст"
        assert answer, f"у пункта {n} нет ответа владельца"


def test_the_owners_corrections_are_kept_as_he_said_them():
    rows = _rows()
    assert "мини-апп" in rows[3][0] and "Нет" in rows[3][1], "главный интерфейс — мини-апп"
    assert "без потерь ресурсов и флота" in rows[4][0]
    assert "несколько разных проектов" in rows[1][0]
    assert "без новых экранов" in rows[6][0]


def test_every_agent_session_is_pointed_at_the_intent():
    claude = (ROOT / "CLAUDE.md").read_text(encoding="utf-8")
    assert "docs/INTENT.md" in claude, "CLAUDE.md больше не указывает на замысел — так его и потеряли 09.08"


def test_the_original_spec_is_still_there_for_details():
    assert (ROOT / ".botmother" / "01_CORE_CONTEXT.md").exists()
    assert (ROOT / ".botmother" / "16_DEFINITION_OF_DONE.md").exists()

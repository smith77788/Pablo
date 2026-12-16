"""Объединение публикации/рассылки в один модуль (без дублей входов).

Владелец: «Быстрый пост», «Массовая публикация» и «Рассылки» — один функционал,
разбитый на три модуля. Объединено в один экран «Публикация / Рассылка»:
  • выбор получателя вверху (подписчики бота / ЛС ведут в свои потоки — разный
    транспорт доставки);
  • публикация в каналы с режимом «Все / Выбрать вручную» — режим «Выбрать»
    поглощает бывший «Быстрый пост» (тот же backend mass_publish);
  • отдельные входы «Быстрый пост» убраны из плиток/дашборда/лаунчера.

ПОЧЕМУ ЭКРАН НЕ НАДО ВОЗВРАЩАТЬ (22.10.2026, после трёх кругов). Экран
«Быстрый пост» удаляли, воскрешали и удаляли снова: удаление делалось ради
зелёного CI, возврат — голым `Revert` без единого слова почему. Обе стороны
были по-своему правы, и вот в чём: у «Быстрого поста» было ДВА умения,
которых на едином экране не было, — чипы-пресеты текста и быстрый срок
(«через 3 часа») вместо выбора даты. Пока их не перенесли, каждое удаление
действительно забирало у владельца работающую возможность, и возврат был
оправдан.

Теперь перенесены оба: `mpPresetRow` + `mpPreset` (те же POST_PRESETS) и
чипы `mpSchedIn(...)`, которые заполняют ТО ЖЕ поле даты, а не заводят второй
механизм расписания. После этого у «Быстрого поста» не осталось ничего
своего: тот же backend (_exec_mass_publish), те же каналы, тот же спинтакс,
та же вставка шаблона, — а на едином экране сверх того есть совет редактора,
канарейка, повтор с правильными подписями и подтверждение, называющее число
каналов. Поэтому экран удалён, а не возвращён.

Ручка /api/miniapp/quick_post и тип операции quick_post ЖИВЫ и удалению не
подлежат: ими пользуются бот и op_worker (см. _RECURRING_OK_OPS). Удалён
только дублирующий экран мини-аппа.
"""
from __future__ import annotations

import re
from pathlib import Path
from tests.miniapp_source import miniapp_source

ROOT = Path(__file__).resolve().parents[1]
HTML = miniapp_source()


def test_single_screen_has_recipient_selector():
    # Экран публикации ведёт в оба смежных потока рассылки (единый вход).
    i = HTML.index('id="s-masspub"')
    j = HTML.index('</div>\n\n<!--', i) if '</div>\n\n<!--' in HTML[i:] else i + 4000
    seg = HTML[i:i + 4000]
    assert 'openBcastPick()' in seg, "единый экран ведёт к рассылке подписчикам бота"
    assert 'openDmCampaigns()' in seg, "единый экран ведёт к рассылке в ЛС"
    assert 'id="mpScope"' in seg and 'mpScopeToggle()' in seg, "есть выбор Все/Выбрать каналы"
    assert 'id="mpChannels"' in seg, "есть список каналов для ручного выбора"


def test_manual_pick_absorbs_quick_post():
    # sendMassPublish умеет режим ручного выбора (channel_ids из отмеченных).
    i = HTML.index("async function sendMassPublish()")
    j = HTML.index("\nasync function ", i + 1)
    body = HTML[i:j]
    assert "scope === 'pick'" in body
    assert "pickedIds = [...MP_PICKED]" in body
    assert "channel_ids = pickedIds" in body


def test_quick_post_entry_points_removed():
    # Ни одной кнопки/плитки/пункта, ведущих на openQuickPost, не осталось —
    # быстрый пост поглощён единым экраном.
    assert 'onclick="openQuickPost()"' not in HTML
    assert "fn:'openQuickPost'" not in HTML
    # плитки-дубли «Быстрый пост» тоже убраны
    assert HTML.count(">Быстрый пост<") == 0


def test_single_publish_tile_label():
    # Осталась одна метка входа — «Публикация / рассылка», без раздельных
    # «Массовая публикация» + «Быстрый пост» плиток.
    assert "Публикация / рассылка" in HTML

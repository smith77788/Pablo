"""Срез архива по направлению существовал на сервере и не имел чипа на экране.

`/api/miniapp/vault/chat/{id}/messages` принимает `direction=in|out` и фильтр
доходит до `vault_service.list_messages`. На экране диалога стояли ровно три
чипа — «📎 Медиа», «🗑 Удалённые», «✏️ Изменённые», — и выбрать «только его
сообщения» или «только мои» было нельзя: в архиве на тысячи сообщений это
ручной просмотр вместо среза.

Вторая половина находки — ФОРМА запроса. Хвост собирался одной формулой
`'?'+VAULT_FILTER+'=1'`, то есть любой новый чип уехал бы как булев параметр:
`direction=in` превратился бы в `in=1`, которого ручка не знает, и срез молча
показал бы всё подряд — «работает» на вид и неверно по сути. Поэтому хвост
собирает отдельная дверь `vaultFilterQS()`.

Падает без фикса: чипов направления в разметке нет, `vaultFilterQS` не
существует, а оба вызова ручки клеят `=1` к значению фильтра.
"""
import pathlib
import re

import pytest

from tests.miniapp_source import miniapp_html

_ROOT = pathlib.Path(__file__).resolve().parent.parent
SCREEN = (_ROOT / "mini_app" / "screens" / "vault_dialogs.js").read_text(encoding="utf-8")
SERVER = (_ROOT / "services" / "mini_app_vault.py").read_text(encoding="utf-8")


def js_function(name: str) -> str:
    """Тело функции экрана по настоящим скобкам, а не по окну длины."""
    i = SCREEN.index("function " + name + "(")
    start = SCREEN.index("{", i)
    depth = 0
    for j in range(start, len(SCREEN)):
        if SCREEN[j] == "{":
            depth += 1
        elif SCREEN[j] == "}":
            depth -= 1
            if depth == 0:
                return SCREEN[start:j + 1]
    raise AssertionError("не закрыта функция " + name)


def _chips() -> dict[str, str]:
    html = miniapp_html()
    i = html.index('<span class="vfilter on" data-f="all"')
    block = html[i:html.index("</div>", i)]
    return dict(re.findall(r'data-f="([a-z_]+)"[^>]*>([^<]+)</span>', block))


@pytest.mark.parametrize("key,word", [("in", "Входящие"), ("out", "Исходящие")])
def test_the_screen_offers_both_directions(key, word):
    chips = _chips()
    assert key in chips, f"чипа направления «{word}» на экране нет: {sorted(chips)}"
    assert word in chips[key]


def test_the_chips_name_only_slices_the_server_knows():
    for key in _chips():
        if key == "all":
            continue
        if key in ("in", "out"):
            assert 'q.get("direction")' in SERVER
            continue
        assert f'q.get("{key}")' in SERVER, (
            f"чип «{key}» шлёт параметр, которого ручка архива не читает"
        )


def test_the_direction_goes_as_a_value_not_as_a_flag():
    fn = js_function("vaultFilterQS")
    assert "'direction=' + VAULT_FILTER" in fn or '"direction=" + VAULT_FILTER' in fn, (
        "направление обязано уходить значением (direction=in), а не флагом"
    )
    # Булевы срезы остаются булевыми.
    assert "'=1'" in fn or '"=1"' in fn


@pytest.mark.parametrize("fname", ["reloadVaultChat", "loadOlderVaultMessages"])
def test_both_calls_build_the_tail_through_the_one_door(fname):
    fn = js_function(fname)
    assert "vaultFilterQS()" in fn, f"{fname} собирает хвост мимо общей двери"
    assert "VAULT_FILTER+'=1'" not in fn.replace(" ", "")


def test_the_empty_slice_still_says_the_chat_is_not_empty():
    fn = js_function("reloadVaultChat")
    assert "снимите срез" in fn, (
        "под срезом «пусто» нельзя говорить «архив пуст» — это неверная причина"
    )

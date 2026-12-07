"""Счётчики над списками склоняются: «1 бот», «3 канала», «21 аккаунт».

Раньше подпись над списком ботов, каналов и аккаунтов всегда стояла во
множественном числе родительного падежа — «1 ботов», «3 каналов».
"""
import json
import re
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1] / "mini_app"
INDEX = (ROOT / "index.html").read_text(encoding="utf-8")
BOTS = (ROOT / "screens/bots_list.js").read_text(encoding="utf-8")
ACCS = (ROOT / "screens/accounts_list.js").read_text(encoding="utf-8")


def _fn(src, name):
    m = re.search(r"\nfunction " + name + r"\([\s\S]*?\n}\n", src)
    assert m, name
    return m.group(0)


def _run(js):
    out = subprocess.run(["node", "-e", js], check=False, capture_output=True, text=True, timeout=30)
    assert out.returncode == 0, out.stderr
    return json.loads(out.stdout)


def test_bot_counter_is_declined():
    js = _fn(INDEX, "plural") + _fn(BOTS, "_botsCountLabel") + (
        "console.log(JSON.stringify([0,1,3,5,11,21,22,112].map(_botsCountLabel)))")
    assert _run(js) == ["", "1 бот", "3 бота", "5 ботов", "11 ботов", "21 бот", "22 бота", "112 ботов"]


def test_channel_counter_is_declined():
    """Подпись плитки «Каналы» склоняется там, где её теперь печатают.

    Отдельной `_chCountLabel` больше нет: счётчик каналов переехал в плитку
    (`m-ch-cnt`, screens/accounts_list.js), а срезы показывают число чипами.
    Проверка по имени удалённой функции краснела на переезде, а не на
    пропавшем склонении, поэтому проверяем ЖИВУЮ строку: что её собирает
    `plural` с тремя формами, и что сам `plural` склоняет верно.
    """
    line = next(ln for ln in ACCS.split("\n") if "'m-ch-cnt'" in ln)
    assert "plural(" in line and "'канал', 'канала', 'каналов'" in line, (
        "подпись плитки «Каналы» снова печатается без склонения: " + line.strip())
    js = (_fn(INDEX, "plural")
          + "console.log(JSON.stringify([1,4,25,2].map("
          + "n => n + ' ' + plural(n, 'канал', 'канала', 'каналов'))))")
    assert _run(js) == ["1 канал", "4 канала", "25 каналов", "2 канала"]


def test_no_undeclined_counter_left():
    for src in (INDEX, BOTS, ACCS):
        assert not re.search(r"\+\s*' (ботов|каналов|аккаунтов)'\)?;", src)

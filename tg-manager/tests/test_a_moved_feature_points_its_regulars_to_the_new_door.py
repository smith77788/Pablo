"""Функция переехала — кто ходил старым путём, видит, куда.

РАЗРЫВ (06.12.2026). Компактная главная убрала плитку Хранилища в свёрнутый
блок; владелец решил, что Хранилище удалили. Геном теперь ловит, когда дверь
пропала совсем, но переезд — дверь убрали, функция рядом в «Разделах» — для
продукта не потеря, а для человека с привычным путём потеря.

Механизм: геном сам выводит переезды из разницы версий
(`functional_genome.moves`), мини-апп показывает указатель только тем, у кого
в личной истории кликов есть старый вызов, один раз и не дольше 45 дней
(`mini_app/screens/door_moves.js`). Здесь проверяется вся цепочка: вывод
переезда, равенство блока данных геному, подключение на главной и поведение
самого указателя в node.
"""
from __future__ import annotations

import importlib.util
import json
import pathlib
import shutil
import subprocess
import sys

import pytest

ROOT = pathlib.Path(__file__).resolve().parents[1]
_PATH = ROOT / "deploy" / "scripts" / "functional_genome.py"
_spec = importlib.util.spec_from_file_location("functional_genome_moves", _PATH)
fg = importlib.util.module_from_spec(_spec)
sys.modules["functional_genome_moves"] = fg
_spec.loader.exec_module(fg)

JS = (ROOT / "mini_app" / "screens" / "door_moves.js").read_text(encoding="utf-8")
HTML = (ROOT / "mini_app" / "index.html").read_text(encoding="utf-8")


def test_the_vault_case_becomes_a_move_and_not_a_loss():
    """Тот самый случай: плитка с главной ушла, дверь есть в «Разделах»."""
    old = {"features": {"home:Хранилище": {
        "kind": "home_tile", "title": "Хранилище", "where": "Главная",
        "entry": "openVault()", "opener": "openVault", "depth": 0}}}
    cur = {"features": {"tile:Хранилище": {
        "kind": "catalogue_tile", "title": "Хранилище", "where": "Разделы → Продажи",
        "entry": "openVault()", "opener": "openVault", "depth": 0}}}
    got = fg.moves(old, cur, {"openVault": 0}, "2026-12-26")
    assert got == [{"id": "home:Хранилище>tile:Хранилище", "opener": "openVault",
                    "was": "openVault()", "title": "Хранилище", "from": "Главная",
                    "to": "Разделы → Продажи", "entry": "openVault()", "since": "2026-12-26"}]


def test_a_buried_or_lost_feature_is_not_dressed_up_as_a_move():
    old = {"features": {"home:Хранилище": {
        "kind": "home_tile", "title": "Хранилище", "where": "Главная",
        "entry": "openVault()", "opener": "openVault", "depth": 0}}}
    door = {"features": {"tile:Хранилище": {
        "kind": "catalogue_tile", "title": "Хранилище", "where": "Разделы → Продажи",
        "entry": "openVault()", "opener": "openVault", "depth": 0}}}
    assert fg.moves(old, door, {"openVault": 2}, "2026-12-26") == [], "закопанное — не переезд"
    assert fg.moves(old, {"features": {}}, {"openVault": 1}, "2026-12-26") == [], (
        "без новой двери указывать некуда — это работа diff, а не указателя")


def test_one_dispatcher_with_different_targets_is_not_confused():
    """goTab('more') и goTab('accounts') — разные двери одной функции."""
    old = {"features": {"home:Ещё": {"kind": "home_tile", "title": "Ещё", "where": "Главная",
                                      "entry": "goTab('more')", "opener": "goTab", "depth": 0}}}
    cur = {"features": {"home:Аккаунты": {"kind": "home_tile", "title": "Аккаунты", "where": "Главная",
                                          "entry": "goTab('accounts')", "opener": "goTab", "depth": 0}}}
    assert fg.moves(old, cur, {"goTab": 0}, "2026-12-26") == []


def test_the_app_carries_exactly_the_recorded_moves():
    genome = fg.load()
    assert fg.js_in_sync(genome), (
        "блок данных door_moves.js разошёлся с геномом — "
        "python deploy/scripts/functional_genome.py --write")
    ids = {m["id"] for m in genome.get("door_moves", [])}
    assert "home:Хранилище>tile:Хранилище" in ids, "переезд Хранилища не записан"


def test_the_home_screen_asks_for_the_pointer():
    assert '<script src="screens/door_moves.js"></script>' in HTML
    home = HTML[HTML.index('id="s-home"'):HTML.index('id="homeProjectsFold"')]
    assert 'id="doorMoves"' in home, "указателю негде появиться на главной"
    load_home = HTML[HTML.index("async function loadHome()"):]
    load_home = load_home[:load_home.index("\n}\n")]
    assert "doorMovesHome()" in load_home, "главная не зовёт указатель"


_RUN = r"""
const vm = require('vm');
const store = {};
const box = {innerHTML: ''};
const calls = [];
const ctx = {
  localStorage: {getItem: k => (k in store ? store[k] : null), setItem: (k, v) => { store[k] = String(v); }},
  document: {getElementById: id => (id === 'doorMoves' ? box : null)},
  esc: s => String(s), replayAction: c => calls.push(c), _freqLoad: () => usage,
  openVault() {}, Date, JSON, Number, Set, Object, String,
};
let usage = {};
ctx.window = ctx;
vm.createContext(ctx);
vm.runInContext(process.argv[1] + '\nthis.DOOR_MOVES = DOOR_MOVES; this.pending = doorMovesPending;', ctx);
const DAY = 86400000;
ctx.DOOR_MOVES.length = 0;
ctx.DOOR_MOVES.push({id: 'home:Хранилище>tile:Хранилище', opener: 'openVault', was: 'openVault()',
  title: 'Хранилище', from: 'Главная', to: 'Разделы → Продажи', entry: 'openVault()', since: '2026-12-26'});
const now = Date.parse('2026-12-27');
const out = {};
out.stranger = ctx.pending({}, {}, now).length;
out.regular = ctx.pending({'openVault();': {count: 3}}, {}, now).length;
out.seen = ctx.pending({'openVault()': {count: 3}}, {'home:Хранилище>tile:Хранилище': 1}, now).length;
out.expired = ctx.pending({'openVault()': {count: 3}}, {}, now + 60 * DAY).length;
usage = {'openVault()': {count: 3}};
ctx.Date = {now: () => now, parse: Date.parse};
vm.runInContext('doorMovesHome()', ctx);
out.shown = box.innerHTML.includes('Разделы → Продажи');
vm.runInContext('doorMoveOpen(0)', ctx);
out.opened = calls.join(',');
out.goneAfterOpen = box.innerHTML === '';
vm.runInContext('doorMovesHome()', ctx);
out.staysGone = box.innerHTML === '';
console.log(JSON.stringify(out));
"""


@pytest.mark.skipif(not shutil.which("node"), reason="нужен node")
def test_the_pointer_reaches_only_those_who_walked_the_old_path():
    res = subprocess.run(["node", "-e", _RUN, JS], capture_output=True, text=True, timeout=60, check=False)
    assert res.returncode == 0, res.stderr[-1500:]
    out = json.loads(res.stdout.strip().splitlines()[-1])
    assert out == {"stranger": 0, "regular": 1, "seen": 0, "expired": 0, "shown": True,
                   "opened": "openVault()", "goneAfterOpen": True, "staysGone": True}, out

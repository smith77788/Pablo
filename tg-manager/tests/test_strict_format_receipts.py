"""Malformed JSON values must not become dates or confirmed monetary totals."""
import json
import os
from pathlib import Path
import subprocess
import sys

import pytest

from tests.browser_env import browser_missing_reason

from tests.miniapp_source import js_function


def run(js):
    out = subprocess.run(["node", "-e", js], capture_output=True, text=True, timeout=30)
    assert out.returncode == 0, out.stderr
    return json.loads(out.stdout)


def test_malformed_json_timestamp_is_not_coerced_into_a_date():
    js = js_function("dtOf") + js_function("dt") + js_function("ago")
    items = [False, True, [], [2026], {}, "2026", "  ", "2026-02-30", "2026-04-31T10:00:00Z"]
    got = run(js + "console.log(JSON.stringify(" + json.dumps(items) + ".map(v=>[dt(v),ago(v)])))")
    assert all(row == ["", ""] for row in got), got


def test_valid_formats_and_future_age_are_distinct():
    js = js_function("dtOf") + js_function("dt") + js_function("ago")
    got = run(js + """console.log(JSON.stringify([
      dt('2026-12-25T10:00:00.123456+00:00'),dt('2026-12-25','d'),dt(1766620800),
      dt(new Date('2026-12-25T10:00:00Z')),ago(Date.now()+3600000)
    ]))""")
    assert all("202" in x for x in got[:4]), got
    assert got[4] == "через 1 ч"


def test_exact_numbers_reject_non_decimal_json_coercion():
    js = js_function("exactNum")
    bad = [False, True, [], [1], {}, " ", "0x10", "0b10", "Infinity", "NaN"]
    got = run(js + "console.log(JSON.stringify(" + json.dumps(bad) + ".map(v=>exactNum(v))))")
    assert all(v == "—" for v in got), got
    good = run(js + "console.log(JSON.stringify([exactNum(0),exactNum(' 4500 '),exactNum(-12.5)]))")
    assert good[0] == "0" and "4" in good[1] and "500" in good[1] and "12" in good[2]


def test_summary_money_does_not_render_fabricated_amounts():
    js = "\n".join(js_function(n) for n in
                   ["exactNum", "plural", "_sumMoneyValid", "_sumMainCur", "_sumFmtCur", "_sumAmt", "_sumMoney", "_sumMoneySub", "_sumMoneyDelta"])
    # Static fixture for presentation, real functions extracted from current source.
    js = "const _SUM_CUR={USD:'$',RUB:'₽'};const UI={num:n=>String(n)};\n" + js
    js += """const base={complete:true,orders:0,deals_won:0,by_currency:{},prev_by_currency:{},deals_by_currency:{}};
      const rows=[{...base,by_currency:{USD:true}}, {...base,deals_by_currency:{USD:true}},
      {...base,by_currency:{USD:100},prev_by_currency:{USD:true}}, {...base,deals_won:' '}, base,
      {...base,by_currency:{USD:2500},prev_by_currency:{USD:1000}},
      {...base,complete:false}, {...base,complete:false,by_currency:{USD:2500},prev_by_currency:{USD:1000}}, {...base,complete:undefined}, {...base,complete:undefined,orders:1,by_currency:{USD:2500},prev_by_currency:{USD:1000}}];
      console.log(JSON.stringify(rows.map(m=>[_sumMoney(m),_sumMoneyDelta(m),_sumMoneySub(m)])));"""
    got = run(js)
    assert got[:4] == [[None,None,"Данные о суммах не подтверждены"]]*4, got
    assert got[4][:2] == ["0",None]
    assert got[5][:2] == ["$25",150]
    assert got[6] == [None,None,"Нет полных данных"]
    assert got[7] == ["$25",None,"Нет полных данных"]
    assert got[8] == [None,None,"Нет полных данных"]
    assert got[9] == ["$25",None,"Нет полных данных · заказов: 1"]


@pytest.mark.skipif(browser_missing_reason() is not None, reason=browser_missing_reason() or "")
def test_money_receipt_through_production_lazy_home():
    out = subprocess.run(
        ["node", "deploy/scripts/check_summary_money_receipts_dom.mjs"],
        cwd=Path(__file__).resolve().parents[1],
        env={**os.environ, "PYTHON": sys.executable}, capture_output=True, text=True, timeout=80,
    )
    assert out.returncode == 0, out.stdout + out.stderr

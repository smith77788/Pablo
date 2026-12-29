"""Доска сделок: быстрый отбор по загруженным карточкам — поиск по имени,
компании, нику и названию сделки, чип «⏰ Пора» (напоминание уже наступило) и
чип «⏳ Без движения» (сделки, которых никто не касался две недели)."""
import json
import re
import subprocess
from pathlib import Path

SRC = (Path(__file__).resolve().parents[1] / "mini_app/screens/deals_board.js").read_text(encoding="utf-8")


def _fn(name):
    m = re.search(r"\n(?:async )?function " + name + r"\([\s\S]*?\n}\n", SRC)
    assert m, name
    return m.group(0)


def _run(body):
    js = ("let _DK_Q='', _DK_DUE=false, _DK_STALE=false;" + _fn("_dkFiltering") + _fn("_dkMatch") + body)
    out = subprocess.run(["node", "-e", js], capture_output=True, text=True, timeout=30)
    assert out.returncode == 0, out.stderr
    return json.loads(out.stdout)


def test_query_matches_contact_fields_and_deal_title():
    r = _run(
        "const c={name:'Иван Петров',company:'Ромашка',username:'ivan_p'};"
        "const d={title:'Сайт под ключ',contact:'Ольга'};const out=[];"
        "for (const q of ['ромаш','@ivan','петров','сайт','ольга','нет такого']) {"
        " _DK_Q=q; out.push([_dkMatch(c,false),_dkMatch(d,true)]); }"
        "_DK_Q=''; out.push(_dkFiltering());"
        "console.log(JSON.stringify(out))"
    )
    assert r == [[True, False], [True, False], [True, False], [False, True],
                 [False, True], [False, False], False]


def test_due_chip_is_a_read_filter_now():
    """«⏰ Пора» отбирает СЕРВЕР, и экран не отбирает второй раз.

    Пока отбирал экран, «пора троим» означало «троим среди первой страницы
    колонки»: колонка грузится свежими сверху, а просроченное напоминание как
    раз у давних карточек. Теперь сервер присылает ровно отобранных, и
    повторный отбор здесь прятал бы присланное.
    """
    r = _run(
        "_DK_DUE=true;const past=new Date(Date.now()-3600e3).toISOString();"
        "const fut=new Date(Date.now()+3600e3).toISOString();"
        "console.log(JSON.stringify([_dkMatch({name:'a',next_reminder_at:past},false),"
        "_dkMatch({name:'b',next_reminder_at:fut},false),_dkMatch({name:'c'},false),"
        "_dkMatch({title:'d'},true),_dkFiltering()]))"
    )
    assert r == [True, True, True, True, True], "экран показывает то, что прислал сервер"
    assert "return loadDealsBoard();" in SRC[SRC.index("function dkToggleDue()"):][:400], \
        "переключение отбора — новое чтение доски"


def test_board_renders_filtered_cards_and_explains_empty_column():
    # Стрелки, а не ссылки на функции: ссылка-значение держала тела карточек
    # на стартовой странице (services/miniapp_lazy), а стрелка отдаёт их в кусок.
    assert "cards.map(c => _dkCard(c)).join('') + deals.map(d => _dkDealCard(d))" in SRC
    assert "Не подходит под отбор" in SRC
    # Поле поиска вне dkTop — перерисовка доски не сбивает набор.
    assert SRC.index('id="dkQ"') < SRC.index("'<div id=\"dkBody\">'")


def test_stale_chip_keeps_only_forgotten_deals():
    """Отбор «⏳ Без движения» оставляет сделки с посчитанным сервером сроком.

    Карточка контакта такой метки не получает вовсе: показать её под этим
    отбором значило бы выдать её за свежую, а скрыть — честно.
    """
    r = _run(
        "_DK_STALE=true;const out=[];"
        "out.push(_dkMatch({title:'Забытая',stale:23}, true));"
        "out.push(_dkMatch({title:'Живая',stale:null}, true));"
        "out.push(_dkMatch({title:'Без поля'}, true));"
        "out.push(_dkMatch({name:'Иван Петров'}, false));"
        "out.push(_dkFiltering());"
        "_DK_STALE=false; out.push(_dkFiltering());"
        "console.log(JSON.stringify(out))"
    )
    assert r == [True, False, False, False, True, False]


def test_stale_and_query_narrow_together():
    """Два отбора складываются: «забытые» И по тексту, а не «или»."""
    r = _run(
        "_DK_STALE=true;_DK_Q='сайт';const out=[];"
        "out.push(_dkMatch({title:'Сайт под ключ',stale:30}, true));"
        "out.push(_dkMatch({title:'Сайт под ключ',stale:null}, true));"
        "out.push(_dkMatch({title:'Лендинг',stale:30}, true));"
        "console.log(JSON.stringify(out))"
    )
    assert r == [True, False, False]

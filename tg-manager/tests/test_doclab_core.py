"""Ядро Парсера материалов: материал → слой → записи → доказательство. Без базы и сети."""
from __future__ import annotations

import ast
import io
import json
import random
import time
from pathlib import Path

import pytest

from services.doclab import LabError, blocks, compiler, proof
from services.doclab import engine as en
from services.doclab import source as src
from services.doclab import structure as st
from services.doclab import values as vl

ROOT = Path(__file__).resolve().parents[1]
HEAD = "Артикул;Название;Цена, руб;Количество;Сумма, руб\n"
ROWS = [("А-1", "Стол дубовый", 12500, 2), ("А-2", "Стул белый", 3200, 4), ("А-3", "Лампа", 1990, 7), ("А-4", "Шкаф", 45000, 3),
        ("А-5", "Полка", 1250, 10), ("А-6", "Тумба", 7100, 2), ("А-7", "Кресло", 9900, 3), ("А-8", "Диван", 55300, 5)]
GOAL = "артикул, название, цена, количество, сумма"


def _csv(rows=ROWS, head=HEAD):
    return (head + "".join(f"{a};{n};{p};{q};{p * q}\n" for a, n, p, q in rows)).encode()


def _schema(goal=GOAL, data=None, name="a.csv"):
    return compiler.check_schema(compiler.compile_goal(goal, src.read(name, data or _csv()))["schema"])


def _run(data, name="a.csv", schema=None, answers=None):
    schema = schema or _schema()
    layer = src.read(name, data)
    return schema, layer, en.run(schema, layer, answers or {})


def test_privacy_core_has_no_way_out():
    """Материал обрабатывается внутри: в ядре нет ни сети, ни моделей, ни Telegram."""
    allowed = {"services", "json", "re", "hashlib", "random", "time"}
    banned = {"aiohttp", "requests", "httpx", "urllib", "socket", "openai", "anthropic", "telethon", "aiogram", "subprocess", "http"}
    for f in (ROOT / "services/doclab").glob("*.py"):
        for node in ast.walk(ast.parse(f.read_text())):
            names = [a.name for a in node.names] if isinstance(node, ast.Import) else [node.module or ""] if isinstance(node, ast.ImportFrom) else []
            for n in names:
                assert n.split(".")[0] not in banned, f"{f.name}: {n}"
                assert n.split(".")[0] != "services" or n.startswith("services.doclab") or n == "services" and allowed, f"{f.name}: {n}"


def test_checker_shares_no_code_with_the_reader():
    tree = ast.parse((ROOT / "services/doclab/proof.py").read_text())
    mods = {n.module for n in ast.walk(tree) if isinstance(n, ast.ImportFrom)} | {a.name for n in ast.walk(tree) if isinstance(n, ast.Import) for a in n.names}
    assert not any("services" in (m or "") for m in mods)


@pytest.mark.parametrize("line", ["a" * 60000, "цена: 5" + " " * 60000 + "x", "1" * 60000, "1 " * 30000, "01.02.2026 " * 6000, "a.b-" * 15000, "$" * 60000])
def test_a_hostile_line_does_not_hang_the_bot(line):
    """RED: до ограничения повторов каждая из этих строк держала процесс дольше девяти секунд."""
    t = time.process_time()
    src.read("a.txt", (line + "\nабв").encode())
    assert time.process_time() - t < 3


def test_a_long_number_is_not_rounded_silently():
    assert vl.readings("number", "12345678901234567890123456789012") == {}
    assert {v[0] for v in vl.readings("number", "1234567890123456789012345").values()} == {"1234567890123456789012345"}


def test_every_value_is_derivable_and_a_changed_document_breaks_the_proof():
    s, layer, r = _run(_csv())
    assert len(r["rows"]) == 8 and not r["questions"]
    p = en.proof_of(s, layer, r, r["rows"][0], "цена")
    assert p["v"] == "12500" and p["u"] == "RUB" and proof.check(layer, p) == ""
    assert proof.check(layer, {**p, "v": "12501"})
    _, other, _ = _run(_csv([("А-1", "Стол дубовый", 13900, 2), *ROWS[1:]]))
    assert proof.check(other, p)


def test_lost_names_are_recovered_from_content_and_links_or_asked_but_never_guessed():
    body = "\n".join(_csv().decode().split("\n")[1:]).encode()
    s, _, r = _run(body)
    head = {f["id"]: i for i, f in enumerate(s["fields"])}
    for f, c in r["parts"][0]["cols"].items():
        assert c["col"] in (None, head[f]) or any(q["field"] == f for q in r["questions"]), f


def test_thousands_in_the_header_do_not_become_a_silent_factor():
    s, _, r = _run(_csv([(a, n, p // 10 * 10, q) for a, n, p, q in ROWS]).replace("Цена, руб".encode(), "Цена, тыс. руб".encode()))
    got = r["rows"][0]
    assert got["v"].get("цена") == "12500000" or got["x"]["цена"]["s"] != "ok"
    assert got.get("bad") or r["questions"], "связь «сумма = цена × количество» обязана заметить тысячу"


def test_ambiguous_dates_are_asked_once_and_the_answer_decides_the_column():
    data = "Название;Дата\n" + "".join(f"Т{i};0{i}/0{i + 1}/2026\n" for i in range(1, 8))
    s = _schema("название, дата", data.encode())
    _, _, r = _run(data.encode(), schema=s)
    assert [q["kind"] for q in r["questions"]] == ["reading"]
    assert all("дата" not in x["v"] for x in r["rows"])
    _, _, r = _run(data.encode(), schema=s, answers={"readings": {"дата": "dmy"}})
    assert r["rows"][0]["v"]["дата"] == "2026-02-01" and not r["questions"]


def test_a_misread_digit_is_pointed_at_and_not_corrected_silently():
    s, _, r = _run(_csv().replace(b"25000", b"25800"))
    row = r["rows"][0]
    assert row["bad"] and "сумма" not in row["v"]
    assert sum(1 for x in r["rows"] if x.get("bad")) == 1


def test_a_cut_import_is_noticed_by_its_own_total():
    total = sum(p * q for *_, p, q in ROWS)
    whole = _csv() + f"Итого;;;;{total}\n".encode()
    s = _schema(data=whole)
    assert [x["ok"] for x in _run(whole, schema=s)[2]["losses"]] == [True]
    assert [x["ok"] for x in _run(whole.replace("А-4;Шкаф;45000;3;135000\n".encode(), b""), schema=s)[2]["losses"]] == [False]


@pytest.mark.parametrize("name,data", [("a.csv", b""), ("a.xlsx", b"PK\x03\x04broken"), ("a.txt", b"\x00\x01\x02\x03" * 200), ("a.pdf", b"%PDF-1.4 broken"), ("a.docx", b"PK\x03\x04no")])
def test_a_broken_file_is_refused_in_words(name, data):
    with pytest.raises(LabError) as e:
        src.read(name, data)
    assert any("а" <= ch <= "я" for ch in str(e.value))


def test_publications_keep_their_number_and_date():
    msgs = [{"id": 10 + i, "type": "message", "date": f"2026-03-0{i + 1}T10:00:00", "text": [f"{n}\n", {"type": "bold", "text": f"Цена: {p} ₽"}, "\nВ наличии"]}
            for i, (_, n, p, _) in enumerate(ROWS)]
    data = json.dumps({"name": "Канал", "messages": msgs}, ensure_ascii=False).encode()
    layer = src.read("result.json", data)
    s = compiler.check_schema(compiler.compile_goal("публикация, цена", layer)["schema"])
    r = en.run(s, layer, {})
    assert [x["v"]["цена"] for x in r["rows"]] == [str(p) for *_, p, _ in ROWS]
    p = en.proof_of(s, layer, r, r["rows"][2], "цена")
    f = src.fragment(layer, p["at"])
    assert f["hit"] == "1990 ₽" and "Лампа" in f["before"] and proof.check(layer, p) == ""


def test_word_excel_and_html_give_the_same_records():
    import docx
    import openpyxl
    grid = [ln.split(";") for ln in _csv().decode().strip().split("\n")]
    d = docx.Document()
    t = d.add_table(len(grid), len(grid[0]))
    wb = openpyxl.Workbook()
    for i, r in enumerate(grid):
        wb.active.append([int(c) if c.isdigit() else c for c in r])
        for j, c in enumerate(r):
            t.cell(i, j).text = c
    files = {}
    for name, x in (("a.docx", d), ("a.xlsx", wb)):
        b = io.BytesIO()
        x.save(b)
        files[name] = b.getvalue()
    files["a.html"] = ("<table>" + "".join("<tr>" + "".join(f"<td>{c}</td>" for c in r) + "</tr>" for r in grid) + "</table>").encode()
    s, _, base = _run(_csv())
    for name, data in files.items():
        _, layer, r = _run(data, name, s)
        assert [x["v"] for x in r["rows"]] == [x["v"] for x in base["rows"]], name
        assert proof.check(layer, en.proof_of(s, layer, r, r["rows"][3], "сумма")) == "", name


def test_no_false_link_on_unrelated_columns():
    """RED: на настоящих таблицах мелкое слагаемое давало «связь» с допуском, и верные строки объявлялись ошибкой."""
    rnd = random.Random(7)
    data = "Название;Вес;Рост;Возраст;Баллы\n" + "".join(
        f"Т{i};{rnd.randint(5000, 9999)};{rnd.randint(5000, 9999)};{rnd.randint(1, 3)};{rnd.randint(1, 3)}\n" for i in range(200))
    s = _schema("название, вес, рост, возраст, баллы", data.encode())
    assert s["links"] == []


def test_a_schema_from_the_screen_is_untrusted():
    s = _schema()
    for prof in ({"type": "number", "n": 5}, {"type": "number", "n": "x"}, [1], {**s["fields"][2]["profile"], "num": "abc"}, {**s["fields"][2]["profile"], "len": 1e300}):
        bad = json.loads(json.dumps(s))
        bad["fields"][2]["profile"] = prof
        clean = compiler.check_schema(bad)
        assert clean["fields"][2]["profile"] == {}
        assert len(en.run(clean, src.read("a.csv", _csv()), {})["rows"]) == 8
    assert compiler.check_schema(json.loads(json.dumps(s))) == s, "верная схема проходит без потерь"


def test_a_wrong_chain_names_the_block_and_the_reason():
    s = _schema()
    with pytest.raises(LabError, match="Блок 2 «Проверка» принимает записи"):
        blocks.check_chain([{"type": "source"}, {"type": "check", "rules": []}, {"type": "extract"}], s)


def test_exported_cells_are_not_formulas():
    data, _ = blocks.export("csv", ["=A"], [["=1+1", "-5", "+cmd", "@x"]], None)
    assert data.decode("utf-8-sig").splitlines() == ["'=A", "'=1+1;-5;'+cmd;'@x"]


def test_a_wide_table_stays_affordable():
    rnd = random.Random(3)
    rows = [";".join(f"k{j}" for j in range(80))] + [";".join(str(rnd.randint(1, 99999)) for _ in range(80)) for _ in range(300)]
    layer = src.read("a.csv", "\n".join(rows).encode())
    s = compiler.check_schema(compiler.compile_goal(", ".join(f"k{j}" for j in range(20)), layer)["schema"])
    r = en.run(s, layer, {})
    assert len(r["rows"]) == 300 and all(c["col"] == i for i, c in enumerate(r["parts"][0]["cols"].values()))
    assert st.MARGIN < st.MARGIN_WEAK

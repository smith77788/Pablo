"""Кластер ботов можно переименовать, а не только создать и убрать.

РАЗРЫВ. Чтобы исправить опечатку в имени кластера, владелец заводил новое
имя, перевешивал каждого бота руками и убирал старое — а до конца этой
цепочки сетевые рассылки по старому кластеру ботов уже не брали. Имя,
которое уже занято, — это слияние двух кластеров: молча сливать нельзя.

Замыслы 1, 8 и 10 docs/INTENT.md.
"""
from __future__ import annotations

from pathlib import Path

from tests.miniapp_source import api_function, js_function

ROOT = Path(__file__).resolve().parents[1]


def test_imya_i_privyazki_menyayutsya_odnoi_tranzaktsiei():
    fn = api_function("cluster_rename")
    assert "async with pool.acquire() as conn, conn.transaction():" in fn, (
        "полпути означало бы ботов в кластере, которого нет")
    i_bots = fn.index("UPDATE managed_bots SET cluster=$3")
    i_name = fn.index("UPDATE clusters SET name=$3")
    assert i_bots < i_name, (
        "бот без кластера работает, а бот с несуществующим именем выпадает "
        "из сетевых рассылок — поэтому сперва привязки")


def test_zanyatoe_imya_eto_sliyanie_i_ego_podtverzhdayut():
    fn = api_function("cluster_rename")
    assert "merge = body.get(\"merge\") is True" in fn
    assert "409" in fn and "слило бы два" in fn
    js = js_function("clRename")
    assert "Объединить с ним" in js and "merge: true" in js
    assert "Разделить их обратно одной кнопкой будет нельзя" in js, (
        "необратимость называют до тапа, а не после")


def test_chuzhie_klastery_ne_tronuty():
    fn = api_function("cluster_rename")
    for q in ("SELECT 1 FROM clusters WHERE owner_id=$1 AND name=$2",
              "WHERE added_by=$1 AND cluster=$2",
              "UPDATE clusters SET name=$3 WHERE owner_id=$1 AND name=$2"):
        assert q in fn, q


def test_pustoe_i_neizmenennoe_imya_otkazyvayut():
    fn = api_function("cluster_rename")
    assert "Впишите новое имя кластера" in fn and "Имя не изменилось" in fn
    assert "Такого кластера нет" in fn and "404" in fn


def test_otvet_nazyvaet_skolko_botov_pereekhalo():
    fn = api_function("cluster_rename")
    assert '"moved": int(moved or 0)' in fn and '"merged": bool(taken)' in fn
    assert "SELECT COUNT(*) FROM managed_bots" in fn, (
        "число ботов читается из базы ПОСЛЕ записи")
    snap = (ROOT / "tests" / "miniapp_routes_snapshot.txt").read_text("utf-8")
    assert "/api/miniapp/cluster/{name}/rename" in snap


def test_knopka_stoit_ryadom_so_spiskom():
    src = (ROOT / "mini_app" / "screens" / "app_mesh_intel.js").read_text("utf-8")
    assert "onclick=\"clRename(" in src, "действие без места на экране недоступно"
    js = js_function("clRename")
    assert "await clLoad()" in js, "список обязан показать новое имя"

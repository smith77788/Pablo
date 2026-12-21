"""Все данные CRM архивом: только свой бизнес, CSV без формул, без ИИ."""
import io
import zipfile
from pathlib import Path

from services import crm_export_all as ex


def test_zip_contents_and_formula_guard():
    raw = ex.to_zip({"clients.csv": [{"id": "1", "first_name": "=HYPERLINK(1)", "notes": None}],
                     "orders.csv": []})
    z = zipfile.ZipFile(io.BytesIO(raw))
    assert set(z.namelist()) == {"clients.csv", "orders.csv", "README.txt"}
    clients = z.read("clients.csv").decode("utf-8").lstrip("\ufeff").splitlines()
    assert clients[0] == "id;first_name;notes"
    assert not clients[1].split(";")[1].startswith("=")
    assert "clients.csv: 1 строк" in z.read("README.txt").decode("utf-8")


def test_every_query_filtered_by_owner_and_clients_are_own():
    for sql in ex.QUERIES.values():
        assert "owner_id = $1" in sql
    assert "bot_sales_dialogs" in ex.QUERIES["clients.csv"] and "contact_crm" in ex.QUERIES["clients.csv"]


def test_button_before_unsubscribe_and_handler_uses_presser():
    src = Path(ex.__file__).parents[1].joinpath("services/crm_sales_book.py").read_text()
    assert src.index('"crmbook:export"') < src.index('"crmbook:off"')
    h = Path(ex.__file__).parents[1].joinpath("bot/handlers/crm_plan.py").read_text()
    i = h.index('F.data == "crmbook:export"')
    assert "crm_export_all.build(pool, callback.from_user.id)" in h[i:i + 800]

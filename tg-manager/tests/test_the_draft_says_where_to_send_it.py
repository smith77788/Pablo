"""Черновик жалобы называет, куда его нести руками.

РАЗРЫВ. Мини-апп отдавал текст черновика и молчал о получателе: адрес
ручной подачи и внеплатформенные органы (для CSAM — NCMEC CyberTipline и
IWF) были только в боте. Владелец нёс черновик «куда-нибудь», а по самой
тяжёлой категории мог вовсе не узнать, что подавать надо ещё и вне
Telegram.

Категории и адреса берутся с сервера: экран их не выдумывает.

Замыслы 2, 3 и 8 docs/INTENT.md.
"""
from __future__ import annotations

from pathlib import Path

from services import abuse_report as ar
from services import report_channels as rc
from tests.miniapp_source import api_function, js_function

ROOT = Path(__file__).resolve().parents[1]


def test_katalog_otdaet_adres_i_organy():
    pub = {c["key"]: c for c in ar.categories_public()}
    assert pub["csam"]["recipient"] == rc.email_recipient("csam"), (
        "адрес берётся из общей двери report_channels, а не переписан рядом")
    assert pub["csam"]["escalate"] == [
        "NCMEC CyberTipline — report.cybertip.org",
        "IWF — report.iwf.org.uk"], pub["csam"]
    # У обычной категории органов нет — и это пустой список, а не выдумка.
    assert pub["scam"]["escalate"] == []
    # Прежние ключи на месте: ими пользуются бот и in-app жалоба.
    assert pub["scam"]["tg_reason"] == "fake" and pub["scam"]["label"]


def test_otsutstvuyushchii_adres_eto_none_a_ne_pustaya_stroka(monkeypatch):
    def _boom(_category, key=None):  # noqa: ARG001
        raise ValueError("Получатель не подходит для выбранной категории")

    monkeypatch.setattr(rc, "email_recipient", _boom)
    assert all(c["recipient"] is None for c in ar.categories_public())


def test_ruchka_otdaet_kategorii_s_servera():
    fn = api_function("report_channels_catalog")
    assert "abuse_report.categories_public()" in fn


def test_ekran_pokazyvaet_poluchatelya_i_organy():
    html = js_function("_cmpWhereHtml")
    assert "Адрес для ручной подачи" in html
    assert "Вне Telegram, подаёт сам владелец" in html
    assert "Почтового адреса для этой категории нет" in html, (
        "нет адреса — это не пустая строка на экране")
    assert "правообладатель или его представитель" in html, (
        "про авторские права предупреждает и бот — нельзя терять это в мини-аппе")
    assert "Infragram не открывал публикацию и ничего" in html, (
        "обещать проверку или отправку нельзя")


def test_adres_vkhodit_v_skopirovannyi_tekst():
    fn = js_function("submitComplaint")
    assert "Адрес для ручной подачи: ' + cat.recipient" in fn
    assert "Черновик. Не отправлен." in fn
    assert "window._CMP_CATS" in fn, "категория берётся из ответа сервера"


def test_sbros_chernovika_ubiraet_i_poluchatelya():
    fn = js_function("invalidateComplaintDraft")
    assert "cmpWhere" in fn, (
        "старый получатель рядом с пустым черновиком — это ложь на экране")


def test_uzel_sozdaetsya_iz_js_a_ne_v_stranitse():
    src = (ROOT / "mini_app" / "index.html").read_text("utf-8")
    assert 'id="cmpWhere"' not in src, "страница первого открытия не растёт"
    assert "createElement('div')" in js_function("_cmpWhereNode")

"""Языки Community Builder: словарь системных строк, выбор языка и перевод.

Модель здесь подменена — проверяется не она, а поведение системы вокруг:
словарь полон для каждого языка, конфигурация хранит язык сообщества и язык
раздела, перевод не меняет ключи разделов (иначе развёртывание создало бы
дубли вместо правки на месте) и честно отказывает, когда модель не справилась.
"""
from __future__ import annotations

import asyncio
import json

import pytest

from services import community_i18n as ci
from services import community_templates as ct
from services import community_translate as ctr


# ── словарь ──────────────────────────────────────────────────────────────────

def test_every_system_string_covers_every_language():
    """Строка без перевода на какой-то язык молча отдавала бы русский текст
    участнику этого языка — сторож держит таблицу полной."""
    n = len(ci.LANGS)
    missing = {k: len(v) for k, v in ci._T.items() if len(v) != n}
    assert not missing, f"не все языки в строках: {missing}"
    missing_l = {k: len(v) for k, v in ci._LISTING.items() if len(v) != n}
    assert not missing_l, f"не все языки в подписях публикаций: {missing_l}"


def test_russian_system_strings_are_unchanged():
    """Русские строки обязаны совпадать с теми, что печатались до языков:
    иначе уже развёрнутое русское сообщество получит «изменения» на пустом
    месте (отпечаток содержимого в журнале развёртывания от них зависит)."""
    assert ci.t("ru", "nav_title") == "🧭 Навигация"
    assert ci.t("ru", "purpose") == "Назначение"
    assert ci.t("ru", "section_rules") == "Правила раздела"
    assert ci.t("ru", "digest_daily") == "🗞 Дайджест дня"
    assert ci.t("ru", "digest_footer") == "Найти специалиста — /find, опубликовать предложение — /offer."
    cmds = ci.commands("ru")
    assert cmds[0] == ("help", "Команды сообщества")
    assert ("find", "Найти специалиста или компанию") in cmds


def test_unknown_language_falls_back_to_russian():
    assert ci.norm_lang("klingon") == ""
    assert ci.t("klingon", "nav_title") == ci.t("ru", "nav_title")
    assert ci.norm_lang("pt-BR") == "pt"
    assert ci.norm_lang("EN_us") == "en"


def test_default_nav_title_recognised_in_every_language():
    for code in ci.LANGS:
        assert ci.is_default_nav_title(ci.t(code, "nav_title"))
    assert not ci.is_default_nav_title("Мой особый заголовок")


# ── язык в конфигурации ──────────────────────────────────────────────────────

def test_config_keeps_community_and_section_language():
    raw = ct.builtin("infragram_society")
    raw = dict(raw, lang="en")
    raw["sections"] = [dict(s) for s in raw["sections"]]
    raw["sections"][1]["lang"] = "uk"
    cfg = ct.validate_config(raw)
    assert cfg["lang"] == "en"
    assert ci.community_lang(cfg) == "en"
    # раздел с языком сообщества хранится без своего языка
    assert cfg["sections"][0].get("lang") == ""
    assert ci.section_lang(cfg, cfg["sections"][1]) == "uk"
    assert "en" in ci.used_langs(cfg) and "uk" in ci.used_langs(cfg)


def test_section_language_equal_to_community_is_stored_empty():
    """Раздел с тем же языком, что у сообщества, хранится пустым — иначе смена
    языка сообщества не переводила бы такой раздел."""
    raw = dict(ct.builtin("infragram_society"), lang="en")
    raw["sections"] = [dict(s, lang="en") for s in raw["sections"]]
    cfg = ct.validate_config(raw)
    assert all(not s.get("lang") for s in cfg["sections"])


def test_section_intro_uses_section_language_labels():
    s = {"emoji": "💬", "title": "Lounge", "purpose": "chat", "description": "general chat",
         "rules": ["be kind"], "welcome": "welcome"}
    intro = ct.section_intro(s, "en")
    assert "Purpose" in intro and "Topic rules" in intro
    assert "Назначение" not in intro
    # по-русски — прежний текст
    intro_ru = ct.section_intro(s, "ru")
    assert "Назначение" in intro_ru and "Правила раздела" in intro_ru


# ── перевод ──────────────────────────────────────────────────────────────────

def _echo(prompt, **kw):
    """Подменённая модель: возвращает тот же JSON (перевод-тождество), чтобы
    проверять форму и ключи, а не качество перевода."""
    i, j = prompt.find("<<<"), prompt.find(">>>")
    return json.dumps(json.loads(prompt[i + 3:j].strip()), ensure_ascii=False)


async def _echo_async(prompt, **kw):
    return _echo(prompt, **kw)


def _cfg():
    return ct.validate_config(ct.builtin("infragram_society"))


def test_translate_config_changes_language_but_not_keys():
    cfg = _cfg()
    keys_before = [s["key"] for s in cfg["sections"]]
    out = asyncio.get_event_loop().run_until_complete(
        ctr.translate_config(None, 1, cfg, "en", complete=_echo_async))
    assert out["lang"] == "en"
    assert [s["key"] for s in out["sections"]] == keys_before


def test_add_language_versions_adds_sections_with_own_language_and_new_keys():
    cfg = _cfg()
    key = cfg["sections"][0]["key"]
    out, added = asyncio.get_event_loop().run_until_complete(
        ctr.add_language_versions(None, 1, cfg, [key], "en", complete=_echo_async))
    assert len(added) == 1 and added[0] not in [s["key"] for s in cfg["sections"]]
    clone = next(s for s in out["sections"] if s["key"] == added[0])
    assert clone["lang"] == "en" and not clone["general"]
    # оригинал на месте и без изменения языка
    assert any(s["key"] == key for s in out["sections"])


def test_translate_section_sets_only_that_section_language():
    cfg = _cfg()
    key = cfg["sections"][1]["key"]
    out = asyncio.get_event_loop().run_until_complete(
        ctr.translate_section(None, 1, cfg, key, "fr", complete=_echo_async))
    langs = {s["key"]: s.get("lang", "") for s in out["sections"]}
    assert langs[key] == "fr"
    assert all(v == "" for k, v in langs.items() if k != key)


def test_failed_translation_raises_and_changes_nothing():
    """Единица, которую модель не перевела, не подменяется оригиналом молча —
    перевод отказывает целиком, конфигурация остаётся прежней."""
    async def broken(prompt, **kw):
        return "это не json"
    cfg = _cfg()
    with pytest.raises(ctr.TranslateError):
        asyncio.get_event_loop().run_until_complete(
            ctr.translate_config(None, 1, cfg, "en", complete=broken))


def test_translation_rejects_lost_text():
    """Модель вернула форму, но потеряла текст (пустая строка на непустую) —
    это сбой, а не перевод."""
    async def drops(prompt, **kw):
        i, j = prompt.find("<<<"), prompt.find(">>>")
        obj = json.loads(prompt[i + 3:j].strip())

        def blank(x):
            if isinstance(x, str):
                return ""
            if isinstance(x, list):
                return [blank(y) for y in x]
            if isinstance(x, dict):
                return {k: blank(v) for k, v in x.items()}
            return x
        return json.dumps(blank(obj), ensure_ascii=False)
    cfg = _cfg()
    with pytest.raises(ctr.TranslateError):
        asyncio.get_event_loop().run_until_complete(
            ctr.translate_config(None, 1, cfg, "en", complete=drops))


def test_translated_config_passes_validation():
    cfg = _cfg()
    out = asyncio.get_event_loop().run_until_complete(
        ctr.translate_config(None, 1, cfg, "de", complete=_echo_async))
    # повторная проверка не бросает и язык сохраняется
    again = ct.validate_config(out)
    assert again["lang"] == "de"

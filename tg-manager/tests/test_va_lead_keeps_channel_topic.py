"""«Веди канал сам» продолжает именно этот канал, а не общую стратегию сети.

Жалоба владельца 27.12.2026: добавил бота в канал другой тематики, нажал «Веди
канал сам» — администратор стал писать про трафик и арбитраж. Канал без роли
наследовал бизнес, целевой ресурс и посты соседей из общей стратегии сети, а
взаимопиар советовал каналы про чужое. Здесь проверяем, что такой канал
ведётся по своей теме: без стратегии сети, без соседей и с указанием
продолжать канал в его духе.
"""
from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock

from services import channel_admin as ca
from services import va_bot_door as vb
from services import va_strategy as vs

NETWORK_BUSINESS = "Сервис арбитража трафика: лиды, связки, офферы"


def _strategy():
    return vs.validate({"enabled": True, "destination": "@infra_resource",
                        "action": "Подписаться на основной канал",
                        "project_info": NETWORK_BUSINESS,
                        "audience": "Арбитражники и медиабайеры"})


def _run(coro):
    return asyncio.run(coro)


def test_new_channel_without_role_is_led_on_its_own_topic():
    assert vb.own_topic_settings(None) == {"business": {"network_role": "independent"}}
    assert vb.own_topic_settings({"business": {}}) == {"business": {"network_role": "independent"}}


def test_owner_choice_of_role_and_other_settings_are_kept():
    assert vb.own_topic_settings({"business": {"network_role": "expert"}}) == {}
    kept = vb.own_topic_settings({"business": '{"facts": "Свои факты"}'})
    assert kept == {"business": {"facts": "Свои факты", "network_role": "independent"}}


def test_channel_led_by_the_button_gets_no_network_business_in_post_prompt():
    profile = {"title": "Канал о кривых", "topic": "Мемы и графики о политике",
               **vb.own_topic_settings(None)}
    profile = vs.apply_strategy(profile, _strategy())
    _, prompt = ca.build_post_prompt(profile, pillar="Разбор", recent_texts=["Пост канала"])
    assert "арбитраж" not in prompt.lower()
    assert "@infra_resource" not in prompt
    assert "ОБЩАЯ СТРАТЕГИЯ СЕТИ" not in prompt
    assert "Мемы и графики о политике" in prompt


def test_lead_installs_new_admin_as_own_topic(monkeypatch):
    install, save = AsyncMock(), AsyncMock()
    monkeypatch.setattr(vb, "ready", AsyncMock(return_value=False))
    monkeypatch.setattr(ca, "get_admin", AsyncMock(return_value=None))
    monkeypatch.setattr(ca, "install", install)
    monkeypatch.setattr(ca, "save_settings", save)
    _run(vb.lead(object(), 7, 42))
    install.assert_awaited_once_with(
        install.await_args.args[0], 7, 42, {"business": {"network_role": "independent"}})
    save.assert_not_awaited()


def test_pressing_again_moves_an_existing_channel_out_of_the_network(monkeypatch):
    save, skip = AsyncMock(), AsyncMock()
    current = {"enabled": True, "business": {"facts": "Свои факты"}}
    monkeypatch.setattr(vb, "ready", AsyncMock(return_value=False))
    monkeypatch.setattr(ca, "get_admin", AsyncMock(return_value=current))
    monkeypatch.setattr(ca, "save_settings", save)
    monkeypatch.setattr(ca, "skip_planned", skip)
    _run(vb.lead(object(), 7, 42))
    assert save.await_args.args[3] == {
        "business": {"facts": "Свои факты", "network_role": "independent"}}
    skip.assert_awaited_once()


def test_channel_with_chosen_role_is_only_switched_on(monkeypatch):
    save, skip = AsyncMock(), AsyncMock()
    monkeypatch.setattr(vb, "ready", AsyncMock(return_value=False))
    monkeypatch.setattr(ca, "get_admin", AsyncMock(
        return_value={"enabled": False, "business": {"network_role": "expert"}}))
    monkeypatch.setattr(ca, "save_settings", save)
    monkeypatch.setattr(ca, "skip_planned", skip)
    _run(vb.lead(object(), 7, 42))
    assert save.await_args.args[3] == {"enabled": True}
    skip.assert_not_awaited()


def test_channel_led_on_its_own_topic_does_not_advertise_neighbours():
    assert ca.cross_promote_allowed({"business": {"network_role": "independent"}}) is False
    assert ca.cross_promote_allowed({"business": {"network_role": "discovery"}}) is True
    assert ca.cross_promote_allowed({"cross_promote": False}) is False
    assert ca.cross_promote_allowed(None) is True


def test_post_prompt_asks_to_continue_the_channel_in_its_spirit():
    profile = {"title": "Канал", "topic": "Кулинария"}
    _, with_history = ca.build_post_prompt(profile, pillar="Рецепт", recent_texts=["Пирог"])
    assert ca.CONTINUE_CHANNEL in with_history
    _, intro = ca.build_post_prompt(profile, pillar=ca.INTRO_PILLAR, is_intro=True)
    assert ca.CONTINUE_CHANNEL not in intro
    assert "строго в тематике канала" in ca._SYSTEM_POST


def test_profile_comes_only_from_the_channel_and_allows_non_business():
    system, _ = ca.build_profile_prompt({"title": "Канал", "recent": [{"text": "Пост"}]})
    assert "ТОЛЬКО из названия, описания и постов этого канала" in system
    assert "Если канал не бизнес" in system


def test_install_from_the_mini_app_keeps_the_channel_out_of_the_network_by_default():
    assert ca.with_own_topic({"posts_per_day": 2}) == {
        "posts_per_day": 2, "business": {"network_role": "independent"}}
    chosen = {"business": {"network_role": "discovery"}}
    assert ca.with_own_topic(chosen) is chosen
    # Повторная установка помнит роль и прочие знания канала.
    prev = {"business": {"network_role": "expert", "facts": "Свои факты"}}
    assert ca.with_own_topic({}, prev) == {}
    assert ca.with_own_topic({"business": {"faq": "Ответ"}}, {"business": {"facts": "Ф"}}) == {
        "business": {"facts": "Ф", "faq": "Ответ", "network_role": "independent"}}


def test_install_screen_asks_whether_to_join_the_network():
    from pathlib import Path

    js = (Path(__file__).resolve().parents[1] / "mini_app/screens/va_admin.js").read_text(encoding="utf-8")
    install = js[js.index("function _vaInstallHtml"):js.index("function _vaReportHtml")]
    assert "_vaOpt('independent', 'independent', 'Вести по теме этого канала')" in install
    sender = js[js.index("async function vaInstall"):js.index("async function vaSave")]
    assert "business: {network_role: _vaVal('vaRole') || 'independent'}" in sender

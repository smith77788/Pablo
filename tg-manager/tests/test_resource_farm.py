"""Ферма отлёжки: правило готовности, деление заказа, темп и разбор исходов.

Чистые функции модуля — то, на чём держатся обещания владельцу:
  • готов = 21 день И ежедневные публикации (и 21 день НЕ останавливает посты);
  • 500 каналов на 100 получателей — ровно по 5, остаток первым;
  • заполненный получатель отдаёт остаток другим;
  • аккаунт на кулдауне пропускается ровно до конца своей паузы, а выученный
    суточный потолок падает на флуде и растёт на успехах;
  • ошибка Telegram читается закрытым списком исходов, а не текстом «error».

Запросы к базе проверяет tests/test_resource_farm_postgres.py: разбор текста
SQL не доказывает, что Postgres его примет (CLAUDE.md, класс 23).
"""
from __future__ import annotations

import random
from datetime import datetime, timedelta, timezone

from services import resource_farm as rf
from services import resource_farm_tg as tg
from services.resource_farm_ops import _ready_at


def _now():
    return datetime(2026, 12, 7, 12, 0, tzinfo=timezone.utc)


# ── Готовность ───────────────────────────────────────────────────────────────

def test_twenty_one_days_without_posts_is_not_ready():
    """Возраст без публикаций готовности НЕ даёт: иначе «отлёжка» — это дата."""
    score, ready = rf.readiness(40, 0, None)
    assert ready is False
    assert score < 60


def test_daily_posts_without_age_is_not_ready():
    score, ready = rf.readiness(10, 10, 1.0)
    assert ready is False


def test_twenty_one_days_and_daily_posts_is_ready():
    score, ready = rf.readiness(21, 21, 2.0)
    assert ready is True
    assert score >= 95


def test_two_missed_days_out_of_twenty_one_still_ready():
    """Сбой Telegram на день-два не обнуляет три недели работы."""
    assert rf.readiness(25, rf.READY_MIN_POST_DAYS, 5.0)[1] is True
    assert rf.readiness(25, rf.READY_MIN_POST_DAYS - 1, 5.0)[1] is False


def test_long_silence_breaks_readiness():
    """«Ежедневно» — это и про СЕЙЧАС: молчание больше 36 часов снимает готовность."""
    assert rf.readiness(60, 21, 35.0)[1] is True
    assert rf.readiness(60, 21, 40.0)[1] is False


def test_posting_does_not_stop_after_the_twenty_first_day():
    """Готовый ресурс продолжает публиковать — решение владельца 07.12.2026.

    Проверяем именно то, что меняется статус, а не расписание: следующий слот
    у готового ресурса назначается так же, как у отлёживающегося.
    """
    rng = random.Random(7)
    young = rf.next_post_at("medium", _now(), 5, rng)
    rng = random.Random(7)
    old = rf.next_post_at("medium", _now(), 300, rng)
    assert young > _now() and old > _now()
    assert rf.posts_per_day("fast", 300, random.Random(1)) >= 2
    # И статус «готов» в выборке ведомых ресурсов остаётся.
    assert "ready" in rf.TENDED_STATUSES and "warming" in rf.TENDED_STATUSES


def test_first_days_post_once_even_on_the_fast_preset():
    """Свежий ресурс с залпом постов — сигнатура фабрики, поэтому разгон."""
    for age in range(rf.RAMP_DAYS):
        assert rf.posts_per_day("fast", age, random.Random(age)) == 1
    assert rf.posts_per_day("fast", rf.RAMP_DAYS, random.Random(0)) >= 2


def test_posts_land_inside_the_day_window():
    rng = random.Random(3)
    for preset in rf.PRESETS:
        w0, w1 = rf.PRESETS[preset]["window"]
        for h in range(24):
            t = rf.fit_window(preset, _now().replace(hour=h), rng)
            assert w0 <= t.hour < w1, (preset, h, t)


# ── Деление заказа ───────────────────────────────────────────────────────────

def test_five_hundred_channels_split_across_a_hundred_recipients():
    """Пример владельца: 500 на 100 — ровно по 5 каждому."""
    q = rf.split_evenly(500, 100)
    assert q == [5] * 100
    assert sum(q) == 500


def test_an_uneven_order_is_split_almost_evenly():
    q = rf.split_evenly(7, 3)
    assert q == [3, 2, 2]
    assert max(q) - min(q) <= 1


def test_no_recipient_gets_more_than_the_cap():
    q = rf.split_evenly(1000, 2, cap=450)
    assert q == [450, 450]


def test_a_full_recipient_hands_its_rest_to_the_others():
    """USER_CHANNELS_TOO_MUCH: остаток заполненного раздаётся, а не теряется."""
    quotas = {1: 5, 2: 5, 3: 5}
    received = {1: 2, 2: 0, 3: 0}
    out = rf.rebalance(quotas, received, {1})
    assert out[1] == 2, "заполненному оставляем ровно полученное"
    assert sum(out.values()) == 15, "сумма заказа не меняется"
    assert abs(out[2] - out[3]) <= 1, "остаток раздан поровну"


def test_rebalance_respects_the_cap_and_drops_what_nobody_can_take():
    out = rf.rebalance({1: 5, 2: 3}, {1: 0, 2: 0}, {1}, cap=4)
    assert out[1] == 0 and out[2] == 4
    assert sum(out.values()) < 8, "сверх предела получателя не кладём"


# ── Получатели ───────────────────────────────────────────────────────────────

def test_recipients_are_parsed_from_links_nicks_and_bare_names():
    good, bad = rf.parse_recipients(
        "@alpha\nhttps://t.me/beta\nt.me/gamma/\ndelta\n@alpha\nсломанный ник!\nab")
    assert good == ["alpha", "beta", "gamma", "delta"], "повторы и мусор отсеяны"
    assert "ab" in bad and any("ник" in b for b in bad)


# ── Темп и кулдауны ──────────────────────────────────────────────────────────

def test_an_account_on_a_flood_pause_waits_exactly_its_pause():
    """Пауза Telegram уважается до секунды: раньше аккаунт в круг не вернётся."""
    now = rf.now_utc()
    until = now + timedelta(seconds=900)
    t = _ready_at({"flood_until": until, "done_today": 0, "last_action_at": None},
                  "channel", 25, random.Random(1))
    assert t is not None and abs((t - until).total_seconds()) < 1


def test_an_exhausted_or_capped_account_leaves_the_circle():
    rng = random.Random(1)
    assert _ready_at({"exhausted": True, "done_today": 0}, "bot", 20, rng) is None
    assert _ready_at({"done_today": 25, "exhausted": False}, "channel", 25, rng) is None
    assert _ready_at({"done_today": 25, "learned_cap": 40}, "channel", 25, rng) is None


def test_a_learned_cap_lowers_the_ceiling_even_below_the_job_setting():
    rng = random.Random(1)
    assert _ready_at({"done_today": 5, "learned_cap": 5}, "channel", 25, rng) is None
    assert _ready_at({"done_today": 4, "learned_cap": 5}, "channel", 25, rng) is not None


def test_the_minimum_gap_between_two_creations_by_one_account():
    lo, hi = 150, 300
    last = rf.now_utc() - timedelta(seconds=10)
    t = _ready_at({"done_today": 1, "last_action_at": last}, "channel", 25, random.Random(2))
    gap = (t - last).total_seconds()
    assert lo <= gap <= hi, gap


def test_the_learned_cap_falls_on_flood_and_climbs_on_success():
    assert rf.next_cap(25, 25, flood=True) == 15
    assert rf.next_cap(15, 25, flood=False) == 16
    assert rf.next_cap(25, 25, flood=False) == 25, "выше заданного не растём"
    assert rf.next_cap(1, 25, flood=True) >= 1, "до нуля не падаем"


def test_bot_limit_is_twenty_with_premium_and_ten_without():
    """Указание владельца 07.12.2026."""
    assert rf.bot_limit(True) == 20
    assert rf.bot_limit(False) == 10
    assert rf.bot_limit(None) == 10


def test_transfer_pace_spreads_along_three_axes():
    rng = random.Random(5)
    for pace in rf.PACES:
        for axis in ("sender", "recipient", "fleet"):
            lo, hi = rf.PACES[pace][f"{axis}_gap_s"]
            v = rf.pick_gap(pace, axis, rng)
            assert lo <= v <= hi
        assert rf.PACES[pace]["sender_gap_s"][0] > rf.PACES[pace]["fleet_gap_s"][0], (
            "пауза одного отправителя обязана быть длиннее общей паузы флота: "
            "иначе «разнести по флоту» означало бы залп с одного аккаунта")


# ── Разбор исходов Telegram ──────────────────────────────────────────────────

class _Err(Exception):
    def __init__(self, name, msg="", seconds=None):
        super().__init__(msg or name)
        self.__class__.__name__ = name
        if seconds is not None:
            self.seconds = seconds


def _mk(name, msg="", seconds=None):
    return type(name, (Exception,), {})(msg or name) if seconds is None else _Err(name, msg, seconds)


def test_a_fresh_password_or_session_becomes_a_timed_retry():
    """Регресс: секунды берутся ПОСЛЕ «try again in», а не первым числом.

    Первое число в сообщении про свежий пароль — 24 («less than 24 hours
    ago»), и позиция возвращалась бы в очередь через две минуты вместо часа,
    сжигая попытки заказа впустую.
    """
    out = tg.classify_error(_mk("PasswordTooFreshError", "The password was modified less "
                                "than 24 hours ago, try again in 3600 seconds"))
    assert out["outcome"] == "retry_after" and out["seconds"] >= 3600
    out = tg.classify_error(_mk("SessionTooFreshError", "try again in 7200 seconds"))
    assert out["outcome"] == "retry_after" and out["seconds"] >= 7200


def test_a_full_recipient_is_told_apart_from_a_full_sender():
    assert tg.classify_error(_mk("UserChannelsTooMuchError"))["outcome"] == "recipient_full"
    assert tg.classify_error(_mk("ChannelsTooMuchError"))["outcome"] == "account_full"


def test_privacy_and_non_participation_ask_the_recipient_to_join():
    for name in ("UserPrivacyRestrictedError", "UserNotMutualContactError",
                 "UserNotParticipantError"):
        assert tg.classify_error(_mk(name))["outcome"] == "need_join", name


def test_a_missing_or_wrong_password_is_not_a_retry():
    assert tg.classify_error(_mk("PasswordMissingError"))["outcome"] == "no_2fa"
    assert tg.classify_error(_mk("PasswordHashInvalidError"))["outcome"] == "bad_2fa"


def test_flood_carries_its_seconds():
    out = tg.classify_error(_Err("FloodWaitError", "A wait of 300 seconds is required", 300))
    assert out["outcome"] == "flood" and out["seconds"] == 300


def test_a_dead_account_is_not_confused_with_a_missing_resource():
    assert tg.classify_error(_mk("UserDeactivatedBanError"))["outcome"] == "banned"
    assert tg.classify_error(_mk("ChannelPrivateError"))["outcome"] == "not_found"


def test_an_unknown_error_stays_an_error_and_keeps_its_text():
    out = tg.classify_error(_mk("SomeNewTelegramError", "что-то новое"))
    assert out["outcome"] == "error" and "что-то новое" in out["error"]


def test_every_outcome_the_executor_branches_on_is_produced_by_the_classifier():
    """Исход, которого разбор не даёт, — мёртвая ветка исполнителя, и наоборот.

    Пробник на заведомо живом примере: список исходов читается из докстринга
    модуля (он и есть контракт), а не перечисляется здесь вторым списком.
    """
    doc = tg.__doc__ or ""
    declared = {line.split("—")[0].strip() for line in doc.splitlines()
                if "—" in line and line.strip().split()[0].islower()
                and line.startswith("  ")}
    assert {"ok", "need_join", "retry_after", "flood", "recipient_full", "no_2fa",
            "bad_2fa", "banned", "not_found", "error"} <= declared, declared


# ── Контент ──────────────────────────────────────────────────────────────────

def test_spintax_picks_one_variant_and_does_not_loop():
    rng = random.Random(1)
    out = rf.spin("Привет, {мир|друг}! {Как|Что} {дела|нового}?", rng)
    assert "{" not in out and "|" not in out
    assert ("мир" in out or "друг" in out)


def test_ai_share_zero_means_templates_and_no_templates_means_ai():
    rng = random.Random(1)
    assert rf.choose_source(0, True, rng) == "template"
    assert rf.choose_source(0, False, rng) == "ai", "без заготовок день не пропускаем"
    assert rf.choose_source(100, True, rng) == "ai"


def test_the_ai_prompt_carries_the_topic_and_what_not_to_repeat():
    system, prompt = rf.ai_post_prompt(
        {"topic": "астрономия", "ai_prompt": "коротко"}, "Небо", ["про Луну", "про Марс"])
    assert "астрономия" in prompt and "коротко" in prompt
    assert "про Луну" in prompt, "ИИ обязан видеть недавние посты, иначе повторится"
    assert "русском" in system


def test_bot_username_candidates_are_valid_and_unique():
    names = rf.bot_username_candidates("Канал про Астрономию", random.Random(4), compact=True)
    legacy = rf.bot_username_candidates("Канал про Астрономию", random.Random(4))
    assert [n.removesuffix("bot") for n in names] == [n.removesuffix("_bot") for n in legacy]
    assert all(n.endswith("_bot") for n in legacy)
    assert len(set(names)) == len(names) == 4
    for n in names:
        assert n.endswith("bot") and n[0].isalpha() and n.isalnum()
        assert "_" not in n and 5 <= len(n) <= 32
    digits = random.Random(4)
    assert [name.removesuffix("bot") for name in names] == [
        f"kanalproastronomiy{digits.randint(100, 99999)}" for _ in range(4)
    ]


def test_a_bot_chat_id_is_the_hundred_prefixed_channel_id():
    assert tg.bot_chat_id(1234567890) == -1001234567890

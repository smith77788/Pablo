"""Telegram Behavior Radar без базы: снимок, анонимность, редактор, расписание.

Запросы агрегатора и жизненный цикл на живом Postgres —
tests/test_telegram_radar_postgres.py. Здесь — чистые слои: из групповых
строк (той же формы, что отдаёт SQL) строится снимок со сдвигами против
30-дневной нормы; снимок не пропускает ничего похожего на персональные данные;
текст поста проходит стоп-листы жаргона и саморекламы и не называет ни одной
цифры не из снимка; ответ ИИ с выдумкой не публикуется.
"""
from __future__ import annotations

import asyncio
from datetime import datetime, timezone

import pytest

from services import telegram_radar as tr
from services import telegram_radar_aggregator as A
from services import telegram_radar_editor as E
from services import telegram_radar_snapshot as S

END = datetime(2026, 12, 28, 7, 0, tzinfo=timezone.utc)


def _act(is_cur, category, answered, restrained, server_failed=0, owners=4):
    return {"is_cur": is_cur, "category": category, "answered": answered,
            "restrained": restrained, "server_failed": server_failed, "owners": owners}


def _rows():
    actions = [
        _act(False, "messages", 6400, 520, 12), _act(True, "messages", 1950, 335, 3),
        _act(False, "joins", 6300, 760, 8), _act(True, "joins", 1900, 180, 2),
        _act(False, "invites", 6500, 680, 10), _act(True, "invites", 1980, 205, 3),
        # Категория одного клиента флота — не проходит k-анонимность.
        _act(False, "contacts", 900, 50, owners=1), _act(True, "contacts", 300, 90, owners=1),
        _act(False, None, 20100, 2010, 30), _act(True, None, 6130, 810, 8),
    ]
    pauses = [
        {"is_cur": False, "category": "messages", "n": 500, "avg_s": 39.4, "long_n": 5, "owners": 4},
        {"is_cur": True, "category": "messages", "n": 300, "avg_s": 74.2, "long_n": 9, "owners": 4},
        {"is_cur": False, "category": None, "n": 1500, "avg_s": 42.0, "long_n": 10, "owners": 4},
        {"is_cur": True, "category": None, "n": 700, "avg_s": 59.0, "long_n": 12, "owners": 4},
    ]
    pace = []
    for is_cur, shares in ((False, (37, 37, 5.5, 5.5, 5.3, 5.1)),
                           (True, (38, 38, 38, 5.6, 5.4, 5.6))):
        for bucket, share in enumerate(shares, start=1):
            n = 1000
            pace.append({"is_cur": is_cur, "bucket": bucket, "answered": n,
                         "restrained": int(n * share / 100), "owners": 4})
    hours = []
    for is_cur in (False, True):
        for h in range(24):
            share = 4 if 6 <= h < 9 else (25 if 19 <= h < 22 else 12)
            hours.append({"is_cur": is_cur, "hour": h, "answered": 400,
                          "restrained": share * 4, "server_failed": 1, "owners": 4})
    segments = []
    for is_cur in (False, True):
        for dim, key, share, base_share, acc in (
                ("account_age", "fresh", 20, 16, 15), ("account_age", "aged", 11, 8, 45),
                ("account_age", "unknown", 30, 30, 15),
                ("warmup", "none", 17, 13, 24), ("warmup", "deep", 11, 8, 24),
                ("phone_region", "RU", 13, 10, 20), ("phone_region", "UZ", 16, 10, 20),
                ("phone_region", "ZZ", 50, 10, 20)):
            s = share if is_cur else base_share
            segments.append({"is_cur": is_cur, "dimension": dim, "key": key, "answered": 2000,
                             "restrained": s * 20, "accounts": acc, "owners": 4,
                             "sanctioned": 2 if key == "fresh" else 0})
    return dict(actions=actions, hours=hours, pace=pace, segments=segments, pauses=pauses)


def _snapshot(**over):
    rows = _rows()
    rows.update(over)
    return A.build_snapshot(A.window_bounds("7d", END), **rows)


# ── Категории ─────────────────────────────────────────────────────────────────
@pytest.mark.parametrize("name,cat", [
    ("mass_invite", "invites"), ("invite_to_channel", "invites"), ("join", "joins"),
    ("mass_join", "joins"), ("leave", "joins"), ("publish", "messages"),
    ("mass_dm", "messages"), ("chat_warmup", "messages"), ("search", "search"),
    ("parse", "search"), ("keep_online", "profile"), ("warmup", "profile"),
    ("promote", "setup"), ("bulk_edit_channels", "setup"), ("contacts", "contacts"),
    ("default", None), ("strike", None), ("", None),
])
def test_action_category(name, cat):
    assert S.action_category(name) == cat


# ── Снимок ────────────────────────────────────────────────────────────────────
def test_window_baseline_is_the_rest_of_thirty_days():
    w = A.window_bounds("7d", END)
    assert w.current_end == END and w.baseline_end == w.current_start
    assert (END - w.baseline_start).days == 30 and w.baseline_days == 23
    w24 = A.window_bounds("24h", END)
    assert w24.baseline_days == 29


def test_snapshot_finds_the_planted_shifts():
    snap = _snapshot()
    acts = {a.category: a for a in snap.actions}
    assert acts["messages"].restraint.direction == "stricter"
    assert acts["messages"].pause.direction == "stricter"
    assert acts["messages"].pause.current_avg_s == 74 and acts["messages"].pause.baseline_avg_s == 39
    assert acts["joins"].restraint.direction == "softer"
    assert acts["invites"].restraint.direction == "stable"
    assert snap.overall.direction == "stricter"
    assert snap.pace.current_gap_s == 60 and snap.pace.baseline_gap_s == 30
    assert snap.pace.direction == "stricter"
    assert (snap.loyalty.softest.start_hour, snap.loyalty.softest.end_hour) == (6, 9)
    assert (snap.loyalty.strictest.start_hour, snap.loyalty.strictest.end_hour) == (19, 22)
    assert snap.profile_contrast.fresh_vs_aged_pct > 50
    assert snap.coverage.enough_data and not snap.coverage.missing


def test_k_anonymity_drops_a_group_of_one_client():
    snap = _snapshot()
    assert "contacts" not in {a.category for a in snap.actions}


def test_unlabelled_profiles_never_reach_the_snapshot():
    keys = {(s.dimension, s.key) for s in _snapshot().segments}
    assert ("account_age", "unknown") not in keys
    assert ("phone_region", "ZZ") not in keys
    assert ("phone_region", "UZ") in keys


def test_small_fleet_has_no_digest():
    rows = _rows()
    small = [dict(r, answered=40, restrained=4) for r in rows["actions"]]
    snap = _snapshot(actions=small)
    assert not snap.coverage.enough_data


def test_a_flat_pace_has_no_comfort_threshold():
    flat = [{"is_cur": True, "bucket": b, "answered": 500, "restrained": 25, "owners": 4}
            for b in range(1, 7)]
    assert A.comfort_gap({r["bucket"]: r for r in flat}, A.Thresholds()) is None


def test_loyalty_window_wraps_over_midnight():
    hours = {h: {"answered": 300, "restrained": 3 if h in (23, 0, 1) else 30, "owners": 4}
             for h in range(24)}
    soft, _strict = A.loyalty_window(hours)
    assert (soft.start_hour, soft.end_hour) == (23, 2)


def test_server_failure_spike_is_reported_with_hours():
    rows = _rows()
    acts = [dict(r, server_failed=(300 if r["is_cur"] and r["category"] is None else r["server_failed"]))
            for r in rows["actions"]]
    hours = [dict(r, server_failed=(60 if r["is_cur"] and r["hour"] == 14 else 1))
             for r in rows["hours"]]
    snap = _snapshot(actions=acts, hours=hours)
    assert snap.anomalies.spike is True
    assert snap.anomalies.spike_hours == [14]


# ── Анонимность ───────────────────────────────────────────────────────────────
def test_snapshot_json_is_zero_pii():
    S.assert_zero_pii(_snapshot().model_dump(mode="json"))


@pytest.mark.parametrize("value", [
    {"x": "+79991110000"}, {"x": "acc 9100001"}, {"x": "@target_user"},
    {"x": "https://t.me/somechannel"}, {"x": "123456:AAHdqTcvCH1vGWJxfSeofSAs0K5PALDsaw"},
    {"x": 7700000001}, {"Owner": 1},
])
def test_pii_guard_refuses(value):
    with pytest.raises(S.PiiLeak):
        S.assert_zero_pii(value)


def test_snapshot_refuses_extra_fields_and_free_labels():
    snap = _snapshot().model_dump(mode="json")
    snap["owner_id"] = 1
    with pytest.raises(Exception):
        S.TelegramBehaviorShiftSnapshot.model_validate(snap)
    with pytest.raises(Exception):
        S.ActionShift(category="messages", label="текст клиента @user",
                      restraint=S.ShareShift(current_pct=1.0))
    with pytest.raises(Exception):
        S.SegmentShift(dimension="phone_region", key="RU", label="+7 999",
                       restraint=S.ShareShift(current_pct=1.0))


# ── Редактор ──────────────────────────────────────────────────────────────────
def test_template_passes_every_filter():
    snap = _snapshot()
    text = E.render_template(snap)
    assert E.problems(text, snap) == []
    assert "Как сейчас реагирует Telegram" in text
    assert "с 6:00 до 9:00" in text and "60 секунд" in text and "30 секунд" in text
    assert "Что делать сейчас" in text


def test_template_passes_filters_on_a_thin_snapshot():
    snap = _snapshot(pace=[], hours=[], segments=[], pauses=[])
    assert set(snap.coverage.missing) >= {"pace", "hours", "profiles"}
    text = E.render_template(snap)
    assert E.problems(text, snap) == []


@pytest.mark.parametrize("bad", [
    "Задержки p95 выросли до 800 мс",
    "Telegram чаще отвечает ошибкой 429",
    "Наши воркеры ловят FloodWait чаще",
    "Изменились лимиты API-методов на эндпоинтах",
])
def test_jargon_is_refused(bad):
    snap = _snapshot()
    text = E.render_template(snap) + "\n" + bad
    assert any("жаргон" in p for p in E.problems(text, snap))


@pytest.mark.parametrize("bad", [
    "Наша система обработала 120 задач за неделю.",
    "Infragram следит за Telegram круглосуточно.",
    "Мы обработали все действия флота.",
])
def test_self_promotion_is_refused(bad):
    snap = _snapshot()
    text = E.render_template(snap) + "\n" + bad
    assert any("самореклама" in p for p in E.problems(text, snap))


def test_an_invented_number_is_refused():
    snap = _snapshot()
    text = E.render_template(snap) + "\nДоля пауз выросла на 37,4%."
    assert any("числа не из снимка" in p for p in E.problems(text, snap))


def _run(coro):
    return asyncio.new_event_loop().run_until_complete(coro)


def test_llm_text_with_a_made_up_figure_falls_back_to_the_template():
    snap = _snapshot()

    async def liar(prompt, system):
        return E.render_template(snap).replace("<b>", "**").replace("</b>", "**") + \
            "\nСкорость ответа выросла на 47%."
    text, source, notes = _run(E.synthesize(snap, complete=liar))
    assert source == "template" and notes
    assert E.problems(text, snap) == []


def test_grounded_llm_text_is_used_and_cleaned():
    snap = _snapshot()
    good = E.render_template(snap).replace("<b>", "**").replace("</b>", "**")

    async def honest(prompt, system):
        assert "ФАКТЫ" in prompt and "строже нормы" in prompt
        assert "99911" not in prompt and "@" not in prompt
        return "```\n" + good + "\n<script>x</script>```"
    text, source, notes = _run(E.synthesize(snap, complete=honest))
    assert source == "llm", notes
    assert "<script>" not in text and "&lt;script&gt;" in text
    assert text.startswith("<b>Как сейчас реагирует Telegram")


def test_no_llm_answer_falls_back_to_the_template():
    snap = _snapshot()

    async def silent(prompt, system):
        return None
    text, source, _ = _run(E.synthesize(snap, complete=silent))
    assert source == "template" and E.problems(text, snap) == []


# ── Расписание ────────────────────────────────────────────────────────────────
def test_weekly_window_ends_on_monday_ten_msk():
    st = tr.RadarSettings(enabled=True, kind="7d", hour_msk=10, weekday=0)
    # Понедельник 28.12.2026 10:30 МСК = 07:30 UTC.
    now = datetime(2026, 12, 28, 7, 30, tzinfo=timezone.utc)
    assert tr.due_period_end(st, now) == datetime(2026, 12, 28, 7, 0, tzinfo=timezone.utc)
    # Через сутки окно уже не догоняется.
    later = datetime(2026, 12, 29, 7, 30, tzinfo=timezone.utc)
    assert tr.due_period_end(st, later) is None


def test_daily_window_before_the_hour_takes_yesterday():
    st = tr.RadarSettings(enabled=True, kind="24h", hour_msk=10)
    now = datetime(2026, 12, 29, 6, 0, tzinfo=timezone.utc)          # 9:00 МСК
    assert tr.due_period_end(st, now) is None                         # вчерашнее окно старше 6 ч
    now = datetime(2026, 12, 29, 7, 5, tzinfo=timezone.utc)
    assert tr.due_period_end(st, now) == datetime(2026, 12, 29, 7, 0, tzinfo=timezone.utc)


def test_module_is_off_by_default(monkeypatch):
    for k in ("TELEGRAM_RADAR_ENABLED", "TELEGRAM_RADAR_MODE"):
        monkeypatch.delenv(k, raising=False)

    class _Pool:
        async def fetchrow(self, *a):
            return None
    st = _run(tr.load_settings(_Pool()))
    assert st.enabled is False and st.mode == "approval_required"
    assert _run(tr.tick(None, None, settings=st)) is None

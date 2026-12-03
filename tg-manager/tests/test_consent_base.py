"""База согласий: разбор файла, сверка «бот / флот / отказ», прогноз флота.

Главное, что стережётся:
* строка с явным «нет» в колонке согласия в базу не попадает;
* файл без колонки согласия принимается, только если владелец назвал источник
  согласия для всего файла — иначе ни одна строка не принимается;
* отказ (opt-out) побеждает согласие и подписку на бота;
* прогноз флота считает по суточным лимитам и честно упирается в потолок
  Telegram для каналов (200 прямых добавлений), а не растягивает его на дни.
"""
import datetime as dt

from services import consent_base as cb


def test_explicit_no_is_not_imported():
    table = [["username", "согласие", "источник"],
             ["@Anna", "да", "форма на сайте"],
             ["@boris", "нет", "форма на сайте"],
             ["@vera", "12.11.2026", "бот"],
             ["@gleb", "может быть", "бот"]]
    res = cb.parse_rows(table, default_source=None)
    targets = [r["target"] for r in res["rows"]]
    assert targets == ["@anna", "@vera"]
    assert res["no_consent"] == 1
    assert res["unclear"] == 1
    vera = res["rows"][1]
    assert vera["source"] == "бот"
    assert vera["consented_at"] == dt.datetime(2026, 11, 12, tzinfo=dt.timezone.utc)


def test_file_without_consent_column_needs_a_source():
    table = [["username"], ["@anna"], ["@boris"]]
    assert cb.parse_rows(table, default_source=None)["rows"] == []
    assert cb.parse_rows(table, default_source=None)["no_source"] == 2
    res = cb.parse_rows(table, default_source="регистрация на вебинар")
    assert [r["source"] for r in res["rows"]] == ["регистрация на вебинар"] * 2


def test_ids_and_phones_are_normalized_and_deduplicated():
    table = [["telegram_id", "phone", "consent"],
             ["123456789", "", "yes"],
             ["", "8 916 000-00-01", "yes"],
             ["123456789", "", "yes"]]
    res = cb.parse_rows(table, default_source="форма")
    assert [r["target"] for r in res["rows"]] == ["123456789", "+79160000001"]


def test_parse_file_reads_csv():
    data = "username;consent;source\n@anna;да;бот\n@boris;нет;бот\n".encode()
    res = cb.parse_file("base.csv", data, default_source=None)
    assert [r["target"] for r in res["rows"]] == ["@anna"]
    assert res["no_consent"] == 1


def test_opt_out_wins_over_bot_subscription():
    split = cb.split_by_channel(
        ["111", "@anna", "@boris", "+79990000001", "222"],
        bot_ids={111, 222}, bot_usernames={"@anna"}, opted_out={"222"})
    assert split["via_bot"] == ["111", "@anna"]
    assert split["via_fleet"] == ["@boris", "+79990000001"]
    assert split["opted_out"] == ["222"]


def test_fleet_forecast_group_uses_daily_caps():
    # 100 отстоявшихся аккаунтов по 50 в сутки → 5 000 в сутки → 4 дня на 20k.
    f = cb.fleet_forecast(20000, [50] * 100, "group")
    assert f["daily_capacity"] == 5000
    assert f["days"] == 4
    assert f["blocked_by_channel_cap"] == 0


def test_fleet_forecast_channel_stops_at_telegram_cap():
    f = cb.fleet_forecast(20000, [50] * 100, "channel")
    assert f["addable"] == cb.CHANNEL_DIRECT_ADD_CAP
    assert f["blocked_by_channel_cap"] == 20000 - cb.CHANNEL_DIRECT_ADD_CAP
    assert f["days"] == 1


def test_fleet_forecast_without_accounts_has_no_date():
    assert cb.fleet_forecast(10, [], "group")["days"] is None
    assert cb.fleet_forecast(0, [], "group")["days"] == 0

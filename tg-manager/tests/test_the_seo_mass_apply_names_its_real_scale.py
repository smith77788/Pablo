"""«Применить всем» в SEO называло длину ленты, а не число каналов.

Экран показывает последние ДВАДЦАТЬ предложений (`LIMIT 20`), а применение
идёт по КАНАЛАМ, у которых есть хотя бы одно предложение и управляющий
аккаунт. Поэтому «обновить описания у 20 каналов» могло означать и двести
(предложений больше, чем влезло в ленту), и три (двадцать предложений на три
канала). Это массовая правка настоящих каналов: число в подтверждении обязано
быть тем же, по которому пойдёт операция, иначе согласие дано не на то.

Считает СЕРВЕР и тем же условием, которым запускается операция
(`_SEO_TARGETS_SQL`) — два запроса с одинаковым смыслом, написанные порознь,
расходятся при первой же правке.

Падает без фикса: условие размножено, ручка не отдаёт число, экран берёт
длину ленты.
"""
import pathlib
import re

from tests.miniapp_source import api_function, js_function, miniapp_html

_ROOT = pathlib.Path(__file__).resolve().parent.parent
GROWTH = (_ROOT / "services" / "mini_app_growth.py").read_text(encoding="utf-8")


def test_the_target_condition_has_one_source():
    assert "_SEO_TARGETS_SQL" in GROWTH, "условие цели не вынесено в общую дверь"
    # Условие цели не размножено. Считается именно форма EXISTS: лента
    # предложений читает ту же таблицу своим запросом, и это другой вопрос
    # («какие предложения показать»), а не копия условия.
    assert GROWTH.count("EXISTS (SELECT 1 FROM seo_ai_suggestions s") == 1, (
        "условие цели массового применения снова размножено")


def test_both_the_count_and_the_launch_use_the_door():
    for name in ("seo_overview", "seo_apply_all"):
        m = re.search(r"\n    async def " + name + r"\(request", GROWTH)
        assert m, name
        nxt = GROWTH.find("\n    async def ", m.start() + 10)
        body = GROWTH[m.start():nxt]
        assert "_SEO_TARGETS_SQL" in body, name + " собирает цель своим условием"


def test_the_overview_answers_with_the_scale():
    m = re.search(r"\n    async def seo_overview\(request", GROWTH)
    nxt = GROWTH.find("\n    async def ", m.start() + 10)
    body = GROWTH[m.start():nxt]
    assert '"apply_all_channels"' in body, (
        "экрану нечем назвать масштаб: ему остаётся длина ленты")
    assert "COUNT(DISTINCT mc.channel_id)" in body, (
        "каналы обязаны считаться различными: два предложения на один канал — "
        "один канал")


def test_the_screen_names_the_server_number():
    # Экран SEO переехал из index.html в screens/app_bot_tools.js (index.html
    # только уменьшается), поэтому смотрим саму функцию, а не разметку.
    opener = js_function("openSeo")
    assert "SEO_APPLY_N = Number(d.apply_all_channels" in opener, (
        "экран не читает число сервера")
    assert "SEO_APPLY_N = Number(d.apply_all_channels" not in miniapp_html(), (
        "в index.html остался второй экземпляр экрана SEO")
    fn = js_function("applySeoAll")
    assert "SEO_APPLY_N" in fn, "подтверждение называет не то число"
    assert "num(SEO_SUG_N)" not in fn, (
        "в подтверждении осталась длина ленты предложений")


def test_the_empty_case_tells_which_emptiness_it_is():
    fn = js_function("applySeoAll")
    assert "управляющего аккаунта" in fn, (
        "«предложений нет» при живых предложениях без управляющего аккаунта — "
        "неверная причина, а она хуже отсутствия причины")


def test_a_different_scale_is_reported_not_hidden():
    fn = js_function("applySeoAll")
    assert "n !== SEO_APPLY_N" in fn, (
        "сервер мог взять другое число каналов, чем обещало подтверждение — "
        "об этом надо сказать, а не промолчать")

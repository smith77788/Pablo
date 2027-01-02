"""Описания сети можно было только сгенерировать, но не написать.

`POST /api/miniapp/global_presence/{id}/bulk_apply` принимает
`about_template` (до 500 символов), а исполнитель раскрывает в нём
плейсхолдеры по каждому объекту — `{{CITY_NAME}}`, `{{CITY}}` и прочие
(`presence_planner.render_pattern`). То есть «описать 800 каналов своими
словами, каждому со своим городом» в продукте было написано и проверено.

Спросить этот текст было негде: кнопки «📝 Описания» и «🎨 Оформить всё»
слали ровно `{action}`, поэтому описание всегда собиралось автоматически, а
собственные слова владельца в сеть попасть не могли вовсе. Классический
случай «ручка умеет, двери нет».

Падает без фикса: `gpBulkApply` не спрашивает текст и не кладёт
`about_template` в тело.
"""
from tests.miniapp_source import js_function, miniapp_html, py_function

HTML = miniapp_html()


def test_the_action_asks_for_the_text():
    fn = js_function("gpBulkApply")
    assert "askPrompt(" in fn, "свой текст описания спросить негде"
    assert "about_template" in fn, "текст не доезжает до ручки"
    # Спрашиваем только там, где описание вообще меняется.
    assert "'about'" in fn and "'both'" in fn


def test_an_empty_answer_keeps_the_old_behaviour():
    fn = js_function("gpBulkApply")
    assert "if (about) body.about_template = about;" in fn, (
        "пустой шаблон обязан означать прежнее автоматическое описание, "
        "а не пустое описание у всей сети"
    )


def test_a_cancel_does_not_launch_the_operation():
    """Отмена ввода — это отмена действия, а не «пустой шаблон».

    Операция меняет описания у всех созданных объектов проекта; закрытый
    крестиком модал не должен её запускать.
    """
    fn = js_function("gpBulkApply")
    assert "if (raw === null) return;" in fn


def test_the_template_is_cut_to_what_the_server_stores():
    fn = js_function("gpBulkApply")
    assert ".slice(0, 500)" in fn, (
        "сервер режет шаблон до 500 символов — экран обязан сказать это "
        "тем же числом, иначе хвост пропадает молча"
    )
    srv = py_function("services/mini_app_api.py", "global_presence_bulk_apply")
    assert "about_template[:500]" in srv


def test_the_screen_says_the_text_is_asked_for():
    i = HTML.index('gpBulkApply(${p.id},\'about\')')
    hint = HTML[i:HTML.index("</div>", HTML.index('class="hint"', i))]
    assert "CITY_NAME" in hint, "подсказка не называет ни одного плейсхолдера"

"""Russian title-only preview, synthetic model, no external messages or data."""
import asyncio
import json
import pytest
from services import community_translate as ctr


def run(awaitable):
    return asyncio.run(awaitable)


def test_russian_names_translate_independently_of_config_locale():
    items=[{"key":"*","title":"Example Society"},{"key":"general","title":"General chat"},{"key":"help","title":"Помощь"}]
    calls=[]
    async def fake(prompt, **kw):
        calls.append((prompt,kw))
        assert "Example Society" in prompt and "General chat" in prompt
        assert '"key"' not in prompt and '"general"' not in prompt
        return json.dumps({"titles":["Example Сообщество","Общий чат","Помощь"]},ensure_ascii=False)
    got=run(ctr.translate_titles_ru(42,items,complete=fake))
    assert got==[
        {"key":"*","before":"Example Society","after":"Example Сообщество"},
        {"key":"general","before":"General chat","after":"Общий чат"},
        {"key":"help","before":"Помощь","after":"Помощь"},
    ]
    assert len(calls)==1 and calls[0][1]["owner_id"]==42
    assert items[0]["title"]=="Example Society"


@pytest.mark.parametrize("items",[
    [], [{"key":"x","title":""}], [{"key":"x","title":"a"*125}],
    [{"key":"*","title":"a"*129}], [{"key":"x","title":"a\nb"}],
    [{"key":"x","title":"a"},{"key":"x","title":"b"}],
    [{"key":"x","title":"a","rules":"not allowed"}],
    [{"key":"<invalid>","title":"a"}],
])
def test_invalid_items_never_sent(items):
    async def forbidden(*args,**kwargs):
        raise AssertionError("invalid input reached provider")
    with pytest.raises(ctr.TranslateError):
        run(ctr.translate_titles_ru(42,items,complete=forbidden))


@pytest.mark.parametrize("response",[
    None,"not json",'{"titles":[]}', '{"titles":[""]}',
    '{"titles":["Помощь"],"extra":"data"}', '{"titles":[2]}', '{"titles":["Помощь"],"titles":["Подмена"]}',
    json.dumps({"titles":["x"*125]}), '{"titles":["bad\\nname"]}',
])
def test_invalid_model_receipt_refuses_all(response):
    async def fake(*args, **kwargs): return response
    with pytest.raises(ctr.TranslateError):
        run(ctr.translate_titles_ru(42,[{"key":"x","title":"Help"}],complete=fake))

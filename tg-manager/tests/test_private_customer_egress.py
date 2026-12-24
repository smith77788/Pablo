"""Private customer data and owner-authored context never reach external providers."""
import asyncio

from tests.test_private_crm_egress import no_providers, SENTINEL


def test_sales_generation_and_diagnosis_do_not_export_private_config(monkeypatch):
    from services import bot_sales_persona as bsp
    calls = no_providers(monkeypatch)
    text, info = asyncio.run(bsp._run_completion({'owner_id': 12}, [{'role':'user','content': SENTINEL}]))
    result = asyncio.run(bsp.diagnose_generation({'owner_id': 12, 'name': SENTINEL}))
    assert not calls and text is None and info['privacy_blocked']
    assert not result['ok'] and 'локальн' in result['error'].lower()


def test_sales_memory_never_exports_dialog(monkeypatch):
    from services import bot_sales_persona as bsp
    calls = no_providers(monkeypatch)
    dialog = {'history':[{'role':'user','content':SENTINEL}, {'role':'assistant','content':'synthetic reply'}]}
    assert asyncio.run(bsp.extract_prefs_summary({'owner_id':12}, dialog)) is None
    assert not calls


def test_auto_reply_never_exports_customer_text_or_sends_on_refusal(monkeypatch):
    from services import auto_responder as ar
    calls = no_providers(monkeypatch)
    async def forbidden(*a, **k):
        raise AssertionError('must not send anything on protected model refusal')
    monkeypatch.setattr(ar.bot_api, 'send_message', forbidden)
    assert not asyncio.run(ar._send_ai_reply(None,'fake',7,SENTINEL,SENTINEL,owner_id=12,bot_id=3,is_free=False))
    assert not calls


def test_workflow_answer_never_exports_contact_and_fields(monkeypatch):
    from services import workflow_runtime as wr
    calls = no_providers(monkeypatch)
    assert asyncio.run(wr.ai_answer(12, {'text':SENTINEL}, {'first_name':SENTINEL}, {'address':SENTINEL}, {'note':SENTINEL})) is None
    assert not calls


def test_segment_never_exports_private_vocab_or_creates_tag(monkeypatch):
    from services import ai_segment as seg
    calls = no_providers(monkeypatch)
    async def vocab(*a, **k):
        return [SENTINEL], [{'id':3,'name':SENTINEL}]
    monkeypatch.setattr(seg, '_owner_vocab', vocab)
    r = asyncio.run(seg.from_text(None, 12, SENTINEL))
    assert not calls and r['filters'] is None and 'локальн' in r['reason'].lower()


def test_private_sales_refusal_cannot_reuse_previous_model_actions(monkeypatch):
    from services import bot_sales_persona as bsp, sales_desk
    calls = no_providers(monkeypatch)
    d = {'_ai_actions': {'items':[{'name':SENTINEL}]}}
    result = asyncio.run(bsp.generate_reply({'owner_id':12}, [], d, SENTINEL))
    assert isinstance(result, str) and not calls
    assert d['_ai_meta']['ai_down'] == 'privacy' and '_ai_actions' not in d
    assert 'локальн' in sales_desk._handoff_note('ai_privacy').lower()

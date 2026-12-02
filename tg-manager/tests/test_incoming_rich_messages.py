"""Входящий rich-текст доходит до архива и ответа ожидающему сценарию."""
import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from aiogram.types import Message
from services import auto_responder as ar
from services import vault_service as vault
from services import workflow_runtime as runtime
from services.bot_rich_messages import incoming_rich_content

from tests.test_auto_responder_poison_update import _FakePool

RICH = {'blocks': [{'type': 'expandable_blockquote', 'blocks': [
    {'type': 'paragraph', 'text': ['Цена ', {'type': 'bold', 'text': '1200'}]},
    {'type': 'paragraph', 'text': 'Доставка завтра'},
], 'credit': 'Магазин'}]}
EXPECTED = 'Цена 1200\nДоставка завтра\nМагазин'


def _message():
    return Message.model_validate({'message_id': 8, 'date': 0,
        'chat': {'id': 7001, 'type': 'private'}, 'rich_message': RICH})


def test_rich_body_is_encrypted_under_the_same_owner_and_message(monkeypatch):
    pool = SimpleNamespace(execute=AsyncMock())
    def encrypt(text):
        return 'encrypted:' + text
    monkeypatch.setattr(vault, 'encrypt_token', encrypt)
    asyncio.run(vault.archive_message(pool, _message(), 42, 'business-connection'))
    sql, *args = pool.execute.await_args.args
    assert 'ON CONFLICT (owner_id, chat_id, msg_id)' in sql
    assert args[:4] == [42, 'business-connection', 7001, 8]
    assert args[8] == encrypt(EXPECTED)
    row = {'chat_id': 7001, 'msg_id': 8, 'direction': 'in', 'text_enc': args[8],
        'media_type': None, 'media_name': None, 'peer_name': 'Покупатель',
        'peer_username': None, 'msg_date': None, 'is_deleted': False, 'is_edited': False}
    pool.fetchval = AsyncMock(return_value=1)
    pool.fetch = AsyncMock(side_effect=[[row], []])
    monkeypatch.setattr(vault, 'decrypt_token', lambda text: text.removeprefix('encrypted:'))
    found = asyncio.run(vault.search_messages(pool, 42, 'доставка'))
    assert found['results'][0]['text'] == EXPECTED
    assert pool.fetch.await_args_list[0].args[1] == 42
    assert 'WHERE owner_id=$1' in pool.fetch.await_args_list[0].args[0]


def test_incoming_rich_reply_reaches_workflow_and_contact_signal():
    reply = AsyncMock(wraps=runtime.on_reply)
    signal = AsyncMock()
    class Pool(_FakePool):
        async def fetchrow(self, query, *args):
            if 'FROM workflow_runs' in query:
                assert args == (555, 7001)
                return {'id': 9, 'exec_seq': 1, 'current_step': 0, 'owner_id': 1,
                    'steps_snapshot': [{'type': 'ask', 'save_as': 'request'}], 'vars': {}}
            return await super().fetchrow(query, *args)
    pool = Pool()
    pool.execute = AsyncMock(return_value='UPDATE 1')
    message = _message().model_dump(mode='json', exclude_none=True)
    message['from'] = {'id': 7001, 'first_name': 'Покупатель', 'is_bot': False}
    async def go():
        with (patch('database.db.get_update_offset', AsyncMock(return_value=0)),
              patch('database.db.set_update_offset', AsyncMock()),
              patch('database.db.get_active_auto_replies', AsyncMock(return_value=[])),
              patch('database.db.get_active_funnels', AsyncMock(return_value=[])),
              patch('database.db.get_active_automation_rules', AsyncMock(return_value=[])),
              patch('database.db.get_active_experiment', AsyncMock(return_value=None)),
              patch('database.db.record_user_activity', AsyncMock(return_value=(False, None))),
              patch('database.db.upsert_users', AsyncMock()),
              patch.object(ar, '_record_bot_ok', AsyncMock()),
              patch('services.brand_injection.is_free_tier', AsyncMock(return_value=False)),
              patch('services.virtual_layer.signal_for_telegram_user', signal),
              patch('services.workflow_runtime._log', AsyncMock()),
              patch('services.workflow_runtime.bus.emit', AsyncMock()),
              patch('services.workflow_runtime.wake'),
              patch('services.workflow_runtime.on_reply', reply)):
            await ar._process_bot(pool, object(), 555, 'fixture',
                updates=[{'update_id': 1, 'message': message}])
    asyncio.run(go())
    reply.assert_awaited_once()
    assert reply.await_args.args[1:] == (555, 7001, EXPECTED)
    assert any(call.args[1:4] == (1, 7001, 'replied') for call in signal.await_args_list)
    writes = pool.execute.await_args_list
    assert any('UPDATE workflow_runs' in call.args[0] and call.args[-1] == EXPECTED for call in writes)
    assert any('UPDATE bot_users' in call.args[0] and call.args[1:] ==
               (555, 7001, 'request', EXPECTED) for call in writes)


def test_legacy_text_and_caption_keep_priority():
    msg = _message()
    assert vault.text_of(msg.model_copy(update={'text': 'Обычный текст'})) == 'Обычный текст'
    assert vault.text_of(msg.model_copy(update={'caption': 'Подпись'})) == 'Подпись'


def test_first_nested_rich_photo_retains_downloadable_file():
    msg = Message.model_validate({'message_id': 1, 'date': 0,
        'chat': {'id': 7, 'type': 'private'}, 'rich_message': {'blocks': [
            {'type': 'expandable_blockquote', 'blocks': [{'type': 'photo', 'photo': [
                {'file_id': 'small', 'file_unique_id': 'u1', 'width': 1, 'height': 1},
                {'file_id': 'large', 'file_unique_id': 'u2', 'width': 9, 'height': 9}],
                'caption': {'text': 'Квитанция'}}]}]}})
    assert vault.media_of(msg)['media_file_id'] == 'large'
    assert 'Квитанция' in vault.text_of(msg)


def test_nested_tables_lists_legacy_quotes_and_inline_formats_are_visible():
    rich = {'blocks': [
        {'type': 'details', 'summary': 'Условия', 'blocks': [
            {'type': 'list', 'items': [{'blocks': [{'type': 'paragraph', 'text': [
                {'type': 'url', 'text': 'Доставка', 'url': 'https://secret.invalid'},
                {'type': 'custom_emoji', 'alternative_text': '🚚'}]}]}]},
            {'type': 'table', 'cells': [[{'text': 'Срок'}, {'text': 'завтра'}]]},
            {'type': 'expandable_blockquote', 'text': 'Старая цитата'},
        ]}, {'type': 'anchor', 'name': 'hidden-metadata'}]}
    text, media = incoming_rich_content(rich)
    assert text == 'Условия\nДоставка🚚\nСрок\tзавтра\nСтарая цитата'
    assert media is None


def test_untrusted_structures_are_bounded_and_metadata_is_not_text():
    cyclic = {'blocks': []}
    cyclic['blocks'].append(cyclic)
    assert incoming_rich_content(cyclic) == (None, None)
    assert incoming_rich_content({'blocks': [{'type': [], 'url': 'hidden'}]}) == (None, None)
    text, _ = incoming_rich_content({'blocks': [{'type': 'paragraph', 'text': 'x' * 100_000}]})
    assert len(text) <= 65_536
    node = {'type': 'paragraph', 'text': 'deep'}
    for _ in range(40):
        node = {'type': 'expandable_blockquote', 'blocks': [node]}
    assert incoming_rich_content({'blocks': [node]}) == (None, None)


def test_legacy_attachment_wins_over_nested_rich_media():
    msg = SimpleNamespace(document=SimpleNamespace(file_id='original'),
        rich_message={'blocks': [{'type': 'document', 'document': {'file_id': 'nested'}}]})
    assert vault.media_of(msg)['media_file_id'] == 'original'

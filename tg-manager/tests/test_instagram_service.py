"""Границы Direct: подпись, тип аккаунта, окно ответа и честные исходы Meta."""
from __future__ import annotations

import hashlib
import hmac
from datetime import UTC, datetime, timedelta

import pytest
from services import instagram as ig


def _ready(**changes):
    row = {'status': 'active', 'kind': 'professional', 'opted_out': False,
           'peer_id': '123', 'last_incoming_at': datetime.now(UTC) - timedelta(hours=1)}
    row.update(changes)
    return row


def test_signature_is_for_exact_bytes_and_configured_secret(monkeypatch):
    body = b'{"object":"instagram"}'
    monkeypatch.setenv('INSTAGRAM_APP_SECRET', 'test-only-secret')
    signature = 'sha256=' + hmac.new(b'test-only-secret', body, hashlib.sha256).hexdigest()
    assert ig.verify_signature(body, signature)
    assert not ig.verify_signature(body + b' ', signature)
    assert not ig.verify_signature(body, 'sha256=неподписано')
    assert not ig.verify_signature(body, None)
    monkeypatch.delenv('INSTAGRAM_APP_SECRET')
    assert not ig.verify_signature(body, signature)


@pytest.mark.parametrize('changes,expected', [
    ({}, True), ({'kind': 'personal'}, False), ({'status': 'disconnected'}, False),
    ({'opted_out': True}, False), ({'peer_id': None}, False),
    ({'last_incoming_at': None}, False),
    ({'last_incoming_at': datetime.now(UTC) - timedelta(hours=25)}, False),
    ({'last_incoming_at': datetime.now(UTC) + timedelta(hours=1)}, False),
])
def test_direct_eligibility(changes, expected):
    eligible, reason = ig.reply_eligibility(_ready(**changes))
    assert eligible is expected
    assert bool(reason) is not expected


def test_exact_window_boundary_and_naive_timestamp():
    now = datetime(2026, 11, 16, 12, tzinfo=UTC)
    assert not ig.reply_eligibility(_ready(last_incoming_at=now - timedelta(hours=24)), now)[0]
    assert ig.reply_eligibility(_ready(last_incoming_at=(now - timedelta(hours=23)).replace(tzinfo=None)), now)[0]


@pytest.mark.parametrize('value', [None, True, [], {}, '', '@@', 'https://instagram.com/a', '<script>', 'a' * 31])
def test_username_rejects_non_names(value):
    with pytest.raises(ig.InstagramError):
        ig._username(value)


def test_username_normalization_and_personal_capabilities():
    assert ig._username(' @My.Name_2 ') == 'my.name_2'
    assert ig.capabilities()['personal']['manual_only']
    assert not ig.capabilities()['personal']['direct']


@pytest.mark.parametrize('value', ['текст\x00', chr(0xD800), chr(0xDFFF)])
def test_database_bound_strings_reject_null_and_unpaired_surrogates(value):
    with pytest.raises(ig.InstagramError, match='недопустимые символы'):
        ig._bounded(value, 1000, 'Текст')


def _payload(*, echo=False, recipient='111', sender='222', timestamp=None):
    return {'object': 'instagram', 'entry': [{'id': '111', 'messaging': [{
        'sender': {'id': sender}, 'recipient': {'id': recipient},
        'timestamp': timestamp or datetime.now(UTC).timestamp() * 1000,
        'message': {'mid': 'mid.example', 'text': 'Привет <данные>', 'is_echo': echo},
    }]}]}


def test_incoming_and_echo_have_different_direction_without_identity_collision():
    incoming = next(iter(ig._webhook_events(_payload())))
    echo = next(iter(ig._webhook_events(_payload(echo=True, sender='111', recipient='222'))))
    assert incoming[:4] == ('111', '222', 'mid.example', 'Привет <данные>')
    assert incoming[-1] is False
    assert echo[0:2] == ('111', '222')
    assert echo[-1] is True


@pytest.mark.parametrize('change', [
    lambda p: p.update(object='page'),
    lambda p: p['entry'][0]['messaging'][0]['recipient'].update(id='333'),
    lambda p: p['entry'][0]['messaging'][0].update(timestamp='не время'),
    lambda p: p['entry'][0]['messaging'][0].update(timestamp=float('inf')),
    lambda p: p['entry'][0]['messaging'][0]['message'].update(is_deleted=True),
    lambda p: p['entry'][0]['messaging'][0]['message'].update(mid=''),
    lambda p: p['entry'][0]['messaging'][0].update(timestamp=(datetime.now(UTC) + timedelta(hours=1)).timestamp() * 1000),
])
def test_unrelated_or_invalid_events_are_ignored(change):
    payload = _payload()
    change(payload)
    assert not list(ig._webhook_events(payload))


class _Response:
    def __init__(self, status, data):
        self.status = status
        self.data = data

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        return None

    async def json(self):
        if isinstance(self.data, Exception):
            raise self.data
        return self.data


class _Session:
    def __init__(self, response, calls):
        self.response = response
        self.calls = calls

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        return None

    def request(self, *args, **kwargs):
        self.calls.append((args, kwargs))
        if isinstance(self.response, Exception):
            raise self.response
        return self.response


@pytest.mark.asyncio
@pytest.mark.parametrize('status,data,expected,uncertain', [
    (400, {'error': {'code': 190, 'message': 'secret-token'}}, 401, False),
    (403, {'error': {'code': 200}}, 403, False),
    (429, {'error': {'code': 4}}, 429, False),
    (500, {}, 502, True),
    (200, ValueError('secret-token'), 502, True),
])
async def test_graph_error_classification_never_exposes_raw_error(monkeypatch, status, data, expected, uncertain):
    calls = []
    monkeypatch.setattr(ig.aiohttp, 'ClientSession', lambda **kw: _Session(_Response(status, data), calls))
    with pytest.raises(ig.InstagramError) as exc:
        await ig._graph('POST', '111/messages', 'secret-token', data={'message': {'text': 'Привет'}})
    assert exc.value.status == expected
    assert exc.value.uncertain is uncertain
    assert 'secret-token' not in str(exc.value)
    assert calls[0][1]['headers'] == {'Authorization': 'Bearer secret-token'}
    assert calls[0][1]['allow_redirects'] is False
    assert 'secret-token' not in calls[0][0][1]


@pytest.mark.asyncio
async def test_graph_timeout_is_uncertain_without_automatic_retry(monkeypatch):
    calls = []
    monkeypatch.setattr(ig.aiohttp, 'ClientSession', lambda **kw: _Session(TimeoutError(), calls))
    with pytest.raises(ig.InstagramError) as exc:
        await ig._graph('POST', '111/messages', 'token')
    assert exc.value.uncertain
    assert len(calls) == 1


def test_safe_output_removes_token_and_marks_stale_send_unknown():
    account = ig._account({'id': 1, 'kind': 'personal', 'username': 'someone',
                           'status': 'active', 'token_enc': 'secret'})
    assert 'token_enc' not in account
    assert account['manual_only']
    message = ig._message({'id': 1, 'text_enc': ig.encrypt_token('Текст'), 'status': 'sending',
                           'created_at': datetime.now(UTC) - timedelta(minutes=3)})
    assert message['text'] == 'Текст'
    assert 'text_enc' not in message
    assert message['status'] == 'unknown'

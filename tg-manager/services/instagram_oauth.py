"""Instagram Login: одноразовый state, привязка браузера, серверный обмен токена.

State не является сессией владельца. Callback принимается только с отдельной
случайной HttpOnly-cookie того браузера, который начал авторизацию. Оба значения
хранятся в БД хешами, связаны с владельцем и расходуются атомарно до обмена кода.
"""
from __future__ import annotations

import hashlib
import hmac
import html
import json
import logging
import os
import re
import secrets
from asyncio import IncompleteReadError
from datetime import UTC, datetime, timedelta
from urllib.parse import urlencode, urlsplit

import aiohttp
from aiohttp import web

from services import instagram as ig
from services.token_vault import decrypt_token, encrypt_token

log = logging.getLogger(__name__)
_AUTHORIZE_URL = 'https://www.instagram.com/oauth/authorize'
_CODE_URL = 'https://api.instagram.com/oauth/access_token'
_EXCHANGE_URL = 'https://graph.instagram.com/access_token'
_REFRESH_URL = 'https://graph.instagram.com/refresh_access_token'
_COOKIE_PATH = '/oauth/instagram'
_CALLBACK_PATH = '/oauth/instagram/callback'
_TTL = 600
_SECRET_VALUE = re.compile(r'^[A-Za-z0-9_-]{43}$')
_SCOPES = ('instagram_business_basic', 'instagram_business_manage_messages')


def redirect_uri():
    configured = os.getenv('INSTAGRAM_OAUTH_REDIRECT_URI', '').strip()
    if not configured:
        base = os.getenv('PUBLIC_BASE_URL', '').strip().rstrip('/')
        if base:
            configured = base + _CALLBACK_PATH
    try:
        parsed = urlsplit(configured)
        if (parsed.scheme != 'https' or not parsed.hostname or parsed.username or parsed.password
                or parsed.query or parsed.fragment or parsed.path != _CALLBACK_PATH
                or any(c.isspace() or ord(c) < 32 for c in configured)):
            return ''
        _ = parsed.port
    except ValueError:
        return ''
    return configured


def missing_settings():
    missing = []
    if not re.fullmatch(r'[0-9]{1,40}', os.getenv('INSTAGRAM_OAUTH_CLIENT_ID', '').strip()):
        missing.append('INSTAGRAM_OAUTH_CLIENT_ID')
    if not os.getenv('INSTAGRAM_OAUTH_CLIENT_SECRET', '').strip():
        missing.append('INSTAGRAM_OAUTH_CLIENT_SECRET')
    if not redirect_uri():
        missing.append('INSTAGRAM_OAUTH_REDIRECT_URI')
    return missing


def status_configured():
    return not missing_settings()


def _require_configured():
    # Не 503. «Сервис недоступен» означает «повторите позже», а повтор здесь
    # не поможет никогда: ключей приложения Instagram на сервере нет, и
    # появятся они только если их заведёт администратор. Владелец, читая
    # «недоступен», ждёт и пробует снова; читая 409 с этой фразой — знает, что
    # делать. Заодно это снимает ответ класса 5xx с живого действия: его
    # сторожит tests/test_every_action_survives_rubbish_in_its_body_postgres.
    if not status_configured():
        raise ig.InstagramError(
            'Вход Instagram не настроен на этом сервере: нет ключей приложения '
            'Instagram. Передайте это администратору Infragram — повторная '
            'попытка сама ничего не изменит.', 409)


def _hash(value):
    return hashlib.sha256(value.encode()).hexdigest()


def _cookie_name(state):
    return '__Secure-ig_oauth_' + _hash(state)[:16]


def _secure_value(value):
    return isinstance(value, str) and bool(_SECRET_VALUE.fullmatch(value))


def _auth_url(state, callback_uri, extra_scopes=()):
    return _AUTHORIZE_URL + '?' + urlencode({
        'client_id': os.getenv('INSTAGRAM_OAUTH_CLIENT_ID', '').strip(),
        'redirect_uri': callback_uri,
        'response_type': 'code',
        'scope': ','.join((*_SCOPES, *extra_scopes)),
        'state': state,
        'force_reauth': 'true',
    })


async def create_authorization(pool, owner_id):
    """Возвращает (authorization_url, state, browser_secret), секреты только клиенту-cookie."""
    _require_configured()
    state, browser = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
    uri = redirect_uri()
    async with pool.acquire() as conn, conn.transaction():
        await conn.execute('SELECT pg_advisory_xact_lock(hashtextextended($1,0))', f'ig-oauth-owner:{int(owner_id)}')
        await conn.execute('DELETE FROM instagram_oauth_states WHERE owner_id=$1 AND expires_at < now()', int(owner_id))
        count = await conn.fetchval('''SELECT count(*) FROM instagram_oauth_states
            WHERE owner_id=$1 AND used_at IS NULL AND expires_at > now()''', int(owner_id))
        if count >= 5:
            raise ig.InstagramError('Слишком много незавершённых подключений. Закройте старые окна и повторите через 10 минут.', 429)
        await conn.execute('''INSERT INTO instagram_oauth_states
            (state_hash,browser_hash,owner_id,client_id,redirect_uri)
            VALUES ($1,$2,$3,$4,$5)''', _hash(state), _hash(browser), int(owner_id),
                           os.getenv('INSTAGRAM_OAUTH_CLIENT_ID', '').strip(), uri)
    # Администратор платформы подключает страницу агента Infragram: ей нужно ещё
    # право публиковать посты (services/platform_instagram). Остальным — как раньше.
    from services import platform_acquisition, platform_instagram
    extra = (platform_instagram.PUBLISH_SCOPES
             if platform_acquisition.is_platform_owner(owner_id) else ())
    return _auth_url(state, uri, extra), state, browser


async def claim_authorization(pool, state, browser):
    """Один атомарный расход state; неправильная cookie его не уничтожает."""
    if not _secure_value(state) or not _secure_value(browser):
        raise ig.InstagramError('Не удалось проверить браузер входа. Начните подключение заново в том же окне.', 403)
    row = await pool.fetchrow('''UPDATE instagram_oauth_states SET used_at=now()
        WHERE state_hash=$1 AND browser_hash=$2 AND used_at IS NULL AND expires_at>now()
        RETURNING owner_id,client_id,redirect_uri''', _hash(state), _hash(browser))
    if not row:
        raise ig.InstagramError('Ссылка входа истекла, уже использована или открыта в другом браузере. Начните заново.', 403)
    if not hmac.compare_digest(row['client_id'].encode(), os.getenv('INSTAGRAM_OAUTH_CLIENT_ID', '').strip().encode()):
        raise ig.InstagramError('Настройки Instagram изменились. Начните подключение заново.', 409)
    return dict(row)


async def _token_request(method, url, *, data=None, params=None):
    # URL фиксирован самим модулем. Ни тело ответа Meta, ни URL с токеном
    # в исключения/логи не передаются; перенаправления с секретами запрещены.
    try:
        async with (
            aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=25)) as session,
            session.request(method, url, data=data, params=params, allow_redirects=False) as response,
        ):
            try:
                raw = await response.content.readexactly(65537)
            except IncompleteReadError as exc:
                raw = exc.partial
            if len(raw) > 65536:
                raise ig.InstagramError('Instagram вернул слишком большой ответ. Начните подключение заново.', 502)
            try:
                result = json.loads(raw)
            except (ValueError, UnicodeDecodeError):
                raise ig.InstagramError('Instagram вернул неизвестный ответ. Повторите подключение.', 502) from None
            if response.status >= 500:
                raise ig.InstagramError('Сервис входа Instagram временно недоступен. Повторите позже.', 502)
            if response.status == 429:
                raise ig.InstagramError('Instagram ограничил частоту входа. Повторите позже.', 429)
            if response.status != 200 or not isinstance(result, dict) or result.get('error') or result.get('error_type'):
                raise ig.InstagramError('Instagram отклонил вход или обновление доступа. Подключите аккаунт заново.', 409)
            return result
    except (TimeoutError, aiohttp.ClientError):
        raise ig.InstagramError('Связь с сервисом входа Instagram прервалась. Начните подключение заново.', 502) from None


def _token(result):
    value = result.get('access_token')
    if not isinstance(value, str) or not value or len(value) > 4096 or any(not 33 <= ord(c) <= 126 for c in value):
        raise ig.InstagramError('Instagram не выдал корректный доступ. Подключите аккаунт заново.', 502)
    return value


def _expiry(result, issued_at):
    seconds = result.get('expires_in')
    if isinstance(seconds, bool) or not isinstance(seconds, int) or not 60 <= seconds <= 90 * 86400:
        raise ig.InstagramError('Instagram не подтвердил срок доступа. Подключите аккаунт заново.', 502)
    return issued_at + timedelta(seconds=seconds)


async def exchange_code(code, callback_uri):
    if not isinstance(code, str) or not code or len(code) > 4096 or any(c.isspace() for c in code):
        raise ig.InstagramError('Instagram не передал код входа. Начните подключение заново.')
    short = await _token_request('POST', _CODE_URL, data={
        'client_id': os.getenv('INSTAGRAM_OAUTH_CLIENT_ID', '').strip(),
        'client_secret': os.getenv('INSTAGRAM_OAUTH_CLIENT_SECRET', '').strip(),
        'grant_type': 'authorization_code', 'redirect_uri': callback_uri, 'code': code,
    })
    # Текущий ответ Meta обёрнут в data; поддерживаем и прежний плоский формат.
    if 'data' in short:
        records = short['data']
        if not isinstance(records, list) or len(records) != 1 or not isinstance(records[0], dict):
            raise ig.InstagramError('Instagram не подтвердил аккаунт. Начните подключение заново.', 502)
        short = records[0]
    permissions = short.get('permissions')
    if permissions is not None:
        if isinstance(permissions, str):
            permissions = permissions.split(',')
        if (not isinstance(permissions, list) or not all(isinstance(item, str) for item in permissions)
                or not set(_SCOPES).issubset(set(permissions))):
            raise ig.InstagramError('Разрешите Instagram доступ к профилю и сообщениям.', 403)
    long = await _token_request('GET', _EXCHANGE_URL, params={
        'grant_type': 'ig_exchange_token',
        'client_secret': os.getenv('INSTAGRAM_OAUTH_CLIENT_SECRET', '').strip(),
        'access_token': _token(short),
    })
    issued = datetime.now(UTC)
    return _token(long), issued, _expiry(long, issued)


async def connect_with_code(pool, owner_id, code, callback_uri):
    access_token, issued, expires = await exchange_code(code, callback_uri)
    account = await ig.connect_account(pool, owner_id, 'professional', token=access_token)
    # connect_account проверил профиль и подписку; CAS исключает запись срока
    # уже заменённому/отключённому токену при одновременном действии владельца.
    async with pool.acquire() as conn, conn.transaction():
        row = await conn.fetchrow('''SELECT token_enc,status FROM instagram_accounts
            WHERE owner_id=$1 AND id=$2 FOR UPDATE''', int(owner_id), account['id'])
        if not row or row['status'] != 'active' or not row['token_enc'] or decrypt_token(row['token_enc']) != access_token:
            raise ig.InstagramError('Подключение уже изменено в другом окне. Обновите список аккаунтов.', 409)
        saved = await conn.fetchrow('''UPDATE instagram_accounts SET token_issued_at=$3,
            token_expires_at=$4,token_refreshed_at=NULL,updated_at=now()
            WHERE owner_id=$1 AND id=$2 RETURNING *''', int(owner_id), account['id'], issued, expires)
    return ig._account(saved)


async def refresh_account(pool, owner_id, account_id):
    _require_configured()
    async with pool.acquire() as conn, conn.transaction():
        row = await conn.fetchrow('''SELECT * FROM instagram_accounts
            WHERE owner_id=$1 AND id=$2 FOR UPDATE''', int(owner_id), int(account_id))
        if not row:
            raise ig.InstagramError('Аккаунт не найден.', 404)
        if row['kind'] != 'professional' or row['status'] != 'active' or not row['token_enc']:
            raise ig.InstagramError('Подключите профессиональный аккаунт через вход Instagram.', 409)
        issued = row['token_refreshed_at'] or row['token_issued_at']
        expires = row['token_expires_at']
        now = datetime.now(UTC)
        if not issued or not expires:
            raise ig.InstagramError('Для этого доступа неизвестен срок. Подключите аккаунт через вход Instagram.', 409)
        if expires <= now + timedelta(seconds=30):
            raise ig.InstagramError('Доступ Instagram истёк. Подключите аккаунт заново.', 409)
        if issued > now - timedelta(hours=24):
            raise ig.InstagramError('Доступ можно обновить через 24 часа после выдачи или последнего обновления.', 409)
        token = decrypt_token(row['token_enc'])
        if not token or token.startswith('ENC:'):
            raise ig.InstagramError('Не удалось прочитать доступ Instagram. Подключите аккаунт заново.', 409)
        result = await _token_request('GET', _REFRESH_URL, params={
            'grant_type': 'ig_refresh_token', 'access_token': token,
        })
        issued = datetime.now(UTC)
        new_token, expires = _token(result), _expiry(result, issued)
        updated = await conn.fetchrow('''UPDATE instagram_accounts SET token_enc=$3,
            token_expires_at=$4,token_refreshed_at=$5,updated_at=now()
            WHERE owner_id=$1 AND id=$2 RETURNING *''', int(owner_id), int(account_id),
                                      encrypt_token(new_token), expires, issued)
    return ig._account(updated)


def _page(message, status=200):
    body = ('<!doctype html><html lang="ru"><meta charset="utf-8">'
            '<meta name="viewport" content="width=device-width,initial-scale=1">'
            '<title>Подключение Instagram</title><body><h1>Instagram</h1>'
            '<p>' + html.escape(message) + '</p>'
            '<p><a href="/miniapp/#instagram">Вернуться в Infragram</a></p></body></html>')
    response = web.Response(text=body, status=status, content_type='text/html')
    response.headers.update({
        'Cache-Control': 'no-store', 'Pragma': 'no-cache', 'Referrer-Policy': 'no-referrer',
        'Content-Security-Policy': "default-src 'none'; base-uri 'none'; frame-ancestors 'none'; form-action 'none'",
        'X-Content-Type-Options': 'nosniff',
    })
    return response


def request_handlers(pool):
    from services.mini_app_api import _err, _get_uid, _json_resp
    from services.mini_app_instagram import _body, _positive_id

    async def instagram_oauth_start(request):
        uid = _get_uid(request)
        if not uid:
            return _err('Войдите в Infragram', 401)
        try:
            url, state, browser = await create_authorization(pool, uid)
            response = _json_resp({'ok': True, 'authorization_url': url})
            response.set_cookie(_cookie_name(state), browser, secure=True, httponly=True,
                                samesite='Lax', max_age=_TTL, path=_COOKIE_PATH)
            response.headers['Cache-Control'] = 'no-store'
            response.headers['Referrer-Policy'] = 'no-referrer'
            return response
        except ig.InstagramError as exc:
            return _err(exc.message, exc.status)
        except Exception as exc:  # noqa: BLE001 — не выводить OAuth-секреты из исключений
            log.error('Instagram OAuth start: %s', type(exc).__name__)
            return _err('Не удалось начать вход Instagram. Повторите позже.', 500)

    async def instagram_oauth_callback(request):
        state = request.query.get('state', '')
        cookie = request.cookies.get(_cookie_name(state), '') if _secure_value(state) else ''
        try:
            _require_configured()
            claimed = await claim_authorization(pool, state, cookie)
            if request.query.get('error'):
                raise ig.InstagramError('Вход отменён или доступ не предоставлен. Начните подключение заново.')
            from services import platform_ban
            try:
                banned = await platform_ban.is_banned(pool, claimed['owner_id'], strict=True)
            except Exception:  # noqa: BLE001 — на границе OAuth сбой проверки закрывает доступ
                raise ig.InstagramError('Не удалось проверить доступ к Infragram. Начните подключение позже.', 503) from None
            if banned:
                raise ig.InstagramError(platform_ban.BANNED_TEXT, 403)
            code = request.query.get('code', '')
            await connect_with_code(pool, claimed['owner_id'], code, claimed['redirect_uri'])
            response = _page('Instagram подключён. Вернитесь в Infragram и обновите список аккаунтов.')
        except ig.InstagramError as exc:
            response = _page(exc.message, exc.status)
        except Exception as exc:  # noqa: BLE001 — строка исключения может включать код/токен
            log.error('Instagram OAuth callback: %s', type(exc).__name__)
            response = _page('Не удалось подключить Instagram. Начните подключение заново.', 500)
        if _secure_value(state):
            response.set_cookie(_cookie_name(state), '', max_age=0, expires='Thu, 01 Jan 1970 00:00:00 GMT',
                                path=_COOKIE_PATH, secure=True, httponly=True, samesite='Lax')
        return response

    async def instagram_oauth_refresh(request):
        uid = _get_uid(request)
        if not uid:
            return _err('Войдите в Infragram', 401)
        try:
            data = await _body(request)
            account_id = _positive_id(data.get('account_id'), 'Аккаунт')
            account = await refresh_account(pool, uid, account_id)
            response = _json_resp({'ok': True, 'account': account})
            response.headers['Cache-Control'] = 'no-store'
            return response
        except ig.InstagramError as exc:
            return _err(exc.message, exc.status)
        except ValueError as exc:
            return _err(str(exc), 400)
        except Exception as exc:  # noqa: BLE001 — не выводить токены и ответы Meta
            log.error('Instagram OAuth refresh: %s', type(exc).__name__)
            return _err('Не удалось обновить доступ Instagram. Повторите позже.', 500)

    return {'start': instagram_oauth_start, 'callback': instagram_oauth_callback,
            'refresh': instagram_oauth_refresh}


def setup_routes(app, pool):
    """Совместимая точка входа для самостоятельного OAuth-сервера и тестов."""
    from services.mini_app_instagram_oauth import setup_routes as register_routes

    register_routes(app, pool)

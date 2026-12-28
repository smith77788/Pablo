"""Read-only, fail-closed export of the supported managed-bot configuration.

No Bot API calls, credentials, deployment or live webhook changes belong here.
"""
from __future__ import annotations

import hashlib
import io
import json
import re
import zipfile
from pathlib import Path
from urllib.parse import urlsplit

from aiohttp import web

from services.op_status import IN_FLIGHT

_TEMPLATES = Path(__file__).with_name('serverless_templates')
_MAX_RULES = 500
_MAX_BYTES = 2_000_000
_PLACEHOLDERS = {'FIRST_NAME', 'LAST_NAME', 'FULL_NAME', 'USERNAME', 'BOT_NAME'}
_SECRET = re.compile(r'\b(?:\d{5,}|app\d+):[A-Za-z0-9_-]{20,}|-----BEGIN .*PRIVATE KEY-----|(?:postgres(?:ql)?|socks[45]?)://', re.IGNORECASE)
_FEATURES = {
    'funnels': 'Активные воронки с шагами', 'workflows': 'Активные сценарии и операции',
    'automation': 'Правила автоматизации, включая ИИ', 'ai': 'ИИ-менеджер продаж',
    'experiments': 'Активные A/B-тесты', 'auto_funnels': 'Автоматические цепочки',
    'flood': 'Защита от накрутки', 'schedule': 'Ожидающие рассылки по расписанию',
    'deeplinks': 'Учёт диплинков и рефералов', 'mirror': 'Зеркало управления Infragram',
    'widgets': 'Интерактивные виджеты',
    'operations': 'Незавершённые операции для бота',
}
_FEATURE_QUERY = """
SELECT 'funnels' AS feature, COUNT(*) AS count FROM funnels WHERE bot_id=$1 AND is_active
UNION ALL SELECT 'workflows', COUNT(*) FROM workflow_definitions
 WHERE owner_id=$2 AND is_active AND
 (bot_id=$1 OR $1=ANY(bot_ids) OR (bot_id IS NULL AND COALESCE(cardinality(bot_ids),0)=0))
UNION ALL SELECT 'automation', COUNT(*) FROM automation_rules WHERE bot_id=$1 AND is_active
UNION ALL SELECT 'ai', COUNT(*) FROM bot_sales_personas p WHERE p.is_active AND (p.bot_id=$1
 OR p.id IN (SELECT persona_id FROM sales_persona_extra WHERE kind='bot' AND target_id=$1))
UNION ALL SELECT 'experiments', COUNT(*) FROM experiments WHERE bot_id=$1 AND status='active'
UNION ALL SELECT 'auto_funnels', COUNT(*) FROM auto_funnels WHERE bot_id=$1 AND enabled
UNION ALL SELECT 'flood', COUNT(*) FROM bot_flood_config WHERE bot_id=$1 AND mode<>'off'
UNION ALL SELECT 'schedule', COUNT(*) FROM scheduled_broadcasts
 WHERE bot_id=$1 AND status IN ('pending','processing')
UNION ALL SELECT 'deeplinks', COUNT(*) FROM bot_deep_links WHERE bot_id=$1
UNION ALL SELECT 'mirror', COUNT(*) FROM mirror_bots WHERE bot_id=$1 AND owner_id=$2
UNION ALL SELECT 'widgets', COUNT(*) FROM bot_widgets WHERE bot_id=$1 AND allow_queries
UNION ALL SELECT 'operations', COUNT(*) FROM operation_queue
 WHERE owner_id=$2 AND status=ANY($3::text[]) AND
 (params->>'bot_id'=$1::text OR params->'bot_ids' @> jsonb_build_array($1::bigint)
  OR params->'bot_ids' @> jsonb_build_array($1::text))
"""


def _json(value) -> str:
    # Exported values are data in an ES module, never interpolation into code.
    return json.dumps(value, ensure_ascii=True, sort_keys=True, separators=(',', ':'))


def _config(bot, rules) -> dict:
    return {'format': 1, 'bot': {key: bot.get(key) for key in ('bot_id', 'username', 'first_name')},
            'rules': [{key: rule.get(key) for key in
                       ('id', 'trigger_type', 'keyword', 'response_text', 'match_mode',
                        'buttons', 'priority', 'reply_delay_sec', 'active_from_hour', 'active_to_hour')}
                      for rule in rules]}


def _rule_problems(rule) -> list[str]:
    problems = []
    if rule.get('trigger_type') not in ('start', 'keyword', 'any'):
        problems.append('неподдерживаемый тип срабатывания')
    if rule.get('trigger_type') == 'keyword' and not str(rule.get('keyword') or '').strip():
        problems.append('пустое ключевое слово')
    if (rule.get('match_mode') or 'contains') not in ('contains', 'exact', 'starts'):
        problems.append('неподдерживаемое сравнение ключевых слов')
    if rule.get('reply_delay_sec'):
        problems.append('задержка ответа')
    if rule.get('active_from_hour') is not None or rule.get('active_to_hour') is not None:
        problems.append('рабочее окно по времени владельца')
    text = rule.get('response_text')
    if not isinstance(text, str) or not text.strip() or len(text) > 4096:
        problems.append('ответ должен содержать от 1 до 4096 символов')
    elif any(p not in _PLACEHOLDERS for p in re.findall(r'\{\{(.*?)\}\}', text)):
        problems.append('неподдерживаемые переменные текста (например, дата или время)')
    buttons = rule.get('buttons')
    if isinstance(buttons, str):
        try:
            buttons = json.loads(buttons)
        except (ValueError, TypeError):
            buttons = 'invalid'
    if buttons is not None and buttons != []:
        if not isinstance(buttons, list) or len(buttons) > 20:
            problems.append('неверный список кнопок')
        else:
            for button in buttons:
                if not isinstance(button, dict) or set(button) != {'text', 'url'}:
                    problems.append('поддерживаются только кнопки со ссылкой, без callback и действий')
                    break
                url = button.get('url')
                try:
                    parsed = urlsplit(url) if isinstance(url, str) else None
                    safe = (parsed and parsed.scheme in ('https', 'http') and parsed.hostname
                            and not parsed.username and not parsed.password and len(url) <= 2048)
                except ValueError:
                    safe = False
                if not safe or not isinstance(button.get('text'), str) or not 1 <= len(button['text']) <= 64:
                    problems.append('неверная или содержащая пароль ссылка кнопки')
                    break
    if _SECRET.search(_json(rule)):
        problems.append('обнаружены данные, похожие на секрет; удалите их из настройки')
    return problems


def capability_preview(bot, rules, features) -> dict:
    blockers = []
    for feature in features:
        if feature['count']:
            blockers.append({'code': feature['feature'], 'detail':
                             f"{_FEATURES.get(feature['feature'], 'Неизвестная функция')}: {feature['count']}. Перенос не поддерживается."})
    for flag, label in (('relay_enabled', 'Связь с оператором'), ('swarm_enabled', 'Рой ботов'),
                        ('b2b_enabled', 'Обмен между ботами')):
        if bot.get(flag):
            blockers.append({'code': flag, 'detail': label + ': перенос не поддерживается.'})
    for rule in rules:
        problems = _rule_problems(rule)
        if problems:
            blockers.append({'code': 'rule', 'rule_id': rule['id'],
                             'detail': f"Автоответ #{rule['id']}: " + '; '.join(problems) + '.'})
    if not rules:
        blockers.append({'code': 'empty', 'detail': 'Нет активных автоответов. Настройте /start или ответ на ключевое слово в карточке бота.'})
    if len(rules) > _MAX_RULES or len(_json(_config(bot, rules)).encode()) > _MAX_BYTES:
        blockers.append({'code': 'size', 'detail': 'Конфигурация превышает лимит экспорта: 500 правил или 2 МБ.'})
    revision = hashlib.sha256(_json({'config': _config(bot, rules), 'blockers': blockers}).encode()).hexdigest()
    return {'can_export': not blockers, 'revision': revision, 'blockers': blockers,
            'supported': {'rules': len(rules), 'start': sum(r['trigger_type'] == 'start' for r in rules),
                          'menus': sum(bool(r.get('buttons')) for r in rules)},
            'bot': _config(bot, [])['bot'],
            'scope': 'Только активные /start, автоответы и меню со ссылками. Это отдельный проект для проверки, а не перенос всей платформы.',
            'limitations': [
                'Проект отвечает только на личные текстовые сообщения. Группы, медиа, callback и другие типы обновлений не обрабатываются.',
                'Подписчики, переписка, CRM, аналитика, платежи и история операций в архив не входят.',
                'Команды и профиль BotFather, настройки Bot API и Mini App не копируются: проверьте их отдельно в Telegram.',
                'Автоматический сбор входящих, связь с оператором и учёт событий Infragram в проекте отсутствуют.',
                'Вебхук и работа подключённого бота не меняются. Сначала проверяйте проект на отдельном тестовом боте.',
                'Доставка без автоматических повторов: при сбое между записью события и отправкой ответ может быть пропущен.',
            ]}


def build_archive(bot, rules) -> bytes:
    """Only allowlisted source templates and whitelisted bot configuration enter ZIP."""
    problems = [p for rule in rules for p in _rule_problems(rule)]
    if problems:
        raise ValueError('Неподдерживаемая конфигурация')
    files = {name: (_TEMPLATES / name).read_bytes() for name in (
        'README.md', 'package.json', 'tgcloud.jsonc', '.gitignore',
        'tgcloud/schema.js', 'tgcloud/handlers/message.js', 'tgcloud/lib/reply.js')}
    files['tgcloud/lib/config.js'] = ('// Настройки — данные; секретов подключения здесь нет.\nexport const config = '
                                      + _json(_config(bot, rules)) + ';\n').encode()
    files['export-manifest.json'] = (_json({'format': 1, 'source': 'Infragram',
        'specification': 'https://core.telegram.org/bots/serverless/', 'cli': '0.2.0',
        'configuration_sha256': hashlib.sha256(files['tgcloud/lib/config.js']).hexdigest(),
        'files': {name: hashlib.sha256(data).hexdigest() for name, data in sorted(files.items())}}) + '\n').encode()
    output = io.BytesIO()
    with zipfile.ZipFile(output, 'w', compression=zipfile.ZIP_DEFLATED) as archive:
        for name, data in sorted(files.items()):
            entry = zipfile.ZipInfo(name, date_time=(2026, 1, 1, 0, 0, 0))
            entry.compress_type = zipfile.ZIP_DEFLATED
            entry.external_attr = 0o100644 << 16
            archive.writestr(entry, data)
    return output.getvalue()


def setup_routes(app: web.Application, pool) -> None:
    from services.mini_app_api import _bot_token, _err, _get_uid, _json_resp, log

    async def _source(request):
        uid = _get_uid(request)
        if not uid:
            return None, _err('Войдите в приложение', 401)
        try:
            bot_id = int(request.match_info['bot_id'])
            if not 0 < bot_id <= 2**52:
                raise ValueError
        except (KeyError, ValueError, TypeError):
            return None, _err('Неверный номер бота', 400)
        async with (pool.acquire() as connection,
                    connection.transaction(isolation='repeatable_read', readonly=True)):
            row = await connection.fetchrow(
                '''SELECT bot_id, username, first_name, relay_enabled, swarm_enabled, b2b_enabled
                   FROM managed_bots WHERE bot_id=$1 AND added_by=$2 AND deleted_at IS NULL''', bot_id, uid)
            if not row:
                return None, _err('Бот не найден', 404)
            bot = dict(row)
            rules = [dict(r) for r in await connection.fetch(
                '''SELECT id, trigger_type, keyword, response_text, match_mode, buttons,
                          priority, reply_delay_sec, active_from_hour, active_to_hour
                   FROM auto_replies WHERE bot_id=$1 AND is_active ORDER BY priority DESC, id''', bot_id)]
            features = [dict(r) for r in await connection.fetch(_FEATURE_QUERY, bot_id, uid, sorted(IN_FLIGHT))]
        try:
            manager_id = int((_bot_token() or '').split(':', 1)[0])
        except (ValueError, AttributeError):
            manager_id = None
        if bot_id == manager_id:
            features.append({'feature': 'mirror', 'count': 1})
        return (bot, rules, capability_preview(bot, rules, features)), None

    async def serverless_preview(request: web.Request) -> web.Response:
        try:
            source, error = await _source(request)
            if error is not None:
                return error
            response = _json_resp(source[2])
            response.headers['Cache-Control'] = 'no-store'
            return response
        except Exception as exc:  # noqa: BLE001 — no database credentials in public error
            log.error('serverless_preview failed (%s)', type(exc).__name__)
            return _err('Не удалось проверить конфигурацию бота. Повторите позже.', 503)

    async def serverless_export(request: web.Request) -> web.Response:
        try:
            source, error = await _source(request)
            if error is not None:
                return error
            try:
                body = await request.json()
            except (ValueError, TypeError):
                return _err('Не удалось разобрать запрос', 400)
            if not isinstance(body, dict) or set(body) != {'revision'} or not isinstance(body['revision'], str):
                return _err('Сначала проверьте совместимость бота', 400)
            bot, rules, preview = source
            if body['revision'] != preview['revision']:
                return _err('Настройки изменились. Обновите проверку совместимости.', 409)
            if not preview['can_export']:
                return _json_resp({'error': 'Экспорт заблокирован: конфигурация несовместима.',
                                   'blockers': preview['blockers']}, status=422)
            return web.Response(body=build_archive(bot, rules), content_type='application/zip', headers={
                'Content-Disposition': f'attachment; filename="infragram-serverless-{bot["bot_id"]}.zip"',
                'Cache-Control': 'no-store', 'X-Content-Type-Options': 'nosniff'})
        except Exception as exc:  # noqa: BLE001 — boundary must not expose source data
            log.error('serverless_export failed (%s)', type(exc).__name__)
            return _err('Не удалось собрать архив. Повторите проверку и попробуйте снова.', 503)

    app.router.add_get('/api/miniapp/bot/{bot_id}/serverless', serverless_preview)
    app.router.add_post('/api/miniapp/bot/{bot_id}/serverless/export', serverless_export)

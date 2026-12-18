from __future__ import annotations
from services.security import safe_csv_writer  # выгрузка без формул
import asyncio
import io
import json


# Сделка человека едет в выгрузку вместе с ним: выгрузка «Клиентов» без этапа
# и суммы была просто списком имён. Строка CRM у контакта одна
# (UNIQUE owner_id, contact_id), LEFT JOIN не размножает людей.
_SELECT = ('SELECT uc.*, cc.stage AS crm_stage, cc.deal_value AS crm_deal_value, '
           'cc.currency AS crm_currency, cc.next_reminder_at AS crm_next_reminder_at '
           'FROM unified_contacts uc LEFT JOIN contact_crm cc '
           'ON cc.contact_id = uc.id AND cc.owner_id = uc.owner_id ')


async def _rows(pool, owner_id: int, contact_ids: list | None) -> list:
    if contact_ids is None:
        return await pool.fetch(
            _SELECT + 'WHERE uc.owner_id=$1 ORDER BY uc.first_name, uc.id', owner_id)
    if not contact_ids:
        return []
    return await pool.fetch(
        _SELECT + 'WHERE uc.owner_id=$1 AND uc.id IN (SELECT unnest($2::uuid[])) '
        'ORDER BY uc.first_name, uc.id',
        owner_id, contact_ids)


# Сборка выгрузки — чистый Python по всем контактам владельца (на 30 000
# контактов CSV ~1,4 с). В цикле событий она останавливала весь процесс —
# бот, экраны, исполнитель операций, — поэтому идёт в потоке.

async def export_csv(pool, owner_id: int, contact_ids: list = None) -> str:
    rows = await _rows(pool, owner_id, contact_ids)
    return await asyncio.to_thread(_csv_text, rows)


def _csv_text(rows) -> str:
    output = io.StringIO()
    writer = safe_csv_writer(output)
    writer.writerow(['ID', 'Telegram User ID', 'Username', 'First Name', 'Last Name',
                     'Display Name', 'Phones', 'Emails', 'Company', 'Position',
                     'Websites', 'Birthday', 'Notes', 'Tags', 'Color Label',
                     'Is Favorite', 'Is Premium', 'Importance Level', 'User Rating',
                     'Discovered At', 'Last Synced At', 'Created At',
                     'CRM Stage', 'Deal Value', 'Deal Currency', 'Next Reminder'])

    for r in rows:
        writer.writerow(_contact_to_csv_row(r))

    return output.getvalue()


# export_vcard (визитка ОДНОГО контакта) удалён: её не звал никто, а делает её
# теперь тот же export_vcf со списком из одного id — кнопка «📇 Визитка» в
# карточке. Второй формат визитки рядом с первым разошёлся бы с ним полями.


async def export_vcf(pool, owner_id: int, contact_ids: list = None) -> str:
    rows = await _rows(pool, owner_id, contact_ids)
    return await asyncio.to_thread(_vcf_text, rows)


def _vcard_text(value) -> str:
    return (str(value or '').replace('\\', '\\\\').replace('\r\n', '\n')
            .replace('\r', '\n').replace('\n', '\\n').replace(';', '\\;').replace(',', '\\,'))


def _vcard_line(line: str) -> str:
    # Keep physical lines at 75 UTF-8 bytes, including the continuation space.
    raw = line.encode('utf-8')
    if len(raw) <= 75:
        return line
    pieces = []
    start, end = 0, 75
    while end < len(raw):
        while raw[end] & 0xC0 == 0x80:
            end -= 1
        pieces.append(raw[start:end])
        start, end = end, end + 74
    pieces.append(raw[start:])
    return b'\r\n '.join(pieces).decode('utf-8')


def _text_values(value) -> list[str]:
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except ValueError:
            return []
    return [item for item in value if isinstance(item, str) and item] if isinstance(value, list) else []


def _vcf_text(rows) -> str:
    lines = []
    for d in rows:
        name, first = d.get('last_name') or '', d.get('first_name') or ''
        display = d.get('display_name') or f'{first} {name}'.strip()
        lines.extend(('BEGIN:VCARD', 'VERSION:3.0',
                      f'N:{_vcard_text(name)};{_vcard_text(first)};{_vcard_text(d.get("patronymic"))};;',
                      f'FN:{_vcard_text(display)}'))
        for field, prop in (('company', 'ORG'), ('position', 'TITLE'), ('notes', 'NOTE')):
            if d.get(field):
                lines.append(prop + ':' + _vcard_text(d[field]))
        for phone in _text_values(d.get('phones')):
            lines.append(f'TEL;TYPE=CELL:{_vcard_text(phone)}')
        for email in _text_values(d.get('emails')):
            lines.append(f'EMAIL:{_vcard_text(email)}')
        for w in _text_values(d.get('websites')):
            # URL is a URI, not escaped text; omit multiline invalid input.
            if '\r' not in w and '\n' not in w:
                lines.append(f'URL:{w}')
        if d.get('birthday'):
            lines.append(f'BDAY:{d["birthday"]}')
        if d.get('username'):
            lines.append(f'X-TELEGRAM:@{_vcard_text(d["username"])}')
        if d.get('telegram_user_id'):
            lines.append(f'X-TELEGRAM-ID:{d["telegram_user_id"]}')
        lines.append('END:VCARD')
    return ''.join(_vcard_line(line) + '\r\n' for line in lines)


async def export_json(pool, owner_id: int, contact_ids: list = None) -> str:
    rows = await _rows(pool, owner_id, contact_ids)
    return await asyncio.to_thread(_json_text, rows)


def _json_text(rows) -> str:
    result = []
    for r in rows:
        d = dict(r)
        for k in ('phones', 'emails', 'websites', 'addresses', 'custom_fields', 'digital_footprint'):
            if isinstance(d.get(k), str):
                try:
                    d[k] = json.loads(d[k])
                except (json.JSONDecodeError, TypeError):
                    pass
        result.append(d)

    # `default=str` вместо перечисления колонок по именам.
    #
    # ЧТО БЫЛО: пять колонок с временем приводились к строке вручную, а
    # `SELECT *` отдаёт ещё и `id` типа UUID — его в этом списке не было, и
    # `json.dumps` падал «Object of type UUID is not JSON serializable». То
    # есть выгрузка контактов в JSON не работала НИ РАЗУ у владельца, у
    # которого есть контакты: на пустом справочнике возвращался «[]», а на
    # непустом — «внутренняя ошибка сервера».
    #
    # Перечисление по именам и не могло держаться: в таблице 60+ колонок,
    # добавят ещё одну с датой или uuid — выгрузка снова упадёт. Общий
    # сериализатор закрывает класс (и ровно так уже устроен `_json_resp`).
    return json.dumps(result, ensure_ascii=False, indent=2, default=str)


# export_csv_streaming удалён: его не звал никто, а поля он собирал своим
# кодом — то есть выгрузка «как в CSV, только потоком» могла отличаться от
# самого CSV. Если памяти на больших хабах станет мало, стримить надо ОДНУ
# выгрузку (в обработчике), а не держать вторую.


def _contact_to_csv_row(record) -> list:
    d = dict(record)
    phones = _text_values(d.get('phones'))
    emails = _text_values(d.get('emails'))
    websites = _text_values(d.get('websites'))
    tags = d.get('tags', [])
    if isinstance(tags, str):
        tags = [t.strip() for t in tags.strip('{}').split(',') if t.strip()]

    return [
        d.get('id', ''), d.get('telegram_user_id', ''), d.get('username', ''),
        d.get('first_name', ''), d.get('last_name', ''), d.get('display_name', ''),
        '; '.join(phones) if phones else '',
        '; '.join(emails) if emails else '',
        d.get('company', ''), d.get('position', ''),
        '; '.join(websites) if websites else '',
        d.get('birthday', ''), d.get('notes', ''),
        ', '.join(tags) if tags else '',
        d.get('color_label', ''),
        'Yes' if d.get('is_favorite') else 'No',
        'Yes' if d.get('is_premium') else 'No',
        d.get('importance_level', ''), d.get('user_rating', ''),
        d.get('discovered_at', ''), d.get('last_synced_at', ''),
        d.get('created_at', ''),
        _stage_label(d.get('crm_stage')),
        d.get('crm_deal_value') if d.get('crm_stage') else '',
        d.get('crm_currency') or '' if d.get('crm_stage') else '',
        d.get('crm_next_reminder_at') or '',
    ]


def _stage_label(stage) -> str:
    if not stage:
        return ''
    from services.contacts_hub.crm_engine import STAGE_LABELS
    return STAGE_LABELS.get(str(stage), str(stage))


# get_export_stats удалён: ни одна ручка и ни один экран его не звали, а числа
# о контактах владелец видит в статистике хаба (/uch/stats).

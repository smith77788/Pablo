"""Build a human-reviewed report for one public Telegram message. No I/O."""
from __future__ import annotations

import re

from services.abuse_report import CATEGORIES
from services.report_channels import email_recipient

_POST = re.compile(
    r'(?:https://)?t\.me/(?P<name>[A-Za-z][A-Za-z0-9_]{3,31})/'
    r'(?:(?P<thread>[1-9][0-9]{0,9})/)?(?P<post>[1-9][0-9]{0,9})/?',
    re.IGNORECASE | re.ASCII,
)
_RESERVED = {'addemoji', 'addlist', 'addstickers', 'addtheme', 'boost',
             'confirmphone', 'contact', 'giftcode', 'invoice', 'joinchat',
             'proxy', 'setlanguage', 'share', 'socks'}
_MAX_MESSAGE_ID = 2**31 - 1


def public_post_link(raw: str) -> str:
    """Allow only unambiguous paths to one message, not invites or arbitrary URLs."""
    match = _POST.fullmatch(raw.strip())
    if not match or match['name'].lower() in _RESERVED or any(
        int(part) > _MAX_MESSAGE_ID for part in (match['thread'], match['post']) if part
    ):
        raise ValueError('Нужна одна прямая ссылка на публичное сообщение: t.me/имя/123. '
                         'Уберите параметры после «?»; ссылку на комментарий из канала '
                         'замените прямой ссылкой на сообщение в обсуждении.')
    path = '/'.join(part for part in (match['name'].lower(), match['thread'], match['post']) if part)
    return f'https://t.me/{path}'


def preview(category: str, raw_link: str, raw_context: str) -> str:
    post = public_post_link(raw_link)
    if category not in CATEGORIES:
        raise ValueError('Выберите категорию заново.')
    context = ' '.join(raw_context.split())
    if not 20 <= len(context) <= 1500:
        raise ValueError('Опишите наблюдаемые факты: от 20 до 1500 символов.')
    if re.search(r'https?://|tg://|t\.me/|data:|;base64|base64,', context, re.I):
        raise ValueError('В описании нужны только факты, без дополнительных ссылок или файлов.')
    recipient = email_recipient(category)
    note = ('\nДля авторских прав: подавайте только как правообладатель или его представитель.'
            if category == 'copyright' else '')
    return (
        f'Черновик. Не отправлен.\nАдрес для ручной подачи: {recipient}{note}\n\n'
        f'Тема: {CATEGORIES[category]["subject"]}\n\n'
        f'Прошу проверить публичное сообщение: {post}\nПричина: {context}\n\n'
        'Перед отправкой проверьте, что ссылка открывает именно нужное сообщение, '
        'а описание соответствует фактам. Infragram не открывал публикацию и не отправлял жалобу.'
    )

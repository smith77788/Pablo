import { api, db } from 'sdk';
import { config } from '../lib/config.js';
import { matchRule, renderReply } from '../lib/reply.js';

export default async function (message, ctx) {
  // Экспорт ограничен личными текстовыми сообщениями.
  if (message?.chat?.type !== 'private' || typeof message.text !== 'string') return;
  const rule = config.rules.find(candidate => matchRule(candidate, message.text));
  if (!rule) return;
  const payload = renderReply(rule, message.from || {}, config.bot);
  const updateId = ctx?.update?.update_id;
  if (!Number.isSafeInteger(updateId)) {
    throw new Error('Нет update_id: передайте сырой Update через контекст вызова.');
  }
  // Атомарная дверь от повторных/параллельных обновлений. Политика at-most-once:
  // при неопределённом исходе отправки повтор не дублирует ответ (см. README).
  const claim = await db.run(
    'INSERT OR IGNORE INTO infragram_deliveries (event_key, created_at) VALUES (:key, :at)',
    { ':key': String(updateId), ':at': Math.floor(Date.now() / 1000) }
  );
  if (claim.rowsAffected !== 1) return;
  await api.sendMessage({ chat_id: message.chat.id, ...payload });
}

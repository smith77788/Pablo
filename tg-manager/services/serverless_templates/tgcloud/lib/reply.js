export function matchRule(rule, text) {
  if (!text) return false;
  const low = text.trim().toLowerCase();
  if (rule.trigger_type === 'start') return low.startsWith('/start');
  if (rule.trigger_type === 'any') return true;
  if (rule.trigger_type !== 'keyword') return false;
  const keywords = (rule.keyword || '').toLowerCase().split(',').map(s => s.trim()).filter(Boolean);
  const mode = rule.match_mode || 'contains';
  return keywords.some(word => mode === 'exact' ? low === word : mode === 'starts' ? low.startsWith(word) : low.includes(word));
}

function escapeHtml(value) {
  return String(value || '').replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;');
}

export function renderReply(rule, user, bot) {
  const first = user.first_name || '', last = user.last_name || '';
  const values = {
    FIRST_NAME: first, LAST_NAME: last, FULL_NAME: `${first} ${last}`.trim(),
    USERNAME: user.username ? '@' + user.username : first,
    BOT_NAME: bot.username || bot.first_name || '',
  };
  const text = rule.response_text.replace(/\{\{(.*?)\}\}/g, (original, key) =>
    Object.hasOwn(values, key) ? escapeHtml(values[key]) : original);
  if (text.length > 4096) throw new Error('Ответ после подстановки переменных превышает 4096 символов.');
  const result = { text, parse_mode: 'HTML' };
  const buttons = typeof rule.buttons === 'string' ? JSON.parse(rule.buttons) : rule.buttons;
  if (buttons?.length) {
    result.reply_markup = { inline_keyboard: buttons.map(button => [{ text: button.text, url: button.url }]) };
  }
  return result;
}

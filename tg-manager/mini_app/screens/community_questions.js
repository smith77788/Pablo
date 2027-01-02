// Конструктор сообществ → «Коллективный разум»: вопросы без ответа в базе и
// люди, пришедшие по пересланным вопросам (services/community_relay.py).
function cbLiveAgentCard(s) {
  return _cbCard('<div style="font-weight:600">🤖 Живой агент в чате</div>' +
    _cbHint('Отвечает участникам в группе на вопросы по базе знаний — без команд. Если в базе ответа нет, молчит. Отвечает не чаще раза в ~25 секунд на чат, со ссылками на источники.') +
    `<label class="chk-row" style="display:block"><input type="checkbox" id="cba-live" ${s.live_answers ? 'checked' : ''}> включить живого агента</label>` +
    `Когда отвечать<select id="cba-livemode" class="inp">${[['mentions', 'только когда обратились к боту (@упоминание или реплай)'], ['questions', 'на любой вопрос в чате']].map(([v, l]) => `<option value="${v}"${s.live_mode === v ? ' selected' : ''}>${esc(l)}</option>`).join('')}</select>` +
    `<label class="chk-row" style="display:block"><input type="checkbox" id="cba-relay" ${s.live_relay ? 'checked' : ''}> если ответа нет, звать знающих участников</label>` +
    _cbHint('Бот упоминает до двух участников, чей профиль подходит к вопросу. Зовёт только тех, кто указал в /me «Знакомства: да», и не чаще трёх раз в сутки. Помогший ответ проверяет куратор знаний и сам добавляет в базу.') +
    `<label class="chk-row" style="display:block"><input type="checkbox" id="cba-share" ${s.relay_share ? 'checked' : ''}> вопрос-приглашение: можно позвать знающего со стороны</label>` +
    _cbHint('Под вопросом появится кнопка «Позвать знающего». Тот, кому переслали вопрос, увидит его в личке с ботом и сможет вступить в чат. Наружу видны текст вопроса и принятый ответ, без имён. Включайте, если вступить может любой.') +
    _cbHint('Агент отвечает только по базе знаний. Чтобы ему было что отвечать, наполните её во вкладке «Знания» (импорт архива) и «Контент-студия».') +
    _cbBtn('💾 Сохранить настройки', 'cbAiSettingsSave()'));
}
async function cbLoadQuestions() {
  const cid = Number(CB.com.id), el = document.getElementById('cb-questions');
  let d;
  try { d = await api(_cbPath('/questions')); }
  catch (e) { if (el) el.innerHTML = _cbErr(e); return; }
  if (!el || Number(CB.com?.id) !== cid || !el.isConnected) return;
  el.innerHTML = '<div class="sec">Вопросы без ответа</div><div style="padding:0 16px">' + UI.stats([
    {ico: '❓', label: 'Ждут ответа', value: d.open},
    {ico: '✅', label: 'Решили участники', value: d.answered},
    {ico: '📨', label: 'Открыли вопрос по ссылке', value: d.guests, sub: `вступили: ${d.joined}`},
  ]) + '</div>' + (d.open > d.items.length ? _cbHint(`Показаны новые: ${d.items.length} из ${d.open}`) : '') + (d.items.length ? d.items.map(q => _cbCard(
    `<div style="font-weight:600">${esc(q.question)}</div>` +
    _cbHint(`${q.asker || 'участник'} · ${_cbDate(q.created_at)}${q.called ? ' · позвали участников: ' + Number(q.called) : ''}`) +
    q.answers.map(a => `<div style="margin:8px 0;white-space:pre-wrap">${esc(a.author || 'участник')}: ${esc(a.text)}</div>` +
      UI.button('✅ В базу знаний', 'cbQuestionResolve', q.id, a.id)).join('') +
    `<textarea class="inp" id="cbq-${Number(q.id)}" rows="2" aria-label="Ваш ответ" placeholder="Ваш ответ для базы знаний"></textarea>` +
    UI.button('💾 Сохранить ответ', 'cbQuestionResolve', q.id, 0) + ' ' + UI.button('Убрать', 'cbQuestionResolve', q.id, -1) +
    `<a href="${esc(q.link)}" target="_blank" rel="noopener" style="display:block;padding:12px 0 0;color:var(--accent)">Открыть в чате</a>`)).join('')
    : _cbCard(_cbHint('Здесь появятся вопросы участников, на которые в базе знаний нет ответа. Включается в «Автоматизация» → «Живой агент в чате».')));
}
async function cbQuestionResolve(qid, aid) {
  const text = aid ? '' : _cbVal('cbq-' + Number(qid)).trim();
  if (!aid && !text) { toast('Напишите ответ'); return; }
  try {
    await api(_cbPath(`/questions/${Number(qid)}/resolve`), {method: 'POST', body: JSON.stringify(aid > 0 ? {answer_id: aid} : {text})});
    toast(aid < 0 ? 'Вопрос убран' : '✅ Ответ в базе знаний');
  } catch (e) { toast('⚠️ ' + errRu(e)); }
  cbLoadQuestions();
}

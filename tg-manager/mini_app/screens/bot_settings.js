// Поле меняется только после действия владельца: неизвестное не значит «выкл».
const BOT_SETTINGS = {id:0, sequence:0, fields:[], changed:{}, invite:'', saving:new Set()};
async function openBotSettings(id, applied=false) {
  id=String(id);
  const state=BOT_SETTINGS;
  if (!applied && state.saving.has(id)) return;
  if (!applied && state.id===id && Object.keys(state.changed).length &&
      document.getElementById('mo-bot-settings').classList.contains('show')) {
    const rev=state.sequence;
    state.saving.add(id);
    try {
      if (!await askConfirm('Обновить настройки и сбросить несохранённые изменения?') || rev!==state.sequence) return;
    } finally { state.saving.delete(id); }
  }
  const sequence=++state.sequence;
  state.id=id; state.fields=[]; state.changed={}; state.invite='';
  document.getElementById('botSettingsSave').disabled=true;
  document.getElementById('botSettingsStatus').textContent='';
  document.getElementById('botSettingsFields').innerHTML='<div class="spin-wrap"><div class="spin"></div></div>';
  document.getElementById('botSettingsIdentity').textContent='Загрузка настроек…';
  document.getElementById('botSettingsInviteBlock').style.display='none';
  showModal('mo-bot-settings');
  try {
    const data=await api('/api/miniapp/bot/'+encodeURIComponent(id)+'/settings');
    if(sequence!==state.sequence) return;
    state.fields=data.fields||[];
    document.getElementById('botSettingsIdentity').textContent=[data.bot?.first_name,...[...new Set([data.bot?.username,...(data.bot?.active_usernames||[])].filter(Boolean))].map(x=>'@'+x)].filter(Boolean).join(' · ')||'Бот';
    if(/^https:\/\/t\.me\/botinvite\/[A-Za-z0-9_]+$/.test(data.invite_link||'')) {
      state.invite=data.invite_link;
      const link=document.getElementById('botSettingsInvite'); link.href=state.invite; document.getElementById('botSettingsInviteBlock').style.display='block';
    }
    document.getElementById('botSettingsFields').innerHTML='<fieldset id="botSettingsEditor" style="border:0;padding:0;margin:0;min-width:0">'+
      state.fields.map((field,index)=>botSettingsField(field,index,(data.settings||{})[field.key])).join('')+'</fieldset>';
  } catch(error) {
    if(sequence!==state.sequence) return;
    document.getElementById('botSettingsFields').textContent='';
    document.getElementById('botSettingsIdentity').textContent='Настройки Telegram';
    document.getElementById('botSettingsStatus').textContent=(applied?'Настройки применены, но перечитать их не удалось. ':'')+errRu(error,'Не удалось загрузить настройки. Повторите проверку.');
  }
}
function botSettingsField(field,index,value) {
  const known=value!==null&&value!==undefined;
  const id='botSetting_'+index;
  const change='botSettingsChange('+index+',this.value)';
  let input;
  if(field.type==='boolean'||field.type==='bool') {
    input=`<select id="${esc(id)}" class="inp" onchange="${esc(change)}"><option value="">Не менять${known?'':' · значение неизвестно'}</option><option value="true">Включить</option><option value="false">Выключить</option></select>`;
  } else if(Array.isArray(field.choices)) {
    const labels={default:'Обычный',auto:'Автоматически',inline:'Без сообщения',0:'Не получать',1:'Все',10:'Каждое десятое',100:'Каждое сотое',1000:'Каждое тысячное'};
    input=`<select id="${esc(id)}" class="inp" onchange="${esc(change)}"><option value="">Не менять</option>${field.choices.map(x=>`<option value="${esc(x)}">${esc(labels[x]??x)}</option>`).join('')}</select>`;
  } else {
    input=`<input id="${esc(id)}" class="inp" maxlength="1024" value="${esc(known?value:'')}" oninput="${esc(change)}" placeholder="${esc(known?'':'Telegram не сообщил значение')}">`;
  }
  const current=known?botSettingsValue(field,value):'неизвестно';
  return `<div class="field"><label class="field-label" for="${esc(id)}">${esc(field.label||field.key)}</label><div class="field-note">Сейчас: ${esc(current)}</div>${input}</div>`;
}
function botSettingsValue(field,value) {
  if(typeof value==='boolean') return value?'включено':'выключено';
  if(field.key==='callback_query_mode') return {default:'обычный',auto:'автоматический',inline:'без сообщения'}[value]||String(value);
  return String(value)||'по умолчанию';
}
function botSettingsChange(index,value) {
  const field=BOT_SETTINGS.fields[index];
  if (!field || BOT_SETTINGS.saving.has(BOT_SETTINGS.id)) return;
  if(value===''&&(field.type==='boolean'||field.type==='bool'||Array.isArray(field.choices))) delete BOT_SETTINGS.changed[field.key];
  else BOT_SETTINGS.changed[field.key]=(field.type==='boolean'||field.type==='bool')?value==='true':(field.type==='integer'||field.type==='int')?Number(value):value;
  const count=Object.keys(BOT_SETTINGS.changed).length;
  document.getElementById('botSettingsSave').disabled=!count;
  document.getElementById('botSettingsStatus').textContent=count ? 'Изменено полей: '+count : '';
}
async function saveBotSettings() {
  const state=BOT_SETTINGS, id=state.id, sequence=state.sequence, patch={...state.changed};
  if (state.saving.has(id) || !Object.keys(patch).length) return;
  const modal=document.getElementById('mo-bot-settings');
  const button=document.getElementById('botSettingsSave');
  const editor=document.getElementById('botSettingsEditor');
  const status=document.getElementById('botSettingsStatus');
  const current=()=>sequence===state.sequence && modal.classList.contains('show');
  state.saving.add(id);
  button.disabled=true;
  editor.disabled=true;
  let saved=false;
  try {
    const lines=state.fields.filter(x=>Object.hasOwn(patch,x.key)).map(x=>(x.label||x.key)+': '+botSettingsValue(x,patch[x.key]));
    // Telegram нативно принимает не больше 256 символов в подтверждении.
    const question='Изменить настройки бота?\n\n'+lines.join('\n');
    if (!await askConfirm(question.length>256 ? question.slice(0,253)+'…' : question) || !current()) return;
    status.textContent='Сохраняем настройки…';
    await api('/api/miniapp/bot/'+encodeURIComponent(id)+'/settings',{method:'POST',body:JSON.stringify({settings:patch})});
    saved=true;
    if (current()) {
      toast('Настройки применены');
      await openBotSettings(id,true);
    }
  } catch(error) {
    if (current()) status.textContent=errRu(error,'Не удалось подтвердить сохранение');
  } finally {
    state.saving.delete(id);
    if (!saved && current()) {
      editor.disabled=false;
      button.disabled=false;
      button.focus();
    }
  }
}
function copyBotInvite() { if(BOT_SETTINGS.invite) copyText(BOT_SETTINGS.invite); }

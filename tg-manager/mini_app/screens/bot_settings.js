// Поле меняется только после действия владельца: неизвестное не значит «выкл».
const BOT_SETTINGS = {id:0, sequence:0, fields:[], changed:{}, invite:'', saving:new Set(), scope:null, unconfirmed:false};
const botSettingsEl = id => document.getElementById(id);
function clearBotSettings() {
  const state=BOT_SETTINGS;
  if(!state.id) return;
  ++state.sequence;
  state.id=0; state.fields=[]; state.changed={}; state.invite=''; state.scope=null; state.unconfirmed=false;
  botSettingsEl('botSettingsSave').disabled=true;
  botSettingsEl('botSettingsIdentity').textContent='';
  botSettingsEl('botSettingsFields').innerHTML='';
  botSettingsEl('botSettingsStatus').textContent='';
  botSettingsEl('botSettingsInviteBlock').style.display='none';
  botSettingsEl('botSettingsInvite').removeAttribute('href');
}
function botSettingsScopeChanged(scope) {
  if(BOT_SETTINGS.scope && BOT_SETTINGS.scope!==scope) {
    closeModal('mo-bot-settings');
    BOT_SETTINGS.saving=new Set();
  }
}
function botSettingsCurrent(sequence,scope) {
  return !!scope && scope===_editorAuth() && BOT_SETTINGS.sequence===sequence &&
    botSettingsEl('mo-bot-settings').classList.contains('show');
}
function refreshBotSettings() {
  const {id,sequence,scope}=BOT_SETTINGS;
  if(botSettingsCurrent(sequence,scope)) return openBotSettings(id);
}
function openBotCardSettings(id) {
  if(String(CUR_BOT?.id)!==String(id) || CUR_BOT.scope!==_editorAuth() ||
      !botSettingsEl('s-botdetail').classList.contains('show')) return;
  return openBotSettings(id);
}
function syncBotSettingsScope() {
  if(BOT_SETTINGS.scope) _editorAuth();
}
window.addEventListener('focus',syncBotSettingsScope);
window.addEventListener('pageshow',syncBotSettingsScope);
window.addEventListener('storage',syncBotSettingsScope);
document.addEventListener('visibilitychange',syncBotSettingsScope);
async function openBotSettings(id, applied=false) {
  id=String(id);
  const state=BOT_SETTINGS, scope=_editorAuth(), saving=state.saving;
  if (!scope.token || !applied && saving.has(id)) return;
  if (!applied && state.id===id && Object.keys(state.changed).length &&
      document.getElementById('mo-bot-settings').classList.contains('show')) {
    const rev=state.sequence;
    saving.add(id);
    try {
      if (!await askConfirm('Обновить настройки и сбросить несохранённые изменения?') || !botSettingsCurrent(rev,scope)) return;
    } finally { saving.delete(id); }
  }
  const sequence=++state.sequence;
  state.id=id; state.fields=[]; state.changed={}; state.invite=''; state.scope=scope; state.unconfirmed=false;
  const current=()=>botSettingsCurrent(sequence,scope);
  botSettingsEl('botSettingsInvite').removeAttribute('href');
  document.getElementById('botSettingsSave').disabled=true;
  document.getElementById('botSettingsStatus').textContent='';
  document.getElementById('botSettingsFields').innerHTML='<div class="spin-wrap"><div class="spin"></div></div>';
  document.getElementById('botSettingsIdentity').textContent='Загрузка настроек…';
  document.getElementById('botSettingsInviteBlock').style.display='none';
  showModal('mo-bot-settings');
  try {
    const data=await api('/api/miniapp/bot/'+encodeURIComponent(id)+'/settings',{editorScope:scope,editorActive:current});
    if(!current()) return;
    state.fields=data.fields||[];
    document.getElementById('botSettingsIdentity').textContent=[data.bot?.first_name,...[...new Set([data.bot?.username,...(data.bot?.active_usernames||[])].filter(Boolean))].map(x=>'@'+x)].filter(Boolean).join(' · ')||'Бот';
    if(/^https:\/\/t\.me\/botinvite\/[A-Za-z0-9_]+$/.test(data.invite_link||'')) {
      state.invite=data.invite_link;
      const link=document.getElementById('botSettingsInvite'); link.href=state.invite; document.getElementById('botSettingsInviteBlock').style.display='block';
    }
    document.getElementById('botSettingsFields').innerHTML='<fieldset id="botSettingsEditor" style="border:0;padding:0;margin:0;min-width:0">'+
      state.fields.map((field,index)=>botSettingsField(field,index,(data.settings||{})[field.key])).join('')+'</fieldset>';
  } catch(error) {
    if(!current()) return;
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
  // Предупреждение пишет сервер (services/bot_settings.py): например, 15% с покупок за Stars при темах в личке.
  const warning=typeof field.enable_warning==='string'&&field.enable_warning?`<div class="field-note">⚠️ ${esc(field.enable_warning)}</div>`:'';
  return `<div class="field"><label class="field-label" for="${esc(id)}">${esc(field.label||field.key)}</label><div class="field-note">Сейчас: ${esc(current)}</div>${warning}${input}</div>`;
}
function botSettingsValue(field,value) {
  if(typeof value==='boolean') return value?'включено':'выключено';
  if(field.key==='callback_query_mode') return {default:'обычный',auto:'автоматический',inline:'без сообщения'}[value]||String(value);
  return String(value)||'по умолчанию';
}
function botSettingsChange(index,value) {
  const field=BOT_SETTINGS.fields[index];
  if (!field || !botSettingsCurrent(BOT_SETTINGS.sequence,BOT_SETTINGS.scope) || BOT_SETTINGS.saving.has(BOT_SETTINGS.id)) return;
  if(value===''&&(field.type==='boolean'||field.type==='bool'||Array.isArray(field.choices))) delete BOT_SETTINGS.changed[field.key];
  else BOT_SETTINGS.changed[field.key]=(field.type==='boolean'||field.type==='bool')?value==='true':(field.type==='integer'||field.type==='int')?Number(value):value;
  const count=Object.keys(BOT_SETTINGS.changed).length;
  document.getElementById('botSettingsSave').disabled=!count || BOT_SETTINGS.unconfirmed;
  if (BOT_SETTINGS.unconfirmed) return;
  document.getElementById('botSettingsStatus').textContent=count ? 'Изменено полей: '+count : '';
}
async function saveBotSettings() {
  const state=BOT_SETTINGS, {id,sequence,scope,saving}=state, patch={...state.changed};
  const current=()=>botSettingsCurrent(sequence,scope);
  if (!current() || state.unconfirmed || saving.has(id) || !Object.keys(patch).length) return;
  const button=document.getElementById('botSettingsSave');
  const editor=document.getElementById('botSettingsEditor');
  const status=document.getElementById('botSettingsStatus');
  saving.add(id);
  button.disabled=true;
  editor.disabled=true;
  let saved=false;
  try {
    const lines=state.fields.filter(x=>Object.hasOwn(patch,x.key)).map(x=>(x.label||x.key)+': '+botSettingsValue(x,patch[x.key]));
    // Предупреждение о включаемой настройке идёт первым: длинный список полей обрезается с конца.
    const warnings=state.fields.filter(x=>patch[x.key]===true&&typeof x.enable_warning==='string'&&x.enable_warning).map(x=>'⚠️ '+x.enable_warning);
    // Telegram нативно принимает не больше 256 символов в подтверждении.
    const question=(warnings.length?warnings.join('\n')+'\n\n':'')+'Изменить настройки бота?\n\n'+lines.join('\n');
    if (!await askConfirm(question.length>256 ? question.slice(0,253)+'…' : question) || !current()) return;
    status.textContent='Сохраняем настройки…';
    const receipt=await api('/api/miniapp/bot/'+encodeURIComponent(id)+'/settings',{method:'POST',body:JSON.stringify({settings:patch}),editorScope:scope,editorActive:current});
    if (!current()) return;
    const applied=receipt?.applied, keys=Object.keys(patch);
    if (receipt?.ok!==true || !applied || Array.isArray(applied) || typeof applied!=='object' ||
        Object.keys(applied).length!==keys.length || !keys.every(k=>Object.hasOwn(applied,k)&&applied[k]===patch[k])) {
      state.unconfirmed=true;
      status.textContent='Telegram не подтвердил настройки. Обновите их перед повтором.';
      return;
    }
    saved=true;
    if (current()) {
      toast('Настройки применены');
      await openBotSettings(id,true);
    }
  } catch(error) {
    if (current()) {
      state.unconfirmed=error?.invalidSuccessBody===true;
      status.textContent=state.unconfirmed?'Telegram не подтвердил настройки. Обновите их перед повтором.':
        errRu(error,'Не удалось подтвердить сохранение');
    }
  } finally {
    saving.delete(id);
    if (!saved && current()) {
      editor.disabled=false;
      button.disabled=state.unconfirmed;
      (state.unconfirmed ? botSettingsEl('botSettingsRefresh') : button)?.focus();
    }
  }
}
function botSettingsInviteCurrent() {
  const {invite,sequence,scope}=BOT_SETTINGS;
  return !!invite && botSettingsCurrent(sequence,scope);
}
function copyBotInvite() { if(botSettingsInviteCurrent()) copyText(BOT_SETTINGS.invite); }

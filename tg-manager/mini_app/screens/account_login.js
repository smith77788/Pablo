// Подключение аккаунта: телефон и QR; файлы пачкой — в screens/accounts_list.js.
//
// Вынесено из инлайн-скрипта mini_app/index.html (он вырос до 29895 строк, из
// них 22452 — один <script>; CLAUDE.md держит это как техдолг и просит
// выносить экраны в mini_app/screens/*.js). Поведение при переносе не
// менялось: тела функций перенесены дословно вместе с комментариями.
//
// Здесь три способа подключить аккаунт и всё, что к ним прилипло:
//   * телефон — старт, код, двухфакторный пароль, повтор кода и
//     авто-подтягивание кода из другого аккаунта;
//   * QR — старт, опрос состояния, двухфакторный пароль, остановка опроса;
//   * файлы (.session, .json, ZIP, tdata) — пачкой, в screens/accounts_list.js.
//
// Файл подключается <script src> в конце index.html, то есть ПОСЛЕ
// инлайн-скрипта. Это важно и безопасно: внутри только объявления функций
// (они поднимаются), а общие помощники инлайн-скрипта — api, toast, esc,
// errRu, showModal — вызываются в момент клика, когда оба скрипта уже
// отработали.

// Единственный QR-процесс на владельца. Закрытие/смена вкладки аннулирует
// право старого запроса менять интерфейс, а не пытается отменить серверную запись.
let _accQrGeneration=0, _accQrInFlight=null, _accQrNeeds2fa=false;

function _accClearQrTimer(){
  if(_accQrTimer!==null){ clearTimeout(_accQrTimer); _accQrTimer=null; }
}

function accStopQrPoll(){
  ++_accQrGeneration;
  _accQrNeeds2fa=false;
  _accClearQrTimer();
  const pass=document.getElementById('accQr2fa');
  if(pass) pass.value='';
}

async function _accQrRequest(path, body){
  const request=api(path,{method:'POST',body:JSON.stringify(body)});
  _accQrInFlight=request;
  try{ return await request; }
  finally{ if(_accQrInFlight===request) _accQrInFlight=null; }
}

function accSetLoginMethod(m){
  accStopQrPoll(); accPhoneAutoStop(); _accErr('');
  document.getElementById('accImportResult').style.display='none';
  ['string','phone','qr','batch'].forEach(k=>{
    const sec=document.getElementById('accMethod-'+k); if(sec) sec.style.display = (k===m)?'block':'none';
    const tab=document.getElementById('accTab-'+k); if(tab) tab.classList.toggle('btn-p', k===m);
  });
  // сброс шагов
  ['accPhoneStep-code','accPhoneStep-2fa','accQrStep-2fa'].forEach(id=>{const el=document.getElementById(id); if(el) el.style.display='none';});
  const ps=document.getElementById('accPhoneStep-phone'); if(ps) ps.style.display='block';
  // Админ-поле темпа автоповтора показываем только админу и только для входа по номеру.
  const adm=document.getElementById('accPhoneResendAdmin');
  if(adm){
    if(m==='phone' && window.IS_ADMIN){
      adm.style.display='block';
      const inp=document.getElementById('accPhoneRpm');
      try{ const v=localStorage.getItem('acc_resend_rpm'); if(inp&&v) inp.value=v; }catch(_){}
    } else adm.style.display='none';
  }
  const qb=document.getElementById('accQrBox'); if(qb) qb.innerHTML='<button class="btn btn-p" id="accQrStartBtn" onclick="accQrStart()" style="width:100%">🔲 Показать QR-код</button>';
  const qh=document.getElementById('accQrHint'); if(qh) qh.style.display='none';
  _accLoginPhone=''; _accLoginHash=''; _accShowPull(null);
  if(m==='batch' && typeof abOpen==='function') abOpen();
}

async function accPhoneStart(){
  _accErr('');
  const phone=normalizePhone(document.getElementById('accPhoneNum').value);
  if(!phone){ _accErr('Введите номер телефона (7–15 цифр), например +71234567890'); return; }
  document.getElementById('accPhoneNum').value=phone;  // показать приведённый вид
  const b=document.getElementById('accPhoneStartBtn'); b.disabled=true; b.textContent='⏳ Отправляю…';
  try{
    const r=await api('/api/miniapp/account/add/phone/start',{method:'POST',body:JSON.stringify({phone,proxy_id:_accProxy().id})});
    _accLoginPhone=phone; _accLoginHash=r.phone_code_hash;
    accCodeTyped.last='';  // новый код — снова можно подтвердить сам
    document.getElementById('accPhoneStep-code').style.display='block';
    // Код Telegram отдаёт в приложение. Если живая сессия этого номера есть у
    // нас, ждать доставки владельцу не нужно — код читается из служебного чата.
    _accShowPull(r.code_from_account||null);
    toast(r.hint||'Код отправлен');
  }catch(e){ _accErr(errRu(e, 'Не удалось выполнить вход — попробуйте ещё раз')); }
  finally{ b.disabled=false; b.textContent='📨 Отправить код'; }
}

// Код из Telegram часто вставляют с пробелами или дефисами («1 2 3 4 5»:
// так его пересылают, чтобы Telegram не сжёг код в чате). Сервер ждёт цифры.
function accCodeDigits(v){ return String(v||'').replace(/\D/g,''); }

// Пять цифр — полный код Telegram: подтверждаем сразу, без лишнего тапа.
// Один раз на значение: правка того же кода не шлёт его повторно.
function accCodeTyped(el){
  const d=accCodeDigits(el && el.value);
  if(d.length===5 && accCodeTyped.last!==d){ accCodeTyped.last=d; accPhoneCode(); }
}

async function accPhoneCode(){
  _accErr(''); const code=accCodeDigits(document.getElementById('accPhoneCode').value);
  if(!code){ _accErr('Введите код из Telegram'); return; }
  const b=document.getElementById('accPhoneCodeBtn'); b.disabled=true; b.textContent='⏳ Проверяю…';
  try{
    const r=await api('/api/miniapp/account/add/phone/code',{method:'POST',body:JSON.stringify({phone:_accLoginPhone,code,phone_code_hash:_accLoginHash,proxy_id:_accProxy().id})});
    accPhoneAutoStop();  // код принят — автоповтор больше не нужен
    if(r.needs_2fa){ document.getElementById('accPhoneStep-2fa').style.display='block'; toast('❗ Требуется пароль 2FA'); }
    else _accDone(r);
  }catch(e){ _accErr(errRu(e, 'Не удалось выполнить вход — попробуйте ещё раз')); }
  finally{ b.disabled=false; b.textContent='✅ Подтвердить код'; }
}

async function accPhone2fa(){
  _accErr(''); const password=document.getElementById('accPhone2fa').value||'';
  if(!password){ _accErr('Введите пароль 2FA'); return; }
  const b=document.getElementById('accPhone2faBtn'); b.disabled=true; b.textContent='⏳ Проверяю…';
  try{
    const r=await api('/api/miniapp/account/add/phone/2fa',{method:'POST',body:JSON.stringify({phone:_accLoginPhone,password,proxy_id:_accProxy().id})});
    _accDone(r);
  }catch(e){ _accErr(errRu(e, 'Не удалось выполнить вход — попробуйте ещё раз')); }
  finally{ b.disabled=false; b.textContent='🔓 Подтвердить 2FA'; }
}

// Один повтор. Возвращает {flood}|{error}|{ok,timeout} — автоповтор по этому
// решает, крутиться дальше или остановиться.
async function accPhoneResend(){
  _accErr('');
  if(!_accLoginPhone||!_accLoginHash){ _accErr('Сессия входа истекла — отправьте код заново'); return {error:true}; }
  const b=document.getElementById('accPhoneResendBtn'); const prev=b?b.textContent:'';
  if(b){ b.disabled=true; b.textContent='⏳ Запрашиваю…'; }
  try{
    // proxy_id тут не нужен и не присылается: повторный запрос кода идёт тем
    // же самым клиентом Telethon, что просил код в первый раз (он лежит в
    // account_manager._pending по номеру), а значит и тем же прокси. Присылать
    // ключ, который сервер не читает, — повод однажды решить, что прокси
    // учтён, хотя учитывает его совсем другое место.
    const r=await api('/api/miniapp/account/add/phone/resend',{method:'POST',body:JSON.stringify({phone:_accLoginPhone,phone_code_hash:_accLoginHash})});
    if(r&&r.ok===false&&r.flood){
      _accResendNote(r.hint||'Telegram попросил паузу — подождите и попробуйте снова.');
      toast('⏳ '+(r.hint||'Поймали флуд — подождите'));
      return {flood:true, retry_after:(r.retry_after||0)};
    }
    if(r&&r.phone_code_hash) _accLoginHash=r.phone_code_hash;  // хэш после ResendCode меняется
    accCodeTyped.last='';
    _accResendNote((r&&r.hint)?r.hint:'Код запрошен повторно. Введите его, как получите.');
    toast((r&&r.hint)?r.hint:'Код запрошен повторно');
    return {ok:true, timeout:((r&&r.timeout)||0)};
  }catch(e){
    _accErr(errRu(e, 'Не удалось выполнить вход — попробуйте ещё раз'));
    return {error:true};
  }finally{ if(b){ b.disabled=false; b.textContent=prev||'🔁 Запросить ещё раз'; } }
}

// Кнопка «Взять код из моей сессии»: видна только когда её есть откуда взять.
// Кнопка, которая всегда отвечает «неоткуда», — тот же тупик, только с тапом.
function _accShowPull(accId){
  _accCodeAccId = accId || null;
  const b=document.getElementById('accPhonePullBtn');
  const n=document.getElementById('accPhonePullNote');
  const vis = _accCodeAccId ? 'block' : 'none';
  if(b) b.style.display=vis;
  if(n) n.style.display=vis;
}

async function accPhonePullCode(){
  if(!_accCodeAccId){ return; }
  _accErr('');
  const b=document.getElementById('accPhonePullBtn'); const prev=b?b.textContent:'';
  if(b){ b.disabled=true; b.textContent='⏳ Читаю служебный чат…'; }
  try{
    const r=await api('/api/miniapp/account/'+_accCodeAccId+'/login_code',{method:'POST'});
    const code=(r&&r.code)||'';
    if(!code){ _accErr('Код в служебном чате не нашёлся — подождите и попробуйте ещё раз'); return; }
    const inp=document.getElementById('accPhoneCode');
    if(inp) inp.value=code;
    _accResendNote('Код взят из служебного чата этого аккаунта. Нажмите «Подтвердить код».');
    toast('📩 Код получен и подставлен в поле');
  }catch(e){ _accErr(errRu(e, 'Не удалось выполнить вход — попробуйте ещё раз')); }
  finally{ if(b){ b.disabled=false; b.textContent=prev||'📩 Взять код из моей сессии'; } }
}

function accPhoneAutoStop(){
  _accAutoRunning=false;
  if(_accAutoTimer){ clearTimeout(_accAutoTimer); _accAutoTimer=null; }
  const b=document.getElementById('accPhoneAutoBtn');
  if(b){ b.textContent='♾️ Повторять, пока не придёт'; b.classList.remove('btn-p'); b.classList.add('btn-s'); b.disabled=false; }
}

async function accPhoneAutoToggle(){
  if(_accAutoRunning){ accPhoneAutoStop(); toast('⏹ Автоповтор остановлен'); return; }
  if(!_accLoginPhone||!_accLoginHash){ _accErr('Сессия входа истекла — отправьте код заново'); return; }
  _accAutoRunning=true;
  const b=document.getElementById('accPhoneAutoBtn');
  if(b){ b.textContent='⏹ Остановить автоповтор'; b.classList.remove('btn-s'); b.classList.add('btn-p'); }
  const tick=async()=>{
    if(!_accAutoRunning) return;
    const t0=Date.now();
    const res=await accPhoneResend();
    if(!_accAutoRunning) return;                 // остановили во время запроса
    if(!res||res.flood||res.error){ accPhoneAutoStop(); return; }  // флуд/ошибка — стоп
    // Темп: админ-настройка «запросов в минуту» (если задана) или рекомендация
    // Telegram, но не реже раза в 15 с. Из паузы ВЫЧИТАЕМ время самого запроса —
    // так фактический темп держит заданное значение запросов/мин независимо от
    // того, сколько отвечал сервер (а не «интервал + время запроса»).
    const target=_accResendDelayMs(res.timeout);
    const wait=Math.max(target-(Date.now()-t0),0);
    const rpmShown=_accResendRpm()||(target>0?Math.round(60000/target):0);
    _accResendNote('Автоповтор включён. Темп ~'+rpmShown+' запросов/мин (ограничит только FloodWait). Введите код, как только он придёт.');
    _accAutoTimer=setTimeout(tick, wait);
  };
  tick();
}

// Вход по QR ────────────────────────────────────────────
function _accQrError(gen, error){
  if(gen!==_accQrGeneration) return;
  accStopQrPoll();
  document.getElementById('accQrHint').style.display='none';
  document.getElementById('accQrStep-2fa').style.display='none';
  document.getElementById('accQrBox').innerHTML=
    '<button class="btn btn-p" onclick="accQrStart()" style="width:100%">↺ Получить новый QR</button>';
  _accErr(errRu(error, 'Не удалось выполнить вход — попробуйте ещё раз'));
}

function _accScheduleQrPoll(gen){
  if(gen!==_accQrGeneration) return;
  _accClearQrTimer();
  _accQrTimer=setTimeout(()=>{
    _accQrTimer=null;
    if(gen===_accQrGeneration) accQrPoll(gen);
  },3000);
}

async function accQrStart(){
  accStopQrPoll();
  const gen=_accQrGeneration;
  _accErr('');
  const box=document.getElementById('accQrBox');
  document.getElementById('accQrHint').style.display='none';
  document.getElementById('accQrStep-2fa').style.display='none';
  box.textContent='⏳ Генерирую QR…';
  try{
    // Старый опрос может ещё обрабатывать состояние на сервере. Не создаём
    // новую QR-сессию параллельно с ним (даже при закрытии и повторном открытии).
    if(_accQrInFlight){
      try{ await _accQrInFlight; }catch(_){ /* результат старого запроса не нужен */ }
    }
    if(gen!==_accQrGeneration) return;
    const r=await _accQrRequest('/api/miniapp/account/add/qr/start',{});
    if(gen!==_accQrGeneration) return;
    const src=r?.qr_png;
    if(typeof src!=='string'||!/^data:image\/png;base64,[A-Za-z0-9+/]+={0,2}$/.test(src))
      throw new Error('Сервер не вернул QR. Получите новый QR-код.');
    const img=document.createElement('img');
    img.src=src; img.alt='QR';
    img.style.cssText='width:200px;height:200px;border-radius:12px;background:#fff;padding:8px';
    box.replaceChildren(img);
    document.getElementById('accQrHint').style.display='block';
    _accScheduleQrPoll(gen);
  }catch(e){ _accQrError(gen,e); }
}

async function accQrPoll(gen){
  if(gen!==_accQrGeneration||_accQrInFlight||_accQrNeeds2fa) return;
  try{
    const r=await _accQrRequest('/api/miniapp/account/add/qr/poll',{proxy_id:_accProxy().id});
    if(gen!==_accQrGeneration) return;
    if(r.status==='done'){ _accDone(r); }
    else if(r.status==='need_2fa'){
      _accQrNeeds2fa=true;
      document.getElementById('accQrHint').style.display='none';
      document.getElementById('accQrBox').textContent='Сканирование подтверждено.';
      document.getElementById('accQrStep-2fa').style.display='block';
      toast('❗ Требуется пароль 2FA');
    }else if(r.status==='pending'){ _accScheduleQrPoll(gen); }
    else throw new Error('Не удалось определить состояние QR. Получите новый QR-код.');
  }catch(e){ _accQrError(gen,e); }
}

async function accQr2fa(){
  if(!_accQrNeeds2fa||_accQrInFlight) return;
  const gen=_accQrGeneration;
  _accErr('');
  const input=document.getElementById('accQr2fa');
  const password=input.value||'';
  if(!password){ _accErr('Введите пароль 2FA'); return; }
  input.value='';
  const b=document.getElementById('accQr2faBtn');
  b.disabled=true; b.textContent='⏳ Проверяю…';
  try{
    const r=await _accQrRequest('/api/miniapp/account/add/qr/2fa',{password,proxy_id:_accProxy().id});
    if(gen===_accQrGeneration) _accDone(r);
  }catch(e){
    if(gen===_accQrGeneration) _accErr(errRu(e, 'Не удалось выполнить вход — попробуйте ещё раз'));
  }finally{ b.disabled=false; b.textContent='🔓 Подтвердить 2FA'; }
}

// ── Код входа для уже подключённого аккаунта ────────────────────────────
// (раньше отдельный screens/account_code.js: тот же вход в аккаунт, а
// отдельный файл стоил отдельного запроса и своего словаря сжатия).
// Коды остаются только в краткоживущем поле; не попадают в URL и уведомления.
function clearAccountLoginCode() {
  const box=document.getElementById('mo-account-code'); if(!box)return;
  box.dataset.request=String((Number(box.dataset.request)||0)+1);
  clearTimeout(box._codeTimer);
  const field=document.getElementById('accountCodeValue'); if(field){field.value='';field.type='password';}
}
async function requestAccountLoginCode(id) {
  if(!Number.isSafeInteger(Number(id))||Number(id)<=0)return;
  let box=document.getElementById('mo-account-code');
  if(!box){
    box=document.createElement('div');box.id='mo-account-code';box.className='mbg';
    box.onclick=e=>{if(e.target===box)closeModal('mo-account-code')};
    box.innerHTML='<div class="modal"><button class="modal-x" onclick="closeModal(\'mo-account-code\')">✕</button><div class="modal-title">Код авторизации Telegram</div><p>Сначала запросите вход на нужном устройстве. Здесь появится свежий код из служебного диалога Telegram.</p><input id="accountCodeValue" class="inp" type="password" readonly autocomplete="off" aria-label="Код входа"><div class="actions"><button class="btn btn-s" onclick="toggleAccountLoginCode()">Показать / скрыть</button><button class="btn btn-s" onclick="copyAccountLoginCode()">Скопировать</button></div><div id="accountCodeStatus" role="status"></div><button class="btn btn-s" onclick="closeModal(\'mo-account-code\');openDevices()">Настроить код Infragram</button></div>';
    document.body.appendChild(box);
  }
  clearAccountLoginCode();
  const sequence=box.dataset.request;
  const status=document.getElementById('accountCodeStatus');status.textContent='Проверка доступа и чтение кода…';
  showModal('mo-account-code');
  try{
    const result=await api('/api/miniapp/account/'+Number(id)+'/login_code',{method:'POST',body:JSON.stringify({request:sequence})});
    if(box.dataset.request!==sequence)return;
    if(!/^\d{5,6}$/.test(String(result.code||'')))throw Error('Свежий код не найден');
    document.getElementById('accountCodeValue').value=String(result.code);
    status.textContent='Код автоматически исчезнет из этого окна через минуту.';
    box._codeTimer=setTimeout(()=>{clearAccountLoginCode();status.textContent='Код очищен. При необходимости запросите его снова.'},60000);
  }catch(error){if(box.dataset.request===sequence)status.textContent=errRu(error,'Не удалось получить код');}
}
function toggleAccountLoginCode(){const field=document.getElementById('accountCodeValue');if(field)field.type=field.type==='password'?'text':'password';}
function copyAccountLoginCode(){const field=document.getElementById('accountCodeValue');if(field?.value)copyToClipboard(field.value,'Код скопирован');}

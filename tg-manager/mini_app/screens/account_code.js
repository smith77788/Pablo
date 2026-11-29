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

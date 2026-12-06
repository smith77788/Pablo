// Редакторские инструменты Instagram: анализ введённых данных, без отправок.
const INSTAGRAM_TOOLS = {mode:'caption', sequence:0, busy:false, rows:[], nextRow:0, report:''};
const IT_MODES = {caption:'Подпись', reel:'Сценарий Reels', reply:'Ответ аудитории', metrics:'Статистика', profiles:'Ссылки по нику'};
function openInstagramTools() {
  push('s-instagram-tools');
  if (!document.getElementById('instagramToolsForm').innerHTML) instagramToolsMode('caption');
}
function instagramToolsMode(mode) {
  if (!Object.hasOwn(IT_MODES,mode)) return;
  const focusTabs=!!document.activeElement?.closest('#instagramToolsTabs');
  const state=INSTAGRAM_TOOLS; state.mode=mode; state.sequence++; state.busy=false; state.report='';
  document.getElementById('instagramToolsTabs').innerHTML=Object.entries(IT_MODES).map(([key,label])=>
    `<button id="it-tab-${esc(key)}" type="button" class="btn btn-s it-tab" role="tab" aria-controls="instagramToolsForm" tabindex="${esc(key===mode?'0':'-1')}" aria-selected="${esc(key===mode?'true':'false')}" onclick="instagramToolsMode('${escJs(key)}')">${esc(label)}</button>`).join('');
  const text='<label for="it-text">Текст</label><textarea id="it-text" class="inp" rows="7" maxlength="20000"></textarea>';
  let form='';
  if (mode==='caption') form=text+'<button type="button" class="btn btn-s" style="min-height:44px;margin-top:6px" onclick="mimvoxFromEditor(\'it-text\')">🎙 Озвучить черновик</button><label for="it-keywords">Ключевые слова через запятую (необязательно)</label><input id="it-keywords" class="inp" maxlength="1000" placeholder="Тема, продукт, город"><p class="it-hint">Проверка длины, тегов и первых строк. Результат остаётся черновиком.</p>';
  if (mode==='reel') form=text+'<div class="it-grid"><label for="it-wpm">Темп речи, слов в минуту<input id="it-wpm" class="inp" type="number" min="30" max="400" value="165"></label><label for="it-target">Целевая длительность, секунд<input id="it-target" class="inp" type="number" min="1" max="3600" value="30"></label></div><p class="it-hint">Оценка хронометража по тексту. Паузы и монтаж меняют реальную длительность.</p>';
  if (mode==='reply') form='<label for="it-text">Сообщение или комментарий аудитории</label><textarea id="it-text" class="inp" rows="6" maxlength="20000"></textarea><label for="it-intent">Задача ответа</label><select id="it-intent" class="inp"><option value="">Определить по тексту</option><option value="question">Вопрос</option><option value="lead">Интерес к покупке</option><option value="support">Поддержка</option><option value="substance">Обсуждение</option><option value="noise">Без содержательного вопроса</option></select><p class="it-hint">Редакторский черновик: перед отправкой проверьте контекст, цену и условия.</p>';
  if (mode==='metrics') form='<p class="it-hint">Введите статистику своих публикаций. Медиана — обычное число просмотров последних сопоставимых публикаций того же аккаунта.</p><div id="it-metric-rows"></div><button type="button" class="btn btn-s" onclick="instagramToolsAddRow()">Добавить публикацию</button>';
  if (mode==='profiles') form='<label for="it-username">Ник бренда без адреса сайта</label><input id="it-username" class="inp" maxlength="64" autocomplete="off" placeholder="brand_name"><p class="it-hint">Получите публичные ссылки для ручной проверки. Совпадение ника не подтверждает существование профиля или общего владельца.</p><button type="button" class="btn btn-s" onclick="instagramToolsFindProfiles()">Перейти к поиску открытых профилей</button>';
  document.getElementById('instagramToolsForm').innerHTML=form;
  if(mode==='reply')document.getElementById('it-text').maxLength=5000;
  document.getElementById('instagramToolsResult').innerHTML='';
  document.getElementById('instagramToolsStatus').textContent='';
  const button=document.getElementById('instagramToolsRun'); button.disabled=false; button.textContent='Проверить';
  document.getElementById('instagramToolsCopy').hidden=true;
  if(mode==='metrics'){state.rows=[];state.nextRow=0;instagramToolsAddRow();}
  document.getElementById('instagramToolsForm').setAttribute('aria-labelledby','it-tab-'+mode);
  if(focusTabs)document.getElementById('it-tab-'+mode)?.focus();
}
function instagramToolsTabKey(event) {
  const keys=Object.keys(IT_MODES), at=keys.indexOf(INSTAGRAM_TOOLS.mode);
  let next=at;
  if(event.key==='ArrowRight')next=(at+1)%keys.length;
  else if(event.key==='ArrowLeft')next=(at+keys.length-1)%keys.length;
  else if(event.key==='Home')next=0;
  else if(event.key==='End')next=keys.length-1;
  else return;
  event.preventDefault();instagramToolsMode(keys[next]);document.getElementById('it-tab-'+keys[next])?.focus();
}
function instagramToolsAddRow() {
  const state=INSTAGRAM_TOOLS;
  if(state.rows.length>=20){toast('За одну проверку — не более 20 публикаций');return;}
  const n=state.nextRow++; state.rows.push(n);
  const card=document.createElement('div');card.id='it-row-'+n;card.className='it-metric-row';
  const fields=[['views','Просмотры'],['median','Обычная медиана просмотров'],['reach','Охват'],['shares','Репосты'],['follows','Новые подписки']];
  card.innerHTML=`<label for="it-account-${esc(n)}">Название публикации<input id="it-account-${esc(n)}" class="inp" maxlength="100" placeholder="Название для отчёта"></label><div class="it-grid">`+
    fields.map(([key,label])=>`<label for="it-${esc(key)}-${esc(n)}">${esc(label)}<input id="it-${esc(key)}-${esc(n)}" class="inp" type="number" min="0" step="any" inputmode="decimal"></label>`).join('')+
    `</div><button type="button" class="btn btn-s" onclick="instagramToolsRemoveRow(${esc(n)})">Убрать публикацию</button>`;
  document.getElementById('it-metric-rows').appendChild(card);
}
function instagramToolsRemoveRow(n) {
  if(!Number.isSafeInteger(n))return;
  document.getElementById('it-row-'+n)?.remove();
  INSTAGRAM_TOOLS.rows=INSTAGRAM_TOOLS.rows.filter(value=>value!==n);
}
function instagramToolsPayload() {
  const mode=INSTAGRAM_TOOLS.mode;
  const payload={action:mode};
  if(['caption','reel','reply'].includes(mode))payload.text=document.getElementById('it-text').value;
  if(mode==='caption')payload.keywords=document.getElementById('it-keywords').value.split(/[,;\n]/).map(s=>s.trim()).filter(Boolean);
  if(mode==='reel'){
    payload.wpm=Number(document.getElementById('it-wpm').value);payload.target=Number(document.getElementById('it-target').value);
    if(!Number.isFinite(payload.wpm)||payload.wpm<=0||!Number.isFinite(payload.target)||payload.target<=0)throw Error('Укажите положительный темп речи и длительность');
  }
  if(mode==='reply'){
    const intent=document.getElementById('it-intent').value;if(intent)payload.intent=intent;
  }
  if(mode==='profiles')payload.username=document.getElementById('it-username').value;
  if(mode==='metrics'){
    if(!INSTAGRAM_TOOLS.rows.length)throw Error('Добавьте хотя бы одну публикацию');
    payload.rows=INSTAGRAM_TOOLS.rows.map(n=>{
      const row={account:document.getElementById('it-account-'+n).value};
      for(const key of ['views','median','reach','shares','follows']){
        const value=document.getElementById('it-'+key+'-'+n).value.trim();
        if(value!==''){
          const number=Number(value);if(!Number.isFinite(number)||number<0)throw Error('Статистика должна содержать неотрицательные числа');
          row[key]=number;
        }
      }
      return row;
    });
  }
  return payload;
}
async function instagramToolsAnalyze() {
  const state=INSTAGRAM_TOOLS;if(state.busy)return;
  let payload;
  try{payload=instagramToolsPayload();}catch(error){document.getElementById('instagramToolsStatus').textContent=errRu(error,'Проверьте поля');return;}
  const sequence=++state.sequence;state.busy=true;
  const button=document.getElementById('instagramToolsRun');button.disabled=true;button.textContent='Проверяем…';
  document.getElementById('instagramToolsStatus').textContent='Анализ введённых данных…';
  document.getElementById('instagramToolsResult').innerHTML='';document.getElementById('instagramToolsCopy').hidden=true;
  try{
    const response=await api('/api/miniapp/instagram/tools',{method:'POST',body:JSON.stringify(payload)});
    if(sequence!==state.sequence)return;
    if(response.action!==state.mode||!response.result)throw Error('Ответ проверки неполный');
    instagramToolsRender(response.result);
    document.getElementById('instagramToolsStatus').textContent='Проверка завершена';
    document.getElementById('instagramToolsCopy').hidden=false;
  }catch(error){
    if(sequence===state.sequence)document.getElementById('instagramToolsStatus').textContent=errRu(error,'Не удалось выполнить проверку. Повторите попытку');
  }finally{
    if(sequence===state.sequence){state.busy=false;button.disabled=false;button.textContent='Проверить ещё раз';}
  }
}
function _itNumber(value,percent=false) {
  if(value===null||value===undefined||typeof value!=='number'||!Number.isFinite(value))return 'нет данных';
  return (percent?value*100:value).toLocaleString('ru-RU',{maximumFractionDigits:2})+(percent?'%':'');
}
function instagramToolsRender(result) {
  const mode=INSTAGRAM_TOOLS.mode;
  let html='';
  const paragraph=text=>'<p class="it-output">'+esc(String(text??''))+'</p>';
  const notes=items=>Array.isArray(items)?items.map(paragraph).join(''):'';
  if(mode==='caption'){
    html=UI.block('Длина подписи',paragraph(_itNumber(result.characters)+' / '+_itNumber(result.limit)+' символов'));
    html+=UI.block('Приблизительный вид до раскрытия',paragraph(result.visible)+paragraph(result.preview_note));
    html+=UI.block('Проверки',(result.checks||[]).map(check=>'<p class="it-output">'+esc(({pass:'✓',warn:'⚠',fail:'✕'})[String(check.status).toLowerCase()]||'•')+' '+esc(check.detail||check.check||'')+'</p>').join(''));
  }
  if(mode==='reel'){
    html=UI.block('Оценка длительности',paragraph(_itNumber(result.total_seconds)+' сек. · '+_itNumber(result.total_words)+' слов'));
    html+=UI.block('Эпизоды',(result.beats||[]).map(beat=>'<div class="it-metric-row"><b>'+esc(_itNumber(beat.start))+'–'+esc(_itNumber(beat.start+beat.dur))+' сек.</b>'+paragraph(beat.text)+notes(beat.flags)+'</div>').join(''));
    html+=notes(result.notes);
  }
  if(mode==='reply'){
    const labels={question:'Вопрос',lead:'Интерес к покупке',support:'Поддержка',substance:'Обсуждение',noise:'Без содержательного вопроса'};
    html=UI.block('Задача ответа',paragraph(labels[result.intent]||'Проверьте контекст'));
    if(result.heuristic)html+=paragraph('Тип предложен по тексту. При необходимости выберите его вручную.');
    html+=UI.block('Черновик ответа',paragraph(result.suggested_reply||'Содержательный ответ может не понадобиться. Проверьте контекст.'));
    html+=UI.block('Следующий шаг',notes(result.next_steps));html+=paragraph(result.note);
  }
  if(mode==='metrics'){
    html=(result.ranked||result.rows||[]).map((row,index)=>UI.block(row.account||'Публикация '+((row.index??index)+1),
      paragraph('Просмотры: '+_itNumber(row.views))+
      paragraph('Относительно своей медианы: '+_itNumber(row.outlier)+(row.outlier==null?'':'×'))+
      paragraph('Репосты / охват: '+_itNumber(row.shares_per_reach,true))+
      paragraph('Подписки / охват: '+_itNumber(row.follows_per_reach,true)))).join('');
    html+=notes(result.notes);
  }
  if(mode==='profiles'){
    html=paragraph(result.note);
    for(const profile of result.profiles||[]){
      let url='';try{const parsed=new URL(profile.url);if(parsed.protocol==='https:')url=parsed.href;}catch(_){}
      html+=UI.block(profile.label||profile.platform,paragraph('Существование профиля и его владелец не подтверждены.')+
        (url?'<a class="btn btn-s it-link" target="_blank" rel="noopener noreferrer" href="'+esc(url)+'">Открыть публичную ссылку</a>':''));
    }
  }
  document.getElementById('instagramToolsResult').innerHTML=html;
}
function instagramToolsCopy() {
  const result=document.getElementById('instagramToolsResult');
  if(result?.innerText)copyToClipboard(result.innerText,'Отчёт скопирован');
}
async function instagramToolsFindProfiles() {
  const username=document.getElementById('it-username').value.trim().replace(/^@/,'');
  await openOsint();
  document.getElementById('osintInput').value=username;
}

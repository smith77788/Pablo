export {wireFactoryReceipt} from './factory_receipt.js';
import {clearGeoDraft} from './geo_draft.js';
export {clearGeoDraft, prepareGeoDraft} from './geo_draft.js';

// The action belongs to one visible form and one snapshot, not a page name.
const pending = new WeakSet();

export async function confirmFactoryWrite(root, ask, {summary, extra, perform, success, failure, stale}) {
  const state=()=>JSON.stringify([
    [...root.querySelectorAll('input[id],select[id],textarea[id],.ca-acc-cb:checked')]
      .filter(e=>e.type!=='password' && e.id!=='bfToken').map(e=>[e.id,e.value,e.checked]),extra?.()
  ]);
  if (!root.classList.contains('show') || pending.has(root)) return;
  const before=state();
  let departed=false;
  const current=()=>!departed && root.classList.contains('show');
  const watcher=new MutationObserver(rows=>{
    if (!root.classList.contains('show') || rows.some(r=>!(' '+r.oldValue+' ').includes(' show '))) departed=true;
  });
  watcher.observe(root,{attributes:true,attributeFilter:['class'],attributeOldValue:true});
  const unchanged = () => current() && before === state();
  pending.add(root);
  try {
    if (!unchanged() || !await ask(summary)) return;
    if (!unchanged()) { if (current()) stale(); return; }
    const result = await perform();
    if (unchanged()) await success(result);
  } catch(error) {
    if (unchanged()) failure(error);
  } finally {
    watcher.disconnect();
    pending.delete(root);
  }
}

export function resetGeoDraft(root, ask, reopen) {
  const draft=root.geoDraft;
  if (!draft) return;
  return confirmFactoryWrite(root,ask,{
    summary:'Очистить черновик? Несохранённые назначения и настройки будут удалены.',
    extra:()=>[root.geoDraft===draft,draft.source],
    perform:()=>{
      clearGeoDraft(root);
      return reopen(draft.entryType);
    },
    success:()=>{},
    stale:()=>{},
    failure:()=>{},
  });
}

export async function submitGeoFactory(root, {accounts, cities, labels, save, request, wrote, errRu}) {
  const draft=root.geoDraft;
  if (!draft) return;
  const source=draft.source, mix=source===2;
  if (source===true) return;
  const assetType = mix ? 'channel' : document.getElementById('gpAssetType').value;
  const namePattern = document.getElementById('gpNamePattern').value.trim();
  const usernamePattern = document.getElementById('gpUsernamePattern').value.trim();
  const description = document.getElementById('gpDescription').value.trim();
  const shortDesc = document.getElementById('gpShortDesc').value.trim();
  const geoPreset = document.getElementById('gpGeoPreset').value;
  const customCities = document.getElementById('gpCustomCities').value.trim();
  const accountIds = accounts() || [];
  const ecosystemId = document.getElementById('gpEcosystem').value;
  const destination = ecosystemId ? document.getElementById('gpEcoPick').textContent+' · #'+ecosystemId : 'Без экосистемы';
  const vaEnabled = document.getElementById('gpVaEnabled').checked;
  const vaTopic = document.getElementById('gpVaTopic').value.trim();
  const vaContact = document.getElementById('gpVaContact').value.trim();
  const vaMode = document.getElementById('gpVaMode').value;
  const vaPosts = Number(document.getElementById('gpVaPosts').value);
  const errEl = document.getElementById('gpCreateErr');
  const mixPlan=mix ? draft.review?.() : null;
  errEl.textContent = '';
  if (mix && !mixPlan) { errEl.textContent='Проверьте раскладку своих и новых каналов.'; return; }

  if (!namePattern) { errEl.textContent = 'Введите шаблон названия (или соберите из референса)'; return; }
  if (!geoPreset) { errEl.textContent = 'Выберите гео-пресет или свои города'; return; }
  if (geoPreset==='__custom' && !customCities) { errEl.textContent = 'Впишите список городов'; return; }
  if (!accountIds.length) { errEl.textContent = 'Выберите хотя бы один аккаунт'; return; }
  if (vaEnabled && !['channel','package','full_package'].includes(assetType)) { errEl.textContent = 'Администратор подключается только к каналам'; return; }
  if (vaEnabled && !vaTopic) { errEl.textContent = 'Укажите тематику администратора'; return; }
  if (vaEnabled && (!Number.isInteger(vaPosts) || vaPosts < 1 || vaPosts > 12)) { errEl.textContent = 'Укажите от 1 до 12 публикаций в день'; return; }
  const geoLbl = geoPreset==='__custom' ? 'свои города' : document.getElementById('gpGeoPreset').selectedOptions[0].textContent;
  const perCity = mixPlan?.perCity ?? Number(document.getElementById('gpPerCity')?.value);
  if (!Number.isInteger(perCity) || perCity < 1 || perCity > 50) {
    errEl.textContent='Укажите целое число ресурсов на город: от 1 до 50';
    document.getElementById('gpPerCity')?.focus();
    return;
  }
  const chosen = cities();
  const cityCount = geoPreset==='__custom' ? customCities.split(/\r?\n/).filter(line=>line.trim()).length : chosen.length;
  if (!cityCount) { errEl.textContent = 'Выберите хотя бы один город'; return; }
  const count = cityCount * perCity, capacity = !mix && assetType==='channel' ? 20000 : 500;
  if (count > capacity) { errEl.textContent = 'Не более '+capacity+' целей: уменьшите количество'; return; }
  const staged = count > 500;
  const seoPermute = !!document.getElementById('gpSeoPermute')?.checked;
  const firstPost = (document.getElementById('gpFirstPost')?.value || '').trim();
  const pinFirst = !!document.getElementById('gpPinFirst')?.checked;
  const seedCount = mix ? 0 : Math.max(0, Math.min(200, parseInt(document.getElementById('gpSeedCount')?.value) || 0));
  const engageCount = mix ? 0 : Math.max(0, Math.min(200, parseInt(document.getElementById('gpEngageCount')?.value) || 0));
  if (staged && (seedCount || engageCount)) {
    errEl.textContent='Отключите автопосев и оживление для большого задания.';
    return;
  }
  let _growthLine = staged ? '\nЦелей: '+count+' · партиями до 50. Сохранение ничего не запускает.' : '';
  if (firstPost) _growthLine += `\nПервый пост${pinFirst?' + закреп':''}`;
  if (seedCount>0) _growthLine += `\nАвтопосев: +${seedCount} на каждый`;
  if (engageCount>0) _growthLine += `\nОживление: ${engageCount} аккаунтов`;
  const preview = `${mix?'Параметры новых каналов':('Сохранить план: '+(labels[assetType]||assetType)+'?')}\n\nШаблон названия: ${namePattern}\nUsername: ${usernamePattern || 'без @ — приватные каналы (доступ по ссылке)'}\nГео: ${geoLbl}\nГородов: ${cityCount}\nНа город: ${perCity}${seoPermute?' (перестановка ключей)':''}\nАккаунтов: ${accountIds.length}\nНазначение: ${destination}${_growthLine}${vaEnabled?'\nАдминистратор: '+vaTopic+' ('+(vaMode==='review'?'проверка':'авто')+')':''}`;
  const summary = mix ? `Сохранить смешанный план?\nСвои каналы: ${mixPlan.assignments.length} (без изменений)\nНовые: ${mixPlan.total-mixPlan.assignments.length} (только для них применятся настройки).\n\n${preview}` : preview;
  const payload = {
    asset_type: assetType,
    ...(staged?{staged_channels:true}:{}),
    ...(mix?{existing_assignments:mixPlan.assignments}:{}),
    name_pattern: namePattern,
    username_pattern: usernamePattern,
    ...(assetType==='bot'?{bot_username_suffix:document.getElementById('gpBotSuffix').value}:{}),
    username_exact: !!document.getElementById('gpExactUname')?.checked,
    description: description,
    short_description: shortDesc,
    account_ids: accountIds,
    per_city: perCity,
    seo_permute: seoPermute,
    first_post: firstPost,
    pin_first_post: pinFirst,
    seed_count: seedCount,
    engage_count: engageCount,
    ecosystem_id: ecosystemId || null,
    virtual_admin: vaEnabled ? {enabled:true, topic:vaTopic, lead_contact:vaContact, publish_mode:vaMode, posts_per_day:vaPosts} : null,
    // Стиль аватаров: дверь принимала его с самого начала, а экран не
    // отправлял — всё создавалось стилем по умолчанию.
    avatar_style: (document.getElementById('gpAvatarStyle') || {}).value || null,
  };
  if (geoPreset==='__custom') payload.custom_cities = customCities;
  else {
    payload.geo_preset = geoPreset;
    payload.preset_cities = chosen;
    payload.geo_selection_explicit = true;
  }

  await save(root,{
    summary, extra:()=>[root.geoDraft.source, cities(), accounts(), mix ? draft.review?.():null],
    perform:()=>request(payload),
    success:r=>{
      return wrote(r.plan_id,namePattern);
    },
    failure:e=>{errEl.textContent=errRu(e,'Ошибка');},
    stale:()=>{errEl.textContent='Настройки изменились. Подтвердите план заново.';},
  });
}

export function mountGeoSeries(root,id,{api,askConfirm,current,errRu,openOperation}){
  const route='/api/miniapp/global_presence/'+id+'/series';
  const alive=()=>root.isConnected && current();
  if(!alive())return;

  const status=document.createElement('p'), detail=document.createElement('p'), controls=document.createElement('div');
  status.setAttribute('role','status');
  detail.className='field-note';
  controls.style.cssText='display:flex;flex-wrap:wrap;gap:6px;margin-top:8px';
  const refresh=document.createElement('button'), action=document.createElement('button'), operation=document.createElement('button');
  for(const b of [action,operation,refresh]){b.className='btn btn-s';b.type='button';b.style.minHeight='44px';}
  refresh.textContent='Управлять серией';
  operation.textContent='Открыть операцию';
  controls.append(action,operation,refresh);
  root.replaceChildren(status,detail,controls);
  action.hidden=operation.hidden=true;

  const number=n=>Number(n).toLocaleString('ru-RU');
  const time=iso=>{
    const date=new Date(iso);
    return iso&&Number.isFinite(date.valueOf()) ? date.toLocaleString('ru-RU',
      {day:'numeric',month:'short',hour:'2-digit',minute:'2-digit'}) : '';
  };
  const waitText=r=>{
    if(!Number.isFinite(Number(r.minimum_gap_seconds)))return '';
    const minutes=Math.floor(Number(r.minimum_gap_seconds)/60);
    const gap=minutes>=60?Math.floor(minutes/60)+' ч '+minutes%60+' мин':minutes+' мин';
    return 'Между партиями суммарно не менее '+gap+'. Паузы между каналами, оформление и ответы Telegram сюда не входят. Это не срок завершения.';
  };
  function render(data){
    refresh.textContent='Обновить статус серии';
    detail.textContent='';
    operation.hidden=true;
    if(data.review){
      const r=data.review, waiting=waitText(r);
      status.textContent='Серия приватных каналов: '+number(r.channels)+' · партий: '+number(r.waves);
      detail.textContent=waiting;
      action.hidden=false;action.textContent='Подтвердить всю серию';
      action.onclick=async()=>{
        action.disabled=refresh.disabled=true;
        try{
          const message='Разрешить создать '+number(r.channels)+' приватных каналов в '+number(r.waves)+
            ' партиях?\n'+(r.destination?'Экосистема: '+r.destination:'Без экосистемы')+
            '\nБез публикаций и приглашений. Следующая партия только после подтверждённого результата предыдущей.'+
            (waiting?'\n'+waiting:'');
          if(await askConfirm(message)&&alive())await run({action:'start',revision:r.revision});
        }finally{if(alive())action.disabled=refresh.disabled=false;}
      };
      return;
    }
    const s=data.series, p=data.progress;
    status.textContent=({active:'Серия подтверждена',done:p?.phase==='review'?'Серия закрыта. Проверьте итог':'Серия завершена',stopped:'Серия остановлена',
      held:'Серия ждёт ручной проверки'}[s.status]||'Серия')+
      ' · поставлено в очередь '+s.queued_waves+' из '+s.waves;
    if(p){
      const when=time(p.not_before);
      const why=({checking:'Система проверит допуск перед постановкой в очередь.',
        running:'Текущая партия выполняется.',pending:'Текущая партия в очереди.',
        pause_requested:'Пауза запрошена. Текущая партия ещё не остановилась.',paused:'Текущая партия приостановлена.',waiting_approval:'Текущей партии нужно подтверждение.',
        settling:'Проверяем итог последней партии.',finishing:'Проверяем итог последней партии.',
        scheduled:'Текущая партия запланирована'+(when?' не раньше '+when:'')+'.',
        spacing:'Штатная пауза. Следующая партия не раньше '+when+' (время устройства).',
        review:'Подтверждены не все результаты. Автоматического повтора не будет.'}[p.phase]||'');
      detail.textContent='Подтверждено: '+number(p.confirmed)+' из '+number(p.target_total)+'. '+
        (p.current_wave?'Партия '+number(p.current_wave)+': '+number(p.current_confirmed)+' из '+number(p.current_total)+'. ':'')+
        [why,s.reason].filter(Boolean).join(' ');
    }else if(s.reason)detail.textContent=s.reason;
    const opId=String(s.operation_id||'');
    if(typeof openOperation==='function'&&/^[1-9][0-9]{0,18}$/.test(opId)){
      operation.hidden=false;operation.onclick=()=>{if(alive())openOperation(opId);};
    }
    action.hidden=s.status!=='active';action.textContent='Не запускать следующие';
    action.onclick=async()=>{
      action.disabled=refresh.disabled=true;
      try{
        if(await askConfirm('Остановить следующие партии? Уже принятая операция не отменится.')&&alive())
          await run({action:'stop'});
      }finally{if(alive())action.disabled=refresh.disabled=false;}
    };
  }

  async function run(body){
    action.disabled=refresh.disabled=true;
    let accepted;
    try{
      if(body){
        accepted=await api(route,{method:'POST',body:JSON.stringify(body)});
        if(!alive())return;
        render(accepted);
      }
      const data=await api(route);
      if(alive())render(data);
    }catch(e){
      if(alive()){
        const error=errRu(e,'Не удалось проверить серию');
        if(accepted)detail.textContent='Действие принято. Не удалось обновить статус. '+error;
        else {status.textContent=error;detail.textContent='';action.hidden=operation.hidden=true;}
      }
    }finally{if(alive())action.disabled=refresh.disabled=false;}
  }
  refresh.onclick=()=>run();
}

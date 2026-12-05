const WORK_CENTER_FLEET_STATES = new Map([
  ['registered','В реестре'],
  ['disabled','Отключён в Infragram'],
  ['missing_account','Привязанный аккаунт отсутствует в реестре'],
  ['disabled_account','Привязанный аккаунт отключён в Infragram'],
  ['unknown_account','Привязка к аккаунту не подтверждена'],
  ['unknown','Состояние в реестре не определено']
]);
export function renderWorkCenterFleet(snapshot, {txt,num,esc,body,findWorkCenterFleetAccount,WORK_CENTER_FLEET_KINDS,WORK_CENTER_FLEET_ROLES,WORK_CENTER_FLEET_PAGE}) {
  const {data,time} = snapshot;
  const {items,total,offset,has_more:hasMore} = data;
  const role = document.getElementById('workCenterFleetRole');
  const roleLabel = role?.value && role.value !== 'all' ? role.selectedOptions[0]?.text : '';
  const numRange = items.length ? `Показано ${num(offset+1)}–${num(offset+items.length)} из ${num(total)}. ` : '';
  txt('workCenterFleetStatus',numRange+'Срез на '+time+'.'+(roleLabel ? ' Роль: '+esc(roleLabel)+'.' : ''));
  const {unknown_role: unknown, broken_link: broken} = data.coverage || {};
  const coverage = Number.isSafeInteger(unknown) && Number.isSafeInteger(broken)
    ? 'В этом срезе: неизвестная роль '+num(unknown)+' · проблемы привязки '+num(broken)+'.'
    : '';
  txt('workCenterFleetCoverage',coverage);

  if (!items.length) {
    txt('workCenterFleetBody','<p>Нет совпадений.</p>');
    return;
  }
  const button = (label, fn, extra='') => `<button type="button" class="btn btn-s ${extra}" style="min-height:44px;overflow-wrap:anywhere" onclick="${fn}">${esc(label)}</button>`;
  const rows = items.map(item => {
    const kind = WORK_CENTER_FLEET_KINDS.get(item.kind) || 'Тип не определён';
    const state = WORK_CENTER_FLEET_STATES.get(item.state) || 'Состояние в реестре не определено';
    const username = item.username ? '@'+String(item.username).replace(/^@/, '') : '';
    const accountId = String(item.account_id ?? '');
    const account = item.kind !== 'account' && /^\d+$/.test(accountId)
      ? `<p>Привязка: <button type="button" class="btn btn-s" style="min-height:44px;overflow-wrap:anywhere" data-fleet-account="account:${accountId}">${esc(item.account_title || 'Аккаунт '+accountId)}</button></p>` : '';
    const ecosystems = (Array.isArray(item.ecosystems) ? item.ecosystems : []).slice(0,3)
      .filter(e => /^\d+$/.test(String(e.id)))
      .map(e => button(e.name || 'Экосистема', "openEcoDetail('"+e.id+"')")).join(' ');
    const id = String(item.id ?? '');
    const ref = WORK_CENTER_FLEET_KINDS.has(item.kind) && /^-?\d+$/.test(id) ? item.kind+':'+id : '';
    const isChat = ['channel','group','unknown'].includes(item.kind);
    const open = item.kind==='account' ? 'openAccount' : item.kind==='bot' ? 'openBot'
      : isChat && item.kind!=='unknown' ? 'openChannel' : '';
    const title = item.title || username || kind;
    const roleLabel = WORK_CENTER_FLEET_ROLES.get(item.recorded_role) || 'неизвестно';
    const publicName = username.slice(1);
    const verify = isChat && /^[A-Za-z][A-Za-z0-9_]{3,31}$/.test(publicName)
      ? ` <a class="btn btn-s" href="https://t.me/${publicName}" target="_blank" rel="noopener noreferrer">Открыть в Telegram</a>`
      : '';
    const access = isChat
      ? `<p>Роль в реестре: ${roleLabel}. Права на изменение настроек не проверены.</p>${verify}` : '';
    const short = ({missing_account:'Нет аккаунта',disabled_account:'Аккаунт отключён',
      unknown_account:'Привязка не подтверждена',disabled:'Отключён',unknown:'Статус неизвестен'})[item.state];
    return `<li><div class="park-row"><div>
      <h3>${open && ref ? button(title, open+"('"+id+"')",'park-title') : esc(title)}</h3>
      <p>${kind}${short?' · '+short:''}${username?' · '+esc(username):''}</p>
      </div><details class="park-details"><summary aria-label="Сведения: ${esc(title)}"><span aria-hidden="true">⋯</span></summary>
      <p>${state} · ${ref ? '<code>'+ref+'</code>' : 'ID не указан'}</p>
      ${account}${ecosystems ? '<p>'+ecosystems+'</p>' : ''}${access}</details></div></li>`;
  }).join('');
  const page = (label, at) => button(label, 'loadWorkCenterFleet('+at+',true)');
  const prev = offset ? page('Предыдущие', Math.max(0,offset-WORK_CENTER_FLEET_PAGE)) : '';
  const next = hasMore && items.length ? page('Следующие', offset+items.length) : '';
  txt('workCenterFleetBody',`<ul class="fleet-registry-results">${rows}</ul><div class="fleet-registry-pager">${prev}${next}</div>`);
  for (const link of body.querySelectorAll('[data-fleet-account]')) {
    link.addEventListener('click', () => findWorkCenterFleetAccount(link.dataset.fleetAccount));
  }
}

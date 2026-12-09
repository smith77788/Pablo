// Rearrange existing controls rather than introduce a second filter state.
export function prepareWorkCenterPark(openIssues) {
  const fleet = document.getElementById('workCenterFleet');
  const side = document.querySelector('#s-work-center .work-center-sidebar');
  if (!fleet || !side || fleet.parentNode === side) return;
  side.prepend(fleet, document.getElementById('workCenterReceipts'));
  const title = document.getElementById('workCenterTasksTitle');
  title.textContent = 'Что требует внимания';
  const issues = Object.assign(document.createElement('button'), {
    className:'btn btn-s', type:'button', textContent:'Проблемы парка',
  });
  issues.addEventListener('click',openIssues);
  title.parentNode.parentNode.append(issues);
  const style = document.createElement('style');
  style.textContent = `
  #workCenterFleet{margin:0}
  #workCenterFleet>summary{display:flex;align-items:center;gap:8px}
  #workCenterFleet>summary:before,#workCenterParkTools>summary:before{content:'▸';color:var(--hint)}
  #workCenterFleet[open]>summary:before,#workCenterParkTools[open]>summary:before{content:'▾';transform:none}
  #workCenterFleet .fleet-registry-subtitle{margin:0}
  #workCenterFleet .park-primary{margin:4px 0 0;gap:6px;align-items:center}
  #workCenterFleet .park-primary>label:first-child{flex-basis:100%}
  #workCenterParkTools>summary{display:flex;align-items:center;gap:8px;min-height:44px;font-size:13px}
  #workCenterParkTools:not(:has(select#workCenterFleetViews option:checked:not([value=""]))) .park-delete-view{display:none}
  #workCenterFleet .park-results-meta{min-height:20px;margin-top:3px}
  #workCenterFleet .park-results-meta:empty,#workCenterFleetViewStatus:empty{display:none}
  #workCenterFleet .fleet-registry-results>li{padding:5px 0}
  #workCenterFleet .park-row{display:grid;grid-template-columns:minmax(0,1fr) auto;align-items:start;gap:6px}
  #workCenterFleet .park-title{width:100%;padding:5px 3px;background:none;border:none;text-align:left;justify-content:flex-start}
  #workCenterFleet .park-details>summary{min-height:44px;min-width:44px;display:flex;align-items:center;justify-content:center;font-size:20px}
  #workCenterFleet .park-details>summary:before{content:none}
  #workCenterFleet .park-details[open]{grid-column:1/-1}
  #workCenterFleet .park-details[open]>summary{justify-content:start;font-size:14px}
  #workCenterFleet .park-details[open]>summary span{display:none}
  #workCenterFleet .park-details[open]>summary:before{content:'Свернуть сведения';transform:none}
  #workCenterFleet .park-row p{margin:0 0 2px}
  #workCenterFleet .park-row details p{margin:4px 0}
  `;
  document.head.append(style);

  const search = fleet.querySelector('.fleet-registry-controls');
  const role = document.getElementById('workCenterFleetRole').closest('label');
  const help = fleet.querySelector(':scope > p');
  const views = document.getElementById('workCenterFleetViews').closest('.fleet-registry-controls');
  const tools = document.createElement('details');
  tools.id = 'workCenterParkTools';
  tools.innerHTML = '<summary>Фильтры и виды</summary>';
  views.prepend(role);
  views.lastElementChild.classList.add('park-delete-view');
  search.classList.add('park-primary');
  search.after(tools);
  tools.append(views, document.getElementById('workCenterFleetViewStatus'),
    fleet.querySelector(':scope > button'), help);
  fleet.querySelector('.fleet-registry-subtitle').textContent = 'Ресурсы Infragram';
  document.getElementById('workCenterFleetCoverage').classList.add('park-results-meta');

  const reset = Object.assign(document.createElement('button'), {
    type:'button',className:'btn btn-s',textContent:'Сбросить',
  });
  reset.addEventListener('click',()=>{
    const query=fleet.querySelector('input[type=search]');
    query.value='';
    fleet.querySelector('#workCenterFleetKind').value='all';
    fleet.querySelector('#workCenterFleetAttention').checked=false;
    fleet.querySelector('#workCenterFleetRole').value='all';
    fleet.querySelector('#workCenterFleetViews').value='';
    query.dispatchEvent(new Event('input',{bubbles:true}));
  });
  tools.append(reset);
}

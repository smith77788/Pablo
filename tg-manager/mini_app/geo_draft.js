// Preserve the live form in this Mini App session. No draft data is stored on
// disk, sent over the network, or carried over into a saved plan automatically.
const notice = root => root.querySelector('#gpResumed');

export function clearGeoDraft(root) {
  for (const id of ['#gpExistingPicker','#gpMixedPicker']) {
    const host=root.querySelector(id);
    host?.disposeGeoPicker?.();
    host?.replaceChildren();
  }
  root.geoDraft=null;
}

export async function prepareGeoDraft(root, type, ask) {
  const prior=root.geoDraft;
  if (prior?.ready) {
    if (type && type!==prior.entryType) {
      if (prior.choosing) return null;
      prior.choosing=true;
      let choice;
      try {
        choice=await ask('У вас есть черновик Гео-сети',[
          {value:'continue',label:'Продолжить черновик',sub:'Сохранить города, назначения и настройки'},
          {value:'new',label:'Начать новый',sub:'Заменить незавершённый черновик'},
        ]);
      } finally { prior.choosing=false; }
      if (root.geoDraft!==prior || !choice) return null;
      if (choice==='new') clearGeoDraft(root);
    }
    if (root.geoDraft===prior) {
      root.classList.add('show');
      notice(root).hidden=false;
      return null;
    }
  }
  // Clear all form defaults, not only the subset the previous reset listed.
  for (const field of root.querySelectorAll('input[id],textarea[id],select[id]')) {
    if (field.tagName==='SELECT') field.selectedIndex=Math.max(0,[...field.options].findIndex(o=>o.defaultSelected));
    else if (field.type==='checkbox') field.checked=field.defaultChecked;
    else field.value=field.defaultValue;
  }
  root.classList.add('show');
  notice(root).hidden=true;
  return root.geoDraft={ready:true,entryType:type || 'channel'};
}

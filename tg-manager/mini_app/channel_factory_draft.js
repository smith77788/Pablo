// Only the authored template lives in memory. Never store sessions, a list
// of accounts, or authorization to launch anything in another form.
const fields = ['cfTitle','cfAbout','cfCount','cfNameMode','cfUname',
  'cfExactUname','cfFirstPost','cfPinFirst'];
let sequence=0;
const drafts = new WeakMap();
const by = (root,id) => root.querySelector('#'+id);
const control = f => f.type === 'checkbox' ? 'checked' : 'value';
const defaultOf = f => f.type === 'checkbox' ? f.defaultChecked
  : (f.tagName === 'SELECT' ? ([...f.options].find(o=>o.defaultSelected)||f.options[0]).value : f.defaultValue);
const read = root => fields.map(id => {
  const f = by(root,id);
  return f[control(f)];
});
const defaults = root => fields.map(id=>defaultOf(by(root,id)));
const differs = (a,b) => a.some((v,i)=>v!==b[i]);

function paint(root, state, text) {
  const {label, button} = state;
  label.textContent = text;
  button.style.display = differs(read(root), defaults(root)) ? "" : "none";
}

function resetActions(root) {
  root.querySelectorAll('#cfAccts .ca-acc-cb:checked').forEach(b=>{ b.checked=false; });
  for (const id of ['cfSeed','cfEngage']) by(root,id).value=by(root,id).defaultValue;
  by(root,'cfPreview').replaceChildren();
  by(root,'cfErr').replaceChildren();
}

export function switchChannelDraft(root, group, {reopen=false, write, toast, errRu} = {}) {
  let state=drafts.get(root);
  if (!state) {
    const bar=document.createElement('div');
    bar.className='field-note';
    bar.innerHTML='<p role="status"></p><button type="button" class="btn btn-s" style="min-height:44px;margin-bottom:6px">Очистить черновик</button>';
    by(root,'cfTitle').before(bar);
    state={parts:[null,null], label:bar.firstElementChild, button:bar.lastElementChild};
    drafts.set(root,state);
    state.button.onclick=()=>write(root,{
      summary:'Очистить этот черновик?',
      extra:()=>root.cfVersion,
      perform:()=>clearChannelDraft(root),
      success:()=>{}, failure:e=>toast(errRu(e)), stale:()=>{}
    });
    const edit=e=>{
      if (!fields.includes(e.target.id)) return;
      paint(root,state,'Черновик на время сеанса');
    };
    root.addEventListener('input', edit);
    root.addEventListener('change', edit);
  }
  const key=group?1:0;
  if(!reopen && state.key===key)return;
  if(state.key!=null)state.parts[state.key]=read(root);
  const formDefaults=defaults(root);
  const original=state.parts[key];
  fields.forEach((id,i)=>{
    const f=by(root,id);
    f[control(f)]=(original||formDefaults)[i];
  });
  by(root,'cfIsGroup').checked=group;
  state.key=key;
  root.cfVersion=++sequence;
  resetActions(root);
  const saved=original && differs(original,formDefaults);
  paint(root,state,saved?'Черновик восстановлен. Заново выберите аккаунты и проверьте действия после создания.':'Черновик на время сеанса');
}

export function clearChannelDraft(root) {
  const state=drafts.get(root);
  if(!state)return;
  state.parts[state.key]=null;
  fields.forEach(id=>{
    const f=by(root,id);
    f[control(f)]=defaultOf(f);
  });
  root.cfVersion=++sequence;
  resetActions(root);
  paint(root,state,'Черновик очищен.');
}

export function recentChannels(rows, {esc,objRu,ago}) {
  return rows.map(r=>`
      <div class="row${r.channel_id?' tap':''}"${r.channel_id?` onclick="openChannel(${Number(r.channel_id)})" role="button" tabindex="0"`:''}>
        <div class="row-body">
          <div class="row-name">${esc(r.title)}</div>
          <div class="row-val">${r.username?'@'+esc(r.username):'—'} · ${esc(objRu(r.type||'channel'))}</div>
          <div class="row-val" style="color:var(--hint)">${ago(r.added_at||r.created_at)}</div>
        </div>${r.channel_id?'<span class="chev">›</span>':''}
      </div>
    `).join('');
}

export function selectChannelAccounts(on) {
  document.querySelectorAll('#cfAccts .ca-acc-cb').forEach(b=>{b.checked=!!on&&!b.disabled;});
}

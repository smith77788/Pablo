// Existing Vault state writes: bind owner/view proof, validate receipts, never replay.
let _vaultStateList = null, _vaultStateMenu = null;
const _vaultStateGates = new WeakMap();
const _vaultStateUnknown = 'Изменение не подтверждено. Обновите диалог перед новой попыткой.';
function vaultStateOrigin() {
  const scope = _editorAuth();
  let gate = _vaultStateGates.get(scope);
  if (!gate) _vaultStateGates.set(scope, gate = {epoch:0,busy:false});
  return {scope, gate, epoch:gate.epoch, receipt:_vaultExportReceipt, owner:VAULT_OWNER_ID, viewer:VAULT_VIEWER_ID,
          token:TK, revision:_vaultOwnerRevision};
}
function vaultStateCurrent(o) {
  return !!o && TK && o.epoch === o.gate.epoch && !VAULT_READ_ONLY && o.scope === _editorScope &&
    o.token === TK && o.scope.token === TK && o.scope.proof && o.scope.proof === _deviceProof &&
    o.scope.proof === _editorProof() && o.receipt && o.receipt === _vaultExportReceipt &&
    o.receipt.scope === o.scope && o.receipt.owner === o.owner && o.receipt.viewer === o.viewer &&
    o.receipt.revision === o.revision && o.owner && o.owner === o.viewer &&
    o.owner === VAULT_OWNER_ID && o.viewer === VAULT_VIEWER_ID && o.revision === _vaultOwnerRevision;
}
function vaultListOrigin(cid) {
  const list = _vaultStateList;
  if (!list || !vaultStateCurrent(list.origin) || list.chats !== _VAULT_CHATS ||
      list.folder !== VAULT_FOLDER || list.q !== vaultDialogQuery() ||
      STACK.at(-1) !== 's-vault' || !document.getElementById('s-vault')?.classList.contains('show') ||
      (cid != null && !list.chats.some(c => String(c.chat_id) === String(cid)))) return null;
  return list.origin;
}
function vaultInfoOrigin(cid) {
  const view = _vaultChatView;
  return vaultViewCurrent(view) && view.chat === String(cid) ? vaultStateOrigin() : vaultListOrigin(cid);
}
function vaultMenuOrigin(cid) {
  const view = _vaultChatView;
  const chat = vaultViewCurrent(view) && STACK.at(-1) === 's-vaultchat' && view.chat === String(cid);
  const origin = chat ? view.stateOrigin : vaultListOrigin(cid);
  if (!vaultStateCurrent(origin)) return null;
  const nav = STACK_REV;
  return {origin, cid:String(cid), current:() => STACK_REV === nav && vaultStateCurrent(origin) &&
    (chat ? vaultViewCurrent(view) : vaultListOrigin(cid) === origin)};
}
function vaultStateMatches(r, change) {
  const s = r?.state, flags = ['pinned','archived','muted'], times = ['read','handled','purchased'];
  if (r?.ok !== true || !s || typeof s !== 'object' || Array.isArray(s) ||
      Object.keys(s).length !== 7 || typeof s.note !== 'string' ||
      flags.some(k => typeof s[k] !== 'boolean') ||
      times.some(k => s[k+'_at'] !== null && (typeof s[k+'_at'] !== 'string' || !s[k+'_at']))) return false;
  return Object.entries(change).every(([k,v]) => flags.includes(k) || k === 'note' ? s[k] === v :
    times.includes(k) && (s[k+'_at'] !== null) === v);
}
// One existing state action at a time per authenticated scope, across card/list refreshes.
function vaultStateStart(o) {
  if (o.gate.busy) return false;
  o.gate.busy = true;
  return true;
}
function vaultStateUnconfirmed(o,current,notice = _vaultStateUnknown) {
  const visible = current();
  // Retire even newer views rendered while this write was pending.
  o.gate.epoch++;
  if (visible) toast(notice);
}
async function vaultWriteState(cid, change, o, current) {
  if (!current()) throw new Error();
  const r = await api('/api/miniapp/vault/chat/'+cid+'/state?owner_id='+o.owner, {
    method:'POST', body:JSON.stringify(change), editorScope:o.scope, editorActive:current,
    noAuthReplay:true, noReplay:true});
  if (!current() || !vaultStateMatches(r,change)) throw new Error();
}
async function vaultChatAction(cid, change, bound = _vaultStateMenu) {
  if (bound === _vaultStateMenu) _vaultStateMenu = null;
  if (!bound || bound.cid !== String(cid) || !bound.current()) return false;
  const {origin,current} = bound;
  if (!vaultStateStart(origin)) return false;
  try {
    try { await vaultWriteState(cid,change,origin,current); }
    catch (_) { vaultStateUnconfirmed(origin,current); return false; }
    if (!change.read) {
      const msg = change.purchased ? '💰 Отмечено: купил — напоминаний о нём не будет'
                : change.handled ? '✅ Отмечено отвеченным'
                : change.archived ? '🗄 В архиве' : change.archived === false ? '🗄 Возвращён из архива'
                : change.pinned ? '📌 Закреплён' : change.muted ? '🔕 Без напоминаний' : 'Готово';
      toast(msg);
    }
    try { await reloadVaultDialogs(); }
    catch (_) { if (vaultStateCurrent(origin)) toast('Состояние сохранено, список не обновился.'); }
    if (vaultStateCurrent(origin) && VAULT_CHAT === cid &&
        document.getElementById('s-vaultchat')?.classList.contains('show')) vaultChatSubtitle();
    return true;
  } finally { origin.gate.busy = false; }
}
function vaultInfoState(cid) {
  const req = _vaultInfoRequest, origin = req?.origin;
  const current = () => !!req?.ready && req.nav === STACK_REV &&
    vaultInfoCurrent(req,cid) && vaultStateCurrent(origin);
  return {origin,current,cid:String(cid)};
}
async function vaultInfoAction(cid,change) {
  const bound = vaultInfoState(cid);
  if (await vaultChatAction(cid,change,bound) && bound.current()) openVaultDialogInfo(cid);
}
async function saveVaultNote(cid) {
  const {origin,current:active} = vaultInfoState(cid);
  const field = document.getElementById('vaultNote');
  if (!active() || !field || !vaultStateStart(origin)) return;
  const value = field.value;
  const current = () => active() && field === document.getElementById('vaultNote');
  try {
    try { await vaultWriteState(cid,{note:value},origin,current); }
    catch (_) { vaultStateUnconfirmed(origin,current); return; }
    // A later unsaved edit is neither the submitted note nor a failed receipt.
    if (current() && value === field.value) toast('📝 Заметка сохранена');
  } finally { origin.gate.busy = false; }
}
async function vaultReadOpenedChat(cid,view,origin) {
  const nav = STACK_REV;
  const current = () => nav === STACK_REV && vaultViewCurrent(view) && vaultStateCurrent(origin);
  if (!current() || !vaultStateStart(origin)) return;
  try {
    try { await vaultWriteState(cid,{read:true},origin,current); }
    catch (_) { vaultStateUnconfirmed(origin,current); return; }
    const c = _vaultChatById(cid);
    if (current() && c) { c.unread = 0; renderVaultChats(_VAULT_CHATS); }
  } finally { origin.gate.busy = false; }
}
async function vaultStateAll(handled) {
  const origin = vaultListOrigin(), nav = STACK_REV;
  const current = () => nav === STACK_REV && vaultListOrigin() === origin && !!origin;
  if (!current() || !vaultStateStart(origin)) return;
  try {
    const ids = _VAULT_CHATS.filter(c => handled ? c.awaiting_reply : c.unread).map(c => c.chat_id);
    if (!ids.length || handled && !await askConfirm(`Отметить отвеченными ${ids.length} ${plural(ids.length,'диалог','диалога','диалогов')}? Напоминаний о них не будет, пока человек не напишет снова. Снять отметку можно в меню диалога.`)) return;
    let ok = 0;
    for (const cid of ids) {
      if (!current()) return;
      try { await vaultWriteState(cid,handled ? {handled:true} : {read:true},origin,current); }
      catch (_) {
        vaultStateUnconfirmed(origin,current,`Подтверждено: ${ok} из ${ids.length}. `+_vaultStateUnknown);
        return;
      }
      ok++;
    }
    if (!current()) return;
    toast((handled ? '✅ Отмечено отвеченными: ' : '👁 Прочитано: ')+ok);
    try { await reloadVaultDialogs(); }
    catch (_) { if (vaultStateCurrent(origin)) toast('Состояние сохранено, список не обновился.'); }
  } finally { origin.gate.busy = false; }
}
function vaultReadAll() { return vaultStateAll(false); }
function vaultHandleAll() { return vaultStateAll(true); }

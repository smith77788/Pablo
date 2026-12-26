// Pure CRM pipeline receipt contract: only confirmed numbers enter the view.
// Kept separate from rendering, so malformed receipts never become empty UI.
function parseCrmPipelineReceipt(d, stageKeys) {
  const by = Object.create(null), nat = n => Number.isSafeInteger(n) && n >= 0;
  let total = 0;
  if (!Array.isArray(d.stages)) throw Error();
  for (const s of d.stages) {
    if (!s || typeof s.stage !== 'string' || !s.stage || Object.hasOwn(by,s.stage) || !nat(s.count) ||
        !s.by_currency || typeof s.by_currency !== 'object' || Array.isArray(s.by_currency) ||
        !Object.values(s.by_currency).every(Number.isFinite)) throw Error();
    by[s.stage] = s.count; total += s.count;
  }
  if (!nat(d.total) || total !== d.total || !stageKeys.every(k => Object.hasOwn(by,k))) throw Error();
  for (const [k,field] of [['due','overdue_now'],['cold','cold_now'],['promises','promises_broken'],['wishes','wishes_waiting']]) {
    if (!nat(d[field])) throw Error();
    by[k] = d[field];
  }
  by.bot = d.won_by_bot_30d === null ? null : d.won_by_bot_30d?.bot;
  if (by.bot !== null && !nat(by.bot)) throw Error();
  return by;
}

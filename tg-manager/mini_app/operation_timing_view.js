// One bounded snapshot, not a live view or a worker/Telegram speed claim.
const sizes = new Map(Object.entries({
  single_or_empty:'0–1 цель', '2_to_20':'2–20 целей', '21_to_100':'21–100 целей',
  '101_plus':'101+ целей', unknown:'Число целей неизвестно',
}));
const statuses = new Map(Object.entries({
  done:'Статус «Выполнено»', partial:'Частичный результат', failed:'Ошибка', cancelled:'Отменено',
  pending:'Ожидают', running:'В работе', paused:'Пауза', scheduled:'Отложены',
  waiting_approval:'Ждут подтверждения', unrecognized:'Неизвестный статус',
}));
const terminal = new Set(['done','partial','failed']);
const date = new Intl.DateTimeFormat('ru',{dateStyle:'short',timeStyle:'short'});
const digits = new Intl.NumberFormat('ru',{maximumFractionDigits:3});
const integer = n => Number.isSafeInteger(n) && n >= 0;
const utcPattern = /^(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2})(?:\.(\d{1,6}))?Z$/;
function asTime(s) {
  const parts = typeof s === 'string' ? utcPattern.exec(s) : null;
  if (!parts || parts[0] !== s) return NaN;
  const fractional = (parts[2] || '').padEnd(6,'0');
  const dt = new Date(parts[1]+'.'+fractional.slice(0,3)+'Z');
  if (!Number.isFinite(dt.valueOf()) || dt.toISOString().slice(0,19) !== parts[1]) return NaN;
  const micros = dt.valueOf() * 1000 + Number(fractional.slice(3));
  return Number.isSafeInteger(micros) ? micros : NaN;
}
function isoMicros(micros) {
  const ms = Math.floor(micros / 1000);
  const trailing = String(micros - ms * 1000).padStart(3,'0');
  return new Date(ms).toISOString().replace(/Z$/,trailing+'Z');
}
const asDict = x => x && typeof x === 'object' && !Array.isArray(x);
function phase(packet, count) {
  if (!asDict(packet) || !integer(packet.observed) || !integer(packet.unobserved)
    || packet.observed + packet.unobserved !== count) return false;
  return packet.observed === 0 ? packet.p50_ms === null && packet.p95_ms === null
    : integer(packet.p50_ms) && integer(packet.p95_ms) && packet.p50_ms <= packet.p95_ms;
}
function parse(body, {days,window}) {
  const s = body?.sample, observed = asTime(s?.observed_at);
  const start = asTime(s?.window_start), end = asTime(s?.window_end);
  const cohorts = body?.cohorts;
  const exactWindow = window
    ? start === asTime(window.start) && end === asTime(window.end)
    : [1,7,30].includes(days) && end - start === days * 86400000000;
  if (body?.ok !== true || body.version !== 1 || !asDict(s) || s.limit !== 1000
    || !exactWindow || !(start < end)
    || !(observed >= end) || !integer(s.count) || s.count > s.limit
    || !integer(s.unknown_type_count) || s.unknown_type_count > s.count
    || typeof s.truncated !== 'boolean' || (s.truncated && s.count !== s.limit)
    || !Array.isArray(cohorts) || cohorts.length > s.count)
    throw new Error('invalid timing sample');
  const keys = new Set();
  let total = s.unknown_type_count;
  for (const c of cohorts) {
    if (!asDict(c) || typeof c.type !== 'string' || !/^[a-z0-9_:-]{1,100}$/.test(c.type)
      || !sizes.has(c.size) || !statuses.has(c.status) || !integer(c.count) || !c.count
      || !phase(c.terminal_elapsed,c.count) || !phase(c.enqueue_to_claim,c.count)
      || !phase(c.claim_to_terminal,c.count) || !phase(c.recorded_schedule_to_claim,c.count)
      || !integer(c.queue_proxy_excluded) || c.queue_proxy_excluded > c.count
      || !phase(c.queue_proxy,c.count-c.queue_proxy_excluded)
      || (c.recorded_cancellation_elapsed != null && (c.status !== 'cancelled'
        || !phase(c.recorded_cancellation_elapsed,c.count)))
      || ((c.cancel_receipt_elapsed != null || c.cancel_marker_to_receipt != null)
        && (c.status !== 'cancelled' || !phase(c.cancel_receipt_elapsed,c.count)
          || !phase(c.cancel_marker_to_receipt,c.count)
          || c.cancel_receipt_elapsed.observed !== c.cancel_marker_to_receipt.observed
          || c.cancel_receipt_elapsed.observed > (c.recorded_cancellation_elapsed?.observed || 0)))
      || (!terminal.has(c.status) && c.status !== 'cancelled' && c.terminal_elapsed.observed))
      throw new Error('invalid timing cohort');
    const key=JSON.stringify([c.type,c.size,c.status]);
    if (keys.has(key)) throw new Error('duplicate timing cohort');
    keys.add(key);
    total += c.count;
  }
  if (total !== s.count) throw new Error('inconsistent timing cohort totals');
  return {s,cohorts,start,end,observed};
}
function duration(ms) {
  if (ms < 60000) return digits.format(ms / 1000)+' с';
  const seconds = Math.floor(ms / 1000);
  const minutes = Math.floor(seconds / 60);
  return minutes < 60 ? `${minutes} мин ${seconds % 60} с`
    : `${Math.floor(minutes / 60)} ч ${minutes % 60} мин`;
}
function append(host,tag,value) {
  const e = host.ownerDocument.createElement(tag);
  if (value !== undefined) e.textContent = value;
  host.append(e);
  return e;
}
function renderPhase(list,label,p,min=20) {
  append(list,'dt',label);
  const coverage = `Замеров: ${p.observed}; без замера: ${p.unobserved}.`;
  let value = coverage;
  if (p.observed) value += ' Медиана: '+duration(p.p50_ms)+'.';
  if (p.observed >= min) value += ' p95: '+duration(p.p95_ms)+'.';
  else if (p.observed) value += ` p95 требует ≥${min} замеров.`;
  append(list,'dd',value);
}
function navButton(host,label,handler) {
  const button = append(host,'button',label);
  button.type = 'button';
  button.className = 'btn btn-s';
  button.style.whiteSpace = 'normal';
  button.style.minHeight = '44px';
  button.addEventListener('click',handler);
}
export function renderOwnerOperationTiming(host,body,config) {
  const {s,cohorts,start,end,observed} = parse(body,config);
  const report = host.ownerDocument.createDocumentFragment();
  append(report,'p',`Постановка в очередь: ${date.format(start / 1000)} — ${date.format(end / 1000)} (не включая конец). Состояние на ${date.format(observed / 1000)}.`);
  append(report,'p',`Записей в выборке: ${s.count}.`);
  if (config.onBack) navButton(report,'К предыдущему интервалу',config.onBack);
  if (s.truncated) {
    append(report,'p','Показаны только 1000 последних записей за период: это не полный отчёт.');
    if (end - start > 1 && config.onSlice) {
      const midpoint = start + Math.floor((end - start) / 2);
      const mid = isoMicros(midpoint);
      // The two half-open intervals cover precisely the source interval.
      // Keep microseconds so a boundary event belongs to exactly one side.
      const middle = end - start >= 120000000 ? date.format(midpoint / 1000) : mid;
      navButton(report,'Ранняя половина · до '+middle,() =>
        config.onSlice({start:s.window_start,end:mid}));
      navButton(report,'Поздняя половина · с '+middle,() =>
        config.onSlice({start:mid,end:s.window_end}));
      append(report,'p','Каждая половина считается отдельно. Медианы и p95 половин нельзя складывать.');
    } else if (end - start <= 1) {
      append(report,'p','На этой отметке времени слишком много записей. Делить период дальше нельзя.');
    }
  }
  if (s.unknown_type_count) append(report,'p',`Без известного типа: ${s.unknown_type_count}. Их время не включено в группы.`);
  if (!cohorts.length) {
    append(report,'p',s.count ? 'Нет записей известного типа.' : 'Операций, поставленных в очередь за этот период, нет.');
    host.replaceChildren(report);
    return;
  }
  const groupLabel = append(report,'label','Тип · размер · исход');
  const picker = append(groupLabel,'select');
  picker.className = 'inp';
  picker.style.maxWidth = '100%';
  const sorted = [...cohorts].sort((a,b) => Number(b.status === 'done') - Number(a.status === 'done')
    || config.label(a.type).localeCompare(config.label(b.type),'ru'));
  sorted.forEach((c,i) => {
    const option = append(picker,'option',`${config.label(c.type)} · ${sizes.get(c.size)} · ${statuses.get(c.status)} (${c.count})`);
    option.value = String(i);
  });
  const selected = append(report,'div');
  selected.setAttribute('aria-live','polite');
  function draw() {
    const c = sorted[Number(picker.value)];
    if (!c) return;
    selected.replaceChildren();
    append(selected,'p',`Операций в группе: ${c.count}.`);
    const list = append(selected,'dl');
    if (c.status === 'done') append(selected,'p','Статус «Выполнено» сам по себе не подтверждает, что обработаны все цели.');
    if (terminal.has(c.status)) renderPhase(list,c.status === 'done'
      ? 'От очереди до записи статуса «Выполнено»' : 'От очереди до сохранённого исхода (не успех)',c.terminal_elapsed);
    else if (c.status === 'cancelled') {
      append(selected,'p',c.cancel_receipt_elapsed?.observed
        ? 'Замер показывает запись итога в базе, а не момент фактической остановки.'
        : 'Операция отменена. Момент окончательной остановки неизвестен.');
      if (c.recorded_cancellation_elapsed) renderPhase(list,'От очереди до отметки об отмене (не до остановки)',c.recorded_cancellation_elapsed);
      if (c.cancel_receipt_elapsed) {
        renderPhase(list,'От очереди до сохранения итога отмены',c.cancel_receipt_elapsed);
        renderPhase(list,'От отметки об отмене до сохранения итога',c.cancel_marker_to_receipt);
      }
    } else append(selected,'p','Этот статус не является сохранённым итогом.');
    renderPhase(list,'От очереди до зафиксированного старта',c.enqueue_to_claim);
    if (terminal.has(c.status)) renderPhase(list,'От старта до сохранённого исхода',c.claim_to_terminal);
    const details = append(selected,'details');
    append(details,'summary','Что входит в расчёт');
    append(details,'p','Старт — последнее записанное взятие в работу, не обязательно первая попытка. До старта могут входить отложенный запуск, ожидание подтверждения, паузы и повторы. После старта могут быть ожидания. Время Telegram отдельно неизвестно; отчёт не измеряет чистое время воркера и не прогнозирует срок.');
    append(details,'p','p95 — порог, в который уложились не менее 95% замеров этой группы. Сравнивайте одинаковые тип, диапазон целей и исход; внутри диапазона размеры могут отличаться. Размер берётся из сохранённого счётчика очереди, а не из исходного плана.');
    renderPhase(append(details,'dl'),'От записанного времени отложенного запуска до старта',c.recorded_schedule_to_claim);
    append(details,'p',`Не включено в оценку обычного ожидания: ${c.queue_proxy_excluded} (известная пауза, расписание, подтверждение, повтор или неясные данные).`);
    renderPhase(append(details,'dl'),'Оценка ожидания без известных исключений (не точное время готовности)',c.queue_proxy);
  }
  picker.addEventListener('change',draw);
  draw();
  host.replaceChildren(report);
}

// ── Тихие уведомления (screens/quiet_notices.js) ───────────────────────────
// Жалоба владельца 07.12.2026: «эти уведомления неудобные». На одном экране
// «Аккаунты» висели три блока предупреждений, ни один нельзя было убрать, а
// красные цифры на вкладках держались, даже когда владелец уже всё видел.
// Предупреждение, которое нельзя признать, учит его не читать.
//
// Правило одно: владелец может сказать «видел» — и уведомление замолкает,
// пока число, о котором оно говорит, не ВЫРАСТЕТ. Стало хуже — вернётся само.
// Стало лучше — порог опускается вслед за числом, чтобы новая беда после
// починки не пряталась за старым «видел».
//
// Хранится на устройстве (localStorage): это «я видел», а не настройка
// аккаунта. Без localStorage (стенды, приватный режим) всё просто показывается.
'use strict';

const QUIET_KEY = 'quiet_ack_v1';

function _quietRead() {
  try {
    const all = JSON.parse(localStorage.getItem(QUIET_KEY) || '{}');
    return all && typeof all === 'object' && !Array.isArray(all) ? all : {};
  } catch (_) { return {}; }
}

function _quietWrite(all) {
  try { localStorage.setItem(QUIET_KEY, JSON.stringify(all)); } catch (_) {}
}

// «Видел, сейчас их n».
function quietAck(key, n) {
  const all = _quietRead();
  all[key] = Math.max(0, Number(n) || 0);
  _quietWrite(all);
}

// Молчать ли о n сейчас: да, если владелец уже видел столько же или больше.
function quietHidden(key, n) {
  const num = Number(n) || 0;
  const all = _quietRead();
  if (!(key in all)) return false;
  const seen = Number(all[key]) || 0;
  if (num < seen) {
    // Стало лучше: опускаем порог, иначе новая беда после починки
    // спряталась бы за старым «видел».
    if (num) all[key] = num; else delete all[key];
    _quietWrite(all);
  }
  return num > 0 && num <= seen;
}

// ── «Часть данных не загрузилась» (аудит 22.12.2026) ────────────────────────
// Сервер глотает сбой отдельного чтения и отдаёт пустой список, чтобы экран не
// падал целиком. Без этой строки владелец видел «пусто» и считал модуль
// пустым. Ответ с таким сбоем несёт заголовок X-Infragram-Degraded; api() зовёт
// degradedNote, и мы говорим об этом не чаще раза в полминуты.
let _degradedAt = 0;
function degradedNote() {
  const now = Date.now();
  if (now - _degradedAt < 30000) return;
  _degradedAt = now;
  toast('Часть данных не загрузилась — обновите экран чуть позже');
}

// Часовой пояс устройства — серверу, один раз на пояс. Пока владелец не выбрал
// пояс в Настройках, по нему считаются тихие часы, сводки и время в боте; без
// этого у всех, кто не нажимал «Сохранить», стояла Москва. Выбор в Настройках
// сервер не перезаписывает. Тихо: сбой повторится при следующем открытии.
setTimeout(() => {
  let z = '';
  try { z = Intl.DateTimeFormat().resolvedOptions().timeZone || ''; } catch (_) { return; }
  try { if (!z || localStorage.getItem('tz_sent_v1') === z) return; } catch (_) { return; }
  api('/api/miniapp/notifications/device_tz', {method: 'POST', body: JSON.stringify({tz: z})})
    .then(() => { try { localStorage.setItem('tz_sent_v1', z); } catch (_) {} })
    .catch(() => {});
}, 5000);

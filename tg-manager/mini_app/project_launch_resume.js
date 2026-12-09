// Only an opaque read-only fingerprint survives a WebView restart.
const key = 'infragram_project_launch_receipts';
const lifetime = 10 * 60 * 1000;

function readAll() {
  try {
    const rows = JSON.parse(localStorage.getItem(key) || '[]');
    const now = Date.now();
    return Array.isArray(rows) ? rows.filter(r=>r && Number.isSafeInteger(r.projectId)
      && /^[a-f0-9]{64}$/.test(r.digest) && Number.isSafeInteger(r.until)
      && r.until > now && r.until <= now + lifetime) : [];
  } catch (_) { return []; }
}

function write(rows) {
  try {
    if (rows.length) localStorage.setItem(key, JSON.stringify(rows));
    else localStorage.removeItem(key);
  } catch (_) {}
}

export function pendingProjectLaunch(projectId) {
  const rows = readAll();
  write(rows);
  return rows.find(r=>r.projectId === projectId)?.digest;
}

export async function rememberProjectLaunch(projectId, approval, current) {
  try {
    const hash = await crypto.subtle.digest('SHA-256', new TextEncoder().encode(approval));
    if (!current()) return;
    const digest = Array.from(new Uint8Array(hash), n=>n.toString(16).padStart(2,'0')).join('');
    write([{projectId,digest,until:Date.now()+lifetime}, ...readAll().filter(r=>r.projectId !== projectId)].slice(0,12));
    return digest;
  } catch (_) { return; }
}

export function forgetProjectLaunch(projectId, digest) {
  write(readAll().filter(r=>r.projectId !== projectId || r.digest !== digest));
}

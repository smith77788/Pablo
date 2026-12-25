// ── «Схемы и экземпляры сетей»: шаблоны связок и их запущенные экземпляры ───────────────
// РАЗРЫВ. network_builder построен: шаблон сети (каналы, группы, боты и связи
// между ними), создание экземпляра по шаблону, его узлы и связи, сводка по
// числу шаблонов, экземпляров, узлов и связей. Семь ручек — и во всём
// мини-аппе ни одной кнопки: владелец не мог ни посмотреть схему, ни
// развернуть её второй раз, хотя именно повторяемость и была смыслом
// шаблона.
//
// Экран: сводка числом, список шаблонов (создать, удалить, развернуть),
// список экземпляров и состав выбранного — узлы и связи.
'use strict';

let NS_STATS = null, NS_TEMPLATES = [], NS_INSTANCES = [], NS_DETAIL = null,
    NS_LOADING = false;

const NS_TYPE_RU = {
  channel_group: 'Каналы и группы',
  bot_network: 'Сеть ботов',
  funnel: 'Воронка',
  mixed: 'Смешанная',
};

function nsTypeRu(t) { return NS_TYPE_RU[t] || String(t || 'Схема'); }

async function openNetSchemes() {
  push('s-netschemes');
  NS_DETAIL = null;
  txt('nsBody', '<div class="spin-wrap"><div class="spin"></div></div>');
  await loadNetSchemes();
}

async function loadNetSchemes() {
  if (NS_LOADING) return;
  NS_LOADING = true;
  try {
    const [stats, tpl, inst] = await Promise.all([
      api('/api/miniapp/network/stats'),
      api('/api/miniapp/network/templates'),
      api('/api/miniapp/network/instances'),
    ]);
    NS_STATS = stats || {};
    NS_TEMPLATES = listOf(tpl, 'templates');
    NS_INSTANCES = listOf(inst, 'instances');
    _nsRender();
  } catch (e) {
    txt('nsBody', errHtml(errRu(e, 'Не удалось загрузить схемы сетей'),
                          retryCall('loadNetSchemes')));
  } finally { NS_LOADING = false; }
}

async function nsOpenInstance(id) {
  txt('nsBody', '<div class="spin-wrap"><div class="spin"></div></div>');
  try {
    NS_DETAIL = await api('/api/miniapp/network/instance/' + Number(id));
    _nsRender();
  } catch (e) {
    txt('nsBody', errHtml(errRu(e, 'Не удалось открыть экземпляр'),
                          retryCall('nsOpenInstance', Number(id))));
  }
}

function nsBack() { NS_DETAIL = null; _nsRender(); }

async function nsCreateTemplate() {
  const get = id => (document.getElementById(id) || {}).value || '';
  const name = String(get('nsTplName')).trim();
  if (!name) { toast('⚠️ Назовите схему'); return; }
  try {
    const r = await api('/api/miniapp/network/template', { method: 'POST',
      body: JSON.stringify({
        name: name,
        description: String(get('nsTplDesc')).trim(),
        template_type: get('nsTplType') || 'channel_group',
      })});
    if (r && r.ok === false) throw new Error(r.error || 'Не удалось создать схему');
    toast('✅ Схема создана');
    await loadNetSchemes();
  } catch (e) { toast('⚠️ ' + errRu(e, 'Не удалось создать схему')); }
}

async function nsDeleteTemplate(id, name) {
  if (!await askConfirm(`Удалить схему «${name}»? Уже развёрнутые экземпляры останутся.`)) return;
  try {
    const r = await api('/api/miniapp/network/template/' + Number(id), { method: 'DELETE' });
    if (r && r.ok === false) throw new Error(r.error || 'Не удалось удалить');
    toast('✅ Схема удалена');
    await loadNetSchemes();
  } catch (e) { toast('⚠️ ' + errRu(e, 'Не удалось удалить схему')); }
}

async function nsDeploy(templateId, templateName) {
  const name = ((await askPrompt('Название экземпляра',
    { value: templateName + ' — 1' })) || '').trim();
  if (!name) return;
  try {
    const r = await api('/api/miniapp/network/instance', { method: 'POST',
      body: JSON.stringify({ template_id: Number(templateId), name: String(name).trim() }) });
    if (r && r.ok === false) throw new Error(r.error || 'Не удалось развернуть');
    toast('✅ Экземпляр создан');
    await loadNetSchemes();
  } catch (e) { toast('⚠️ ' + errRu(e, 'Не удалось развернуть схему')); }
}

// ── Отрисовка ───────────────────────────────────────────────────────────────
function _nsRender() {
  if (NS_DETAIL) { txt('nsBody', _nsDetail()); return; }
  txt('nsBody', _nsStats() + _nsTemplates() + _nsInstances() + _nsNewForm());
}

function _nsStats() {
  const s = NS_STATS || {};
  return UI.stats([
    // Плитка показывает ЧИСЛО: `|| 0` пропускал дальше что угодно, и список,
    // пришедший вместо счёта, печатался как «[object Object],[object Object]».
    // И отдельно — ИМЕНА полей: сервер отдаёт `total_nodes`/`total_edges`
    // (`network_builder.get_network_stats`), а экран читал `nodes`/`edges`, то
    // есть обе плитки показывали ноль при любой реальной сети. Ноль здесь не
    // «пусто», а неверное число: по нему владелец решал, что связка не
    // развернулась. Старые имена оставлены на случай, если ручку когда-то
    // приводили к ним.
    { ico: '🧩', label: 'Схемы', value: Number(s.templates) || 0 },
    { ico: '🌐', label: 'Экземпляры', value: Number(s.instances) || 0 },
    { ico: '📍', label: 'Узлы', value: Number(s.total_nodes != null ? s.total_nodes : s.nodes) || 0 },
    { ico: '🔗', label: 'Связи', value: Number(s.total_edges != null ? s.total_edges : s.edges) || 0 },
  ]);
}

function _nsTemplates() {
  if (!NS_TEMPLATES.length) {
    return '<div class="sec">🧩 Схемы</div>' + empty('🧩', 'Схем пока нет',
      'Схема — это повторяемая связка каналов, групп и ботов. Создайте её ниже, а потом разворачивайте сколько нужно.');
  }
  return '<div class="sec">🧩 Схемы — ' + num(NS_TEMPLATES.length) + '</div><div class="lst">' +
    NS_TEMPLATES.map(t => {
      const nodes = Array.isArray(t.nodes) ? t.nodes.length : null;
      const sub = [nsTypeRu(t.template_type), nodes === null ? '' : num(nodes) + ' узл.',
                   t.created_at ? ago(t.created_at) : ''].filter(Boolean).join(' · ');
      return `<div class="li" style="display:block;padding:11px 14px">
        <div style="display:flex;align-items:center;gap:10px">
          <div class="ava">🧩</div>
          <div class="li-body">
            <div class="li-name">${esc(String(t.name || 'Без названия'))}</div>
            <div class="li-sub">${esc(sub)}</div>
          </div>
        </div>
        ${t.description ? `<div style="font-size:var(--fs-sm);color:var(--hint);margin-top:6px">${esc(String(t.description))}</div>` : ''}
        <div style="display:flex;gap:8px;margin-top:8px">
          <button class="btn btn-p" style="padding:6px 10px;font-size:var(--fs-sm)" onclick="nsDeploy(${Number(t.id)},'${escJs(String(t.name || ''))}')">Развернуть</button>
          <button class="btn btn-s" style="padding:6px 10px;font-size:var(--fs-sm)" onclick="nsDeleteTemplate(${Number(t.id)},'${escJs(String(t.name || ''))}')">Удалить</button>
        </div>
      </div>`;
    }).join('') + '</div>';
}

function _nsInstances() {
  if (!NS_INSTANCES.length) return '';
  return '<div class="sec">🌐 Экземпляры — ' + num(NS_INSTANCES.length) + '</div><div class="lst">' +
    NS_INSTANCES.map(i => {
      const sub = [i.template_name ? 'по схеме «' + i.template_name + '»' : '',
                   i.status ? String(i.status) : '',
                   i.created_at ? ago(i.created_at) : ''].filter(Boolean).join(' · ');
      return `<div class="li" role="button" tabindex="0" onclick="nsOpenInstance(${Number(i.id)})">
        <div class="ava">🌐</div>
        <div class="li-body"><div class="li-name">${esc(String(i.name || ('Экземпляр #' + i.id)))}</div>
        <div class="li-sub">${esc(sub)}</div></div><span class="chev">›</span>
      </div>`;
    }).join('') + '</div>';
}

function _nsNewForm() {
  const types = Object.keys(NS_TYPE_RU);
  return `<details class="card" style="margin:12px 16px;padding:12px">
    <summary style="font-weight:600;cursor:pointer">➕ Новая схема</summary>
    <div style="margin-top:10px;display:flex;flex-direction:column;gap:8px">
      <input id="nsTplName" class="inp" placeholder="Название: «Канал + чат + бот»" maxlength="120">
      <select id="nsTplType" class="inp">${types.map(t => `<option value="${esc(t)}">${esc(nsTypeRu(t))}</option>`).join('')}</select>
      <textarea id="nsTplDesc" class="inp" rows="2" placeholder="Для чего эта схема" maxlength="600"></textarea>
      <button class="btn btn-p" onclick="nsCreateTemplate()">Создать схему</button>
      <div style="font-size:var(--fs-sm);color:var(--hint)">Узлы и связи добавляются после создания — на экране самого экземпляра.</div>
    </div>
  </details>`;
}

function _nsDetail() {
  const d = NS_DETAIL || {};
  const inst = d.instance || d;
  const nodes = listOf(d, 'nodes'), edges = listOf(d, 'edges');
  let h = `<div class="card" style="margin:12px 16px;padding:12px">
    <div style="font-weight:600">${esc(String(inst.name || ('Экземпляр #' + (inst.id || ''))))}</div>
    <div style="font-size:var(--fs-md);color:var(--hint);margin-top:4px">${esc([inst.status || '', inst.created_at ? ago(inst.created_at) : ''].filter(Boolean).join(' · '))}</div>
    <button class="btn btn-s" style="margin-top:10px" onclick="nsBack()">◀️ К списку</button>
  </div>`;
  h += '<div class="sec">📍 Узлы' + (nodes.length ? ' — ' + num(nodes.length) : '') + '</div>';
  h += nodes.length ? '<div class="lst">' + nodes.map(n =>
    `<div class="li"><div class="ava">📍</div><div class="li-body">
      <div class="li-name">${esc(String(n.title || n.name || n.node_type || ('Узел #' + n.id)))}</div>
      <div class="li-sub">${esc([n.node_type || '', n.status || '', n.external_id ? String(n.external_id) : ''].filter(Boolean).join(' · '))}</div>
    </div></div>`).join('') + '</div>'
    : '<div style="font-size:var(--fs-md);color:var(--hint);padding:0 16px">Узлов пока нет: экземпляр создан, но ресурсы к нему не привязаны.</div>';
  h += '<div class="sec">🔗 Связи' + (edges.length ? ' — ' + num(edges.length) : '') + '</div>';
  h += edges.length ? '<div class="lst">' + edges.map(e =>
    `<div class="li"><div class="ava">🔗</div><div class="li-body">
      <div class="li-name">${esc(String(e.edge_type || 'связь'))}</div>
      <div class="li-sub">${esc(String(e.from_node_id || '?') + ' → ' + String(e.to_node_id || '?'))}</div>
    </div></div>`).join('') + '</div>'
    : '<div style="font-size:var(--fs-md);color:var(--hint);padding:0 16px 12px">Связей пока нет.</div>';
  return h;
}

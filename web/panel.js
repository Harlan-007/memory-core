const $ = s => document.querySelector(s);
const $$ = s => [...document.querySelectorAll(s)];

async function api(path, opts) {
  opts = opts || {};
  const r = await fetch(path, {
    method: opts.method || 'GET',
    headers: opts.body ? { 'Content-Type': 'application/json' } : {},
    body: opts.body ? JSON.stringify(opts.body) : undefined,
  });
  return r.json();
}

function el(tag, cls, text) {
  const e = document.createElement(tag);
  if (cls) e.className = cls;
  if (text != null) e.textContent = text;
  return e;
}

function btn(label, fn) {
  const b = el('button', 'mini', label);
  b.type = 'button';
  b.addEventListener('click', fn);
  return b;
}

function statusBadge(s) {
  return el('span', 'badge badge-' + s, s);
}

const PAGES = {
  overview: { title: '总览', load: loadOverview },
  recall: { title: '检索', load: function(){} },
  entries: { title: '条目', load: loadEntries },
  entities: { title: '实体图谱', load: loadEntities },
  marks: { title: '纠错标记', load: loadMarks },
  dream: { title: '做梦报告', load: function(){} },
  maintenance: { title: '维护与导出', load: function(){} },
};

function goto(page) {
  $$('#panel-nav button').forEach(function(b) { b.classList.toggle('active', b.dataset.page === page); });
  $$('.page').forEach(function(p) { p.hidden = p.id !== 'page-' + page; });
  $('#page-title').textContent = PAGES[page].title;
  (PAGES[page].load || function() {})();
}

// ---- 总览 ----
async function loadOverview() {
  try {
    const r = await Promise.all([api('/status'), api('/graph?view=entities')]);
    const status = r[0], entities = r[1];
    const metrics = [
      ['原话', status.messages], ['条目', status.entries], ['文档', status.documents],
      ['修订版本', status.entry_revisions], ['纠错标记', status.marks],
      ['实体', entities.entities.length], ['实体链接', status.entity_links],
    ];
    $('#overview-metrics').replaceChildren(...metrics.map(function(kv) {
      const d = el('div', 'metric');
      d.append(el('dt', '', kv[0]), el('dd', '', String(kv[1])));
      return d;
    }));
  } catch (e) {
    $('#overview-metrics').replaceChildren(el('p', 'note', '读取失败：' + e.message));
  }
}

// ---- 检索 ----
function recallItem(title, meta, body) {
  const c = el('div', 'recall-item');
  const h = el('div', 'recall-head');
  h.append(el('strong', '', title));
  if (meta) h.append(el('small', '', meta));
  c.append(h);
  if (body) c.append(el('div', 'recall-body', body));
  return c;
}

async function runRecall() {
  const query = $('#recall-query').value.trim();
  if (!query) return;
  const limit = +$('#recall-limit').value;
  const box = $('#recall-result');
  box.replaceChildren(el('p', 'note', '检索中…'));
  const r = await api('/recall', { method: 'POST', body: { query: query, limit: limit } });
  box.replaceChildren();
  const entries = r.entries || [], msgs = r.messages || [], marks = r.marks || [];
  if (!entries.length && !msgs.length && !marks.length) { box.append(el('p', 'note', '没有匹配的记忆。')); return; }
  if (entries.length) {
    box.append(el('h3', 'section-title', '事实条目'));
    for (const e of entries) box.append(recallItem(e.content, '能量 ' + e.energy + ' · 相似度 ' + e.sim + ' · ' + (e.tag || '无领域') + ' · ' + e.status, null));
  }
  if (msgs.length) {
    box.append(el('h3', 'section-title', '原话记录'));
    for (const m of msgs) box.append(recallItem(m.content, (m.role || 'manual') + ' · ' + (m.created_at || ''), null));
  }
  if (marks.length) {
    box.append(el('h3', 'section-title', '纠错标记'));
    for (const k of marks) box.append(recallItem(k.mark_type + ' · ' + k.target_type + ' #' + k.target_id, k.reason || '', k.correction || ''));
  }
}

// ---- 条目 ----
async function loadEntries() { await renderEntryList(); }

async function renderEntryList() {
  const box = $('#entry-list');
  box.replaceChildren(el('p', 'note', '读取中…'));
  const r = await api('/facts?limit=1000');
  if (!r.facts || !r.facts.length) { box.replaceChildren(el('p', 'note', '暂无条目，先用上方表单新建。')); return; }
  box.replaceChildren(...r.facts.map(entryItem));
}

function entryItem(e) {
  const c = el('article', 'entry-item');
  const head = el('div', 'entry-head');
  head.append(el('strong', '', e.content));
  head.append(statusBadge(e.status));
  c.append(head);
  c.append(el('div', 'entry-meta', '#' + e.id + ' · ' + (e.tag || '无领域') + ' · 能量 ' + (e.energy == null ? 0.5 : e.energy).toFixed(2) + ' · ' + (e.type || 'fact') + ' · 重要度 ' + (e.importance || 0)));
  const actions = el('div', 'entry-actions');
  if (e.status === 'draft') actions.append(btn('定稿', function() { finalizeEntry(e.id); }));
  if (e.status !== 'void') actions.append(btn('作废', function() { voidEntry(e.id); }));
  if (e.status !== 'void') actions.append(btn('编辑', function() { editEntry(e); }));
  actions.append(btn('历史', function() { showHistory(e.id); }));
  c.append(actions);
  return c;
}

async function finalizeEntry(id) { const r = await api('/memory', { method: 'POST', body: { action: 'finalize', entry_id: id } }); if (r.ok) renderEntryList(); }
async function voidEntry(id) { const r = await api('/memory', { method: 'POST', body: { action: 'void', entry_id: id } }); if (r.ok) renderEntryList(); }

async function editEntry(e) {
  const content = prompt('编辑条目内容：', e.content);
  if (content == null) return;
  const reason = prompt('修改原因（留痕）：', 'manual edit') || 'manual edit';
  const r = await api('/memory', { method: 'POST', body: { action: 'update', entry_id: e.id, content: content, reason: reason } });
  if (r.ok) renderEntryList();
}

async function showHistory(id) {
  const r = await api('/memory', { method: 'POST', body: { action: 'history', entry_id: id } });
  const box = $('#history-content');
  box.replaceChildren(...(r.history || []).map(function(h) {
    const d = el('div', 'history-item');
    d.append(el('div', 'history-meta', 'v' + h.version + ' · ' + (h.changed_at || '') + ' · ' + (h.reason || '')));
    d.append(el('p', '', h.content));
    return d;
  }));
  $('#history-dialog').showModal();
}

// ---- 实体 ----
async function loadEntities() { await Promise.all([renderEntityList(), renderEntityGraph()]); }

async function renderEntityList() {
  const box = $('#entity-list');
  const r = await api('/graph?view=entities');
  if (!r.entities || !r.entities.length) { box.replaceChildren(el('p', 'note', '暂无实体，先定稿条目并重建图谱。')); return; }
  box.replaceChildren(...r.entities.map(function(en) {
    const b = el('button', 'entity-row');
    b.type = 'button';
    b.append(el('strong', '', en.name), el('small', '', (en.class || '未分类') + ' · ' + en.n_entries + ' 条'));
    b.addEventListener('click', function() { showTimeline(en.name); });
    return b;
  }));
}

async function showTimeline(name) {
  const box = $('#entity-timeline');
  box.replaceChildren(el('p', 'note', '读取中…'));
  const r = await api('/graph?view=timeline&name=' + encodeURIComponent(name));
  if (!r.found) { box.replaceChildren(el('p', 'note', '实体未找到。')); return; }
  box.replaceChildren();
  box.append(el('div', 'timeline-head', r.entity + '（' + (r.class || '未分类') + '）· ' + (r.first_seen || '') + ' → ' + (r.last_seen || '')));
  for (const t of r.timeline || []) {
    const d = el('div', 'timeline-item');
    d.append(el('small', '', '#' + t.entry_id + ' · ' + (t.seen_at || '') + ' · ' + (t.tag || '')));
    d.append(el('p', '', t.content));
    box.append(d);
  }
}

async function renderEntityGraph() {
  const box = $('#entity-graph');
  const r = await api('/graph?view=entity_graph');
  if (!r.edges || !r.edges.length) { box.replaceChildren(el('p', 'note', '暂无共现边。')); return; }
  box.replaceChildren(...r.edges.map(function(e) {
    const d = el('div', 'edge-row');
    d.append(el('span', '', e.a), el('b', '', '×' + e.weight), el('span', '', e.b));
    return d;
  }));
}

// ---- 标记 ----
async function loadMarks() { await renderMarkList(); }

async function renderMarkList() {
  const box = $('#mark-list');
  const r = await api('/graph?view=graph');
  const marks = r.marks || [];
  if (!marks.length) { box.replaceChildren(el('p', 'note', '暂无标记。')); return; }
  box.replaceChildren(...marks.map(function(k) {
    const d = el('div', 'mark-item');
    const head = el('div', 'mark-head');
    head.append(el('strong', '', k.mark_type + ' · ' + k.target_type + ' #' + k.target_id));
    head.append(btn('撤销', function() { deleteMark(k.id); }));
    d.append(head);
    if (k.reason) d.append(el('p', '', '原因：' + k.reason));
    if (k.correction) d.append(el('p', '', '更正：' + k.correction));
    if (k.created_at) d.append(el('small', '', k.created_at));
    return d;
  }));
}

async function deleteMark(id) { const r = await api('/feedback', { method: 'POST', body: { action: 'delete_mark', mark_id: id } }); if (r.ok) renderMarkList(); }

// ---- 做梦 ----
async function runDream() {
  const box = $('#dream-result');
  box.replaceChildren(el('p', 'note', '正在做梦…'));
  const r = await api('/report?view=dream');
  box.replaceChildren();
  const secs = [
    ['orphans', '待归并原话'],
    ['merges', '相似可合并'],
    ['salients', '高信息量条目'],
    ['zombies', '僵尸记忆'],
  ];
  for (const s of secs) {
    const key = s[0], label = s[1];
    box.append(el('h3', 'section-title', label));
    const list = r[key] || [];
    if (!list.length) { box.append(el('p', 'note', '无。')); continue; }
    if (key === 'orphans') {
      for (const o of list) box.append(recallItem(o.content, '#' + o.id + ' · ' + (o.role || '') + ' · ' + (o.created_at || ''), null));
    } else if (key === 'merges') {
      for (const m of list) box.append(recallItem('#' + m.a + ' ↔ #' + m.b + '（相似度 ' + m.sim + '）', m.a_content + ' …', m.b_content + ' …'));
    } else {
      for (const x of list) box.append(recallItem(x.content, '#' + x.id + ' · 能量 ' + x.energy, null));
    }
  }
}

// ---- 维护 ----
async function maintenanceAction(btnEl, path, label, body) {
  btnEl.disabled = true;
  const log = $('#maintenance-log');
  log.textContent = label + '…';
  try {
    const r = await api(path, { method: 'POST', body: body || {} });
    log.textContent = label + ' 完成：' + JSON.stringify(r);
  } catch (e) {
    log.textContent = label + ' 失败：' + e.message;
  }
  btnEl.disabled = false;
}

async function downloadFile(path, filename, label) {
  const log = $('#maintenance-log');
  log.textContent = label + '…';
  try {
    const r = await api(path);
    let text = '';
    if (typeof r === 'string') text = r;
    else if (r && r.markdown) text = r.markdown;
    else text = JSON.stringify(r);
    const blob = new Blob([text], { type: 'text/plain;charset=utf-8' });
    const a = document.createElement('a');
    a.href = URL.createObjectURL(blob);
    a.download = filename;
    a.click();
    URL.revokeObjectURL(a.href);
    log.textContent = label + ' 完成（已下载 ' + filename + '）';
  } catch (e) {
    log.textContent = label + ' 失败：' + e.message;
  }
}

// ---- 绑定 ----
function bind() {
  $$('#panel-nav button').forEach(function(b) { b.addEventListener('click', function() { goto(b.dataset.page); }); });
  $$('[data-goto]').forEach(function(b) { b.addEventListener('click', function() { goto(b.dataset.goto); }); });
  $('#recall-form').addEventListener('submit', function(e) { e.preventDefault(); runRecall(); });
  $('#entry-form').addEventListener('submit', async function(e) {
    e.preventDefault();
    const content = $('#entry-content').value.trim();
    if (!content) return;
    const tag = $('#entry-tag').value.trim();
    const status = $('#entry-status').value;
    const mids = $('#entry-mids').value.split(/[,，\s]+/).map(function(s) { return parseInt(s, 10); }).filter(function(n) { return !isNaN(n); });
    const r = await api('/memory', { method: 'POST', body: { action: 'add', content: content, tag: tag, status: status, message_ids: mids } });
    if (r.ok) { $('#entry-form').reset(); renderEntryList(); }
  });
  $('#entry-reload').addEventListener('click', renderEntryList);
  $('#entity-reload').addEventListener('click', renderEntityList);
  $('#mark-form').addEventListener('submit', async function(e) {
    e.preventDefault();
    const body = {
      target_type: $('#mark-type').value,
      target_id: +$('#mark-target-id').value,
      mark_type: $('#mark-mark').value,
      reason: $('#mark-reason').value.trim(),
      correction: $('#mark-correction').value.trim(),
    };
    const r = await api('/feedback', { method: 'POST', body: Object.assign({ action: 'mark' }, body) });
    if (r.ok) { $('#mark-form').reset(); renderMarkList(); }
  });
  $('#mark-reload').addEventListener('click', renderMarkList);
  $('#dream-run').addEventListener('click', runDream);
  $('#history-close').addEventListener('click', function() { $('#history-dialog').close(); });
  $('#reindex-btn').addEventListener('click', function(e) { maintenanceAction(e.target, '/memory', '重建向量索引', { action: 'reindex' }); });
  $('#graphbuild-btn').addEventListener('click', function(e) { maintenanceAction(e.target, '/memory', '重建实体图谱', { action: 'build_graph' }); });
  $('#export-md-btn').addEventListener('click', function(e) { downloadFile('/export', 'memory-export.md', '导出 Markdown'); });
  $('#export-3d-btn').addEventListener('click', function(e) { downloadFile('/export?view=3d', 'memory-3d.html', '导出 3D HTML'); });
}

bind();
goto('overview');
/* The Data model page: what NeoCortex inferred from a warehouse and its instrumentation code.
   Loaded after admin.js. All dynamic text goes through esc() before it is placed into HTML. */
PAGES.splice(PAGES.findIndex(p => p[0] === 'dictionary') + 1, 0, ['model', 'Data model', 'edit_dictionary', 'network']);

let DM = null;       // { info, wid, data, tab, filter }
let DM_TIMER = null;
const DM_KIND = { entity: 'Entity', subtype: 'Subtype', link: 'Link', events: 'Events' };
const CONF = { High: 'ok', Medium: 'info', Low: 'warn' };
const STATE = { both: ['In code and data', 'ok'], data_only: ['No code found', 'warn'], code_only: ['Not seen in data', 'gray'] };
const reviewPill = (s) => pill(s, s === 'Approved' ? 'ok' : s === 'Rejected' ? 'bad' : 'warn');

ROUTES.model = async () => {
  const info = await api('/api/admin/model');
  const keep = DM && info.warehouses.find(w => w.id === DM.wid);
  const pick = keep || info.warehouses.find(w => w.run) || info.warehouses.find(w => w.primary) || info.warehouses[0];
  DM = { info, wid: pick ? pick.id : null, data: null, tab: keep ? DM.tab : 'map', filter: '' };
  if (!pick) {
    $('#page').innerHTML = head('Data model', 'What NeoCortex understands about your data.') +
      `<div class="panel empty">No warehouse is connected yet.<br><br>${info.can_connect ? '<a class="btn primary" href="#connectors">Connect a warehouse</a>' : 'Ask an admin to connect one.'}
       <br><br><span class="sub2">To try it first, add the ACME insurance demo warehouse under Connectors.</span></div>`;
    return;
  }
  await dmLoad();
};

async function dmLoad() {
  DM.data = await api(`/api/admin/model/${DM.wid}`);
  dmDraw();
  dmWatch();
}

const dmHere = () => (location.hash.slice(1) === 'model') && DM && DM.data;
function dmWatch() {
  clearTimeout(DM_TIMER);
  if (DM.data?.run?.status !== 'running') return;
  DM_TIMER = setTimeout(async () => {
    if (!dmHere()) return;
    const wid = DM.wid;
    try {
      const d = await api(`/api/admin/model/${wid}`);
      if (!dmHere() || DM.wid !== wid) return;
      const still = d.run?.status === 'running';
      DM.data = d;
      if (still) { const m = $('#dm-progress'); if (m) m.textContent = d.run.message; }
      else { DM.info = await api('/api/admin/model'); dmDraw(); toast(d.run.status === 'done' ? 'Data model is ready' : d.run.message, d.run.status !== 'done'); }
    } catch (e) { /* try again on the next tick */ }
    dmWatch();
  }, 1200);
}

function dmCode(wh) {
  const i = DM.info, on = i.repositories.filter(r => r.enabled);
  const manage = i.can_connect ? '<a href="#connectors">Manage</a>' : '';
  if (on.length) {
    const blocked = i.cloud_mode ? on.filter(r => !r.cloud_ok) : [];
    return `<div class="noteok">Event meaning comes from the code in <b>${on.map(r => esc(r.repo || r.name)).join(', ')}</b> (read only). ${manage}</div>` +
      (blocked.length ? `<div class="notewarn">${blocked.map(r => esc(r.repo || r.name)).join(', ')} is not approved for the cloud model, so its events are described by simple rules. ${manage}</div>` : '');
  }
  const sample = wh.sample_code ? 'This demo uses a bundled sample app until you connect a repository. ' : '';
  return `<div class="panel dm-code"><div><h2>Connect your code to explain events</h2>
    <p class="mut">${sample}Give NeoCortex read-only access to the GitHub repository that tracks your page visits and clicks. It reads the code around each tracking call to work out what the event means. It never writes to the repository or runs the code.</p></div>
    ${i.can_connect ? '<button class="btn primary" id="dm-github">Connect GitHub</button>' : '<span class="sub2">Ask an admin to connect it.</span>'}</div>`;
}

function dmDraw() {
  const d = DM.data, run = d.run, wh = DM.info.warehouses.find(w => w.id === DM.wid);
  const running = run?.status === 'running';
  const sum = run?.summary || {};
  const open = d.questions.length;
  const tabs = [['map', 'Map'], ['entities', `Entities (${d.tables.length})`], ['relationships', `Relationships (${d.relationships.length})`],
    ['events', `Events (${d.events.length})`], ['metrics', `Metrics (${d.metrics.length})`], ['questions', `Open questions (${open})`]];
  $('#page').innerHTML = head('Data model', 'What NeoCortex understands about your data. Your data stays in the warehouse and is queried live. Everything inferred is a draft until you approve it.',
    `<button class="btn primary" id="dm-infer" ${running || !wh.enabled ? 'disabled' : ''}>${d.tables.length ? 'Infer again' : 'Infer data model'}</button>`) +
    `<div class="toolbar"><label class="fld">Warehouse<select id="dm-wh">${DM.info.warehouses.map(w => `<option value="${esc(w.id)}" ${w.id === DM.wid ? 'selected' : ''}>${esc(w.name)}${w.enabled ? '' : ' (disabled)'}</option>`).join('')}</select></label>
      <div class="grow"></div><span class="sub2">${run?.finished_at ? `Inferred ${esc(ago(run.finished_at))} by ${esc(run.by)}` : ''}</span></div>` +
    dmCode(wh) +
    (running ? `<div class="note"><b>Inferring…</b> <span id="dm-progress">${esc(run.message)}</span></div>` : '') +
    (run?.status === 'failed' ? `<div class="notebad">${esc(run.message)}</div>` : '') +
    (run?.status === 'done' && sum.notes?.length ? `<div class="note">${sum.notes.map(esc).join('<br>')}</div>` : '') +
    (d.tables.length ? `<div class="tabstrip" role="tablist">${tabs.map(([k, l]) => `<button role="tab" data-tab="${k}" class="${DM.tab === k ? 'on' : ''}">${esc(l)}</button>`).join('')}</div><div id="dm-body"></div>`
      : running ? '' : `<div class="panel empty">Nothing inferred yet. NeoCortex will read the ${wh.tables_in_scope} tables shared with it, work out keys and joins, explain the events and propose metrics.
          ${wh.tables_in_scope ? '' : '<br><br><a class="btn" href="#dictionary">Choose which tables it may read</a>'}</div>`);
  $('#dm-wh').onchange = async (e) => { DM.wid = e.target.value; DM.tab = 'map'; DM.filter = ''; clearTimeout(DM_TIMER); $('#page').innerHTML = '<p class="mut">Loading…</p>'; await dmLoad(); };
  $('#dm-infer').onclick = (e) => busy(e.currentTarget, 'Starting…', async () => { await api(`/api/admin/model/${DM.wid}/infer`, { method: 'POST' }); await dmLoad(); });
  $('#dm-github') && ($('#dm-github').onclick = dmGithubForm);
  $$('.tabstrip [data-tab]').forEach(b => b.onclick = () => { DM.tab = b.dataset.tab; DM.filter = ''; dmDraw(); });
  if ($('#dm-body')) ({ map: dmMap, entities: dmEntities, relationships: dmRelationships, events: dmEvents, metrics: dmMetrics, questions: dmQuestions })[DM.tab]($('#dm-body'));
}

/* ---------------------------------------------------------------- connect GitHub */
function dmGithubForm() {
  const body = `<div class="formgrid">
    <div class="note">Create a <b>fine-grained personal access token</b> in GitHub: Settings, Developer settings, Fine-grained tokens. Choose only this repository and give it <b>Contents: Read-only</b>. A public repository needs no token.</div>
    <label class="fld">Repository *<input id="gh-repo" placeholder="owner/name" autocomplete="off"></label>
    <label class="fld">Branch<input id="gh-branch" placeholder="Default branch" autocomplete="off"></label>
    <label class="fld">Access token<input id="gh-token" type="password" autocomplete="new-password"><span class="help">Encrypted when saved and never shown again.</span></label>
    ${DM.info.cloud_mode ? `<label class="sw"><input type="checkbox" id="gh-cloud"> Allow short code snippets around tracking calls to be sent to the model provider, to explain events in plain language. Likely secrets and personal data are removed first.</label>` : ''}
    <div class="formerr" id="gh-err" role="alert"></div>
    <div class="btnrow"><button class="btn primary" id="gh-save">Connect read-only</button><button class="btn" data-act="close">Cancel</button></div></div>`;
  openDrawer(frame('Connect GitHub', 'Read-only access to your instrumentation code', [], '', body));
  $('#gh-save').onclick = (e) => busy(e.currentTarget, 'Checking access…', async () => {
    $('#gh-err').textContent = '';
    let rec = null;
    try {
      const repo = $('#gh-repo').value.trim();
      const values = { repo, branch: $('#gh-branch').value.trim(), token: $('#gh-token').value };
      rec = await api('/api/admin/connectors', { method: 'POST', body: { kind: 'github', name: (repo || 'GitHub').slice(-80), values, access_mode: 'manual' } });
      const t = await api(`/api/admin/connectors/${rec.id}/test`, { method: 'POST' });
      if (!t.ok) throw new Error(t.detail);
      if ($('#gh-cloud')?.checked) await api(`/api/admin/connectors/${rec.id}/cloud-approval`, { method: 'POST', body: { approved: true, accept_terms: true } });
      closeDrawer(true); toast('Repository connected. Infer again to explain your events.'); DM.info = await api('/api/admin/model'); dmDraw();
    } catch (x) {
      if (rec) await api(`/api/admin/connectors/${rec.id}`, { method: 'DELETE' }).catch(() => {});   // keep nothing that does not work
      $('#gh-err').textContent = x.message;
    }
  });
}

/* ---------------------------------------------------------------- map */
// Tables are placed in columns by how far they are from the tables everything points to, so joins read left to right.
function dmLayout(tables, joins) {
  const names = tables.map(t => t.table), out = {}, near = {};
  names.forEach(n => { out[n] = []; near[n] = []; });
  joins.filter(j => j.status !== 'Rejected' && j.from_table !== j.to_table && out[j.from_table] && out[j.to_table]).forEach(j => {
    out[j.from_table].push(j.to_table); near[j.from_table].push(j.to_table); near[j.to_table].push(j.from_table);
  });
  const depth = {}, seen = new Set();
  const walk = (n) => { if (n in depth) return depth[n]; if (seen.has(n)) return 0; seen.add(n); const d = out[n].length ? 1 + Math.max(...out[n].map(walk)) : 0; seen.delete(n); return depth[n] = d; };
  names.forEach(walk);
  const linked = names.filter(n => near[n].length), alone = names.filter(n => !near[n].length);
  const max = Math.max(0, ...linked.map(n => depth[n]));
  const cols = Array.from({ length: max + 1 }, () => []);
  linked.forEach(n => cols[max - depth[n]].push(n));
  const y = {};
  cols.forEach(c => c.forEach((n, i) => y[n] = i));
  for (let pass = 0; pass < 6; pass++) {       // order each column by the average place of its neighbours
    (pass % 2 ? [...cols].reverse() : cols).forEach(c => {
      const at = n => near[n].reduce((s, m) => s + y[m], 0) / near[n].length;
      c.sort((a, b) => at(a) - at(b) || a.localeCompare(b));
      c.forEach((n, i) => y[n] = i);
    });
  }
  return { cols: cols.filter(c => c.length), alone, near };
}

function dmMap(el) {
  const d = DM.data, W = 196, H = 44, GX = 74, GY = 14;
  const { cols, alone, near } = dmLayout(d.tables, d.relationships);
  const tall = Math.max(1, ...cols.map(c => c.length));
  const pos = {};
  cols.forEach((c, x) => c.forEach((n, i) => pos[n] = { x: 10 + x * (W + GX), y: 10 + i * (H + GY) + (tall - c.length) * (H + GY) / 2 }));
  const perRow = Math.max(4, cols.length);
  let bottom = cols.length ? 10 + tall * (H + GY) : 0;
  const labelY = bottom + 18;
  if (alone.length) {
    bottom += 30;
    alone.forEach((n, i) => pos[n] = { x: 10 + (i % perRow) * (W + 14), y: bottom + Math.floor(i / perRow) * (H + GY) });
    bottom += Math.ceil(alone.length / perRow) * (H + GY);
  }
  const width = Math.max(10 + cols.length * (W + GX) - GX + 10, alone.length ? 10 + Math.min(alone.length, perRow) * (W + 14) : 0);
  const edges = d.relationships.filter(j => j.status !== 'Rejected' && pos[j.from_table] && pos[j.to_table]).map(j => {
    const a = pos[j.from_table], b = pos[j.to_table];
    const cls = `dm-edge ${j.status === 'Approved' || j.confidence === 'High' ? 'sure' : j.confidence === 'Low' ? 'weak' : ''}`;
    let path;
    if (j.from_table === j.to_table) path = `M${a.x + W - 30},${a.y} c 10,-22 50,-4 30,16`;
    else {
      const right = b.x >= a.x, x1 = a.x + (right ? W : 0), x2 = b.x + (right ? 0 : W), bend = Math.max(36, Math.abs(x2 - x1) / 2);
      path = `M${x1},${a.y + H / 2} C${x1 + (right ? bend : -bend)},${a.y + H / 2} ${x2 + (right ? -bend : bend)},${b.y + H / 2} ${x2},${b.y + H / 2}`;
    }
    return `<path class="${cls}" data-a="${esc(j.from_table)}" data-b="${esc(j.to_table)}" d="${path}" marker-end="url(#dm-arrow)"><title>${esc(`${j.from_table}.${j.from_column} → ${j.to_table}.${j.to_column} (${j.cardinality}, ${j.confidence} confidence)`)}</title></path>`;
  }).join('');
  const clip = (s) => s.length > 26 ? s.slice(0, 25) + '…' : s;
  const nodes = d.tables.map(t => { const p = pos[t.table]; return p ? `<g class="dm-node ${esc(t.kind)}" data-t="${esc(t.table)}" tabindex="0" role="button" transform="translate(${p.x},${p.y})">
      <rect width="${W}" height="${H}" rx="9"></rect><text x="11" y="19" class="n">${esc(clip(t.table))}</text>
      <text x="11" y="35" class="s">${esc(DM_KIND[t.kind])} · ${t.row_count == null ? '?' : fmt(t.row_count)} rows</text><title>${esc(t.grain)}</title></g>` : ''; }).join('');
  el.innerHTML = `<p class="sub2">An arrow points from a table to the table it refers to. Solid lines are declared, approved or well supported; dashed lines are weak guesses. Select a table for its columns.</p>
    <div class="dm-map"><svg width="${width}" height="${bottom + 10}" viewBox="0 0 ${width} ${bottom + 10}">
      <defs><marker id="dm-arrow" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="7" markerHeight="7" orient="auto"><path d="M0,0 L10,5 L0,10 z"></path></marker></defs>
      ${edges}${alone.length ? `<text x="10" y="${labelY}" class="dm-alone">Not joined to any table</text>` : ''}${nodes}</svg></div>`;
  const svg = $('svg', el);
  const light = (name) => {
    svg.classList.toggle('focus', !!name);
    $$('.dm-node', svg).forEach(g => g.classList.toggle('lit', g.dataset.t === name || (near[name] || []).includes(g.dataset.t)));
    $$('.dm-edge', svg).forEach(p => p.classList.toggle('lit', p.dataset.a === name || p.dataset.b === name));
  };
  $$('.dm-node', svg).forEach(g => {
    g.onmouseenter = g.onfocus = () => light(g.dataset.t);
    g.onmouseleave = g.onblur = () => light(null);
    g.onclick = () => dmEntity(g.dataset.t);
    g.onkeydown = (e) => e.key === 'Enter' && dmEntity(g.dataset.t);
  });
}

/* ---------------------------------------------------------------- entities */
function dmSearch(el, items, text, row, table, empty) {
  el.innerHTML = `<div class="toolbar"><label class="fld grow">Filter<input id="dm-q" value="${esc(DM.filter)}" autocomplete="off"></label></div><div id="dm-rows"></div>`;
  const draw = () => {
    const q = DM.filter.toLowerCase(), hit = items.filter(x => text(x).toLowerCase().includes(q));
    $('#dm-rows').innerHTML = hit.length ? `<div class="tblwrap"><table class="dt">${table}${hit.map(row).join('')}</table></div>` : `<div class="panel empty">${empty}</div>`;
  };
  $('#dm-q').oninput = (e) => { DM.filter = e.target.value; draw(); el.dispatchEvent(new Event('drawn')); };
  el.addEventListener('drawn', () => el.wire && el.wire());
  draw();
}

function dmEntities(el) {
  el.wire = () => $$('tr[data-t]', el).forEach(r => { r.onclick = () => dmEntity(r.dataset.t); r.onkeydown = (e) => e.key === 'Enter' && dmEntity(r.dataset.t); });
  dmSearch(el, DM.data.tables, t => `${t.table} ${t.entity} ${t.description}`, t => `<tr class="click" data-t="${esc(t.table)}" tabindex="0">
      <td><b>${esc(t.entity)}</b><div class="sub2 mono">${esc(t.table)}</div></td><td>${esc(DM_KIND[t.kind])}</td><td class="desc">${esc(t.grain)}</td>
      <td>${t.primary_key.length ? t.primary_key.map(k => `<span class="tag">${esc(k)}</span>`).join(' ') + `<div class="sub2">${t.key_source === 'declared' ? 'Declared' : 'Inferred'}</div>` : pill('No key', 'warn')}</td>
      <td class="sub2">${t.row_count == null ? '?' : fmt(t.row_count)}</td><td>${reviewPill(t.status)}</td></tr>`,
    '<tr><th>Entity</th><th>Kind</th><th>One row is</th><th>Key</th><th>Rows</th><th>Dictionary</th></tr>', 'No table matches.');
  el.wire();
}

function dmEntity(name) {
  const t = DM.data.tables.find(x => x.table === name); if (!t) return;
  const out = DM.data.relationships.filter(j => j.from_table === name), into = DM.data.relationships.filter(j => j.to_table === name && j.from_table !== name);
  const link = (j, other, label) => `<li><button class="authlink dm-go" data-t="${esc(other)}">${esc(label)}</button> ${pill(j.confidence, CONF[j.confidence])} ${j.status === 'Draft' ? '' : reviewPill(j.status)}</li>`;
  const dr = openDrawer(frame(t.entity, `<span class="mono">${esc(t.schema)}.${esc(t.table)}</span>`, [], '', `
    <p style="margin-top:0">${esc(t.description)}</p><p class="sub2">${esc(t.grain)}</p>
    ${out.length ? `<h3 class="dm-h">Points to</h3><ul class="dm-links">${out.map(j => link(j, j.to_table, `${j.from_column} → ${j.to_table} (${j.cardinality})`)).join('')}</ul>` : ''}
    ${into.length ? `<h3 class="dm-h">Pointed to by</h3><ul class="dm-links">${into.map(j => link(j, j.from_table, `${j.from_table}.${j.from_column}`)).join('')}</ul>` : ''}
    <h3 class="dm-h">Columns</h3><table class="coltable"><tr><th>Column</th><th style="width:52%">Meaning</th><th>Profile</th></tr>
      ${t.columns.map(c => `<tr><td><span class="tag">${esc(c.name)}</span><div class="sub2">${esc(c.business_name)}</div></td>
        <td>${esc(c.description)}${c.codes.length ? `<div class="sub2">Values: ${c.codes.map(esc).join(', ')}</div>` : ''}</td>
        <td class="sub2">${esc(c.semantic_type)}${c.pii ? ' ' + pill('PII', 'warn') : ''}<br>${c.null_pct == null ? '' : `${c.null_pct}% empty`}${c.distinct == null ? '' : `<br>${fmt(c.distinct)} distinct`}</td></tr>`).join('')}</table>
    <div class="btnrow d-actions"><a class="btn primary" href="#dictionary">Edit and approve in Data dictionary</a><button class="btn" data-act="close">Close</button></div>`));
  $$('.dm-go', dr).forEach(b => b.onclick = () => dmEntity(b.dataset.t));
}

/* ---------------------------------------------------------------- relationships */
function dmRelationships(el) {
  el.wire = () => $$('[data-r]', el).forEach(b => b.onclick = () => busy(b, '…', async () => {
    await api(`/api/admin/model/${DM.wid}/relationships/${b.dataset.r}`, { method: 'PUT', body: { status: b.dataset.s } });
    DM.data = await api(`/api/admin/model/${DM.wid}`); const y = $('.scroller').scrollTop; dmDraw(); $('.scroller').scrollTop = y;
  }));
  dmSearch(el, DM.data.relationships, j => `${j.from_table}.${j.from_column} ${j.to_table}.${j.to_column} ${j.confidence} ${j.status}`, j => `<tr>
      <td><span class="mono">${esc(j.from_table)}.${esc(j.from_column)}</span><div class="mono">→ ${esc(j.to_table)}.${esc(j.to_column)}</div><div class="sub2">${esc(j.cardinality)}</div></td>
      <td>${pill(j.confidence, CONF[j.confidence])}</td><td class="desc">${esc(j.evidence)}</td><td>${reviewPill(j.status)}</td>
      <td class="dm-act">${j.status === 'Approved' ? '' : `<button class="btn sm" data-r="${esc(j.id)}" data-s="Approved">Approve</button>`} ${j.status === 'Rejected' ? '' : `<button class="btn sm danger" data-r="${esc(j.id)}" data-s="Rejected">Reject</button>`}</td></tr>`,
    '<tr><th>Join</th><th>Confidence</th><th>Why</th><th>Status</th><th></th></tr>', 'No relationship matches.');
  el.wire();
}

/* ---------------------------------------------------------------- events */
function dmEvents(el) {
  if (!DM.data.events.length) { el.innerHTML = '<div class="panel empty">No product events found. NeoCortex looks for a table with an event name and a time column, and for tracking calls in connected code.</div>'; return; }
  el.wire = () => $$('tr[data-e]', el).forEach(r => { r.onclick = () => dmEvent(r.dataset.e); r.onkeydown = (e) => e.key === 'Enter' && dmEvent(r.dataset.e); });
  dmSearch(el, DM.data.events, e => `${e.name} ${e.meaning} ${e.refs.map(r => r.file).join(' ')}`, e => `<tr class="click" data-e="${esc(e.name)}" tabindex="0">
      <td><b class="mono">${esc(e.name)}</b><div class="sub2">${e.count == null ? '' : fmt(e.count) + ' times'}</div></td>
      <td class="desc">${esc(e.meaning)}</td><td class="sub2">${esc(e.fired_on || 'Unknown')}</td>
      <td class="sub2">${e.refs.length ? `${esc(e.refs[0].file)}:${e.refs[0].line}` : ''}</td>
      <td>${pill(...STATE[e.state])}</td><td>${reviewPill(e.status)}</td></tr>`,
    '<tr><th>Event</th><th>Meaning</th><th>Fired on</th><th>In code</th><th>Seen</th><th>Status</th></tr>', 'No event matches.');
  el.wire();
}

function dmEvent(name) {
  const e = DM.data.events.find(x => x.name === name); if (!e) return;
  const dr = openDrawer(frame(e.name, `${pill(...STATE[e.state])} ${e.source_table ? `in <span class="mono">${esc(e.source_table)}</span>` : ''}`, [], '', `
    <div class="formgrid"><label class="fld">What it means<textarea id="ev-m" rows="4" maxlength="600">${esc(e.meaning)}</textarea></label>
    <div class="sub2">${e.fired_on ? `Fired on: <b>${esc(e.fired_on)}</b>. ` : ''}${e.count == null ? '' : `${fmt(e.count)} times, ${esc(e.first_seen)} to ${esc(e.last_seen)}.`}</div>
    ${e.properties.length ? `<div>${e.properties.map(p => `<span class="tag">${esc(p)}</span>`).join(' ')}</div>` : ''}
    <div class="formerr" id="ev-err" role="alert"></div>
    <div class="btnrow"><button class="btn primary" id="ev-ok">Approve meaning</button><button class="btn" id="ev-save">Save as draft</button><button class="btn" data-act="close">Close</button></div>
    ${e.refs.map(r => `<div><div class="sub2"><b>${esc(r.file)}</b> line ${r.line} · ${esc(r.repo)}</div><pre class="dm-pre">${esc(r.snippet)}</pre></div>`).join('') || '<div class="note">No code that fires this event was found. Connect the repository that fires it, or describe it here.</div>'}</div>`),
    { guard: () => !!$('#ev-m') && $('#ev-m').value !== e.meaning });
  const save = (status) => (ev) => busy(ev.currentTarget, 'Saving…', async () => {
    try {
      await api(`/api/admin/model/${DM.wid}/events`, { method: 'PUT', body: { name, meaning: $('#ev-m').value, status } });
      closeDrawer(true); toast(status === 'Approved' ? 'Approved' : 'Saved'); DM.data = await api(`/api/admin/model/${DM.wid}`); dmDraw();
    } catch (x) { $('#ev-err', dr).textContent = x.message; }
  });
  $('#ev-ok', dr).onclick = save('Approved');
  $('#ev-save', dr).onclick = save('Draft');
}

/* ---------------------------------------------------------------- metrics and questions */
function dmMetrics(el) {
  if (!DM.data.metrics.length) { el.innerHTML = '<div class="panel empty">No metrics could be inferred from this warehouse.</div>'; return; }
  el.wire = () => {
    $$('[data-run]', el).forEach(b => b.onclick = () => busy(b, 'Querying…', async () => {
      const r = await api(`/api/admin/model/${DM.wid}/metrics/${b.dataset.run}/value`, { method: 'POST' });
      b.parentElement.querySelector('.dm-val').textContent = r.value == null ? 'No data' : r.value.toLocaleString(undefined, { maximumFractionDigits: 2 });
    }));
    $$('[data-ok]', el).forEach(b => b.onclick = () => busy(b, '…', async () => {
      await api(`/api/admin/metrics/${b.dataset.ok}`, { method: 'PATCH', body: { status: 'Approved' } });
      toast('Metric approved'); DM.data = await api(`/api/admin/model/${DM.wid}`); const y = $('.scroller').scrollTop; dmDraw(); $('.scroller').scrollTop = y;
    }));
  };
  dmSearch(el, DM.data.metrics, m => `${m.name} ${m.definition} ${m.sql}`, m => `<tr>
      <td><b>${esc(m.name)}</b><div class="sub2">${esc(m.area)}</div></td><td class="desc">${esc(m.definition)}<pre class="dm-pre">${esc(m.sql)}</pre></td>
      <td class="dm-act"><b class="dm-val"></b> <button class="btn sm" data-run="${esc(m.id)}">Run now</button></td>
      <td class="dm-act">${reviewPill(m.status)}${m.status === 'Draft' && DM.info.can_approve ? `<br><button class="btn sm" data-ok="${esc(m.id)}">Approve</button>` : ''}</td></tr>`,
    '<tr><th>Metric</th><th>Definition and formula</th><th>Live value</th><th>Status</th></tr>', 'No metric matches.');
  el.wire();
}

function dmQuestions(el) {
  const q = DM.data.questions;
  el.innerHTML = q.length ? `<p class="sub2">NeoCortex could not settle these from the data and code. It does not guess.</p>
    <div class="tblwrap"><table class="dt"><tr><th>About</th><th>Question</th></tr>${q.map(x => `<tr><td><span class="tag">${esc(x.about)}</span></td><td>${esc(x.text)}</td></tr>`).join('')}</table></div>`
    : '<div class="panel empty">No open questions.</div>';
}

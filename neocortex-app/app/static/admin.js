// NeoCortex Admin. Same shell as the Ask page. All dynamic text goes through esc() before it is placed into HTML.
let CFG, PERMS;
const statusKind = { pass: 'ok', fail: 'bad', warn: 'warn', skip: 'gray' };
const PAGES = [
  ['spike', 'Spike checks', 'manage_connectors', '&#10003;'],
  ['connectors', 'Connectors', 'manage_connectors', '&#9741;'],
  ['users', 'Users and access', 'manage_users', '&#9786;'],
  ['roles', 'Roles', 'manage_users', '&#9873;'],
  ['audit', 'Audit log', 'view_audit', '&#9776;'],
  ['dictionary', 'Data dictionary', 'edit_dictionary', '&#9638;'],
  ['metrics', 'Metric definitions', 'edit_dictionary', '&#8721;'],
  ['traces', 'Traces and evals', 'manage_connectors', '&#8767;'],
];
const ROUTES = {};

(async function init() {
  CFG = await boot();
  if (!CFG) return;
  wireSidebar();
  PERMS = new Set(CFG.user.permissions);
  const allowed = PAGES.filter(p => PERMS.has(p[2]));
  if (!allowed.length) {
    $('#page').innerHTML = `<div class="panel" style="margin-top:40px"><h2>Admin only</h2><p class="mut">Your account (${esc(CFG.user.role_label)}) has no admin pages. <a href="/">Back to Ask</a></p></div>`;
    return;
  }
  $('#adminnav').insertAdjacentHTML('beforeend', allowed.map(p => `<a href="#${p[0]}" data-page="${p[0]}"><span class="ico">${p[3]}</span>${esc(p[1])}</a>`).join(''));
  document.addEventListener('keydown', e => e.key === 'Escape' && closeDrawer());
  window.onhashchange = route;
  route();
})();

function route() {
  const allowed = PAGES.filter(p => PERMS.has(p[2]));
  const name = (location.hash.slice(1) || allowed[0][0]);
  const pg = allowed.find(p => p[0] === name) || allowed[0];
  $$('#adminnav a[data-page]').forEach(a => a.classList.toggle('on', a.dataset.page === pg[0]));
  $('#ttl').textContent = pg[1];
  $('#app').classList.remove('side-show');
  closeDrawer();
  $('#page').innerHTML = '<p class="mut">Loading…</p>';
  Promise.resolve(ROUTES[pg[0]]()).catch(e => { $('#page').innerHTML = `<div class="notebad">${esc(e.message)}</div>`; });
}

/* ---------------------------------------------------------------- helpers */
function head(title, sub, actions) {
  return `<div class="pagehead"><h1>${esc(title)}</h1><div class="sp"></div>${actions || ''}<p>${esc(sub)}</p></div>`;
}
function openDrawer(html) { $('#drawer').innerHTML = html; $('#app').classList.add('drawer-open'); $('[data-act=close]', $('#drawer'))?.addEventListener('click', closeDrawer); return $('#drawer'); }
function closeDrawer() { $('#app').classList.remove('drawer-open'); }
function frame(title, sub, tabs, tab, body) {
  return `<div class="d-hd"><div class="dt"><b>${esc(title)}</b><span>${sub}</span></div><button class="iconbtn" data-act="close" title="Close">&#10005;</button></div>
    ${tabs.length ? `<div class="d-tabs">${tabs.map(([k, l]) => `<button data-tab="${k}" class="${tab === k ? 'on' : ''}">${esc(l)}</button>`).join('')}</div>` : ''}
    <div class="d-bd">${body}</div>`;
}
async function busy(btn, label, fn) {
  const old = btn.innerHTML; btn.disabled = true; if (label) btn.textContent = label;
  try { await fn(); } catch (e) { toast(e.message, true); } finally { btn.disabled = false; btn.innerHTML = old; }
}
/* A destructive button that needs a second click. */
function armed(btn, fn) {
  let t; btn.onclick = () => {
    if (btn.dataset.armed) { clearTimeout(t); fn(btn); return; }
    btn.dataset.armed = '1'; btn.dataset.label = btn.textContent; btn.textContent = 'Click again to confirm';
    t = setTimeout(() => { delete btn.dataset.armed; btn.textContent = btn.dataset.label; }, 4000);
  };
}
// The server sends UTC times without a zone marker. Treat them as UTC, not local time.
const utc = (iso) => new Date(/[zZ]$|[+-]\d\d:?\d\d$/.test(iso) ? iso : iso + 'Z');
const ago = (iso) => { if (!iso) return 'Never'; const s = (Date.now() - utc(iso)) / 1000; return s < 90 ? 'Just now' : s < 5400 ? `${Math.round(s / 60)} min ago` : s < 129600 ? `${Math.round(s / 3600)} h ago` : utc(iso).toLocaleDateString(); };
const when = (iso) => iso ? utc(iso).toLocaleString() : '';

/* ---------------------------------------------------------------- spike checks */
ROUTES.spike = async () => {
  const last = await api('/api/admin/spike');
  $('#page').innerHTML = head('Spike checks', 'Each check answers one exit question from the PRD. Skipped means a key is missing. Warn means the risk is real but the design already handles it.',
    '<button class="btn primary" id="runall">Run all checks</button>') + `<div id="when" class="mut" style="margin:-6px 0 10px"></div><div id="res"></div>`;
  const draw = (d) => {
    if (!d.results) { $('#res').innerHTML = '<div class="panel empty">Not run yet.</div>'; return; }
    $('#when').textContent = `Last run: ${when(d.at)}`;
    const c = d.results.reduce((a, r) => (a[r.status] = (a[r.status] || 0) + 1, a), {});
    $('#res').innerHTML = `<p>${Object.entries(c).map(([k, n]) => pill(`${n} ${k}`, statusKind[k])).join(' ')}</p>
      <div class="tblwrap"><table class="dt"><tr><th>Check</th><th>Result</th><th>Detail</th><th>Exit gate</th></tr>${d.results.map(r => `<tr><td><b>${esc(r.title)}</b></td>
      <td>${pill(r.status, statusKind[r.status])}<div class="sub2">${r.ms} ms</div></td><td>${esc(r.detail)}</td><td class="sub2">${esc(r.gate)}</td></tr>`).join('')}</table></div>`;
  };
  draw(last);
  $('#runall').onclick = (e) => busy(e.currentTarget, 'Running…', async () => draw(await api('/api/admin/spike', { method: 'POST' })));
};

/* ---------------------------------------------------------------- connectors */
let CONN = { list: [], catalog: [], categories: {}, cloud: false };
let CUR = null;   // { id, tab }

const connStatus = (c) => !c.enabled ? pill('Disabled', 'gray') : c.last_test_ok === true ? pill('Connected', 'ok') : c.last_test_ok === false ? pill('Test failed', 'bad') : pill('Not tested', 'gray');
const connFlags = (c) => (CONN.cloud && !c.synthetic && !c.cloud_approved ? ' ' + pill('Needs cloud approval', 'warn') : '') + (c.synthetic ? ' ' + pill('Synthetic data', 'info') : '');

async function loadConnectors() {
  const d = await api('/api/admin/connectors');
  CONN = { list: d.connectors, catalog: d.catalog, categories: d.categories, cloud: d.cloud_mode };
}

ROUTES.connectors = async () => {
  await loadConnectors();
  const groups = {};
  CONN.list.forEach(c => (groups[c.category] ||= []).push(c));
  const rows = Object.entries(groups).map(([cat, items]) => `<div class="tblwrap"><div class="cap">${esc(CONN.categories[cat] || cat)}</div><table class="dt">
    ${items.map(c => `<tr class="click" data-id="${esc(c.id)}"><td><b>${esc(c.name)}</b><div class="sub2">${esc(c.label)}${c.backing ? ' &middot; ' + esc(c.backing) : ''}</div></td>
      <td>${connStatus(c)}${connFlags(c)}</td><td class="sub2">Access: ${esc(c.access_mode)}<br>${c.exposed_tables} tables, ${c.exposed_columns} columns exposed</td></tr>`).join('')}</table></div>`).join('');
  const planned = CONN.catalog.filter(c => c.status === 'planned');
  $('#page').innerHTML = head('Connectors', 'Agents can only reach what you connect here, and only the tables and columns you expose. Secrets are encrypted and never shown again.',
    '<button class="btn primary" id="addc">Add connector</button>') + (rows || '<div class="panel empty">No connectors yet.</div>') +
    `<div class="panel"><h2>Planned</h2><p class="mut" style="margin:2px 0 10px">Not built yet. Wave 1 is next.</p><div class="btnrow">${planned.map(p => pill(`${p.label} (wave ${p.wave})`, 'gray')).join(' ')}</div></div>`;
  $('#addc').onclick = openAdd;
  $$('tr.click[data-id]').forEach(r => r.onclick = () => openConn(r.dataset.id, 'settings'));
};

function openAdd() {
  const byCat = {};
  CONN.catalog.filter(c => !c.builtin).forEach(c => (byCat[c.category] ||= []).push(c));
  const body = Object.entries(byCat).map(([cat, items]) => `<h3 class="mut" style="margin:14px 0 8px;font-size:12px;text-transform:uppercase;letter-spacing:.5px">${esc(CONN.categories[cat] || cat)}</h3>
    <div class="cardgrid">${items.map(c => `<button class="opt" data-kind="${esc(c.kind)}" ${c.status === 'planned' ? 'disabled' : ''}><b>${esc(c.label)}</b>
      <span>${c.status === 'planned' ? `Planned, wave ${c.wave}` : esc(c.description)}</span></button>`).join('')}</div>`).join('');
  const dr = openDrawer(frame('Add a connector', 'Choose a source', [], '', body));
  $$('.opt[data-kind]:not(:disabled)', dr).forEach(b => b.onclick = () => addForm(b.dataset.kind));
}

function fieldHtml(f, rec) {
  const cfg = rec ? rec.config : {}, isSet = rec && rec.secrets_set[f.name];
  const val = f.secret ? '' : (cfg[f.name] ?? f.default ?? '');
  const req = f.required && !(f.secret && isSet) ? ' *' : '';
  let input;
  if (f.type === 'select') input = `<select data-f="${esc(f.name)}">${f.options.map(o => `<option ${String(val) === o ? 'selected' : ''}>${esc(o)}</option>`).join('')}</select>`;
  else input = `<input data-f="${esc(f.name)}" data-secret="${f.secret ? 1 : ''}" type="${f.type === 'number' ? 'number' : f.secret ? 'password' : 'text'}" value="${esc(val)}"
    ${f.secret ? `placeholder="${isSet ? 'Saved. Type to replace.' : ''}" autocomplete="new-password"` : 'autocomplete="off"'}>`;
  const help = [f.help, f.secret && isSet ? 'A value is saved and cannot be shown.' : ''].filter(Boolean).join(' ');
  return `<label class="fld">${esc(f.label)}${req}${input}${help ? `<span class="help">${esc(help)}</span>` : ''}</label>`;
}
function modesFor(caps) {
  const m = [['manual', 'Manual: NeoCortex policy only']];
  if (caps.rbac_introspection) m.push(['mirror', 'Mirror: also apply the source\'s own grants']);
  if (caps.impersonation) m.push(['impersonate', 'Impersonate: run as the user\'s database role']);
  return m;
}
function collect(dr, rec) {
  const values = {};
  $$('[data-f]', dr).forEach(el => { if (el.dataset.secret) { if (el.value) values[el.dataset.f] = el.value; } else values[el.dataset.f] = el.value; });
  return values;
}

function addForm(kind) {
  const c = CONN.catalog.find(x => x.kind === kind);
  const body = `<div class="formgrid"><p class="mut" style="margin:0">${esc(c.description)}</p>
    <label class="fld">Name *<input id="c-name" value="${esc(c.label)}" autocomplete="off"></label>
    ${c.fields.map(f => fieldHtml(f, null)).join('')}
    ${c.capabilities.rbac_introspection || c.capabilities.impersonation ? `<label class="fld">How should user access be applied?<select id="c-mode">${modesFor(c.capabilities).map(([k, l]) => `<option value="${k}">${esc(l)}</option>`).join('')}</select>
      <span class="help">You can change this later. Nothing is exposed to agents until you choose tables and columns.</span></label>` : ''}
    <div class="formerr" id="c-err"></div>
    <div class="btnrow"><button class="btn primary" id="c-save">Create connector</button><button class="btn" id="c-back">Back</button></div></div>`;
  const dr = openDrawer(frame(`Add ${c.label}`, esc(c.category), [], '', body));
  $('#c-back').onclick = openAdd;
  $('#c-save').onclick = (e) => busy(e.currentTarget, 'Creating…', async () => {
    try {
      const rec = await api('/api/admin/connectors', { method: 'POST', body: { kind, name: $('#c-name').value, values: collect(dr), access_mode: $('#c-mode')?.value || 'manual' } });
      toast('Connector created. Test it, then choose what to expose.');
      await ROUTES.connectors(); openConn(rec.id, 'settings');
    } catch (x) { $('#c-err').textContent = x.message; }
  });
}

function openConn(id, tab) {
  const rec = CONN.list.find(c => c.id === id); if (!rec) return;
  CUR = { id, tab };
  const tabs = [['settings', 'Settings'], ['exposure', `Data exposed`], ['cloud', 'Cloud model']];
  const dr = openDrawer(frame(rec.name, `${esc(rec.label)} &middot; ${connStatus(rec)}`, rec.builtin && rec.kind === 'granola' ? tabs.filter(t => t[0] !== 'exposure') : tabs, tab, '<p class="mut">Loading…</p>'));
  $$('[data-tab]', dr).forEach(b => b.onclick = () => openConn(id, b.dataset.tab));
  const body = $('.d-bd', dr);
  if (tab === 'settings') connSettings(rec, body);
  else if (tab === 'exposure') connExposure(rec, body);
  else connCloud(rec, body);
}

function connSettings(rec, body) {
  const modes = modesFor(rec.capabilities);
  body.innerHTML = `<div class="formgrid">
    ${rec.builtin ? '<div class="note">Built-in connector. It reads the demo data and has no credentials.</div>' : ''}
    <label class="fld">Name<input id="c-name" value="${esc(rec.name)}" ${rec.builtin ? 'disabled' : ''}></label>
    ${rec.fields.map(f => fieldHtml(f, rec)).join('')}
    ${modes.length > 1 ? `<label class="fld">How user access is applied<select id="c-mode">${modes.map(([k, l]) => `<option value="${k}" ${rec.access_mode === k ? 'selected' : ''}>${esc(l)}</option>`).join('')}</select>
      <span class="help">Whichever is stricter, NeoCortex policy or the source's own policy, wins.</span></label>` : ''}
    <div class="formerr" id="c-err"></div>
    <div class="btnrow">${rec.fields.length || modes.length > 1 ? '<button class="btn primary" id="c-save">Save changes</button>' : ''}<button class="btn" id="c-test">Test connection</button>
      <button class="btn" id="c-toggle">${rec.enabled ? 'Disable' : 'Enable'}</button>${rec.builtin ? '' : '<button class="btn danger" id="c-del">Delete</button>'}</div>
    <div id="c-result"></div>
    ${rec.last_test_at ? `<p class="sub2">Last test: ${esc(when(rec.last_test_at))}. ${esc(rec.last_test_detail || '')}</p>` : ''}
    ${rec.fields.some(f => f.secret && rec.secrets_set[f.name]) ? `<h3 class="mut" style="font-size:12px;text-transform:uppercase;letter-spacing:.5px">Secrets</h3>
      <div class="btnrow">${rec.fields.filter(f => f.secret && rec.secrets_set[f.name]).map(f => `<button class="btn sm" data-revoke="${esc(f.name)}">Revoke ${esc(f.label)}</button>`).join('')}</div>` : ''}
  </div>`;
  const refresh = async () => { await loadConnectors(); redrawList(); openConn(rec.id, 'settings'); };
  $('#c-save')?.addEventListener('click', (e) => busy(e.currentTarget, 'Saving…', async () => {
    try {
      await api(`/api/admin/connectors/${rec.id}`, { method: 'PATCH', body: { name: rec.builtin ? undefined : $('#c-name').value, values: collect(body, rec), access_mode: $('#c-mode')?.value } });
      toast('Saved'); await refresh();
    } catch (x) { $('#c-err').textContent = x.message; }
  }));
  $('#c-test').onclick = (e) => busy(e.currentTarget, 'Testing…', async () => {
    const r = await api(`/api/admin/connectors/${rec.id}/test`, { method: 'POST' });
    $('#c-result').innerHTML = `<div class="${r.ok ? 'noteok' : 'notebad'}"><b>${r.ok ? 'Connection works.' : 'Connection failed.'}</b> ${esc(r.detail)}</div>` +
      (r.warnings || []).map(w => `<div class="notewarn">${esc(w)}</div>`).join('');
    await loadConnectors(); redrawList();
  });
  $('#c-toggle').onclick = (e) => busy(e.currentTarget, '…', async () => {
    await api(`/api/admin/connectors/${rec.id}`, { method: 'PATCH', body: { enabled: !rec.enabled } }); await refresh();
  });
  $('#c-del') && armed($('#c-del'), (b) => busy(b, 'Deleting…', async () => { await api(`/api/admin/connectors/${rec.id}`, { method: 'DELETE' }); closeDrawer(); toast('Connector deleted'); ROUTES.connectors(); }));
  $$('[data-revoke]', body).forEach(b => armed(b, () => busy(b, '…', async () => {
    await api(`/api/admin/connectors/${rec.id}`, { method: 'PATCH', body: { clear_secrets: [b.dataset.revoke] } }); toast('Secret revoked'); await refresh();
  })));
}
async function redrawList() { if (location.hash.slice(1) === 'connectors' || !location.hash) { const keep = $('#drawer').innerHTML; await ROUTES.connectors(); $('#drawer').innerHTML = keep; $('#app').classList.add('drawer-open'); } }

async function connExposure(rec, body) {
  let schema, exposure;
  try { const d = await api(`/api/admin/connectors/${rec.id}/schema`); schema = d.schema; exposure = d.exposure; }
  catch (e) { body.innerHTML = `<div class="notebad">${esc(e.message)}</div><p class="mut">Fix the connection settings, then come back here.</p>`; return; }
  const sel = {}; Object.entries(exposure).forEach(([t, cols]) => sel[t] = new Set(cols));
  const draw = () => {
    body.innerHTML = `<p class="mut" style="margin-top:0">Default deny: agents see only the ticked tables and columns. Untick anything sensitive. Per-user masking is set under Users and access.</p>
      <div class="btnrow" style="margin-bottom:8px"><button class="btn sm" id="x-all">Select all</button><button class="btn sm" id="x-none">Select none</button><span class="sub2" id="x-count"></span></div>
      ${Object.entries(schema).map(([t, cols]) => { const n = (sel[t] || new Set()).size;
        return `<details class="ev-item" style="margin:8px 0"><summary class="ev-h" style="cursor:pointer;list-style:none"><label class="sw" onclick="event.stopPropagation()"><input type="checkbox" data-t="${esc(t)}" ${n === cols.length ? 'checked' : ''}></label>
          <span class="tt"><b>${esc(t)}</b> <span class="sub2">${n}/${cols.length} columns</span></span><span class="chev">&#9656;</span></summary>
          <div class="ev-b" style="display:block"><table class="coltable">${cols.map(c => `<tr><td style="width:30px"><input type="checkbox" data-t="${esc(t)}" data-c="${esc(c.name)}" ${(sel[t] || new Set()).has(c.name) ? 'checked' : ''}></td><td><span class="tag">${esc(c.name)}</span></td><td class="sub2">${esc(c.type || '')}</td></tr>`).join('')}</table></div></details>`; }).join('')}
      <div class="btnrow" style="margin-top:12px"><button class="btn primary" id="x-save">Save exposure</button></div>`;
    $('#x-count').textContent = `${Object.values(sel).reduce((a, s) => a + s.size, 0)} columns exposed`;
    $$('input[data-t]', body).forEach(i => i.onchange = () => {
      const t = i.dataset.t, cols = schema[t].map(c => c.name);
      if (i.dataset.c) { (sel[t] ||= new Set())[i.checked ? 'add' : 'delete'](i.dataset.c); } else sel[t] = new Set(i.checked ? cols : []);
      const open = $$('details', body).map(d => d.open); draw(); $$('details', body).forEach((d, k) => d.open = open[k]);
    });
    $('#x-all').onclick = () => { Object.entries(schema).forEach(([t, cols]) => sel[t] = new Set(cols.map(c => c.name))); draw(); };
    $('#x-none').onclick = () => { Object.keys(schema).forEach(t => sel[t] = new Set()); draw(); };
    $('#x-save').onclick = (e) => busy(e.currentTarget, 'Saving…', async () => {
      const out = {}; Object.entries(sel).forEach(([t, s]) => { if (s.size) out[t] = [...s]; });
      await api(`/api/admin/connectors/${rec.id}/exposure`, { method: 'PUT', body: { exposure: out } });
      toast('Exposure saved'); await loadConnectors(); redrawList();
    });
  };
  draw();
}

function connCloud(rec, body) {
  const live = CONN.cloud;
  body.innerHTML = `<div class="formgrid">
    <p style="margin:0">${live ? 'A cloud model is on. Anything the agent reads from a connector is sent to the model provider after personal data is redacted.'
      : 'The scripted demo model is on, so nothing leaves this server. This switch starts to matter when you add a model key.'}</p>
    ${rec.synthetic ? '<div class="noteok">This connector holds synthetic demo data. No approval is needed.</div>' : `
      <div class="${rec.cloud_approved ? 'noteok' : 'notewarn'}">${rec.cloud_approved ? 'Approved for use with the cloud model.' : 'Not approved. While a cloud model is on, agents cannot use this connector.'}</div>
      <div class="panel" style="margin:0"><h2>Data-flow terms</h2><ul style="margin:6px 0;padding-left:20px;font-size:14px"><li>Query results and call excerpts from this source are sent to the model provider.</li>
        <li>Personal data patterns (emails, phone numbers, IDs) are redacted first. Redaction can miss unusual formats.</li><li>Your provider's data-retention terms apply to what is sent.</li></ul>
        ${rec.cloud_approved ? '' : '<label class="sw"><input type="checkbox" id="cl-ok"> I accept these terms for this connector</label>'}</div>
      <div class="btnrow">${rec.cloud_approved ? '<button class="btn danger" id="cl-go">Revoke approval</button>' : '<button class="btn primary" id="cl-go">Approve for cloud model</button>'}</div>`}</div>`;
  $('#cl-go')?.addEventListener('click', (e) => busy(e.currentTarget, '…', async () => {
    await api(`/api/admin/connectors/${rec.id}/cloud-approval`, { method: 'POST', body: { approved: !rec.cloud_approved, accept_terms: !!$('#cl-ok')?.checked } });
    toast(rec.cloud_approved ? 'Approval revoked' : 'Approved'); await loadConnectors(); redrawList(); openConn(rec.id, 'cloud');
  }));
}

/* ---------------------------------------------------------------- users and access */
let USERS = { users: [], roles: [], permissions: {}, field_modes: [] };
const ROLE_LABEL = (k) => (USERS.roles.find(r => r.key === k) || { label: k }).label;

ROUTES.users = async () => {
  USERS = await api('/api/admin/users');
  $('#page').innerHTML = head('Users and access', 'Who can sign in, what role they have, and any limits on top of the role. Policy is checked on every agent tool call.',
    '<button class="btn primary" id="addu">Add user</button>') +
    `<div class="tblwrap"><table class="dt"><tr><th>User</th><th>Role</th><th>Status</th><th>Last sign-in</th></tr>${USERS.users.map(u => `<tr class="click" data-id="${esc(u.id)}">
      <td><b>${esc(u.name)}</b><div class="sub2">${esc(u.email)}</div></td><td>${esc(u.role_label)}${Object.keys(u.policy).length ? ' ' + pill('Custom access', 'info') : ''}</td>
      <td>${pill(u.status, u.status === 'active' ? 'ok' : 'gray')}</td><td class="sub2">${esc(ago(u.last_login_at))}</td></tr>`).join('')}</table></div>
    <div class="note">Sign-in with your company identity (OIDC single sign-on) is planned. Until then, admins create accounts here.</div>`;
  $('#addu').onclick = addUser;
  $$('tr.click[data-id]').forEach(r => r.onclick = () => openUser(r.dataset.id, 'profile'));
};

function addUser() {
  const body = `<div class="formgrid"><label class="fld">Name *<input id="u-name" autocomplete="off"></label>
    <label class="fld">Work email *<input id="u-email" type="email" autocomplete="off"></label>
    <label class="fld">Role<select id="u-role">${USERS.roles.map(r => `<option value="${esc(r.key)}" ${r.key === 'pm' ? 'selected' : ''}>${esc(r.label)}</option>`).join('')}</select><span class="help" id="u-rd"></span></label>
    <label class="fld">Temporary password *<input id="u-pass" type="text" autocomplete="off"><span class="help">At least 10 characters with upper and lower case letters and a number. Share it securely.</span></label>
    <div class="formerr" id="u-err"></div><div class="btnrow"><button class="btn primary" id="u-save">Create user</button></div></div>`;
  openDrawer(frame('Add a user', 'They sign in with email and password', [], '', body));
  const rd = () => $('#u-rd').textContent = (USERS.roles.find(r => r.key === $('#u-role').value) || {}).description || '';
  $('#u-role').onchange = rd; rd();
  $('#u-save').onclick = (e) => busy(e.currentTarget, 'Creating…', async () => {
    try {
      const u = await api('/api/admin/users', { method: 'POST', body: { name: $('#u-name').value, email: $('#u-email').value, role: $('#u-role').value, password: $('#u-pass').value } });
      toast('User created'); await ROUTES.users(); openUser(u.id, 'profile');
    } catch (x) { $('#u-err').textContent = x.message; }
  });
}

let UCUR = null;
async function openUser(id, tab) {
  const u = USERS.users.find(x => x.id === id); if (!u) return;
  UCUR = { id, tab };
  const tabs = [['profile', 'Profile'], ['access', 'Access'], ['identity', 'Source identity'], ['preview', 'View as user']];
  const dr = openDrawer(frame(u.name, `${esc(u.email)} &middot; ${esc(u.role_label)}`, tabs, tab, '<p class="mut">Loading…</p>'));
  $$('[data-tab]', dr).forEach(b => b.onclick = () => openUser(id, b.dataset.tab));
  const body = $('.d-bd', dr);
  const save = async (patch, msg) => { const nu = await api(`/api/admin/users/${id}`, { method: 'PATCH', body: patch }); toast(msg || 'Saved'); USERS.users = USERS.users.map(x => x.id === id ? nu : x); return nu; };
  if (tab === 'profile') {
    body.innerHTML = `<div class="formgrid"><label class="fld">Name<input id="p-name" value="${esc(u.name)}"></label>
      <label class="fld">Role<select id="p-role">${USERS.roles.map(r => `<option value="${esc(r.key)}" ${r.key === u.role ? 'selected' : ''}>${esc(r.label)}</option>`).join('')}</select><span class="help" id="p-rd"></span></label>
      <label class="fld">Status<select id="p-status"><option value="active" ${u.status === 'active' ? 'selected' : ''}>Active</option><option value="disabled" ${u.status === 'disabled' ? 'selected' : ''}>Disabled (signed out at once)</option></select></label>
      <label class="fld">Reset password<input id="p-pass" type="text" autocomplete="off" placeholder="Leave empty to keep the current password"><span class="help">Resetting also signs them out everywhere.</span></label>
      <div class="formerr" id="p-err"></div><div class="btnrow"><button class="btn primary" id="p-save">Save changes</button></div>
      <p class="sub2">Created ${esc(when(u.created_at))}. Last sign-in ${esc(ago(u.last_login_at))}.</p></div>`;
    const rd = () => $('#p-rd').textContent = (USERS.roles.find(r => r.key === $('#p-role').value) || {}).description || '';
    $('#p-role').onchange = rd; rd();
    $('#p-save').onclick = (e) => busy(e.currentTarget, 'Saving…', async () => {
      try {
        const patch = { name: $('#p-name').value, role: $('#p-role').value, status: $('#p-status').value };
        if ($('#p-pass').value) patch.password = $('#p-pass').value;
        await save(patch); await ROUTES.users(); openUser(id, 'profile');
      } catch (x) { $('#p-err').textContent = x.message; }
    });
  } else if (tab === 'access') accessTab(u, body, save);
  else if (tab === 'identity') identityTab(u, body, save);
  else {
    const t = await api(`/api/admin/users/${id}/preview`);
    body.innerHTML = previewHtml(u, t);
  }
}

/* Tri-state controls: inherit from the role, or override. */
const TRI = [['inherit', 'Role default'], ['allow', 'Allow'], ['deny', 'Deny']];
const FLD = [['inherit', 'Role default'], ['show', 'Show'], ['hash', 'Hash'], ['mask', 'Mask'], ['deny', 'Deny']];
function segHtml(opts, cur, key) {
  return `<span class="seg" data-key="${esc(key)}">${opts.map(([v, l]) => `<button data-v="${v}" class="${cur === v ? 'on ' + v : ''}">${esc(l)}</button>`).join('')}</span>`;
}

async function accessTab(u, body, save) {
  const role = USERS.roles.find(r => r.key === u.role) || { policy: {} }, rp = role.policy || {};
  let exposure = {};
  if (PERMS.has('manage_connectors')) {
    try { await loadConnectors(); } catch (e) { /* keep going with no exposure list */ }
  }
  const sqlConn = CONN.list.filter(c => c.category === 'sql' && c.enabled && Object.keys(c.exposure).length);
  sqlConn.forEach(c => Object.entries(c.exposure).forEach(([t, cols]) => exposure[t] = cols));
  const pol = JSON.parse(JSON.stringify(u.policy || {}));
  pol.actions ||= {}; pol.sources ||= {}; pol.datasets ||= {}; pol.fields ||= {};
  const cur = (g, k) => (k in pol[g]) ? (g === 'fields' ? pol[g][k] : (pol[g][k] ? 'allow' : 'deny')) : 'inherit';
  const dflt = (g, k) => { const v = (rp[g] || {})[k]; return v === undefined ? (g === 'fields' ? 'show' : 'allowed') : g === 'fields' ? v : (v ? 'allowed' : 'denied'); };
  const row = (g, k, label, opts) => `<div class="polrow"><div class="n">${esc(label)}<span class="sub2">Role default: ${esc(dflt(g, k))}</span></div>${segHtml(opts, cur(g, k), g + '|' + k)}</div>`;
  const draw = () => {
    const tables = Object.keys(exposure).sort();
    body.innerHTML = `<p class="mut" style="margin-top:0">These limits sit on top of the <b>${esc(u.role_label)}</b> role. The stricter of this, the connector's exposure and the source's own policy always wins.</p>
      <div class="panel"><h2>Actions</h2>${[['run', 'Run analyses'], ['view', 'View reports'], ['export', 'Export reports']].map(([k, l]) => row('actions', k, l, TRI)).join('')}</div>
      <div class="panel"><h2>Sources</h2>${[['sql', 'Query the warehouse'], ['calls', 'Search call notes']].map(([k, l]) => row('sources', k, l, TRI)).join('')}</div>
      <div class="panel"><h2>Tables</h2>${tables.length ? tables.map(t => row('datasets', t, t, TRI)).join('') : '<p class="mut">No exposed tables yet. Expose data on a connector first.</p>'}</div>
      <div class="panel"><h2>Fields</h2><p class="mut" style="margin:2px 0 6px">Hash keeps values joinable but unreadable. Mask replaces them with ***. Deny blocks the column entirely.</p>
        ${tables.map(t => `<details><summary class="tblhead" style="cursor:pointer">${esc(t)}</summary>${exposure[t].map(c => row('fields', `${t}.${c}`, c, FLD)).join('')}</details>`).join('')}</div>
      <div class="formerr" id="a-err"></div><div class="btnrow"><button class="btn primary" id="a-save">Save access</button><button class="btn" id="a-reset">Clear overrides</button></div>`;
    $$('.seg button', body).forEach(b => b.onclick = () => {
      const [g, ...rest] = b.parentElement.dataset.key.split('|'), k = rest.join('|'), v = b.dataset.v;
      if (v === 'inherit') delete pol[g][k]; else pol[g][k] = g === 'fields' ? v : v === 'allow';
      const open = $$('details', body).map(d => d.open); const sc = $('#drawer .d-bd').scrollTop;
      draw(); $$('details', body).forEach((d, i) => d.open = open[i]); $('#drawer .d-bd').scrollTop = sc;
    });
    $('#a-save').onclick = (e) => busy(e.currentTarget, 'Saving…', async () => {
      try { const out = {}; Object.entries(pol).forEach(([g, o]) => { if (Object.keys(o).length) out[g] = o; }); await save({ policy: out }, 'Access saved'); await ROUTES.users(); openUser(u.id, 'access'); }
      catch (x) { $('#a-err').textContent = x.message; }
    });
    $('#a-reset').onclick = () => { ['actions', 'sources', 'datasets', 'fields'].forEach(g => pol[g] = {}); draw(); };
  };
  draw();
}

function identityTab(u, body, save) {
  const load = PERMS.has('manage_connectors') ? loadConnectors() : Promise.resolve();
  load.then(() => {
    const dbs = CONN.list.filter(c => c.capabilities.rbac_introspection || c.capabilities.impersonation);
    if (!dbs.length) { body.innerHTML = '<p class="mut">No connector supports source identities yet. Add a PostgreSQL connector first.</p>'; return; }
    body.innerHTML = `<p class="mut" style="margin-top:0">Map this person to their own database role. In <b>impersonate</b> mode every query runs as that role, so the database's grants and row-level security apply. A person without a mapping gets no access through that connector.</p>
      <div class="formgrid">${dbs.map(c => `<label class="fld">${esc(c.name)} <span class="sub2">(${esc(c.access_mode)} mode)</span>
        <input data-cid="${esc(c.id)}" value="${esc((u.identities[c.id] || {}).db_role || '')}" placeholder="database role name" autocomplete="off"><span class="help">${c.access_mode === 'manual' ? 'Not used in manual mode.' : 'Letters, digits and underscores.'}</span></label>`).join('')}
      <div class="formerr" id="i-err"></div><div class="btnrow"><button class="btn primary" id="i-save">Save mapping</button></div></div>`;
    $('#i-save').onclick = (e) => busy(e.currentTarget, 'Saving…', async () => {
      try { const ids = {}; $$('[data-cid]', body).forEach(i => { if (i.value.trim()) ids[i.dataset.cid] = { db_role: i.value.trim() }; }); await save({ identities: ids }, 'Mapping saved'); await ROUTES.users(); openUser(u.id, 'identity'); }
      catch (x) { $('#i-err').textContent = x.message; }
    });
  });
}

function previewHtml(u, t) {
  const tag = (a) => a === 'show' ? '' : pill(a, a === 'deny' ? 'bad' : 'warn');
  return `<p class="mut" style="margin-top:0">Exactly what ${esc(u.name)}'s agent can reach right now. Roles, overrides, connector exposure and source grants are all applied.</p>
    <div class="btnrow" style="margin-bottom:10px">${pill('Warehouse', t.sources.sql ? 'ok' : 'gray')} ${pill('Call notes', t.sources.calls ? 'ok' : 'gray')} ${pill('Run', t.actions.run ? 'ok' : 'gray')} ${pill('Export', t.actions.export ? 'ok' : 'gray')}</div>
    ${t.db_role ? `<p class="sub2">Database role: <span class="tag">${esc(t.db_role)}</span></p>` : ''}
    ${(t.notes || []).map(n => `<div class="notewarn">${esc(n)}</div>`).join('')}
    ${t.tables.length ? t.tables.map(x => `<div class="panel" style="padding:10px 14px"><div class="tblhead">${esc(x.table)}</div><table class="coltable">${x.columns.map(c => `<tr><td><span class="tag">${esc(c.name)}</span></td><td style="text-align:right">${tag(c.access) || '<span class="sub2">visible</span>'}</td></tr>`).join('')}</table></div>`).join('')
      : '<div class="panel empty">No tables reachable.</div>'}`;
}

/* ---------------------------------------------------------------- roles */
ROUTES.roles = async () => {
  const d = await api('/api/admin/users');
  const perms = Object.entries(d.permissions);
  $('#page').innerHTML = head('Roles', 'What each role can do. Roles are fixed in this version. Use per-user access to narrow further.') +
    `<div class="tblwrap"><table class="dt"><tr><th>Permission</th>${d.roles.map(r => `<th>${esc(r.label)}</th>`).join('')}</tr>
      ${perms.map(([k, l]) => `<tr><td>${esc(l)}</td>${d.roles.map(r => `<td>${r.permissions[k] ? '<span class="perm-y">&#10003;</span>' : '<span class="perm-n">&#8211;</span>'}</td>`).join('')}</tr>`).join('')}</table></div>
    <div class="panel"><h2>Data defaults</h2><table class="dt"><tr><th>Role</th><th>Description</th><th>Hidden fields by default</th></tr>${d.roles.map(r => `<tr><td><b>${esc(r.label)}</b></td><td>${esc(r.description)}</td>
      <td>${Object.entries((r.policy || {}).fields || {}).map(([k, v]) => `<span class="tag">${esc(k)}: ${esc(v)}</span>`).join(' ') || '<span class="sub2">none</span>'}</td></tr>`).join('')}</table></div>`;
};

/* ---------------------------------------------------------------- audit log */
let AUD = { offset: 0, f: { who: '', action: '', decision: '', q: '' } };
ROUTES.audit = async () => {
  $('#page').innerHTML = head('Audit log', 'Every sign-in, admin change and agent tool call, with who and which agent did it. Entries are chained by hash, so edits are detectable.',
    '<button class="btn" id="verify">Verify chain</button><a class="btn" id="csv" href="#">Export CSV</a>') +
    `<div id="vres"></div><div class="filters"><input class="inp" id="f-who" placeholder="User email" value="${esc(AUD.f.who)}"><input class="inp" id="f-action" placeholder="Action, e.g. tool.run_sql" value="${esc(AUD.f.action)}">
      <select class="inp" id="f-dec"><option value="">Any decision</option>${['allow', 'deny', 'info'].map(x => `<option ${AUD.f.decision === x ? 'selected' : ''}>${x}</option>`).join('')}</select>
      <input class="inp" id="f-q" placeholder="Search text" value="${esc(AUD.f.q)}"><button class="btn" id="f-go">Filter</button></div><div id="alist"></div>`;
  const qs = () => new URLSearchParams(Object.fromEntries(Object.entries({ who: AUD.f.who, action: AUD.f.action, decision: AUD.f.decision, q: AUD.f.q }).filter(([, v]) => v)));
  $('#csv').onclick = (e) => { e.preventDefault(); location.href = `/api/admin/audit/export.csv?${qs()}`; };
  $('#verify').onclick = (e) => busy(e.currentTarget, 'Checking…', async () => {
    const r = await api('/api/admin/audit/verify');
    $('#vres').innerHTML = r.ok ? `<div class="noteok">Chain is intact. ${fmt(r.checked)} entries checked.</div>` : `<div class="notebad"><b>Chain broken at entry ${r.broken_at}.</b> Something changed after it was written.</div>`;
  });
  const go = () => { AUD.f = { who: $('#f-who').value.trim(), action: $('#f-action').value.trim(), decision: $('#f-dec').value, q: $('#f-q').value.trim() }; AUD.offset = 0; draw(); };
  $('#f-go').onclick = go;
  $$('.filters input').forEach(i => i.onkeydown = (e) => e.key === 'Enter' && go());
  const draw = async () => {
    const p = qs(); p.set('offset', AUD.offset); p.set('limit', 50);
    const d = await api(`/api/admin/audit?${p}`);
    $('#alist').innerHTML = d.items.length ? `<div class="tblwrap"><table class="dt"><tr><th>When</th><th>Who</th><th>Action</th><th>Resource</th><th>Decision</th></tr>${d.items.map((it, i) => `<tr class="click" data-i="${i}">
      <td class="sub2">${esc(when(it.ts))}</td><td>${esc(it.user_email || it.actor_type)}${it.agent_id ? `<div class="sub2">via ${esc(it.agent_id)}</div>` : ''}</td><td><span class="tag">${esc(it.action)}</span></td>
      <td class="sub2" style="max-width:240px;overflow:hidden;text-overflow:ellipsis">${esc(it.resource || '')}</td><td class="dec-${esc(it.decision)}">${esc(it.decision)}</td></tr>
      <tr hidden data-d="${i}"><td colspan="5"><div class="json">${esc(JSON.stringify(it.detail, null, 2))}\nhash: ${esc(it.hash.slice(0, 20))}…</div></td></tr>`).join('')}</table></div>
      <div class="pager"><span>${AUD.offset + 1}-${Math.min(AUD.offset + 50, d.total)} of ${fmt(d.total)}</span><button class="btn sm" id="pv" ${AUD.offset ? '' : 'disabled'}>Newer</button><button class="btn sm" id="nx" ${AUD.offset + 50 < d.total ? '' : 'disabled'}>Older</button></div>`
      : '<div class="panel empty">No entries match.</div>';
    $$('tr.click', $('#alist')).forEach(r => r.onclick = () => { const x = $(`tr[data-d="${r.dataset.i}"]`, $('#alist')); x.hidden = !x.hidden; });
    $('#pv') && ($('#pv').onclick = () => { AUD.offset = Math.max(0, AUD.offset - 50); draw(); });
    $('#nx') && ($('#nx').onclick = () => { AUD.offset += 50; draw(); });
  };
  draw();
};

/* ---------------------------------------------------------------- data dictionary */
// One tab per table. Switch warehouse and schema at the top. Scope (what agents may read) is default deny.
let DD = null;   // { warehouses, wid, data, schema, tab }
const ddKey = (t) => `${t.schema}.${t.name}`;
const ddStatus = (t) => t.status === 'Approved' ? pill('Approved', 'ok') : t.status === 'Draft' ? pill('Draft', 'warn') : pill('Not documented', 'gray');

ROUTES.dictionary = async () => {
  const w = await api('/api/admin/dictionary/warehouses');
  if (!w.warehouses.length) { $('#page').innerHTML = head('Data dictionary', 'What the agent is told about your data.') + '<div class="panel empty">No warehouse is connected yet. Add one under Connectors.</div>'; return; }
  const keep = DD && w.warehouses.find(x => x.id === DD.wid);
  DD = { warehouses: w.warehouses, wid: (keep || w.warehouses.find(x => x.primary) || w.warehouses[0]).id, data: null, schema: 'all', tab: null };
  await ddLoad();
};

async function ddLoad(refresh) {
  $('#page').innerHTML = '<p class="mut">Loading…</p>';
  try {
    DD.data = await api(`/api/admin/dictionary/${DD.wid}${refresh ? '?refresh=true' : ''}`);
  } catch (e) {
    DD.data = null;
    ddShell(`<div class="notebad">${esc(e.message)}</div><p class="mut">Check the connection under Connectors, then refresh.</p>`);
    return;
  }
  DD.data.tables.forEach(t => { t._d = { description: t.description, status: t.status === 'Undocumented' ? 'Draft' : t.status,
    cols: Object.fromEntries(t.columns.map(c => [c.name, { description: c.description, pii: c.pii, in_scope: c.in_scope }])), in_scope: t.in_scope }; });
  if (!DD.data.schemas.find(s => s.name === DD.schema)) DD.schema = 'all';
  ddDraw();
}

function ddVisible() { return DD.data.tables.filter(t => DD.schema === 'all' || t.schema === DD.schema); }
const ddDirty = (t) => JSON.stringify(ddSnap(t)) !== t._snap;
function ddSnap(t) { return { d: t._d.description, s: t._d.status, in: t._d.in_scope, c: Object.entries(t._d.cols).map(([k, v]) => [k, v.description, v.pii, v.in_scope]) }; }

function ddShell(inner) {
  const wh = DD.warehouses.find(x => x.id === DD.wid);
  $('#page').innerHTML = head('Data dictionary', 'Pick a warehouse and schema, choose which tables agents may read, and describe each table. Only approved tables and columns in scope reach the agent.',
    `<button class="btn" id="dd-refresh">Refresh from warehouse</button><button class="btn primary" id="dd-scope">Data scope</button>`) +
    `<div class="toolbar"><label class="fld">Warehouse<select id="dd-wh">${DD.warehouses.map(x => `<option value="${esc(x.id)}" ${x.id === DD.wid ? 'selected' : ''}>${esc(x.name)}${x.primary ? ' (used for analysis)' : ''}${x.enabled ? '' : ' (disabled)'}</option>`).join('')}</select></label>
      ${DD.data ? `<label class="fld">Schema<select id="dd-sch"><option value="all">All schemas</option>${DD.data.schemas.map(s => `<option value="${esc(s.name)}" ${DD.schema === s.name ? 'selected' : ''}>${esc(s.name)}${s.home ? ' (default)' : ''} &middot; ${s.in_scope}/${s.tables} in scope</option>`).join('')}</select></label>` : ''}
      <div class="grow"></div>
      <div class="btnrow">${wh.primary ? pill('Agents analyse this warehouse', 'ok') : (DD.data?.can_scope ? '<button class="btn" id="dd-primary">Use for analysis</button>' : '')}</div></div>` + inner;
  $('#dd-wh').onchange = (e) => { DD.wid = e.target.value; DD.schema = 'all'; DD.tab = null; ddLoad(); };
  $('#dd-sch') && ($('#dd-sch').onchange = (e) => { DD.schema = e.target.value; DD.tab = null; ddDraw(); });
  $('#dd-refresh').onclick = () => ddLoad(true);
  $('#dd-scope').onclick = ddScopeDrawer;
  $('#dd-scope').disabled = !DD.data;
  $('#dd-primary') && ($('#dd-primary').onclick = (e) => busy(e.currentTarget, 'Saving…', async () => {
    await api(`/api/admin/connectors/${DD.wid}/primary`, { method: 'POST' }); toast('Agents will analyse this warehouse');
    DD.warehouses = (await api('/api/admin/dictionary/warehouses')).warehouses; ddLoad(); }));
}

function ddDraw() {
  const tables = ddVisible();
  const sum = DD.data.schemas.filter(s => DD.schema === 'all' || s.name === DD.schema).reduce((a, s) => (a.n += s.tables, a.i += s.in_scope, a), { n: 0, i: 0 });
  if (!tables.length) { ddShell('<div class="panel empty">This schema has no tables you can see.</div>'); return; }
  if (!tables.find(t => ddKey(t) === DD.tab)) DD.tab = ddKey(tables[0]);
  tables.forEach(t => { if (t._snap === undefined) t._snap = JSON.stringify(ddSnap(t)); });
  ddShell(`<p class="sub2" style="margin:0 0 8px">${sum.i} of ${sum.n} tables in scope. A green dot means agents can read the table.</p>
    <div class="tabstrip" role="tablist">${tables.map(t => `<button role="tab" data-k="${esc(ddKey(t))}" class="${ddKey(t) === DD.tab ? 'on' : ''}"><span class="dot ${ddDirty(t) ? 'dirty' : t._d.in_scope ? 'in' : ''}"></span>${esc(t.name)}${DD.schema === 'all' ? ` <span class="sch">${esc(t.schema)}</span>` : ''}</button>`).join('')}</div>
    <div id="dd-body"></div>`);
  $$('.tabstrip button').forEach(b => b.onclick = () => { DD.tab = b.dataset.k; ddDraw(); });
  ddBody(tables.find(t => ddKey(t) === DD.tab));
}

function ddBody(t) {
  const can = DD.data.can_scope, d = t._d;
  $('#dd-body').innerHTML = `<div class="panel dd-area">
    <div class="tbl-head"><h2>${esc(t.name)}</h2><span class="tag">${esc(t.schema)}</span>${ddStatus(t)}${t.updated_at ? `<span class="sub2">Edited ${esc(ago(t.updated_at))}${t.updated_by ? ' by ' + esc(t.updated_by) : ''}</span>` : ''}<div class="sp"></div>
      <label class="sw" title="${can ? '' : 'Only admins can change scope'}"><input type="checkbox" id="dd-in" ${d.in_scope ? 'checked' : ''} ${can && !t.name_taken_by ? '' : 'disabled'}>Available to agents</label></div>
    ${t.name_taken_by ? `<div class="notewarn">Agents write plain table names, and '${esc(t.name)}' is already chosen from schema '${esc(t.name_taken_by)}'. Untick that one first to use this table.</div>` : ''}
    <div class="toolbar" style="margin-top:10px"><label class="fld" style="flex:1;min-width:260px">Description (what the agent is told)<textarea id="dd-desc" placeholder="One row per ... Say what the table is for and any gotchas.">${esc(d.description)}</textarea></label>
      <label class="fld" style="min-width:150px;flex:0 0 160px">Status<select id="dd-status"><option ${d.status === 'Draft' ? 'selected' : ''}>Draft</option><option ${d.status === 'Approved' ? 'selected' : ''}>Approved</option></select>
      <span class="help">Draft tables are hidden from agents.</span></label></div>
    <table class="coltable"><tr><th>Column</th><th>Type</th><th style="width:48%">Description</th><th class="c">PII</th><th class="c">In scope</th></tr>
      ${t.columns.map(c => { const cd = d.cols[c.name]; return `<tr><td><span class="tag">${esc(c.name)}</span></td><td class="sub2">${esc(c.type || '')}</td>
        <td><input type="text" data-c="${esc(c.name)}" data-f="description" value="${esc(cd.description)}" placeholder="What this column holds" maxlength="1000"></td>
        <td class="c"><input type="checkbox" data-c="${esc(c.name)}" data-f="pii" ${cd.pii ? 'checked' : ''} title="Mark as personal data"></td>
        <td class="c"><input type="checkbox" data-c="${esc(c.name)}" data-f="in_scope" ${cd.in_scope ? 'checked' : ''} ${can && d.in_scope ? '' : 'disabled'} title="${can ? 'Let agents read this column' : 'Only admins can change scope'}"></td></tr>`; }).join('')}</table>
    <div class="btnrow" style="margin-top:14px"><button class="btn primary" id="dd-save">Save</button><button class="btn" id="dd-reset">Discard changes</button>
      <span class="sub2" id="dd-note">${ddDirty(t) ? 'Unsaved changes' : ''}</span></div></div>`;
  const touch = () => { $('#dd-note').textContent = ddDirty(t) ? 'Unsaved changes' : ''; const dot = $(`.tabstrip button.on .dot`); if (dot) dot.className = 'dot ' + (ddDirty(t) ? 'dirty' : d.in_scope ? 'in' : ''); };
  $('#dd-desc').oninput = (e) => { d.description = e.target.value; touch(); };
  $('#dd-status').onchange = (e) => { d.status = e.target.value; touch(); };
  $('#dd-in').onchange = (e) => { d.in_scope = e.target.checked; if (d.in_scope && !Object.values(d.cols).some(c => c.in_scope)) Object.values(d.cols).forEach(c => c.in_scope = true); ddBody(t); touch(); };
  $$('#dd-body input[data-c]').forEach(i => i.onchange = i.oninput = () => { const c = d.cols[i.dataset.c]; c[i.dataset.f] = i.dataset.f === 'description' ? i.value : i.checked; touch(); });
  $('#dd-reset').onclick = () => { const sn = JSON.parse(t._snap); d.description = sn.d; d.status = sn.s; d.in_scope = sn.in; sn.c.forEach(([k, de, p, s]) => d.cols[k] = { description: de, pii: p, in_scope: s }); ddBody(t); touch(); };
  $('#dd-save').onclick = (e) => busy(e.currentTarget, 'Saving…', async () => {
    const wasScope = JSON.stringify([t.in_scope, t.columns.filter(c => c.in_scope).map(c => c.name)]);
    const nowScope = JSON.stringify([d.in_scope, t.columns.filter(c => d.cols[c.name].in_scope).map(c => c.name)]);
    await api(`/api/admin/dictionary/${DD.wid}/tables/${encodeURIComponent(t.schema)}/${encodeURIComponent(t.name)}`, { method: 'PUT',
      body: { description: d.description, status: d.status, columns: Object.fromEntries(Object.entries(d.cols).map(([k, v]) => [k, { description: v.description, pii: v.pii }])) } });
    if (wasScope !== nowScope && can) {
      t.in_scope = d.in_scope; t.columns.forEach(c => c.in_scope = d.in_scope && d.cols[c.name].in_scope);
      await api(`/api/admin/dictionary/${DD.wid}/scope`, { method: 'PUT', body: { tables: ddScopeList() } });
    }
    toast('Saved'); const k = DD.tab; await ddLoad(); DD.tab = k; ddDraw();
  });
}

// The whole current scope as the API wants it. Uses saved state for other tables and the draft for the open table.
function ddScopeList() {
  return DD.data.tables.filter(t => t._d.in_scope).map(t => {
    const cols = t.columns.filter(c => t._d.cols[c.name].in_scope).map(c => c.name);
    return { schema_name: t.schema, table: t.name, columns: cols.length === t.columns.length ? null : cols };
  });
}

// A bulk chooser: schema x table. Ticking a table makes every column readable. Fine-tune columns on the table's tab.
function ddScopeDrawer() {
  const can = DD.data.can_scope, sel = new Set(DD.data.tables.filter(t => t._d.in_scope).map(ddKey));
  const names = () => { const m = {}; sel.forEach(k => { const t = DD.data.tables.find(x => ddKey(x) === k); (m[t.name] ||= []).push(t.schema); }); return m; };
  const draw = () => {
    const clash = Object.entries(names()).filter(([, s]) => s.length > 1);
    const dr = openDrawer(frame('Data scope', esc(DD.data.warehouse.name), [], '', `<p class="mut" style="margin-top:0">Default deny. Agents read only the ticked schema and table combinations. Agents write plain table names, so one table name can come from only one schema.</p>
      ${can ? '' : '<div class="notewarn">Only admins can change scope. You can see it here.</div>'}
      ${clash.length ? `<div class="notebad">${clash.map(([n, s]) => `'${esc(n)}' is ticked in ${s.map(esc).join(' and ')}. Untick all but one.`).join('<br>')}</div>` : ''}
      <div class="scope-tree">${DD.data.schemas.map(sc => { const ts = DD.data.tables.filter(t => t.schema === sc.name); const n = ts.filter(t => sel.has(ddKey(t))).length;
        return `<details ${n || sc.home ? 'open' : ''}><summary><label class="sw" onclick="event.stopPropagation()"><input type="checkbox" data-s="${esc(sc.name)}" ${n === ts.length && ts.length ? 'checked' : ''} ${can ? '' : 'disabled'}></label>
          <b>${esc(sc.name)}</b>${sc.home ? ' <span class="sub2">default schema</span>' : ''}<span class="sub2">${n}/${ts.length} tables</span></summary>
          <div class="rows">${ts.map(t => `<label class="${t.name_taken_by ? 'blocked' : ''}"><input type="checkbox" data-t="${esc(ddKey(t))}" ${sel.has(ddKey(t)) ? 'checked' : ''} ${can ? '' : 'disabled'}><span class="tag">${esc(t.name)}</span><span class="sub2">${t.columns.length} columns</span></label>`).join('') || '<span class="sub2">No tables.</span>'}</div></details>`; }).join('')}</div>
      <div class="btnrow" style="margin-top:14px">${can ? '<button class="btn primary" id="sc-save">Save scope</button>' : ''}<button class="btn" data-act="close">Close</button><span class="sub2" id="sc-count">${sel.size} tables chosen</span></div>`));
    $$('input[data-t]', dr).forEach(i => i.onchange = () => { i.checked ? sel.add(i.dataset.t) : sel.delete(i.dataset.t); const o = $$('details', dr).map(d => d.open); draw(); $$('details', dr).forEach((d, k) => d.open = o[k]); });
    $$('input[data-s]', dr).forEach(i => i.onchange = () => { DD.data.tables.filter(t => t.schema === i.dataset.s).forEach(t => i.checked ? sel.add(ddKey(t)) : sel.delete(ddKey(t))); const o = $$('details', dr).map(d => d.open); draw(); $$('details', dr).forEach((d, k) => d.open = o[k]); });
    $('[data-act=close]', dr)?.addEventListener('click', closeDrawer);
    $('#sc-save') && ($('#sc-save').onclick = (e) => busy(e.currentTarget, 'Saving…', async () => {
      const list = DD.data.tables.filter(t => sel.has(ddKey(t))).map(t => {
        const keep = t.in_scope ? t.columns.filter(c => c.in_scope).map(c => c.name) : null;     // keep an existing column choice
        return { schema_name: t.schema, table: t.name, columns: keep && keep.length !== t.columns.length ? keep : null };
      });
      await api(`/api/admin/dictionary/${DD.wid}/scope`, { method: 'PUT', body: { tables: list } });
      toast('Scope saved'); closeDrawer(); DD.warehouses = (await api('/api/admin/dictionary/warehouses')).warehouses; const k = DD.tab; await ddLoad(); DD.tab = k; ddDraw();
    }));
  };
  draw();
}

/* ---------------------------------------------------------------- metric definitions */
let MET = null;   // { areas, can_approve, area }
ROUTES.metrics = async () => {
  const d = await api('/api/admin/metrics');
  MET = { areas: d.areas, can_approve: d.can_approve, area: MET && d.areas.find(a => a.id === MET.area) ? MET.area : (d.areas[0] || {}).id };
  metDraw();
};

function metDraw() {
  const a = MET.areas.find(x => x.id === MET.area);
  const st = (s) => s === 'Approved' ? pill('Approved', 'ok') : pill('Draft', 'warn');
  $('#page').innerHTML = head('Metric definitions', 'One agreed definition per metric, grouped by business area. Agents use approved metrics only, so every report calculates "conversion" or "CSAT" the same way.',
    '<button class="btn primary" id="m-addarea">Add business area</button>') +
    (MET.areas.length ? `<div class="tabstrip" role="tablist">${MET.areas.map(x => `<button role="tab" data-a="${esc(x.id)}" class="${x.id === MET.area ? 'on' : ''}">${esc(x.name)} <span class="n">${x.metrics.length}</span></button>`).join('')}</div>` : '') +
    (a ? `<div class="panel"><div class="tbl-head"><h2 style="font-family:inherit">${esc(a.name)}</h2><span class="sub2">${esc(a.description)}</span><div class="sp"></div>
        <button class="btn sm" id="m-editarea">Edit area</button><button class="btn primary sm" id="m-add">Add metric</button></div>
      ${a.metrics.length ? `<table class="dt"><tr><th>Metric</th><th>Definition</th><th>Owner and grain</th><th>Status</th></tr>${a.metrics.map(m => `<tr class="click" data-m="${esc(m.id)}">
        <td><b>${esc(m.name)}</b></td><td><div class="metric-def">${esc(m.definition)}</div>${m.caveat ? `<div class="sub2">Caveat: ${esc(m.caveat)}</div>` : ''}</td>
        <td class="sub2">${esc(m.owner || 'No owner')}${m.grain ? '<br>Grain: ' + esc(m.grain) : ''}</td><td>${st(m.status)}</td></tr>`).join('')}</table>`
        : `<div class="empty">No metrics in ${esc(a.name)} yet.<br><br><button class="btn primary" id="m-add2">Add the first metric</button></div>`}</div>`
      : '<div class="panel empty">No business areas yet. Add one (for example Product, Marketing, Operations, Growth or Customer Support), then add metrics under it.</div>');
  $('#m-addarea').onclick = () => areaForm(null);
  $$('.tabstrip button').forEach(b => b.onclick = () => { MET.area = b.dataset.a; metDraw(); });
  if (a) {
    $('#m-editarea').onclick = () => areaForm(a);
    ($('#m-add') || {}).onclick = () => metricForm(null, a.id);
    $('#m-add2') && ($('#m-add2').onclick = () => metricForm(null, a.id));
    $$('tr.click[data-m]').forEach(r => r.onclick = () => metricForm(a.metrics.find(m => m.id === r.dataset.m), a.id));
  }
}

async function metReload() { const d = await api('/api/admin/metrics'); MET.areas = d.areas; MET.can_approve = d.can_approve; if (!MET.areas.find(x => x.id === MET.area)) MET.area = (MET.areas[0] || {}).id; metDraw(); }

function areaForm(a) {
  const dr = openDrawer(frame(a ? 'Edit business area' : 'Add a business area', a ? esc(a.name) : 'For example Product, Marketing, Operations, Growth or Customer Support', [], '', `
    <div class="form"><label class="fld">Name *<input id="af-name" value="${esc(a ? a.name : '')}" maxlength="60" placeholder="Customer Support"></label>
    <label class="fld">What it covers<input id="af-desc" value="${esc(a ? a.description : '')}" maxlength="500" placeholder="Optional. For example: tickets, CSAT and response times"></label>
    <div class="formerr" id="af-err" role="alert"></div>
    <div class="btnrow"><button class="btn primary" id="af-save">${a ? 'Save' : 'Add business area'}</button>${a ? '<button class="btn danger" id="af-del">Delete area</button>' : ''}</div></div>`));
  $('#af-name', dr).focus();
  $('#af-save', dr).onclick = (e) => busy(e.currentTarget, 'Saving…', async () => {
    try {
      const body = { name: $('#af-name').value, description: $('#af-desc').value };
      const r = a ? await api(`/api/admin/metrics/areas/${a.id}`, { method: 'PATCH', body }) : await api('/api/admin/metrics/areas', { method: 'POST', body });
      MET.area = r.id; closeDrawer(); toast(a ? 'Saved' : 'Business area added'); await metReload();
    } catch (x) { $('#af-err').textContent = x.message; }
  });
  a && armed($('#af-del', dr), async () => {
    try { await api(`/api/admin/metrics/areas/${a.id}`, { method: 'DELETE' }); closeDrawer(); toast('Business area deleted'); await metReload(); }
    catch (x) { $('#af-err').textContent = x.message; }
  });
}

function metricForm(m, areaId) {
  const opts = (list, cur) => list.map(x => `<option value="${esc(x[0])}" ${x[0] === cur ? 'selected' : ''}>${esc(x[1])}</option>`).join('');
  const dr = openDrawer(frame(m ? 'Edit metric' : 'Add a metric', m ? esc(m.name) : 'A definition agents will use as written', [], '', `
    <div class="form"><label class="fld">Business area<select id="mf-area">${opts(MET.areas.map(x => [x.id, x.name]), m ? m.area_id : areaId)}</select></label>
    <label class="fld">Metric name *<input id="mf-name" value="${esc(m ? m.name : '')}" maxlength="80" placeholder="Checkout conversion"></label>
    <label class="fld">Definition *<textarea id="mf-def" rows="5" maxlength="2000" placeholder="How it is calculated. Say what is counted, over what, and what is excluded. For example: order_completed sessions divided by checkout_started sessions (distinct sessions).">${esc(m ? m.definition : '')}</textarea></label>
    <div class="toolbar" style="margin:0"><label class="fld"><span>Owner</span><input id="mf-owner" value="${esc(m ? m.owner : '')}" maxlength="120" placeholder="Growth PM"></label>
      <label class="fld"><span>Grain</span><input id="mf-grain" value="${esc(m ? m.grain : '')}" maxlength="60" placeholder="session, order, customer"></label></div>
    <label class="fld">Caveat<input id="mf-cav" value="${esc(m ? m.caveat : '')}" maxlength="1000" placeholder="Optional. Known limits of this metric"></label>
    <label class="fld">Status<select id="mf-status"><option ${!m || m.status === 'Draft' ? 'selected' : ''}>Draft</option><option ${m && m.status === 'Approved' ? 'selected' : ''} ${MET.can_approve ? '' : 'disabled'}>Approved</option></select>
      <span class="help">${MET.can_approve ? 'Agents use approved metrics only.' : 'Drafts are saved for review. Someone with the approve permission must approve it. Changing an approved metric sends it back to draft.'}</span></label>
    <div class="formerr" id="mf-err" role="alert"></div>
    <div class="btnrow"><button class="btn primary" id="mf-save">${m ? 'Save' : 'Add metric'}</button>${m ? '<button class="btn danger" id="mf-del">Delete metric</button>' : ''}</div></div>`));
  $('#mf-name', dr).focus();
  $('#mf-save', dr).onclick = (e) => busy(e.currentTarget, 'Saving…', async () => {
    try {
      const body = { area_id: $('#mf-area').value, name: $('#mf-name').value, definition: $('#mf-def').value, owner: $('#mf-owner').value,
        grain: $('#mf-grain').value, caveat: $('#mf-cav').value, status: $('#mf-status').value };
      const r = m ? await api(`/api/admin/metrics/${m.id}`, { method: 'PATCH', body }) : await api('/api/admin/metrics', { method: 'POST', body });
      MET.area = r.area_id; closeDrawer(); toast(m ? 'Saved' : 'Metric added'); await metReload();
    } catch (x) { $('#mf-err').textContent = x.message; }
  });
  m && armed($('#mf-del', dr), async () => {
    try { await api(`/api/admin/metrics/${m.id}`, { method: 'DELETE' }); closeDrawer(); toast('Metric deleted'); await metReload(); }
    catch (x) { $('#mf-err').textContent = x.message; }
  });
}

/* ---------------------------------------------------------------- traces */
ROUTES.traces = async () => {
  $('#page').innerHTML = head('Traces and evals', 'See how each run reasoned and what it cost.') +
    `<div class="panel"><p style="margin:0">${CFG.langfuse ? `Tracing is on. Every run is one Langfuse trace with spans for each agent step, tool call and model call. The verifier scores <span class="tag">citation_coverage</span> and <span class="tag">verifier_passed</span> are attached to the trace.<p><a href="${esc(CFG.langfuse_host)}" target="_blank" rel="noopener">Open Langfuse Cloud</a></p>` :
      `Tracing is off because Langfuse keys are not set. Add <span class="tag">LANGFUSE_PUBLIC_KEY</span> and <span class="tag">LANGFUSE_SECRET_KEY</span> and restart.`}</p></div>
    <div class="note">Admin-built evals (datasets, judges, run comparison) come in Phase 3. For now, the ground-truth check on each report compares the agent's numbers to values the synthetic data was built to produce.</div>`;
};

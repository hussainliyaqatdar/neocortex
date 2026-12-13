// NeoCortex internal panel, for the engineering team. All dynamic text goes through esc() before it is placed into HTML.
const PAGES = [
  ['orgs', 'Organizations', '&#9638;'],
  ['team', 'Internal team', '&#9786;'],
  ['prompts', 'Agent prompts', '&#9998;'],
  ['traces', 'Traces and evals', '&#8767;'],
  ['spike', 'Spike checks', '&#10003;'],
];
const ROUTES = {};
const statusKind = { pass: 'ok', fail: 'bad', warn: 'warn', skip: 'gray' };

(async function init() {
  const cfg = await boot();
  if (!cfg) return;
  wireSidebar();
  $('#nav').insertAdjacentHTML('beforeend', PAGES.map(p => `<a href="#${p[0]}" data-page="${p[0]}"><span class="ico">${p[2]}</span>${esc(p[1])}</a>`).join(''));
  document.addEventListener('keydown', e => e.key === 'Escape' && closeDrawer());
  $('#scrim').onclick = () => closeDrawer();
  window.onhashchange = route;
  route();
})();

function route() {
  const [name, arg] = location.hash.slice(1).split('/');
  const pg = PAGES.find(p => p[0] === name) || PAGES[0];
  $$('#nav a[data-page]').forEach(a => a.classList.toggle('on', a.dataset.page === pg[0]));
  $('#ttl').textContent = pg[1];
  $('#app').classList.remove('side-show');
  closeDrawer(true);
  $('#page').innerHTML = '<p class="mut">Loading…</p>';
  Promise.resolve(ROUTES[pg[0]](arg)).catch(e => { $('#page').innerHTML = `<div class="notebad">${esc(e.message)}</div>`; });
}

const day = (iso) => iso ? utc(iso).toLocaleDateString() : '';
const peopleTable = (users, withRole) => `<div class="tblwrap"><table class="dt"><tr><th>Person</th>${withRole ? '<th>Role</th>' : ''}<th>Status</th><th>Last sign-in</th></tr>${users.map(u => `<tr class="click" data-id="${esc(u.id)}">
  <td><b>${esc(u.name)}</b><div class="sub2">${esc(u.email)}</div></td>${withRole ? `<td>${esc(u.role_label)}</td>` : ''}<td>${userStatus(u.status)}</td><td class="sub2">${esc(ago(u.last_login_at))}</td></tr>`).join('')}</table></div>`;

/* One person: name, role and status, plus their password email. `base` is the API address of this person. */
function personDrawer(u, base, roles, reload) {
  const body = `<div class="formgrid"><label class="fld">Name<input id="p-name" value="${esc(u.name)}"></label>
    ${roles ? `<label class="fld">Role<select id="p-role">${roles.map(r => `<option value="${esc(r.key)}" ${r.key === u.role ? 'selected' : ''}>${esc(r.label)}</option>`).join('')}</select></label>` : ''}
    ${statusSelect(u)}
    <div class="formerr" id="p-err"></div><div class="btnrow"><button class="btn primary" id="p-save">Save changes</button>${linkButton(u)}</div><div id="p-link"></div>
    <p class="sub2">Created ${esc(when(u.created_at))}. Last sign-in ${esc(ago(u.last_login_at))}.</p></div>`;
  openDrawer(frame(u.name, esc(u.email), [], '', body));
  wireLinkButton(`${base}/send-link`);
  $('#p-save').onclick = (e) => busy(e.currentTarget, 'Saving…', async () => {
    try {
      await api(base, { method: 'PATCH', body: { name: $('#p-name').value, status: $('#p-status').value, ...(roles ? { role: $('#p-role').value } : {}) } });
      toast('Saved'); closeDrawer(true); await reload();
    } catch (x) { $('#p-err').textContent = x.message; }
  });
}

/* ---------------------------------------------------------------- organizations */
ROUTES.orgs = async (id) => {
  if (id) return orgPage(id);
  const d = await api('/api/internal/orgs');
  $('#page').innerHTML = head('Organizations', 'Each organization has its own people, connectors, dictionary, metrics, analyses and audit log.',
    '<button class="btn primary" id="addo">New organization</button>') + mailNote(d.email_delivery) +
    `<div class="tblwrap"><table class="dt"><tr><th>Organization</th><th>Users</th><th>Admins</th><th>Connectors</th><th>Analyses</th><th>Created</th></tr>${d.orgs.map(o => `<tr class="click" data-id="${esc(o.id)}">
      <td><b>${esc(o.name)}</b> ${o.default ? pill('Default', 'gray') : ''}</td><td>${o.users}</td><td>${o.admins || pill('None', 'warn')}</td><td>${o.connectors}</td><td>${o.analyses}</td><td class="sub2">${esc(day(o.created_at))}</td></tr>`).join('')}</table></div>`;
  $$('tr.click[data-id]').forEach(r => r.onclick = () => { location.hash = 'orgs/' + r.dataset.id; });
  $('#addo').onclick = () => newOrg(d.demo_data_available);
};

function newOrg(demo) {
  const body = `<div class="formgrid"><label class="fld">Organization name *<input id="o-name" autocomplete="off"></label>
    <label class="fld">First admin's name<input id="o-an" autocomplete="off"></label>
    <label class="fld">First admin's work email<input id="o-ae" type="email" autocomplete="off"><span class="help">Leave both empty to add people later. The admin can invite the rest of their team.</span></label>
    ${demo ? '<label class="fld inline"><input type="checkbox" id="o-demo" style="width:auto"> Add the synthetic demo data</label>' : ''}
    <div class="formerr" id="o-err"></div><div class="btnrow"><button class="btn primary" id="o-save">Create organization</button></div><div id="o-out"></div></div>`;
  openDrawer(frame('New organization', 'It starts empty unless you add the demo data', [], '', body));
  $('#o-save').onclick = (e) => busy(e.currentTarget, 'Creating…', async () => {
    $('#o-err').textContent = '';
    try {
      const email = $('#o-ae').value.trim();
      const o = await api('/api/internal/orgs', { method: 'POST', body: { name: $('#o-name').value, admin_name: $('#o-an').value, admin_email: email, demo_data: !!$('#o-demo')?.checked } });
      toast('Organization created');
      if (o.invite && o.invite.delivery !== 'sent') { $('#o-out').innerHTML = deliveryHtml(o.invite, email); $('#o-save').hidden = true; }
      else location.hash = 'orgs/' + o.id;
      if (!location.hash.includes('/')) await ROUTES.orgs();
    } catch (x) { $('#o-err').textContent = x.message; }
  });
}
async function orgPage(id) {
  const d = await api(`/api/internal/orgs/${encodeURIComponent(id)}`);
  $('#page').innerHTML = `<p style="margin:0 0 6px"><a href="#orgs">&#8592; All organizations</a></p>` +
    head(d.org.name, 'People in this organization. Invitations and password emails use the same flow its admins use.',
      '<button class="btn" id="ren">Rename</button> <button class="btn primary" id="addu">Invite user</button>') + mailNote(d.email_delivery) +
    (d.users.length ? peopleTable(d.users, true) : '<div class="panel empty">Nobody yet. Invite an admin so they can set up their team.</div>');
  const url = `/api/internal/orgs/${encodeURIComponent(id)}/users`;
  $('#addu').onclick = () => inviteDrawer({ title: `Invite to ${d.org.name}`, roles: d.roles, post: url, done: () => orgPage(id) });
  $('#ren').onclick = () => {
    openDrawer(frame('Rename organization', esc(d.org.name), [], '', `<div class="formgrid"><label class="fld">Name<input id="r-name" value="${esc(d.org.name)}"></label>
      <div class="formerr" id="r-err"></div><div class="btnrow"><button class="btn primary" id="r-save">Save</button></div></div>`));
    $('#r-save').onclick = (e) => busy(e.currentTarget, 'Saving…', async () => {
      try { await api(`/api/internal/orgs/${encodeURIComponent(id)}`, { method: 'PATCH', body: { name: $('#r-name').value } }); closeDrawer(true); await orgPage(id); }
      catch (x) { $('#r-err').textContent = x.message; }
    });
  };
  $$('tr.click[data-id]').forEach(r => r.onclick = () => personDrawer(d.users.find(u => u.id === r.dataset.id), `${url}/${r.dataset.id}`, d.roles, () => orgPage(id)));
}

/* ---------------------------------------------------------------- internal team */
ROUTES.team = async () => {
  const d = await api('/api/internal/team');
  $('#page').innerHTML = head('Internal team', 'People who can open this panel. They have no access inside customer organizations.',
    '<button class="btn primary" id="addu">Invite team member</button>') + mailNote(d.email_delivery) + peopleTable(d.users, false);
  $('#addu').onclick = () => inviteDrawer({ title: 'Invite a team member', roles: null, post: '/api/internal/team', done: ROUTES.team });
  $$('tr.click[data-id]').forEach(r => r.onclick = () => personDrawer(d.users.find(u => u.id === r.dataset.id), `/api/internal/team/${r.dataset.id}`, null, ROUTES.team));
};

/* ---------------------------------------------------------------- agent prompts */
let PROMPTS = [], DRAFT = null;   // DRAFT: unsaved text while the drawer shows the version list
ROUTES.prompts = async () => {
  const d = await api('/api/internal/prompts');
  PROMPTS = d.prompts;
  $('#page').innerHTML = head('Agent prompts', 'The instructions behind each agent. A saved change applies to every organization from the next analysis. Access rules and number checks run in code and cannot be changed here.') +
    (d.live ? '' : '<div class="notewarn">No model key is set, so a scripted model drives the agents and ignores what the prompts say.</div>') +
    `<div class="tblwrap"><table class="dt"><tr><th>Agent</th><th>In use</th><th>Last changed</th></tr>${PROMPTS.map(p => `<tr class="click" data-id="${esc(p.key)}">
      <td><b>${esc(p.title)}</b><div class="sub2">${esc(p.about)}</div></td><td>${p.version ? pill('Version ' + p.version, 'info') : pill('Built-in', 'gray')}</td>
      <td class="sub2">${p.version ? esc(when(p.updated_at)) + '<br>' + esc(p.updated_by || '') : ''}</td></tr>`).join('')}</table></div>`;
  $$('tr.click[data-id]').forEach(r => r.onclick = () => { DRAFT = null; openPrompt(r.dataset.id, 'edit'); });
};

async function openPrompt(key, tab) {
  const p = PROMPTS.find(x => x.key === key); if (!p) return;
  const text = () => $('#pr-body') ? $('#pr-body').value : DRAFT ?? p.body;
  const dirty = () => text() !== p.body;
  const dr = openDrawer(frame(p.title, p.version ? `Version ${p.version} in use` : 'Built-in text in use', [['edit', 'Edit'], ['history', 'Versions']], tab, '<p class="mut">Loading…</p>'), { guard: dirty });
  $$('[data-tab]', dr).forEach(b => b.onclick = () => { DRAFT = text(); openPrompt(key, b.dataset.tab); });
  const body = $('.d-bd', dr);
  const reload = async (nextTab) => { DRAFT = null; closeDrawer(true); await ROUTES.prompts(); await openPrompt(key, nextTab); };
  const use = (version) => api(`/api/internal/prompts/${key}/use`, { method: 'POST', body: { version, base_version: p.version } });
  if (tab === 'edit') {
    body.innerHTML = `<div class="formgrid"><p class="mut" style="margin:0">${esc(p.about)}${p.required.length ? ` Keep ${p.required.map(x => `<span class="tag">${esc(x)}</span>`).join(' ')} in the text: it is filled in at run time.` : ''}</p>
      <textarea class="prompt" id="pr-body" spellcheck="false"></textarea>
      <label class="fld">What did you change, and why?<input id="pr-note" maxlength="300" autocomplete="off"></label>
      <div class="formerr" id="pr-err"></div>
      <div class="btnrow"><button class="btn primary" id="pr-save">Save new version</button>${p.version ? '<button class="btn" id="pr-default">Go back to built-in</button>' : ''}</div>
      ${p.version ? `<details><summary class="mut">Built-in text</summary><pre class="prompt">${esc(p.default)}</pre></details>` : ''}</div>`;
    $('#pr-body').value = DRAFT ?? p.body;
    $('#pr-save').onclick = (e) => busy(e.currentTarget, 'Saving…', async () => {
      try {
        await api(`/api/internal/prompts/${key}`, { method: 'PUT', body: { body: $('#pr-body').value, note: $('#pr-note').value, base_version: p.version } });
        toast('Saved. The next analysis uses it.'); await reload('edit');
      } catch (x) { $('#pr-err').textContent = x.message; }
    });
    if (p.version) armed($('#pr-default'), async () => { try { await use(0); toast('Back to the built-in text'); await reload('edit'); } catch (x) { $('#pr-err').textContent = x.message; } });
    return;
  }
  const { versions } = await api(`/api/internal/prompts/${key}/history`);
  body.innerHTML = (versions.length ? versions.map(v => `<div class="panel" style="padding:10px 14px"><div class="btnrow"><b>Version ${v.version}</b>${v.active ? pill('In use', 'ok') : ''}
      <span class="sub2">${esc(when(v.created_at))} &middot; ${esc(v.created_by || '')}</span>${v.active ? '' : `<button class="btn sm" data-v="${v.version}">Use this version</button>`}</div>
      ${v.note ? `<p class="mut" style="margin:6px 0 0">${esc(v.note)}</p>` : ''}<details><summary class="mut">Text</summary><pre class="prompt">${esc(v.body)}</pre></details></div>`).join('')
    : '<div class="panel empty">No saved versions. The built-in text is in use.</div>');
  $$('button[data-v]', body).forEach(b => b.onclick = () => busy(b, 'Switching…', async () => { await use(Number(b.dataset.v)); toast('Now using version ' + b.dataset.v); await reload('history'); }));
}

/* ---------------------------------------------------------------- traces and evals */
let TRACE_ORG = '';
const pct = (x) => x == null ? '–' : Math.round(x * 100) + '%';
ROUTES.traces = async () => {
  const d = await api('/api/internal/traces' + (TRACE_ORG ? `?org_id=${encodeURIComponent(TRACE_ORG)}` : ''));
  const s = d.summary;
  const stat = (label, value) => `<div class="kpi"><div class="c">${label}</div><div class="v">${value}</div></div>`;
  $('#page').innerHTML = head('Traces and evals', 'How each analysis ran, what it cost and how its report scored.',
    `<select class="inp" id="t-org" style="width:auto"><option value="">All organizations</option>${d.orgs.map(o => `<option value="${esc(o.id)}" ${o.id === TRACE_ORG ? 'selected' : ''}>${esc(o.name)}</option>`).join('')}</select>`) +
    (d.langfuse ? `<div class="note">Each analysis is one Langfuse trace with a span for every agent step, tool call and model call. <a href="${esc(d.langfuse_host)}" target="_blank" rel="noopener">Open Langfuse</a></div>`
      : '<div class="notewarn">Tracing is off because Langfuse keys are not set.</div>') +
    `<div class="stats">${stat('Analyses', s.analyses)}${stat('Failed', s.failed)}${stat('Citation coverage', pct(s.citation_coverage))}${stat('Verifier pass rate', pct(s.verifier_pass_rate))}${stat('Average time', s.avg_seconds == null ? '–' : s.avg_seconds + 's')}${stat('Est. model cost', '$' + s.cost_usd_est)}</div>` +
    (d.runs.length ? `<div class="tblwrap"><table class="dt"><tr><th>Analysis</th><th>Result</th><th>Scores</th><th>Run</th></tr>${d.runs.map(r => `<tr class="click" data-id="${esc(r.id)}">
      <td>${r.hypothesis == null ? '<span class="mut">Withheld: a source is not approved for the cloud</span>' : esc(r.hypothesis)}<div class="sub2">${esc(r.org)} &middot; ${esc(when(r.created_at))}</div></td>
      <td>${r.status === 'done' ? esc(r.verdict || '') : pill(r.status, r.status === 'failed' ? 'bad' : 'gray')}<div class="sub2">${r.confidence ? esc(r.confidence) + ' confidence' : ''}</div></td>
      <td>${r.claims != null ? pill(`${r.verified}/${r.claims}`, r.passed ? 'ok' : 'warn') : ''}<div class="sub2">prompts: ${esc(r.prompts)}</div></td>
      <td class="sub2">${r.requests} calls<br>${r.elapsed_s ?? '–'}s${r.cost_usd_est != null ? `, $${r.cost_usd_est}` : ''}</td></tr>`).join('')}</table></div>`
      : '<div class="panel empty">No analyses yet.</div>') +
    `<div class="panel"><h2>Offline evals</h2><p class="mut" style="margin:2px 0 8px">Run these from the app folder before and after changing a prompt. They read the prompts saved in the app database set in that folder's .env.</p>
      <pre class="prompt">python -m evals.run_hypothesis_eval\npython -m evals.run_analysis_eval</pre></div>`;
  $('#t-org').onchange = (e) => { TRACE_ORG = e.target.value; route(); };
  $$('tr.click[data-id]').forEach(tr => tr.onclick = () => openTrace(d.runs.find(r => r.id === tr.dataset.id)));
};

function openTrace(r) {
  const yes = (v) => v ? pill('Pass', 'ok') : pill('Fail', 'bad');
  const row = (k, v) => `<tr><th>${k}</th><td>${v}</td></tr>`;
  openDrawer(frame('Analysis ' + r.id, esc(r.org), [], '', `<div class="rp">${r.error ? `<div class="notebad">${esc(r.error)}</div>` : ''}
    <table class="t">${row('Status', esc(r.status))}${row('Model', `${esc(r.model)} (${esc(r.llm_mode)})`)}${row('Prompts', esc(r.prompts))}
      ${row('Model calls', r.requests)}${row('Tokens', fmt(r.tokens))}${r.cost_usd_est != null ? row('Est. cost', '$' + r.cost_usd_est) : ''}${row('Duration', (r.elapsed_s ?? '–') + 's')}
      ${row('Trace', r.trace_url ? `<a href="${esc(r.trace_url)}" target="_blank" rel="noopener">Open in Langfuse</a>` : 'Not recorded')}</table>
    ${r.claims != null ? `<h2>Scores</h2><table class="t">${row('Citation coverage', `${pct(r.coverage)} (${r.verified} of ${r.claims} numbers)`)}${row('Verifier', yes(r.passed))}${row('Report structure', yes(r.scores.schema_valid))}${row('No personal data', yes(r.scores.no_pii))}</table>` : ''}
    ${r.checkable ? '<h2>Check against ground truth</h2><p class="mut">The demo data was built with a known answer. This compares the sizing to it.</p><button class="btn" id="t-score">Run check</button><div id="t-box" style="margin-top:10px"></div>' : ''}</div>`));
  if (r.checkable) $('#t-score').onclick = (e) => busy(e.currentTarget, 'Checking…', async () => {
    const { score } = await api(`/api/internal/traces/${r.id}/score`);
    $('#t-box').innerHTML = !score ? '<span class="pill gray">Not scorable (this run has no sizing)</span>' :
      `<table class="t"><tr><th>Metric</th><th>Agent</th><th>Truth</th><th></th></tr>${score.rows.map(x => `<tr><td>${esc(x.metric)}</td><td>${fmt(x.got)}</td><td>${fmt(x.truth)}</td><td>${pill(x.ok ? 'match' : 'off', x.ok ? 'ok' : 'bad')}</td></tr>`).join('')}</table><p class="mut">${esc(score.tolerance_note)}</p>`;
  });
}

/* ---------------------------------------------------------------- spike checks */
ROUTES.spike = async () => {
  const last = await api('/api/internal/spike');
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
  $('#runall').onclick = (e) => busy(e.currentTarget, 'Running…', async () => draw(await api('/api/internal/spike', { method: 'POST' })));
};

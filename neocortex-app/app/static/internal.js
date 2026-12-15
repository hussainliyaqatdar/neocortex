// NeoCortex internal panel, for the engineering team. All dynamic text goes through esc() before it is placed into HTML.
const PAGES = [
  ['orgs', 'Organizations', 'building'],
  ['team', 'Internal team', 'users'],
  ['prompts', 'Agent prompts', 'pen'],
  ['traces', 'Traces and evals', 'activity'],
  ['spike', 'Spike checks', 'check'],
];
const ROUTES = {};
const statusKind = { pass: 'ok', fail: 'bad', warn: 'warn', skip: 'gray' };

(async function init() {
  const cfg = await boot();
  if (!cfg) return;
  wireSidebar();
  $('#nav').insertAdjacentHTML('beforeend', PAGES.map(p => `<a href="#${p[0]}" data-page="${p[0]}"><span class="ico">${ico(p[2])}</span>${esc(p[1])}</a>`).join(''));
  document.addEventListener('keydown', e => e.key === 'Escape' && closeDrawer());
  $('#scrim').onclick = () => closeDrawer();
  window.onhashchange = route;
  route();
})();

function route() {
  const [name, arg] = location.hash.slice(1).split('/');
  const pg = PAGES.find(p => p[0] === name) || PAGES[0];
  $$('#nav a[data-page]').forEach(a => a.classList.toggle('on', a.dataset.page === pg[0]));
  $('#ttl').textContent = 'Internal panel'; document.title = 'NeoCortex internal: ' + pg[1];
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
let TRACE_ORG = '', EV_GROUP = 'all', EV_TIMER = null;
const pct = (x) => x == null ? '–' : Math.round(x * 100) + '%';
const GROUPS = { all: 'All', agent: 'Agent workflow', ontology: 'Ontology inference', intake: 'Input check' };
const rateKind = (r) => r == null ? 'gray' : r >= 0.9 ? 'ok' : r >= 0.6 ? 'warn' : 'bad';
const TYPE_KIND = { Positive: 'info', Negative: 'warn' };

/* Start a batch. A live model costs money, so the server asks for a confirmation with the number of calls first. */
async function startEvals(ids, runs) {
  try {
    await api('/api/internal/evals/run', { method: 'POST', body: { ids, runs } });
  } catch (x) {
    if (!/Confirm to go on/.test(x.message)) throw x;
    if (!confirm(x.message + '\n\nThe key in use is billed per call.')) return false;
    await api('/api/internal/evals/run', { method: 'POST', body: { ids, runs, confirm_cost: true } });
  }
  return true;
}

function evalRow(e) {
  const none = e.runs === 0;
  const bar = none ? '<span class="mut">Not run yet</span>'
    : `<div class="evbar"><span style="width:${Math.round(e.rate * 100)}%" class="${rateKind(e.rate)}"></span></div>
       <b>${e.passed}/${e.runs}</b> <span class="sub2">${pct(e.rate)}</span>${e.runs < 10 ? `<div class="sub2">only ${e.runs} run${e.runs === 1 ? '' : 's'} so far</div>` : ''}`;
  const failing = Object.entries(e.failing).map(([k, n]) => `${esc(k.replace(/^\d+\. /, ''))} (${n})`).join(', ');
  return `<tr class="click" data-id="${esc(e.id)}"><td><b>${esc(e.title)}</b><div class="sub2">${esc(GROUPS[e.group])} &middot; ${e.source === 'sheet' ? 'from the sheet' : 'added'}</div></td>
    <td>${pill(e.type, TYPE_KIND[e.type])}</td><td style="min-width:150px">${bar}</td>
    <td class="sub2">${failing || (none ? '' : 'none')}</td>
    <td class="sub2">${e.last_at ? esc(ago(e.last_at)) : ''}${e.modes.length ? `<br>${e.modes.map(m => m === 'live' ? 'live model' : 'scripted').join(', ')}` : ''}</td>
    <td><button class="btn sm" data-run="${esc(e.id)}">Run 10×</button></td></tr>`;
}

function evalDrawer(e, runsPer) {
  const checks = e.checks.map((k, i) => {
    const name = `${i + 1}. ${k}`;
    const pass = e.recent.filter(r => Object.entries(r.checks).some(([n, v]) => n.startsWith(`${i + 1}. `) && v.ok)).length;
    return `<tr><td>${esc(k)}</td><td>${e.runs ? `${pass}/${e.runs}` : '–'}</td></tr>`;
  }).join('');
  const runs = e.recent.map((r, i) => {
    const bad = Object.entries(r.checks).filter(([, v]) => !v.ok);
    return `<details class="evrun"><summary>${pill(r.passed ? 'Pass' : 'Fail', r.passed ? 'ok' : 'bad')} <span class="sub2">${esc(when(r.at))}</span>
      ${r.trace_url ? `<a href="${esc(r.trace_url)}" target="_blank" rel="noopener">trace</a>` : ''}</summary>
      ${bad.length ? bad.map(([n, v]) => `<div class="sub2"><b>${esc(n.replace(/^\d+\. /, ''))}</b>: ${esc(v.detail)}</div>`).join('') : '<div class="sub2">Every check passed.</div>'}
      ${r.error ? `<div class="sub2">Error: ${esc(r.error)}</div>` : ''}</details>`;
  }).join('');
  openDrawer(frame(e.title, `${esc(GROUPS[e.group])} &middot; ${esc(e.type)}`, [], '', `<div class="rp">
    <p>${esc(e.description)}</p>
    ${e.input ? `<h2>Question put to the agent</h2><pre class="prompt">${esc(e.input)}</pre>` : ''}
    <h2>What good looks like</h2><p>${esc(e.ideal)}</p>
    <h2>Checks (a run passes only when all hold)</h2><table class="t"><tr><th>Check</th><th>Passed in last ${e.runs || runsPer} runs</th></tr>${checks}</table>
    <h2>Latest runs</h2>${runs || '<p class="mut">Not run yet.</p>'}
    <div class="btnrow" style="margin-top:12px"><button class="btn primary" id="ev-run1">Run ${runsPer} times</button></div></div>`));
  $('#ev-run1').onclick = (ev) => busy(ev.currentTarget, 'Starting…', async () => {
    try { if (await startEvals([e.id], runsPer)) { closeDrawer(true); route(); } } catch (x) { toast(x.message, true); }
  });
}

function pollEvalJob() {
  clearInterval(EV_TIMER);
  const tick = async () => {
    if (location.hash.slice(1).split('/')[0] !== 'traces') return clearInterval(EV_TIMER);
    const j = await api('/api/internal/evals/job').catch(() => null);
    const box = $('#ev-job');
    if (!j || !box) return;
    if (j.status === 'running') {
      box.innerHTML = `<div class="note"><b>Running evals.</b> ${esc(j.current || '')} &middot; ${j.done || 0} of ${j.total || '?'} runs done &middot; ${j.elapsed_s || 0}s</div>`;
    } else if (j.status === 'done' || j.status === 'failed') {
      clearInterval(EV_TIMER);
      box.innerHTML = j.status === 'failed' ? `<div class="notebad">The batch stopped: ${esc(j.error || '')}</div>` : '';
      if (j.status === 'done') route();
    }
  };
  EV_TIMER = setInterval(tick, 3000);
  tick();
}

ROUTES.traces = async () => {
  const [d, ev] = await Promise.all([api('/api/internal/traces' + (TRACE_ORG ? `?org_id=${encodeURIComponent(TRACE_ORG)}` : '')),
                                     api('/api/internal/evals')]);
  const s = d.summary;
  const stat = (label, value) => `<div class="kpi"><div class="c">${label}</div><div class="v">${value}</div></div>`;
  const shown = ev.evals.filter(e => EV_GROUP === 'all' || e.group === EV_GROUP);
  const ran = ev.evals.filter(e => e.runs > 0);
  const good = ran.filter(e => e.rate >= 0.9).length;
  const links = ev.langfuse;
  $('#page').innerHTML = head('Traces and evals', `How often each eval passes over its latest ${ev.runs_per_eval} runs, and how each analysis ran.`,
    `<select class="inp" id="t-org" style="width:auto"><option value="">All organizations</option>${d.orgs.filter(o => !o.name.startsWith('Eval: ')).map(o => `<option value="${esc(o.id)}" ${o.id === TRACE_ORG ? 'selected' : ''}>${esc(o.name)}</option>`).join('')}</select>`) +
    (links ? `<div class="note">Every analysis is one Langfuse trace, and every eval run is scored there (<code>eval_passed</code>). Open the <a href="${esc(links.dashboards)}" target="_blank" rel="noopener"><b>Langfuse dashboard</b></a>, or its <a href="${esc(links.scores)}" target="_blank" rel="noopener">scores</a> and <a href="${esc(links.datasets)}" target="_blank" rel="noopener">eval dataset</a>.</div>`
      : '<div class="notewarn">Tracing is off because Langfuse keys are not set.</div>') +
    `<div id="ev-job"></div>` +
    `<div class="panel"><div class="btnrow" style="justify-content:space-between;align-items:flex-start"><div><h2 style="margin:0">Evals</h2>
      <p class="mut" style="margin:2px 0 8px">Each eval is run ${ev.runs_per_eval} times. A run passes only when every one of its checks holds. Checks are deterministic: numbers are compared with answers computed from the data.</p></div>
      <button class="btn primary" id="ev-all">Run all ${ev.runs_per_eval}×</button></div>
      ${ev.live ? '' : '<div class="notewarn">No model key is set, so the scripted demo model answers. Its answers are canned: agent evals fail here by design and only prove the plumbing works. Ontology and input-check evals use rules and are meaningful.</div>'}
      <div class="stats">${stat('Evals', ev.evals.length)}${stat('Run at least once', ran.length)}${stat('Passing (90%+)', `${good}/${ran.length}`)}${stat('Runs recorded', ev.evals.reduce((a, e) => a + e.runs, 0))}${stat('Model', `<span style="font-size:15px">${esc(ev.model)}</span>`)}</div>
      <div class="btnrow" style="margin:6px 0 10px">${Object.entries(GROUPS).map(([k, v]) => `<button class="btn sm ${k === EV_GROUP ? 'primary' : ''}" data-g="${k}">${esc(v)}</button>`).join('')}</div>
      <div class="tblwrap"><table class="dt"><tr><th>Eval</th><th>Type</th><th>Pass rate</th><th>Checks that failed</th><th>Last run</th><th></th></tr>${shown.map(evalRow).join('')}</table></div></div>` +
    head('Recent analyses', 'How each analysis ran, what it cost and how its report scored. Eval runs are listed under their eval.') +
    `<div class="stats">${stat('Analyses', s.analyses)}${stat('Failed', s.failed)}${stat('Citation coverage', pct(s.citation_coverage))}${stat('Verifier pass rate', pct(s.verifier_pass_rate))}${stat('Average time', s.avg_seconds == null ? '–' : s.avg_seconds + 's')}${stat('Est. model cost', '$' + s.cost_usd_est)}</div>` +
    (d.runs.length ? `<div class="tblwrap"><table class="dt"><tr><th>Analysis</th><th>Result</th><th>Scores</th><th>Run</th></tr>${d.runs.map(r => `<tr class="click" data-rid="${esc(r.id)}">
      <td>${r.hypothesis == null ? '<span class="mut">Withheld: a source is not approved for the cloud</span>' : esc(r.hypothesis)}<div class="sub2">${esc(r.org)} &middot; ${esc(when(r.created_at))}</div></td>
      <td>${r.status === 'done' ? esc(r.verdict || '') : pill(r.status, r.status === 'failed' ? 'bad' : 'gray')}<div class="sub2">${r.confidence ? esc(r.confidence) + ' confidence' : ''}</div></td>
      <td>${r.claims != null ? pill(`${r.verified}/${r.claims}`, r.passed ? 'ok' : 'warn') : ''}<div class="sub2">prompts: ${esc(r.prompts)}</div></td>
      <td class="sub2">${r.requests} calls<br>${r.elapsed_s ?? '–'}s${r.cost_usd_est != null ? `, $${r.cost_usd_est}` : ''}</td></tr>`).join('')}</table></div>`
      : '<div class="panel empty">No analyses yet.</div>') +
    `<div class="panel"><h2>Run evals from a terminal</h2><p class="mut" style="margin:2px 0 8px">The same evals, saved to the same table. Edited prompts are what gets scored.</p>
      <pre class="prompt">python -m evals.run_suite\npython -m evals.run_suite --group ontology --runs 3</pre></div>`;
  $('#t-org').onchange = (e) => { TRACE_ORG = e.target.value; route(); };
  $$('button[data-g]').forEach(b => b.onclick = () => { EV_GROUP = b.dataset.g; route(); });
  $$('tr.click[data-id]').forEach(tr => tr.onclick = (x) => { if (x.target.closest('button')) return; evalDrawer(ev.evals.find(e => e.id === tr.dataset.id), ev.runs_per_eval); });
  $$('button[data-run]').forEach(b => b.onclick = () => busy(b, 'Starting…', async () => {
    try { if (await startEvals([b.dataset.run], ev.runs_per_eval)) route(); } catch (x) { toast(x.message, true); }
  }));
  $('#ev-all').onclick = (e) => busy(e.currentTarget, 'Starting…', async () => {
    try { if (await startEvals(shown.map(x => x.id), ev.runs_per_eval)) route(); } catch (x) { toast(x.message, true); }
  });
  $$('tr.click[data-rid]').forEach(tr => tr.onclick = () => openTrace(d.runs.find(r => r.id === tr.dataset.rid)));
  if (ev.job && ev.job.status === 'running') pollEvalJob();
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

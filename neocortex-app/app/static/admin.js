let CFG, OV;
const statusKind = { pass: 'ok', fail: 'bad', warn: 'warn', skip: 'gray' };

(async function init() {
  CFG = await boot('admin');
  if (!CFG) return;
  if (!CFG.roles.find(r => r.key === store.role).can_admin) {
    $('#view').innerHTML = `<div class="card"><h2>Admin only</h2><p>You are acting as a role without admin access. Switch to <b>Admin</b> in the top right.</p></div>`;
    $('#tabs').hidden = true; return;
  }
  OV = await api('/api/admin/overview');
  document.querySelectorAll('#tabs button').forEach(b => b.onclick = () => {
    document.querySelectorAll('#tabs button').forEach(x => x.classList.toggle('on', x === b)); show(b.dataset.t);
  });
  show('spike');
})();

function show(t) { ({ spike, connectors, dict, access, traces })[t](); }

async function spike() {
  const last = await api('/api/admin/spike');
  const v = $('#view');
  v.innerHTML = `<div class="card"><h2>Phase 0 spike checks</h2>
    <p class="muted">Each check answers one exit question from the PRD. Skipped means a key is missing. Warn means the risk is real but the design already handles it.</p>
    <div class="row"><button class="primary" id="runall">Run all checks</button><span class="muted" id="when"></span></div>
    <div id="res" style="margin-top:12px"></div></div>`;
  const draw = (d) => {
    if (!d.results) { $('#res').innerHTML = '<p class="muted">Not run yet.</p>'; return; }
    $('#when').textContent = `Last run: ${d.at}`;
    const c = d.results.reduce((a, r) => (a[r.status] = (a[r.status] || 0) + 1, a), {});
    $('#res').innerHTML = `<p>${Object.entries(c).map(([k, n]) => pill(`${n} ${k}`, statusKind[k])).join(' ')}</p>
      <table><tr><th>Check</th><th>Result</th><th>Detail</th><th>Exit gate</th></tr>${d.results.map(r => `<tr><td><b>${esc(r.title)}</b></td>
      <td>${pill(r.status, statusKind[r.status])}<div class="muted">${r.ms} ms</div></td><td>${esc(r.detail)}</td><td class="muted">${esc(r.gate)}</td></tr>`).join('')}</table>`;
  };
  draw(last);
  $('#runall').onclick = async (e) => {
    e.target.disabled = true; e.target.textContent = 'Running...';
    try { draw(await api('/api/admin/spike', { method: 'POST' })); } catch (x) { $('#res').innerHTML = `<div class="err">${esc(x.message)}</div>`; }
    e.target.disabled = false; e.target.textContent = 'Run all checks';
  };
}

function connectors() {
  const c = OV.connectors.map(x => `<tr><td><b>${esc(x.name)}</b><div class="muted">${esc(x.category)}</div></td><td>${esc(x.type)}</td>
    <td>${pill(x.status, x.status === 'connected' ? 'ok' : 'warn')}</td><td>${esc(x.detail)}${Object.keys(x.tables).length ? `<div class="muted">${Object.entries(x.tables).map(([k, n]) => `${esc(k)}: ${fmt(n)}`).join(', ')}</div>` : ''}</td></tr>`).join('');
  $('#view').innerHTML = `<div class="card"><h2>Connectors</h2><table><tr><th>Name</th><th>Type</th><th>Status</th><th>Detail</th></tr>${c}</table>
    <h3>Planned (Phase 1 and later)</h3><p>${OV.planned_connectors.map(p => pill(p, 'gray')).join(' ')}</p>
    <div class="note">Phase 0 proves the two P0 sources only. Adding and editing connectors in this panel is a Phase 1 feature.</div></div>`;
}

function dict() {
  const t = Object.entries(OV.dictionary).map(([name, d]) => `<h3>${esc(name)} ${pill(d.status, d.status === 'Approved' ? 'ok' : 'warn')}</h3><p class="muted">${esc(d.description)}</p>
    <table><tr><th>Column</th><th>Description</th><th>PII</th></tr>${d.columns.map(c => `<tr><td><span class="tag">${esc(c.name)}</span></td><td>${esc(c.description)}</td><td>${c.pii ? pill('PII', 'bad') : ''}</td></tr>`).join('')}</table>`).join('');
  const m = OV.metrics.map(x => `<tr><td><b>${esc(x.name)}</b></td><td>${esc(x.definition)}</td><td>${pill(x.status, x.status === 'Approved' ? 'ok' : 'warn')}</td></tr>`).join('');
  $('#view').innerHTML = `<div class="card"><h2>Metric definitions</h2><table><tr><th>Metric</th><th>Definition</th><th>Status</th></tr>${m}</table></div>
    <div class="card"><h2>Data dictionary</h2><p class="muted">Read from <span class="tag">app/context/dictionary.yaml</span>. Only approved entries reach the agent. Editing in the UI is Phase 1.</p>${t}</div>`;
}

function access() {
  const rows = OV.roles.map(r => `<tr><td><b>${esc(r.label)}</b><div class="muted">${esc(r.description)}</div></td>
    <td>${r.tables.map(t => `<span class="tag">${esc(t)}</span>`).join(' ') || '<span class="muted">none</span>'}</td>
    <td>${Object.entries(r.denied_columns).map(([t, cs]) => `<span class="tag">${esc(t)}.${esc(cs.join(', '))}</span>`).join(' ') || '<span class="muted">none</span>'}</td>
    <td>${pill('SQL', r.sources.sql ? 'ok' : 'gray')} ${pill('Calls', r.sources.calls ? 'ok' : 'gray')} ${r.can_admin ? pill('Admin', 'info') : ''}</td></tr>`).join('');
  $('#view').innerHTML = `<div class="card"><h2>Roles and access policy</h2>
    <table><tr><th>Role</th><th>Tables</th><th>Hidden columns</th><th>Sources</th></tr>${rows}</table>
    <div class="note" style="margin-top:12px">The role switch in the top bar simulates a signed-in user. Every tool call is checked against the policy, the SQL guard enforces it on the query, and the report states what the role could not see. To try it: run the same hypothesis as the PM and as the limited PM, then compare confidence and the access notices.</div></div>`;
}

function traces() {
  $('#view').innerHTML = `<div class="card"><h2>Traces and evals</h2>
    <p>${CFG.langfuse ? `Tracing is on. Every run is one Langfuse trace with spans for each agent step, tool call, and model call. The verifier scores <span class="tag">citation_coverage</span> and <span class="tag">verifier_passed</span> are attached to the trace.<br><br>
      <a href="${esc(CFG.langfuse_host)}" target="_blank" rel="noopener">Open Langfuse Cloud</a>` :
      `Tracing is off because Langfuse keys are not set. Add <span class="tag">LANGFUSE_PUBLIC_KEY</span> and <span class="tag">LANGFUSE_SECRET_KEY</span> and restart.`}</p>
    <div class="note">Admin-built evals (datasets, judges, run comparison) are Phase 3. In Phase 0 the ground-truth check on each report is the eval: it compares the agent's numbers to values the synthetic data was built to produce.</div></div>`;
}

// NeoCortex Ask workspace. All dynamic text goes through esc() before it is placed into HTML.
let CFG, ME;
const RUNS = {};            // run id -> latest data from the API
const TURNS = [];           // turns shown in the thread
let drawer = { run: null, tab: 'report' };

const PHASE = { Planner: 'Planning the test', 'Lead analyst': 'Choosing specialists', Transactions: 'Looking at orders', Usage: 'Looking at product usage',
  'Support and feedback': 'Reading tickets and feedback', Calls: 'Searching call notes', Sizing: 'Sizing the opportunity', Writer: 'Writing the report' };
const KIND = { sql: 'SQL', calls: 'Calls', python: 'Python', usage: 'Analytics', tickets: 'Tickets', feedback: 'Surveys' };
const VKIND = { Supported: 'ok', 'Partially supported': 'info', 'Not supported': 'bad', Inconclusive: 'warn' };
const CKIND = { High: 'ok', Medium: 'info', Low: 'warn' };
const dotClass = (r) => r.status === 'running' || r.status === 'queued' ? 'running' : r.status === 'failed' ? 'failed' : (r.verdict || '').split(' ')[0];

(async function init() {
  CFG = await boot();
  if (!CFG) return;
  ME = await api('/api/me');
  wireSidebar();
  const canRun = CFG.user.permissions.includes('run_analysis') && ME.actions.run;
  const src = [['Warehouse', ME.sources.warehouse], ['Tickets', ME.sources.tickets], ['Calls (Granola)', ME.sources.calls],
    ...[['Product analytics', ME.sources.clickstream], ['Surveys (Hotjar)', ME.sources.recordings]].filter(x => x[1])];
  $('#crow').innerHTML = src.map(([n, on]) => `<span class="chip ${on ? '' : 'off'}" title="${on ? 'Available to you' : 'Not available to you'}"><i></i>${esc(n)}</span>`).join('') +
    `<button class="send" id="send" aria-label="Run analysis">&#8593;</button>`;
  if (!canRun) {
    $('#hyp').disabled = true; $('#send').disabled = true;
    $('#hyp').placeholder = 'Your account can read reports but cannot start analyses.';
  }
  const tags = ['Funnel', 'Voice of customer', 'Segments'];
  $('#examples').innerHTML = CFG.examples.map((e, i) => `<button class="ex"><span class="k">${tags[i % 3]}</span><span>${esc(e)}</span></button>`).join('');
  if (canRun) document.querySelectorAll('.ex').forEach((b, i) => b.onclick = () => { $('#hyp').value = CFG.examples[i]; grow(); $('#hyp').focus(); });
  if (ME.notes && ME.notes.length) $('.hint').textContent = ME.notes[0];

  $('#send').onclick = send;
  const ta = $('#hyp');
  ta.addEventListener('input', () => { grow(); $('#reject').hidden = true; });
  ta.addEventListener('keydown', (e) => { if (e.key === 'Enter' && !e.shiftKey) { e.preventDefault(); send(); } });
  $('#new').onclick = newThread;
  $('#q').oninput = renderHistory;
  document.addEventListener('keydown', e => e.key === 'Escape' && closeDrawer());
  if (['admin', 'reviewer'].includes(CFG.user.role)) {
    $('#scope').hidden = false;
    $$('#scope button').forEach(b => b.onclick = async () => {
      SCOPE = b.dataset.s; $$('#scope button').forEach(x => x.className = x === b ? 'on inherit' : ''); await loadHistory();
    });
  }
  await loadHistory();
  if (location.hash.length > 1) openExisting(location.hash.slice(1));
})();

function grow() { const t = $('#hyp'); t.style.height = 'auto'; t.style.height = Math.min(t.scrollHeight, 200) + 'px'; t.style.overflowY = t.scrollHeight > 200 ? 'auto' : 'hidden'; }

/* ------------------------------------------------------------ history */
let HIST = [], SCOPE = 'mine';
async function loadHistory() { HIST = await api('/api/runs' + (SCOPE === 'all' ? '?scope=all' : '')); renderHistory(); }
function renderHistory() {
  const q = ($('#q').value || '').toLowerCase();
  const list = HIST.filter(r => !q || r.hypothesis.toLowerCase().includes(q));
  const cur = TURNS.map(t => t.id);
  $('#recents').innerHTML = list.length ? `<h4>Recent analyses</h4>` + list.map(r =>
    `<button class="ritem ${cur.includes(r.id) ? 'on' : ''}" data-id="${esc(r.id)}"><span class="dot ${dotClass(r)}"></span><span class="t">${esc(r.hypothesis)}${r.owner ? `<small>${esc(r.owner)}</small>` : ''}</span></button>`).join('')
    : `<h4>Recent analyses</h4><div class="mut" style="padding:4px 10px">${q ? 'No matches.' : 'Nothing yet. Run your first analysis.'}</div>`;
  document.querySelectorAll('.ritem').forEach(b => b.onclick = () => { $('#app').classList.remove('side-show'); openExisting(b.dataset.id); });
}

/* ------------------------------------------------------------ thread */
function setHome(on) { $('#home').hidden = !on; }
function newThread() {
  TURNS.forEach(t => clearInterval(t.timer)); TURNS.length = 0;
  $('#thread').innerHTML = ''; setHome(true); closeDrawer(); location.hash = ''; $('#ttl').textContent = 'New analysis';
  renderHistory(); $('#reject').hidden = true; $('#hyp').focus();
}
function openExisting(id) {
  TURNS.forEach(t => clearInterval(t.timer)); TURNS.length = 0; $('#thread').innerHTML = ''; closeDrawer();
  const r = HIST.find(x => x.id === id);
  startTurn(id, r ? r.hypothesis : '…');
}

async function send() {
  const h = $('#hyp').value.trim();
  if ($('#send').disabled) return;
  $('#reject').hidden = true;
  if (h.length < 10) { $('#hyp').focus(); return flash('Write a hypothesis of at least 10 characters.'); }
  $('#send').disabled = true;
  const hint = $('.hint').textContent;
  $('.hint').textContent = 'Checking your hypothesis…';
  try {
    const { id } = await api('/api/runs', { method: 'POST', body: { hypothesis: h } });
    $('#hyp').value = ''; grow();
    startTurn(id, h);
    loadHistory();
  } catch (e) {
    $('.hint').textContent = hint;
    if (e.detail && e.detail.code === 'not_hypothesis') showReject(e.detail);
    else flash(e.message);
  } finally {
    if ($('.hint').textContent === 'Checking your hypothesis…') $('.hint').textContent = hint;
    $('#send').disabled = false;
  }
}
function showReject(x) {
  const box = $('#reject');
  box.innerHTML = `<b>${esc(x.message)}</b><div>${esc(x.reason)}</div>${x.suggestion ? `<div class="sugg"><span>Try: ${esc(x.suggestion)}</span><button class="btn sm" id="usesugg">Use this</button></div>` : ''}`;
  box.hidden = false;
  if (x.suggestion) $('#usesugg').onclick = () => { $('#hyp').value = x.suggestion; box.hidden = true; grow(); $('#hyp').focus(); };
}
function flash(msg) { const o = $('.hint'); const old = o.textContent; o.textContent = msg; o.style.color = 'var(--bad)'; setTimeout(() => { o.textContent = old; o.style.color = ''; }, 3500); }

function startTurn(id, hyp) {
  setHome(false);
  location.hash = id;
  const el = document.createElement('div');
  el.className = 'turn';
  el.innerHTML = `<div class="u"><div class="bubble">${esc(hyp)}</div></div>
    <div class="a"><div class="av">N</div><div class="body">
      <div class="act open"><button class="act-h"><span class="spin"></span><span class="at">Starting…</span><span class="chev">&#9656;</span></button><ul class="steps"></ul></div>
      <div class="ans"></div></div></div>`;
  $('#thread').appendChild(el);
  const t = { id, el, after: 0, steps: 0, byId: {}, phase: '', sizes: { sql: 0, calls: 0, python: 0 } };
  TURNS.push(t);
  $('#ttl').textContent = hyp.length > 70 ? hyp.slice(0, 68) + '…' : hyp;
  el.querySelector('.act-h').onclick = () => el.querySelector('.act').classList.toggle('open');
  scrollEnd();
  const tick = async () => {
    let d;
    try { d = await api(`/api/runs/${id}?after=${t.after}`); }
    catch (e) { clearInterval(t.timer); el.querySelector('.ans').innerHTML = `<div class="errbox">${esc(e.message)}</div>`; return; }
    RUNS[id] = { ...(RUNS[id] || {}), ...d, events: undefined };
    t.after += d.events.length;
    addEvents(t, d.events);
    if (d.status === 'done' || d.status === 'failed') { clearInterval(t.timer); finish(t, RUNS[id]); loadHistory(); }
  };
  tick(); t.timer = setInterval(tick, 800);
}
const scrollEnd = () => { const s = $('#scroller'); requestAnimationFrame(() => s.scrollTo({ top: s.scrollHeight, behavior: 'smooth' })); };

function li(t, cls, ic, html, id) {
  const x = document.createElement('li'); x.className = cls || '';
  x.innerHTML = `<span class="ic">${ic}</span>${html}`;
  if (id) { x.classList.add('ev'); x.onclick = () => openDrawer(t.id, 'evidence', id); }
  t.el.querySelector('.steps').appendChild(x); t.steps++; return x;
}
function addEvents(t, evs) {
  const head = t.el.querySelector('.at');
  for (const e of evs) {
    if (e.type === 'agent' && e.status === 'start') { t.phase = PHASE[e.name] || e.name; head.textContent = t.phase + '…'; li(t, 'phase', '&#9679;', `<span>${esc(t.phase)}</span>`); }
    else if (e.type === 'spec') li(t, '', '&#10003;', `<span class="l">Structured the hypothesis. Sources: ${esc((e.spec.sources_needed || []).join(', '))}</span>`);
    else if (e.type === 'tool' && e.status === 'running') {
      t.byId[e.id] = li(t, '', '<span class="spin" style="width:10px;height:10px;display:inline-block"></span>', `<span class="tagid">${esc(e.id)}</span><span class="l">${esc(e.label || e.name)}</span>`, e.id);
      const k = { run_sql: 'sql', search_call_notes: 'calls', run_python: 'python', run_code: 'python' }[e.name]; if (k) t.sizes[k]++;
    } else if (e.type === 'tool' && e.status === 'done') {
      const x = t.byId[e.id];
      if (x) { x.querySelector('.ic').innerHTML = '<span class="check">&#10003;</span>'; x.insertAdjacentHTML('beforeend', `<span class="m">${e.rows != null ? e.rows + ' rows' : ''}${e.ms ? ', ' + e.ms + ' ms' : ''}</span>`); }
      else li(t, '', '<span class="check">&#10003;</span>', `<span class="l">${esc(e.label || e.name)}</span>`);
    } else if (e.type === 'tool' && e.status === 'error') {
      const x = t.byId[e.id]; if (x) { x.querySelector('.ic').innerHTML = '<span style="color:var(--bad)">&#10007;</span>'; x.insertAdjacentHTML('beforeend', `<span class="m">${esc(e.detail || 'refused')}</span>`); }
    } else if (e.type === 'verify') li(t, '', e.passed ? '<span class="check">&#10003;</span>' : '!', `<span class="l">Verified every number: ${e.verified} of ${e.total} claims match their source</span>`);
    else if (e.type === 'status' && e.message && !e.final && e.message !== 'Run started') li(t, '', '&#8226;', `<span class="m">${esc(e.message)}</span>`);
    else if (e.type === 'error') li(t, '', '<span style="color:var(--bad)">&#10007;</span>', `<span>${esc(e.message)}</span>`);
  }
  scrollEnd();
}

function finish(t, d) {
  const act = t.el.querySelector('.act');
  act.classList.remove('open');
  const secs = d.elapsed_s != null ? ` in ${d.elapsed_s}s` : '';
  act.querySelector('.act-h').innerHTML = `<span class="${d.status === 'done' ? 'check' : ''}" style="${d.status === 'failed' ? 'color:var(--bad)' : ''}">${d.status === 'done' ? '&#10003;' : '&#10007;'}</span>
    <span class="at">${d.status === 'done' ? 'Analysed' : 'Stopped'}${secs} &middot; ${t.steps} steps${t.sizes.sql ? `, ${t.sizes.sql} queries` : ''}${t.sizes.calls ? `, ${t.sizes.calls} call search` : ''}${t.sizes.python ? `, ${t.sizes.python} computation${t.sizes.python > 1 ? 's' : ''}` : ''}</span><span class="chev">&#9656;</span>`;
  const ans = t.el.querySelector('.ans');
  if (d.status === 'failed') {
    ans.innerHTML = `<div class="errbox"><b>The analysis did not finish.</b><br>${esc(d.error || 'Unknown error')}</div><button class="btn" data-retry>Try again</button> <button class="btn" data-trail>View audit trail</button>`;
    ans.querySelector('[data-trail]').onclick = () => openDrawer(t.id, 'audit');
    ans.querySelector('[data-retry]').onclick = () => { $('#hyp').value = d.hypothesis; grow(); send(); };
    return;
  }
  const r = d.report, v = d.verification;
  ans.innerHTML = `<p class="lead">${esc(r.headline)}</p><p class="sub">${esc(r.recommendation_summary)}</p>
    ${(r.access_gaps || []).filter(g => !g.startsWith('Restricted')).map(g => `<div class="gapnote">${esc(g)}</div>`).join('')}
    <button class="rcard" data-open><div class="tile">&#9638;</div><div><div class="tt">Hypothesis report</div>
      <div class="ss"><span class="pill ${VKIND[r.verdict] || 'gray'}">${esc(r.verdict)}</span> <span class="pill ${CKIND[r.confidence] || 'gray'}">${esc(r.confidence)} confidence</span> &nbsp;${v.verified}/${v.total_claims} numbers verified</div></div>
      <span class="go">Open &#8250;</span></button>
    <div class="meta">${CAN_EXPORT() ? '<button data-copy>Copy report</button><button data-dl>Download .md</button>' : ''}
      ${d.trace_url ? `<a href="${esc(d.trace_url)}" target="_blank" rel="noopener">View trace</a>` : ''}
      <span>${d.usage.requests} model calls${d.cost_usd_est != null ? ', est. $' + d.cost_usd_est : ''}</span></div>`;
  ans.querySelector('[data-open]').onclick = () => openDrawer(t.id, 'report');
  if (CAN_EXPORT()) {
    ans.querySelector('[data-copy]').onclick = (e) => copyReport(d, e.target);
    ans.querySelector('[data-dl]').onclick = () => download(d);
  }
  if (TURNS[TURNS.length - 1] === t) openDrawer(t.id, 'report');
  scrollEnd();
}

/* ------------------------------------------------------------ drawer */
function closeDrawer() { $('#app').classList.remove('drawer-open'); drawer.run = null; document.querySelectorAll('.rcard').forEach(c => c.classList.remove('on')); }
function openDrawer(id, tab, focusId) {
  const d = RUNS[id]; if (!d || (!d.report && tab !== 'audit')) return;
  drawer = { run: id, tab };
  $('#app').classList.add('drawer-open');
  document.querySelectorAll('.turn').forEach((el, i) => el.querySelector('.rcard')?.classList.toggle('on', TURNS[i] && TURNS[i].id === id));
  renderDrawer(focusId);
}
function renderDrawer(focusId) {
  const d = RUNS[drawer.run], r = d.report, nEv = Object.keys(d.queries || {}).length;
  const tabs = r ? [['report', 'Report'], ['evidence', `Evidence<span class="n">${nEv}</span>`], ['audit', 'Audit']] : [['audit', 'Audit']];
  $('#drawer').innerHTML = `<div class="d-hd"><div class="tile">&#9638;</div><div class="dt"><b>${r ? 'Hypothesis report' : 'Analysis that did not finish'}</b><span>${esc(d.hypothesis.slice(0, 90))}</span></div>
      ${r && CAN_EXPORT() ? '<button class="iconbtn" data-act="copy" title="Copy as Markdown">&#10064;</button><button class="iconbtn" data-act="dl" title="Download">&#8681;</button>' : ''}<button class="iconbtn" data-act="close" title="Close">&#10005;</button></div>
    <div class="d-tabs">${tabs.map(([k, l]) => `<button data-tab="${k}" class="${drawer.tab === k ? 'on' : ''}">${l}</button>`).join('')}</div>
    <div class="d-bd" id="dbd">${drawer.tab === 'report' ? reportTab(d) : drawer.tab === 'evidence' ? evidenceTab(d) : auditTab(d)}</div>`;
  const dr = $('#drawer');
  dr.querySelectorAll('[data-tab]').forEach(b => b.onclick = () => { drawer.tab = b.dataset.tab; renderDrawer(); });
  dr.querySelector('[data-act=close]').onclick = closeDrawer;
  if (r && CAN_EXPORT()) {
    dr.querySelector('[data-act=dl]').onclick = () => download(d);
    dr.querySelector('[data-act=copy]').onclick = (e) => copyReport(d, e.currentTarget, true);
  }
  dr.querySelectorAll('.cite').forEach(b => b.onclick = () => { drawer.tab = 'evidence'; renderDrawer(b.dataset.q); });
  dr.querySelectorAll('.ev-h').forEach(h => h.onclick = () => h.parentElement.classList.toggle('open'));
  const trail = dr.querySelector('#trail'); if (trail) loadTrail(d.id, trail);
  const sb = dr.querySelector('#scorebtn'); if (sb) sb.onclick = () => ground(d, dr.querySelector('#scorebox'));
  if (focusId) { const it = dr.querySelector(`[data-ev="${CSS.escape(focusId)}"]`); if (it) { it.classList.add('open', 'hl'); it.scrollIntoView({ block: 'start' }); } }
}

const cite = (id, bad) => `<button class="cite ${bad ? 'bad' : ''}" data-q="${esc(id)}" title="Open evidence ${esc(id)}">${esc(id)}</button>`;
function reportTab(d) {
  const r = d.report, v = d.verification, bad = new Set((v.unverified || []).map(b => b.text)), s = r.sizing;
  const claim = (c) => `<li>${esc(c.text)} ${cite(c.query_id, bad.has(c.text))}</li>`;
  let h = `<div class="rp"><div class="banner-v ${VKIND[r.verdict] || 'info'}"><div class="vtop"><span class="pill ${VKIND[r.verdict] || 'gray'}">${esc(r.verdict)}</span>
      <span class="pill ${CKIND[r.confidence] || 'gray'}">${esc(r.confidence)} confidence</span><span class="pill ${v.passed ? 'ok' : 'warn'}">${v.verified}/${v.total_claims} numbers verified</span></div>
      <p class="hl">${esc(r.headline)}</p></div>
    <h2>Summary</h2><p style="margin:0 0 8px">${esc(r.recommendation_summary)}</p>
    <ul>${(r.confidence_reasons || []).map(x => `<li class="mut">${esc(x)}</li>`).join('')}</ul>
    ${(r.access_gaps || []).map(g => `<div class="gapnote">${esc(g)}</div>`).join('')}
    <p class="mut">Understood as: ${esc(r.hypothesis_as_understood)}</p>
    <h2>Impact sizing</h2>`;
  if (s.can_size && (s.unit_orders || s.unit_revenue)) {
    h += `<div class="kpis">${['low', 'base', 'high'].map(k => `<div class="kpi ${k === 'base' ? 'base' : ''}"><div class="c">${k} case</div><div class="v">${s.unit_orders ? fmt(s.unit_orders[k]) : '$' + fmt(s.unit_revenue[k])}</div><div class="l">${s.unit_orders ? 'lost orders' + (s.unit_revenue ? ', about $' + fmt(s.unit_revenue[k]) : '') : 'revenue at stake'}</div></div>`).join('')}</div>
      <p class="mut" style="margin-top:10px">${esc(s.formula)} Computed in the sandbox: ${[...new Set(s.claims.map(c => c.query_id))].map(i => cite(i)).join('')}</p>
      <h3>Assumptions</h3><ul>${s.assumptions.map(a => `<li>${esc(a)}</li>`).join('')}</ul>`;
  } else h += `<div class="note">Cannot be sized. ${esc(s.reason)}</div>`;
  h += `<h2>Evidence</h2>` + r.evidence.map(sec => `<h3>${esc(sec.title)}</h3><ul>${sec.claims.map(claim).join('')}</ul>`).join('');
  h += `<h2>Do the sources agree?</h2><table class="t"><tr><th>Source</th><th>Signal</th><th>Stance</th></tr>${r.triangulation.map(t =>
    `<tr><td>${esc(t.source)}</td><td>${esc(t.signal)}</td><td><span class="pill ${{ supports: 'ok', 'partly supports': 'info', silent: 'gray', contradicts: 'bad' }[t.stance] || 'gray'}">${esc(t.stance)}</span></td></tr>`).join('')}</table>
    <h2>Recommendations</h2>${r.recommendations.map((x, i) => `<div class="rec"><b class="rt">${i + 1}. ${esc(x.title)}</b><dl><dt>Impact</dt><dd>${esc(x.impact)}</dd><dt>Effort</dt><dd>${esc(x.effort)}</dd><dt>Risks</dt><dd>${esc(x.risks)}</dd><dt>Validate by</dt><dd>${esc(x.validation)}</dd></dl></div>`).join('')}
    <h2>Limitations</h2><ul>${r.limitations.map(l => `<li>${esc(l)}</li>`).join('')}</ul></div>`;
  return h;
}
function evidenceTab(d) {
  const qs = Object.values(d.queries || {});
  return `<div class="rp"><p class="mut">Every number in the report links to one of these. Personal data was redacted before the model saw it.</p>` + qs.map(q => {
    const kind = KIND[q.kind] || q.kind;
    const rows = q.columns && q.columns.length ? `<h3>Result${q.truncated ? ' (truncated)' : ''}</h3><div class="scroll"><table class="t"><tr>${q.columns.map(c => `<th>${esc(c)}</th>`).join('')}</tr>${q.rows.slice(0, 50).map(r => `<tr>${r.map(c => `<td>${fmt(c)}</td>`).join('')}</tr>`).join('')}</table></div>` : '';
    return `<div class="ev-item" data-ev="${esc(q.id)}"><button class="ev-h"><span class="k">${esc(kind)}</span><span class="tagid">${esc(q.id)}</span><span class="tt">${esc(q.title)}</span><span class="chev">&#9656;</span></button>
      <div class="ev-b">${q.error ? `<div class="errbox">${esc(q.error)}</div>` : `<div class="mut">${q.row_count ?? 0} rows${q.ms ? ', ' + q.ms + ' ms' : ''}</div>`}
      <h3>${{ sql: 'Query', python: 'Code', usage: 'Tool call' }[q.kind] || 'Keywords'}</h3><pre>${esc(q.input)}</pre>${rows}</div></div>`;
  }).join('') + `</div>`;
}
const STEP = { 'input.check': 'Input checked', 'run.start': 'Analysis started', 'tool.get_schema': 'Read the data dictionary',
  'tool.run_sql': 'Queried the warehouse', 'tool.search_call_notes': 'Searched call notes', 'tool.run_python': 'Ran a computation', 'tool.submit_findings': 'Submitted findings',
  'run.finish': 'Analysis finished', 'run.export': 'Report exported', 'tool.run_code': 'Ran analysis code', 'tool.list_usage_tools': 'Read the analytics tool list',
  'tool.query_usage': 'Queried product analytics', 'tool.search_support_tickets': 'Searched support tickets', 'tool.search_survey_feedback': 'Searched survey feedback' };
function stepNote(e) {
  const x = e.detail || {}, out = [];
  if (x.reason) out.push(x.reason);
  if (x.tables) out.push('tables: ' + x.tables.join(', '));
  if (x.rows != null) out.push(x.rows + ' rows');
  if (x.masked && x.masked.length) out.push('masked: ' + x.masked.join(', '));
  if (x.keywords) out.push('keywords: ' + x.keywords.join(', '));
  if (x.status) out.push(x.status);
  return out.join(' · ');
}
async function loadTrail(id, box) {
  try {
    const { items } = await api(`/api/runs/${id}/audit`);
    box.innerHTML = items.length ? items.map(e => `<details class="trail"><summary><span class="when">${esc(new Date(e.ts).toLocaleTimeString())}</span>
        <span class="what">${esc(STEP[e.action] || e.action)}<small>${esc(e.user_email || e.actor_type)}${e.agent_id ? ' via ' + esc(e.agent_id) : ''}</small>${stepNote(e) ? `<small>${esc(stepNote(e))}</small>` : ''}</span>
        <span class="dec-${esc(e.decision)}">${esc(e.decision)}</span></summary>
        <pre>${esc(JSON.stringify(e.detail, null, 2))}\nentry ${e.seq}, hash ${esc(e.hash.slice(0, 20))}…</pre></details>`).join('') : '<p class="mut">No entries.</p>';
  } catch (x) { box.innerHTML = `<div class="errbox">${esc(x.message)}</div>`; }
}
function auditTab(d) {
  const v = d.verification, u = d.usage;
  const trail = `<h2>Audit trail</h2><p class="mut">Every step taken for this analysis, by whom and through which agent. Entries are hash-chained.</p><div id="trail"><p class="mut">Loading…</p></div>`;
  if (!d.report) return `<div class="rp"><div class="gapnote">${esc(d.error || 'The analysis did not finish.')}</div>${trail}</div>`;
  return `<div class="rp">${trail}<h2>Number verification</h2><p>${v.verified} of ${v.total_claims} claims matched the cited query result (${Math.round(v.coverage * 100)}%). ${v.passed ? '<span class="pill ok">Passed</span>' : '<span class="pill warn">Needs review</span>'}</p>
    ${(v.unverified || []).map(b => `<div class="gapnote">${esc(b.text)}: ${esc(b.problem)}</div>`).join('')}
    <h2>Run details</h2><table class="t"><tr><th>Model</th><td>${esc(d.model)} (${esc(d.llm_mode)})</td></tr><tr><th>Access profile</th><td>${esc(d.role)}</td></tr>
      <tr><th>Model calls</th><td>${u.requests}</td></tr><tr><th>Tokens</th><td>${fmt(u.input_tokens)} in, ${fmt(u.output_tokens)} out</td></tr>
      ${d.cost_usd_est != null ? `<tr><th>Est. cost</th><td>$${d.cost_usd_est}</td></tr>` : ''}<tr><th>Duration</th><td>${d.elapsed_s}s</td></tr>
      <tr><th>Trace</th><td>${d.trace_url ? `<a href="${esc(d.trace_url)}" target="_blank" rel="noopener">Open in Langfuse</a>` : 'Not configured'}</td></tr></table>
    <h2>Check against ground truth</h2><p class="mut">The demo data was built with a known answer. This compares the agent's numbers to it.</p>
    <button class="btn" id="scorebtn">Run check</button><div id="scorebox" style="margin-top:10px"></div></div>`;
}
async function ground(d, box) {
  const { score } = await api(`/api/runs/${d.id}/score`);
  box.innerHTML = !score ? '<span class="pill gray">Not scorable (this run has no sizing)</span>' :
    `<table class="t"><tr><th>Metric</th><th>Agent</th><th>Truth</th><th></th></tr>${score.rows.map(x => `<tr><td>${esc(x.metric)}</td><td>${fmt(x.got)}</td><td>${fmt(x.truth)}</td><td><span class="pill ${x.ok ? 'ok' : 'bad'}">${x.ok ? 'match' : 'off'}</span></td></tr>`).join('')}</table><p class="mut">${esc(score.tolerance_note)}</p>`;
}

/* ------------------------------------------------------------ export (checked and logged on the server) */
const CAN_EXPORT = () => CFG.user.permissions.includes('export') && ME.actions.export;
async function reportText(d) {
  const r = await fetch(`/api/runs/${d.id}/export`, { headers: { 'x-nc-csrf': '1' } });
  if (!r.ok) throw new Error((await r.json().catch(() => ({}))).detail || 'Export is not allowed.');
  return r.text();
}
async function copyReport(d, btn, icon) {
  try {
    await navigator.clipboard?.writeText(await reportText(d));
    const old = btn.innerHTML; btn.innerHTML = icon ? '&#10003;' : 'Copied'; setTimeout(() => btn.innerHTML = old, 1400);
  } catch (e) { toast(e.message, true); }
}
async function download(d) {
  try {
    const a = document.createElement('a');
    a.href = URL.createObjectURL(new Blob([await reportText(d)], { type: 'text/markdown' }));
    a.download = `neocortex-report-${d.id}.md`; a.click(); setTimeout(() => URL.revokeObjectURL(a.href), 2000);
  } catch (e) { toast(e.message, true); }
}

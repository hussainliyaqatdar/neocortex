// Shared helpers. All dynamic text is escaped before it goes into HTML.
const $ = (s, el = document) => el.querySelector(s);
const esc = (v) => String(v ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const fmt = (n) => (typeof n === 'number' ? n.toLocaleString(undefined, {maximumFractionDigits: 2}) : esc(n));

const store = { get role() { return localStorage.getItem('nc_role') || 'pm'; }, set role(v) { localStorage.setItem('nc_role', v); } };

async function api(path, opts = {}) {
  const r = await fetch(path, {
    ...opts,
    headers: { 'content-type': 'application/json', 'x-nc-role': store.role, ...(opts.headers || {}) },
    body: opts.body ? JSON.stringify(opts.body) : undefined,
  });
  if (r.status === 401 && !path.includes('/login')) { showLogin(); throw new Error('Access code required'); }
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(data.detail || `Request failed (${r.status})`);
  return data;
}

function showLogin() {
  if ($('#login')) return;
  const d = document.createElement('div');
  d.id = 'login';
  d.style.cssText = 'position:fixed;inset:0;background:var(--bg);z-index:50';
  d.innerHTML = `<div class="card login"><h2>NeoCortex prototype</h2>
    <p class="muted">This demo is private. Enter the access code you were given.</p>
    <input id="code" type="password" placeholder="Access code" autocomplete="current-password">
    <p id="lerr" class="muted" style="color:var(--bad)"></p>
    <button class="primary" id="go">Enter</button></div>`;
  document.body.appendChild(d);
  const go = async () => {
    try { await api('/api/login', { method: 'POST', body: { code: $('#code').value } }); location.reload(); }
    catch (e) { $('#lerr').textContent = e.message; }
  };
  $('#go').onclick = go;
  $('#code').onkeydown = (e) => e.key === 'Enter' && go();
  $('#code').focus();
}

async function boot(active, opts = {}) {
  const auth = await fetch('/api/auth').then(r => r.json());
  if (auth.required && !auth.authed) { showLogin(); return null; }
  const cfg = await api('/api/config');
  if (!cfg.roles.some(r => r.key === store.role)) store.role = 'pm';
  if (opts.chrome === false) return cfg;
  const hdr = document.createElement('header');
  hdr.className = 'top';
  hdr.innerHTML = `<div class="logo">Neo<span>Cortex</span></div>
    <nav><a href="/" class="${active === 'ask' ? 'on' : ''}">Ask</a><a href="/admin" class="${active === 'admin' ? 'on' : ''}">Admin</a></nav>
    <div class="sp"></div>
    <div><label for="role">Acting as</label><select id="role">${cfg.roles.map(r =>
      `<option value="${esc(r.key)}" ${r.key === store.role ? 'selected' : ''}>${esc(r.label)}</option>`).join('')}</select></div>`;
  document.body.prepend(hdr);
  const live = cfg.llm_mode === 'live';
  const b = document.createElement('div');
  b.className = 'banner' + (live ? ' ok' : '');
  b.innerHTML = live
    ? `Live model: <b>${esc(cfg.model)}</b>. Tracing: ${cfg.langfuse ? 'Langfuse Cloud on' : 'off'}. Calls: Granola ${esc(cfg.granola_mode)}. Runs today: ${cfg.runs_today}/${cfg.max_runs_per_day}.`
    : `Demo mode: a scripted model drives the agent, so there is no API key. Tools, database, sandbox, redaction and the verifier are all real. It knows two hypotheses (shipping cost, coupon codes). Add GEMINI_API_KEY to use Gemini.`;
  hdr.after(b);
  $('#role').onchange = (e) => { store.role = e.target.value; location.reload(); };
  return cfg;
}

const pill = (text, kind) => `<span class="pill ${kind}">${esc(text)}</span>`;
const stanceKind = { 'supports': 'ok', 'partly supports': 'info', 'silent': 'gray', 'contradicts': 'bad' };

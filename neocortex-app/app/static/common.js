// Shared by the Ask and Admin pages. All dynamic text goes through esc() before it is placed into HTML.
const $ = (s, el = document) => el.querySelector(s);
const $$ = (s, el = document) => [...el.querySelectorAll(s)];
const esc = (v) => String(v ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const fmt = (n) => (typeof n === 'number' ? n.toLocaleString(undefined, {maximumFractionDigits: 2}) : esc(n));
const pill = (text, kind) => `<span class="pill ${kind}">${esc(text)}</span>`;

async function api(path, opts = {}) {
  const r = await fetch(path, {
    ...opts,
    headers: { 'content-type': 'application/json', 'x-nc-csrf': '1', ...(opts.headers || {}) },
    body: opts.body ? JSON.stringify(opts.body) : undefined,
  });
  if (r.status === 401 && !path.startsWith('/api/auth/')) { location.reload(); throw new Error('Please sign in again.'); }
  const data = await r.json().catch(() => ({}));
  if (!r.ok) {
    const err = new Error(typeof data.detail === 'string' ? data.detail : data.detail?.message || `Request failed (${r.status})`);
    err.detail = data.detail;
    throw err;
  }
  return data;
}

/* ---------------------------------------------------------------- sign in and first-admin setup */
function showAuth(setup, demo) {
  const d = document.createElement('div');
  d.className = 'authwrap';
  d.innerHTML = `<form class="authcard" autocomplete="on">
    <div class="brand"><div class="mark">N</div><b>Neo<span>Cortex</span></b></div>
    <h2>${setup ? 'Set up your workspace' : 'Sign in'}</h2>
    <p class="mut">${setup ? 'Create the first admin account. You can add your team after you sign in.' : 'Use the account your admin created for you.'}</p>
    ${setup ? '<label class="fld">Your name<input id="a-name" autocomplete="name" required></label>' : ''}
    <label class="fld">Work email<input id="a-email" type="email" autocomplete="username" required></label>
    <label class="fld">Password<input id="a-pass" type="password" autocomplete="${setup ? 'new-password' : 'current-password'}" required>
      ${setup ? '<span class="help">At least 10 characters with upper and lower case letters and a number.</span>' : ''}</label>
    <div class="formerr" id="a-err" role="alert"></div>
    <button class="btn primary wide" id="a-go" type="submit">${setup ? 'Create admin account' : 'Sign in'}</button>
    ${!setup && demo && demo.length ? `<div class="demobox"><span class="help">Demo accounts. Pick one, then enter the demo password from your .env file.</span>
      <div class="chips">${demo.map(a => `<button type="button" class="btn demo-acct" data-email="${esc(a.email)}">${esc(a.label)}</button>`).join('')}</div></div>` : ''}
  </form>`;
  document.body.appendChild(d);
  $$('.demo-acct', d).forEach(b => b.onclick = () => { $('#a-email').value = b.dataset.email; $('#a-pass').focus(); });
  $('#a-email').focus();
  $('form', d).onsubmit = async (e) => {
    e.preventDefault();
    const b = $('#a-go'); b.disabled = true; $('#a-err').textContent = '';
    try {
      const body = { email: $('#a-email').value, password: $('#a-pass').value };
      if (setup) body.name = $('#a-name').value;
      await api(setup ? '/api/auth/setup' : '/api/auth/login', { method: 'POST', body });
      location.reload();
    } catch (x) { $('#a-err').textContent = x.message; b.disabled = false; }
  };
}

/* Returns the config for the signed-in user, or null after showing the sign-in screen. */
async function boot() {
  const st = await fetch('/api/auth/status').then(r => r.json());
  if (st.setup_needed || !st.user) { showAuth(st.setup_needed, st.demo_accounts); return null; }
  const cfg = await api('/api/config');
  const u = cfg.user;
  const box = $('#userbox');
  if (box) {
    box.innerHTML = `<div class="avatar">${esc((u.name || u.email)[0].toUpperCase())}</div>
      <div class="uinfo"><b>${esc(u.name)}</b><span>${esc(u.role_label)}</span></div>
      <button class="iconbtn" id="signout" title="Sign out" aria-label="Sign out">&#10162;</button>`;
    $('#signout').onclick = async () => { await api('/api/auth/logout', { method: 'POST' }); location.href = '/'; };
  }
  const ml = $('#modeline');
  if (ml) {
    const live = cfg.llm_mode === 'live';
    ml.innerHTML = live ? `<span class="badge live">Live</span> ${esc(cfg.model)}${cfg.langfuse ? ' &middot; traced' : ''}`
      : `<span class="badge">Demo mode</span> scripted model, real tools`;
    ml.title = live ? `${cfg.runs_today}/${cfg.max_runs_per_day} live runs today`
      : 'No API key set, so a scripted model drives the agent. Tools, database, sandbox, redaction and the verifier are real.';
  }
  if ($('#adminlink') && !(u.permissions || []).some(p => ['manage_users', 'manage_connectors', 'view_audit', 'edit_dictionary'].includes(p))) $('#adminlink').hidden = true;
  return cfg;
}

let _toastT;
function toast(msg, bad) {
  let t = $('#toast');
  if (!t) { t = document.createElement('div'); t.id = 'toast'; document.body.appendChild(t); }
  t.textContent = msg; t.className = 'show' + (bad ? ' bad' : '');
  clearTimeout(_toastT); _toastT = setTimeout(() => t.className = '', 3800);
}

/* Shared sidebar toggle for narrow screens and collapse. */
function wireSidebar() {
  const b = $('#sidebtn');
  if (b) b.onclick = () => { const a = $('#app'); window.innerWidth <= 1000 ? a.classList.toggle('side-show') : a.classList.toggle('side-collapsed'); };
}

const stanceKind = { 'supports': 'ok', 'partly supports': 'info', 'silent': 'gray', 'contradicts': 'bad' };

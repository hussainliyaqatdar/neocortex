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

/* ---------------------------------------------------------------- sign in, first-admin setup and passwords */
const PW_HELP = '<span class="help">At least 10 characters with upper and lower case letters and a number.</span>';

/* One card in the middle of the screen. `submit` runs on the form; its errors are shown under the fields. */
function authCard(html, submit) {
  $('.authwrap')?.remove();
  const d = document.createElement('div');
  d.className = 'authwrap';
  d.innerHTML = `<form class="authcard" autocomplete="on"><div class="brand"><div class="mark">N</div><b>Neo<span>Cortex</span></b></div>${html}</form>`;
  document.body.appendChild(d);
  $('form', d).onsubmit = async (e) => {
    e.preventDefault();
    const b = $('[type=submit]', d), err = $('.formerr', d);
    if (!b) return;
    b.disabled = true; err.textContent = '';
    try { await submit(d); } catch (x) { err.textContent = x.message; } finally { b.disabled = false; }
  };
  return d;
}

function showAuth(setup, demo) {
  const email = sessionStorage.getItem('nc_email') || '', note = sessionStorage.getItem('nc_note') || '';
  sessionStorage.removeItem('nc_note');
  const d = authCard(`<h2>${setup ? 'Set up your workspace' : 'Sign in'}</h2>
    <p class="mut">${setup ? 'Create the first admin account. You can invite your team after you sign in.' : 'Use your work email.'}</p>
    ${note ? `<div class="noteok">${esc(note)}</div>` : ''}
    ${setup ? '<label class="fld">Your name<input id="a-name" autocomplete="name" required></label>' : ''}
    <label class="fld">Work email<input id="a-email" type="email" autocomplete="username" value="${esc(email)}" required></label>
    <label class="fld">Password<input id="a-pass" type="password" autocomplete="${setup ? 'new-password' : 'current-password'}" required>${setup ? PW_HELP : ''}</label>
    <div class="formerr" role="alert"></div>
    <button class="btn primary wide" type="submit">${setup ? 'Create admin account' : 'Sign in'}</button>
    ${setup ? '' : '<button class="authlink" type="button" id="a-forgot">Forgot password?</button>'}
    ${!setup && demo && demo.length ? `<div class="demobox"><span class="help">Demo accounts. Pick one, then enter the demo password from your .env file.</span>
      <div class="chips">${demo.map(a => `<button type="button" class="btn demo-acct" data-email="${esc(a.email)}">${esc(a.label)}</button>`).join('')}</div></div>` : ''}`,
  async () => {
    const body = { email: $('#a-email').value, password: $('#a-pass').value };
    if (setup) body.name = $('#a-name').value;
    await api(setup ? '/api/auth/setup' : '/api/auth/login', { method: 'POST', body });
    sessionStorage.removeItem('nc_email');
    location.reload();
  });
  $$('.demo-acct', d).forEach(b => b.onclick = () => { $('#a-email').value = b.dataset.email; $('#a-pass').focus(); });
  if (!setup) $('#a-forgot').onclick = () => showForgot($('#a-email').value, demo);
  $(email ? '#a-pass' : '#a-email').focus();
}

function showForgot(email, demo) {
  const d = authCard(`<h2>Forgot password</h2><p class="mut">Enter your work email. We will send you a link to set a new password.</p>
    <label class="fld">Work email<input id="f-email" type="email" autocomplete="username" value="${esc(email || '')}" required></label>
    <div class="formerr" role="alert"></div><div id="f-out"></div>
    <button class="btn primary wide" type="submit">Email me a link</button>
    <button class="authlink" type="button" id="f-back">Back to sign in</button>`,
  async () => {
    const r = await api('/api/auth/forgot', { method: 'POST', body: { email: $('#f-email').value } });
    $('#f-out').innerHTML = `<div class="${r.ok ? 'noteok' : 'notewarn'}">${esc(r.message)}${r.outbox ? ' No email service is set up, so it was written to data/outbox on this computer.' : ''}</div>`;
  });
  $('#f-back', d).onclick = () => showAuth(false, demo);
  $('#f-email').focus();
}

/* The page an emailed link opens. The token sits after the # so it never reaches a server log. */
async function showSetPassword() {
  const token = new URLSearchParams(location.hash.slice(1)).get('token') || '';
  history.replaceState(null, '', '/set-password');
  const toSignIn = () => { location.href = '/'; };
  let who;
  try { who = await api('/api/auth/link', { method: 'POST', body: { token } }); }
  catch (x) {
    const d = authCard(`<h2>Link not valid</h2><p class="mut">${esc(x.message)}</p><p class="mut">Choose "Forgot password?" on the sign-in screen to get a new one.</p>
      <button class="btn primary wide" type="button" id="s-back">Go to sign in</button>`, () => {});
    $('#s-back', d).onclick = toSignIn;
    return;
  }
  authCard(`<h2>Set your password</h2><p class="mut">${who.purpose === 'invite' ? `Welcome, ${esc(who.name)}.` : 'Choose a new password.'} This is for <b>${esc(who.email)}</b>.</p>
    <input type="email" autocomplete="username" value="${esc(who.email)}" hidden>
    <label class="fld">New password<input id="s-pass" type="password" autocomplete="new-password" required>${PW_HELP}</label>
    <label class="fld">Repeat it<input id="s-again" type="password" autocomplete="new-password" required></label>
    <div class="formerr" role="alert"></div><button class="btn primary wide" type="submit">Save password</button>`,
  async () => {
    if ($('#s-pass').value !== $('#s-again').value) throw new Error('The two passwords do not match.');
    await api('/api/auth/set-password', { method: 'POST', body: { token, password: $('#s-pass').value } });
    await api('/api/auth/logout', { method: 'POST' }).catch(() => {});   // ends another sign-in on this browser; fails when there is none
    sessionStorage.setItem('nc_email', who.email);
    sessionStorage.setItem('nc_note', 'Password saved. Sign in with it.');
    toSignIn();
  });
  $('#s-pass').focus();
}

/* Returns the config for the signed-in user, or null after showing a sign-in or password screen. */
async function boot() {
  if (location.pathname === '/set-password') { await showSetPassword(); return null; }
  const st = await fetch('/api/auth/status').then(r => r.json());
  if (st.setup_needed || !st.user) { showAuth(st.setup_needed, st.demo_accounts); return null; }
  const internalPage = location.pathname === '/internal';
  if (st.user.internal && !internalPage) { location.replace('/internal'); return null; }
  if (!st.user.internal && internalPage) {
    $('#page').innerHTML = '<div class="panel" style="margin-top:40px"><h2>This area is for the NeoCortex team</h2><p class="mut"><a href="/">Back to NeoCortex</a></p></div>';
    return null;
  }
  const cfg = await api('/api/config');
  const u = cfg.user;
  const box = $('#userbox');
  if (box) {
    box.innerHTML = `<div class="avatar">${esc((u.name || u.email)[0].toUpperCase())}</div>
      <div class="uinfo"><b>${esc(u.name)}</b><span>${esc(u.role_label)}${u.org ? ' &middot; ' + esc(u.org) : ''}</span></div>
      <button class="iconbtn" id="signout" title="Sign out" aria-label="Sign out">&#10162;</button>`;
    $('#signout').onclick = async () => { await api('/api/auth/logout', { method: 'POST' }); location.href = '/'; };
  }
  const ml = $('#modeline');
  if (ml) {
    const live = cfg.llm_mode === 'live';
    ml.innerHTML = live ? `<span class="badge live">Live</span> ${esc(cfg.model)}`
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

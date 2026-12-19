// Shared by the Settings page and the internal panel. All dynamic text goes through esc() before it is placed into HTML.
function head(title, sub, actions) {
  return `<div class="pagehead"><h1>${esc(title)}</h1><div class="sp"></div>${actions || ''}<p>${esc(sub)}</p></div>`;
}
let GUARD = null, GUARD_AT = 0;   // GUARD returns true while the open drawer has unsaved edits
function openDrawer(html, opts = {}) {
  GUARD = opts.guard || null;
  $('#drawer').innerHTML = html; $('#app').classList.add('drawer-open');
  $$('[data-act=close]', $('#drawer')).forEach(b => b.onclick = () => closeDrawer());
  return $('#drawer');
}
function closeDrawer(force) {
  if (force !== true && GUARD && GUARD() && Date.now() - GUARD_AT > 5000) { GUARD_AT = Date.now(); toast('Unsaved changes. Close again to discard them.', true); return; }
  GUARD = null; GUARD_AT = 0; $('#app').classList.remove('drawer-open');
}
function frame(title, sub, tabs, tab, body) {
  return `<div class="d-hd"><div class="dt"><b>${esc(title)}</b><span>${sub}</span></div><button class="iconbtn" data-act="close" title="Close" aria-label="Close">${ico('close')}</button></div>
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

/* ---------------------------------------------------------------- people: invitations and password links */
const userStatus = (s) => pill(s === 'invited' ? 'Invite pending' : s === 'active' ? 'Active' : 'Disabled', s === 'active' ? 'ok' : s === 'invited' ? 'warn' : 'gray');
const mailNote = (how) => how === 'outbox' ? '<div class="notewarn">No email service is set up, so messages are written to the data/outbox folder on this computer.</div>'
  : how === 'off' ? '<div class="notebad">No email service is set up, so invitations cannot be sent. You will get a link to pass on yourself.</div>' : '';
/* What happened to a set-password email. The link is only ever present for an invitation that was not emailed. */
function deliveryHtml(x, email) {
  const said = { sent: `Email sent to ${email}.`, outbox: 'No email service is set up. The message was written to data/outbox.',
    failed: `The email could not be sent. ${x.reason || ''}${x.link ? ' The account is ready: send them the link below yourself.' : ''}`,
    off: 'No email service is set up.' }[x.delivery] || '';
  return `<div class="${x.delivery === 'sent' ? 'noteok' : 'notewarn'}">${esc(said)}</div>` + (x.link ? linkBox(x.link, email) : '');
}
/* The one-time set-password link, with a button that copies it, so an admin can paste it into their own email or chat. */
const linkBox = (link, email) => `<label class="fld">Invitation link
    <span class="copyrow"><input id="inv-link" readonly value="${esc(link)}"><button type="button" class="btn" data-copy="#inv-link">Copy link</button></span>
    <span class="help">Works once, for 7 days. Send it only to ${esc(email)}.</span></label>`;
document.addEventListener('click', async (e) => {
  const b = e.target.closest('[data-copy]'); if (!b) return;
  const input = document.querySelector(b.dataset.copy); if (!input) return;
  try { await navigator.clipboard.writeText(input.value); } catch { input.focus(); input.select(); document.execCommand('copy'); }
  const was = b.textContent; b.textContent = 'Copied'; toast('Link copied'); setTimeout(() => { b.textContent = was; }, 1800);
});
function inviteDrawer({ title, roles, post, done }) {
  const body = `<div class="formgrid"><label class="fld">Name *<input id="u-name" autocomplete="off"></label>
    <label class="fld">Work email *<input id="u-email" type="email" autocomplete="off"></label>
    ${roles ? `<label class="fld">Role<select id="u-role">${roles.map(r => `<option value="${esc(r.key)}" ${r.key === 'pm' ? 'selected' : ''}>${esc(r.label)}</option>`).join('')}</select><span class="help" id="u-rd"></span></label>` : ''}
    <div class="formerr" id="u-err"></div><div class="btnrow"><button class="btn primary" id="u-save">Send invitation</button></div><div id="u-out"></div></div>`;
  openDrawer(frame(title, 'They get an email with a link to set their password', [], '', body));
  if (roles) { const rd = () => $('#u-rd').textContent = (roles.find(r => r.key === $('#u-role').value) || {}).description || ''; $('#u-role').onchange = rd; rd(); }
  $('#u-save').onclick = (e) => busy(e.currentTarget, 'Sending…', async () => {
    $('#u-err').textContent = '';
    try {
      const email = $('#u-email').value.trim();
      const u = await api(post, { method: 'POST', body: { name: $('#u-name').value, email, ...(roles ? { role: $('#u-role').value } : {}) } });
      $('#u-out').innerHTML = deliveryHtml(u.invite, u.email);
      $('#u-name').value = ''; $('#u-email').value = '';
      toast('Account created'); await done(u);
    } catch (x) { $('#u-err').textContent = x.message; }
  });
}
function statusSelect(u) {
  const on = u.status !== 'disabled';
  return `<label class="fld">Status<select id="p-status"><option value="active" ${on ? 'selected' : ''}>${u.status === 'invited' ? 'Invite pending' : 'Active'}</option><option value="disabled" ${on ? '' : 'selected'}>Disabled (signed out at once)</option></select></label>`;
}
const linkButton = (u) => u.status === 'disabled' ? '' : (u.status === 'invited' ? `<button class="btn" id="p-copy" data-email="${esc(u.email)}">Copy invitation link</button>` : '') + `<button class="btn" id="p-send" data-email="${esc(u.email)}">${u.status === 'invited' ? 'Send invitation again' : 'Send password reset email'}</button>`;
function wireLinkButton(url) {
  const c = $('#p-copy');
  if (c) c.onclick = () => busy(c, 'Making link…', async () => { $('#p-link').innerHTML = linkBox((await api(url.replace(/send-link$/, 'invite-link'), { method: 'POST' })).link, c.dataset.email); });
  const b = $('#p-send'); if (!b) return;
  b.onclick = () => busy(b, 'Sending…', async () => { $('#p-link').innerHTML = deliveryHtml(await api(url, { method: 'POST' }), b.dataset.email); });
}

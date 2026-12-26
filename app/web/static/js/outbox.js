// A ticket that could not be sent stays on this phone, under the user's id, and is sent again when
// there is a network. Its client_key makes a repeated send harmless. It is called sent only after
// the server has answered with its number.
const meta = (name) => document.querySelector(`meta[name=${name}]`)?.content;
const user = meta('user');
const mine = `draft:${user}:`;
const KEEP = 7 * 24 * 3600 * 1000;

/** This user's drafts, oldest first. Each ticket has its own place, so none replaces another. */
function drafts() {
  const found = [];
  if (!user) return found;
  try {
    for (const key of Object.keys(localStorage).filter((name) => name.startsWith(mine))) {
      let draft = null;
      try { draft = JSON.parse(localStorage.getItem(key)); } catch { /* damaged */ }
      if (draft && Date.now() - draft.saved < KEEP) found.push(draft);
      else localStorage.removeItem(key);
    }
  } catch { /* storage is blocked: work without it */ }
  return found.sort((a, b) => a.saved - b.saved);
}
function save(draft) {
  try {
    localStorage.setItem(mine + draft.fields.client_key, JSON.stringify({ ...draft, saved: Date.now() }));
  } catch { /* full or blocked: the open page still holds it */ }
}
function clear(key) { try { localStorage.removeItem(mine + key); } catch { /* nothing stored */ } }

function photoToText(file) {
  return new Promise((done) => {
    const reader = new FileReader();
    reader.onload = () => done(reader.result);
    reader.onerror = () => done(null);
    reader.readAsDataURL(file);
  });
}
function textToPhoto(text) {
  const bytes = Uint8Array.from(atob(text.split(',')[1]), (c) => c.charCodeAt(0));
  return new File([bytes], 'photo.jpg', { type: 'image/jpeg' });
}

/** { id } when the server has it, { error } when it refused, { waiting } when to try again. */
async function send(draft) {
  const body = new FormData();
  for (const [name, value] of Object.entries(draft.fields)) body.append(name, value);
  if (draft.photo) body.append('photo', textToPhoto(draft.photo));
  try {
    const response = await fetch('/api/v1/tickets', {
      method: 'POST', body, headers: { 'X-CSRF-Token': meta('csrf') }, signal: AbortSignal.timeout(60000),
    });
    if (response.ok) return { id: (await response.json()).id };
    const code = (await response.json().catch(() => null))?.error?.code;
    const later = response.status >= 500 || ['login_required', 'consent_required', 'page_expired'].includes(code);
    return later || !code ? { waiting: true, code } : { error: code };
  } catch { return { waiting: true }; }
}

function banner(kind, detail, link) {
  const box = document.querySelector('#outbox');
  box.textContent = `${box.dataset[kind]}${detail ? ` ${detail}` : ''} `;
  if (link) {
    const a = document.createElement('a');
    a.href = link;
    a.textContent = box.dataset.open;
    box.append(a);
  }
  box.classList.toggle('sent', kind === 'sent');
  box.hidden = false;
}

export function setUpTicketForm(form) {
  const submit = form.querySelector('button.primary');
  const label = submit.textContent;
  const problem = form.querySelector('#send-problem');
  const waiting = form.querySelector('#send-waiting');
  const read = () => {
    const fields = {};
    for (const [name, value] of new FormData(form)) if (typeof value === 'string' && name !== 'csrf_token') fields[name] = value;
    return fields;
  };
  let photo = null;

  const old = drafts().findLast((d) => !d.pending && d.fields.kind === form.elements.kind.value
    && d.fields.category === form.elements.category.value);
  if (old) {
    form.elements.client_key.value = old.fields.client_key;
    form.elements.details.value = old.fields.details ?? '';
    form.elements.about_staff.checked = 'about_staff' in old.fields;
    photo = old.photo ?? null;
  }
  form.addEventListener('input', () => {
    waiting.hidden = true;
    save({ fields: read(), photo, pending: false });
  });

  form.addEventListener('submit', async (event) => {
    event.preventDefault();
    if (submit.disabled) return;
    submit.disabled = true;
    submit.textContent = submit.dataset.saving;
    problem.hidden = waiting.hidden = true;
    const file = form.elements.photo.files[0];
    if (file) photo = await photoToText(file);
    const draft = { fields: read(), photo, pending: true };
    save(draft);
    const result = await send(draft);
    if (result.id) { clear(draft.fields.client_key); location.href = `/tickets/${result.id}`; return; }
    if (result.code === 'login_required') { location.href = '/login'; return; }
    if (result.error) {
      save({ ...draft, pending: false });
      const text = form.querySelector(`template[data-error="${result.error}"]`) ?? form.querySelector('template[data-error="request_failed"]');
      problem.textContent = text.content.textContent;
      problem.hidden = false;
      problem.scrollIntoView({ block: 'center' });
    } else {
      waiting.hidden = false;
    }
    submit.disabled = false;
    submit.textContent = label;
  });
}

/** On every page: try to send what is waiting, now and whenever the network returns. */
export function setUpOutbox() {
  if (!user) {
    // The offline page is shown at any address and does not know who is signed in, so it only says
    // that something is waiting.
    if (!document.querySelector('#offline')) return;
    window.addEventListener('online', () => location.reload());
    try {
      const some = Object.keys(localStorage).some((key) => key.startsWith('draft:') && JSON.parse(localStorage.getItem(key)).pending);
      if (some) banner('waiting');
    } catch { /* storage is blocked */ }
    return;
  }
  let busy = false;
  async function retry() {
    if (busy) return;
    busy = true;
    const form = document.querySelector('#ticket-form');
    for (const draft of drafts().filter((d) => d.pending)) {
      const key = draft.fields.client_key;
      const here = form?.elements.client_key.value === key;
      if (!here) banner('waiting');
      const result = await send(draft);
      if (result.id) {
        clear(key);
        if (here) { location.href = `/tickets/${result.id}`; return; }
        banner('sent', result.id, `/tickets/${result.id}`);
      } else if (result.error) {
        save({ ...draft, pending: false });
        if (!here) banner('problem', '', `/tickets/new?kind=${draft.fields.kind}&category=${draft.fields.category}`);
      }
    }
    busy = false;
  }
  window.addEventListener('online', retry);
  setInterval(retry, 30000);
  retry();

  // A shared phone must not keep someone's complaint after they leave.
  for (const form of document.querySelectorAll('form[action="/logout"], form[action="/me/withdraw"]')) {
    form.addEventListener('submit', (event) => {
      const kept = drafts();
      if (kept.some((d) => d.pending) && !confirm(document.querySelector('#outbox').dataset.logout)) return event.preventDefault();
      kept.forEach((d) => clear(d.fields.client_key));
    });
  }
}

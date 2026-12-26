import { keepLive } from './live.js';
import { setUpMove } from './move.js';
import { setUpOutbox, setUpTicketForm } from './outbox.js';
import { setUpPhoto } from './photo.js';
import { setUpPhrases } from './phrases.js';
import { setUpGate } from './gate.js';
import { setUpVoice } from './voice.js';

if ('serviceWorker' in navigator) navigator.serviceWorker.register('/sw.js').catch(() => {});

document.querySelector('#industry')?.addEventListener('change', (e) => e.target.form.submit());

const board = document.querySelector('#board');
if (board) {
  keepLive(board.dataset.api, (data) => {
    for (const cell of board.querySelectorAll('[data-total]')) cell.textContent = data[cell.dataset.total];
    const cards = new Map([...document.querySelectorAll('[data-shift]')].map((el) => [el.dataset.shift, el]));
    // A shift started, ended or rolled over to a new date: the layout differs, so load it again.
    const same = data.shifts.length === cards.size && data.shifts.every(
      (s) => cards.get(`${s.shift_id}/${s.work_date}`)?.dataset.phase === s.phase);
    if (!same) return location.reload();
    for (const s of data.shifts) {
      const card = cards.get(`${s.shift_id}/${s.work_date}`);
      for (const cell of card.querySelectorAll('[data-f]')) cell.textContent = s[cell.dataset.f];
      const bar = card.querySelector('progress');
      if (bar) { bar.max = s.rostered || 1; bar.value = s.on_site; }
    }
  });
}

const people = document.querySelector('#people');
if (people) {
  const time = (value) => value
    ? new Date(value).toLocaleTimeString('en-GB', { timeZone: 'Asia/Kolkata', hour: '2-digit', minute: '2-digit' })
    : '–';
  const signature = (p) => `${p.status}${time(p.in_at)}${time(p.out_at)}${p.can_move ? 'True' : 'False'}`;
  const dialog = document.querySelector('#move');
  keepLive(people.dataset.api, (data) => {
    const rows = new Map([...people.children].map((el) => [el.dataset.roster, el.dataset.state]));
    const same = data.people.length === rows.size
      && data.people.every((p) => rows.get(String(p.roster_id)) === signature(p));
    if (!same && !dialog.open) location.reload();
  });
  setUpMove(dialog);
}

const photo = document.querySelector('#photo');
if (photo) setUpPhoto(photo, document.querySelector('#photo-preview'));

// A page waiting for a background job.
const waiting = document.querySelector('[data-reload]');
if (waiting) setTimeout(() => location.reload(), Number(waiting.dataset.reload));

const ticket = document.querySelector('#ticket-form[data-api]');
if (ticket) setUpTicketForm(ticket);
const phrases = document.querySelector('#phrases');
if (phrases) setUpPhrases(phrases, document.querySelector('#details'));
setUpOutbox();
setUpVoice();

const gate = document.querySelector('#gate');
if (gate) setUpGate(gate);

document.querySelector('#mark-rest')?.addEventListener('click', () => {
  const mark = document.querySelector('#rest-mark').value;
  // A day off also covers people who were not planned for this shift.
  const who = ['WEEKLY_OFF', 'HOLIDAY'].includes(mark) ? 'select[name^="m-"]' : 'select[data-mark]';
  for (const choice of document.querySelectorAll(who)) choice.value ||= mark;
});

document.querySelector('#tick-all')?.addEventListener('click', (event) => {
  for (const box of event.target.form.querySelectorAll('[type=checkbox]')) box.checked = true;
});

/** The tablet at a gate: one tap takes a picture, the server says who it is. Nothing is stored. */
import { say } from './voice.js';

const SIDE = 640;
const SHOW = 5000;

export async function setUpGate(root) {
  const video = root.querySelector('#camera');
  const go = root.querySelector('#gate-go');
  const answer = root.querySelector('#gate-answer');
  const ask = root.querySelector('#gate-number');
  const words = root.querySelector('#gate-words');
  const word = (key) => words.getAttribute(`data-${key}`);
  const number = ask.querySelector('input');
  let timer;

  const show = (text, mood, more) => {
    answer.dataset.mood = mood;
    const lines = [text, more].filter(Boolean).map((line) => {
      const p = document.createElement('p');
      p.textContent = line;
      return p;
    });
    answer.replaceChildren(...lines);
  };
  const problem = (code) => {
    const text = root.querySelector(`template[data-error="${code}"]`)
      ?? root.querySelector('template[data-error="request_failed"]');
    show(text.content.textContent, 'bad');
    say(text.content.textContent);
  };
  const rest = () => { ask.hidden = true; number.value = ''; show(word('look'), ''); };

  async function camera() {
    try {
      video.srcObject = await navigator.mediaDevices.getUserMedia({
        audio: false, video: { facingMode: 'user', width: { ideal: 1280 }, height: { ideal: 720 } },
      });
      // A tablet that slept may give the camera to someone else: start it again.
      video.srcObject.getVideoTracks()[0].addEventListener('ended', () => { go.disabled = true; setTimeout(camera, 2000); });
      go.disabled = false;
    } catch { problem('camera_off'); setTimeout(camera, 15000); }
  }

  function picture() {
    const scale = Math.min(1, SIDE / Math.max(video.videoWidth, video.videoHeight));
    const canvas = document.createElement('canvas');
    canvas.width = Math.round(video.videoWidth * scale);
    canvas.height = Math.round(video.videoHeight * scale);
    canvas.getContext('2d').drawImage(video, 0, 0, canvas.width, canvas.height);
    return new Promise((done) => canvas.toBlob(done, 'image/jpeg', 0.85));
  }

  async function mark() {
    if (go.disabled || !video.videoWidth) return;
    clearTimeout(timer);
    go.disabled = true;
    show(word('wait'), '');
    let code = 'network';
    try {
      const body = new FormData();
      body.append('photo', await picture(), 'face.jpg');
      if (number.value) body.append('number', number.value);
      const response = await fetch('/api/v1/gate/face', {
        method: 'POST', body, signal: AbortSignal.timeout(15000),
        headers: { 'X-CSRF-Token': document.querySelector('meta[name=csrf]').content },
      });
      const found = await response.json().catch(() => null);
      if (response.ok) {
        rest();
        show(found.name, found.kind === 'SAME' ? 'same' : 'good', `${word(found.kind)} ${found.time}`);
        say(`${found.name}. ${word(found.kind)}`);
        code = '';
      } else code = found?.error?.code ?? 'request_failed';
    } catch { /* no connection: keep the network message */ }
    if (code) problem(code);
    if (['gate_key', 'gate_off'].includes(code)) return void setTimeout(() => location.reload(), SHOW);
    go.disabled = false;
    if (['face_unknown', 'face_unsure', 'face_other', 'number_unknown'].includes(code)) {
      ask.hidden = false;
      number.value = '';
      number.focus();
      timer = setTimeout(rest, 30000);
    } else timer = setTimeout(rest, SHOW);
  }

  go.addEventListener('click', () => { number.value = ''; mark(); });
  ask.addEventListener('submit', (event) => { event.preventDefault(); mark(); });
  if (navigator.wakeLock) {
    const awake = () => { if (!document.hidden) navigator.wakeLock.request('screen').catch(() => {}); };
    document.addEventListener('visibilitychange', awake);
    awake();
  }
  await camera();
}

/** The phone's own voice: reading aloud, and writing down what someone says. No account, no cost.
 * Listening is often done by the maker of the browser (Google in Chrome), and the page says so. */
const voice = (lang) => (lang === 'hi' ? 'hi-IN' : 'en-IN');

export function say(text, lang = document.documentElement.lang) {
  if (!('speechSynthesis' in window)) return;
  speechSynthesis.cancel();
  const spoken = new SpeechSynthesisUtterance(text);
  spoken.lang = voice(lang);
  spoken.voice = speechSynthesis.getVoices().find((v) => v.lang.startsWith(lang)) ?? null;
  spoken.rate = 0.9;
  speechSynthesis.speak(spoken);
}

export function setUpVoice() {
  if ('speechSynthesis' in window) {
    for (const button of document.querySelectorAll('[data-speak]')) {
      button.hidden = false;
      button.addEventListener('click', () => {
        const part = document.querySelector(button.dataset.speak);
        const lines = [...part.querySelectorAll('legend, label, p, h2, .name, button[aria-pressed]')];
        const text = (lines.length ? lines : [part]).map((line) => line.textContent.trim()).join('. ');
        say(text, part.closest('[lang]').lang);
      });
    }
  }
  const Listener = window.SpeechRecognition ?? window.webkitSpeechRecognition;
  if (!Listener) return;
  for (const button of document.querySelectorAll('[data-listen]')) {
    const field = document.querySelector(button.dataset.listen);
    const label = button.textContent;
    let running = null;
    button.hidden = false;
    document.querySelector('[data-voice-note]').hidden = false;
    button.addEventListener('click', () => {
      if (running) return running.stop();
      window.speechSynthesis?.cancel();
      running = new Listener();
      running.lang = voice(document.documentElement.lang);
      running.continuous = true;
      running.addEventListener('result', (event) => {
        for (let n = event.resultIndex; n < event.results.length; n += 1) {
          if (event.results[n].isFinal) {
            field.value = `${field.value} ${event.results[n][0].transcript}`.trim().slice(0, field.maxLength);
          }
        }
      });
      running.addEventListener('end', () => { running = null; button.textContent = label; });
      button.textContent = button.dataset.stop;
      running.start();
    });
  }
}

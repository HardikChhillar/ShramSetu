/** Ready sentences: a tap puts one into the text, a second tap takes it out. Nobody has to type. */
export function setUpPhrases(box, field) {
  const buttons = [...box.querySelectorAll('button')];
  const lines = () => field.value.split('\n').map((line) => line.trim()).filter(Boolean);
  const show = () => {
    const now = lines();
    for (const button of buttons) button.setAttribute('aria-pressed', now.includes(button.textContent));
  };
  for (const button of buttons) {
    button.addEventListener('click', () => {
      const now = lines();
      const text = button.textContent;
      const next = (now.includes(text) ? now.filter((line) => line !== text) : [...now, text]).join('\n');
      if (next.length > field.maxLength) return;
      field.value = next;
      field.dispatchEvent(new Event('input', { bubbles: true }));
    });
  }
  field.addEventListener('input', show);
  box.hidden = false;
  show();
}

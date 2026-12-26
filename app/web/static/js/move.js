/** Change-shift dialog. The page only shows the new shift after the server confirms it. */
export function setUpMove(dialog) {
  const form = dialog.querySelector('form');
  const problem = dialog.querySelector('#move-problem');
  const submit = form.querySelector('[type=submit]');
  const submitText = submit.textContent;
  let rosterId;

  document.querySelector('#people').addEventListener('click', (event) => {
    const button = event.target.closest('[data-move]');
    if (!button) return;
    rosterId = button.dataset.move;
    dialog.querySelector('#move-name').textContent = button.dataset.name;
    problem.hidden = true;
    dialog.showModal();
  });
  dialog.querySelector('#move-cancel').addEventListener('click', () => dialog.close());

  form.addEventListener('submit', async (event) => {
    event.preventDefault();
    submit.disabled = true;
    submit.textContent = submit.dataset.saving;
    problem.hidden = true;
    let code = 'network';
    try {
      const response = await fetch(`/api/v1/roster/${rosterId}/move`, {
        method: 'POST',
        headers: {
          'Content-Type': 'application/json',
          'X-CSRF-Token': document.querySelector('meta[name=csrf]').content,
        },
        body: JSON.stringify({ shift_id: Number(new FormData(form).get('shift')) }),
      });
      if (response.ok) return location.reload();
      code = (await response.json().catch(() => null))?.error?.code ?? 'request_failed';
    } catch { /* no connection: keep the network message */ }
    const text = dialog.querySelector(`template[data-error="${code}"]`)
      ?? dialog.querySelector('template[data-error="request_failed"]');
    problem.textContent = text.content.textContent;
    problem.hidden = false;
    submit.disabled = false;
    submit.textContent = submitText;
  });
}

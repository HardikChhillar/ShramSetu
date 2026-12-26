const EVERY = 5000;

/** Poll while the tab is visible. On failure keep the last figures and say they are old. */
export function keepLive(url, apply) {
  const label = document.querySelector('#live');
  const clock = () => new Date().toLocaleTimeString('en-GB', { timeZone: 'Asia/Kolkata' });
  let last = label.textContent.trim().split(' ').pop();
  let timer;

  async function refresh() {
    clearTimeout(timer);
    if (document.hidden) return;
    try {
      const response = await fetch(url, { signal: AbortSignal.timeout(10000) });
      // Logged out or no longer allowed: let the server show the right page.
      if (response.status === 401 || response.status === 403) return location.reload();
      if (!response.ok) throw new Error(response.status);
      apply(await response.json());
      last = clock();
      label.textContent = `${label.dataset.ok} ${last}`;
      label.classList.remove('stale');
    } catch {
      label.textContent = `${label.dataset.stale} ${last}`;
      label.classList.add('stale');
    }
    clearTimeout(timer);
    timer = setTimeout(refresh, EVERY);
  }

  document.addEventListener('visibilitychange', refresh);
  timer = setTimeout(refresh, EVERY);
}

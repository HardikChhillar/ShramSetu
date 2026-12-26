// Caches only the shell. Pages and API answers hold personal data and are never stored.
const CACHE = 'shell-v14';
const SHELL = ['/offline', '/static/css/tokens.css', '/static/css/app.css', '/static/icon.svg', '/static/icons.svg',
  ...['app', 'gate', 'live', 'move', 'outbox', 'phrases', 'photo', 'voice'].map((name) => `/static/js/${name}.js`)];

self.addEventListener('install', (event) => {
  event.waitUntil(caches.open(CACHE).then((cache) => cache.addAll(SHELL)));
});
self.addEventListener('activate', (event) => {
  event.waitUntil(caches.keys().then((keys) =>
    Promise.all(keys.filter((key) => key !== CACHE).map((key) => caches.delete(key)))));
});
self.addEventListener('fetch', (event) => {
  const { request } = event;
  const path = new URL(request.url).pathname;
  if (request.mode === 'navigate') {
    event.respondWith(fetch(request).catch(() => caches.match('/offline')));
  } else if (path !== '/offline' && SHELL.includes(path)) {
    event.respondWith(fetch(request).catch(() => caches.match(request)));
  }
});

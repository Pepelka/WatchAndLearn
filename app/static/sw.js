const CACHE_NAME = 'wl-shell-v4';
const SHELL = [
  '/static/app.css',
  '/static/app.js',
  '/static/htmx.min.js',
  '/static/icon-192.png',
  '/static/icon-512.png',
  '/manifest.webmanifest',
];
const OFFLINE_HTML =
  '<!doctype html><html lang="ru"><head><meta charset="utf-8">' +
  '<meta name="viewport" content="width=device-width, initial-scale=1">' +
  '<title>WatchAndLearn — офлайн</title></head><body style="font-family:system-ui;background:#101418;color:#e8eef5;padding:24px">' +
  '<h1>Нет сети</h1><p>WatchAndLearn кеширует только оболочку и статику. Для загрузки данных нужно подключение к серверу.</p>' +
  '</body></html>';

self.addEventListener('install', (event) => {
  event.waitUntil(caches.open(CACHE_NAME).then((cache) => cache.addAll(SHELL)).then(() => self.skipWaiting()));
});

self.addEventListener('activate', (event) => {
  event.waitUntil(
    caches.keys().then((keys) => Promise.all(keys.filter((k) => k !== CACHE_NAME).map((k) => caches.delete(k)))).then(() => self.clients.claim())
  );
});

self.addEventListener('fetch', (event) => {
  const req = event.request;
  if (req.method !== 'GET') return;
  const url = new URL(req.url);
  if (url.origin !== self.location.origin) return;
  // Кешируем только оболочку и статику; /api/* и HTML-страницы — всегда из сети.
  if (url.pathname.startsWith('/api/') || url.pathname === '/healthz' || url.pathname === '/sw.js') return;
  if (url.pathname.startsWith('/static/') || url.pathname === '/manifest.webmanifest') {
    // Сеть-первым: новая версия подхватывается сразу, кеш — только офлайн-фолбэк.
    event.respondWith(
      fetch(req)
        .then((res) => {
          if (res && res.ok) {
            const copy = res.clone();
            caches.open(CACHE_NAME).then((cache) => cache.put(req, copy));
          }
          return res;
        })
        .catch(() => caches.match(req).then((cached) => cached || Response.error()))
    );
    return;
  }
  if (req.mode === 'navigate') {
    event.respondWith(
      fetch(req).catch(() =>
        new Response(OFFLINE_HTML, { status: 503, headers: { 'Content-Type': 'text/html; charset=utf-8' } })
      )
    );
  }
});

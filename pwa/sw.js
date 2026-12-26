// Screen Time PWA Service Worker — offline fallback + cache
const CACHE = 'screen-time-v4';

self.addEventListener('install', e => {
  e.waitUntil(caches.open(CACHE).then(c => c.addAll(['/pwa/'])));
  self.skipWaiting();
});

self.addEventListener('activate', e => {
  e.waitUntil(caches.keys().then(keys =>
    Promise.all(keys.filter(k => k !== CACHE).map(k => caches.delete(k)))
  ));
  self.clients.claim();
});

self.addEventListener('fetch', e => {
  // The network first, so a new version of the page arrives. The cache is for a phone
  // that does not reach the home.
  e.respondWith(fetch(e.request).catch(() => caches.match(e.request)));
});

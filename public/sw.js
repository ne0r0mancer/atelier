// Atelier service worker: only there so Android installs the board as a real app
// (its own icon and window, no browser bar). It caches nothing: every request goes
// to the network as before, so the board is always live and never stale.
self.addEventListener('install', () => self.skipWaiting());
self.addEventListener('activate', e => e.waitUntil(self.clients.claim()));
self.addEventListener('fetch', e => {
  if (e.request.mode !== 'navigate') return;
  e.respondWith(fetch(e.request).catch(() => new Response(
    '<!doctype html><meta charset="utf-8"><meta name="viewport" content="width=device-width">' +
    '<title>Atelier</title><body style="font:16px system-ui;padding:24px;background:#f4f1ec;color:#16150f">' +
    '<h1 style="font-size:20px">Atelier est hors ligne</h1><p>Le Mac qui fait tourner le tableau ne répond pas. ' +
    'Vérifie qu’il est allumé et que Tailscale est connecté, puis <a href="">recharge</a>.</p>',
    { headers: { 'Content-Type': 'text/html; charset=utf-8' } })));
});

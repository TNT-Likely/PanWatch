// Retire the previous PanWatch PWA on this hostname when browsers check for updates.
self.addEventListener('install', (event) => event.waitUntil(self.skipWaiting()));
self.addEventListener('activate', (event) => {
  event.waitUntil((async () => {
    await caches.delete('panwatch-v2');
    await self.registration.unregister();
  })());
});

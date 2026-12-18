// Minimal service worker so mediapeek is installable as a PWA.
// It deliberately caches nothing: every request goes to the network, so
// media info is always live and nothing persists between visits.
self.addEventListener("install", () => self.skipWaiting());
self.addEventListener("activate", (e) => e.waitUntil(self.clients.claim()));
self.addEventListener("fetch", () => { /* network only */ });

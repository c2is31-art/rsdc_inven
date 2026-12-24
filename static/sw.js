const CACHE_NAME = "rsdc-inven-v5.0.21";
const APP_SHELL = [
  "/",
  "/static/styles.css?v=5.0.21",
  "/static/app.js?v=5.0.21",
  "/manifest.json",
  "/static/icons/quickcheck-logo.png?v=5.0.21",
  "/static/icons/icon-192.png?v=5.0.21"
];

self.addEventListener("install", (event) => {
  event.waitUntil(
    caches.open(CACHE_NAME).then((cache) => cache.addAll(APP_SHELL)).catch(() => null)
  );
  self.skipWaiting();
});

self.addEventListener("activate", (event) => {
  event.waitUntil(
    caches.keys().then((keys) =>
      Promise.all(keys.filter((k) => k !== CACHE_NAME).map((k) => caches.delete(k)))
    )
  );
  self.clients.claim();
});

self.addEventListener("fetch", (event) => {
  const url = new URL(event.request.url);
  if (url.pathname.startsWith("/api/") || event.request.method !== "GET") {
    return;
  }
  event.respondWith(
    fetch(event.request)
      .then((res) => {
        if (res && res.status === 200) {
          const clone = res.clone();
          caches.open(CACHE_NAME).then((c) => c.put(event.request, clone)).catch(() => null);
        }
        return res;
      })
      .catch(() => caches.match(event.request))
  );
});

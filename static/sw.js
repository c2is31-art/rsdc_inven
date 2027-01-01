const CACHE_NAME = "rsdc-inven-v5.0.31";
const APP_SHELL = [
  "/",
  "/static/styles.css?v=5.0.31",
  "/static/app.js?v=5.0.31",
  "/manifest.json",
  "/static/icons/quickcheck-logo.png?v=5.0.31",
  "/static/icons/icon-192.png?v=5.0.31"
];

self.addEventListener("install", (event) => {
  event.waitUntil(
    caches.open(CACHE_NAME).then((cache) => cache.addAll(APP_SHELL)).catch(() => null)
  );
  self.skipWaiting();
});

self.addEventListener("activate", (event) => {
  event.waitUntil(
    caches
      .keys()
      .then((keys) => Promise.all(keys.filter((k) => k !== CACHE_NAME).map((k) => caches.delete(k))))
      .then(() => self.clients.claim())
      .then(() =>
        self.clients.matchAll({ type: "window", includeUncontrolled: true }).then((clients) => {
          clients.forEach((client) => {
            try {
              client.postMessage({ type: "RSDC_SW_ACTIVATED", cacheName: CACHE_NAME });
            } catch (_) {
              // ignore
            }
          });
        })
      )
  );
});

self.addEventListener("fetch", (event) => {
  const url = new URL(event.request.url);
  if (
    url.pathname.startsWith("/api/") ||
    url.pathname === "/sw.js" ||
    url.pathname === "/health" ||
    event.request.method !== "GET"
  ) {
    return;
  }
  const isNav = event.request.mode === "navigate" || url.pathname === "/" || url.pathname === "/parking";
  event.respondWith(
    fetch(isNav ? new Request(event.request, { cache: "no-store" }) : event.request)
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

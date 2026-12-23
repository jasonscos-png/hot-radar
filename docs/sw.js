const CACHE_NAME = "hot-radar-v1";
const PRECACHE = ["./", "./manifest.webmanifest", "./apple-touch-icon.png"];

self.addEventListener("install", function(ev) {
  ev.waitUntil(
    caches.open(CACHE_NAME).then(function(cache) {
      return cache.addAll(PRECACHE).catch(function() {});
    })
  );
  self.skipWaiting();
});

self.addEventListener("activate", function(ev) {
  ev.waitUntil(
    caches.keys().then(function(keys) {
      return Promise.all(keys.filter(function(k) { return k !== CACHE_NAME; }).map(function(k) { return caches.delete(k); }));
    })
  );
  self.clients.claim();
});

self.addEventListener("fetch", function(ev) {
  if (ev.request.method !== "GET") return;
  if (ev.request.url.indexOf("/api/") !== -1 || ev.request.url.indexOf("data.js") !== -1) return;
  ev.respondWith(
    fetch(ev.request).then(function(resp) {
      if (resp && resp.status === 200 && resp.type === "basic") {
        const clone = resp.clone();
        caches.open(CACHE_NAME).then(function(cache) { cache.put(ev.request, clone); });
      }
      return resp;
    }).catch(function() {
      return caches.match(ev.request).then(function(hit) { return hit || caches.match("./"); });
    })
  );
});

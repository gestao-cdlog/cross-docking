/* Guarda a tela do coletor para abrir mesmo sem rede. A API nunca vai para o cache. */
const CACHE = "coletor-v3";
const ARQUIVOS = ["/coletor/", "/static/coletor/coletor.js", "/static/coletor/camera.js", "/static/coletor/coletor.css", "/static/coletor/manifest.webmanifest", "/static/coletor/icone.svg"];

self.addEventListener("install", (e) => {
  e.waitUntil(caches.open(CACHE).then((c) => c.addAll(ARQUIVOS)).then(() => self.skipWaiting()));
});
self.addEventListener("activate", (e) => {
  e.waitUntil(caches.keys().then((ks) => Promise.all(ks.filter((k) => k !== CACHE).map((k) => caches.delete(k)))).then(() => self.clients.claim()));
});
self.addEventListener("fetch", (e) => {
  const url = new URL(e.request.url);
  if (e.request.method !== "GET" || url.origin !== location.origin) return;
  if (!(url.pathname === "/coletor/" || url.pathname.startsWith("/static/coletor/"))) return;
  e.respondWith(
    fetch(e.request).then((resp) => {
      if (resp.ok && !resp.redirected) { const copia = resp.clone(); caches.open(CACHE).then((c) => c.put(e.request, copia)); }
      return resp;
    }).catch(() => caches.match(e.request))
  );
});

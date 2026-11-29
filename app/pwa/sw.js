/* Service worker del Panel Solar (PWA).
   - Solo intercepta GET del mismo origen (el botón «Actualizar ahora» hace POST a api.github.com: pasa de largo).
   - Navegación: RED primero, caché solo como respaldo sin conexión (los datos cambian cada hora).
   - La página se guarda bajo una clave fija ("index"), así «?t=...» de Recargar no multiplica entradas.
   - Estáticos (iconos/manifest): caché primero, ignorando la query. */
const CACHE = "panel-solar-v1";

self.addEventListener("install", () => self.skipWaiting());

self.addEventListener("activate", e => e.waitUntil((async () => {
  const keys = await caches.keys();
  await Promise.all(keys.filter(k => k !== CACHE).map(k => caches.delete(k)));
  await self.clients.claim();
})()));

self.addEventListener("fetch", e => {
  const req = e.request;
  if (req.method !== "GET") return;                 // POST (GitHub API) y demás: sin tocar
  let url;
  try { url = new URL(req.url); } catch (_) { return; }
  if (url.origin !== self.location.origin) return;  // cross-origin: sin tocar

  if (req.mode === "navigate" || req.destination === "document") {
    e.respondWith((async () => {
      try {
        const net = await fetch(req);
        const c = await caches.open(CACHE);
        c.put("index", net.clone());
        return net;
      } catch (_) {
        const c = await caches.open(CACHE);
        return (await c.match("index")) || Response.error();
      }
    })());
    return;
  }

  e.respondWith((async () => {
    const c = await caches.open(CACHE);
    const hit = await c.match(req, { ignoreSearch: true });
    if (hit) return hit;
    try {
      const net = await fetch(req);
      if (net.ok) c.put(req, net.clone());
      return net;
    } catch (_) {
      return hit || Response.error();
    }
  })());
});

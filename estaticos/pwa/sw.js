/**
 * Service Worker de CentriQ Guardia (Offline-First).
 *
 * Estrategias:
 * - Cache-First para el shell PWA (/pwa/, CSS, módulos JS ES6, manifest e íconos).
 * - Network-Only estricto para mutaciones (POST/PUT/PATCH/DELETE) y endpoints /api/.
 *   Nunca se cachea POST /api/v1/movil/sincronizar/ ni respuestas privadas de API
 *   para preservar el aislamiento multi-empresa (datos de dominio viven en IndexedDB).
 */

const VERSION_CACHE = "centriq-pwa-shell-v12";

const RECURSOS_SHELL = [
  "/pwa/",
  "/pwa/ingresar/",
  "/pwa/manifest.json",
  "/estaticos/pwa/manifest.json",
  "/estaticos/CentriQ-Brand-Kit/04-tokens/centriq-tokens.css",
  "/estaticos/css/pwa_guardia.css?v=12",
  "/estaticos/CentriQ-Brand-Kit/01-logos/svg/centriq-horizontal-sin-bajada-negativo.svg",
  "/estaticos/CentriQ-Brand-Kit/02-web/favicon.svg",
  "/estaticos/CentriQ-Brand-Kit/02-web/favicon.ico",
  "/estaticos/CentriQ-Brand-Kit/02-web/favicon-32x32.png",
  "/estaticos/CentriQ-Brand-Kit/02-web/favicon-16x16.png",
  "/estaticos/CentriQ-Brand-Kit/02-web/apple-touch-icon.png",
  "/estaticos/CentriQ-Brand-Kit/02-web/android-chrome-192x192.png",
  "/estaticos/CentriQ-Brand-Kit/02-web/android-chrome-512x512.png",
  "/estaticos/CentriQ-Brand-Kit/02-web/maskable-icon-192x192.png",
  "/estaticos/CentriQ-Brand-Kit/02-web/maskable-icon-512x512.png",
  "/estaticos/CentriQ-Brand-Kit/03-app/app-icon-master.svg",
  "/estaticos/js/pwa/base_datos_local.js?v=12",
  "/estaticos/js/pwa/lector_qr.js?v=12",
  "/estaticos/js/pwa/camara_evidencia.js?v=12",
  "/estaticos/js/pwa/grabador_audio.js?v=12",
  "/estaticos/js/pwa/sincronizador.js?v=12",
  "/estaticos/js/pwa/aplicacion.js?v=12",
  "https://unpkg.com/html5-qrcode@2.3.8/html5-qrcode.min.js",
];

self.addEventListener("install", (evento) => {
  evento.waitUntil(
    caches.open(VERSION_CACHE).then(async (cache) => {
      // Precacheo resiliente: evita abortar la instalación si un recurso puntual falla
      await Promise.allSettled(
        RECURSOS_SHELL.map((url) =>
          cache.add(new Request(url, { cache: "reload" }))
        )
      );
      await self.skipWaiting();
    })
  );
});

self.addEventListener("activate", (evento) => {
  evento.waitUntil(
    caches
      .keys()
      .then((nombres) =>
        Promise.all(
          nombres
            .filter((nombre) => nombre !== VERSION_CACHE)
            .map((nombre) => caches.delete(nombre))
        )
      )
      .then(() => self.clients.claim())
  );
});

self.addEventListener("message", (evento) => {
  const datos = evento.data || {};
  if (datos.tipo === "SALTAR_ESPERA") {
    self.skipWaiting();
  }
  if (datos.tipo === "LIMPIAR_CACHE") {
    evento.waitUntil(
      caches.keys().then((nombres) => Promise.all(nombres.map((n) => caches.delete(n))))
    );
  }
});

/**
 * Determina si una petición GET corresponde al shell estático de la PWA.
 * @param {URL} url
 * @returns {boolean}
 */
function esRecursoShellPwa(url) {
  if (url.origin === self.location.origin) {
    if (
      url.pathname === "/pwa" ||
      url.pathname === "/pwa/" ||
      url.pathname === "/pwa/manifest.json"
    ) {
      return true;
    }
    if (
      url.pathname.startsWith("/estaticos/pwa/") ||
      url.pathname.startsWith("/estaticos/js/pwa/") ||
      url.pathname.startsWith("/estaticos/CentriQ-Brand-Kit/") ||
      url.pathname === "/estaticos/css/pwa_guardia.css"
    ) {
      return true;
    }
  }
  // Permite cachear la librería html5-qrcode tras su primera carga para uso sin red
  if (url.href.includes("html5-qrcode")) {
    return true;
  }
  return false;
}

self.addEventListener("fetch", (evento) => {
  const { request } = evento;
  const url = new URL(request.url);

  // 1. Nunca interceptar ni cachear mutaciones (ej. POST /api/v1/movil/sincronizar/)
  if (request.method !== "GET") {
    return;
  }

  // 2. Nunca cachear endpoints de API en Cache Storage (evita fugas entre empresas)
  if (url.origin === self.location.origin && url.pathname.startsWith("/api/")) {
    return;
  }

  // 3. Navegación HTML dentro de /pwa/: Network-First con fallback a caché offline
  if (
    request.mode === "navigate" &&
    url.origin === self.location.origin &&
    (url.pathname === "/pwa" || url.pathname === "/pwa/")
  ) {
    evento.respondWith(manejarNavegacionNetworkFirst(request));
    return;
  }

  // 4. Estrategia Cache-First para el shell estático de la PWA
  if (esRecursoShellPwa(url)) {
    evento.respondWith(manejarCacheFirst(request));
  }
});

/**
 * Estrategia Network-First para el documento HTML /pwa/: mantiene sesión/empresa fresca
 * en línea y entrega el shell cacheado cuando el guardia opera sin señal.
 * @param {Request} request
 * @returns {Promise<Response>}
 */
async function manejarNavegacionNetworkFirst(request) {
  const cache = await caches.open(VERSION_CACHE);
  try {
    const respuestaRed = await fetch(request);
    if (respuestaRed && respuestaRed.ok) {
      cache.put("/pwa/", respuestaRed.clone()).catch(() => {});
    }
    return respuestaRed;
  } catch (_errorRed) {
    const shell = (await cache.match(request)) || (await cache.match("/pwa/"));
    if (shell) {
      return shell;
    }
    return new Response("Sin conexión y pantalla PWA no disponible en caché local.", {
      status: 503,
      statusText: "Sin conexion",
      headers: { "Content-Type": "text/plain; charset=utf-8" },
    });
  }
}

/**
 * Responde desde caché primero; si no existe, consulta red y almacena copia válida.
 * Si falla la red en navegación, entrega /pwa/ desde caché.
 * @param {Request} request
 * @returns {Promise<Response>}
 */
async function manejarCacheFirst(request) {
  const cache = await caches.open(VERSION_CACHE);
  const enCache = await cache.match(request, { ignoreSearch: false });
  if (enCache) {
    return enCache;
  }

  try {
    const respuestaRed = await fetch(request);
    if (respuestaRed && (respuestaRed.ok || respuestaRed.type === "opaque")) {
      cache.put(request, respuestaRed.clone()).catch(() => {});
    }
    return respuestaRed;
  } catch (_errorRed) {
    if (request.mode === "navigate") {
      const shell = await cache.match("/pwa/");
      if (shell) {
        return shell;
      }
    }
    return new Response("Sin conexión y recurso no disponible en caché local.", {
      status: 503,
      statusText: "Sin conexion",
      headers: { "Content-Type": "text/plain; charset=utf-8" },
    });
  }
}

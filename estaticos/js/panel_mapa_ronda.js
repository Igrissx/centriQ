/**
 * CentriQ — Mapa Interactivo de Recorrido GPS de Ronda (Leaflet + OpenStreetMap)
 * Construye popups exclusivamente con nodos DOM (textContent) para prevenir XSS.
 */
(function () {
  "use strict";

  function esCoordenadaValida(valor) {
    return typeof valor === "number" && Number.isFinite(valor);
  }

  function esUrlSegura(url) {
    if (typeof url !== "string") return false;
    const limpia = url.trim();
    if (!limpia) return false;
    if (limpia.startsWith("/") && !limpia.startsWith("//")) return true;
    try {
      const parsed = new URL(limpia, window.location.origin);
      return parsed.protocol === "https:" || parsed.protocol === "http:";
    } catch (_err) {
      return false;
    }
  }

  function crearElemento(tag, clase, texto) {
    const el = document.createElement(tag);
    if (clase) el.className = clase;
    if (texto !== undefined && texto !== null) {
      el.textContent = String(texto);
    }
    return el;
  }

  function construirPopupMarcaje(marcaje) {
    const raiz = crearElemento("div", "popup-ronda");

    const titulo = crearElemento(
      "div",
      "popup-ronda__titulo",
      `#${marcaje.orden} · ${marcaje.punto_codigo || ""} — ${marcaje.punto_nombre || "Punto"}`
    );
    raiz.appendChild(titulo);

    const meta = crearElemento("div", "popup-ronda__meta");
    const hora = marcaje.hora_dispositivo_legible || "—";
    const tramo = marcaje.tiempo_tramo_legible ? ` (${marcaje.tiempo_tramo_legible})` : "";
    meta.appendChild(crearElemento("div", null, `Hora: ${hora}${tramo}`));

    const estadoTexto = marcaje.estado_validacion_etiqueta || marcaje.estado_validacion || "Válido";
    const redTexto = marcaje.capturado_sin_conexion ? "Offline" : "En línea";
    meta.appendChild(crearElemento("div", null, `Estado: ${estadoTexto} · ${redTexto}`));

    if (esCoordenadaValida(marcaje.precision_gps_metros)) {
      meta.appendChild(
        crearElemento("div", null, `Precisión GPS: ±${Math.round(marcaje.precision_gps_metros)} m`)
      );
    }
    raiz.appendChild(meta);

    if (marcaje.observacion) {
      const obs = crearElemento("p", "popup-ronda__obs", marcaje.observacion);
      raiz.appendChild(obs);
    }

    if (Array.isArray(marcaje.novedades) && marcaje.novedades.length > 0) {
      const listaNov = crearElemento("div", "popup-ronda__novedades");
      marcaje.novedades.forEach(function (nov) {
        const item = crearElemento("div", "popup-ronda__novedad");
        const sev = nov.severidad_etiqueta || nov.severidad || "Novedad";
        item.appendChild(crearElemento("strong", null, `[${sev}] ${nov.titulo || "Novedad"}`));
        if (nov.descripcion) {
          item.appendChild(crearElemento("div", null, nov.descripcion));
        }
        listaNov.appendChild(item);
      });
      raiz.appendChild(listaNov);
    }

    if (esUrlSegura(marcaje.foto_url)) {
      const img = document.createElement("img");
      img.src = marcaje.foto_url;
      img.alt = `Evidencia punto #${marcaje.orden}`;
      img.className = "popup-ronda__foto";
      img.setAttribute("data-evidencia-url", marcaje.foto_url);
      img.setAttribute(
        "data-evidencia-titulo",
        `Evidencia #${marcaje.orden} — ${marcaje.punto_nombre || ""}`
      );
      img.setAttribute("data-evidencia-detalle", `Hora: ${hora}`);
      raiz.appendChild(img);
    }

    return raiz;
  }

  function construirPopupNovedad(novedad) {
    const raiz = crearElemento("div", "popup-ronda");
    const sev = novedad.severidad_etiqueta || novedad.severidad || "Novedad";
    raiz.appendChild(
      crearElemento("div", "popup-ronda__titulo", `[${sev}] ${novedad.titulo || "Novedad"}`)
    );

    if (novedad.hora_legible) {
      raiz.appendChild(crearElemento("div", "popup-ronda__meta", `Hora: ${novedad.hora_legible}`));
    }

    if (novedad.descripcion) {
      raiz.appendChild(crearElemento("p", "popup-ronda__obs", novedad.descripcion));
    }

    if (esUrlSegura(novedad.foto_url)) {
      const img = document.createElement("img");
      img.src = novedad.foto_url;
      img.alt = novedad.titulo || "Fotografía de novedad";
      img.className = "popup-ronda__foto";
      img.setAttribute("data-evidencia-url", novedad.foto_url);
      img.setAttribute("data-evidencia-titulo", novedad.titulo || "Novedad");
      img.setAttribute("data-evidencia-detalle", `Hora: ${novedad.hora_legible || ""}`);
      raiz.appendChild(img);
    }

    return raiz;
  }

  function crearIconoNumerado(orden, variante) {
    const numeroSeguro = Number.isInteger(orden) ? String(orden) : "•";
    const claseVariante = variante ? ` marcador-ronda--${variante}` : "";
    return window.L.divIcon({
      className: "marcador-ronda-wrapper",
      html: `<span class="marcador-ronda${claseVariante}">${numeroSeguro}</span>`,
      iconSize: [30, 30],
      iconAnchor: [15, 15],
      popupAnchor: [0, -16],
    });
  }

  function crearIconoNovedad() {
    return window.L.divIcon({
      className: "marcador-ronda-wrapper",
      html: '<span class="marcador-ronda marcador-ronda--novedad">!</span>',
      iconSize: [30, 30],
      iconAnchor: [15, 15],
      popupAnchor: [0, -16],
    });
  }

  function inicializarMapaRonda() {
    const contenedor = document.getElementById("mapa-ronda-leaflet");
    const nodoDatos = document.getElementById("datos-mapa-ronda");
    if (!contenedor || !nodoDatos) return;

    let datos;
    try {
      datos = JSON.parse(nodoDatos.textContent || "{}");
    } catch (_err) {
      contenedor.textContent = "No fue posible leer los datos de geolocalización de la ronda.";
      return;
    }

    if (typeof window.L === "undefined") {
      contenedor.classList.add("mapa-ronda-contenedor--error");
      contenedor.textContent =
        "No se pudo cargar la librería de mapas (verifica la conexión a internet). Las coordenadas siguen disponibles en el listado inferior.";
      return;
    }

    const marcajes = Array.isArray(datos.marcajes) ? datos.marcajes : [];
    const novedadesSinMarcaje = Array.isArray(datos.novedades_sin_marcaje)
      ? datos.novedades_sin_marcaje
      : [];

    const mapa = window.L.map(contenedor, {
      scrollWheelZoom: true,
    });

    const capaMapa = window.L.tileLayer(
      "https://{s}.basemaps.cartocdn.com/rastertiles/voyager/{z}/{x}/{y}{r}.png",
      {
        subdomains: "abcd",
        maxZoom: 20,
        attribution: "&copy; OpenStreetMap contributors &copy; CARTO",
      }
    );
    const capaSatelite = window.L.tileLayer(
      "https://server.arcgisonline.com/ArcGIS/rest/services/World_Imagery/MapServer/tile/{z}/{y}/{x}",
      {
        maxZoom: 19,
        attribution: "Tiles &copy; Esri",
      }
    );

    capaMapa.addTo(mapa);
    window.L.control
      .layers(
        {
          Mapa: capaMapa,
          Satélite: capaSatelite,
        },
        null,
        { position: "topright" }
      )
      .addTo(mapa);

    // Geocerca de la instalación si tiene coordenadas configuradas
    const inst = datos.instalacion || {};
    if (esCoordenadaValida(inst.latitud) && esCoordenadaValida(inst.longitud)) {
      const radio = Number(inst.radio_geocerca_metros);
      if (Number.isFinite(radio) && radio > 0) {
        window.L.circle([inst.latitud, inst.longitud], {
          radius: radio,
          color: "#0D9488",
          weight: 1.5,
          dashArray: "6 6",
          fillColor: "#0D9488",
          fillOpacity: 0.08,
        }).addTo(mapa);
      }
    }

    const coordenadasRecorrido = [];
    const todosLosPuntosBounds = [];
    const marcadoresPorId = new Map();
    let marcajesSinGps = 0;

    marcajes.forEach(function (marcaje) {
      if (!esCoordenadaValida(marcaje.latitud) || !esCoordenadaValida(marcaje.longitud)) {
        marcajesSinGps += 1;
        return;
      }

      const coord = [marcaje.latitud, marcaje.longitud];
      coordenadasRecorrido.push(coord);
      todosLosPuntosBounds.push(coord);

      let variante = "normal";
      if (
        marcaje.tiene_novedad ||
        marcaje.estado_validacion === "FUERA_GEOCERCA" ||
        marcaje.estado_validacion === "QR_INVALIDO"
      ) {
        variante = "novedad";
      } else if (marcaje.estado_validacion === "ATRASADO") {
        variante = "alerta";
      }

      const marcador = window.L.marker(coord, {
        icon: crearIconoNumerado(Number(marcaje.orden), variante),
      }).addTo(mapa);

      marcador.bindPopup(construirPopupMarcaje(marcaje), { maxWidth: 290 });
      if (marcaje.id) {
        marcadoresPorId.set(String(marcaje.id), marcador);
      }
    });

    // Polilínea de recorrido si hay >= 2 marcajes con GPS
    if (coordenadasRecorrido.length >= 2) {
      window.L.polyline(coordenadasRecorrido, {
        color: "#0D9488",
        weight: 4,
        opacity: 0.85,
        dashArray: "8 6",
        lineJoin: "round",
      }).addTo(mapa);
    }

    // Novedades independientes con coordenadas GPS
    novedadesSinMarcaje.forEach(function (nov) {
      if (!esCoordenadaValida(nov.latitud) || !esCoordenadaValida(nov.longitud)) {
        return;
      }
      const coord = [nov.latitud, nov.longitud];
      todosLosPuntosBounds.push(coord);

      const marcadorNov = window.L.marker(coord, {
        icon: crearIconoNovedad(),
      }).addTo(mapa);
      marcadorNov.bindPopup(construirPopupNovedad(nov), { maxWidth: 290 });
    });

    // Aviso si algunos marcajes no tienen coordenadas
    const avisoParcial = document.getElementById("aviso-gps-parcial");
    if (avisoParcial && marcajesSinGps > 0 && marcajes.length > 0) {
      avisoParcial.textContent = `${marcajesSinGps} de ${marcajes.length} punto(s) escaneado(s) no registraron coordenadas GPS y no aparecen trazados en el mapa.`;
      avisoParcial.hidden = false;
    }

    // Encuadre automático del mapa
    if (todosLosPuntosBounds.length >= 2) {
      mapa.fitBounds(window.L.latLngBounds(todosLosPuntosBounds), {
        padding: [36, 36],
        maxZoom: 18,
      });
    } else if (todosLosPuntosBounds.length === 1) {
      mapa.setView(todosLosPuntosBounds[0], 17);
    } else if (esCoordenadaValida(inst.latitud) && esCoordenadaValida(inst.longitud)) {
      mapa.setView([inst.latitud, inst.longitud], 16);
    }

    // Enfoque interactivo desde la tabla cronológica
    document.addEventListener("click", function (evento) {
      const boton = evento.target.closest("[data-enfocar-marcaje]");
      if (!boton) return;
      const marcajeId = boton.getAttribute("data-enfocar-marcaje");
      const marcador = marcadoresPorId.get(String(marcajeId));
      if (!marcador) return;

      contenedor.scrollIntoView({ behavior: "smooth", block: "center" });
      mapa.setView(marcador.getLatLng(), Math.max(mapa.getZoom(), 17), { animate: true });
      marcador.openPopup();
    });
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", inicializarMapaRonda);
  } else {
    inicializarMapaRonda();
  }
})();

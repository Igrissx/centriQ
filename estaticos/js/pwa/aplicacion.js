/**
 * Orquestador principal de la PWA Offline-First para guardias de CentriQ.
 *
 * - Registra el Service Worker (`sw.js`).
 * - Carga precarga (red o IndexedDB) particionada por `empresa_id`.
 * - Gestiona escaneo QR offline (`hash_qr_esperado`), captura GPS, fotos comprimidas,
 *   reporte de novedades, cola de pendientes y sincronización automática al volver en línea.
 * - PROHIBIDO usar HTMX o Bootstrap: 100% JS ES6 modular y DOM nativo seguro.
 */

import {
  contarPendientes,
  descartarRechazado,
  encolarEjecucionRonda,
  encolarMarcaje,
  encolarNovedad,
  generarUuidV4,
  guardarRondaActiva,
  limpiarDatosLocales,
  limpiarRondaActiva,
  listarHistorialLocal,
  listarPendientes,
  obtenerRondaActiva,
  obtenerUltimaEmpresaActiva,
} from "./base_datos_local.js?v=8";
import { comprimirFotoEvidencia } from "./camara_evidencia.js?v=8";
import {
  ControladorLectorQr,
  obtenerPosicionGps,
  validarQrOffline,
} from "./lector_qr.js?v=8";
import {
  iniciarObservadorRed,
  precargarDatosMovil,
  sincronizarPendientes,
} from "./sincronizador.js?v=8";

/** Estado central de la pantalla del guardia */
const estadoApp = {
  empresaId: null,
  precarga: null,
  actualizadoEn: null,
  turnoSeleccionadoId: null,
  instalacionSeleccionadaId: null,
  vistaActiva: "ronda",
  qrValidado: null,
  gpsActual: null,
  fotoMarcaje: null,
  fotoNovedad: null,
  ultimoMarcajeUuid: null,
  ultimoMarcajeInstalacionId: null,
  ultimoMarcajeTurnoId: null,
  rondaActiva: null,
  sincronizando: false,
};

let lectorQr = null;
let intervaloCronometro = null;

function formatearCronometro(totalSegundos) {
  const seg = Math.max(0, Math.floor(Number(totalSegundos || 0)));
  const horas = Math.floor(seg / 3600);
  const minutos = Math.floor((seg % 3600) / 60);
  const segundos = seg % 60;
  return `${String(horas).padStart(2, "0")}:${String(minutos).padStart(2, "0")}:${String(segundos).padStart(2, "0")}`;
}

function formatearTramoCorto(totalSegundos) {
  const seg = Math.max(0, Math.floor(Number(totalSegundos || 0)));
  const horas = Math.floor(seg / 3600);
  const minutos = Math.floor((seg % 3600) / 60);
  const segundos = seg % 60;
  if (horas > 0) {
    return `+${horas}h ${String(minutos).padStart(2, "0")}m ${String(segundos).padStart(2, "0")}s`;
  }
  return `+${String(minutos).padStart(2, "0")}m ${String(segundos).padStart(2, "0")}s`;
}

function actualizarCronometroUi() {
  const banner = el("banner-ronda-activa");
  const relojTotal = el("cronometro-total");
  const relojTramo = el("cronometro-tramo");
  const badgeProgreso = el("progreso-ronda-badge");
  const vistaInicio = el("vista-inicio-ronda");
  const vistaEnCurso = el("vista-ronda-en-curso");
  const tituloInstActiva = el("titulo-instalacion-ronda-activa");
  const textoProgreso = el("texto-progreso-ronda");
  const barraRelleno = el("barra-progreso-ronda-relleno");

  const ronda = estadoApp.rondaActiva;
  if (!ronda) {
    if (banner) banner.hidden = true;
    if (vistaInicio) vistaInicio.hidden = false;
    if (vistaEnCurso) vistaEnCurso.hidden = true;
    if (intervaloCronometro) {
      clearInterval(intervaloCronometro);
      intervaloCronometro = null;
    }
    return;
  }

  const ahoraMs = Date.now();
  const inicioMs = new Date(ronda.iniciada_en_dispositivo).getTime();
  const ultimoMs = new Date(ronda.ultimo_marcaje_en || ronda.iniciada_en_dispositivo).getTime();
  const segTotal = Math.max(0, Math.floor((ahoraMs - inicioMs) / 1000));
  const segTramo = Math.max(0, Math.floor((ahoraMs - ultimoMs) / 1000));

  const marcadosSet = new Set((ronda.marcajes_ronda || []).map((m) => String(m.punto_control_id)));
  const marcados = marcadosSet.size;
  const esperados = Number(ronda.puntos_esperados || 0);
  const porcentaje = esperados > 0 ? Math.min(100, Math.round((marcados / esperados) * 100)) : 0;

  if (banner) banner.hidden = false;
  if (vistaInicio) vistaInicio.hidden = true;
  if (vistaEnCurso) vistaEnCurso.hidden = false;
  if (tituloInstActiva) tituloInstActiva.textContent = ronda.instalacion_nombre || "Ronda en curso";
  if (relojTotal) relojTotal.textContent = formatearCronometro(segTotal);
  if (relojTramo) relojTramo.textContent = `Desde último punto: ${formatearTramoCorto(segTramo)}`;
  if (badgeProgreso) badgeProgreso.textContent = `${marcados} / ${esperados} pts`;
  if (textoProgreso) textoProgreso.textContent = `${marcados} / ${esperados} puntos (${porcentaje}%)`;
  if (barraRelleno) barraRelleno.style.width = `${porcentaje}%`;

  if (!intervaloCronometro) {
    intervaloCronometro = setInterval(actualizarCronometroUi, 1000);
  }
}

async function manejarIniciarRonda(instalacionForzada = null) {
  try {
    if (!estadoApp.empresaId) {
      mostrarNotificacion("Primero actualiza la precarga para iniciar una ronda.", "alerta");
      return null;
    }
    const empresa = estadoApp.precarga?.empresa;
    if (empresa && empresa.permite_operacion === false) {
      mostrarNotificacion(`Operación bloqueada: contrato ${empresa.estado_contrato}.`, "error");
      return null;
    }

    const turno = obtenerTurnoActivo();
    const instalacion = instalacionForzada || obtenerInstalacionActiva();
    if (!instalacion) {
      mostrarNotificacion("No hay una instalación activa disponible para iniciar ronda.", "error");
      return null;
    }

    const ahoraIso = new Date().toISOString();
    const puntosEsperados = Array.isArray(instalacion.puntos_control)
      ? instalacion.puntos_control.length
      : 0;

    const nuevaRonda = {
      uuid_cliente: generarUuidV4(),
      instalacion_id: String(instalacion.id),
      instalacion_nombre: instalacion.nombre,
      turno_id: turno ? String(turno.id) : null,
      iniciada_en_dispositivo: ahoraIso,
      ultimo_marcaje_en: ahoraIso,
      puntos_esperados: puntosEsperados,
      marcajes_ronda: [],
    };

    estadoApp.rondaActiva = nuevaRonda;
    await guardarRondaActiva(estadoApp.empresaId, nuevaRonda);
    await encolarEjecucionRonda(
      estadoApp.empresaId,
      {
        uuid_cliente: nuevaRonda.uuid_cliente,
        instalacion_id: nuevaRonda.instalacion_id,
        turno_id: nuevaRonda.turno_id,
        estado: "EN_CURSO",
        iniciada_en_dispositivo: nuevaRonda.iniciada_en_dispositivo,
        puntos_esperados: puntosEsperados,
        puntos_marcados: 0,
      },
      { etiqueta: `Ronda iniciada · ${instalacion.nombre}` }
    );

    actualizarCronometroUi();
    await renderizarVistaRonda();
    await actualizarIndicadorRedYPendientes();
    mostrarNotificacion(`Ronda iniciada en ${instalacion.nombre}. Cronómetro en marcha.`, "exito");
    return nuevaRonda;
  } catch (err) {
    mostrarNotificacion(err?.message || "No se pudo iniciar la ronda.", "error");
    return null;
  }
}

async function manejarFinalizarRonda() {
  const ronda = estadoApp.rondaActiva;
  if (!estadoApp.empresaId || !ronda) {
    return;
  }

  const marcadosSet = new Set((ronda.marcajes_ronda || []).map((m) => String(m.punto_control_id)));
  const marcados = marcadosSet.size;
  const esperados = Number(ronda.puntos_esperados || 0);
  const faltantes = Math.max(0, esperados - marcados);

  if (faltantes > 0) {
    const confirmar = window.confirm(
      `Aún faltan ${faltantes} punto(s) por marcar (${marcados}/${esperados}). ¿Deseas finalizar la ronda como incompleta?`
    );
    if (!confirmar) {
      return;
    }
  } else {
    const confirmar = window.confirm(
      `Completaste los ${marcados} puntos de la ronda. ¿Confirmas finalizar la ronda?`
    );
    if (!confirmar) {
      return;
    }
  }

  const finIso = new Date().toISOString();
  const duracionSeg = Math.max(
    0,
    Math.round((new Date(finIso).getTime() - new Date(ronda.iniciada_en_dispositivo).getTime()) / 1000)
  );
  const estadoFinal = faltantes === 0 && esperados > 0 ? "FINALIZADA" : "INCOMPLETA";

  await encolarEjecucionRonda(
    estadoApp.empresaId,
    {
      uuid_cliente: ronda.uuid_cliente,
      instalacion_id: ronda.instalacion_id,
      turno_id: ronda.turno_id,
      estado: estadoFinal,
      iniciada_en_dispositivo: ronda.iniciada_en_dispositivo,
      finalizada_en_dispositivo: finIso,
      duracion_segundos: duracionSeg,
      puntos_esperados: esperados,
      puntos_marcados: marcados,
    },
    { etiqueta: `Ronda ${estadoFinal} · ${ronda.instalacion_nombre}` }
  );

  await limpiarRondaActiva(estadoApp.empresaId);
  estadoApp.rondaActiva = null;
  actualizarCronometroUi();
  await renderizarVistaRonda();
  await actualizarIndicadorRedYPendientes();

  mostrarNotificacion(
    `Ronda ${estadoFinal === "FINALIZADA" ? "finalizada" : "cerrada incompleta"} en ${formatearCronometro(duracionSeg)} (${marcados}/${esperados} pts).`,
    estadoFinal === "FINALIZADA" ? "exito" : "alerta"
  );

  if (navigator.onLine) {
    await ejecutarSincronizacionManual(true);
  }
}

/**
 * Atajo para obtener elementos por ID.
 * @param {string} id
 * @returns {HTMLElement | null}
 */
function el(id) {
  return document.getElementById(id);
}

/**
 * Escapa texto para evitar inyección HTML al construir plantillas ligeras.
 * @param {unknown} valor
 * @returns {string}
 */
function escaparHtml(valor) {
  return String(valor ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;")
    .replace(/'/g, "&#39;");
}

/**
 * Formatea una fecha ISO a hora local chilena legible (HH:MM).
 * @param {string | null | undefined} fechaIso
 * @returns {string}
 */
function formatearHoraCorta(fechaIso) {
  if (!fechaIso) {
    return "--:--";
  }
  const fecha = new Date(fechaIso);
  if (Number.isNaN(fecha.getTime())) {
    return "--:--";
  }
  return fecha.toLocaleTimeString("es-CL", {
    hour: "2-digit",
    minute: "2-digit",
  });
}

/**
 * Muestra un aviso flotante temporal en la parte inferior de la pantalla.
 * @param {string} mensaje
 * @param {"exito" | "alerta" | "error" | "info"} [tipo]
 */
function mostrarNotificacion(mensaje, tipo = "info") {
  const contenedor = el("zona-notificaciones");
  if (!contenedor) {
    return;
  }
  const aviso = document.createElement("div");
  aviso.className = `notificacion notificacion--${tipo}`;
  aviso.setAttribute("role", "status");
  aviso.textContent = mensaje;
  contenedor.appendChild(aviso);

  setTimeout(() => {
    aviso.classList.add("notificacion--ocultar");
    setTimeout(() => aviso.remove(), 250);
  }, 3800);
}

/**
 * Registra el Service Worker de CentriQ Guardia.
 */
async function registrarServiceWorker() {
  if (!("serviceWorker" in navigator)) {
    return;
  }
  try {
    await navigator.serviceWorker.register("/pwa/sw.js", { scope: "/pwa/" });
  } catch (_errPrimario) {
    try {
      await navigator.serviceWorker.register("/estaticos/pwa/sw.js");
    } catch (_errSecundario) {
      // Continuar operando con IndexedDB aunque el SW no pueda registrarse en este origen
    }
  }
}

/**
 * Obtiene el turno actualmente seleccionado.
 * @returns {object | null}
 */
function obtenerTurnoActivo() {
  const turnos = estadoApp.precarga?.turnos_activos || [];
  if (turnos.length === 0) {
    return null;
  }
  return (
    turnos.find((t) => String(t.id) === String(estadoApp.turnoSeleccionadoId)) ||
    turnos[0]
  );
}

/**
 * Obtiene la instalación correspondiente al turno activo o, en modo ronda libre,
 * la instalación seleccionada por el guardia (o la primera activa precargada).
 * @returns {object | null}
 */
function obtenerInstalacionActiva() {
  const turno = obtenerTurnoActivo();
  const instalaciones = estadoApp.precarga?.instalaciones || [];
  if (!turno) {
    if (estadoApp.instalacionSeleccionadaId) {
      const seleccionada = instalaciones.find(
        (inst) => String(inst.id) === String(estadoApp.instalacionSeleccionadaId)
      );
      if (seleccionada) {
        return seleccionada;
      }
    }
    return instalaciones[0] || null;
  }
  return (
    instalaciones.find((inst) => String(inst.id) === String(turno.instalacion_id)) ||
    instalaciones[0] ||
    null
  );
}

/**
 * Actualiza el indicador permanente de red y pendientes en la barra superior.
 */
async function actualizarIndicadorRedYPendientes() {
  const insignia = el("indicador-red");
  const textoEstado = el("indicador-red-texto");
  const contadorTab = el("contador-cola-tab");
  const botonSync = el("btn-sincronizar-manual");

  let pendientes = 0;
  let rechazados = 0;

  if (estadoApp.empresaId) {
    try {
      const cola = await listarPendientes(estadoApp.empresaId);
      pendientes = cola.totalPendientes;
      rechazados = cola.rechazados.length;
    } catch (_err) {
      pendientes = 0;
    }
  }

  const enLinea = navigator.onLine;

  if (insignia && textoEstado) {
    insignia.classList.remove(
      "insignia-red--en-linea",
      "insignia-red--sin-conexion",
      "insignia-red--error"
    );

    if (!enLinea) {
      insignia.classList.add("insignia-red--sin-conexion");
      textoEstado.textContent = `Sin conexión — ${pendientes} pendiente${pendientes === 1 ? "" : "s"}`;
    } else if (rechazados > 0) {
      insignia.classList.add("insignia-red--error");
      textoEstado.textContent = `En línea — ${rechazados} rechazado${rechazados === 1 ? "" : "s"}`;
    } else if (pendientes > 0) {
      insignia.classList.add("insignia-red--sin-conexion");
      textoEstado.textContent = estadoApp.sincronizando
        ? `Sincronizando (${pendientes})...`
        : `En línea — ${pendientes} pendiente${pendientes === 1 ? "" : "s"}`;
    } else {
      insignia.classList.add("insignia-red--en-linea");
      textoEstado.textContent = "En línea";
    }
  }

  if (contadorTab) {
    const totalBadge = pendientes + rechazados;
    contadorTab.textContent = String(totalBadge);
    contadorTab.hidden = totalBadge === 0;
  }

  if (botonSync) {
    botonSync.disabled = estadoApp.sincronizando;
    botonSync.textContent = estadoApp.sincronizando
      ? "Sincronizando..."
      : pendientes > 0
        ? `Sincronizar (${pendientes})`
        : "Sincronizar";
  }
}

/**
 * Renderiza el encabezado del guardia, banner de contrato, selector de turno y puntos.
 */
async function renderizarVistaRonda() {
  const bannerContrato = el("banner-contrato");
  const resumenGuardia = el("resumen-guardia");
  const selectorTurno = el("selector-turno");
  const tarjetaInstalacion = el("info-instalacion");
  const listaPuntos = el("lista-puntos-control");

  if (!estadoApp.precarga) {
    if (listaPuntos) {
      listaPuntos.innerHTML =
        '<p class="estado-vacio">Sin precarga disponible. Presiona "Actualizar precarga" cuando tengas señal.</p>';
    }
    return;
  }

  const { empresa, guardia, turnos_activos: turnos } = estadoApp.precarga;

  if (resumenGuardia) {
    const nombreGuardia = guardia?.nombre_completo || guardia?.usuario || "Guardia";
    const nombreEmpresa = empresa?.nombre || "CentriQ";
    resumenGuardia.textContent = `${nombreGuardia} · ${nombreEmpresa}`;
  }

  // Aviso crítico si el contrato SaaS impide operar (Suspendido / Vencido)
  if (bannerContrato) {
    if (empresa && empresa.permite_operacion === false) {
      bannerContrato.hidden = false;
      bannerContrato.textContent = `Operación restringida: el contrato de ${empresa.nombre} está en estado ${empresa.estado_contrato}. Contacta a tu supervisor.`;
    } else if (empresa && empresa.estado_contrato === "POR_VENCER") {
      bannerContrato.hidden = false;
      bannerContrato.classList.add("banner-alerta--ambar");
      bannerContrato.textContent = `Aviso: el contrato de ${empresa.nombre} está por vencer.`;
    } else {
      bannerContrato.hidden = true;
      bannerContrato.classList.remove("banner-alerta--ambar");
    }
  }

  // Selector de turnos activos o instalaciones en modo ronda libre
  const instalaciones = estadoApp.precarga.instalaciones || [];
  const etiquetaSelector = document.querySelector('label[for="selector-turno"]');

  if (selectorTurno) {
    selectorTurno.innerHTML = "";
    if (Array.isArray(turnos) && turnos.length > 0) {
      selectorTurno.dataset.modo = "turno";
      if (etiquetaSelector) {
        etiquetaSelector.textContent = "Seleccionar turno asignado";
      }
      const existeSeleccionado = turnos.some(
        (t) => String(t.id) === String(estadoApp.turnoSeleccionadoId)
      );
      if (!estadoApp.turnoSeleccionadoId || !existeSeleccionado) {
        estadoApp.turnoSeleccionadoId = String(turnos[0].id);
      }
      for (const turnoItem of turnos) {
        const inst = instalaciones.find(
          (i) => String(i.id) === String(turnoItem.instalacion_id)
        );
        const opcion = document.createElement("option");
        opcion.value = String(turnoItem.id);
        opcion.textContent = `${inst ? inst.nombre : "Instalación"} (${formatearHoraCorta(
          turnoItem.inicio_programado
        )} - ${formatearHoraCorta(turnoItem.fin_programado)})`;
        if (String(turnoItem.id) === String(estadoApp.turnoSeleccionadoId)) {
          opcion.selected = true;
        }
        selectorTurno.appendChild(opcion);
      }
    } else if (instalaciones.length > 0) {
      selectorTurno.dataset.modo = "instalacion";
      if (etiquetaSelector) {
        etiquetaSelector.textContent = "Instalación (Ronda libre sin turno programado)";
      }
      estadoApp.turnoSeleccionadoId = null;
      const existeInstalacion = instalaciones.some(
        (i) => String(i.id) === String(estadoApp.instalacionSeleccionadaId)
      );
      if (!estadoApp.instalacionSeleccionadaId || !existeInstalacion) {
        estadoApp.instalacionSeleccionadaId = String(instalaciones[0].id);
      }
      for (const inst of instalaciones) {
        const opcion = document.createElement("option");
        opcion.value = String(inst.id);
        opcion.textContent = `${inst.nombre} — Ronda libre`;
        if (String(inst.id) === String(estadoApp.instalacionSeleccionadaId)) {
          opcion.selected = true;
        }
        selectorTurno.appendChild(opcion);
      }
    } else {
      selectorTurno.dataset.modo = "vacio";
      if (etiquetaSelector) {
        etiquetaSelector.textContent = "Seleccionar turno asignado";
      }
      const opcion = document.createElement("option");
      opcion.value = "";
      opcion.textContent = "Sin turnos ni instalaciones activas";
      selectorTurno.appendChild(opcion);
      estadoApp.turnoSeleccionadoId = null;
      estadoApp.instalacionSeleccionadaId = null;
    }
  }

  const turno = obtenerTurnoActivo();
  const instalacion = obtenerInstalacionActiva();
  if (instalacion) {
    estadoApp.instalacionSeleccionadaId = String(instalacion.id);
  }

  if (tarjetaInstalacion) {
    if (instalacion && turno) {
      tarjetaInstalacion.innerHTML = `
        <div class="fila-espaciada">
          <strong>${escaparHtml(instalacion.nombre)}</strong>
          <span class="etiqueta etiqueta--neutro">Intervalo ${escaparHtml(turno.intervalo_ronda_minutos)} min</span>
        </div>
        <p class="texto-secundario">${escaparHtml(instalacion.direccion || "Sin dirección registrada")}</p>
        <p class="texto-micro">Última precarga: ${escaparHtml(formatearHoraCorta(estadoApp.actualizadoEn))}</p>
      `;
    } else if (instalacion) {
      tarjetaInstalacion.innerHTML = `
        <div class="fila-espaciada">
          <strong>${escaparHtml(instalacion.nombre)}</strong>
          <span class="etiqueta etiqueta--ambar">Ronda libre (sin turno programado)</span>
        </div>
        <p class="texto-secundario">${escaparHtml(instalacion.direccion || "Sin dirección registrada")}</p>
        <p class="texto-micro">Última precarga: ${escaparHtml(formatearHoraCorta(estadoApp.actualizadoEn))}</p>
      `;
    } else {
      tarjetaInstalacion.innerHTML =
        '<p class="texto-secundario">No hay turno ni instalación activa asignada para hoy.</p>';
    }
  }

  if (!listaPuntos) {
    return;
  }

  if (!instalacion || !Array.isArray(instalacion.puntos_control) || instalacion.puntos_control.length === 0) {
    listaPuntos.innerHTML =
      '<p class="estado-vacio">No hay puntos de control configurados para esta instalación.</p>';
    return;
  }

  const historial = estadoApp.empresaId
    ? await listarHistorialLocal(estadoApp.empresaId, turno?.id || null)
    : [];

  const estadoPorPunto = new Map();
  for (const registro of historial) {
    if (registro.tipo === "MARCAJE" && registro.punto_control_id) {
      if (!estadoPorPunto.has(String(registro.punto_control_id))) {
        estadoPorPunto.set(String(registro.punto_control_id), registro);
      }
    }
  }

  const puntosOrdenados = [...instalacion.puntos_control].sort(
    (a, b) => (a.orden_secuencial || 0) - (b.orden_secuencial || 0)
  );

  const marcajesDeRondaActiva = new Map();
  if (estadoApp.rondaActiva && String(estadoApp.rondaActiva.instalacion_id) === String(instalacion.id)) {
    for (const mr of estadoApp.rondaActiva.marcajes_ronda || []) {
      marcajesDeRondaActiva.set(String(mr.punto_control_id), mr);
    }
  }

  listaPuntos.innerHTML = puntosOrdenados
    .map((punto) => {
      const enRondaActual = marcajesDeRondaActiva.get(String(punto.id));
      const ultimo = estadoPorPunto.get(String(punto.id));
      let insigniaEstado = '<span class="etiqueta etiqueta--neutro">Sin marcar</span>';
      let etiquetaTramo = "";
      if (enRondaActual) {
        insigniaEstado = `<span class="etiqueta etiqueta--exito">Marcado ${escaparHtml(formatearHoraCorta(enRondaActual.registrado_en_dispositivo))}</span>`;
        if (enRondaActual.segundos_desde_anterior !== null && enRondaActual.segundos_desde_anterior !== undefined) {
          etiquetaTramo = `<span class="etiqueta etiqueta--neutro">Tramo ${escaparHtml(formatearTramoCorto(enRondaActual.segundos_desde_anterior))}</span>`;
        }
      } else if (ultimo) {
        if (ultimo.estado_sincronizacion === "SINCRONIZADO") {
          insigniaEstado = `<span class="etiqueta etiqueta--exito">Último ${escaparHtml(formatearHoraCorta(ultimo.registrado_en_dispositivo))}</span>`;
        } else if (ultimo.estado_sincronizacion === "RECHAZADO") {
          insigniaEstado = '<span class="etiqueta etiqueta--error">Rechazado</span>';
        } else {
          insigniaEstado = `<span class="etiqueta etiqueta--ambar">Pendiente ${escaparHtml(formatearHoraCorta(ultimo.registrado_en_dispositivo))}</span>`;
        }
      }

      const etiquetaFoto = punto.requiere_foto
        ? '<span class="etiqueta etiqueta--ambar">Foto obligatoria</span>'
        : "";

      return `
        <article class="tarjeta-punto">
          <div class="tarjeta-punto__orden">${escaparHtml(punto.orden_secuencial)}</div>
          <div class="tarjeta-punto__cuerpo">
            <div class="fila-espaciada">
              <h3 class="tarjeta-punto__titulo">${escaparHtml(punto.nombre)}</h3>
              ${insigniaEstado}
            </div>
            <p class="texto-secundario">${escaparHtml(punto.ubicacion_detalle || punto.codigo_interno)}</p>
            <div class="fila-etiquetas">
              <span class="texto-micro">Código: ${escaparHtml(punto.codigo_interno)}</span>
              ${etiquetaTramo}
              ${etiquetaFoto}
            </div>
          </div>
        </article>
      `;
    })
    .join("");
}

/**
 * Renderiza la cola de sincronización pendiente, ítems rechazados e historial reciente.
 */
async function renderizarVistaCola() {
  const contenedorCola = el("lista-cola-pendientes");
  const contenedorHistorial = el("lista-historial-reciente");
  if (!estadoApp.empresaId || !contenedorCola || !contenedorHistorial) {
    return;
  }

  const cola = await listarPendientes(estadoApp.empresaId);
  const pendientes = [...cola.marcajes, ...cola.novedades];

  if (pendientes.length === 0 && cola.rechazados.length === 0) {
    contenedorCola.innerHTML =
      '<p class="estado-vacio">No hay registros pendientes. Todo está al día con el servidor.</p>';
  } else {
    const htmlPendientes = pendientes
      .map(
        (item) => `
        <article class="item-cola item-cola--pendiente">
          <div class="fila-espaciada">
            <strong>${escaparHtml(item.tipo === "MARCAJE" ? "Marcaje QR" : "Novedad")}: ${escaparHtml(item.etiqueta)}</strong>
            <span class="etiqueta etiqueta--ambar">Pendiente</span>
          </div>
          <p class="texto-micro">Capturado: ${escaparHtml(formatearHoraCorta(item.registrado_en_dispositivo))} · UUID ${escaparHtml(item.uuid_cliente.slice(0, 8))}</p>
        </article>
      `
      )
      .join("");

    const htmlRechazados = cola.rechazados
      .map(
        (item) => `
        <article class="item-cola item-cola--rechazado">
          <div class="fila-espaciada">
            <strong>${escaparHtml(item.etiqueta)}</strong>
            <span class="etiqueta etiqueta--error">Rechazado</span>
          </div>
          <p class="texto-error">${escaparHtml(item.motivo_rechazo || "Error de validación.")}</p>
          <button type="button" class="btn btn--secundario btn--chico" data-descartar-uuid="${escaparHtml(item.uuid_cliente)}">
            Descartar aviso
          </button>
        </article>
      `
      )
      .join("");

    contenedorCola.innerHTML = htmlRechazados + htmlPendientes;

    contenedorCola.querySelectorAll("[data-descartar-uuid]").forEach((boton) => {
      boton.addEventListener("click", async () => {
        const uuid = boton.getAttribute("data-descartar-uuid");
        if (uuid && estadoApp.empresaId) {
          await descartarRechazado(estadoApp.empresaId, uuid);
          await actualizarIndicadorRedYPendientes();
          await renderizarVistaCola();
        }
      });
    });
  }

  const historial = await listarHistorialLocal(estadoApp.empresaId);
  const recientes = historial.slice(0, 15);
  if (recientes.length === 0) {
    contenedorHistorial.innerHTML =
      '<p class="estado-vacio">Aún no registras rondas ni novedades en este dispositivo.</p>';
  } else {
    contenedorHistorial.innerHTML = recientes
      .map((item) => {
        const claseEstado =
          item.estado_sincronizacion === "SINCRONIZADO"
            ? "etiqueta--exito"
            : item.estado_sincronizacion === "RECHAZADO"
              ? "etiqueta--error"
              : "etiqueta--ambar";
        return `
          <article class="item-cola">
            <div class="fila-espaciada">
              <strong>${escaparHtml(item.etiqueta)}</strong>
              <span class="etiqueta ${claseEstado}">${escaparHtml(item.estado_sincronizacion)}</span>
            </div>
            <p class="texto-micro">
              ${escaparHtml(item.tipo)} · ${escaparHtml(formatearHoraCorta(item.registrado_en_dispositivo))}
              ${item.tiene_foto ? " · Con foto" : ""}
              ${item.capturado_sin_conexion ? " · Offline" : ""}
            </p>
          </article>
        `;
      })
      .join("");
  }
}

/**
 * Cambia la pestaña activa de la navegación inferior.
 * @param {"ronda" | "escanear" | "novedad" | "cola"} nombreVista
 */
async function cambiarVista(nombreVista) {
  estadoApp.vistaActiva = nombreVista;

  if (nombreVista !== "escanear" && lectorQr?.estaActivo()) {
    await lectorQr.detener();
    actualizarBotonCamara();
  }

  document.querySelectorAll("[data-panel]").forEach((seccion) => {
    const coincide = seccion.getAttribute("data-panel") === nombreVista;
    seccion.hidden = !coincide;
  });

  document.querySelectorAll("[data-tab]").forEach((boton) => {
    const activo = boton.getAttribute("data-tab") === nombreVista;
    boton.classList.toggle("tab-inferior__btn--activo", activo);
    boton.setAttribute("aria-selected", String(activo));
  });

  if (nombreVista === "ronda") {
    await renderizarVistaRonda();
  } else if (nombreVista === "cola") {
    await renderizarVistaCola();
  }
}

/**
 * Actualiza el texto del botón de activar/detener cámara QR.
 */
function actualizarBotonCamara() {
  const boton = el("btn-toggle-camara");
  if (!boton) {
    return;
  }
  const activo = Boolean(lectorQr?.estaActivo());
  boton.textContent = activo ? "Detener cámara QR" : "Iniciar cámara QR";
  boton.classList.toggle("btn--peligro", activo);
  boton.classList.toggle("btn--primario", !activo);
}

/**
 * Procesa un código QR leído por la cámara o ingresado manualmente:
 * valida SHA-256 offline contra `hash_qr_esperado` y captura GPS.
 * @param {string} textoQr
 */
async function procesarQrLeido(textoQr) {
  const resultadoBox = el("resultado-validacion-qr");
  const formMarcaje = el("form-confirmar-marcaje");
  const gpsInfo = el("estado-gps-marcaje");
  const etiquetaFotoReq = el("aviso-foto-requerida");

  const instalaciones = estadoApp.precarga?.instalaciones || [];
  const turnoActivo = obtenerTurnoActivo();
  const instalacionActiva = obtenerInstalacionActiva();

  // En turno programado se valida contra la instalación del turno; en ronda libre
  // se acepta cualquier punto QR válido de cualquier instalación activa de la empresa.
  const validacion = await validarQrOffline(
    textoQr,
    instalaciones,
    turnoActivo ? instalacionActiva?.id || null : null
  );

  if (!validacion.valido) {
    estadoApp.qrValidado = null;
    if (formMarcaje) {
      formMarcaje.hidden = true;
    }
    if (resultadoBox) {
      resultadoBox.hidden = false;
      resultadoBox.className = "caja-validacion caja-validacion--error";
      resultadoBox.textContent = validacion.motivo;
    }
    mostrarNotificacion(validacion.motivo, "error");
    return;
  }

  // En modo ronda libre, si el QR pertenece a otra instalación precargada, seleccionarla automáticamente
  if (
    !turnoActivo &&
    validacion.instalacion &&
    String(validacion.instalacion.id) !== String(estadoApp.instalacionSeleccionadaId)
  ) {
    estadoApp.instalacionSeleccionadaId = String(validacion.instalacion.id);
    const selectorTurno = el("selector-turno");
    if (selectorTurno && selectorTurno.dataset.modo === "instalacion") {
      selectorTurno.value = String(validacion.instalacion.id);
    }
  }

  // Detener cámara al validar un punto correcto para ahorrar batería
  if (lectorQr?.estaActivo()) {
    await lectorQr.detener();
    actualizarBotonCamara();
  }

  estadoApp.qrValidado = {
    qr_escaneado: textoQr.trim(),
    punto: validacion.punto,
    instalacion: validacion.instalacion,
  };
  estadoApp.fotoMarcaje = null;

  const previewMarcaje = el("preview-foto-marcaje");
  if (previewMarcaje) {
    previewMarcaje.hidden = true;
    previewMarcaje.src = "";
  }
  const inputFotoMarcaje = el("input-foto-marcaje");
  if (inputFotoMarcaje) {
    inputFotoMarcaje.value = "";
  }

  if (resultadoBox) {
    resultadoBox.hidden = false;
    resultadoBox.className = "caja-validacion caja-validacion--exito";
    resultadoBox.innerHTML = `
      <strong>Punto verificado: ${escaparHtml(validacion.punto.nombre)}</strong>
      <div class="texto-micro">${escaparHtml(validacion.instalacion.nombre)} · Código ${escaparHtml(validacion.punto.codigo_interno)}</div>
    `;
  }

  if (etiquetaFotoReq) {
    etiquetaFotoReq.hidden = !validacion.punto.requiere_foto;
  }

  if (formMarcaje) {
    formMarcaje.hidden = false;
  }

  if (gpsInfo) {
    gpsInfo.textContent = "Obteniendo ubicación GPS...";
  }
  const posicion = await obtenerPosicionGps();
  estadoApp.gpsActual = posicion;
  if (gpsInfo) {
    gpsInfo.textContent =
      posicion.latitud !== null
        ? `GPS capturado (${posicion.latitud}, ${posicion.longitud} · ±${posicion.precision_gps_metros ?? "?"}m)`
        : `GPS no disponible: ${posicion.error || "continuar sin coordenadas"}`;
  }
}

/**
 * Guarda el marcaje validado en IndexedDB primero (Offline-First) y sincroniza si hay red.
 * @param {SubmitEvent} evento
 */
async function manejarGuardarMarcaje(evento) {
  evento.preventDefault();

  if (!estadoApp.empresaId || !estadoApp.qrValidado) {
    mostrarNotificacion("Primero escanea un código QR válido.", "alerta");
    return;
  }

  const empresa = estadoApp.precarga?.empresa;
  if (empresa && empresa.permite_operacion === false) {
    mostrarNotificacion(
      `Operación bloqueada: contrato ${empresa.estado_contrato}.`,
      "error"
    );
    return;
  }

  const turno = obtenerTurnoActivo();
  const { punto, instalacion, qr_escaneado: qrEscaneado } = estadoApp.qrValidado;

  if (!instalacion) {
    mostrarNotificacion("No hay una instalación válida asociada al QR escaneado.", "error");
    return;
  }

  if (!turno) {
    estadoApp.instalacionSeleccionadaId = String(instalacion.id);
  }

  if (punto.requiere_foto && !estadoApp.fotoMarcaje) {
    mostrarNotificacion(
      "Este punto de control exige fotografía de evidencia obligatoria.",
      "alerta"
    );
    return;
  }

  const observacion = el("input-observacion-marcaje")?.value?.trim() || "";
  const gps = estadoApp.gpsActual || {
    latitud: null,
    longitud: null,
    precision_gps_metros: null,
  };

  // Si no hay ronda iniciada para esta instalación, iniciar una automáticamente
  if (
    !estadoApp.rondaActiva ||
    String(estadoApp.rondaActiva.instalacion_id) !== String(instalacion.id)
  ) {
    await manejarIniciarRonda(instalacion);
  }

  const ahoraIso = new Date().toISOString();
  let segundosDesdeAnterior = null;
  if (estadoApp.rondaActiva) {
    const refIso =
      estadoApp.rondaActiva.ultimo_marcaje_en || estadoApp.rondaActiva.iniciada_en_dispositivo;
    segundosDesdeAnterior = Math.max(
      0,
      Math.round((new Date(ahoraIso).getTime() - new Date(refIso).getTime()) / 1000)
    );
  }

  const turnoIdMarcaje = turno ? turno.id : null;
  const uuidCliente = generarUuidV4();
  await encolarMarcaje(
    estadoApp.empresaId,
    {
      uuid_cliente: uuidCliente,
      ejecucion_ronda_uuid_cliente: estadoApp.rondaActiva?.uuid_cliente || null,
      turno_id: turnoIdMarcaje,
      instalacion_id: instalacion.id,
      punto_control_id: punto.id,
      qr_escaneado: qrEscaneado,
      latitud: gps.latitud,
      longitud: gps.longitud,
      precision_gps_metros: gps.precision_gps_metros,
      segundos_desde_anterior: segundosDesdeAnterior,
      capturado_sin_conexion: !navigator.onLine,
      observacion,
      evidencia_base64: estadoApp.fotoMarcaje?.evidencia_base64 || null,
      evidencia_mime: estadoApp.fotoMarcaje?.evidencia_mime || null,
      registrado_en_dispositivo: ahoraIso,
    },
    { punto_nombre: punto.nombre }
  );

  if (estadoApp.rondaActiva) {
    estadoApp.rondaActiva.ultimo_marcaje_en = ahoraIso;
    estadoApp.rondaActiva.marcajes_ronda = [
      ...(estadoApp.rondaActiva.marcajes_ronda || []),
      {
        punto_control_id: String(punto.id),
        registrado_en_dispositivo: ahoraIso,
        segundos_desde_anterior: segundosDesdeAnterior,
      },
    ];
    await guardarRondaActiva(estadoApp.empresaId, estadoApp.rondaActiva);
    actualizarCronometroUi();
  }

  estadoApp.ultimoMarcajeUuid = uuidCliente;
  estadoApp.ultimoMarcajeInstalacionId = String(instalacion.id);
  estadoApp.ultimoMarcajeTurnoId = turnoIdMarcaje ? String(turnoIdMarcaje) : null;
  estadoApp.qrValidado = null;
  estadoApp.fotoMarcaje = null;

  const formMarcaje = el("form-confirmar-marcaje");
  if (formMarcaje) {
    formMarcaje.reset();
    formMarcaje.hidden = true;
  }
  const resultadoBox = el("resultado-validacion-qr");
  if (resultadoBox) {
    resultadoBox.hidden = true;
  }

  mostrarNotificacion(
    navigator.onLine
      ? `Marcaje "${punto.nombre}" guardado. Sincronizando...`
      : `Marcaje "${punto.nombre}" guardado offline en el dispositivo.`,
    navigator.onLine ? "exito" : "alerta"
  );

  await actualizarIndicadorRedYPendientes();
  await renderizarVistaRonda();

  if (navigator.onLine) {
    await ejecutarSincronizacionManual(true);
  }
}

/**
 * Guarda una novedad de ronda en IndexedDB y dispara sincronización si hay red.
 * @param {SubmitEvent} evento
 */
async function manejarGuardarNovedad(evento) {
  evento.preventDefault();

  if (!estadoApp.empresaId) {
    mostrarNotificacion("No hay sesión ni empresa activa.", "error");
    return;
  }

  const empresa = estadoApp.precarga?.empresa;
  if (empresa && empresa.permite_operacion === false) {
    mostrarNotificacion(
      `Operación bloqueada: contrato ${empresa.estado_contrato}.`,
      "error"
    );
    return;
  }

  const turno = obtenerTurnoActivo();
  const instalacion = obtenerInstalacionActiva();
  if (!instalacion) {
    mostrarNotificacion("Debes tener una instalación activa para reportar novedades.", "alerta");
    return;
  }

  const titulo = el("input-novedad-titulo")?.value?.trim() || "";
  const descripcion = el("input-novedad-descripcion")?.value?.trim() || "";
  const categoria = el("select-novedad-categoria")?.value || "INCIDENCIA_OPERATIVA";
  const severidad = el("select-novedad-severidad")?.value || "MEDIA";

  if (!titulo || !descripcion) {
    mostrarNotificacion("Ingresa título y descripción de la novedad.", "alerta");
    return;
  }

  const gps = await obtenerPosicionGps({ tiempoLimiteMs: 4000 });
  const turnoIdNovedad = turno ? turno.id : null;
  const registroRondaRelacionado =
    estadoApp.ultimoMarcajeUuid &&
    estadoApp.ultimoMarcajeInstalacionId === String(instalacion.id) &&
    estadoApp.ultimoMarcajeTurnoId === (turnoIdNovedad ? String(turnoIdNovedad) : null)
      ? estadoApp.ultimoMarcajeUuid
      : null;

  await encolarNovedad(estadoApp.empresaId, {
    uuid_cliente: generarUuidV4(),
    ejecucion_ronda_uuid_cliente: estadoApp.rondaActiva?.uuid_cliente || null,
    turno_id: turnoIdNovedad,
    instalacion_id: instalacion.id,
    registro_ronda_uuid_cliente: registroRondaRelacionado,
    categoria,
    severidad,
    titulo,
    descripcion,
    latitud: gps.latitud,
    longitud: gps.longitud,
    evidencia_base64: estadoApp.fotoNovedad?.evidencia_base64 || null,
    evidencia_mime: estadoApp.fotoNovedad?.evidencia_mime || null,
    registrado_en_dispositivo: new Date().toISOString(),
  });

  estadoApp.fotoNovedad = null;
  const form = el("form-novedad");
  if (form) {
    form.reset();
  }
  const preview = el("preview-foto-novedad");
  if (preview) {
    preview.hidden = true;
    preview.src = "";
  }
  const metaFoto = el("meta-foto-novedad");
  if (metaFoto) {
    metaFoto.textContent = "";
  }

  const tipoAviso = severidad === "CRITICA" || severidad === "ALTA" ? "error" : "exito";
  mostrarNotificacion(
    navigator.onLine
      ? "Novedad guardada. Enviando al servidor..."
      : "Novedad guardada offline. Se enviará al recuperar señal.",
    navigator.onLine ? tipoAviso : "alerta"
  );

  await actualizarIndicadorRedYPendientes();

  if (navigator.onLine) {
    await ejecutarSincronizacionManual(true);
  }
}

/**
 * Ejecuta sincronización en lote contra `POST /api/v1/movil/sincronizar/`.
 * @param {boolean} [silenciosoSiAlDia]
 */
async function ejecutarSincronizacionManual(silenciosoSiAlDia = false) {
  if (!estadoApp.empresaId || estadoApp.sincronizando) {
    return;
  }
  estadoApp.sincronizando = true;
  await actualizarIndicadorRedYPendientes();

  try {
    const resultado = await sincronizarPendientes(estadoApp.empresaId);
    if (resultado.estado === "SINCRONIZADO") {
      mostrarNotificacion(
        resultado.mensaje,
        resultado.rechazados > 0 ? "alerta" : "exito"
      );
    } else if (resultado.estado === "SIN_CONEXION") {
      mostrarNotificacion(resultado.mensaje, "alerta");
    } else if (resultado.estado === "ERROR") {
      mostrarNotificacion(resultado.mensaje, "error");
    } else if (resultado.estado === "AL_DIA" && !silenciosoSiAlDia) {
      mostrarNotificacion(resultado.mensaje, "info");
    }
  } finally {
    estadoApp.sincronizando = false;
    await actualizarIndicadorRedYPendientes();
    if (estadoApp.vistaActiva === "ronda") {
      await renderizarVistaRonda();
    } else if (estadoApp.vistaActiva === "cola") {
      await renderizarVistaCola();
    }
  }
}

/**
 * Carga o refresca la precarga desde servidor o IndexedDB.
 * @param {boolean} [anunciar]
 */
async function cargarPrecargaInicial(anunciar = false) {
  const empresaDesdeDom = document.body?.dataset?.empresaId?.trim() || null;
  const empresaCandidata =
    estadoApp.empresaId || empresaDesdeDom || obtenerUltimaEmpresaActiva();

  try {
    const resultado = await precargarDatosMovil(empresaCandidata);
    estadoApp.empresaId = resultado.empresaId;
    estadoApp.precarga = resultado.datos;
    estadoApp.actualizadoEn = resultado.actualizado_en;
    estadoApp.rondaActiva = await obtenerRondaActiva(estadoApp.empresaId);
    if (estadoApp.rondaActiva?.instalacion_id) {
      estadoApp.instalacionSeleccionadaId = String(estadoApp.rondaActiva.instalacion_id);
    }

    actualizarCronometroUi();
    await renderizarVistaRonda();
    await actualizarIndicadorRedYPendientes();

    if (anunciar) {
      mostrarNotificacion(
        resultado.origen === "SERVIDOR"
          ? "Precarga actualizada desde el servidor."
          : "Operando con precarga local sin conexión.",
        resultado.origen === "SERVIDOR" ? "exito" : "alerta"
      );
    }
  } catch (error) {
    mostrarNotificacion(error.message || "No se pudo cargar el turno.", "error");
    await actualizarIndicadorRedYPendientes();
  }
}

/**
 * Cierra sesión limpiando IndexedDB y datos sensibles del dispositivo compartido.
 */
async function manejarCierreSesion() {
  const pendientes = estadoApp.empresaId
    ? await contarPendientes(estadoApp.empresaId)
    : 0;

  if (pendientes > 0) {
    const confirmar = window.confirm(
      `Tienes ${pendientes} registro(s) sin sincronizar. Si cierras sesión se borrarán los datos locales del dispositivo. ¿Deseas continuar?`
    );
    if (!confirmar) {
      return;
    }
  }

  if (lectorQr?.estaActivo()) {
    await lectorQr.detener();
  }

  await limpiarDatosLocales(estadoApp.empresaId);

  if ("serviceWorker" in navigator && navigator.serviceWorker.controller) {
    navigator.serviceWorker.controller.postMessage({ tipo: "LIMPIAR_CACHE" });
  }
  if ("caches" in window) {
    try {
      const nombresCache = await caches.keys();
      await Promise.all(nombresCache.map((nombre) => caches.delete(nombre)));
    } catch (_errCache) {
      // Ignorar si Cache Storage no está disponible
    }
  }

  const urlSalida = document.body?.dataset?.logoutUrl || "/cuentas/salir/";
  const csrfCookie = document.cookie
    .split(";")
    .map((par) => par.trim())
    .find((par) => par.startsWith("csrftoken="));
  const csrfToken = csrfCookie ? decodeURIComponent(csrfCookie.split("=").slice(1).join("=")) : "";

  try {
    const cuerpo = new URLSearchParams({ origen: "pwa" });
    await fetch(urlSalida, {
      method: "POST",
      headers: {
        "Content-Type": "application/x-www-form-urlencoded",
        ...(csrfToken ? { "X-CSRFToken": csrfToken } : {}),
      },
      body: cuerpo.toString(),
      credentials: "same-origin",
    });
  } catch (_errLogout) {
    // Si no hay conexión, continuar hacia la pantalla de acceso móvil
  }
  window.location.href = "/pwa/ingresar/";
}

/**
 * Conecta todos los eventos de la interfaz móvil.
 */
function vincularEventosInterfaz() {
  // Tabs de navegación inferior
  document.querySelectorAll("[data-tab]").forEach((boton) => {
    boton.addEventListener("click", () => {
      const destino = boton.getAttribute("data-tab");
      if (destino) {
        cambiarVista(destino);
      }
    });
  });

  // Botones de ciclo de ronda (Iniciar / Escanear / Finalizar)
  el("btn-iniciar-ronda")?.addEventListener("click", () => {
    manejarIniciarRonda();
  });

  el("btn-finalizar-ronda")?.addEventListener("click", () => {
    manejarFinalizarRonda();
  });

  el("btn-finalizar-ronda-top")?.addEventListener("click", () => {
    manejarFinalizarRonda();
  });

  el("btn-ir-escanear")?.addEventListener("click", () => {
    cambiarVista("escanear");
  });

  // Selector de turno activo o instalación en modo ronda libre
  el("selector-turno")?.addEventListener("change", (ev) => {
    const modo = ev.target.dataset?.modo;
    if (modo === "instalacion") {
      estadoApp.instalacionSeleccionadaId = ev.target.value || null;
      estadoApp.turnoSeleccionadoId = null;
    } else {
      estadoApp.turnoSeleccionadoId = ev.target.value || null;
    }
    renderizarVistaRonda();
  });

  // Botones barra superior
  el("btn-sincronizar-manual")?.addEventListener("click", () => {
    ejecutarSincronizacionManual(false);
  });

  el("btn-actualizar-precarga")?.addEventListener("click", () => {
    cargarPrecargaInicial(true);
  });

  el("btn-cerrar-sesion")?.addEventListener("click", () => {
    manejarCierreSesion();
  });

  // Cámara QR
  lectorQr = new ControladorLectorQr("visor-lector-qr");
  el("btn-toggle-camara")?.addEventListener("click", async () => {
    if (lectorQr.estaActivo()) {
      await lectorQr.detener();
      actualizarBotonCamara();
      return;
    }
    await lectorQr.iniciar(
      (textoQr) => procesarQrLeido(textoQr),
      (mensajeError) => mostrarNotificacion(mensajeError, "error")
    );
    actualizarBotonCamara();
  });

  // Ingreso de contingencia QR (si la cámara falla o para pruebas en terreno)
  el("form-qr-manual")?.addEventListener("submit", (ev) => {
    ev.preventDefault();
    const input = el("input-qr-manual");
    if (input?.value) {
      procesarQrLeido(input.value);
    }
  });

  // Foto de evidencia en marcaje (compresión <canvas> 800px JPEG 0.7)
  el("input-foto-marcaje")?.addEventListener("change", async (ev) => {
    const archivo = ev.target.files?.[0];
    if (!archivo) {
      return;
    }
    try {
      const foto = await comprimirFotoEvidencia(archivo);
      estadoApp.fotoMarcaje = foto;
      const preview = el("preview-foto-marcaje");
      if (preview) {
        preview.src = foto.vista_previa_data_url;
        preview.hidden = false;
      }
      const meta = el("meta-foto-marcaje");
      if (meta) {
        meta.textContent = `Foto comprimida: ${foto.ancho}×${foto.alto}px · ${foto.tamano_kb} KB (JPEG)`;
      }
    } catch (error) {
      mostrarNotificacion(error.message || "Error al procesar la foto.", "error");
    }
  });

  el("form-confirmar-marcaje")?.addEventListener("submit", manejarGuardarMarcaje);

  // Foto de evidencia en novedad (compresión <canvas> 800px JPEG 0.7)
  el("input-foto-novedad")?.addEventListener("change", async (ev) => {
    const archivo = ev.target.files?.[0];
    if (!archivo) {
      return;
    }
    try {
      const foto = await comprimirFotoEvidencia(archivo);
      estadoApp.fotoNovedad = foto;
      const preview = el("preview-foto-novedad");
      if (preview) {
        preview.src = foto.vista_previa_data_url;
        preview.hidden = false;
      }
      const meta = el("meta-foto-novedad");
      if (meta) {
        meta.textContent = `Foto comprimida: ${foto.ancho}×${foto.alto}px · ${foto.tamano_kb} KB (JPEG)`;
      }
    } catch (error) {
      mostrarNotificacion(error.message || "Error al procesar la fotografía.", "error");
    }
  });

  el("form-novedad")?.addEventListener("submit", manejarGuardarNovedad);
}

/**
 * Punto de entrada de la PWA CentriQ Guardia.
 */
async function iniciarAplicacion() {
  await registrarServiceWorker();
  vincularEventosInterfaz();
  await actualizarIndicadorRedYPendientes();

  iniciarObservadorRed({
    obtenerEmpresaId: () => estadoApp.empresaId,
    alCambiarRed: async (enLinea) => {
      await actualizarIndicadorRedYPendientes();
      mostrarNotificacion(
        enLinea
          ? "Conexión recuperada. Verificando registros pendientes..."
          : "Sin conexión. Modo Offline-First activo.",
        enLinea ? "exito" : "alerta"
      );
    },
    alTerminarSincronizacion: async (resultado) => {
      await actualizarIndicadorRedYPendientes();
      if (resultado.estado === "SINCRONIZADO") {
        mostrarNotificacion(
          resultado.mensaje,
          resultado.rechazados > 0 ? "alerta" : "exito"
        );
        if (estadoApp.vistaActiva === "ronda") {
          await renderizarVistaRonda();
        } else if (estadoApp.vistaActiva === "cola") {
          await renderizarVistaCola();
        }
      }
    },
  });

  await cargarPrecargaInicial(false);

  // Si inició en línea y había pendientes de una ronda anterior, sincronizar de inmediato
  if (navigator.onLine && estadoApp.empresaId) {
    const pendientes = await contarPendientes(estadoApp.empresaId);
    if (pendientes > 0) {
      await ejecutarSincronizacionManual(true);
    }
  }
}

document.addEventListener("DOMContentLoaded", iniciarAplicacion);

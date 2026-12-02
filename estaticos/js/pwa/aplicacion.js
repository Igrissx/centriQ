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
  actualizarMarcajeLocal,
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
  obtenerItemCola,
  obtenerRondaActiva,
  obtenerUltimaEmpresaActiva,
} from "./base_datos_local.js?v=9";
import { comprimirFotoEvidencia } from "./camara_evidencia.js?v=9";
import {
  ControladorLectorQr,
  obtenerPosicionGps,
  validarQrOffline,
} from "./lector_qr.js?v=9";
import {
  iniciarObservadorRed,
  precargarDatosMovil,
  sincronizarPendientes,
} from "./sincronizador.js?v=9";

/** Estado central de la pantalla del guardia */
const estadoApp = {
  empresaId: null,
  precarga: null,
  actualizadoEn: null,
  turnoSeleccionadoId: null,
  instalacionSeleccionadaId: null,
  vistaActiva: "ronda",
  marcajeEnEdicion: null,
  gpsActual: null,
  fotoMarcaje: null,
  fotoNovedad: null,
  ultimoMarcajeUuid: null,
  ultimoMarcajeInstalacionId: null,
  ultimoMarcajeTurnoId: null,
  rondaActiva: null,
  sincronizando: false,
  usuarioDesmarcoNovedadPunto: false,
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

function contarPuntosDistintosRonda(ronda) {
  if (!ronda || !Array.isArray(ronda.marcajes_ronda)) {
    return 0;
  }
  return new Set(ronda.marcajes_ronda.map((m) => String(m.punto_control_id))).size;
}

function rondaEstaCompleta(ronda) {
  if (!ronda) {
    return false;
  }
  const esperados = Number(ronda.puntos_esperados || 0);
  return esperados > 0 && contarPuntosDistintosRonda(ronda) >= esperados;
}

function actualizarCabeceraEscaner() {
  const subtitulo = el("subtitulo-escaner-ronda");
  const titulo = el("titulo-escaner-ronda");
  const badge = el("badge-progreso-escaner");
  const ronda = estadoApp.rondaActiva;

  if (!ronda) {
    if (subtitulo) subtitulo.textContent = "Escáner paso a paso";
    if (titulo) titulo.textContent = "Escáner QR Offline";
    if (badge) badge.hidden = true;
    return;
  }

  const marcados = contarPuntosDistintosRonda(ronda);
  const esperados = Number(ronda.puntos_esperados || 0);
  if (subtitulo) subtitulo.textContent = "Ronda en curso";
  if (titulo) titulo.textContent = ronda.instalacion_nombre || "Escáner QR Offline";
  if (badge) {
    badge.hidden = false;
    badge.textContent = `${marcados} / ${esperados} pts`;
    badge.className =
      esperados > 0 && marcados >= esperados
        ? "etiqueta etiqueta--exito"
        : "etiqueta etiqueta--ambar";
  }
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
  const btnIrEscanear = el("btn-ir-escanear");

  const ronda = estadoApp.rondaActiva;
  if (!ronda) {
    if (banner) banner.hidden = true;
    if (vistaInicio) vistaInicio.hidden = false;
    if (vistaEnCurso) vistaEnCurso.hidden = true;
    if (intervaloCronometro) {
      clearInterval(intervaloCronometro);
      intervaloCronometro = null;
    }
    actualizarCabeceraEscaner();
    return;
  }

  const ahoraMs = Date.now();
  const inicioMs = new Date(ronda.iniciada_en_dispositivo).getTime();
  const ultimoMs = new Date(ronda.ultimo_marcaje_en || ronda.iniciada_en_dispositivo).getTime();
  const segTotal = Math.max(0, Math.floor((ahoraMs - inicioMs) / 1000));
  const segTramo = Math.max(0, Math.floor((ahoraMs - ultimoMs) / 1000));

  const marcados = contarPuntosDistintosRonda(ronda);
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
  if (btnIrEscanear) {
    if (estadoApp.marcajeEnEdicion) {
      btnIrEscanear.textContent = "Continuar punto escaneado";
    } else if (rondaEstaCompleta(ronda)) {
      btnIrEscanear.textContent = "Ronda completa — Ir a terminar";
    } else {
      btnIrEscanear.textContent = "Escanear siguiente Punto QR";
    }
  }
  actualizarCabeceraEscaner();

  if (!intervaloCronometro) {
    intervaloCronometro = setInterval(actualizarCronometroUi, 1000);
  }
}

async function manejarIniciarRonda(instalacionForzada = null, opciones = {}) {
  const { abrirCamara = true } = opciones;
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
      fecha_hora_inicio: ahoraIso,
      ultimo_marcaje_en: ahoraIso,
      puntos_esperados: puntosEsperados,
      marcajes_ronda: [],
      punto_en_edicion: null,
    };

    estadoApp.rondaActiva = nuevaRonda;
    estadoApp.marcajeEnEdicion = null;
    estadoApp.fotoMarcaje = null;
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
    mostrarNotificacion(
      `Ronda iniciada en ${instalacion.nombre}. Escanea el primer punto QR.`,
      "exito"
    );

    if (abrirCamara) {
      await cambiarVista("escanear", { autoActivarCamara: true });
    }
    return nuevaRonda;
  } catch (err) {
    mostrarNotificacion(err?.message || "No se pudo iniciar la ronda.", "error");
    return null;
  }
}

/**
 * Cierra la ejecución de ronda activa, guarda el cierre en IndexedDB, resetea el estado
 * para permitir múltiples rondas consecutivas el mismo día y sincroniza si hay red.
 * @param {{pedirConfirmacion?: boolean}} [opciones]
 */
async function cerrarRondaActiva(opciones = {}) {
  const { pedirConfirmacion = true } = opciones;
  const ronda = estadoApp.rondaActiva;
  if (!estadoApp.empresaId || !ronda) {
    return;
  }

  const marcados = contarPuntosDistintosRonda(ronda);
  const esperados = Number(ronda.puntos_esperados || 0);
  const faltantes = Math.max(0, esperados - marcados);

  if (pedirConfirmacion) {
    const mensajeConfirmacion =
      faltantes > 0
        ? `Aún faltan ${faltantes} punto(s) por marcar (${marcados}/${esperados}). ¿Deseas finalizar la ronda como incompleta?`
        : `Completaste los ${marcados} puntos de la ronda. ¿Confirmas terminar la ronda?`;
    if (!window.confirm(mensajeConfirmacion)) {
      return;
    }
  }

  // Si quedó un marcaje abierto en edición, consolidarlo antes de cerrar
  if (estadoApp.marcajeEnEdicion) {
    const consolidado = await consolidarPuntoEnEdicion({ permitirSinFotoObligatoria: pedirConfirmacion });
    if (!consolidado) {
      return;
    }
  }

  await ocultarCamaraQr();
  const bloquePost = el("bloque-post-escaneo");
  if (bloquePost) {
    bloquePost.hidden = true;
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
    {
      etiqueta: `Ronda ${estadoFinal === "FINALIZADA" ? "Completada" : "Incompleta"} · ${ronda.instalacion_nombre}`,
    }
  );

  await limpiarRondaActiva(estadoApp.empresaId);
  estadoApp.rondaActiva = null;
  estadoApp.marcajeEnEdicion = null;
  estadoApp.fotoMarcaje = null;
  estadoApp.gpsActual = null;

  actualizarCronometroUi();
  await cambiarVista("ronda");
  await actualizarIndicadorRedYPendientes();

  mostrarNotificacion(
    `Ronda ${estadoFinal === "FINALIZADA" ? "completada" : "cerrada incompleta"} en ${formatearCronometro(duracionSeg)} (${marcados}/${esperados} pts).`,
    estadoFinal === "FINALIZADA" ? "exito" : "alerta"
  );

  if (navigator.onLine) {
    await ejecutarSincronizacionManual(true);
  }
}

async function manejarFinalizarRonda() {
  await cerrarRondaActiva({ pedirConfirmacion: true });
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
      const ultimo = !estadoApp.rondaActiva ? estadoPorPunto.get(String(punto.id)) : null;
      let insigniaEstado = '<span class="etiqueta etiqueta--neutro">Pendiente</span>';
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
  const pendientes = [...(cola.rondas || []), ...cola.marcajes, ...cola.novedades];

  if (pendientes.length === 0 && cola.rechazados.length === 0) {
    contenedorCola.innerHTML =
      '<p class="estado-vacio">No hay registros pendientes. Todo está al día con el servidor.</p>';
  } else {
    const htmlPendientes = pendientes
      .map((item) => {
        const prefijo =
          item.tipo === "RONDA"
            ? "Ronda"
            : item.tipo === "MARCAJE"
              ? "Marcaje QR"
              : "Novedad";
        return `
        <article class="item-cola item-cola--pendiente">
          <div class="fila-espaciada">
            <strong>${escaparHtml(prefijo)}: ${escaparHtml(item.etiqueta)}</strong>
            <span class="etiqueta etiqueta--ambar">Pendiente</span>
          </div>
          <p class="texto-micro">Capturado: ${escaparHtml(formatearHoraCorta(item.registrado_en_dispositivo))} · UUID ${escaparHtml(item.uuid_cliente.slice(0, 8))}</p>
        </article>
      `;
      })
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
 * @param {{autoActivarCamara?: boolean}} [opciones]
 */
async function cambiarVista(nombreVista, opciones = {}) {
  const { autoActivarCamara = false } = opciones;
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
  } else if (nombreVista === "escanear") {
    actualizarCabeceraEscaner();
    if (estadoApp.marcajeEnEdicion) {
      await ocultarCamaraQr();
      mostrarBloquePostEscaneo(estadoApp.marcajeEnEdicion);
    } else if (estadoApp.rondaActiva && rondaEstaCompleta(estadoApp.rondaActiva)) {
      await ocultarCamaraQr();
      mostrarEstadoRondaCompletaSinEdicion();
    } else {
      const bloquePost = el("bloque-post-escaneo");
      if (bloquePost) bloquePost.hidden = true;
      const bloqueCamara = el("bloque-camara-qr");
      if (bloqueCamara) bloqueCamara.hidden = false;
      if (autoActivarCamara || estadoApp.rondaActiva) {
        await activarCamaraQr();
      }
    }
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
  boton.classList.toggle("btn--secundario", !activo);
}

/**
 * Muestra el bloque de cámara y activa automáticamente `html5-qrcode`.
 */
async function activarCamaraQr() {
  const bloqueCamara = el("bloque-camara-qr");
  const bloquePost = el("bloque-post-escaneo");
  const errorBox = el("error-validacion-qr");

  if (bloquePost) bloquePost.hidden = true;
  if (bloqueCamara) bloqueCamara.hidden = false;
  if (errorBox) {
    errorBox.hidden = true;
    errorBox.textContent = "";
  }

  if (!lectorQr) {
    return;
  }

  if (!lectorQr.estaActivo()) {
    await lectorQr.iniciar(
      (textoQr) => procesarQrLeido(textoQr),
      (mensajeError) => {
        if (errorBox) {
          errorBox.hidden = false;
          errorBox.textContent = mensajeError;
        }
        mostrarNotificacion(mensajeError, "error");
      }
    );
  }
  actualizarBotonCamara();
}

/**
 * Detiene la cámara `html5-qrcode` y oculta su contenedor en pantalla.
 */
async function ocultarCamaraQr() {
  if (lectorQr?.estaActivo()) {
    await lectorQr.detener();
  }
  actualizarBotonCamara();
  const bloqueCamara = el("bloque-camara-qr");
  if (bloqueCamara) {
    bloqueCamara.hidden = true;
  }
}

/**
 * Muestra el bloque post-escaneo con confirmación del punto, formulario de novedad/foto
 * y botón "Siguiente punto" o "Terminar ronda" según el progreso.
 * @param {object} marcajeInfo
 */
function mostrarBloquePostEscaneo(marcajeInfo) {
  const bloquePost = el("bloque-post-escaneo");
  const resultadoBox = el("resultado-validacion-qr");
  const gpsInfo = el("estado-gps-marcaje");
  const etiquetaFotoReq = el("aviso-foto-requerida");
  const avisoCompleta = el("aviso-ronda-completa");
  const btnSiguiente = el("btn-siguiente-punto");
  const btnTerminar = el("btn-terminar-ronda-paso");
  const formMarcaje = el("form-confirmar-marcaje");

  if (bloquePost) bloquePost.hidden = false;
  if (formMarcaje) formMarcaje.hidden = false;

  const ronda = estadoApp.rondaActiva;
  const marcados = contarPuntosDistintosRonda(ronda);
  const esperados = Number(ronda?.puntos_esperados || 0);
  const textoProgreso = esperados > 0 ? `Punto ${marcados} de ${esperados}` : `Punto ${marcados}`;

  if (resultadoBox) {
    resultadoBox.hidden = false;
    resultadoBox.className = "caja-validacion caja-validacion--exito";
    resultadoBox.innerHTML = `
      <strong>✓ Punto registrado: ${escaparHtml(marcajeInfo.punto.nombre)}</strong>
      <div class="texto-micro">
        ${escaparHtml(marcajeInfo.instalacion.nombre)} · Código ${escaparHtml(marcajeInfo.punto.codigo_interno)} · ${escaparHtml(formatearHoraCorta(marcajeInfo.registrado_en_dispositivo))} · ${escaparHtml(textoProgreso)}
      </div>
    `;
  }

  if (etiquetaFotoReq) {
    etiquetaFotoReq.hidden = !marcajeInfo.punto.requiere_foto;
  }

  if (gpsInfo) {
    const gps = marcajeInfo.gps;
    if (!gps) {
      gpsInfo.textContent = "Obteniendo ubicación GPS...";
    } else if (gps.latitud !== null && gps.longitud !== null) {
      gpsInfo.textContent = `GPS registrado (${gps.latitud}, ${gps.longitud} · ±${gps.precision_gps_metros ?? "?"}m)`;
    } else {
      gpsInfo.textContent = `GPS no disponible: ${gps.error || "continuar sin coordenadas"}`;
    }
  }

  const completa = Boolean(marcajeInfo.ronda_completa || rondaEstaCompleta(ronda));
  if (avisoCompleta) avisoCompleta.hidden = !completa;
  if (btnSiguiente) btnSiguiente.hidden = completa;
  if (btnTerminar) btnTerminar.hidden = !completa;
}

/**
 * Caso de respaldo si el usuario navega a "Escanear" cuando la ronda ya alcanzó todos sus puntos
 * y ya no hay punto en edición: la cámara sigue oculta y ofrece "Terminar ronda".
 */
function mostrarEstadoRondaCompletaSinEdicion() {
  const bloquePost = el("bloque-post-escaneo");
  const resultadoBox = el("resultado-validacion-qr");
  const gpsInfo = el("estado-gps-marcaje");
  const avisoCompleta = el("aviso-ronda-completa");
  const formMarcaje = el("form-confirmar-marcaje");
  const btnSiguiente = el("btn-siguiente-punto");
  const btnTerminar = el("btn-terminar-ronda-paso");

  if (bloquePost) bloquePost.hidden = false;
  if (resultadoBox) resultadoBox.hidden = true;
  if (gpsInfo) gpsInfo.textContent = "";
  if (avisoCompleta) avisoCompleta.hidden = false;
  if (formMarcaje) formMarcaje.hidden = false;
  if (btnSiguiente) btnSiguiente.hidden = true;
  if (btnTerminar) btnTerminar.hidden = false;
}

/**
 * Resetea el formulario de novedad/foto del punto actual.
 */
function limpiarFormularioPunto() {
  const formMarcaje = el("form-confirmar-marcaje");
  if (formMarcaje) {
    formMarcaje.reset();
  }
  const previewMarcaje = el("preview-foto-marcaje");
  if (previewMarcaje) {
    previewMarcaje.hidden = true;
    previewMarcaje.src = "";
  }
  const metaFoto = el("meta-foto-marcaje");
  if (metaFoto) {
    metaFoto.textContent = "";
  }
  const camposExtra = el("campos-extra-novedad-punto");
  if (camposExtra) {
    camposExtra.hidden = true;
  }
  estadoApp.fotoMarcaje = null;
  estadoApp.usuarioDesmarcoNovedadPunto = false;
}

/**
 * Procesa un código QR leído por la cámara o ingresado manualmente:
 * valida SHA-256 offline, registra el marcaje de inmediato en IndexedDB,
 * oculta la cámara y muestra confirmación + novedad/foto + Siguiente punto / Terminar ronda.
 * @param {string} textoQr
 */
async function procesarQrLeido(textoQr) {
  const errorBox = el("error-validacion-qr");

  const empresa = estadoApp.precarga?.empresa;
  if (empresa && empresa.permite_operacion === false) {
    const msg = `Operación bloqueada: contrato ${empresa.estado_contrato}.`;
    if (errorBox) {
      errorBox.hidden = false;
      errorBox.textContent = msg;
    }
    mostrarNotificacion(msg, "error");
    return;
  }

  const instalaciones = estadoApp.precarga?.instalaciones || [];
  const turnoActivo = obtenerTurnoActivo();
  const instalacionActiva = estadoApp.rondaActiva
    ? instalaciones.find((i) => String(i.id) === String(estadoApp.rondaActiva.instalacion_id)) ||
      obtenerInstalacionActiva()
    : obtenerInstalacionActiva();

  // Si hay ronda activa o turno programado, validar que el QR pertenezca a esa instalación
  const instalacionEsperadaId =
    estadoApp.rondaActiva?.instalacion_id ||
    (turnoActivo ? instalacionActiva?.id || null : null);

  const validacion = await validarQrOffline(textoQr, instalaciones, instalacionEsperadaId);

  if (!validacion.valido) {
    if (errorBox) {
      errorBox.hidden = false;
      errorBox.textContent = validacion.motivo;
    }
    mostrarNotificacion(validacion.motivo, "error");
    return;
  }

  // En modo ronda libre sin ronda activa, seleccionar automáticamente la instalación del QR
  if (
    !estadoApp.rondaActiva &&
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

  // Si no hay ronda iniciada para esta instalación, iniciar una automáticamente en IndexedDB
  if (
    !estadoApp.rondaActiva ||
    String(estadoApp.rondaActiva.instalacion_id) !== String(validacion.instalacion.id)
  ) {
    const creada = await manejarIniciarRonda(validacion.instalacion, { abrirCamara: false });
    if (!creada) {
      return;
    }
  }

  // Evitar duplicar el mismo punto dentro de la misma ronda activa
  const yaEscaneado = (estadoApp.rondaActiva.marcajes_ronda || []).some(
    (m) => String(m.punto_control_id) === String(validacion.punto.id)
  );
  if (yaEscaneado) {
    const msgDuplicado = `El punto "${validacion.punto.nombre}" ya fue escaneado en esta ronda. Escanea un punto pendiente.`;
    if (errorBox) {
      errorBox.hidden = false;
      errorBox.textContent = msgDuplicado;
    }
    mostrarNotificacion(msgDuplicado, "alerta");
    return;
  }

  // Paso b): Detener y OCULTAR automáticamente la cámara al escanear correctamente
  await ocultarCamaraQr();
  if (errorBox) {
    errorBox.hidden = true;
    errorBox.textContent = "";
  }

  const ahoraIso = new Date().toISOString();
  const refIso =
    estadoApp.rondaActiva.ultimo_marcaje_en || estadoApp.rondaActiva.iniciada_en_dispositivo;
  const segundosDesdeAnterior = Math.max(
    0,
    Math.round((new Date(ahoraIso).getTime() - new Date(refIso).getTime()) / 1000)
  );

  const turnoIdMarcaje = turnoActivo ? turnoActivo.id : null;
  const uuidCliente = generarUuidV4();

  // Registrar el marcaje inmediatamente en IndexedDB en estado BORRADOR (aún sin enviar
  // hasta que el guardia confirme novedad/foto y pulse "Siguiente punto" o "Terminar ronda")
  await encolarMarcaje(
    estadoApp.empresaId,
    {
      uuid_cliente: uuidCliente,
      ejecucion_ronda_uuid_cliente: estadoApp.rondaActiva.uuid_cliente,
      turno_id: turnoIdMarcaje,
      instalacion_id: validacion.instalacion.id,
      punto_control_id: validacion.punto.id,
      qr_escaneado: textoQr.trim(),
      latitud: null,
      longitud: null,
      precision_gps_metros: null,
      segundos_desde_anterior: segundosDesdeAnterior,
      capturado_sin_conexion: !navigator.onLine,
      observacion: "",
      evidencia_base64: null,
      evidencia_mime: null,
      registrado_en_dispositivo: ahoraIso,
    },
    {
      punto_nombre: validacion.punto.nombre,
      estado_envio: "BORRADOR",
    }
  );

  estadoApp.rondaActiva.ultimo_marcaje_en = ahoraIso;
  estadoApp.rondaActiva.marcajes_ronda = [
    ...(estadoApp.rondaActiva.marcajes_ronda || []),
    {
      uuid_cliente: uuidCliente,
      punto_control_id: String(validacion.punto.id),
      registrado_en_dispositivo: ahoraIso,
      segundos_desde_anterior: segundosDesdeAnterior,
    },
  ];

  const completa = rondaEstaCompleta(estadoApp.rondaActiva);

  const marcajeInfo = {
    uuid_cliente: uuidCliente,
    punto: {
      id: String(validacion.punto.id),
      nombre: validacion.punto.nombre,
      codigo_interno: validacion.punto.codigo_interno,
      requiere_foto: Boolean(validacion.punto.requiere_foto),
      orden_secuencial: validacion.punto.orden_secuencial,
    },
    instalacion: {
      id: String(validacion.instalacion.id),
      nombre: validacion.instalacion.nombre,
    },
    turno_id: turnoIdMarcaje ? String(turnoIdMarcaje) : null,
    registrado_en_dispositivo: ahoraIso,
    gps: null,
    ronda_completa: completa,
  };

  estadoApp.marcajeEnEdicion = marcajeInfo;
  estadoApp.rondaActiva.punto_en_edicion = marcajeInfo;
  await guardarRondaActiva(estadoApp.empresaId, estadoApp.rondaActiva);

  limpiarFormularioPunto();
  mostrarBloquePostEscaneo(marcajeInfo);
  actualizarCronometroUi();
  await renderizarVistaRonda();
  await actualizarIndicadorRedYPendientes();

  const inputManual = el("input-qr-manual");
  if (inputManual) {
    inputManual.value = "";
  }

  mostrarNotificacion(
    completa
      ? `Último punto "${validacion.punto.nombre}" registrado. Presiona Terminar ronda.`
      : `Punto "${validacion.punto.nombre}" registrado en el dispositivo.`,
    "exito"
  );

  // Capturar GPS y actualizar el marcaje ya guardado en IndexedDB sin bloquear la UI
  const posicion = await obtenerPosicionGps({ tiempoLimiteMs: 5000 });
  estadoApp.gpsActual = posicion;

  await actualizarMarcajeLocal(estadoApp.empresaId, uuidCliente, {
    latitud: posicion.latitud,
    longitud: posicion.longitud,
    precision_gps_metros: posicion.precision_gps_metros,
  });

  if (estadoApp.marcajeEnEdicion && estadoApp.marcajeEnEdicion.uuid_cliente === uuidCliente) {
    estadoApp.marcajeEnEdicion.gps = posicion;
    if (estadoApp.rondaActiva?.punto_en_edicion?.uuid_cliente === uuidCliente) {
      estadoApp.rondaActiva.punto_en_edicion.gps = posicion;
      await guardarRondaActiva(estadoApp.empresaId, estadoApp.rondaActiva);
    }
    const gpsInfo = el("estado-gps-marcaje");
    if (gpsInfo) {
      gpsInfo.textContent =
        posicion.latitud !== null
          ? `GPS registrado (${posicion.latitud}, ${posicion.longitud} · ±${posicion.precision_gps_metros ?? "?"}m)`
          : `GPS no disponible: ${posicion.error || "continuar sin coordenadas"}`;
    }
  }
}

/**
 * Paso c): Actualiza el marcaje actual en IndexedDB con la novedad y/o foto ingresadas,
 * encola una `NovedadRonda` vinculada si corresponde, y lo promueve a `PENDIENTE`.
 * @param {{permitirSinFotoObligatoria?: boolean}} [opciones]
 * @returns {Promise<boolean>}
 */
async function consolidarPuntoEnEdicion(opciones = {}) {
  const { permitirSinFotoObligatoria = false } = opciones;
  const marcaje = estadoApp.marcajeEnEdicion;
  if (!estadoApp.empresaId || !marcaje) {
    return true;
  }

  if (marcaje.punto.requiere_foto && !estadoApp.fotoMarcaje && !permitirSinFotoObligatoria) {
    mostrarNotificacion(
      "Este punto de control exige fotografía de evidencia obligatoria antes de continuar.",
      "alerta"
    );
    return false;
  }

  const observacion = el("input-observacion-marcaje")?.value?.trim() || "";
  const checkNovedad = Boolean(el("check-es-novedad-punto")?.checked);
  const categoria = el("select-categoria-punto")?.value || "INCIDENCIA_OPERATIVA";
  const severidad = el("select-severidad-punto")?.value || "MEDIA";
  const gps = marcaje.gps || estadoApp.gpsActual || {
    latitud: null,
    longitud: null,
    precision_gps_metros: null,
  };

  await actualizarMarcajeLocal(
    estadoApp.empresaId,
    marcaje.uuid_cliente,
    {
      observacion,
      evidencia_base64: estadoApp.fotoMarcaje?.evidencia_base64 || null,
      evidencia_mime: estadoApp.fotoMarcaje?.evidencia_mime || null,
      latitud: gps.latitud,
      longitud: gps.longitud,
      precision_gps_metros: gps.precision_gps_metros,
    },
    { confirmarParaEnvio: true }
  );

  // Respetar el estado del checkbox de novedad (se auto-marca al escribir texto
  // salvo que el guardia lo desmarque explícitamente para observaciones benignas)
  const debeCrearNovedad = checkNovedad;
  if (debeCrearNovedad) {
    await encolarNovedad(estadoApp.empresaId, {
      uuid_cliente: generarUuidV4(),
      ejecucion_ronda_uuid_cliente: estadoApp.rondaActiva?.uuid_cliente || null,
      registro_ronda_uuid_cliente: marcaje.uuid_cliente,
      turno_id: marcaje.turno_id,
      instalacion_id: marcaje.instalacion.id,
      categoria,
      severidad,
      titulo: `Novedad en ${marcaje.punto.nombre}`.slice(0, 120),
      descripcion:
        observacion || `Evidencia fotográfica registrada en ${marcaje.punto.nombre}.`,
      latitud: gps.latitud,
      longitud: gps.longitud,
      evidencia_base64: estadoApp.fotoMarcaje?.evidencia_base64 || null,
      evidencia_mime: estadoApp.fotoMarcaje?.evidencia_mime || null,
      registrado_en_dispositivo: new Date().toISOString(),
    });
  }

  estadoApp.ultimoMarcajeUuid = marcaje.uuid_cliente;
  estadoApp.ultimoMarcajeInstalacionId = String(marcaje.instalacion.id);
  estadoApp.ultimoMarcajeTurnoId = marcaje.turno_id ? String(marcaje.turno_id) : null;
  estadoApp.marcajeEnEdicion = null;

  if (estadoApp.rondaActiva) {
    estadoApp.rondaActiva.punto_en_edicion = null;
    await guardarRondaActiva(estadoApp.empresaId, estadoApp.rondaActiva);
  }

  limpiarFormularioPunto();
  const bloquePost = el("bloque-post-escaneo");
  if (bloquePost) {
    bloquePost.hidden = true;
  }

  await actualizarIndicadorRedYPendientes();
  await renderizarVistaRonda();
  return true;
}

/**
 * Paso d): Al presionar "Siguiente punto", consolida el marcaje/novedad del punto anterior,
 * oculta su bloque y vuelve a activar la cámara para escanear el siguiente punto.
 * @param {SubmitEvent} evento
 */
async function manejarSiguientePunto(evento) {
  evento.preventDefault();

  // Si la ronda ya se completó y el usuario envió el form (ej. tecla Enter), terminar ronda
  if (estadoApp.marcajeEnEdicion?.ronda_completa || rondaEstaCompleta(estadoApp.rondaActiva)) {
    await manejarTerminarRondaDesdePaso();
    return;
  }

  const consolidado = await consolidarPuntoEnEdicion();
  if (!consolidado) {
    return;
  }

  // Sincronización en segundo plano sin retrasar la reactivación de la cámara
  if (navigator.onLine) {
    ejecutarSincronizacionManual(true).catch(() => {});
  }

  await activarCamaraQr();
}

/**
 * Paso e): Al presionar "Terminar ronda" tras completar los puntos establecidos,
 * consolida el último punto (novedad/foto) y cierra la ejecución de ronda.
 */
async function manejarTerminarRondaDesdePaso() {
  const consolidado = await consolidarPuntoEnEdicion();
  if (!consolidado) {
    return;
  }
  await cerrarRondaActiva({ pedirConfirmacion: false });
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

    // Restaurar punto en edición si la app se recargó tras escanear un QR
    if (estadoApp.rondaActiva?.punto_en_edicion?.uuid_cliente) {
      const puntoPendiente = estadoApp.rondaActiva.punto_en_edicion;
      const itemCola = await obtenerItemCola(estadoApp.empresaId, puntoPendiente.uuid_cliente);
      if (itemCola && itemCola.estado_envio === "BORRADOR") {
        estadoApp.marcajeEnEdicion = puntoPendiente;
        if (itemCola.payload?.evidencia_base64) {
          const mime = itemCola.payload.evidencia_mime || "image/jpeg";
          estadoApp.fotoMarcaje = {
            evidencia_base64: itemCola.payload.evidencia_base64,
            evidencia_mime: mime,
            vista_previa_data_url: `data:${mime};base64,${itemCola.payload.evidencia_base64}`,
          };
          const preview = el("preview-foto-marcaje");
          if (preview) {
            preview.src = estadoApp.fotoMarcaje.vista_previa_data_url;
            preview.hidden = false;
          }
        }
        const inputObs = el("input-observacion-marcaje");
        if (inputObs && itemCola.payload?.observacion) {
          inputObs.value = itemCola.payload.observacion;
        }
      } else {
        estadoApp.rondaActiva.punto_en_edicion = null;
        await guardarRondaActiva(estadoApp.empresaId, estadoApp.rondaActiva);
      }
    }

    actualizarCronometroUi();
    await renderizarVistaRonda();
    await actualizarIndicadorRedYPendientes();

    if (estadoApp.marcajeEnEdicion) {
      await cambiarVista("escanear");
    }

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
    cambiarVista("escanear", { autoActivarCamara: true });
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
    await activarCamaraQr();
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
      // Persistir la foto comprimida en IndexedDB inmediatamente sobre el marcaje en edición
      if (estadoApp.empresaId && estadoApp.marcajeEnEdicion?.uuid_cliente) {
        await actualizarMarcajeLocal(estadoApp.empresaId, estadoApp.marcajeEnEdicion.uuid_cliente, {
          evidencia_base64: foto.evidencia_base64,
          evidencia_mime: foto.evidencia_mime,
        });
      }
    } catch (error) {
      mostrarNotificacion(error.message || "Error al procesar la foto.", "error");
    }
  });

  // Auto-habilitar opción de novedad al escribir observación en el punto
  el("input-observacion-marcaje")?.addEventListener("input", (ev) => {
    const texto = ev.target.value?.trim() || "";
    const checkNovedad = el("check-es-novedad-punto");
    const camposExtra = el("campos-extra-novedad-punto");
    if (texto.length > 0 && !estadoApp.usuarioDesmarcoNovedadPunto) {
      if (checkNovedad) checkNovedad.checked = true;
      if (camposExtra) camposExtra.hidden = false;
    } else if (texto.length === 0 && !estadoApp.usuarioDesmarcoNovedadPunto) {
      if (checkNovedad) checkNovedad.checked = false;
      if (camposExtra) camposExtra.hidden = true;
    }
  });

  el("check-es-novedad-punto")?.addEventListener("change", (ev) => {
    const marcado = Boolean(ev.target.checked);
    estadoApp.usuarioDesmarcoNovedadPunto = !marcado;
    const camposExtra = el("campos-extra-novedad-punto");
    if (camposExtra) {
      camposExtra.hidden = !marcado;
    }
  });

  // Paso d) Siguiente punto (envío del formulario del punto actual)
  el("form-confirmar-marcaje")?.addEventListener("submit", manejarSiguientePunto);

  // Paso e) Terminar ronda (visible al completar los puntos de la ronda)
  el("btn-terminar-ronda-paso")?.addEventListener("click", () => {
    manejarTerminarRondaDesdePaso();
  });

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

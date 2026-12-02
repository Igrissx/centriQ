/**
 * Orquestador principal de la PWA Offline-First para guardias de CentriQ (Contrato v2.0).
 *
 * - Modo Dispositivo por Instalación: vinculación única con código (`XXXX-XXXX`) ->
 *   `token_dispositivo` en IndexedDB -> pantalla principal sin usuario/contraseña ->
 *   teclado numérico táctil de PIN (4 dígitos) 100% offline -> bienvenida breve -> cámara QR.
 * - Mantiene intactas las funciones de escaneo QR offline (SHA-256), GPS, compresión
 *   fotográfica (<canvas> 800px JPEG 0.7), reporte de novedades y cola de sincronización.
 * - Seguridad estricta: NUNCA guarda PIN ni RUT en IndexedDB, localStorage, sessionStorage
 *   ni logs de consola.
 * - PROHIBIDO usar HTMX o Bootstrap: 100% JS ES6 modular y DOM nativo seguro.
 */

import {
  actualizarMarcajeLocal,
  contarPendientes,
  descartarRechazado,
  eliminarAudioEvidencia,
  encolarEjecucionRonda,
  encolarMarcaje,
  encolarNovedad,
  generarUuidV4,
  guardarAudioEvidencia,
  guardarConfigDispositivo,
  guardarRondaActiva,
  limpiarDatosLocales,
  limpiarRondaActiva,
  listarHistorialLocal,
  listarPendientes,
  obtenerAudioEvidencia,
  obtenerConfigDispositivo,
  obtenerGuardiasPin,
  obtenerItemCola,
  obtenerRondaActiva,
  obtenerUltimaEmpresaActiva,
} from "./base_datos_local.js?v=11";
import { comprimirFotoEvidencia } from "./camara_evidencia.js?v=11";
import {
  ControladorGrabadorAudio,
  MAX_SEGUNDOS_AUDIO,
  formatearDuracionAudio,
  soportaGrabacionAudio,
} from "./grabador_audio.js?v=11";
import {
  ControladorLectorQr,
  calcularPinHash,
  obtenerPosicionGps,
  validarQrOffline,
} from "./lector_qr.js?v=11";
import {
  iniciarObservadorRed,
  precargarDatosMovil,
  sincronizarPendientes,
  vincularDispositivo,
} from "./sincronizador.js?v=11";

const DURACION_BIENVENIDA_MS = 1200;
const MAX_FOTOS_POR_NOVEDAD = 5;

/** Estado central de la aplicación PWA */
const estadoApp = {
  modo: "DISPOSITIVO", // "DISPOSITIVO" | "USUARIO"
  configDispositivo: null,
  alertaServidor: null, // { status, codigo, mensaje } | null
  empresaId: null,
  precarga: null,
  actualizadoEn: null,
  guardiaActivo: null, // { id, nombre_completo } | null (sesión temporal en memoria)
  turnoSeleccionadoId: null,
  instalacionSeleccionadaId: null,
  vistaActiva: "ronda",
  marcajeEnEdicion: null,
  gpsActual: null,
  fotosMarcaje: [],
  fotosNovedad: [],
  audioMarcaje: null,
  audioNovedad: null,
  ultimoMarcajeUuid: null,
  ultimoMarcajeInstalacionId: null,
  ultimoMarcajeTurnoId: null,
  rondaActiva: null,
  sincronizando: false,
  usuarioDesmarcoNovedadPunto: false,
};

let lectorQr = null;
let intervaloCronometro = null;
let grabadorAudioMarcaje = null;
let grabadorAudioNovedad = null;
let temporizadorMensajeBarra = null;

// Estado efímero del teclado PIN (NUNCA se persiste ni se loguea)
let pinTemporal = "";
let validandoPin = false;
let modalPinAbierto = false;

function el(id) {
  return document.getElementById(id);
}

function escaparHtml(valor) {
  return String(valor ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;")
    .replace(/'/g, "&#39;");
}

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

function formatearCronometro(totalSegundos) {
  const seg = Math.max(0, Math.floor(Number(totalSegundos || 0)));
  const horas = Math.floor(seg / 3600);
  const minutos = Math.floor((seg % 3600) / 60);
  const segundos = seg % 60;
  return `${String(horas).padStart(2, "0")}:${String(minutos).padStart(2, "0")}:${String(segundos).padStart(2, "0")}`;
}

function formatearCronometroCorto(totalSegundos) {
  const seg = Math.max(0, Math.floor(Number(totalSegundos || 0)));
  const minutosTotales = Math.floor(seg / 60);
  const segundos = seg % 60;
  return `${String(minutosTotales).padStart(2, "0")}:${String(segundos).padStart(2, "0")}`;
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

function obtenerTokenDispositivoActual() {
  return estadoApp.configDispositivo?.token_dispositivo || null;
}

function obtenerDispositivoIdActual() {
  return estadoApp.configDispositivo?.dispositivo?.id || null;
}

function obtenerGuardiaActivoId() {
  if (estadoApp.guardiaActivo?.id) {
    return String(estadoApp.guardiaActivo.id);
  }
  if (estadoApp.rondaActiva?.guardia_id) {
    return String(estadoApp.rondaActiva.guardia_id);
  }
  return null;
}

/**
 * Muestra un mensaje de estado breve integrado dentro de la barra superior
 * (sin toasts flotantes que cubran controles).
 * @param {string} mensaje
 * @param {"info" | "exito" | "alerta" | "error"} [tipo]
 */
function mostrarNotificacion(mensaje, tipo = "info") {
  const contenedor = el("estado-barra-superior");
  if (!contenedor) {
    return;
  }
  const tiposValidos = new Set(["info", "exito", "alerta", "error"]);
  const tipoSeguro = tiposValidos.has(tipo) ? tipo : "info";

  if (temporizadorMensajeBarra) {
    clearTimeout(temporizadorMensajeBarra);
    temporizadorMensajeBarra = null;
  }

  contenedor.className = `barra-superior__mensaje barra-superior__mensaje--${tipoSeguro}`;
  contenedor.textContent = String(mensaje || "");
  contenedor.hidden = !mensaje;

  if (mensaje) {
    temporizadorMensajeBarra = setTimeout(() => {
      contenedor.hidden = true;
      contenedor.textContent = "";
      temporizadorMensajeBarra = null;
    }, 4200);
  }
}

/**
 * Alterna entre la pantalla inicial de vinculación única y el shell operativo.
 * @param {"VINCULACION" | "OPERATIVO"} pantalla
 */
function mostrarPantallaPrincipal(pantalla) {
  const secVinculacion = el("pantalla-vinculacion");
  const shellOperativo = el("shell-operativo");
  if (secVinculacion) {
    secVinculacion.hidden = pantalla !== "VINCULACION";
  }
  if (shellOperativo) {
    shellOperativo.hidden = pantalla !== "OPERATIVO";
  }
  const btnSalir = el("btn-cerrar-sesion");
  if (btnSalir) {
    btnSalir.hidden = estadoApp.modo !== "USUARIO";
  }
}

/**
 * Muestra u oculta el banner persistente ante 401 (dispositivo revocado) o 403 (contrato suspendido)
 * preservando intactos los registros pendientes locales.
 * @param {{status: number, codigo: string, mensaje: string} | null} alerta
 */
function actualizarBannerEstadoDispositivo(alerta) {
  estadoApp.alertaServidor = alerta || null;
  const banner = el("banner-estado-dispositivo");
  const texto = el("banner-estado-dispositivo-texto");
  const btnReconfig = el("btn-reconfigurar-dispositivo");

  if (!banner || !texto) {
    return;
  }
  if (!alerta) {
    banner.hidden = true;
    texto.textContent = "";
    if (btnReconfig) btnReconfig.hidden = true;
    return;
  }

  banner.hidden = false;
  texto.textContent = alerta.mensaje;
  if (btnReconfig) {
    btnReconfig.hidden = alerta.codigo !== "DISPOSITIVO_REVOCADO";
  }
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
  const nombreGuardia =
    estadoApp.guardiaActivo?.nombre_completo || ronda.guardia_nombre || "";
  if (subtitulo) {
    subtitulo.textContent = nombreGuardia ? `Ronda · ${nombreGuardia}` : "Ronda en curso";
  }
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
  const cronoBarra = el("cronometro-barra-superior");
  const cronoBarraTexto = el("cronometro-barra-texto");
  const relojTotal = el("cronometro-total");
  const relojTramo = el("cronometro-tramo");
  const badgeProgreso = el("progreso-ronda-badge");
  const badgeGuardia = el("guardia-ronda-activa-badge");
  const vistaInicio = el("vista-inicio-ronda");
  const vistaEnCurso = el("vista-ronda-en-curso");
  const tituloInstActiva = el("titulo-instalacion-ronda-activa");
  const guardiaEnCurso = el("guardia-en-curso-texto");
  const textoProgreso = el("texto-progreso-ronda");
  const barraRelleno = el("barra-progreso-ronda-relleno");
  const btnIrEscanear = el("btn-ir-escanear");

  const ronda = estadoApp.rondaActiva;
  if (!ronda) {
    if (banner) banner.hidden = true;
    if (cronoBarra) cronoBarra.hidden = true;
    if (cronoBarraTexto) cronoBarraTexto.textContent = "00:00";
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
  const nombreGuardia =
    estadoApp.guardiaActivo?.nombre_completo || ronda.guardia_nombre || "Guardia";

  if (banner) banner.hidden = false;
  if (cronoBarra) cronoBarra.hidden = false;
  if (cronoBarraTexto) cronoBarraTexto.textContent = formatearCronometroCorto(segTotal);
  if (vistaInicio) vistaInicio.hidden = true;
  if (vistaEnCurso) vistaEnCurso.hidden = false;
  if (badgeGuardia) badgeGuardia.textContent = nombreGuardia;
  if (guardiaEnCurso) guardiaEnCurso.textContent = `Guardia: ${nombreGuardia}`;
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

// ============================================================================
// TECLADO NUMÉRICO TÁCTIL DE PIN (4 DÍGITOS) 100% OFFLINE
// ============================================================================

function renderizarIndicadoresPin(conError = false) {
  const contenedor = el("pin-indicadores");
  if (!contenedor) {
    return;
  }
  contenedor.classList.toggle("pin-indicadores--error", conError);
  const puntos = contenedor.querySelectorAll("[data-pin-slot]");
  puntos.forEach((punto, idx) => {
    punto.classList.toggle("pin-punto--lleno", idx < pinTemporal.length);
  });
}

function mostrarErrorPin(mensaje) {
  const errEl = el("error-pin-guardia");
  if (errEl) {
    errEl.textContent = mensaje;
    errEl.hidden = !mensaje;
  }
}

function abrirModalPin() {
  const empresa = estadoApp.precarga?.empresa;
  if (empresa && empresa.permite_operacion === false) {
    mostrarNotificacion(`Operación bloqueada: contrato ${empresa.estado_contrato}.`, "error");
    return;
  }

  const instalacion = obtenerInstalacionActiva();
  const nombreInst =
    instalacion?.nombre ||
    estadoApp.configDispositivo?.instalacion?.nombre ||
    "Instalación";

  const subtitulo = el("pin-subtitulo-instalacion");
  if (subtitulo) {
    subtitulo.textContent = nombreInst;
  }

  pinTemporal = "";
  validandoPin = false;
  modalPinAbierto = true;
  mostrarErrorPin("");
  renderizarIndicadoresPin(false);

  const modal = el("modal-pin-guardia");
  if (modal) {
    modal.hidden = false;
  }
}

function cerrarModalPin() {
  pinTemporal = "";
  validandoPin = false;
  modalPinAbierto = false;
  mostrarErrorPin("");
  renderizarIndicadoresPin(false);
  const modal = el("modal-pin-guardia");
  if (modal) {
    modal.hidden = true;
  }
}

async function mostrarBienvenidaBreve(nombreGuardia) {
  const overlay = el("overlay-bienvenida-guardia");
  const texto = el("bienvenida-guardia-texto");
  if (texto) {
    texto.textContent = `Hola, ${nombreGuardia} — Iniciando ronda...`;
  }
  if (overlay) {
    overlay.hidden = false;
  }
  await new Promise((resolver) => setTimeout(resolver, DURACION_BIENVENIDA_MS));
  if (overlay) {
    overlay.hidden = true;
  }
}

async function procesarDigitoPin(digito) {
  if (!modalPinAbierto || validandoPin) {
    return;
  }
  if (!/^\d$/.test(digito) || pinTemporal.length >= 4) {
    return;
  }

  mostrarErrorPin("");
  pinTemporal += digito;
  renderizarIndicadoresPin(false);

  if (pinTemporal.length === 4) {
    await validarPinCompletoOffline();
  }
}

function borrarDigitoPin() {
  if (!modalPinAbierto || validandoPin || pinTemporal.length === 0) {
    return;
  }
  pinTemporal = pinTemporal.slice(0, -1);
  mostrarErrorPin("");
  renderizarIndicadoresPin(false);
}

/**
 * Valida los 4 dígitos ingresados 100% offline contra el catálogo de guardias en IndexedDB
 * usando SHA-256 (`centriq-pin-v1:<sal_pin>:<pin4>`). Limpia inmediatamente el PIN de memoria.
 */
async function validarPinCompletoOffline() {
  validandoPin = true;
  let pinCapturado = pinTemporal;
  pinTemporal = "";

  try {
    if (!estadoApp.empresaId) {
      mostrarErrorPin("Dispositivo sin datos precargados. Presiona Actualizar datos.");
      renderizarIndicadoresPin(true);
      return;
    }

    const salPin =
      estadoApp.precarga?.empresa?.sal_pin ||
      estadoApp.configDispositivo?.empresa?.sal_pin ||
      estadoApp.empresaId;

    const guardias = await obtenerGuardiasPin(estadoApp.empresaId);
    if (!Array.isArray(guardias) || guardias.length === 0) {
      mostrarErrorPin(
        "No hay guardias precargados en este dispositivo. Conéctate y presiona Actualizar datos."
      );
      renderizarIndicadoresPin(true);
      return;
    }

    const hashCalculado = await calcularPinHash(salPin, pinCapturado);
    pinCapturado = "";

    const guardiaCoincidente = guardias.find(
      (g) => g && typeof g.pin_hash === "string" && g.pin_hash.toLowerCase() === hashCalculado
    );

    if (!guardiaCoincidente) {
      if (typeof navigator !== "undefined" && typeof navigator.vibrate === "function") {
        navigator.vibrate(120);
      }
      mostrarErrorPin("PIN incorrecto. Intenta nuevamente.");
      renderizarIndicadoresPin(true);
      setTimeout(() => {
        if (modalPinAbierto && pinTemporal.length === 0) {
          renderizarIndicadoresPin(false);
        }
      }, 380);
      return;
    }

    // PIN válido: cerrar teclado, mostrar bienvenida ~1.2s, crear ronda y abrir cámara QR
    cerrarModalPin();
    estadoApp.guardiaActivo = {
      id: String(guardiaCoincidente.id),
      nombre_completo: String(guardiaCoincidente.nombre_completo || "Guardia"),
    };

    await mostrarBienvenidaBreve(estadoApp.guardiaActivo.nombre_completo);
    await manejarIniciarRonda(null, { abrirCamara: true });
  } catch (_err) {
    mostrarErrorPin("No se pudo validar el PIN. Intenta nuevamente.");
    renderizarIndicadoresPin(true);
  } finally {
    pinCapturado = "";
    pinTemporal = "";
    validandoPin = false;
  }
}

// ============================================================================
// CICLO DE RONDA (INICIO, ESCANEO Y CIERRE)
// ============================================================================

async function manejarIniciarRonda(instalacionForzada = null, opciones = {}) {
  const { abrirCamara = true } = opciones;
  try {
    if (!estadoApp.empresaId) {
      mostrarNotificacion("Primero actualiza los datos para iniciar una ronda.", "alerta");
      return null;
    }
    const empresa = estadoApp.precarga?.empresa;
    if (empresa && empresa.permite_operacion === false) {
      mostrarNotificacion(`Operación bloqueada: contrato ${empresa.estado_contrato}.`, "error");
      return null;
    }

    if (estadoApp.modo === "DISPOSITIVO" && !obtenerGuardiaActivoId()) {
      abrirModalPin();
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
    const guardiaId = obtenerGuardiaActivoId();
    const guardiaNombre =
      estadoApp.guardiaActivo?.nombre_completo ||
      estadoApp.precarga?.guardia?.nombre_completo ||
      "Guardia";

    const nuevaRonda = {
      uuid_cliente: generarUuidV4(),
      instalacion_id: String(instalacion.id),
      instalacion_nombre: instalacion.nombre,
      guardia_id: guardiaId,
      guardia_nombre: guardiaNombre,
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
    estadoApp.fotosMarcaje = [];
    limpiarAudioTemporal("marcaje", { eliminarBorrador: false });
    await guardarRondaActiva(estadoApp.empresaId, nuevaRonda);
    await encolarEjecucionRonda(
      estadoApp.empresaId,
      {
        uuid_cliente: nuevaRonda.uuid_cliente,
        instalacion_id: nuevaRonda.instalacion_id,
        guardia_id: guardiaId,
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
 * Cierra la ejecución de ronda activa, encola el cierre en IndexedDB, intenta sincronizar,
 * detiene la cámara y limpia completamente la sesión temporal del guardia para el siguiente turno.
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
        ? `Aún faltan ${faltantes} punto(s) por marcar (${marcados}/${esperados}). ¿Deseas terminar la ronda como incompleta?`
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
  const guardiaId = ronda.guardia_id || obtenerGuardiaActivoId();

  await encolarEjecucionRonda(
    estadoApp.empresaId,
    {
      uuid_cliente: ronda.uuid_cliente,
      instalacion_id: ronda.instalacion_id,
      guardia_id: guardiaId,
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

  // Limpiar completamente la sesión temporal del guardia en memoria y formularios
  detenerGrabadoresActivos();
  estadoApp.guardiaActivo = null;
  estadoApp.rondaActiva = null;
  estadoApp.marcajeEnEdicion = null;
  estadoApp.fotosMarcaje = [];
  estadoApp.fotosNovedad = [];
  limpiarAudioTemporal("marcaje", { eliminarBorrador: false });
  limpiarAudioTemporal("novedad", { eliminarBorrador: false });
  estadoApp.gpsActual = null;
  estadoApp.ultimoMarcajeUuid = null;
  estadoApp.ultimoMarcajeInstalacionId = null;
  estadoApp.ultimoMarcajeTurnoId = null;
  limpiarFormularioPunto();
  limpiarFormularioNovedad();

  actualizarCronometroUi();
  await cambiarVista("ronda");
  await actualizarIndicadorRedYPendientes();

  mostrarNotificacion(
    `Ronda ${estadoFinal === "FINALIZADA" ? "completada" : "cerrada incompleta"} en ${formatearCronometro(duracionSeg)} (${marcados}/${esperados} pts). Dispositivo listo para el siguiente guardia.`,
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

function obtenerTurnoActivo() {
  const turnos = estadoApp.precarga?.turnos_activos || [];
  if (turnos.length === 0) {
    return null;
  }
  const guardiaId = obtenerGuardiaActivoId();
  if (estadoApp.modo === "DISPOSITIVO") {
    if (!guardiaId) {
      return null;
    }
    return turnos.find((t) => String(t.guardia_id || "") === guardiaId) || null;
  }
  if (guardiaId) {
    const turnoDelGuardia = turnos.find((t) => String(t.guardia_id || "") === guardiaId);
    if (turnoDelGuardia) {
      return turnoDelGuardia;
    }
  }
  return (
    turnos.find((t) => String(t.id) === String(estadoApp.turnoSeleccionadoId)) ||
    turnos[0]
  );
}

function obtenerInstalacionActiva() {
  if (estadoApp.modo === "DISPOSITIVO") {
    if (estadoApp.precarga?.instalacion) {
      return estadoApp.precarga.instalacion;
    }
    const instalaciones = estadoApp.precarga?.instalaciones || [];
    const instIdDispositivo = estadoApp.configDispositivo?.instalacion?.id;
    if (instIdDispositivo) {
      const encontrada = instalaciones.find((i) => String(i.id) === String(instIdDispositivo));
      if (encontrada) {
        return encontrada;
      }
    }
    return instalaciones[0] || null;
  }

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
    } else if (estadoApp.alertaServidor?.codigo === "DISPOSITIVO_REVOCADO") {
      insignia.classList.add("insignia-red--error");
      textoEstado.textContent =
        pendientes > 0
          ? `Dispositivo revocado — ${pendientes} pendiente${pendientes === 1 ? "" : "s"}`
          : "Dispositivo revocado";
    } else if (estadoApp.alertaServidor?.codigo === "CONTRATO_BLOQUEADO") {
      insignia.classList.add("insignia-red--error");
      textoEstado.textContent =
        pendientes > 0
          ? `Contrato bloqueado — ${pendientes} pendiente${pendientes === 1 ? "" : "s"}`
          : "Contrato bloqueado";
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
    botonSync.disabled = estadoApp.sincronizando || (!enLinea && pendientes === 0);
    botonSync.hidden = pendientes === 0 && !estadoApp.sincronizando && enLinea;
    botonSync.textContent = estadoApp.sincronizando
      ? "Sincronizando..."
      : pendientes > 0
        ? `Sincronizar (${pendientes})`
        : "Sincronizar";
  }
}

/**
 * Renderiza la pantalla principal del dispositivo y la lista de puntos de control.
 */
async function renderizarVistaRonda() {
  const bannerContrato = el("banner-contrato");
  const resumenGuardia = el("resumen-guardia");
  const selectorTurno = el("selector-turno");
  const bloqueSelector = el("bloque-selector-turno");
  const tarjetaInstalacion = el("info-instalacion");
  const listaPuntos = el("lista-puntos-control");
  const tituloInstPrincipal = el("titulo-instalacion-principal");
  const subtituloEmpPrincipal = el("subtitulo-empresa-principal");
  const badgeNombreDisp = el("badge-nombre-dispositivo");
  const btnDesvincular = el("btn-desvincular-dispositivo");

  const empresaNombre =
    estadoApp.precarga?.empresa?.nombre ||
    estadoApp.configDispositivo?.empresa?.nombre ||
    "CentriQ";
  const instalacionFallback = estadoApp.configDispositivo?.instalacion || null;
  const dispositivoNombre =
    estadoApp.precarga?.dispositivo?.nombre_dispositivo ||
    estadoApp.configDispositivo?.dispositivo?.nombre_dispositivo ||
    "";

  if (subtituloEmpPrincipal) {
    subtituloEmpPrincipal.textContent = empresaNombre;
  }
  if (badgeNombreDisp) {
    if (dispositivoNombre) {
      badgeNombreDisp.textContent = dispositivoNombre;
      badgeNombreDisp.hidden = false;
    } else {
      badgeNombreDisp.hidden = true;
    }
  }
  if (btnDesvincular) {
    btnDesvincular.hidden = estadoApp.modo !== "DISPOSITIVO";
  }

  if (!estadoApp.precarga) {
    if (tituloInstPrincipal) {
      tituloInstPrincipal.textContent = instalacionFallback?.nombre || "Sin datos precargados";
    }
    if (resumenGuardia) {
      resumenGuardia.textContent = instalacionFallback?.nombre
        ? `${instalacionFallback.nombre} · ${empresaNombre}`
        : empresaNombre;
    }
    if (tarjetaInstalacion) {
      tarjetaInstalacion.innerHTML =
        '<p class="texto-secundario">Presiona "Actualizar datos" con conexión para descargar puntos de control y guardias.</p>';
    }
    if (listaPuntos) {
      listaPuntos.innerHTML =
        '<p class="estado-vacio">Sin precarga disponible. Presiona "Actualizar datos" cuando tengas señal.</p>';
    }
    return;
  }

  const { empresa, guardia, turnos_activos: turnos } = estadoApp.precarga;
  const instalaciones = estadoApp.precarga.instalaciones || [];

  // Aviso crítico si el contrato SaaS impide operar (Suspendido / Vencido)
  if (bannerContrato) {
    if (empresa && empresa.permite_operacion === false) {
      bannerContrato.hidden = false;
      bannerContrato.classList.remove("banner-alerta--ambar");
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

  // Selector de turnos/instalaciones solo en modo retrocompatible de usuario
  if (bloqueSelector) {
    bloqueSelector.hidden = estadoApp.modo === "DISPOSITIVO";
  }

  if (estadoApp.modo === "USUARIO" && selectorTurno) {
    const etiquetaSelector = document.querySelector('label[for="selector-turno"]');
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
    }
  }

  const turno = obtenerTurnoActivo();
  const instalacion = obtenerInstalacionActiva();
  if (instalacion) {
    estadoApp.instalacionSeleccionadaId = String(instalacion.id);
  }

  if (tituloInstPrincipal) {
    tituloInstPrincipal.textContent =
      instalacion?.nombre || instalacionFallback?.nombre || "Instalación sin asignar";
  }

  if (resumenGuardia) {
    if (estadoApp.modo === "DISPOSITIVO") {
      const nombreInst = instalacion?.nombre || instalacionFallback?.nombre || "Instalación";
      const nombreGuardia =
        estadoApp.guardiaActivo?.nombre_completo || estadoApp.rondaActiva?.guardia_nombre || "";
      resumenGuardia.textContent = nombreGuardia
        ? `${nombreGuardia} · ${nombreInst}`
        : `${nombreInst} · ${empresaNombre}`;
    } else {
      const nombreGuardia = guardia?.nombre_completo || guardia?.usuario || "Guardia";
      resumenGuardia.textContent = `${nombreGuardia} · ${empresaNombre}`;
    }
  }

  if (tarjetaInstalacion) {
    const totalPuntos = Array.isArray(instalacion?.puntos_control)
      ? instalacion.puntos_control.length
      : 0;
    const totalGuardias = Array.isArray(estadoApp.precarga.guardias)
      ? estadoApp.precarga.guardias.length
      : 0;

    if (instalacion) {
      const etiquetaGuardias =
        estadoApp.modo === "DISPOSITIVO"
          ? `<span class="etiqueta etiqueta--neutro">${totalGuardias} guardia${totalGuardias === 1 ? "" : "s"} offline</span>`
          : "";
      tarjetaInstalacion.innerHTML = `
        <p class="texto-secundario">${escaparHtml(instalacion.direccion || "Sin dirección registrada")}</p>
        <div class="fila-etiquetas">
          <span class="etiqueta etiqueta--exito">${totalPuntos} punto${totalPuntos === 1 ? "" : "s"} QR</span>
          ${etiquetaGuardias}
        </div>
        <p class="texto-micro">Última actualización: ${escaparHtml(formatearHoraCorta(estadoApp.actualizadoEn))}</p>
      `;
    } else {
      tarjetaInstalacion.innerHTML =
        '<p class="texto-secundario">No hay instalación activa asignada a este dispositivo.</p>';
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
        const sufijoSn = enRondaActual.sin_novedad ? " · S/N" : "";
        insigniaEstado = `<span class="etiqueta etiqueta--exito">Marcado ${escaparHtml(formatearHoraCorta(enRondaActual.registrado_en_dispositivo))}${sufijoSn}</span>`;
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
        const cantFotos = Number(item.cantidad_fotos || (item.tiene_foto ? 1 : 0));
        const textoFotos =
          cantFotos > 1 ? ` · ${cantFotos} fotos` : cantFotos === 1 ? " · Con foto" : "";
        return `
          <article class="item-cola">
            <div class="fila-espaciada">
              <strong>${escaparHtml(item.etiqueta)}</strong>
              <span class="etiqueta ${claseEstado}">${escaparHtml(item.estado_sincronizacion)}</span>
            </div>
            <p class="texto-micro">
              ${escaparHtml(item.tipo)} · ${escaparHtml(formatearHoraCorta(item.registrado_en_dispositivo))}
              ${item.sin_novedad ? " · S/N" : ""}
              ${textoFotos}
              ${item.tiene_audio ? " · Con audio" : ""}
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

  // En modo dispositivo, exigir identificación con PIN antes de escanear o reportar novedad
  if (
    estadoApp.modo === "DISPOSITIVO" &&
    (nombreVista === "escanear" || nombreVista === "novedad") &&
    !estadoApp.rondaActiva &&
    !obtenerGuardiaActivoId()
  ) {
    if (nombreVista === "escanear") {
      abrirModalPin();
    } else {
      mostrarNotificacion("Primero inicia una ronda con tu PIN para reportar una novedad.", "alerta");
      abrirModalPin();
    }
    return;
  }

  estadoApp.vistaActiva = nombreVista;

  if (nombreVista !== "escanear" && lectorQr?.estaActivo()) {
    await lectorQr.detener();
    actualizarBotonCamara();
  }
  if (nombreVista !== "escanear" && grabadorAudioMarcaje?.estaGrabando()) {
    grabadorAudioMarcaje.cancelar();
    actualizarUiAudio("marcaje", { grabando: false });
  }
  if (nombreVista !== "novedad" && grabadorAudioNovedad?.estaGrabando()) {
    grabadorAudioNovedad.cancelar();
    actualizarUiAudio("novedad", { grabando: false });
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

function mostrarBloquePostEscaneo(marcajeInfo) {
  const bloquePost = el("bloque-post-escaneo");
  const bloqueSn = el("bloque-accion-rapida-sn");
  const resultadoBox = el("resultado-validacion-qr");
  const gpsInfo = el("estado-gps-marcaje");
  const etiquetaFotoReq = el("aviso-foto-requerida");
  const avisoCompleta = el("aviso-ronda-completa");
  const btnSiguiente = el("btn-siguiente-punto");
  const btnTerminar = el("btn-terminar-ronda-paso");
  const formMarcaje = el("form-confirmar-marcaje");

  if (bloquePost) bloquePost.hidden = false;
  if (bloqueSn) bloqueSn.hidden = false;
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
  renderizarGaleriaFotos("marcaje");
  actualizarUiAudio("marcaje", { grabando: Boolean(grabadorAudioMarcaje?.estaGrabando()) });
}

function mostrarEstadoRondaCompletaSinEdicion() {
  const bloquePost = el("bloque-post-escaneo");
  const bloqueSn = el("bloque-accion-rapida-sn");
  const resultadoBox = el("resultado-validacion-qr");
  const gpsInfo = el("estado-gps-marcaje");
  const avisoCompleta = el("aviso-ronda-completa");
  const formMarcaje = el("form-confirmar-marcaje");
  const btnSiguiente = el("btn-siguiente-punto");
  const btnTerminar = el("btn-terminar-ronda-paso");

  if (bloquePost) bloquePost.hidden = false;
  if (bloqueSn) bloqueSn.hidden = true;
  if (resultadoBox) resultadoBox.hidden = true;
  if (gpsInfo) gpsInfo.textContent = "";
  if (avisoCompleta) avisoCompleta.hidden = false;
  if (formMarcaje) formMarcaje.hidden = false;
  if (btnSiguiente) btnSiguiente.hidden = true;
  if (btnTerminar) btnTerminar.hidden = false;
}

// ============================================================================
// GALERÍA DE MÚLTIPLES FOTOS (HASTA 5) Y GRABADOR DE AUDIO EN NOVEDADES
// ============================================================================

function obtenerListaFotos(tipo) {
  return tipo === "novedad" ? estadoApp.fotosNovedad : estadoApp.fotosMarcaje;
}

function establecerListaFotos(tipo, lista) {
  if (tipo === "novedad") {
    estadoApp.fotosNovedad = lista;
  } else {
    estadoApp.fotosMarcaje = lista;
  }
}

function renderizarGaleriaFotos(tipo) {
  const lista = obtenerListaFotos(tipo);
  const galeria = el(tipo === "novedad" ? "galeria-fotos-novedad" : "galeria-fotos-marcaje");
  const meta = el(tipo === "novedad" ? "meta-foto-novedad" : "meta-foto-marcaje");

  if (meta) {
    const totalKb = lista.reduce((acc, f) => acc + Number(f.tamano_kb || 0), 0);
    meta.textContent =
      lista.length > 0
        ? `${lista.length} / ${MAX_FOTOS_POR_NOVEDAD} fotografía${lista.length === 1 ? "" : "s"} adjunta${lista.length === 1 ? "" : "s"} (${totalKb} KB JPEG)`
        : `0 / ${MAX_FOTOS_POR_NOVEDAD} fotografías adjuntas`;
  }

  if (!galeria) {
    return;
  }

  galeria.innerHTML = "";
  galeria.hidden = lista.length === 0;

  for (const foto of lista) {
    const tarjeta = document.createElement("div");
    tarjeta.className = "miniatura-foto";

    const img = document.createElement("img");
    img.className = "miniatura-foto__img";
    img.src = foto.vista_previa_data_url;
    img.alt = `Fotografía de evidencia #${foto.orden}`;

    const badgeOrden = document.createElement("span");
    badgeOrden.className = "miniatura-foto__orden";
    badgeOrden.textContent = `#${foto.orden}`;

    const badgeKb = document.createElement("span");
    badgeKb.className = "miniatura-foto__kb";
    badgeKb.textContent = `${foto.tamano_kb || 1} KB`;

    const btnEliminar = document.createElement("button");
    btnEliminar.type = "button";
    btnEliminar.className = "miniatura-foto__eliminar";
    btnEliminar.setAttribute("aria-label", `Eliminar fotografía ${foto.orden}`);
    btnEliminar.textContent = "✕";
    btnEliminar.addEventListener("click", () => {
      eliminarFotoDeGaleria(tipo, foto.uuid_cliente);
    });

    tarjeta.appendChild(img);
    tarjeta.appendChild(badgeOrden);
    tarjeta.appendChild(badgeKb);
    tarjeta.appendChild(btnEliminar);
    galeria.appendChild(tarjeta);
  }
}

async function persistirFotosBorradorMarcaje() {
  if (!estadoApp.empresaId || !estadoApp.marcajeEnEdicion?.uuid_cliente) {
    return;
  }
  const primera = estadoApp.fotosMarcaje[0] || null;
  const fotosCompactas = estadoApp.fotosMarcaje.map((f) => ({
    uuid_cliente: f.uuid_cliente,
    orden: f.orden,
    evidencia_base64: f.evidencia_base64,
    evidencia_mime: f.evidencia_mime,
    tamano_kb: f.tamano_kb,
  }));
  await actualizarMarcajeLocal(estadoApp.empresaId, estadoApp.marcajeEnEdicion.uuid_cliente, {
    evidencia_base64: primera?.evidencia_base64 || null,
    evidencia_mime: primera?.evidencia_mime || null,
    fotos_borrador: fotosCompactas,
  });
}

async function eliminarFotoDeGaleria(tipo, uuidFoto) {
  const actual = obtenerListaFotos(tipo);
  const filtrada = actual
    .filter((f) => f.uuid_cliente !== uuidFoto)
    .map((f, idx) => ({ ...f, orden: idx + 1 }));
  establecerListaFotos(tipo, filtrada);
  renderizarGaleriaFotos(tipo);

  if (tipo === "marcaje") {
    await persistirFotosBorradorMarcaje();
  }
}

async function agregarArchivosFotos(archivos, tipo) {
  const listaArchivos = Array.from(archivos || []);
  if (listaArchivos.length === 0) {
    return;
  }
  const listaActual = [...obtenerListaFotos(tipo)];
  const disponibles = MAX_FOTOS_POR_NOVEDAD - listaActual.length;
  if (disponibles <= 0) {
    mostrarNotificacion(
      `Máximo ${MAX_FOTOS_POR_NOVEDAD} fotografías por novedad. Elimina una para agregar otra.`,
      "alerta"
    );
    return;
  }

  const aProcesar = listaArchivos.slice(0, disponibles);
  if (listaArchivos.length > disponibles) {
    mostrarNotificacion(
      `Se adjuntaron ${disponibles} foto(s) hasta el límite de ${MAX_FOTOS_POR_NOVEDAD}.`,
      "alerta"
    );
  }

  for (const archivo of aProcesar) {
    try {
      const comprimida = await comprimirFotoEvidencia(archivo);
      listaActual.push({
        uuid_cliente: generarUuidV4(),
        orden: listaActual.length + 1,
        evidencia_base64: comprimida.evidencia_base64,
        evidencia_mime: comprimida.evidencia_mime,
        vista_previa_data_url: comprimida.vista_previa_data_url,
        ancho: comprimida.ancho,
        alto: comprimida.alto,
        tamano_kb: comprimida.tamano_kb,
      });
    } catch (error) {
      mostrarNotificacion(error?.message || "No se pudo procesar una de las fotografías.", "error");
    }
  }

  establecerListaFotos(tipo, listaActual);
  renderizarGaleriaFotos(tipo);

  if (tipo === "marcaje") {
    if (listaActual.length >= 2 && !estadoApp.usuarioDesmarcoNovedadPunto) {
      const checkNovedad = el("check-es-novedad-punto");
      const camposExtra = el("campos-extra-novedad-punto");
      if (checkNovedad) checkNovedad.checked = true;
      if (camposExtra) camposExtra.hidden = false;
    }
    await persistirFotosBorradorMarcaje();
  }
}

function obtenerAudioEstado(tipo) {
  return tipo === "novedad" ? estadoApp.audioNovedad : estadoApp.audioMarcaje;
}

function establecerAudioEstado(tipo, valor) {
  if (tipo === "novedad") {
    estadoApp.audioNovedad = valor;
  } else {
    estadoApp.audioMarcaje = valor;
  }
}

function detenerGrabadoresActivos() {
  if (grabadorAudioMarcaje?.estaGrabando()) {
    grabadorAudioMarcaje.cancelar();
  }
  if (grabadorAudioNovedad?.estaGrabando()) {
    grabadorAudioNovedad.cancelar();
  }
}

function limpiarAudioTemporal(tipo, opciones = {}) {
  const { eliminarBorrador = false } = opciones;
  const actual = obtenerAudioEstado(tipo);
  if (actual?.urlObjeto) {
    try {
      URL.revokeObjectURL(actual.urlObjeto);
    } catch (_err) {
      // Ignorar si ya fue revocada
    }
  }
  establecerAudioEstado(tipo, null);

  const player = el(`player-audio-${tipo}`);
  if (player) {
    player.pause();
    player.removeAttribute("src");
    player.load();
  }

  actualizarUiAudio(tipo, { grabando: false, mensajeEstado: "" });

  if (
    eliminarBorrador &&
    tipo === "marcaje" &&
    estadoApp.empresaId &&
    estadoApp.marcajeEnEdicion?.uuid_cliente
  ) {
    eliminarAudioEvidencia(estadoApp.empresaId, estadoApp.marcajeEnEdicion.uuid_cliente).catch(
      () => {}
    );
  }
}

function actualizarUiAudio(tipo, opciones = {}) {
  const { grabando = false, segundos = 0, mensajeEstado = null } = opciones;
  const audioActual = obtenerAudioEstado(tipo);
  const btnGrabar = el(`btn-grabar-audio-${tipo}`);
  const btnDetener = el(`btn-detener-audio-${tipo}`);
  const tiempoEl = el(`tiempo-audio-${tipo}`);
  const previewWrap = el(`preview-audio-${tipo}-wrap`);
  const metaEl = el(`meta-audio-${tipo}`);
  const estadoEl = el(`estado-audio-${tipo}`);

  const soportado = soportaGrabacionAudio();
  if (btnGrabar) {
    btnGrabar.hidden = grabando;
    btnGrabar.disabled = !soportado;
    btnGrabar.textContent = audioActual ? "🎙 Regrabar audio" : "🎙 Grabar audio";
  }
  if (btnDetener) {
    btnDetener.hidden = !grabando;
  }
  if (tiempoEl) {
    tiempoEl.hidden = !grabando;
    tiempoEl.classList.toggle("audio-tiempo--grabando", grabando);
    tiempoEl.textContent = `${formatearDuracionAudio(segundos)} / ${formatearDuracionAudio(MAX_SEGUNDOS_AUDIO)}`;
  }
  if (previewWrap) {
    previewWrap.hidden = !audioActual || grabando;
  }
  if (metaEl && audioActual) {
    metaEl.textContent = `Audio grabado (${formatearDuracionAudio(audioActual.duracion_segundos)} · ${audioActual.tamano_kb} KB)`;
  }
  if (estadoEl) {
    if (!soportado) {
      estadoEl.hidden = false;
      estadoEl.textContent = "Este navegador no soporta grabación de audio.";
    } else if (mensajeEstado !== null) {
      estadoEl.hidden = !mensajeEstado;
      estadoEl.textContent = mensajeEstado;
    }
  }
}

function vincularControlesAudio(tipo) {
  const controlador = new ControladorGrabadorAudio({
    alTick: (seg) => {
      actualizarUiAudio(tipo, { grabando: true, segundos: seg });
    },
    alTerminar: async (resultado) => {
      const anterior = obtenerAudioEstado(tipo);
      if (anterior?.urlObjeto) {
        try {
          URL.revokeObjectURL(anterior.urlObjeto);
        } catch (_err) {
          // Ignorar
        }
      }
      const urlObjeto = URL.createObjectURL(resultado.blob);
      const registroAudio = {
        blob: resultado.blob,
        mime: resultado.mime,
        duracion_segundos: resultado.duracion_segundos,
        tamano_kb: resultado.tamano_kb,
        urlObjeto,
      };
      establecerAudioEstado(tipo, registroAudio);

      const player = el(`player-audio-${tipo}`);
      if (player) {
        player.src = urlObjeto;
      }

      actualizarUiAudio(tipo, {
        grabando: false,
        mensajeEstado: resultado.alcanzoLimite
          ? "Grabación detenida automáticamente al alcanzar el límite de 60 segundos."
          : "",
      });

      if (tipo === "marcaje") {
        if (!estadoApp.usuarioDesmarcoNovedadPunto) {
          const checkNovedad = el("check-es-novedad-punto");
          const camposExtra = el("campos-extra-novedad-punto");
          if (checkNovedad) checkNovedad.checked = true;
          if (camposExtra) camposExtra.hidden = false;
        }
        if (estadoApp.empresaId && estadoApp.marcajeEnEdicion?.uuid_cliente) {
          await guardarAudioEvidencia(
            estadoApp.empresaId,
            estadoApp.marcajeEnEdicion.uuid_cliente,
            registroAudio
          );
        }
      }
    },
    alError: (mensaje) => {
      actualizarUiAudio(tipo, { grabando: false, mensajeEstado: mensaje });
      mostrarNotificacion(mensaje, "alerta");
    },
  });

  if (tipo === "novedad") {
    grabadorAudioNovedad = controlador;
  } else {
    grabadorAudioMarcaje = controlador;
  }

  el(`btn-grabar-audio-${tipo}`)?.addEventListener("click", async () => {
    const otro = tipo === "novedad" ? grabadorAudioMarcaje : grabadorAudioNovedad;
    if (otro?.estaGrabando()) {
      otro.cancelar();
    }
    actualizarUiAudio(tipo, { grabando: true, segundos: 0, mensajeEstado: "" });
    const inicioOk = await controlador.iniciar();
    if (!inicioOk) {
      actualizarUiAudio(tipo, { grabando: false });
    }
  });

  el(`btn-detener-audio-${tipo}`)?.addEventListener("click", () => {
    controlador.detener();
  });

  el(`btn-descartar-audio-${tipo}`)?.addEventListener("click", () => {
    limpiarAudioTemporal(tipo, { eliminarBorrador: tipo === "marcaje" });
  });

  actualizarUiAudio(tipo, { grabando: false, mensajeEstado: "" });
}

function limpiarFormularioPunto() {
  if (grabadorAudioMarcaje?.estaGrabando()) {
    grabadorAudioMarcaje.cancelar();
  }
  const formMarcaje = el("form-confirmar-marcaje");
  if (formMarcaje) {
    formMarcaje.reset();
  }
  estadoApp.fotosMarcaje = [];
  renderizarGaleriaFotos("marcaje");
  limpiarAudioTemporal("marcaje", { eliminarBorrador: false });

  const camposExtra = el("campos-extra-novedad-punto");
  if (camposExtra) {
    camposExtra.hidden = true;
  }
  estadoApp.usuarioDesmarcoNovedadPunto = false;
}

function limpiarFormularioNovedad() {
  if (grabadorAudioNovedad?.estaGrabando()) {
    grabadorAudioNovedad.cancelar();
  }
  const formNovedad = el("form-novedad");
  if (formNovedad) {
    formNovedad.reset();
  }
  estadoApp.fotosNovedad = [];
  renderizarGaleriaFotos("novedad");
  limpiarAudioTemporal("novedad", { eliminarBorrador: false });
}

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

  const instalacionEsperadaId =
    estadoApp.rondaActiva?.instalacion_id ||
    (estadoApp.modo === "DISPOSITIVO" ? instalacionActiva?.id || null : null) ||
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

  if (
    !estadoApp.rondaActiva ||
    String(estadoApp.rondaActiva.instalacion_id) !== String(validacion.instalacion.id)
  ) {
    const creada = await manejarIniciarRonda(validacion.instalacion, { abrirCamara: false });
    if (!creada) {
      return;
    }
  }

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
  const guardiaId = obtenerGuardiaActivoId();

  await encolarMarcaje(
    estadoApp.empresaId,
    {
      uuid_cliente: uuidCliente,
      ejecucion_ronda_uuid_cliente: estadoApp.rondaActiva.uuid_cliente,
      guardia_id: guardiaId,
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

async function consolidarPuntoEnEdicion(opciones = {}) {
  const { permitirSinFotoObligatoria = false, forzarSinNovedad = false } = opciones;
  const marcaje = estadoApp.marcajeEnEdicion;
  if (!estadoApp.empresaId || !marcaje) {
    return true;
  }

  if (grabadorAudioMarcaje?.estaGrabando()) {
    if (forzarSinNovedad) {
      grabadorAudioMarcaje.cancelar();
      actualizarUiAudio("marcaje", { grabando: false });
    } else {
      mostrarNotificacion("Detén la grabación de audio antes de continuar.", "alerta");
      return false;
    }
  }

  const fotosLista = estadoApp.fotosMarcaje || [];
  const primeraFoto = fotosLista[0] || null;

  if (marcaje.punto.requiere_foto && fotosLista.length === 0 && !permitirSinFotoObligatoria) {
    mostrarNotificacion(
      "Este punto de control exige fotografía de evidencia obligatoria antes de continuar.",
      "alerta"
    );
    return false;
  }

  const gps = marcaje.gps || estadoApp.gpsActual || {
    latitud: null,
    longitud: null,
    precision_gps_metros: null,
  };

  const observacion = forzarSinNovedad
    ? ""
    : el("input-observacion-marcaje")?.value?.trim() || "";
  const audioCapturado = forzarSinNovedad ? null : estadoApp.audioMarcaje;
  const checkNovedad = forzarSinNovedad
    ? false
    : Boolean(el("check-es-novedad-punto")?.checked);
  const sinNovedad = Boolean(forzarSinNovedad && !checkNovedad);
  const categoria = el("select-categoria-punto")?.value || "INCIDENCIA_OPERATIVA";
  const severidad = el("select-severidad-punto")?.value || "MEDIA";

  await actualizarMarcajeLocal(
    estadoApp.empresaId,
    marcaje.uuid_cliente,
    {
      observacion,
      sin_novedad: sinNovedad,
      evidencia_base64: primeraFoto?.evidencia_base64 || null,
      evidencia_mime: primeraFoto?.evidencia_mime || null,
      latitud: gps.latitud,
      longitud: gps.longitud,
      precision_gps_metros: gps.precision_gps_metros,
    },
    { confirmarParaEnvio: true }
  );

  if (checkNovedad) {
    const fotosPayload = fotosLista.map((foto, idx) => ({
      uuid_cliente: foto.uuid_cliente,
      orden: idx + 1,
      evidencia_base64: foto.evidencia_base64,
      evidencia_mime: foto.evidencia_mime,
    }));

    const descripcionNovedad =
      observacion ||
      (audioCapturado
        ? `Nota de audio registrada en ${marcaje.punto.nombre}.`
        : `Evidencia fotográfica registrada en ${marcaje.punto.nombre}.`);

    await encolarNovedad(estadoApp.empresaId, {
      uuid_cliente: generarUuidV4(),
      ejecucion_ronda_uuid_cliente: estadoApp.rondaActiva?.uuid_cliente || null,
      guardia_id: obtenerGuardiaActivoId(),
      registro_ronda_uuid_cliente: marcaje.uuid_cliente,
      turno_id: marcaje.turno_id,
      instalacion_id: marcaje.instalacion.id,
      categoria,
      severidad,
      titulo: `Novedad en ${marcaje.punto.nombre}`.slice(0, 120),
      descripcion: descripcionNovedad,
      latitud: gps.latitud,
      longitud: gps.longitud,
      fotos: fotosPayload,
      audio_blob: audioCapturado?.blob || null,
      audio_mime: audioCapturado?.mime || null,
      audio_duracion_segundos: audioCapturado?.duracion_segundos || 0,
      registrado_en_dispositivo: new Date().toISOString(),
    });
  }

  // Limpiar audio borrador asociado al UUID del marcaje (si había)
  eliminarAudioEvidencia(estadoApp.empresaId, marcaje.uuid_cliente).catch(() => {});

  estadoApp.ultimoMarcajeUuid = marcaje.uuid_cliente;
  estadoApp.ultimoMarcajeInstalacionId = String(marcaje.instalacion.id);
  estadoApp.ultimoMarcajeTurnoId = marcaje.turno_id ? String(marcaje.turno_id) : null;
  estadoApp.marcajeEnEdicion = null;

  if (estadoApp.rondaActiva) {
    if (Array.isArray(estadoApp.rondaActiva.marcajes_ronda)) {
      estadoApp.rondaActiva.marcajes_ronda = estadoApp.rondaActiva.marcajes_ronda.map((m) =>
        m.uuid_cliente === marcaje.uuid_cliente ? { ...m, sin_novedad: sinNovedad } : m
      );
    }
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
 * Acción rápida "S/N — Sin novedad": guarda el marcaje con `sin_novedad: true`
 * en IndexedDB y avanza de inmediato al siguiente punto (reactivando cámara)
 * o muestra "Terminar ronda" si era el último punto.
 */
async function manejarMarcarSinNovedad() {
  const marcaje = estadoApp.marcajeEnEdicion;
  if (!marcaje) {
    return;
  }
  const eraUltimo = Boolean(marcaje.ronda_completa || rondaEstaCompleta(estadoApp.rondaActiva));
  const nombrePunto = marcaje.punto?.nombre || "Punto";

  const consolidado = await consolidarPuntoEnEdicion({ forzarSinNovedad: true });
  if (!consolidado) {
    return;
  }

  if (navigator.onLine) {
    ejecutarSincronizacionManual(true).catch(() => {});
  }

  if (eraUltimo) {
    await ocultarCamaraQr();
    mostrarEstadoRondaCompletaSinEdicion();
    mostrarNotificacion(
      `${nombrePunto} registrado S/N. ¡Ronda completa! Presiona Terminar ronda.`,
      "exito"
    );
  } else {
    mostrarNotificacion(`${nombrePunto} registrado S/N. Escanea el siguiente punto.`, "exito");
    await activarCamaraQr();
  }
}

async function manejarSiguientePunto(evento) {
  evento.preventDefault();

  if (estadoApp.marcajeEnEdicion?.ronda_completa || rondaEstaCompleta(estadoApp.rondaActiva)) {
    await manejarTerminarRondaDesdePaso();
    return;
  }

  const consolidado = await consolidarPuntoEnEdicion();
  if (!consolidado) {
    return;
  }

  if (navigator.onLine) {
    ejecutarSincronizacionManual(true).catch(() => {});
  }

  await activarCamaraQr();
}

async function manejarTerminarRondaDesdePaso() {
  const consolidado = await consolidarPuntoEnEdicion();
  if (!consolidado) {
    return;
  }
  await cerrarRondaActiva({ pedirConfirmacion: false });
}

async function manejarGuardarNovedad(evento) {
  evento.preventDefault();

  if (!estadoApp.empresaId) {
    mostrarNotificacion("No hay empresa activa en este dispositivo.", "error");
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

  if (estadoApp.modo === "DISPOSITIVO" && !obtenerGuardiaActivoId()) {
    mostrarNotificacion(
      "Primero inicia una ronda con tu PIN para reportar una novedad.",
      "alerta"
    );
    abrirModalPin();
    return;
  }

  const turno = obtenerTurnoActivo();
  const instalacion = obtenerInstalacionActiva();
  if (!instalacion) {
    mostrarNotificacion("Debes tener una instalación activa para reportar novedades.", "alerta");
    return;
  }

  if (grabadorAudioNovedad?.estaGrabando()) {
    mostrarNotificacion("Detén la grabación de audio antes de guardar la novedad.", "alerta");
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

  const fotosPayload = (estadoApp.fotosNovedad || []).map((foto, idx) => ({
    uuid_cliente: foto.uuid_cliente,
    orden: idx + 1,
    evidencia_base64: foto.evidencia_base64,
    evidencia_mime: foto.evidencia_mime,
  }));

  await encolarNovedad(estadoApp.empresaId, {
    uuid_cliente: generarUuidV4(),
    ejecucion_ronda_uuid_cliente: estadoApp.rondaActiva?.uuid_cliente || null,
    guardia_id: obtenerGuardiaActivoId(),
    turno_id: turnoIdNovedad,
    instalacion_id: instalacion.id,
    registro_ronda_uuid_cliente: registroRondaRelacionado,
    categoria,
    severidad,
    titulo,
    descripcion,
    latitud: gps.latitud,
    longitud: gps.longitud,
    fotos: fotosPayload,
    audio_blob: estadoApp.audioNovedad?.blob || null,
    audio_mime: estadoApp.audioNovedad?.mime || null,
    audio_duracion_segundos: estadoApp.audioNovedad?.duracion_segundos || 0,
    registrado_en_dispositivo: new Date().toISOString(),
  });

  limpiarFormularioNovedad();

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

// ============================================================================
// SINCRONIZACIÓN, PRECARGA Y VINCULACIÓN DE DISPOSITIVO
// ============================================================================

async function ejecutarSincronizacionManual(silenciosoSiAlDia = false) {
  if (!estadoApp.empresaId || estadoApp.sincronizando) {
    return;
  }
  estadoApp.sincronizando = true;
  await actualizarIndicadorRedYPendientes();

  try {
    const resultado = await sincronizarPendientes(estadoApp.empresaId, {
      tokenDispositivo: obtenerTokenDispositivoActual(),
      dispositivoId: obtenerDispositivoIdActual(),
    });

    if (resultado.estado === "SINCRONIZADO") {
      actualizarBannerEstadoDispositivo(null);
      mostrarNotificacion(
        resultado.mensaje,
        resultado.rechazados > 0 ? "alerta" : "exito"
      );
    } else if (resultado.estado === "DISPOSITIVO_REVOCADO") {
      actualizarBannerEstadoDispositivo({
        status: 401,
        codigo: "DISPOSITIVO_REVOCADO",
        mensaje: resultado.mensaje,
      });
      mostrarNotificacion(resultado.mensaje, "error");
    } else if (resultado.estado === "CONTRATO_BLOQUEADO") {
      actualizarBannerEstadoDispositivo({
        status: 403,
        codigo: "CONTRATO_BLOQUEADO",
        mensaje: resultado.mensaje,
      });
      mostrarNotificacion(resultado.mensaje, "error");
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

async function cargarPrecargaInicial(anunciar = false) {
  const empresaDesdeDom = document.body?.dataset?.empresaId?.trim() || null;
  const empresaCandidata =
    estadoApp.empresaId ||
    estadoApp.configDispositivo?.empresa?.id ||
    empresaDesdeDom ||
    obtenerUltimaEmpresaActiva();

  try {
    const resultado = await precargarDatosMovil(
      empresaCandidata,
      obtenerTokenDispositivoActual()
    );
    estadoApp.empresaId = resultado.empresaId;
    estadoApp.precarga = resultado.datos;
    estadoApp.actualizadoEn = resultado.actualizado_en;

    if (resultado.alertaServidor) {
      actualizarBannerEstadoDispositivo(resultado.alertaServidor);
    } else if (resultado.origen === "SERVIDOR") {
      actualizarBannerEstadoDispositivo(null);
    }

    estadoApp.rondaActiva = await obtenerRondaActiva(estadoApp.empresaId);
    if (estadoApp.rondaActiva) {
      if (estadoApp.rondaActiva.instalacion_id) {
        estadoApp.instalacionSeleccionadaId = String(estadoApp.rondaActiva.instalacion_id);
      }
      if (estadoApp.rondaActiva.guardia_id) {
        estadoApp.guardiaActivo = {
          id: String(estadoApp.rondaActiva.guardia_id),
          nombre_completo: String(estadoApp.rondaActiva.guardia_nombre || "Guardia"),
        };
      }
    }

    if (estadoApp.rondaActiva?.punto_en_edicion?.uuid_cliente) {
      const puntoPendiente = estadoApp.rondaActiva.punto_en_edicion;
      const itemCola = await obtenerItemCola(estadoApp.empresaId, puntoPendiente.uuid_cliente);
      if (itemCola && itemCola.estado_envio === "BORRADOR") {
        estadoApp.marcajeEnEdicion = puntoPendiente;
        if (Array.isArray(itemCola.fotos_borrador) && itemCola.fotos_borrador.length > 0) {
          estadoApp.fotosMarcaje = itemCola.fotos_borrador.map((f, idx) => {
            const mime = f.evidencia_mime || "image/jpeg";
            return {
              uuid_cliente: f.uuid_cliente || generarUuidV4(),
              orden: idx + 1,
              evidencia_base64: f.evidencia_base64,
              evidencia_mime: mime,
              vista_previa_data_url: `data:${mime};base64,${f.evidencia_base64}`,
              tamano_kb: f.tamano_kb || Math.max(1, Math.round((f.evidencia_base64.length * 3) / 4096)),
            };
          });
        } else if (itemCola.payload?.evidencia_base64) {
          const mime = itemCola.payload.evidencia_mime || "image/jpeg";
          estadoApp.fotosMarcaje = [
            {
              uuid_cliente: generarUuidV4(),
              orden: 1,
              evidencia_base64: itemCola.payload.evidencia_base64,
              evidencia_mime: mime,
              vista_previa_data_url: `data:${mime};base64,${itemCola.payload.evidencia_base64}`,
              tamano_kb: Math.max(
                1,
                Math.round((itemCola.payload.evidencia_base64.length * 3) / 4096)
              ),
            },
          ];
        } else {
          estadoApp.fotosMarcaje = [];
        }
        renderizarGaleriaFotos("marcaje");

        const audioBorrador = await obtenerAudioEvidencia(
          estadoApp.empresaId,
          puntoPendiente.uuid_cliente
        );
        if (audioBorrador?.blob) {
          const urlObjeto = URL.createObjectURL(audioBorrador.blob);
          estadoApp.audioMarcaje = {
            blob: audioBorrador.blob,
            mime: audioBorrador.mime,
            duracion_segundos: audioBorrador.duracion_segundos || 0,
            tamano_kb: audioBorrador.tamano_kb || 1,
            urlObjeto,
          };
          const player = el("player-audio-marcaje");
          if (player) {
            player.src = urlObjeto;
          }
          actualizarUiAudio("marcaje", { grabando: false });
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
      if (resultado.alertaServidor) {
        mostrarNotificacion(resultado.alertaServidor.mensaje, "error");
      } else {
        mostrarNotificacion(
          resultado.origen === "SERVIDOR"
            ? "Datos actualizados correctamente desde el servidor."
            : "Operando con datos locales sin conexión.",
          resultado.origen === "SERVIDOR" ? "exito" : "alerta"
        );
      }
    }
  } catch (error) {
    if (error?.status === 401 || error?.status === 403) {
      actualizarBannerEstadoDispositivo({
        status: error.status,
        codigo: error.codigo || (error.status === 401 ? "DISPOSITIVO_REVOCADO" : "CONTRATO_BLOQUEADO"),
        mensaje: error.message,
      });
    }
    mostrarNotificacion(error?.message || "No se pudieron cargar los datos.", "error");
    await renderizarVistaRonda();
    await actualizarIndicadorRedYPendientes();
  }
}

async function manejarVincularDispositivo(evento) {
  evento.preventDefault();
  const inputCodigo = el("input-codigo-vinculacion");
  const inputNombre = el("input-nombre-dispositivo");
  const errorBox = el("error-vinculacion");
  const boton = el("btn-vincular-dispositivo");

  if (errorBox) {
    errorBox.hidden = true;
    errorBox.textContent = "";
  }

  const codigo = inputCodigo?.value?.trim() || "";
  const nombreDispositivo = inputNombre?.value?.trim() || "";

  if (!codigo) {
    if (errorBox) {
      errorBox.textContent = "Ingresa el código de vinculación entregado por tu supervisor.";
      errorBox.hidden = false;
    }
    inputCodigo?.focus();
    return;
  }

  if (boton) {
    boton.disabled = true;
    boton.textContent = "Vinculando...";
  }

  try {
    const respuesta = await vincularDispositivo({
      codigoVinculacion: codigo,
      nombreDispositivo,
    });

    const configGuardada = await guardarConfigDispositivo(respuesta);
    estadoApp.modo = "DISPOSITIVO";
    estadoApp.configDispositivo = configGuardada;
    estadoApp.empresaId = configGuardada.empresa.id;
    estadoApp.instalacionSeleccionadaId = configGuardada.instalacion.id;
    estadoApp.alertaServidor = null;

    if (inputCodigo) inputCodigo.value = "";
    if (inputNombre) inputNombre.value = "";

    actualizarBannerEstadoDispositivo(null);
    mostrarPantallaPrincipal("OPERATIVO");
    await cargarPrecargaInicial(false);
    mostrarNotificacion(
      `Dispositivo vinculado a ${configGuardada.instalacion.nombre}.`,
      "exito"
    );
  } catch (error) {
    if (errorBox) {
      errorBox.textContent = error?.message || "No se pudo vincular el dispositivo.";
      errorBox.hidden = false;
    }
  } finally {
    if (boton) {
      boton.disabled = false;
      boton.textContent = "Vincular dispositivo";
    }
  }
}

async function manejarDesvincularDispositivo() {
  const pendientes = estadoApp.empresaId
    ? await contarPendientes(estadoApp.empresaId)
    : 0;

  const mensaje =
    pendientes > 0
      ? `Hay ${pendientes} registro(s) sin sincronizar en este teléfono. Si desvinculas el dispositivo ahora, esos registros locales se perderán. ¿Deseas desvincular de todas formas?`
      : "¿Deseas desvincular este teléfono de la instalación? Necesitarás un nuevo código del supervisor para volver a vincularlo.";

  if (!window.confirm(mensaje)) {
    return;
  }

  detenerGrabadoresActivos();
  if (lectorQr?.estaActivo()) {
    await lectorQr.detener();
  }
  cerrarModalPin();

  await limpiarDatosLocales(estadoApp.empresaId, { incluirDispositivo: true });

  estadoApp.configDispositivo = null;
  estadoApp.alertaServidor = null;
  estadoApp.empresaId = null;
  estadoApp.precarga = null;
  estadoApp.actualizadoEn = null;
  estadoApp.guardiaActivo = null;
  estadoApp.rondaActiva = null;
  estadoApp.marcajeEnEdicion = null;
  estadoApp.fotosMarcaje = [];
  estadoApp.fotosNovedad = [];
  limpiarAudioTemporal("marcaje", { eliminarBorrador: false });
  limpiarAudioTemporal("novedad", { eliminarBorrador: false });
  estadoApp.gpsActual = null;
  estadoApp.instalacionSeleccionadaId = null;
  estadoApp.turnoSeleccionadoId = null;

  actualizarCronometroUi();
  actualizarBannerEstadoDispositivo(null);
  mostrarPantallaPrincipal("VINCULACION");
  mostrarNotificacion("Dispositivo desvinculado. Ingresa un nuevo código para vincular.", "info");
}

/**
 * Cierre de sesión retrocompatible para modo USUARIO (cuando no se usa token de dispositivo).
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

  await limpiarDatosLocales(estadoApp.empresaId, { incluirDispositivo: false });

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
    // Continuar offline
  }
  window.location.href = "/pwa/";
}

/**
 * Lee y limpia inmediatamente `?vincular=<CODIGO>` de la barra de direcciones.
 * @returns {string}
 */
function consumirCodigoVinculacionUrl() {
  try {
    const params = new URLSearchParams(window.location.search);
    const codigo = (params.get("vincular") || "").trim().toUpperCase();
    if (params.has("vincular")) {
      params.delete("vincular");
      const queryRestante = params.toString();
      const nuevaUrl = `${window.location.pathname}${queryRestante ? `?${queryRestante}` : ""}${window.location.hash || ""}`;
      window.history.replaceState({}, document.title, nuevaUrl);
    }
    return codigo;
  } catch (_err) {
    return "";
  }
}

/**
 * Conecta todos los eventos de la interfaz móvil.
 */
function vincularEventosInterfaz() {
  // Formulario de vinculación única
  el("form-vincular-dispositivo")?.addEventListener("submit", manejarVincularDispositivo);

  el("input-codigo-vinculacion")?.addEventListener("input", (ev) => {
    const limpio = ev.target.value.toUpperCase().replace(/[^A-Z0-9-]/g, "");
    ev.target.value = limpio;
  });

  // Teclado numérico táctil de PIN
  document.querySelectorAll("[data-pin-digito]").forEach((boton) => {
    boton.addEventListener("click", () => {
      const digito = boton.getAttribute("data-pin-digito");
      if (digito !== null) {
        procesarDigitoPin(digito);
      }
    });
  });

  el("btn-pin-borrar")?.addEventListener("click", () => {
    borrarDigitoPin();
  });

  el("btn-pin-cancelar")?.addEventListener("click", () => {
    cerrarModalPin();
  });

  // Soporte de teclado físico cuando el modal de PIN está abierto
  document.addEventListener("keydown", (ev) => {
    if (!modalPinAbierto) {
      return;
    }
    if (ev.key >= "0" && ev.key <= "9") {
      ev.preventDefault();
      procesarDigitoPin(ev.key);
    } else if (ev.key === "Backspace") {
      ev.preventDefault();
      borrarDigitoPin();
    } else if (ev.key === "Escape") {
      ev.preventDefault();
      cerrarModalPin();
    }
  });

  // Tabs de navegación inferior
  document.querySelectorAll("[data-tab]").forEach((boton) => {
    boton.addEventListener("click", () => {
      const destino = boton.getAttribute("data-tab");
      if (destino) {
        cambiarVista(destino);
      }
    });
  });

  // Botones de ciclo de ronda (Iniciar / Escanear / Terminar)
  el("btn-iniciar-ronda")?.addEventListener("click", () => {
    if (estadoApp.modo === "DISPOSITIVO") {
      abrirModalPin();
    } else {
      manejarIniciarRonda();
    }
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

  // Selector retrocompatible (solo modo USUARIO)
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

  // Botones de sincronización, actualización y desvinculación
  el("btn-sincronizar-manual")?.addEventListener("click", () => {
    ejecutarSincronizacionManual(false);
  });

  el("btn-actualizar-precarga")?.addEventListener("click", () => {
    cargarPrecargaInicial(true);
  });

  el("btn-desvincular-dispositivo")?.addEventListener("click", () => {
    manejarDesvincularDispositivo();
  });

  el("btn-reconfigurar-dispositivo")?.addEventListener("click", () => {
    manejarDesvincularDispositivo();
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

  // Ingreso de contingencia QR
  el("form-qr-manual")?.addEventListener("submit", (ev) => {
    ev.preventDefault();
    const input = el("input-qr-manual");
    if (input?.value) {
      procesarQrLeido(input.value);
    }
  });

  // Botón rápido S/N (Sin novedad)
  el("btn-sin-novedad")?.addEventListener("click", () => {
    manejarMarcarSinNovedad();
  });

  // Fotos múltiples de evidencia en marcaje (compresión <canvas> 800px JPEG 0.7)
  el("input-foto-marcaje")?.addEventListener("change", async (ev) => {
    const archivos = ev.target.files;
    if (!archivos || archivos.length === 0) {
      return;
    }
    await agregarArchivosFotos(archivos, "marcaje");
    ev.target.value = "";
  });

  el("input-observacion-marcaje")?.addEventListener("input", (ev) => {
    const texto = ev.target.value?.trim() || "";
    const checkNovedad = el("check-es-novedad-punto");
    const camposExtra = el("campos-extra-novedad-punto");
    if (texto.length > 0 && !estadoApp.usuarioDesmarcoNovedadPunto) {
      if (checkNovedad) checkNovedad.checked = true;
      if (camposExtra) camposExtra.hidden = false;
    } else if (
      texto.length === 0 &&
      estadoApp.fotosMarcaje.length < 2 &&
      !estadoApp.audioMarcaje &&
      !estadoApp.usuarioDesmarcoNovedadPunto
    ) {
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

  el("form-confirmar-marcaje")?.addEventListener("submit", manejarSiguientePunto);

  el("btn-terminar-ronda-paso")?.addEventListener("click", () => {
    manejarTerminarRondaDesdePaso();
  });

  // Fotos múltiples de evidencia en novedad
  el("input-foto-novedad")?.addEventListener("change", async (ev) => {
    const archivos = ev.target.files;
    if (!archivos || archivos.length === 0) {
      return;
    }
    await agregarArchivosFotos(archivos, "novedad");
    ev.target.value = "";
  });

  // Controles de grabación de audio (MediaRecorder) para marcaje y novedad
  vincularControlesAudio("marcaje");
  vincularControlesAudio("novedad");

  el("form-novedad")?.addEventListener("submit", manejarGuardarNovedad);
}

/**
 * Punto de entrada de la PWA CentriQ Guardia.
 */
async function iniciarAplicacion() {
  const codigoUrl = consumirCodigoVinculacionUrl();

  await registrarServiceWorker();
  vincularEventosInterfaz();

  iniciarObservadorRed({
    obtenerEmpresaId: () => estadoApp.empresaId,
    obtenerTokenDispositivo: () => obtenerTokenDispositivoActual(),
    obtenerDispositivoId: () => obtenerDispositivoIdActual(),
    alCambiarRed: async (enLinea) => {
      await actualizarIndicadorRedYPendientes();
      if (estadoApp.configDispositivo || estadoApp.empresaId) {
        mostrarNotificacion(
          enLinea
            ? "Conexión recuperada. Verificando registros pendientes..."
            : "Sin conexión. Modo Offline-First activo.",
          enLinea ? "exito" : "alerta"
        );
      }
    },
    alTerminarSincronizacion: async (resultado) => {
      await actualizarIndicadorRedYPendientes();
      if (resultado.estado === "SINCRONIZADO") {
        actualizarBannerEstadoDispositivo(null);
        mostrarNotificacion(
          resultado.mensaje,
          resultado.rechazados > 0 ? "alerta" : "exito"
        );
        if (estadoApp.vistaActiva === "ronda") {
          await renderizarVistaRonda();
        } else if (estadoApp.vistaActiva === "cola") {
          await renderizarVistaCola();
        }
      } else if (resultado.estado === "DISPOSITIVO_REVOCADO") {
        actualizarBannerEstadoDispositivo({
          status: 401,
          codigo: "DISPOSITIVO_REVOCADO",
          mensaje: resultado.mensaje,
        });
        mostrarNotificacion(resultado.mensaje, "error");
      } else if (resultado.estado === "CONTRATO_BLOQUEADO") {
        actualizarBannerEstadoDispositivo({
          status: 403,
          codigo: "CONTRATO_BLOQUEADO",
          mensaje: resultado.mensaje,
        });
        mostrarNotificacion(resultado.mensaje, "error");
      }
    },
  });

  const configDispositivo = await obtenerConfigDispositivo();

  if (configDispositivo && configDispositivo.token_dispositivo) {
    estadoApp.modo = "DISPOSITIVO";
    estadoApp.configDispositivo = configDispositivo;
    estadoApp.empresaId = configDispositivo.empresa.id;
    estadoApp.instalacionSeleccionadaId = configDispositivo.instalacion.id;
    mostrarPantallaPrincipal("OPERATIVO");
    await actualizarIndicadorRedYPendientes();
    await cargarPrecargaInicial(false);

    if (navigator.onLine && estadoApp.empresaId) {
      const pendientes = await contarPendientes(estadoApp.empresaId);
      if (pendientes > 0) {
        await ejecutarSincronizacionManual(true);
      }
    }
    return;
  }

  // Si no hay dispositivo vinculado y llegó con ?vincular=<CODIGO>, mostrar pantalla de vinculación
  const empresaUsuarioDom = document.body?.dataset?.empresaId?.trim() || "";
  if (!codigoUrl && empresaUsuarioDom) {
    // Retrocompatibilidad si existe sesión web autenticada de usuario
    estadoApp.modo = "USUARIO";
    estadoApp.empresaId = empresaUsuarioDom;
    mostrarPantallaPrincipal("OPERATIVO");
    await actualizarIndicadorRedYPendientes();
    await cargarPrecargaInicial(false);
    return;
  }

  // Pantalla inicial de vinculación única
  estadoApp.modo = "DISPOSITIVO";
  mostrarPantallaPrincipal("VINCULACION");
  if (codigoUrl) {
    const inputCodigo = el("input-codigo-vinculacion");
    if (inputCodigo) {
      inputCodigo.value = codigoUrl;
    }
    mostrarNotificacion("Código de vinculación detectado. Presiona Vincular dispositivo.", "info");
  }
}

document.addEventListener("DOMContentLoaded", iniciarAplicacion);

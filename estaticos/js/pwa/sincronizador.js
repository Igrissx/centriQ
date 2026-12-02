/**
 * Módulo de sincronización Offline-First de CentriQ Guardia (Contrato v2.0).
 *
 * Respeta estrictamente `aplicaciones/rondas/contratos_api.py`:
 * - POST /api/v1/movil/dispositivo/vincular/
 * - GET  /api/v1/movil/precarga/          (cabecera X-Dispositivo-Token)
 * - POST /api/v1/movil/sincronizar/       (cabecera X-Dispositivo-Token)
 */

import {
  eliminarPendientesConfirmados,
  guardarPrecarga,
  listarPendientes,
  marcarPendienteRechazado,
  obtenerAudioEvidencia,
  obtenerOGenerarDispositivoId,
  obtenerPrecarga,
} from "./base_datos_local.js?v=12";
import { blobABase64, normalizarMimeAudio } from "./grabador_audio.js?v=12";

export const URL_VINCULAR_DISPOSITIVO = "/api/v1/movil/dispositivo/vincular/";
export const URL_PRECARGA = "/api/v1/movil/precarga/";
export const URL_SINCRONIZAR = "/api/v1/movil/sincronizar/";
export const CABECERA_TOKEN_DISPOSITIVO = "X-Dispositivo-Token";

let sincronizacionEnCurso = false;

/**
 * Lee una cookie del documento por nombre (usado para obtener `csrftoken`).
 * @param {string} nombre
 * @returns {string | null}
 */
function leerCookie(nombre) {
  if (typeof document === "undefined" || !document.cookie) {
    return null;
  }
  const cookies = document.cookie.split(";");
  for (const par of cookies) {
    const [clave, ...resto] = par.trim().split("=");
    if (clave === nombre) {
      return decodeURIComponent(resto.join("="));
    }
  }
  return null;
}

/**
 * Construye los encabezados HTTP usando `X-Dispositivo-Token` (modo dispositivo)
 * o manteniendo retrocompatibilidad con JWT / SessionAuthentication.
 * @param {boolean} [incluirJson]
 * @param {string | null} [tokenDispositivo]
 * @returns {Record<string, string>}
 */
function construirEncabezados(incluirJson = false, tokenDispositivo = null) {
  const encabezados = {
    Accept: "application/json",
  };
  if (incluirJson) {
    encabezados["Content-Type"] = "application/json";
  }

  const tokenLimpio = String(tokenDispositivo || "").trim();
  if (tokenLimpio) {
    encabezados[CABECERA_TOKEN_DISPOSITIVO] = tokenLimpio;
  } else {
    try {
      const tokenJwt =
        sessionStorage.getItem("centriq_access_token") ||
        localStorage.getItem("centriq_access_token");
      if (tokenJwt) {
        encabezados.Authorization = `Bearer ${tokenJwt}`;
      }
    } catch (_err) {
      // Continuar con autenticación por cookie de sesión
    }
  }

  const csrf = leerCookie("csrftoken");
  if (csrf) {
    encabezados["X-CSRFToken"] = csrf;
  }

  return encabezados;
}

/**
 * Canjea un código de vinculación de un solo uso (`XXXX-XXXX`) por un `token_dispositivo`
 * persistente en `POST /api/v1/movil/dispositivo/vincular/`.
 *
 * @param {{codigoVinculacion: string, nombreDispositivo?: string}} parametros
 * @returns {Promise<{
 *   dispositivo: {id: string, nombre_dispositivo: string, vinculado_en: string},
 *   token_dispositivo: string,
 *   empresa: {id: string, nombre: string, zona_horaria: string, sal_pin: string},
 *   instalacion: {id: string, codigo: string, nombre: string, direccion: string}
 * }>}
 */
export async function vincularDispositivo({ codigoVinculacion, nombreDispositivo = "" }) {
  if (!navigator.onLine) {
    const err = new Error("Necesitas conexión a internet para vincular este dispositivo por primera vez.");
    err.status = 0;
    throw err;
  }

  const codigoLimpio = String(codigoVinculacion || "").trim().toUpperCase();
  if (!codigoLimpio) {
    const err = new Error("Ingresa el código de vinculación entregado por tu supervisor.");
    err.status = 400;
    throw err;
  }

  const cuerpo = {
    codigo_vinculacion: codigoLimpio,
  };
  const nombreLimpio = String(nombreDispositivo || "").trim();
  if (nombreLimpio) {
    cuerpo.nombre_dispositivo = nombreLimpio;
  }

  const respuesta = await fetch(URL_VINCULAR_DISPOSITIVO, {
    method: "POST",
    headers: construirEncabezados(true, null),
    credentials: "same-origin",
    cache: "no-store",
    body: JSON.stringify(cuerpo),
  });

  if (!respuesta.ok) {
    const detalle = await extraerMensajeError(respuesta);
    const err = new Error(
      detalle ||
        (respuesta.status === 429
          ? "Demasiados intentos de vinculación. Espera un momento antes de reintentar."
          : `No se pudo vincular el dispositivo (HTTP ${respuesta.status}).`)
    );
    err.status = respuesta.status;
    throw err;
  }

  const datos = await respuesta.json();
  if (!datos?.token_dispositivo || !datos?.empresa?.id || !datos?.instalacion?.id) {
    const err = new Error("La respuesta de vinculación del servidor está incompleta.");
    err.status = 500;
    throw err;
  }
  return datos;
}

/**
 * Descarga la precarga de instalación, puntos (`hash_qr_esperado`), turnos y catálogo
 * de guardias (`{id, nombre_completo, pin_hash}`) desde `GET /api/v1/movil/precarga/`.
 * Si no hay conexión o el servidor devuelve 401/403 pero existe precarga local,
 * conserva los datos locales y reporta `alertaServidor` para notificar en pantalla.
 *
 * @param {string | null} [empresaIdConocida]
 * @param {string | null} [tokenDispositivo]
 * @returns {Promise<{
 *   origen: "SERVIDOR" | "LOCAL",
 *   empresaId: string,
 *   datos: object,
 *   actualizado_en: string,
 *   alertaServidor?: {status: number, codigo: "DISPOSITIVO_REVOCADO" | "CONTRATO_BLOQUEADO", mensaje: string} | null
 * }>}
 */
export async function precargarDatosMovil(empresaIdConocida = null, tokenDispositivo = null) {
  if (navigator.onLine) {
    try {
      const respuesta = await fetch(URL_PRECARGA, {
        method: "GET",
        headers: construirEncabezados(false, tokenDispositivo),
        credentials: "same-origin",
        cache: "no-store",
      });

      if (respuesta.status === 401 || respuesta.status === 403) {
        const detalle = await extraerMensajeError(respuesta);
        const esRevocado = respuesta.status === 401;
        const mensaje =
          detalle ||
          (esRevocado
            ? "Este dispositivo fue revocado o perdió autorización. Contacta a tu supervisor."
            : "Operación bloqueada: el contrato de la empresa se encuentra suspendido o vencido.");

        if (empresaIdConocida) {
          const local = await obtenerPrecarga(empresaIdConocida);
          if (local) {
            return {
              origen: "LOCAL",
              empresaId: empresaIdConocida,
              datos: local.datos,
              actualizado_en: local.actualizado_en,
              alertaServidor: {
                status: respuesta.status,
                codigo: esRevocado ? "DISPOSITIVO_REVOCADO" : "CONTRATO_BLOQUEADO",
                mensaje,
              },
            };
          }
        }

        const err = new Error(mensaje);
        err.status = respuesta.status;
        err.codigo = esRevocado ? "DISPOSITIVO_REVOCADO" : "CONTRATO_BLOQUEADO";
        throw err;
      }

      if (!respuesta.ok) {
        throw new Error(`Error al precargar datos (HTTP ${respuesta.status}).`);
      }

      const datos = await respuesta.json();
      const empresaId = String(datos?.empresa?.id || empresaIdConocida || "").trim();
      if (!empresaId) {
        throw new Error("La respuesta de precarga no contiene empresa.id.");
      }

      await guardarPrecarga(empresaId, datos);

      return {
        origen: "SERVIDOR",
        empresaId,
        datos,
        actualizado_en: datos.generado_en || new Date().toISOString(),
        alertaServidor: null,
      };
    } catch (errorRed) {
      if (errorRed?.status === 401 || errorRed?.status === 403) {
        throw errorRed;
      }
      if (empresaIdConocida) {
        const local = await obtenerPrecarga(empresaIdConocida);
        if (local) {
          return {
            origen: "LOCAL",
            empresaId: empresaIdConocida,
            datos: local.datos,
            actualizado_en: local.actualizado_en,
            alertaServidor: null,
          };
        }
      }
      throw errorRed;
    }
  }

  // Modo estrictamente sin conexión
  if (empresaIdConocida) {
    const local = await obtenerPrecarga(empresaIdConocida);
    if (local) {
      return {
        origen: "LOCAL",
        empresaId: empresaIdConocida,
        datos: local.datos,
        actualizado_en: local.actualizado_en,
        alertaServidor: null,
      };
    }
  }

  throw new Error(
    "Sin conexión y sin precarga local disponible. Conéctate brevemente para descargar los datos de la instalación."
  );
}

/**
 * Envía en lote todas las rondas, marcajes y novedades pendientes a `POST /api/v1/movil/sincronizar/`
 * respetando exactamente `PeticionSincronizarMovil` de `aplicaciones/rondas/contratos_api.py`.
 * Ante 401 (dispositivo revocado) o 403 (contrato suspendido) preserva intactos los datos locales.
 *
 * @param {string} empresaId
 * @param {{tokenDispositivo?: string | null, dispositivoId?: string | null}} [opciones]
 * @returns {Promise<{
 *   estado: "SINCRONIZADO" | "AL_DIA" | "SIN_CONEXION" | "OCUPADO" | "DISPOSITIVO_REVOCADO" | "CONTRATO_BLOQUEADO" | "ERROR",
 *   status?: number,
 *   creados: number,
 *   duplicados: number,
 *   rechazados: number,
 *   pendientesRestantes: number,
 *   mensaje: string
 * }>}
 */
export async function sincronizarPendientes(empresaId, opciones = {}) {
  const { tokenDispositivo = null, dispositivoId = null } = opciones;

  if (!empresaId) {
    return {
      estado: "ERROR",
      creados: 0,
      duplicados: 0,
      rechazados: 0,
      pendientesRestantes: 0,
      mensaje: "No hay empresa activa para sincronizar.",
    };
  }

  if (sincronizacionEnCurso) {
    const colaActual = await listarPendientes(empresaId, { soloPendientes: true });
    return {
      estado: "OCUPADO",
      creados: 0,
      duplicados: 0,
      rechazados: 0,
      pendientesRestantes: colaActual.totalPendientes,
      mensaje: "Ya existe una sincronización en curso.",
    };
  }

  const cola = await listarPendientes(empresaId, { soloPendientes: true });
  if (cola.totalPendientes === 0) {
    return {
      estado: "AL_DIA",
      creados: 0,
      duplicados: 0,
      rechazados: 0,
      pendientesRestantes: 0,
      mensaje: "Todos los registros están sincronizados.",
    };
  }

  if (!navigator.onLine) {
    return {
      estado: "SIN_CONEXION",
      creados: 0,
      duplicados: 0,
      rechazados: 0,
      pendientesRestantes: cola.totalPendientes,
      mensaje: `Sin conexión. ${cola.totalPendientes} registro(s) esperando señal.`,
    };
  }

  sincronizacionEnCurso = true;

  try {
    const novedadesParaEnvio = await Promise.all(
      cola.novedades.map(async (item) => {
        const payloadEnvio = {
          ...item.payload,
          fotos: Array.isArray(item.payload?.fotos) ? item.payload.fotos : [],
          audio_base64: item.payload?.audio_base64 || null,
          audio_mime: item.payload?.audio_mime || null,
        };

        if (!payloadEnvio.audio_base64 && (item.tiene_audio || payloadEnvio.audio_mime)) {
          const registroAudio = await obtenerAudioEvidencia(empresaId, item.uuid_cliente);
          if (registroAudio?.blob) {
            payloadEnvio.audio_base64 = await blobABase64(registroAudio.blob);
            payloadEnvio.audio_mime = normalizarMimeAudio(
              registroAudio.mime || payloadEnvio.audio_mime
            );
          } else {
            payloadEnvio.audio_base64 = null;
            payloadEnvio.audio_mime = null;
          }
        } else if (payloadEnvio.audio_base64 && payloadEnvio.audio_mime) {
          payloadEnvio.audio_mime = normalizarMimeAudio(payloadEnvio.audio_mime);
        }

        return payloadEnvio;
      })
    );

    const cuerpoPeticion = {
      dispositivo_id: dispositivoId || obtenerOGenerarDispositivoId(),
      enviado_en_dispositivo: new Date().toISOString(),
      rondas: (cola.rondas || []).map((item) => item.payload),
      marcajes: cola.marcajes.map((item) => ({
        ...item.payload,
        sin_novedad: Boolean(item.payload?.sin_novedad),
      })),
      novedades: novedadesParaEnvio,
    };

    const respuesta = await fetch(URL_SINCRONIZAR, {
      method: "POST",
      headers: construirEncabezados(true, tokenDispositivo),
      credentials: "same-origin",
      body: JSON.stringify(cuerpoPeticion),
    });

    if (respuesta.status === 401) {
      const detalle = await extraerMensajeError(respuesta);
      return {
        estado: "DISPOSITIVO_REVOCADO",
        status: 401,
        creados: 0,
        duplicados: 0,
        rechazados: 0,
        pendientesRestantes: cola.totalPendientes,
        mensaje:
          detalle ||
          "Dispositivo revocado por el supervisor. Tus registros locales siguen guardados de forma segura.",
      };
    }

    if (respuesta.status === 403) {
      const detalle = await extraerMensajeError(respuesta);
      return {
        estado: "CONTRATO_BLOQUEADO",
        status: 403,
        creados: 0,
        duplicados: 0,
        rechazados: 0,
        pendientesRestantes: cola.totalPendientes,
        mensaje:
          detalle ||
          "Contrato suspendido o vencido. Tus registros locales siguen guardados en este dispositivo.",
      };
    }

    if (!respuesta.ok) {
      const detalle = await extraerMensajeError(respuesta);
      return {
        estado: "ERROR",
        status: respuesta.status,
        creados: 0,
        duplicados: 0,
        rechazados: 0,
        pendientesRestantes: cola.totalPendientes,
        mensaje:
          detalle || `No se pudo sincronizar (HTTP ${respuesta.status}). Se reintentará automáticamente.`,
      };
    }

    const datosRespuesta = await respuesta.json();
    const resultadosRondas = Array.isArray(datosRespuesta.rondas)
      ? datosRespuesta.rondas
      : [];
    const resultadosMarcajes = Array.isArray(datosRespuesta.marcajes)
      ? datosRespuesta.marcajes
      : [];
    const resultadosNovedades = Array.isArray(datosRespuesta.novedades)
      ? datosRespuesta.novedades
      : [];

    const todosResultados = [...resultadosRondas, ...resultadosMarcajes, ...resultadosNovedades];
    const uuidsConfirmados = [];
    let creados = 0;
    let duplicados = 0;
    let rechazados = 0;

    for (const resultado of todosResultados) {
      const uuid = resultado.uuid_cliente;
      if (!uuid) {
        continue;
      }
      if (resultado.estado === "CREADO" || resultado.estado === "ACTUALIZADO") {
        uuidsConfirmados.push(uuid);
        creados += 1;
      } else if (resultado.estado === "DUPLICADO_IDEMPOTENTE") {
        uuidsConfirmados.push(uuid);
        duplicados += 1;
      } else if (resultado.estado === "RECHAZADO") {
        rechazados += 1;
        await marcarPendienteRechazado(
          empresaId,
          uuid,
          resultado.motivo_rechazo || "Registro rechazado por el servidor."
        );
      }
    }

    if (uuidsConfirmados.length > 0) {
      await eliminarPendientesConfirmados(empresaId, uuidsConfirmados);
    }

    const colaRestante = await listarPendientes(empresaId, { soloPendientes: true });
    const confirmadosTotal = creados + duplicados;
    let mensaje = `Sincronización completada: ${confirmadosTotal} confirmado(s).`;
    if (rechazados > 0) {
      mensaje += ` ${rechazados} rechazado(s) requieren revisión.`;
    }

    return {
      estado: "SINCRONIZADO",
      creados,
      duplicados,
      rechazados,
      pendientesRestantes: colaRestante.totalPendientes,
      mensaje,
    };
  } catch (_errorRed) {
    const colaRestante = await listarPendientes(empresaId, { soloPendientes: true });
    return {
      estado: "SIN_CONEXION",
      creados: 0,
      duplicados: 0,
      rechazados: 0,
      pendientesRestantes: colaRestante.totalPendientes,
      mensaje: "Conexión interrumpida durante el envío. Los datos siguen seguros en el dispositivo.",
    };
  } finally {
    sincronizacionEnCurso = false;
  }
}

/**
 * Extrae un mensaje legible de una respuesta JSON de error de DRF.
 * @param {Response} respuesta
 * @returns {Promise<string | null>}
 */
async function extraerMensajeError(respuesta) {
  try {
    const cuerpo = await respuesta.json();
    if (typeof cuerpo?.detail === "string") {
      return cuerpo.detail;
    }
    if (typeof cuerpo?.detalle === "string") {
      return cuerpo.detalle;
    }
    if (typeof cuerpo?.error === "string") {
      return cuerpo.error;
    }
    if (Array.isArray(cuerpo?.non_field_errors) && cuerpo.non_field_errors[0]) {
      return String(cuerpo.non_field_errors[0]);
    }
    if (cuerpo && typeof cuerpo === "object") {
      for (const valor of Object.values(cuerpo)) {
        if (Array.isArray(valor) && valor.length > 0) {
          return String(valor[0]);
        }
        if (typeof valor === "string" && valor.trim()) {
          return valor;
        }
      }
    }
  } catch (_err) {
    // Respuesta no JSON
  }
  return null;
}

/**
 * Registra escuchadores globales para los eventos `online` y `offline`.
 * Al recuperar señal, dispara automáticamente la sincronización en lote.
 *
 * @param {{
 *   obtenerEmpresaId: () => string | null,
 *   obtenerTokenDispositivo?: () => string | null,
 *   obtenerDispositivoId?: () => string | null,
 *   alCambiarRed: (enLinea: boolean) => void,
 *   alTerminarSincronizacion: (resultado: object) => void
 * }} manejadores
 * @returns {() => void} Función para desuscribir los eventos.
 */
export function iniciarObservadorRed({
  obtenerEmpresaId,
  obtenerTokenDispositivo = () => null,
  obtenerDispositivoId = () => null,
  alCambiarRed,
  alTerminarSincronizacion,
}) {
  let temporizadorReconexion = null;

  const alVolverEnLinea = () => {
    alCambiarRed(true);
    clearTimeout(temporizadorReconexion);
    temporizadorReconexion = setTimeout(async () => {
      const empresaId = obtenerEmpresaId();
      if (!empresaId) {
        return;
      }
      const resultado = await sincronizarPendientes(empresaId, {
        tokenDispositivo: obtenerTokenDispositivo(),
        dispositivoId: obtenerDispositivoId(),
      });
      alTerminarSincronizacion(resultado);
    }, 600);
  };

  const alPerderConexion = () => {
    clearTimeout(temporizadorReconexion);
    alCambiarRed(false);
  };

  window.addEventListener("online", alVolverEnLinea);
  window.addEventListener("offline", alPerderConexion);

  return () => {
    clearTimeout(temporizadorReconexion);
    window.removeEventListener("online", alVolverEnLinea);
    window.removeEventListener("offline", alPerderConexion);
  };
}

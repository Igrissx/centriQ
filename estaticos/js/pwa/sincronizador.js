/**
 * Módulo de sincronización Offline-First de CentriQ Guardia.
 *
 * Respeta estrictamente el contrato JSON de `aplicaciones/rondas/contratos_api.py`:
 * - GET  /api/v1/movil/precarga/
 * - POST /api/v1/movil/sincronizar/
 */

import {
  eliminarPendientesConfirmados,
  guardarPrecarga,
  listarPendientes,
  marcarPendienteRechazado,
  obtenerOGenerarDispositivoId,
  obtenerPrecarga,
} from "./base_datos_local.js?v=8";

export const URL_PRECARGA = "/api/v1/movil/precarga/";
export const URL_SINCRONIZAR = "/api/v1/movil/sincronizar/";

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
 * Construye los encabezados HTTP compatibles con JWTAuthentication y SessionAuthentication.
 * @param {boolean} incluirJson
 * @returns {Record<string, string>}
 */
function construirEncabezados(incluirJson = false) {
  const encabezados = {
    Accept: "application/json",
  };
  if (incluirJson) {
    encabezados["Content-Type"] = "application/json";
  }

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

  const csrf = leerCookie("csrftoken");
  if (csrf) {
    encabezados["X-CSRFToken"] = csrf;
  }

  return encabezados;
}

/**
 * Descarga la precarga de turnos, instalaciones y puntos (con `hash_qr_esperado`)
 * desde `GET /api/v1/movil/precarga/` y la persiste en IndexedDB particionada por `empresa_id`.
 * Si no hay conexión, devuelve la precarga almacenada localmente.
 *
 * @param {string | null} [empresaIdConocida]
 * @returns {Promise<{
 *   origen: "SERVIDOR" | "LOCAL",
 *   empresaId: string,
 *   datos: object,
 *   actualizado_en: string
 * }>}
 */
export async function precargarDatosMovil(empresaIdConocida = null) {
  if (navigator.onLine) {
    try {
      const respuesta = await fetch(URL_PRECARGA, {
        method: "GET",
        headers: construirEncabezados(false),
        credentials: "same-origin",
        cache: "no-store",
      });

      if (respuesta.status === 401 || respuesta.status === 403) {
        const detalle = await extraerMensajeError(respuesta);
        throw new Error(
          detalle || "Sesión expirada o sin permisos para operar en el módulo móvil."
        );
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
      };
    } catch (errorRed) {
      // Si hay precarga local para la empresa conocida, operar en modo Offline-First
      if (empresaIdConocida) {
        const local = await obtenerPrecarga(empresaIdConocida);
        if (local) {
          return {
            origen: "LOCAL",
            empresaId: empresaIdConocida,
            datos: local.datos,
            actualizado_en: local.actualizado_en,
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
      };
    }
  }

  throw new Error(
    "Sin conexión y sin precarga local disponible. Conéctate brevemente para descargar tu turno."
  );
}

/**
 * Envía en lote todos los marcajes y novedades pendientes a `POST /api/v1/movil/sincronizar/`
 * respetando exactamente `PeticionSincronizarMovil` de `aplicaciones/rondas/contratos_api.py`.
 *
 * @param {string} empresaId
 * @returns {Promise<{
 *   estado: "SINCRONIZADO" | "AL_DIA" | "SIN_CONEXION" | "OCUPADO" | "ERROR",
 *   creados: number,
 *   duplicados: number,
 *   rechazados: number,
 *   pendientesRestantes: number,
 *   mensaje: string
 * }>}
 */
export async function sincronizarPendientes(empresaId) {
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
    const cuerpoPeticion = {
      dispositivo_id: obtenerOGenerarDispositivoId(),
      enviado_en_dispositivo: new Date().toISOString(),
      rondas: (cola.rondas || []).map((item) => item.payload),
      marcajes: cola.marcajes.map((item) => item.payload),
      novedades: cola.novedades.map((item) => item.payload),
    };

    const respuesta = await fetch(URL_SINCRONIZAR, {
      method: "POST",
      headers: construirEncabezados(true),
      credentials: "same-origin",
      body: JSON.stringify(cuerpoPeticion),
    });

    if (!respuesta.ok) {
      const detalle = await extraerMensajeError(respuesta);
      return {
        estado: "ERROR",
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
 *   alCambiarRed: (enLinea: boolean) => void,
 *   alTerminarSincronizacion: (resultado: object) => void
 * }} manejadores
 * @returns {() => void} Función para desuscribir los eventos.
 */
export function iniciarObservadorRed({
  obtenerEmpresaId,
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
      const resultado = await sincronizarPendientes(empresaId);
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

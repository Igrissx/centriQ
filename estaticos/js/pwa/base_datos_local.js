/**
 * Módulo de persistencia local Offline-First en IndexedDB para CentriQ Guardia.
 *
 * Seguridad multi-empresa:
 * - Cada empresa tiene su propia base de datos IndexedDB particionada por `empresa_id`
 *   (`centriq_guardia_<empresa_id>`), evitando mezcla de datos en dispositivos compartidos.
 * - `limpiarDatosLocales()` cierra conexiones abiertas, elimina las bases IndexedDB locales
 *   y depura las claves de sesión/empresa al cerrar sesión.
 */

const PREFIJO_BD = "centriq_guardia_";
const VERSION_BD = 2;

const NOMBRE_BD_DISPOSITIVO = "centriq_dispositivo_config";
const VERSION_BD_DISPOSITIVO = 1;
const ALMACEN_CONFIG_DISPOSITIVO = "config_dispositivo";
const CLAVE_SESION_DISPOSITIVO = "sesion_dispositivo";

const ALMACEN_PRECARGA = "precarga";
const ALMACEN_COLA = "cola_pendientes";
const ALMACEN_HISTORIAL = "historial_rondas";
const ALMACEN_AUDIOS = "audios_evidencia";

const MAX_FOTOS_POR_NOVEDAD = 5;

const CLAVE_DISPOSITIVO_ID = "centriq_dispositivo_id";
const CLAVE_EMPRESA_ACTIVA = "centriq_empresa_activa_id";
const CLAVE_EMPRESAS_REGISTRADAS = "centriq_empresas_locales";

/** @type {Map<string, IDBDatabase>} */
const conexionesAbiertas = new Map();
/** @type {IDBDatabase | null} */
let conexionDispositivo = null;

/**
 * Genera un identificador UUIDv4 criptográficamente seguro.
 * @returns {string}
 */
export function generarUuidV4() {
  if (typeof crypto !== "undefined" && typeof crypto.randomUUID === "function") {
    return crypto.randomUUID();
  }
  const bytes = new Uint8Array(16);
  crypto.getRandomValues(bytes);
  bytes[6] = (bytes[6] & 0x0f) | 0x40;
  bytes[8] = (bytes[8] & 0x3f) | 0x80;
  const hex = Array.from(bytes, (b) => b.toString(16).padStart(2, "0")).join("");
  return `${hex.slice(0, 8)}-${hex.slice(8, 12)}-${hex.slice(12, 16)}-${hex.slice(16, 20)}-${hex.slice(20)}`;
}

/**
 * Obtiene o genera un identificador estable para el dispositivo móvil actual.
 * @returns {string}
 */
export function obtenerOGenerarDispositivoId() {
  try {
    let id = localStorage.getItem(CLAVE_DISPOSITIVO_ID);
    if (!id) {
      id = `pwa-${generarUuidV4()}`;
      localStorage.setItem(CLAVE_DISPOSITIVO_ID, id);
    }
    return id;
  } catch (_err) {
    return `pwa-efimero-${generarUuidV4()}`;
  }
}

/**
 * Sanitiza `empresa_id` para construir el nombre de la base IndexedDB.
 * @param {string} empresaId
 * @returns {string}
 */
function normalizarEmpresaId(empresaId) {
  const limpio = String(empresaId || "").trim();
  if (!limpio) {
    throw new Error("Se requiere un empresa_id válido para acceder al almacenamiento local.");
  }
  return limpio.replace(/[^a-zA-Z0-9_-]/g, "_");
}

/**
 * Registra localmente el identificador de empresa para poder purgarlo al cerrar sesión.
 * @param {string} empresaId
 */
function registrarEmpresaLocal(empresaId) {
  try {
    localStorage.setItem(CLAVE_EMPRESA_ACTIVA, empresaId);
    const existentes = JSON.parse(localStorage.getItem(CLAVE_EMPRESAS_REGISTRADAS) || "[]");
    if (Array.isArray(existentes) && !existentes.includes(empresaId)) {
      existentes.push(empresaId);
      localStorage.setItem(CLAVE_EMPRESAS_REGISTRADAS, JSON.stringify(existentes));
    }
  } catch (_err) {
    // Ignorar errores de cuota en storage auxiliar
  }
}

/**
 * Devuelve el último `empresa_id` activo almacenado en el dispositivo (si existe).
 * @returns {string | null}
 */
export function obtenerUltimaEmpresaActiva() {
  try {
    return localStorage.getItem(CLAVE_EMPRESA_ACTIVA);
  } catch (_err) {
    return null;
  }
}

/**
 * Abre (o reutiliza) la base de datos IndexedDB particionada para una empresa.
 * @param {string} empresaId
 * @returns {Promise<IDBDatabase>}
 */
export function abrirBaseDatosEmpresa(empresaId) {
  const idSeguro = normalizarEmpresaId(empresaId);
  const nombreBd = `${PREFIJO_BD}${idSeguro}`;

  const existente = conexionesAbiertas.get(nombreBd);
  if (existente) {
    return Promise.resolve(existente);
  }

  registrarEmpresaLocal(empresaId);

  return new Promise((resolver, rechazar) => {
    const solicitud = indexedDB.open(nombreBd, VERSION_BD);

    solicitud.onupgradeneeded = (evento) => {
      const bd = evento.target.result;

      // Store 1: precarga de turnos, instalaciones, puntos y hash_qr_esperado
      if (!bd.objectStoreNames.contains(ALMACEN_PRECARGA)) {
        bd.createObjectStore(ALMACEN_PRECARGA, { keyPath: "clave" });
      }

      // Store 2: cola de pendientes (marcajes y novedades offline con uuid_cliente)
      if (!bd.objectStoreNames.contains(ALMACEN_COLA)) {
        const almacenCola = bd.createObjectStore(ALMACEN_COLA, {
          keyPath: "uuid_cliente",
        });
        almacenCola.createIndex("por_tipo", "tipo", { unique: false });
        almacenCola.createIndex("por_estado", "estado_envio", { unique: false });
        almacenCola.createIndex("por_fecha", "registrado_en_dispositivo", {
          unique: false,
        });
      }

      // Store 3: historial local de rondas del guardia para feedback visual offline
      if (!bd.objectStoreNames.contains(ALMACEN_HISTORIAL)) {
        const almacenHistorial = bd.createObjectStore(ALMACEN_HISTORIAL, {
          keyPath: "uuid_cliente",
        });
        almacenHistorial.createIndex("por_turno", "turno_id", { unique: false });
        almacenHistorial.createIndex("por_fecha", "registrado_en_dispositivo", {
          unique: false,
        });
      }

      // Store 4 (v2): Blobs de notas de audio pendientes de sincronización o en borrador
      if (!bd.objectStoreNames.contains(ALMACEN_AUDIOS)) {
        bd.createObjectStore(ALMACEN_AUDIOS, {
          keyPath: "uuid_cliente",
        });
      }
    };

    solicitud.onsuccess = () => {
      const bd = solicitud.result;
      bd.onversionchange = () => {
        bd.close();
        conexionesAbiertas.delete(nombreBd);
      };
      conexionesAbiertas.set(nombreBd, bd);
      resolver(bd);
    };

    solicitud.onerror = () => {
      rechazar(solicitud.error || new Error("No se pudo abrir IndexedDB local."));
    };
  });
}

/**
 * Ejecuta una transacción sobre uno o más almacenes devolviendo una Promesa.
 * @template T
 * @param {string} empresaId
 * @param {string | string[]} almacenes
 * @param {"readonly" | "readwrite"} modo
 * @param {(tx: IDBTransaction) => T | Promise<T>} operacion
 * @returns {Promise<T>}
 */
async function ejecutarTransaccion(empresaId, almacenes, modo, operacion) {
  const bd = await abrirBaseDatosEmpresa(empresaId);
  return new Promise((resolver, rechazar) => {
    const tx = bd.transaction(almacenes, modo);
    let resultado;

    tx.oncomplete = () => resolver(resultado);
    tx.onerror = () => rechazar(tx.error || new Error("Error en transacción IndexedDB."));
    tx.onabort = () => rechazar(tx.error || new Error("Transacción IndexedDB abortada."));

    try {
      resultado = operacion(tx);
    } catch (error) {
      tx.abort();
      rechazar(error);
    }
  });
}

/**
 * Envuelve una IDBRequest en una Promesa.
 * @template T
 * @param {IDBRequest<T>} solicitud
 * @returns {Promise<T>}
 */
function aPromesa(solicitud) {
  return new Promise((resolver, rechazar) => {
    solicitud.onsuccess = () => resolver(solicitud.result);
    solicitud.onerror = () => rechazar(solicitud.error);
  });
}

/**
 * Abre (o reutiliza) la base de datos IndexedDB dedicada a la configuración
 * y sesión persistente del dispositivo vinculado (`token_dispositivo`).
 * @returns {Promise<IDBDatabase>}
 */
function abrirBaseDatosDispositivo() {
  if (conexionDispositivo) {
    return Promise.resolve(conexionDispositivo);
  }
  return new Promise((resolver, rechazar) => {
    const solicitud = indexedDB.open(NOMBRE_BD_DISPOSITIVO, VERSION_BD_DISPOSITIVO);
    solicitud.onupgradeneeded = (evento) => {
      const bd = evento.target.result;
      if (!bd.objectStoreNames.contains(ALMACEN_CONFIG_DISPOSITIVO)) {
        bd.createObjectStore(ALMACEN_CONFIG_DISPOSITIVO, { keyPath: "clave" });
      }
    };
    solicitud.onsuccess = () => {
      const bd = solicitud.result;
      bd.onversionchange = () => {
        bd.close();
        conexionDispositivo = null;
      };
      conexionDispositivo = bd;
      resolver(bd);
    };
    solicitud.onerror = () => {
      rechazar(solicitud.error || new Error("No se pudo abrir la configuración del dispositivo."));
    };
  });
}

/**
 * Guarda la configuración de vinculación del dispositivo en IndexedDB.
 * Nunca almacena PIN ni RUT en texto plano.
 * @param {{
 *   token_dispositivo: string,
 *   dispositivo: { id: string, nombre_dispositivo?: string, vinculado_en?: string },
 *   empresa: { id: string, nombre: string, zona_horaria?: string, sal_pin: string },
 *   instalacion: { id: string, codigo?: string, nombre: string, direccion?: string }
 * }} configuracion
 * @returns {Promise<object>}
 */
export async function guardarConfigDispositivo(configuracion) {
  const token = String(configuracion?.token_dispositivo || "").trim();
  const empresaId = String(configuracion?.empresa?.id || "").trim();
  if (!token || !empresaId) {
    throw new Error("Configuración de dispositivo incompleta.");
  }

  const registro = {
    clave: CLAVE_SESION_DISPOSITIVO,
    token_dispositivo: token,
    dispositivo: {
      id: String(configuracion?.dispositivo?.id || ""),
      nombre_dispositivo: String(configuracion?.dispositivo?.nombre_dispositivo || ""),
      vinculado_en: configuracion?.dispositivo?.vinculado_en || new Date().toISOString(),
    },
    empresa: {
      id: empresaId,
      nombre: String(configuracion?.empresa?.nombre || ""),
      zona_horaria: String(configuracion?.empresa?.zona_horaria || "America/Santiago"),
      sal_pin: String(configuracion?.empresa?.sal_pin || empresaId).trim().toLowerCase(),
    },
    instalacion: {
      id: String(configuracion?.instalacion?.id || ""),
      codigo: String(configuracion?.instalacion?.codigo || ""),
      nombre: String(configuracion?.instalacion?.nombre || ""),
      direccion: String(configuracion?.instalacion?.direccion || ""),
    },
    actualizado_en: new Date().toISOString(),
  };

  const bd = await abrirBaseDatosDispositivo();
  await new Promise((resolver, rechazar) => {
    const tx = bd.transaction(ALMACEN_CONFIG_DISPOSITIVO, "readwrite");
    tx.objectStore(ALMACEN_CONFIG_DISPOSITIVO).put(registro);
    tx.oncomplete = () => resolver();
    tx.onerror = () => rechazar(tx.error || new Error("No se pudo guardar la vinculación."));
    tx.onabort = () => rechazar(tx.error || new Error("Transacción abortada al vincular."));
  });

  registrarEmpresaLocal(empresaId);
  return registro;
}

/**
 * Obtiene la configuración del dispositivo vinculado desde IndexedDB, o `null` si no existe.
 * @returns {Promise<object | null>}
 */
export async function obtenerConfigDispositivo() {
  try {
    const bd = await abrirBaseDatosDispositivo();
    const tx = bd.transaction(ALMACEN_CONFIG_DISPOSITIVO, "readonly");
    const registro = await aPromesa(
      tx.objectStore(ALMACEN_CONFIG_DISPOSITIVO).get(CLAVE_SESION_DISPOSITIVO)
    );
    if (!registro || !registro.token_dispositivo) {
      return null;
    }
    return registro;
  } catch (_err) {
    return null;
  }
}

/**
 * Elimina la configuración del dispositivo vinculado en IndexedDB (desvinculación).
 * @returns {Promise<void>}
 */
export async function limpiarConfigDispositivo() {
  try {
    const bd = await abrirBaseDatosDispositivo();
    await new Promise((resolver, rechazar) => {
      const tx = bd.transaction(ALMACEN_CONFIG_DISPOSITIVO, "readwrite");
      tx.objectStore(ALMACEN_CONFIG_DISPOSITIVO).delete(CLAVE_SESION_DISPOSITIVO);
      tx.oncomplete = () => resolver();
      tx.onerror = () => rechazar(tx.error);
      tx.onabort = () => rechazar(tx.error);
    });
  } catch (_err) {
    // Continuar incluso si la BD no existía
  }
}

/**
 * Guarda la precarga completa descargada desde `GET /api/v1/movil/precarga/`.
 * Indexa además el mapa rápido de puntos por `hash_qr_esperado` y el catálogo
 * seguro de guardias `{id, nombre_completo, pin_hash}` (nunca PIN ni RUT planos).
 * @param {string} empresaId
 * @param {object} datosPrecarga
 */
export async function guardarPrecarga(empresaId, datosPrecarga) {
  const mapaPuntosPorHash = {};
  const instalaciones = Array.isArray(datosPrecarga.instalaciones)
    ? datosPrecarga.instalaciones
    : datosPrecarga.instalacion
      ? [datosPrecarga.instalacion]
      : [];

  for (const instalacion of instalaciones) {
    const puntos = Array.isArray(instalacion.puntos_control)
      ? instalacion.puntos_control
      : [];
    for (const punto of puntos) {
      if (punto.hash_qr_esperado) {
        mapaPuntosPorHash[String(punto.hash_qr_esperado).toLowerCase()] = {
          punto,
          instalacion_id: instalacion.id,
          instalacion_nombre: instalacion.nombre,
        };
      }
    }
  }

  // Filtrar estrictamente el catálogo de guardias para no persistir nunca PIN ni RUT planos
  const guardiasPin = Array.isArray(datosPrecarga.guardias)
    ? datosPrecarga.guardias
        .filter((g) => g && g.id && g.pin_hash)
        .map((g) => ({
          id: String(g.id),
          nombre_completo: String(g.nombre_completo || "Guardia"),
          pin_hash: String(g.pin_hash).trim().toLowerCase(),
        }))
    : [];

  const datosSanitizados = {
    ...datosPrecarga,
    instalaciones,
    guardias: guardiasPin,
  };

  const ahoraIso = new Date().toISOString();

  await ejecutarTransaccion(empresaId, ALMACEN_PRECARGA, "readwrite", (tx) => {
    const almacen = tx.objectStore(ALMACEN_PRECARGA);
    almacen.put({
      clave: "precarga_completa",
      datos: datosSanitizados,
      actualizado_en: ahoraIso,
    });
    almacen.put({
      clave: "turnos_activos",
      datos: datosSanitizados.turnos_activos || [],
      actualizado_en: ahoraIso,
    });
    almacen.put({
      clave: "instalaciones",
      datos: instalaciones,
      actualizado_en: ahoraIso,
    });
    almacen.put({
      clave: "mapa_hash_qr",
      datos: mapaPuntosPorHash,
      actualizado_en: ahoraIso,
    });
    almacen.put({
      clave: "guardias_pin",
      datos: guardiasPin,
      actualizado_en: ahoraIso,
    });
  });

  // Mantener sincronizada la sal_pin e instalación en la config del dispositivo si existe
  try {
    const configActual = await obtenerConfigDispositivo();
    if (configActual && String(configActual.empresa?.id) === String(empresaId)) {
      const salActualizada = String(
        datosPrecarga?.empresa?.sal_pin || configActual.empresa?.sal_pin || empresaId
      )
        .trim()
        .toLowerCase();
      const instActualizada = datosPrecarga?.instalacion || instalaciones[0] || configActual.instalacion;
      await guardarConfigDispositivo({
        token_dispositivo: configActual.token_dispositivo,
        dispositivo: {
          ...configActual.dispositivo,
          ...(datosPrecarga?.dispositivo || {}),
        },
        empresa: {
          ...configActual.empresa,
          nombre: datosPrecarga?.empresa?.nombre || configActual.empresa.nombre,
          zona_horaria: datosPrecarga?.empresa?.zona_horaria || configActual.empresa.zona_horaria,
          sal_pin: salActualizada,
        },
        instalacion: {
          id: instActualizada?.id || configActual.instalacion.id,
          codigo: instActualizada?.codigo || configActual.instalacion.codigo,
          nombre: instActualizada?.nombre || configActual.instalacion.nombre,
          direccion: instActualizada?.direccion || configActual.instalacion.direccion,
        },
      });
    }
  } catch (_errSyncConfig) {
    // No interrumpir precarga si no había config de dispositivo
  }
}

/**
 * Obtiene el catálogo local de guardias habilitados (`{id, nombre_completo, pin_hash}`)
 * para validación offline del PIN de 4 dígitos.
 * @param {string} empresaId
 * @returns {Promise<Array<{id: string, nombre_completo: string, pin_hash: string}>>}
 */
export async function obtenerGuardiasPin(empresaId) {
  const bd = await abrirBaseDatosEmpresa(empresaId);
  const tx = bd.transaction(ALMACEN_PRECARGA, "readonly");
  const registro = await aPromesa(tx.objectStore(ALMACEN_PRECARGA).get("guardias_pin"));
  if (Array.isArray(registro?.datos)) {
    return registro.datos;
  }
  const precarga = await aPromesa(tx.objectStore(ALMACEN_PRECARGA).get("precarga_completa"));
  return Array.isArray(precarga?.datos?.guardias) ? precarga.datos.guardias : [];
}

/**
 * Recupera la precarga almacenada localmente para la empresa indicada.
 * @param {string} empresaId
 * @returns {Promise<{datos: object, actualizado_en: string} | null>}
 */
export async function obtenerPrecarga(empresaId) {
  const bd = await abrirBaseDatosEmpresa(empresaId);
  const tx = bd.transaction(ALMACEN_PRECARGA, "readonly");
  const registro = await aPromesa(tx.objectStore(ALMACEN_PRECARGA).get("precarga_completa"));
  if (!registro || !registro.datos) {
    return null;
  }
  return {
    datos: registro.datos,
    actualizado_en: registro.actualizado_en,
  };
}

/**
 * Busca un punto de control precargado por su hash SHA-256 esperado.
 * @param {string} empresaId
 * @param {string} hashQr
 * @returns {Promise<{punto: object, instalacion_id: string, instalacion_nombre: string} | null>}
 */
export async function buscarPuntoPorHashQr(empresaId, hashQr) {
  const bd = await abrirBaseDatosEmpresa(empresaId);
  const tx = bd.transaction(ALMACEN_PRECARGA, "readonly");
  const registro = await aPromesa(tx.objectStore(ALMACEN_PRECARGA).get("mapa_hash_qr"));
  const mapa = registro?.datos || {};
  return mapa[String(hashQr || "").toLowerCase()] || null;
}

/**
 * Persiste la ronda actualmente en curso en el dispositivo (sobrevive recargas offline).
 * @param {string} empresaId
 * @param {object} rondaActiva
 */
export async function guardarRondaActiva(empresaId, rondaActiva) {
  await ejecutarTransaccion(empresaId, ALMACEN_PRECARGA, "readwrite", (tx) => {
    tx.objectStore(ALMACEN_PRECARGA).put({
      clave: "ronda_activa",
      datos: rondaActiva,
      actualizado_en: new Date().toISOString(),
    });
  });
}

/**
 * Recupera la ronda en curso almacenada localmente (o null si no hay ronda iniciada).
 * @param {string} empresaId
 * @returns {Promise<object | null>}
 */
export async function obtenerRondaActiva(empresaId) {
  const bd = await abrirBaseDatosEmpresa(empresaId);
  const tx = bd.transaction(ALMACEN_PRECARGA, "readonly");
  const registro = await aPromesa(tx.objectStore(ALMACEN_PRECARGA).get("ronda_activa"));
  return registro?.datos || null;
}

/**
 * Elimina la ronda activa tras finalizarla.
 * @param {string} empresaId
 */
export async function limpiarRondaActiva(empresaId) {
  await ejecutarTransaccion(empresaId, ALMACEN_PRECARGA, "readwrite", (tx) => {
    tx.objectStore(ALMACEN_PRECARGA).delete("ronda_activa");
  });
}

/**
 * Encola una ejecución de ronda (inicio o cierre) para sincronizar con el backend.
 * @param {string} empresaId
 * @param {object} entradaRonda
 * @param {object} [metadatosUi]
 */
export async function encolarEjecucionRonda(empresaId, entradaRonda, metadatosUi = {}) {
  const uuidCliente = entradaRonda.uuid_cliente || generarUuidV4();
  const iniciadaEn = entradaRonda.iniciada_en_dispositivo || new Date().toISOString();
  const turnoIdNormalizado =
    entradaRonda.turno_id !== null &&
    entradaRonda.turno_id !== undefined &&
    String(entradaRonda.turno_id).trim() !== ""
      ? String(entradaRonda.turno_id)
      : null;

  const guardiaIdNormalizado =
    entradaRonda.guardia_id !== null &&
    entradaRonda.guardia_id !== undefined &&
    String(entradaRonda.guardia_id).trim() !== ""
      ? String(entradaRonda.guardia_id)
      : null;

  const payload = {
    uuid_cliente: uuidCliente,
    instalacion_id: String(entradaRonda.instalacion_id),
    guardia_id: guardiaIdNormalizado,
    turno_id: turnoIdNormalizado,
    estado: String(entradaRonda.estado || "EN_CURSO"),
    iniciada_en_dispositivo: iniciadaEn,
    finalizada_en_dispositivo: entradaRonda.finalizada_en_dispositivo || null,
    duracion_segundos:
      entradaRonda.duracion_segundos !== undefined && entradaRonda.duracion_segundos !== null
        ? Math.max(0, Number(entradaRonda.duracion_segundos))
        : null,
    puntos_esperados: Number(entradaRonda.puntos_esperados || 0),
    puntos_marcados: Number(entradaRonda.puntos_marcados || 0),
    observacion_cierre: String(entradaRonda.observacion_cierre || "").slice(0, 300),
  };

  const itemCola = {
    uuid_cliente: uuidCliente,
    tipo: "RONDA",
    estado_envio: "PENDIENTE",
    motivo_rechazo: null,
    intentos: 0,
    registrado_en_dispositivo: payload.finalizada_en_dispositivo || iniciadaEn,
    etiqueta: metadatosUi.etiqueta || `Ronda ${payload.estado}`,
    payload,
  };

  await ejecutarTransaccion(empresaId, ALMACEN_COLA, "readwrite", (tx) => {
    tx.objectStore(ALMACEN_COLA).put(itemCola);
  });

  return itemCola;
}

/**
 * Encola un marcaje de ronda en `cola_pendientes` y lo registra en el historial local.
 * Permite guardarlo inicialmente en estado `BORRADOR` (mientras el guardia agrega novedad/foto)
 * o directamente en `PENDIENTE` listo para sincronizar.
 * @param {string} empresaId
 * @param {object} entradaMarcaje - Campos de EntradaMarcajeRonda
 * @param {object} [metadatosUi] - Datos legibles para la interfaz (nombre punto, estadoEnvio, etc.)
 * @returns {Promise<object>}
 */
export async function encolarMarcaje(empresaId, entradaMarcaje, metadatosUi = {}) {
  const uuidCliente = entradaMarcaje.uuid_cliente || generarUuidV4();
  const registradoEn = entradaMarcaje.registrado_en_dispositivo || new Date().toISOString();
  const estadoEnvio = metadatosUi.estado_envio === "BORRADOR" ? "BORRADOR" : "PENDIENTE";
  const turnoIdNormalizado =
    entradaMarcaje.turno_id !== null &&
    entradaMarcaje.turno_id !== undefined &&
    String(entradaMarcaje.turno_id).trim() !== ""
      ? String(entradaMarcaje.turno_id)
      : null;

  const guardiaIdNormalizado =
    entradaMarcaje.guardia_id !== null &&
    entradaMarcaje.guardia_id !== undefined &&
    String(entradaMarcaje.guardia_id).trim() !== ""
      ? String(entradaMarcaje.guardia_id)
      : null;

  const payload = {
    uuid_cliente: uuidCliente,
    ejecucion_ronda_uuid_cliente: entradaMarcaje.ejecucion_ronda_uuid_cliente || null,
    guardia_id: guardiaIdNormalizado,
    turno_id: turnoIdNormalizado,
    instalacion_id: String(entradaMarcaje.instalacion_id),
    punto_control_id: String(entradaMarcaje.punto_control_id),
    qr_escaneado: String(entradaMarcaje.qr_escaneado),
    latitud: entradaMarcaje.latitud ?? null,
    longitud: entradaMarcaje.longitud ?? null,
    precision_gps_metros: entradaMarcaje.precision_gps_metros ?? null,
    segundos_desde_anterior:
      entradaMarcaje.segundos_desde_anterior !== undefined &&
      entradaMarcaje.segundos_desde_anterior !== null
        ? Math.max(0, Number(entradaMarcaje.segundos_desde_anterior))
        : null,
    capturado_sin_conexion: Boolean(entradaMarcaje.capturado_sin_conexion),
    sin_novedad: Boolean(entradaMarcaje.sin_novedad),
    observacion: String(entradaMarcaje.observacion || "").slice(0, 300),
    evidencia_base64: entradaMarcaje.evidencia_base64 || null,
    evidencia_mime: entradaMarcaje.evidencia_base64
      ? entradaMarcaje.evidencia_mime || "image/jpeg"
      : null,
    registrado_en_dispositivo: registradoEn,
  };

  const itemCola = {
    uuid_cliente: uuidCliente,
    tipo: "MARCAJE",
    estado_envio: estadoEnvio,
    motivo_rechazo: null,
    intentos: 0,
    registrado_en_dispositivo: registradoEn,
    etiqueta: metadatosUi.punto_nombre || `Punto ${payload.punto_control_id}`,
    fotos_borrador: Array.isArray(metadatosUi.fotos_borrador) ? metadatosUi.fotos_borrador : [],
    payload,
  };

  const itemHistorial = {
    uuid_cliente: uuidCliente,
    tipo: "MARCAJE",
    turno_id: payload.turno_id,
    instalacion_id: payload.instalacion_id,
    punto_control_id: payload.punto_control_id,
    etiqueta: itemCola.etiqueta,
    observacion: payload.observacion,
    sin_novedad: payload.sin_novedad,
    tiene_foto: Boolean(payload.evidencia_base64),
    capturado_sin_conexion: payload.capturado_sin_conexion,
    estado_sincronizacion: estadoEnvio === "BORRADOR" ? "EN_EDICION" : "PENDIENTE",
    motivo_rechazo: null,
    registrado_en_dispositivo: registradoEn,
  };

  await ejecutarTransaccion(
    empresaId,
    [ALMACEN_COLA, ALMACEN_HISTORIAL],
    "readwrite",
    (tx) => {
      tx.objectStore(ALMACEN_COLA).put(itemCola);
      tx.objectStore(ALMACEN_HISTORIAL).put(itemHistorial);
    }
  );

  return itemCola;
}

/**
 * Actualiza un marcaje ya persistido en IndexedDB (GPS diferido, observación, fotografía
 * y opcionalmente promueve su estado de `BORRADOR` a `PENDIENTE` para sincronizar).
 * @param {string} empresaId
 * @param {string} uuidCliente
 * @param {object} cambios
 * @param {{confirmarParaEnvio?: boolean}} [opciones]
 * @returns {Promise<object | null>}
 */
export async function actualizarMarcajeLocal(
  empresaId,
  uuidCliente,
  cambios = {},
  opciones = {}
) {
  if (!uuidCliente) {
    return null;
  }
  const { confirmarParaEnvio = false } = opciones;
  let itemActualizado = null;

  await ejecutarTransaccion(
    empresaId,
    [ALMACEN_COLA, ALMACEN_HISTORIAL],
    "readwrite",
    (tx) => {
      const almacenCola = tx.objectStore(ALMACEN_COLA);
      const almacenHistorial = tx.objectStore(ALMACEN_HISTORIAL);

      const reqCola = almacenCola.get(uuidCliente);
      reqCola.onsuccess = () => {
        const item = reqCola.result;
        if (!item || !item.payload) {
          return;
        }
        if (cambios.latitud !== undefined) {
          item.payload.latitud = cambios.latitud;
        }
        if (cambios.longitud !== undefined) {
          item.payload.longitud = cambios.longitud;
        }
        if (cambios.precision_gps_metros !== undefined) {
          item.payload.precision_gps_metros = cambios.precision_gps_metros;
        }
        if (cambios.observacion !== undefined) {
          item.payload.observacion = String(cambios.observacion || "").slice(0, 300);
        }
        if (cambios.sin_novedad !== undefined) {
          item.payload.sin_novedad = Boolean(cambios.sin_novedad);
        }
        if (cambios.evidencia_base64 !== undefined) {
          item.payload.evidencia_base64 = cambios.evidencia_base64 || null;
          item.payload.evidencia_mime = cambios.evidencia_base64
            ? cambios.evidencia_mime || "image/jpeg"
            : null;
        }
        if (cambios.fotos_borrador !== undefined) {
          item.fotos_borrador = Array.isArray(cambios.fotos_borrador)
            ? cambios.fotos_borrador
            : [];
        }
        if (confirmarParaEnvio && item.estado_envio === "BORRADOR") {
          item.estado_envio = "PENDIENTE";
          item.fotos_borrador = [];
        }
        itemActualizado = item;
        almacenCola.put(item);
      };

      const reqHist = almacenHistorial.get(uuidCliente);
      reqHist.onsuccess = () => {
        const hist = reqHist.result;
        if (!hist) {
          return;
        }
        if (cambios.observacion !== undefined) {
          hist.observacion = String(cambios.observacion || "").slice(0, 300);
        }
        if (cambios.sin_novedad !== undefined) {
          hist.sin_novedad = Boolean(cambios.sin_novedad);
        }
        if (cambios.evidencia_base64 !== undefined) {
          hist.tiene_foto = Boolean(cambios.evidencia_base64);
        }
        if (confirmarParaEnvio && hist.estado_sincronizacion === "EN_EDICION") {
          hist.estado_sincronizacion = "PENDIENTE";
        }
        almacenHistorial.put(hist);
      };
    }
  );

  return itemActualizado;
}

/**
 * Guarda un `Blob` de audio en el almacén `audios_evidencia` (IndexedDB v2)
 * asociado a un `uuid_cliente` (novedad pendiente o marcaje en borrador).
 * @param {string} empresaId
 * @param {string} uuidCliente
 * @param {{blob: Blob, mime: string, duracion_segundos?: number, tamano_kb?: number}} datosAudio
 * @returns {Promise<object>}
 */
export async function guardarAudioEvidencia(empresaId, uuidCliente, datosAudio) {
  if (!uuidCliente || !(datosAudio?.blob instanceof Blob)) {
    throw new Error("Se requiere uuid_cliente y un Blob de audio válido.");
  }
  const registro = {
    uuid_cliente: String(uuidCliente),
    blob: datosAudio.blob,
    mime: String(datosAudio.mime || datosAudio.blob.type || "audio/webm"),
    duracion_segundos: Math.max(0, Number(datosAudio.duracion_segundos || 0)),
    tamano_kb: Math.max(1, Number(datosAudio.tamano_kb || Math.round(datosAudio.blob.size / 1024))),
    creado_en: new Date().toISOString(),
  };
  await ejecutarTransaccion(empresaId, ALMACEN_AUDIOS, "readwrite", (tx) => {
    tx.objectStore(ALMACEN_AUDIOS).put(registro);
  });
  return registro;
}

/**
 * Recupera un `Blob` de audio almacenado en `audios_evidencia` por `uuid_cliente`.
 * @param {string} empresaId
 * @param {string} uuidCliente
 * @returns {Promise<{uuid_cliente: string, blob: Blob, mime: string, duracion_segundos: number, tamano_kb: number} | null>}
 */
export async function obtenerAudioEvidencia(empresaId, uuidCliente) {
  if (!uuidCliente) {
    return null;
  }
  const bd = await abrirBaseDatosEmpresa(empresaId);
  if (!bd.objectStoreNames.contains(ALMACEN_AUDIOS)) {
    return null;
  }
  const tx = bd.transaction(ALMACEN_AUDIOS, "readonly");
  const registro = await aPromesa(tx.objectStore(ALMACEN_AUDIOS).get(String(uuidCliente)));
  return registro && registro.blob instanceof Blob ? registro : null;
}

/**
 * Elimina un `Blob` de audio del almacén `audios_evidencia`.
 * @param {string} empresaId
 * @param {string} uuidCliente
 */
export async function eliminarAudioEvidencia(empresaId, uuidCliente) {
  if (!uuidCliente) {
    return;
  }
  const bd = await abrirBaseDatosEmpresa(empresaId);
  if (!bd.objectStoreNames.contains(ALMACEN_AUDIOS)) {
    return;
  }
  await ejecutarTransaccion(empresaId, ALMACEN_AUDIOS, "readwrite", (tx) => {
    tx.objectStore(ALMACEN_AUDIOS).delete(String(uuidCliente));
  });
}

/**
 * Normaliza la lista de fotografías de una novedad (máx. 5, `uuid_cliente` único y `orden >= 1`).
 * @param {Array<object> | null | undefined} fotosEntrada
 * @returns {Array<{uuid_cliente: string, orden: number, evidencia_base64: string, evidencia_mime: string}>}
 */
function normalizarFotosNovedad(fotosEntrada) {
  if (!Array.isArray(fotosEntrada) || fotosEntrada.length === 0) {
    return [];
  }
  const vistos = new Set();
  const resultado = [];
  for (const foto of fotosEntrada) {
    if (!foto || !foto.evidencia_base64) {
      continue;
    }
    const uuid = String(foto.uuid_cliente || generarUuidV4());
    if (vistos.has(uuid)) {
      continue;
    }
    vistos.add(uuid);
    resultado.push({
      uuid_cliente: uuid,
      orden: resultado.length + 1,
      evidencia_base64: String(foto.evidencia_base64),
      evidencia_mime: String(foto.evidencia_mime || "image/jpeg"),
    });
    if (resultado.length >= MAX_FOTOS_POR_NOVEDAD) {
      break;
    }
  }
  return resultado;
}

/**
 * Encola una novedad/incidencia de ronda en `cola_pendientes` y en el historial local.
 * Soporta múltiples fotografías (`fotos[]` con `uuid_cliente` y `orden`) y nota de audio
 * almacenada como `Blob` en `audios_evidencia` para sincronización offline.
 * @param {string} empresaId
 * @param {object} entradaNovedad - Campos de EntradaNovedadRonda
 * @returns {Promise<object>}
 */
export async function encolarNovedad(empresaId, entradaNovedad) {
  const uuidCliente = entradaNovedad.uuid_cliente || generarUuidV4();
  const registradoEn = entradaNovedad.registrado_en_dispositivo || new Date().toISOString();
  const turnoIdNormalizado =
    entradaNovedad.turno_id !== null &&
    entradaNovedad.turno_id !== undefined &&
    String(entradaNovedad.turno_id).trim() !== ""
      ? String(entradaNovedad.turno_id)
      : null;

  const guardiaIdNormalizado =
    entradaNovedad.guardia_id !== null &&
    entradaNovedad.guardia_id !== undefined &&
    String(entradaNovedad.guardia_id).trim() !== ""
      ? String(entradaNovedad.guardia_id)
      : null;

  const fotosNormalizadas = normalizarFotosNovedad(entradaNovedad.fotos);
  const tieneFotosLista = fotosNormalizadas.length > 0;
  const tieneAudioBlob = entradaNovedad.audio_blob instanceof Blob;
  const audioMime = tieneAudioBlob
    ? String(entradaNovedad.audio_mime || entradaNovedad.audio_blob.type || "audio/webm")
    : null;

  const payload = {
    uuid_cliente: uuidCliente,
    ejecucion_ronda_uuid_cliente: entradaNovedad.ejecucion_ronda_uuid_cliente || null,
    guardia_id: guardiaIdNormalizado,
    turno_id: turnoIdNormalizado,
    instalacion_id: String(entradaNovedad.instalacion_id),
    registro_ronda_uuid_cliente: entradaNovedad.registro_ronda_uuid_cliente || null,
    categoria: String(entradaNovedad.categoria || "INCIDENCIA_OPERATIVA"),
    severidad: String(entradaNovedad.severidad || "MEDIA"),
    titulo: String(entradaNovedad.titulo || "").trim(),
    descripcion: String(entradaNovedad.descripcion || "").trim(),
    latitud: entradaNovedad.latitud ?? null,
    longitud: entradaNovedad.longitud ?? null,
    evidencia_base64: tieneFotosLista ? null : entradaNovedad.evidencia_base64 || null,
    evidencia_mime:
      tieneFotosLista || !entradaNovedad.evidencia_base64
        ? null
        : entradaNovedad.evidencia_mime || "image/jpeg",
    fotos: fotosNormalizadas,
    audio_mime: audioMime,
    registrado_en_dispositivo: registradoEn,
  };

  const cantidadFotos = tieneFotosLista
    ? fotosNormalizadas.length
    : payload.evidencia_base64
      ? 1
      : 0;

  const itemCola = {
    uuid_cliente: uuidCliente,
    tipo: "NOVEDAD",
    estado_envio: "PENDIENTE",
    motivo_rechazo: null,
    intentos: 0,
    registrado_en_dispositivo: registradoEn,
    etiqueta: payload.titulo,
    severidad: payload.severidad,
    cantidad_fotos: cantidadFotos,
    tiene_audio: tieneAudioBlob,
    payload,
  };

  const itemHistorial = {
    uuid_cliente: uuidCliente,
    tipo: "NOVEDAD",
    turno_id: payload.turno_id,
    instalacion_id: payload.instalacion_id,
    punto_control_id: null,
    etiqueta: payload.titulo,
    severidad: payload.severidad,
    observacion: payload.descripcion,
    tiene_foto: cantidadFotos > 0,
    cantidad_fotos: cantidadFotos,
    tiene_audio: tieneAudioBlob,
    capturado_sin_conexion: !navigator.onLine,
    estado_sincronizacion: "PENDIENTE",
    motivo_rechazo: null,
    registrado_en_dispositivo: registradoEn,
  };

  const almacenesTx = tieneAudioBlob
    ? [ALMACEN_COLA, ALMACEN_HISTORIAL, ALMACEN_AUDIOS]
    : [ALMACEN_COLA, ALMACEN_HISTORIAL];

  await ejecutarTransaccion(empresaId, almacenesTx, "readwrite", (tx) => {
    tx.objectStore(ALMACEN_COLA).put(itemCola);
    tx.objectStore(ALMACEN_HISTORIAL).put(itemHistorial);
    if (tieneAudioBlob) {
      tx.objectStore(ALMACEN_AUDIOS).put({
        uuid_cliente: uuidCliente,
        blob: entradaNovedad.audio_blob,
        mime: audioMime,
        duracion_segundos: Math.max(0, Number(entradaNovedad.audio_duracion_segundos || 0)),
        tamano_kb: Math.max(1, Math.round(entradaNovedad.audio_blob.size / 1024)),
        creado_en: registradoEn,
      });
    }
  });

  return itemCola;
}

/**
 * Obtiene un ítem específico de `cola_pendientes` por su `uuid_cliente`.
 * @param {string} empresaId
 * @param {string} uuidCliente
 * @returns {Promise<object | null>}
 */
export async function obtenerItemCola(empresaId, uuidCliente) {
  if (!uuidCliente) {
    return null;
  }
  const bd = await abrirBaseDatosEmpresa(empresaId);
  const tx = bd.transaction(ALMACEN_COLA, "readonly");
  const item = await aPromesa(tx.objectStore(ALMACEN_COLA).get(uuidCliente));
  return item || null;
}

/**
 * Obtiene todos los elementos en `cola_pendientes` (filtrables por estado).
 * Los registros en estado `BORRADOR` (punto recién escaneado mientras el guardia agrega novedad/foto)
 * se excluyen cuando `soloPendientes` es `true` para evitar envío prematuro.
 * @param {string} empresaId
 * @param {{soloPendientes?: boolean}} [opciones]
 * @returns {Promise<{rondas: object[], marcajes: object[], novedades: object[], rechazados: object[], borradores: object[], totalPendientes: number}>}
 */
export async function listarPendientes(empresaId, opciones = {}) {
  const { soloPendientes = false } = opciones;
  const bd = await abrirBaseDatosEmpresa(empresaId);
  const tx = bd.transaction(ALMACEN_COLA, "readonly");
  const todos = await aPromesa(tx.objectStore(ALMACEN_COLA).getAll());

  todos.sort((a, b) =>
    String(a.registrado_en_dispositivo).localeCompare(String(b.registrado_en_dispositivo))
  );

  const rondas = [];
  const marcajes = [];
  const novedades = [];
  const rechazados = [];
  const borradores = [];

  for (const item of todos) {
    if (item.estado_envio === "BORRADOR") {
      borradores.push(item);
      continue;
    }
    if (item.estado_envio === "RECHAZADO") {
      rechazados.push(item);
      if (soloPendientes) {
        continue;
      }
    } else if (item.tipo === "RONDA") {
      rondas.push(item);
    } else if (item.tipo === "MARCAJE") {
      marcajes.push(item);
    } else if (item.tipo === "NOVEDAD") {
      novedades.push(item);
    }
  }

  return {
    rondas,
    marcajes,
    novedades,
    rechazados,
    borradores,
    totalPendientes: rondas.length + marcajes.length + novedades.length,
  };
}

/**
 * Cuenta rápidamente cuántos registros están pendientes de sincronización.
 * @param {string} empresaId
 * @returns {Promise<number>}
 */
export async function contarPendientes(empresaId) {
  const { totalPendientes } = await listarPendientes(empresaId, { soloPendientes: true });
  return totalPendientes;
}

/**
 * Elimina de `cola_pendientes` los ítems confirmados por el servidor
 * (`CREADO` o `DUPLICADO_IDEMPOTENTE`) y actualiza el historial local.
 * @param {string} empresaId
 * @param {string[]} uuidsConfirmados
 */
export async function eliminarPendientesConfirmados(empresaId, uuidsConfirmados) {
  if (!Array.isArray(uuidsConfirmados) || uuidsConfirmados.length === 0) {
    return;
  }

  await ejecutarTransaccion(
    empresaId,
    [ALMACEN_COLA, ALMACEN_HISTORIAL, ALMACEN_AUDIOS],
    "readwrite",
    (tx) => {
      const almacenCola = tx.objectStore(ALMACEN_COLA);
      const almacenHistorial = tx.objectStore(ALMACEN_HISTORIAL);
      const almacenAudios = tx.objectStore(ALMACEN_AUDIOS);

      for (const uuid of uuidsConfirmados) {
        almacenCola.delete(uuid);
        almacenAudios.delete(uuid);
        const reqHist = almacenHistorial.get(uuid);
        reqHist.onsuccess = () => {
          const hist = reqHist.result;
          if (hist) {
            hist.estado_sincronizacion = "SINCRONIZADO";
            hist.motivo_rechazo = null;
            almacenHistorial.put(hist);
          }
        };
      }
    }
  );
}

/**
 * Marca un ítem de la cola como `RECHAZADO` por el servidor (evita reintentos infinitos)
 * y refleja el motivo en el historial local.
 * @param {string} empresaId
 * @param {string} uuidCliente
 * @param {string} motivoRechazo
 */
export async function marcarPendienteRechazado(empresaId, uuidCliente, motivoRechazo) {
  await ejecutarTransaccion(
    empresaId,
    [ALMACEN_COLA, ALMACEN_HISTORIAL],
    "readwrite",
    (tx) => {
      const almacenCola = tx.objectStore(ALMACEN_COLA);
      const almacenHistorial = tx.objectStore(ALMACEN_HISTORIAL);

      const reqCola = almacenCola.get(uuidCliente);
      reqCola.onsuccess = () => {
        const item = reqCola.result;
        if (item) {
          item.estado_envio = "RECHAZADO";
          item.motivo_rechazo = motivoRechazo || "Rechazado por validación del servidor.";
          item.intentos = (item.intentos || 0) + 1;
          almacenCola.put(item);
        }
      };

      const reqHist = almacenHistorial.get(uuidCliente);
      reqHist.onsuccess = () => {
        const hist = reqHist.result;
        if (hist) {
          hist.estado_sincronizacion = "RECHAZADO";
          hist.motivo_rechazo = motivoRechazo || "Rechazado por validación del servidor.";
          almacenHistorial.put(hist);
        }
      };
    }
  );
}

/**
 * Descarta un ítem rechazado de la cola tras revisión del guardia.
 * @param {string} empresaId
 * @param {string} uuidCliente
 */
export async function descartarRechazado(empresaId, uuidCliente) {
  await ejecutarTransaccion(empresaId, [ALMACEN_COLA, ALMACEN_AUDIOS], "readwrite", (tx) => {
    tx.objectStore(ALMACEN_COLA).delete(uuidCliente);
    tx.objectStore(ALMACEN_AUDIOS).delete(uuidCliente);
  });
}

/**
 * Lista el historial reciente de marcajes y novedades almacenado en el dispositivo.
 * @param {string} empresaId
 * @param {string | null} [turnoId]
 * @returns {Promise<object[]>}
 */
export async function listarHistorialLocal(empresaId, turnoId = null) {
  const bd = await abrirBaseDatosEmpresa(empresaId);
  const tx = bd.transaction(ALMACEN_HISTORIAL, "readonly");
  const todos = await aPromesa(tx.objectStore(ALMACEN_HISTORIAL).getAll());
  const filtrados = turnoId
    ? todos.filter((item) => String(item.turno_id) === String(turnoId))
    : todos;

  filtrados.sort((a, b) =>
    String(b.registrado_en_dispositivo).localeCompare(String(a.registrado_en_dispositivo))
  );
  return filtrados;
}

/**
 * Cierra todas las conexiones y elimina los datos locales en IndexedDB y storage
 * al cerrar sesión (higiene multi-empresa en dispositivos compartidos).
 * @param {string | null} [empresaId] - Si se omite, elimina todas las bases registradas de CentriQ.
 */
export async function limpiarDatosLocales(empresaId = null, opciones = {}) {
  const { incluirDispositivo = false } = opciones;
  const nombresABorrar = new Set();

  if (incluirDispositivo) {
    await limpiarConfigDispositivo();
    if (conexionDispositivo) {
      try {
        conexionDispositivo.close();
      } catch (_err) {
        // Ignorar
      }
      conexionDispositivo = null;
    }
    nombresABorrar.add(NOMBRE_BD_DISPOSITIVO);
  }

  if (empresaId) {
    nombresABorrar.add(`${PREFIJO_BD}${normalizarEmpresaId(empresaId)}`);
  } else {
    try {
      const registradas = JSON.parse(
        localStorage.getItem(CLAVE_EMPRESAS_REGISTRADAS) || "[]"
      );
      if (Array.isArray(registradas)) {
        for (const id of registradas) {
          nombresABorrar.add(`${PREFIJO_BD}${normalizarEmpresaId(id)}`);
        }
      }
    } catch (_err) {
      // Continuar con conexiones abiertas
    }
    for (const nombre of conexionesAbiertas.keys()) {
      nombresABorrar.add(nombre);
    }
  }

  for (const [nombre, bd] of conexionesAbiertas.entries()) {
    if (!empresaId || nombresABorrar.has(nombre)) {
      try {
        bd.close();
      } catch (_err) {
        // Ignorar si ya estaba cerrada
      }
      conexionesAbiertas.delete(nombre);
    }
  }

  const eliminaciones = Array.from(nombresABorrar).map(
    (nombreBd) =>
      new Promise((resolver) => {
        const req = indexedDB.deleteDatabase(nombreBd);
        req.onsuccess = () => resolver(true);
        req.onerror = () => resolver(false);
        req.onblocked = () => resolver(false);
      })
  );

  await Promise.all(eliminaciones);

  try {
    localStorage.removeItem(CLAVE_EMPRESA_ACTIVA);
    localStorage.removeItem("centriq_access_token");
    localStorage.removeItem("centriq_refresh_token");
    sessionStorage.removeItem("centriq_access_token");
    sessionStorage.removeItem("centriq_refresh_token");
    if (!empresaId) {
      localStorage.removeItem(CLAVE_EMPRESAS_REGISTRADAS);
    }
  } catch (_err) {
    // Ignorar en entornos sin Web Storage
  }
}

/**
 * Módulo de lectura de códigos QR (html5-qrcode), validación criptográfica offline
 * por SHA-256 contra `hash_qr_esperado` y captura de GPS (Geolocation API).
 */

/**
 * Calcula el digest SHA-256 en formato hexadecimal minúsculas usando Web Crypto API.
 * Permite validar códigos QR en subterráneos sin conexión contra `hash_qr_esperado`.
 * @param {string} texto
 * @returns {Promise<string>}
 */
export async function calcularSha256Hex(texto) {
  const codificador = new TextEncoder();
  const datos = codificador.encode(String(texto));
  const bufferHash = await crypto.subtle.digest("SHA-256", datos);
  const arregloBytes = Array.from(new Uint8Array(bufferHash));
  return arregloBytes.map((b) => b.toString(16).padStart(2, "0")).join("");
}

/**
 * Valida offline un token QR escaneado contra la precarga de instalaciones y puntos.
 * Verifica estructura firmada `empresa_id|instalacion_id|punto_id|firma` y coincidencia
 * exacta del hash SHA-256 con `punto.hash_qr_esperado`.
 *
 * @param {string} qrEscaneado
 * @param {Array<object>} instalaciones
 * @param {string | null} [instalacionActivaId]
 * @returns {Promise<{
 *   valido: boolean,
 *   punto: object | null,
 *   instalacion: object | null,
 *   hashCalculado: string,
 *   motivo: string
 * }>}
 */
export async function validarQrOffline(
  qrEscaneado,
  instalaciones = [],
  instalacionActivaId = null
) {
  const tokenLimpio = String(qrEscaneado || "").trim();
  if (!tokenLimpio) {
    return {
      valido: false,
      punto: null,
      instalacion: null,
      hashCalculado: "",
      motivo: "El código QR escaneado está vacío.",
    };
  }

  const partes = tokenLimpio.split("|");
  if (partes.length !== 4 || partes.some((p) => !p.trim())) {
    return {
      valido: false,
      punto: null,
      instalacion: null,
      hashCalculado: "",
      motivo: "Formato de QR inválido. No corresponde a un código firmado de CentriQ.",
    };
  }

  const hashCalculado = await calcularSha256Hex(tokenLimpio);

  for (const instalacion of instalaciones) {
    const puntos = Array.isArray(instalacion.puntos_control)
      ? instalacion.puntos_control
      : [];
    for (const punto of puntos) {
      const hashEsperado = String(punto.hash_qr_esperado || "").trim().toLowerCase();
      if (hashEsperado && hashEsperado === hashCalculado) {
        if (
          instalacionActivaId &&
          String(instalacion.id) !== String(instalacionActivaId)
        ) {
          return {
            valido: false,
            punto,
            instalacion,
            hashCalculado,
            motivo: `Este QR pertenece a "${instalacion.nombre}", no a la instalación del turno activo.`,
          };
        }
        return {
          valido: true,
          punto,
          instalacion,
          hashCalculado,
          motivo: "Punto de control verificado criptográficamente sin conexión.",
        };
      }
    }
  }

  return {
    valido: false,
    punto: null,
    instalacion: null,
    hashCalculado,
    motivo:
      "El QR no coincide con ningún punto de control precargado para tu empresa. Verifica el punto o actualiza la precarga.",
  };
}

/**
 * Captura la posición GPS actual del dispositivo.
 * En subterráneos o sin permiso, resuelve sin lanzar excepción devolviendo coordenadas nulas
 * para no bloquear el registro de la ronda.
 *
 * @param {{tiempoLimiteMs?: number, altaPrecision?: boolean}} [opciones]
 * @returns {Promise<{
 *   latitud: number | null,
 *   longitud: number | null,
 *   precision_gps_metros: number | null,
 *   error: string | null
 * }>}
 */
export function obtenerPosicionGps(opciones = {}) {
  const { tiempoLimiteMs = 8000, altaPrecision = true } = opciones;

  if (typeof navigator === "undefined" || !("geolocation" in navigator)) {
    return Promise.resolve({
      latitud: null,
      longitud: null,
      precision_gps_metros: null,
      error: "Geolocalización no disponible en este navegador.",
    });
  }

  return new Promise((resolver) => {
    navigator.geolocation.getCurrentPosition(
      (posicion) => {
        const lat = Number(posicion.coords.latitude.toFixed(6));
        const lon = Number(posicion.coords.longitude.toFixed(6));
        const precision = Number.isFinite(posicion.coords.accuracy)
          ? Number(posicion.coords.accuracy.toFixed(2))
          : null;
        resolver({
          latitud: lat,
          longitud: lon,
          precision_gps_metros: precision,
          error: null,
        });
      },
      (err) => {
        let mensaje = "Sin señal GPS disponible.";
        if (err.code === err.PERMISSION_DENIED) {
          mensaje = "Permiso de ubicación denegado.";
        } else if (err.code === err.TIMEOUT) {
          mensaje = "Tiempo de espera GPS agotado (zona sin cobertura satelital).";
        }
        resolver({
          latitud: null,
          longitud: null,
          precision_gps_metros: null,
          error: mensaje,
        });
      },
      {
        enableHighAccuracy: altaPrecision,
        timeout: tiempoLimiteMs,
        maximumAge: 15000,
      }
    );
  });
}

/**
 * Controlador encapsulado sobre `Html5Qrcode` para iniciar/detener la cámara trasera
 * y evitar lecturas duplicadas consecutivas del mismo código.
 */
export class ControladorLectorQr {
  /**
   * @param {string} idContenedor
   */
  constructor(idContenedor) {
    this.idContenedor = idContenedor;
    this._instancia = null;
    this._activo = false;
    this._ultimoTexto = "";
    this._ultimaMarcaMs = 0;
  }

  /**
   * Indica si la cámara está actualmente escaneando.
   * @returns {boolean}
   */
  estaActivo() {
    return this._activo;
  }

  /**
   * Inicia el escaneo de QR con cámara trasera (`environment`).
   * @param {(textoQr: string) => void} alDetectarQr
   * @param {(mensajeError: string) => void} [alError]
   */
  async iniciar(alDetectarQr, alError = () => {}) {
    if (this._activo) {
      return;
    }

    const ConstructorQr = window.Html5Qrcode;
    if (typeof ConstructorQr !== "function") {
      alError(
        "La librería de escaneo QR (html5-qrcode) no está disponible. Usa el ingreso de contingencia o reconecta para precargarla."
      );
      return;
    }

    try {
      this._instancia = new ConstructorQr(this.idContenedor, { verbose: false });
      const configuracion = {
        fps: 10,
        qrbox: { width: 240, height: 240 },
        aspectRatio: 1.0,
      };

      await this._instancia.start(
        { facingMode: "environment" },
        configuracion,
        (textoDecodificado) => {
          const ahora = Date.now();
          // Antirrebote de 2.5 segundos para el mismo QR
          if (
            textoDecodificado === this._ultimoTexto &&
            ahora - this._ultimaMarcaMs < 2500
          ) {
            return;
          }
          this._ultimoTexto = textoDecodificado;
          this._ultimaMarcaMs = ahora;
          alDetectarQr(textoDecodificado);
        },
        () => {
          // Errores de frame sin QR son normales durante el escaneo continuo
        }
      );

      this._activo = true;
    } catch (error) {
      this._activo = false;
      const detalle = error?.message || String(error);
      alError(`No se pudo iniciar la cámara: ${detalle}`);
    }
  }

  /**
   * Detiene la cámara y libera los recursos de video.
   */
  async detener() {
    if (!this._instancia) {
      this._activo = false;
      return;
    }
    try {
      if (this._activo) {
        await this._instancia.stop();
      }
      await this._instancia.clear();
    } catch (_err) {
      // Ignorar errores al liberar si ya estaba detenida
    } finally {
      this._activo = false;
      this._instancia = null;
    }
  }
}

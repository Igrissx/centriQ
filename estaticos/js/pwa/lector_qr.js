/**
 * Módulo de lectura de códigos QR (html5-qrcode), validación criptográfica offline
 * por SHA-256 contra `hash_qr_esperado`, cálculo de `pin_hash` offline y captura de GPS.
 */

export const PREFIJO_HASH_PIN = "centriq-pin-v1";

/** Constantes SHA-256 (FIPS 180-4) para fallback en contextos HTTP LAN sin `crypto.subtle`. */
const K_SHA256 = new Uint32Array([
  0x428a2f98, 0x71374491, 0xb5c0fbcf, 0xe9b5dba5, 0x3956c25b, 0x59f111f1, 0x923f82a4, 0xab1c5ed5,
  0xd807aa98, 0x12835b01, 0x243185be, 0x550c7dc3, 0x72be5d74, 0x80deb1fe, 0x9bdc06a7, 0xc19bf174,
  0xe49b69c1, 0xefbe4786, 0x0fc19dc6, 0x240ca1cc, 0x2de92c6f, 0x4a7484aa, 0x5cb0a9dc, 0x76f988da,
  0x983e5152, 0xa831c66d, 0xb00327c8, 0xbf597fc7, 0xc6e00bf3, 0xd5a79147, 0x06ca6351, 0x14292967,
  0x27b70a85, 0x2e1b2138, 0x4d2c6dfc, 0x53380d13, 0x650a7354, 0x766a0abb, 0x81c2c92e, 0x92722c85,
  0xa2bfe8a1, 0xa81a664b, 0xc24b8b70, 0xc76c51a3, 0xd192e819, 0xd6990624, 0xf40e3585, 0x106aa070,
  0x19a4c116, 0x1e376c08, 0x2748774c, 0x34b0bcb5, 0x391c0cb3, 0x4ed8aa4a, 0x5b9cca4f, 0x682e6ff3,
  0x748f82ee, 0x78a5636f, 0x84c87814, 0x8cc70208, 0x90befffa, 0xa4506ceb, 0xbef9a3f7, 0xc67178f2,
]);

/**
 * Codifica una cadena en bytes UTF-8 (usa TextEncoder si está disponible).
 * @param {string} texto
 * @returns {Uint8Array}
 */
function codificarUtf8(texto) {
  if (typeof TextEncoder !== "undefined") {
    return new TextEncoder().encode(texto);
  }
  const escapado = unescape(encodeURIComponent(texto));
  const bytes = new Uint8Array(escapado.length);
  for (let i = 0; i < escapado.length; i += 1) {
    bytes[i] = escapado.charCodeAt(i);
  }
  return bytes;
}

/**
 * Implementación pura en JavaScript de SHA-256 (FIPS 180-4) para contextos sin `crypto.subtle`
 * (por ejemplo pruebas locales sobre HTTP LAN).
 * @param {string} texto
 * @returns {string} Digest hexadecimal minúsculas de 64 caracteres
 */
export function sha256PuroJsHex(texto) {
  const bytes = codificarUtf8(String(texto));
  const longitudBits = bytes.length * 8;
  const longitudBloques = Math.ceil((bytes.length + 9) / 64) * 64;
  const buffer = new Uint8Array(longitudBloques);
  buffer.set(bytes);
  buffer[bytes.length] = 0x80;

  const vista = new DataView(buffer.buffer);
  const bitsAltos = Math.floor(longitudBits / 0x100000000);
  const bitsBajos = longitudBits >>> 0;
  vista.setUint32(longitudBloques - 8, bitsAltos, false);
  vista.setUint32(longitudBloques - 4, bitsBajos, false);

  let h0 = 0x6a09e667;
  let h1 = 0xbb67ae85;
  let h2 = 0x3c6ef372;
  let h3 = 0xa54ff53a;
  let h4 = 0x510e527f;
  let h5 = 0x9b05688c;
  let h6 = 0x1f83d9ab;
  let h7 = 0x5be0cd19;

  const w = new Uint32Array(64);

  for (let offset = 0; offset < longitudBloques; offset += 64) {
    for (let i = 0; i < 16; i += 1) {
      w[i] = vista.getUint32(offset + i * 4, false);
    }
    for (let i = 16; i < 64; i += 1) {
      const w15 = w[i - 15];
      const s0 = ((w15 >>> 7) | (w15 << 25)) ^ ((w15 >>> 18) | (w15 << 14)) ^ (w15 >>> 3);
      const w2 = w[i - 2];
      const s1 = ((w2 >>> 17) | (w2 << 15)) ^ ((w2 >>> 19) | (w2 << 13)) ^ (w2 >>> 10);
      w[i] = (w[i - 16] + s0 + w[i - 7] + s1) >>> 0;
    }

    let a = h0;
    let b = h1;
    let c = h2;
    let d = h3;
    let e = h4;
    let f = h5;
    let g = h6;
    let h = h7;

    for (let i = 0; i < 64; i += 1) {
      const S1 = ((e >>> 6) | (e << 26)) ^ ((e >>> 11) | (e << 21)) ^ ((e >>> 25) | (e << 7));
      const ch = (e & f) ^ (~e & g);
      const temp1 = (h + S1 + ch + K_SHA256[i] + w[i]) >>> 0;
      const S0 = ((a >>> 2) | (a << 30)) ^ ((a >>> 13) | (a << 19)) ^ ((a >>> 22) | (a << 10));
      const maj = (a & b) ^ (a & c) ^ (b & c);
      const temp2 = (S0 + maj) >>> 0;

      h = g;
      g = f;
      f = e;
      e = (d + temp1) >>> 0;
      d = c;
      c = b;
      b = a;
      a = (temp1 + temp2) >>> 0;
    }

    h0 = (h0 + a) >>> 0;
    h1 = (h1 + b) >>> 0;
    h2 = (h2 + c) >>> 0;
    h3 = (h3 + d) >>> 0;
    h4 = (h4 + e) >>> 0;
    h5 = (h5 + f) >>> 0;
    h6 = (h6 + g) >>> 0;
    h7 = (h7 + h) >>> 0;
  }

  return [h0, h1, h2, h3, h4, h5, h6, h7]
    .map((v) => v.toString(16).padStart(8, "0"))
    .join("");
}

/**
 * Calcula el digest SHA-256 en formato hexadecimal minúsculas usando Web Crypto API,
 * con fallback automático puro JS (FIPS 180-4) si no existe contexto seguro.
 * @param {string} texto
 * @returns {Promise<string>}
 */
export async function calcularSha256Hex(texto) {
  const cadena = String(texto);
  if (typeof globalThis !== "undefined" && globalThis.crypto?.subtle?.digest) {
    const datos = codificarUtf8(cadena);
    const bufferHash = await globalThis.crypto.subtle.digest("SHA-256", datos);
    const arregloBytes = Array.from(new Uint8Array(bufferHash));
    return arregloBytes.map((b) => b.toString(16).padStart(2, "0")).join("");
  }
  return sha256PuroJsHex(cadena);
}

/**
 * Calcula el `pin_hash` de un guardia usando la fórmula criptográfica exacta de CentriQ:
 * `SHA-256(UTF-8("centriq-pin-v1:" + sal_pin.trim().toLowerCase() + ":" + pin4.trim()))`
 * -> hex minúsculas (64 caracteres).
 * @param {string} salPin
 * @param {string} pin4
 * @returns {Promise<string>}
 */
export async function calcularPinHash(salPin, pin4) {
  const salLimpia = String(salPin || "").trim().toLowerCase();
  const pinLimpio = String(pin4 || "").trim();
  if (!salLimpia || !/^\d{4}$/.test(pinLimpio)) {
    return "";
  }
  const mensaje = `${PREFIJO_HASH_PIN}:${salLimpia}:${pinLimpio}`;
  return calcularSha256Hex(mensaje);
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

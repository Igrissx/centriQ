/**
 * Módulo de grabación de notas de audio en terreno (`MediaRecorder`) para CentriQ Guardia.
 *
 * Reglas de seguridad y contrato v2.1:
 * - Duración máxima: 60 segundos (`MAX_SEGUNDOS_AUDIO`).
 * - Tamaño máximo: 3 MB (`MAX_BYTES_AUDIO`), alineado con `CENTRIQ_MAX_BYTES_AUDIO`.
 * - Formatos permitidos: `audio/webm`, `audio/ogg`, `audio/mp4`, `audio/mpeg`.
 * - Libera siempre el micrófono al detener, cancelar o ante errores.
 */

export const MAX_SEGUNDOS_AUDIO = 60;
export const MAX_BYTES_AUDIO = 3 * 1024 * 1024;
const BITRATE_AUDIO_BPS = 32000;

const MIMES_PREFERIDOS = [
  "audio/webm;codecs=opus",
  "audio/webm",
  "audio/ogg;codecs=opus",
  "audio/ogg",
  "audio/mp4",
  "audio/mpeg",
];

const MIMES_PERMITIDOS_NORMALIZADOS = new Set([
  "audio/webm",
  "audio/ogg",
  "audio/mp4",
  "audio/x-m4a",
  "audio/m4a",
  "audio/mpeg",
  "audio/mp3",
]);

/**
 * Indica si el navegador actual soporta captura de audio con `MediaRecorder`.
 * @returns {boolean}
 */
export function soportaGrabacionAudio() {
  return (
    typeof window !== "undefined" &&
    typeof MediaRecorder !== "undefined" &&
    Boolean(navigator?.mediaDevices?.getUserMedia)
  );
}

/**
 * Normaliza un tipo MIME de audio quitando sufijos de códecs (`;codecs=opus`)
 * y validando que pertenezca a la lista aceptada por el backend.
 * @param {string | null | undefined} mimeBruto
 * @returns {string}
 */
export function normalizarMimeAudio(mimeBruto) {
  const base = String(mimeBruto || "")
    .split(";")[0]
    .trim()
    .toLowerCase();
  if (MIMES_PERMITIDOS_NORMALIZADOS.has(base)) {
    return base;
  }
  return "audio/webm";
}

/**
 * Selecciona el primer MIME soportado por `MediaRecorder` en el dispositivo actual.
 * @returns {string | null}
 */
function elegirMimeSoportado() {
  if (typeof MediaRecorder === "undefined" || typeof MediaRecorder.isTypeSupported !== "function") {
    return null;
  }
  for (const mime of MIMES_PREFERIDOS) {
    try {
      if (MediaRecorder.isTypeSupported(mime)) {
        return mime;
      }
    } catch (_err) {
      // Continuar probando el siguiente MIME
    }
  }
  return null;
}

/**
 * Convierte un `Blob` de audio a cadena Base64 limpia (sin prefijo `data:...;base64,`).
 * @param {Blob} blob
 * @returns {Promise<string>}
 */
export function blobABase64(blob) {
  return new Promise((resolver, rechazar) => {
    if (!(blob instanceof Blob)) {
      rechazar(new Error("El audio proporcionado no es un Blob válido."));
      return;
    }
    const lector = new FileReader();
    lector.onloadend = () => {
      const resultado = String(lector.result || "");
      const indiceComa = resultado.indexOf(",");
      resolver(indiceComa >= 0 ? resultado.slice(indiceComa + 1) : resultado);
    };
    lector.onerror = () => {
      rechazar(new Error("No se pudo codificar el audio para sincronización."));
    };
    lector.readAsDataURL(blob);
  });
}

/**
 * Formatea segundos como `MM:SS`.
 * @param {number} segundos
 * @returns {string}
 */
export function formatearDuracionAudio(segundos) {
  const seg = Math.max(0, Math.floor(Number(segundos || 0)));
  const min = Math.floor(seg / 60);
  const resto = seg % 60;
  return `${String(min).padStart(2, "0")}:${String(resto).padStart(2, "0")}`;
}

/**
 * Controlador reutilizable de grabación de voz con `MediaRecorder`.
 */
export class ControladorGrabadorAudio {
  /**
   * @param {{
   *   alTick?: (segundos: number) => void,
   *   alTerminar?: (resultado: {blob: Blob, mime: string, duracion_segundos: number, tamano_kb: number, alcanzoLimite: boolean}) => void,
   *   alError?: (mensaje: string) => void
   * }} [callbacks]
   */
  constructor(callbacks = {}) {
    this.alTick = callbacks.alTick || (() => {});
    this.alTerminar = callbacks.alTerminar || (() => {});
    this.alError = callbacks.alError || (() => {});
    this.stream = null;
    this.recorder = null;
    this.fragmentos = [];
    this.iniciadoEnMs = 0;
    this.temporizador = null;
    this.cancelado = false;
    this.alcanzoLimite = false;
  }

  estaGrabando() {
    return Boolean(this.recorder && this.recorder.state === "recording");
  }

  async iniciar() {
    if (this.estaGrabando()) {
      return true;
    }
    if (!soportaGrabacionAudio()) {
      this.alError("Este navegador no soporta grabación de audio.");
      return false;
    }

    this.cancelado = false;
    this.alcanzoLimite = false;
    this.fragmentos = [];

    try {
      this.stream = await navigator.mediaDevices.getUserMedia({ audio: true });
    } catch (err) {
      const nombre = err?.name || "";
      if (nombre === "NotAllowedError" || nombre === "PermissionDeniedError") {
        this.alError("Permiso de micrófono denegado. Habilítalo en el navegador para grabar audio.");
      } else if (nombre === "NotFoundError" || nombre === "DevicesNotFoundError") {
        this.alError("No se detectó un micrófono disponible en este dispositivo.");
      } else {
        this.alError("No se pudo acceder al micrófono del dispositivo.");
      }
      this._liberarRecursos();
      return false;
    }

    try {
      const mimeElegido = elegirMimeSoportado();
      const opciones = { audioBitsPerSecond: BITRATE_AUDIO_BPS };
      if (mimeElegido) {
        opciones.mimeType = mimeElegido;
      }

      this.recorder = new MediaRecorder(this.stream, opciones);
      this.iniciadoEnMs = Date.now();

      this.recorder.ondataavailable = (evento) => {
        if (evento.data && evento.data.size > 0) {
          this.fragmentos.push(evento.data);
        }
      };

      this.recorder.onerror = () => {
        this._limpiarTemporizador();
        this._liberarRecursos();
        this.alError("Ocurrió un error al grabar la nota de audio.");
      };

      this.recorder.onstop = () => {
        this._limpiarTemporizador();
        const duracionSeg = Math.max(
          1,
          Math.min(MAX_SEGUNDOS_AUDIO, Math.round((Date.now() - this.iniciadoEnMs) / 1000))
        );
        const mimeFinal = normalizarMimeAudio(
          this.recorder?.mimeType || mimeElegido || this.fragmentos[0]?.type
        );
        const blob = new Blob(this.fragmentos, { type: mimeFinal });
        const fueCancelado = this.cancelado;
        const llegoAlLimite = this.alcanzoLimite;

        this.fragmentos = [];
        this._liberarRecursos();

        if (fueCancelado) {
          return;
        }
        if (blob.size < 12) {
          this.alError("La grabación quedó vacía. Intenta grabar nuevamente.");
          return;
        }
        if (blob.size > MAX_BYTES_AUDIO) {
          this.alError("El audio excede el máximo permitido de 3 MB. Graba una nota más breve.");
          return;
        }

        this.alTerminar({
          blob,
          mime: mimeFinal,
          duracion_segundos: duracionSeg,
          tamano_kb: Math.max(1, Math.round(blob.size / 1024)),
          alcanzoLimite: llegoAlLimite,
        });
      };

      this.recorder.start(250);
      this.alTick(0);

      this.temporizador = setInterval(() => {
        const transcurridos = Math.floor((Date.now() - this.iniciadoEnMs) / 1000);
        this.alTick(Math.min(transcurridos, MAX_SEGUNDOS_AUDIO));
        if (transcurridos >= MAX_SEGUNDOS_AUDIO) {
          this.alcanzoLimite = true;
          this.detener();
        }
      }, 250);

      return true;
    } catch (_err) {
      this._liberarRecursos();
      this.alError("No se pudo iniciar la grabación de audio en este navegador.");
      return false;
    }
  }

  detener() {
    this._limpiarTemporizador();
    if (this.recorder && this.recorder.state === "recording") {
      try {
        this.recorder.stop();
      } catch (_err) {
        this._liberarRecursos();
      }
    } else {
      this._liberarRecursos();
    }
  }

  cancelar() {
    this.cancelado = true;
    this.detener();
  }

  _limpiarTemporizador() {
    if (this.temporizador) {
      clearInterval(this.temporizador);
      this.temporizador = null;
    }
  }

  _liberarRecursos() {
    if (this.stream) {
      try {
        this.stream.getTracks().forEach((track) => track.stop());
      } catch (_err) {
        // Ignorar errores al cerrar pista
      }
      this.stream = null;
    }
    this.recorder = null;
  }
}

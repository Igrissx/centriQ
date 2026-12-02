/**
 * Módulo de captura y compresión de fotografías de evidencia en terreno.
 *
 * Reglas CentriQ:
 * - Redimensionar en `<canvas>` a máximo 800px en el lado mayor (manteniendo proporción).
 * - Comprimir a `image/jpeg` con calidad `0.7`.
 * - Devolver `evidencia_base64` (Base64 limpio para el contrato JSON) y `evidencia_mime: "image/jpeg"`.
 */

const LADO_MAXIMO_PX = 800;
const CALIDAD_JPEG = 0.7;
const MIME_SALIDA = "image/jpeg";

/**
 * Carga un archivo `File` o `Blob` como `HTMLImageElement`.
 * @param {File | Blob} archivo
 * @returns {Promise<HTMLImageElement>}
 */
function cargarImagenDesdeArchivo(archivo) {
  return new Promise((resolver, rechazar) => {
    const urlObjeto = URL.createObjectURL(archivo);
    const imagen = new Image();

    imagen.onload = () => {
      URL.revokeObjectURL(urlObjeto);
      resolver(imagen);
    };

    imagen.onerror = () => {
      URL.revokeObjectURL(urlObjeto);
      rechazar(new Error("El archivo seleccionado no es una imagen válida."));
    };

    imagen.src = urlObjeto;
  });
}

/**
 * Calcula las dimensiones finales respetando el límite máximo de 800px en el lado mayor.
 * @param {number} anchoOriginal
 * @param {number} altoOriginal
 * @param {number} maximoPx
 * @returns {{ancho: number, alto: number}}
 */
function calcularDimensionesEscaladas(anchoOriginal, altoOriginal, maximoPx = LADO_MAXIMO_PX) {
  if (anchoOriginal <= maximoPx && altoOriginal <= maximoPx) {
    return { ancho: anchoOriginal, alto: altoOriginal };
  }

  if (anchoOriginal >= altoOriginal) {
    const factor = maximoPx / anchoOriginal;
    return {
      ancho: maximoPx,
      alto: Math.max(1, Math.round(altoOriginal * factor)),
    };
  }

  const factor = maximoPx / altoOriginal;
  return {
    ancho: Math.max(1, Math.round(anchoOriginal * factor)),
    alto: maximoPx,
  };
}

/**
 * Comprime una fotografía capturada desde cámara o galería usando `<canvas>`
 * a máximo 800px (lado mayor) y `image/jpeg` calidad `0.7`.
 *
 * @param {File | Blob} archivo
 * @returns {Promise<{
 *   evidencia_base64: string,
 *   evidencia_mime: "image/jpeg",
 *   vista_previa_data_url: string,
 *   ancho: number,
 *   alto: number,
 *   tamano_kb: number
 * }>}
 */
export async function comprimirFotoEvidencia(archivo) {
  if (!archivo) {
    throw new Error("No se proporcionó ninguna fotografía.");
  }

  if (archivo.type && !archivo.type.startsWith("image/")) {
    throw new Error("Solo se permiten archivos de imagen como evidencia.");
  }

  const imagen = await cargarImagenDesdeArchivo(archivo);
  const { ancho, alto } = calcularDimensionesEscaladas(
    imagen.naturalWidth || imagen.width,
    imagen.naturalHeight || imagen.height,
    LADO_MAXIMO_PX
  );

  const lienzo = document.createElement("canvas");
  lienzo.width = ancho;
  lienzo.height = alto;

  const contexto = lienzo.getContext("2d");
  if (!contexto) {
    throw new Error("No se pudo inicializar el contexto gráfico para comprimir la foto.");
  }

  // Fondo sólido para imágenes con transparencia (PNG/WebP) al convertir a JPEG
  contexto.fillStyle = "#0F172A";
  contexto.fillRect(0, 0, ancho, alto);
  contexto.drawImage(imagen, 0, 0, ancho, alto);

  const dataUrl = lienzo.toDataURL(MIME_SALIDA, CALIDAD_JPEG);
  const prefijo = `data:${MIME_SALIDA};base64,`;
  const evidenciaBase64 = dataUrl.startsWith(prefijo)
    ? dataUrl.slice(prefijo.length)
    : dataUrl.split(",")[1] || "";

  const tamanoBytesAprox = Math.round((evidenciaBase64.length * 3) / 4);

  return {
    evidencia_base64: evidenciaBase64,
    evidencia_mime: MIME_SALIDA,
    vista_previa_data_url: dataUrl,
    ancho,
    alto,
    tamano_kb: Math.max(1, Math.round(tamanoBytesAprox / 1024)),
  };
}

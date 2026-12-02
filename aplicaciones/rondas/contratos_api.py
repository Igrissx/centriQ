"""Contratos JSON tipados (fuente única de verdad) para la API móvil Offline-First de CentriQ.

Versión de contrato: 2.0 (soporte de Modo Dispositivo por Instalación con PIN de 4 dígitos
y compatibilidad retroactiva con sesiones de usuario).

Endpoints cubiertos:
    - ``POST /api/v1/movil/dispositivo/vincular/``
    - ``GET  /api/v1/movil/precarga/``
    - ``POST /api/v1/movil/sincronizar/``

Cabecera de autenticación de dispositivo:
    - Primaria: ``X-Dispositivo-Token: <token_dispositivo>``
    - Alias compatible: ``Authorization: Dispositivo <token_dispositivo>``

Fórmula criptográfica única de ``pin_hash`` (Python y JS):
    ``SHA-256(UTF-8("centriq-pin-v1:" + sal_pin.strip().lower() + ":" + pin_4_digitos.strip()))``
    -> digest hexadecimal en minúsculas de 64 caracteres.
    Nunca se transmite ni se persiste el PIN ni el RUT en texto plano en la PWA / IndexedDB.
"""
from __future__ import annotations

from typing import Literal, NotRequired, TypedDict

PREFIJO_HASH_PIN: str = "centriq-pin-v1"
CABECERA_TOKEN_DISPOSITIVO: str = "X-Dispositivo-Token"
ESQUEMA_AUTH_DISPOSITIVO: str = "Dispositivo"


# =============================================================================
# 0. POST /api/v1/movil/dispositivo/vincular/
# =============================================================================
class PeticionVincularDispositivo(TypedDict):
    codigo_vinculacion: str
    nombre_dispositivo: NotRequired[str]


class ContratoDispositivoVinculado(TypedDict):
    id: str
    nombre_dispositivo: str
    vinculado_en: str


class ContratoEmpresaVinculacion(TypedDict):
    id: str
    nombre: str
    zona_horaria: str
    sal_pin: str


class ContratoInstalacionVinculacion(TypedDict):
    id: str
    codigo: str
    nombre: str
    direccion: str


class RespuestaVincularDispositivo(TypedDict):
    dispositivo: ContratoDispositivoVinculado
    token_dispositivo: str
    empresa: ContratoEmpresaVinculacion
    instalacion: ContratoInstalacionVinculacion


# =============================================================================
# 1. GET /api/v1/movil/precarga/
# =============================================================================
class ContratoEmpresaPrecarga(TypedDict):
    id: str
    nombre: str
    zona_horaria: str
    sal_pin: NotRequired[str]
    estado_contrato: Literal["ACTIVO", "POR_VENCER", "SUSPENDIDO", "VENCIDO"]
    permite_operacion: bool


class ContratoDispositivoPrecarga(TypedDict):
    id: str
    nombre_dispositivo: str
    instalacion_id: str


class ContratoGuardiaPrecarga(TypedDict):
    id: str
    usuario: str
    nombre_completo: str
    rol: str


class ContratoGuardiaPinPrecarga(TypedDict):
    """Identidad mínima de guardia para validación offline de PIN (sin PIN ni RUT planos)."""

    id: str
    nombre_completo: str
    pin_hash: str


class ContratoPuntoControlPrecarga(TypedDict):
    id: str
    codigo_interno: str
    nombre: str
    ubicacion_detalle: str
    orden_secuencial: int
    latitud: float | None
    longitud: float | None
    requiere_foto: bool
    hash_qr_esperado: str


class ContratoInstalacionPrecarga(TypedDict):
    id: str
    codigo: str
    nombre: str
    direccion: str
    latitud_referencia: float | None
    longitud_referencia: float | None
    radio_geocerca_metros: int
    tolerancia_atraso_minutos: int
    frecuencia_ronda_minutos: int
    sin_rondas_desde: str | None
    sin_rondas_hasta: str | None
    puntos_control: list[ContratoPuntoControlPrecarga]


class ContratoTurnoPrecarga(TypedDict):
    id: str
    instalacion_id: str
    guardia_id: NotRequired[str | None]
    inicio_programado: str
    fin_programado: str
    intervalo_ronda_minutos: int
    tolerancia_atraso_minutos: int
    estado: Literal["PROGRAMADO", "EN_CURSO"]


class RespuestaPrecargaMovil(TypedDict):
    version_esquema: str
    modo: NotRequired[Literal["DISPOSITIVO", "USUARIO"]]
    generado_en: str
    empresa: ContratoEmpresaPrecarga
    dispositivo: NotRequired[ContratoDispositivoPrecarga | None]
    instalacion: NotRequired[ContratoInstalacionPrecarga | None]
    guardia: ContratoGuardiaPrecarga | None
    guardias: NotRequired[list[ContratoGuardiaPinPrecarga]]
    turnos_activos: list[ContratoTurnoPrecarga]
    instalaciones: list[ContratoInstalacionPrecarga]


# =============================================================================
# 2. POST /api/v1/movil/sincronizar/
# =============================================================================
class EntradaEjecucionRonda(TypedDict):
    uuid_cliente: str
    instalacion_id: str
    guardia_id: NotRequired[str | None]
    turno_id: NotRequired[str | None]
    estado: NotRequired[Literal["EN_CURSO", "FINALIZADA", "COMPLETADA", "INCOMPLETA"]]
    iniciada_en_dispositivo: str
    finalizada_en_dispositivo: NotRequired[str | None]
    duracion_segundos: NotRequired[int | None]
    puntos_esperados: NotRequired[int]
    puntos_marcados: NotRequired[int]
    observacion_cierre: NotRequired[str]


class EntradaMarcajeRonda(TypedDict):
    uuid_cliente: str
    ejecucion_ronda_uuid_cliente: NotRequired[str | None]
    guardia_id: NotRequired[str | None]
    turno_id: NotRequired[str | None]
    instalacion_id: str
    punto_control_id: str
    qr_escaneado: str
    latitud: NotRequired[float | None]
    longitud: NotRequired[float | None]
    precision_gps_metros: NotRequired[float | None]
    segundos_desde_anterior: NotRequired[int | None]
    capturado_sin_conexion: NotRequired[bool]
    sin_novedad: NotRequired[bool]
    observacion: NotRequired[str]
    evidencia_base64: NotRequired[str | None]
    evidencia_mime: NotRequired[str | None]
    registrado_en_dispositivo: str


class EntradaFotoNovedad(TypedDict):
    uuid_cliente: str
    orden: NotRequired[int]
    evidencia_base64: str
    evidencia_mime: str


class EntradaNovedadRonda(TypedDict):
    uuid_cliente: str
    ejecucion_ronda_uuid_cliente: NotRequired[str | None]
    guardia_id: NotRequired[str | None]
    turno_id: NotRequired[str | None]
    instalacion_id: str
    registro_ronda_uuid_cliente: NotRequired[str | None]
    categoria: NotRequired[str]
    severidad: NotRequired[Literal["BAJA", "MEDIA", "ALTA", "CRITICA"]]
    titulo: str
    descripcion: str
    latitud: NotRequired[float | None]
    longitud: NotRequired[float | None]
    evidencia_base64: NotRequired[str | None]
    evidencia_mime: NotRequired[str | None]
    fotos: NotRequired[list[EntradaFotoNovedad]]
    audio_base64: NotRequired[str | None]
    audio_mime: NotRequired[str | None]
    registrado_en_dispositivo: str


class PeticionSincronizarMovil(TypedDict):
    dispositivo_id: str
    enviado_en_dispositivo: str
    guardia_id: NotRequired[str | None]
    rondas: NotRequired[list[EntradaEjecucionRonda]]
    marcajes: NotRequired[list[EntradaMarcajeRonda]]
    novedades: NotRequired[list[EntradaNovedadRonda]]


class ResultadoItemSincronizado(TypedDict):
    uuid_cliente: str
    estado: Literal["CREADO", "ACTUALIZADO", "DUPLICADO_IDEMPOTENTE", "RECHAZADO"]
    id_servidor: str | None
    estado_validacion: str | None
    motivo_rechazo: str | None


class RespuestaSincronizarMovil(TypedDict):
    sincronizado_en_servidor: str
    resumen: dict[str, int]
    rondas: list[ResultadoItemSincronizado]
    marcajes: list[ResultadoItemSincronizado]
    novedades: list[ResultadoItemSincronizado]

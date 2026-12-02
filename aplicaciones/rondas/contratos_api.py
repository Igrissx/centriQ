"""Contratos JSON tipados (fuente única de verdad) para la API móvil Offline-First de CentriQ.

Endpoints cubiertos:
    - ``GET /api/v1/movil/precarga/``
    - ``POST /api/v1/movil/sincronizar/``
"""
from __future__ import annotations

from typing import Literal, NotRequired, TypedDict


# =============================================================================
# 1. GET /api/v1/movil/precarga/
# =============================================================================
class ContratoEmpresaPrecarga(TypedDict):
    id: str
    nombre: str
    zona_horaria: str
    estado_contrato: Literal["ACTIVO", "POR_VENCER", "SUSPENDIDO", "VENCIDO"]
    permite_operacion: bool


class ContratoGuardiaPrecarga(TypedDict):
    id: str
    usuario: str
    nombre_completo: str
    rol: str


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
    inicio_programado: str
    fin_programado: str
    intervalo_ronda_minutos: int
    tolerancia_atraso_minutos: int
    estado: Literal["PROGRAMADO", "EN_CURSO"]


class RespuestaPrecargaMovil(TypedDict):
    version_esquema: str
    generado_en: str
    empresa: ContratoEmpresaPrecarga
    guardia: ContratoGuardiaPrecarga
    turnos_activos: list[ContratoTurnoPrecarga]
    instalaciones: list[ContratoInstalacionPrecarga]


# =============================================================================
# 2. POST /api/v1/movil/sincronizar/
# =============================================================================
class EntradaEjecucionRonda(TypedDict):
    uuid_cliente: str
    instalacion_id: str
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
    turno_id: NotRequired[str | None]
    instalacion_id: str
    punto_control_id: str
    qr_escaneado: str
    latitud: NotRequired[float | None]
    longitud: NotRequired[float | None]
    precision_gps_metros: NotRequired[float | None]
    segundos_desde_anterior: NotRequired[int | None]
    capturado_sin_conexion: NotRequired[bool]
    observacion: NotRequired[str]
    evidencia_base64: NotRequired[str | None]
    evidencia_mime: NotRequired[str | None]
    registrado_en_dispositivo: str


class EntradaNovedadRonda(TypedDict):
    uuid_cliente: str
    ejecucion_ronda_uuid_cliente: NotRequired[str | None]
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
    registrado_en_dispositivo: str


class PeticionSincronizarMovil(TypedDict):
    dispositivo_id: str
    enviado_en_dispositivo: str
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

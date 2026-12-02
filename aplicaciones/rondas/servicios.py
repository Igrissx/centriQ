"""Servicios de precarga segura y sincronización idempotente Offline-First de CentriQ."""
from __future__ import annotations

import base64
import binascii
import io
import logging
import math
import uuid
from datetime import date, datetime, timedelta
from decimal import Decimal
from typing import Any

from django.conf import settings
from django.core.exceptions import PermissionDenied, ValidationError
from django.core.files.base import ContentFile
from django.db import IntegrityError, transaction
from django.db.models import Count, Prefetch, Q
from django.http import Http404
from django.utils import timezone
from PIL import Image, UnidentifiedImageError

from aplicaciones.comun.seguridad_qr import validar_codigo_qr_firmado
from aplicaciones.contratos.servicios import validar_contrato_operativo
from aplicaciones.cuentas.models import AuditoriaAccion, Empresa, Usuario
from aplicaciones.cuentas.servicios import calcular_pin_hash, registrar_auditoria
from aplicaciones.operaciones.models import (
    DispositivoInstalacion,
    Instalacion,
    PuntoControl,
    Turno,
)
from aplicaciones.rondas.contratos_api import (
    ContratoInstalacionPrecarga,
    RespuestaPrecargaMovil,
    RespuestaSincronizarMovil,
    ResultadoItemSincronizado,
)
from aplicaciones.rondas.models import EjecucionRonda, FotoNovedad, NovedadRonda, RegistroRonda

logger = logging.getLogger(__name__)

_MAPA_FORMATO_PILLOW = {
    "image/jpeg": ("JPEG", ".jpg"),
    "image/png": ("PNG", ".png"),
    "image/webp": ("WEBP", ".webp"),
}

_MAPA_AUDIO_EXTENSION = {
    "audio/webm": ".webm",
    "audio/ogg": ".ogg",
    "audio/mp4": ".m4a",
    "audio/x-m4a": ".m4a",
    "audio/m4a": ".m4a",
    "audio/mpeg": ".mp3",
    "audio/mp3": ".mp3",
}


def _encolar_alerta_novedad_segura(novedad_id: str, empresa_id: str) -> None:
    """Encola la alerta inmediata de novedad en Celery sin abortar si el broker no responde."""
    from aplicaciones.notificaciones.tareas import despachar_alerta_novedad_inmediata

    try:
        despachar_alerta_novedad_inmediata.delay(novedad_id, empresa_id)
    except Exception as exc:  # noqa: BLE001 - Fallback seguro ante broker Redis no disponible
        logger.warning(
            "No fue posible encolar alerta inmediata de novedad %s (empresa %s): %s",
            novedad_id,
            empresa_id,
            exc,
        )


def calcular_distancia_haversine_metros(
    lat1: float, lon1: float, lat2: float, lon2: float
) -> float:
    """Calcula la distancia geodésica en metros entre dos coordenadas WGS84."""
    radio_tierra_m = 6_371_000.0
    phi1, phi2 = math.radians(lat1), math.radians(lat2)
    d_phi = math.radians(lat2 - lat1)
    d_lambda = math.radians(lon2 - lon1)
    a = (
        math.sin(d_phi / 2.0) ** 2
        + math.cos(phi1) * math.cos(phi2) * math.sin(d_lambda / 2.0) ** 2
    )
    return 2.0 * radio_tierra_m * math.atan2(math.sqrt(a), math.sqrt(1.0 - a))


def decodificar_y_sanitizar_evidencia(
    evidencia_base64: str,
    evidencia_mime: str,
) -> ContentFile:
    """Valida magic bytes con Pillow, elimina metadatos EXIF y re-codifica la imagen."""
    datos_limpios = evidencia_base64.strip()
    if "," in datos_limpios and datos_limpios.lower().startswith("data:"):
        datos_limpios = datos_limpios.split(",", 1)[1]

    try:
        crudo = base64.b64decode(datos_limpios, validate=True)
    except (binascii.Error, ValueError) as exc:
        raise ValidationError("La imagen en Base64 está malformada.") from exc

    if len(crudo) > settings.CENTRIQ_MAX_BYTES_EVIDENCIA:
        raise ValidationError("La evidencia fotográfica excede el tamaño máximo permitido.")

    formato_esperado, extension = _MAPA_FORMATO_PILLOW.get(evidencia_mime, ("", ""))
    if not formato_esperado:
        raise ValidationError("Formato MIME de imagen no permitido.")

    try:
        with Image.open(io.BytesIO(crudo)) as img_verificacion:
            img_verificacion.verify()

        with Image.open(io.BytesIO(crudo)) as img:
            if img.format != formato_esperado:
                raise ValidationError("El contenido binario no coincide con el tipo MIME declarado.")
            ancho, alto = img.size
            if ancho <= 0 or alto <= 0 or (ancho * alto) > 16_000_000:
                raise ValidationError("Las dimensiones de la imagen exceden el máximo permitido.")
            salida = io.BytesIO()
            if formato_esperado == "JPEG":
                imagen_limpia = img.convert("RGB")
            else:
                modo_destino = "RGBA" if img.mode in {"RGBA", "LA", "PA"} else "RGB"
                imagen_limpia = img.convert(modo_destino)
            imagen_limpia.info.clear()
            imagen_limpia.save(salida, format=formato_esperado, optimize=True)
    except (UnidentifiedImageError, OSError, Image.DecompressionBombError) as exc:
        raise ValidationError("El archivo enviado no es una imagen válida.") from exc

    return ContentFile(salida.getvalue(), name=f"{uuid.uuid4().hex}{extension}")


def _validar_magic_bytes_audio(crudo: bytes, mime_normalizado: str) -> bool:
    """Verifica la firma binaria (magic bytes) del archivo de audio contra su MIME declarado."""
    if len(crudo) < 12:
        return False
    if mime_normalizado == "audio/webm":
        return crudo[:4] == b"\x1a\x45\xdf\xa3"
    if mime_normalizado == "audio/ogg":
        return crudo[:4] == b"OggS"
    if mime_normalizado in {"audio/mp4", "audio/x-m4a", "audio/m4a"}:
        return crudo[4:8] == b"ftyp"
    if mime_normalizado in {"audio/mpeg", "audio/mp3"}:
        return crudo[:3] == b"ID3" or (crudo[0] == 0xFF and (crudo[1] & 0xE0) == 0xE0)
    return False


def decodificar_y_validar_audio(
    audio_base64: str,
    audio_mime: str,
) -> ContentFile:
    """Decodifica Base64, valida tamaño máximo y verifica magic bytes de audio móvil."""
    mime_normalizado = (audio_mime or "").split(";", 1)[0].strip().lower()
    extension = _MAPA_AUDIO_EXTENSION.get(mime_normalizado)
    if not extension:
        raise ValidationError("Formato MIME de audio no permitido.")

    datos_limpios = audio_base64.strip()
    if "," in datos_limpios and datos_limpios.lower().startswith("data:"):
        datos_limpios = datos_limpios.split(",", 1)[1]

    try:
        crudo = base64.b64decode(datos_limpios, validate=True)
    except (binascii.Error, ValueError) as exc:
        raise ValidationError("El archivo de audio en Base64 está malformado.") from exc

    max_bytes_audio = getattr(settings, "CENTRIQ_MAX_BYTES_AUDIO", 3 * 1024 * 1024)
    if len(crudo) < 12:
        raise ValidationError("El archivo de audio es demasiado pequeño o está corrupto.")
    if len(crudo) > max_bytes_audio:
        raise ValidationError("La nota de audio excede el tamaño máximo permitido.")

    if not _validar_magic_bytes_audio(crudo, mime_normalizado):
        raise ValidationError(
            "El contenido binario del audio no coincide con el tipo MIME declarado."
        )

    return ContentFile(crudo, name=f"{uuid.uuid4().hex}{extension}")


def _auditar_anomalia_temporal(
    *,
    usuario: Usuario,
    entidad: str,
    uuid_cliente: uuid.UUID,
    registrado_en_dispositivo: datetime,
    ahora_servidor: datetime,
    dispositivo_id: str,
    direccion_ip: str | None,
    agente_usuario: str,
) -> None:
    """Registra auditoría si el reloj del dispositivo presenta desfases sospechosos."""
    delta = ahora_servidor - registrado_en_dispositivo
    max_futuro = timedelta(minutes=settings.CENTRIQ_DESFASE_FUTURO_MAX_MINUTOS)
    max_pasado = timedelta(hours=settings.CENTRIQ_DESFASE_PASADO_MAX_HORAS)

    if delta < -max_futuro or delta > max_pasado:
        registrar_auditoria(
            accion="ANOMALIA_TEMPORAL_SINCRONIZACION",
            entidad=entidad,
            entidad_id=str(uuid_cliente),
            empresa=usuario.empresa,
            usuario=usuario,
            resultado=AuditoriaAccion.Resultado.DENEGADO,
            direccion_ip=direccion_ip,
            agente_usuario=agente_usuario,
            detalle={
                "dispositivo_id": dispositivo_id,
                "registrado_en_dispositivo": registrado_en_dispositivo.isoformat(),
                "sincronizado_en_servidor": ahora_servidor.isoformat(),
                "desfase_segundos": int(delta.total_seconds()),
            },
        )


def _evaluar_geocerca_y_atraso(
    *,
    punto: PuntoControl,
    turno: Turno | None,
    latitud: Decimal | None,
    longitud: Decimal | None,
    registrado_en_dispositivo: datetime,
) -> str:
    """Determina el estado operativo del marcaje cuando el QR HMAC es válido."""
    instalacion = punto.instalacion
    ref_lat = punto.latitud if punto.latitud is not None else instalacion.latitud_referencia
    ref_lon = punto.longitud if punto.longitud is not None else instalacion.longitud_referencia

    if (
        latitud is not None
        and longitud is not None
        and ref_lat is not None
        and ref_lon is not None
    ):
        distancia = calcular_distancia_haversine_metros(
            float(latitud), float(longitud), float(ref_lat), float(ref_lon)
        )
        if distancia > float(instalacion.radio_geocerca_metros):
            return RegistroRonda.EstadoValidacion.FUERA_GEOCERCA

    if turno is not None:
        tolerancia = timedelta(minutes=turno.tolerancia_atraso_minutos)
        if registrado_en_dispositivo > turno.fin_programado + tolerancia:
            return RegistroRonda.EstadoValidacion.ATRASADO

    return RegistroRonda.EstadoValidacion.VALIDO


def _serializar_instalacion_precarga(inst: Instalacion) -> ContratoInstalacionPrecarga:
    """Serializa una instalación y sus puntos activos sin exponer firmas HMAC."""
    puntos_activos: list[PuntoControl] = getattr(inst, "puntos_activos", [])
    puntos = [
        {
            "id": str(pto.id),
            "codigo_interno": pto.codigo_interno,
            "nombre": pto.nombre,
            "ubicacion_detalle": pto.ubicacion_detalle,
            "orden_secuencial": pto.orden_secuencial,
            "latitud": float(pto.latitud) if pto.latitud is not None else None,
            "longitud": float(pto.longitud) if pto.longitud is not None else None,
            "requiere_foto": pto.requiere_foto,
            "hash_qr_esperado": pto.hash_qr_esperado,
        }
        for pto in puntos_activos
    ]
    return {
        "id": str(inst.id),
        "codigo": inst.codigo,
        "nombre": inst.nombre,
        "direccion": inst.direccion,
        "latitud_referencia": (
            float(inst.latitud_referencia) if inst.latitud_referencia is not None else None
        ),
        "longitud_referencia": (
            float(inst.longitud_referencia) if inst.longitud_referencia is not None else None
        ),
        "radio_geocerca_metros": inst.radio_geocerca_metros,
        "tolerancia_atraso_minutos": inst.tolerancia_atraso_minutos,
        "frecuencia_ronda_minutos": inst.frecuencia_ronda_minutos,
        "sin_rondas_desde": (
            inst.sin_rondas_desde.isoformat() if inst.sin_rondas_desde else None
        ),
        "sin_rondas_hasta": (
            inst.sin_rondas_hasta.isoformat() if inst.sin_rondas_hasta else None
        ),
        "puntos_control": puntos,
    }


def _guardia_autorizado_en_instalacion(guardia: Usuario, instalacion_id: uuid.UUID) -> bool:
    """Verifica si un guardia activo tiene acceso a ``instalacion_id`` (sin restricción o asignado)."""
    asignadas = [inst.id for inst in guardia.instalaciones_asignadas.all()]
    if not asignadas:
        return True
    return instalacion_id in asignadas


def construir_precarga_dispositivo(dispositivo: DispositivoInstalacion) -> RespuestaPrecargaMovil:
    """Construye la precarga Offline-First en modo DISPOSITIVO con hashes PIN (sin secretos planos)."""
    if (
        not dispositivo.esta_vinculado
        or not dispositivo.empresa.activa
        or not dispositivo.instalacion.activa
    ):
        raise PermissionDenied("El dispositivo no se encuentra activo o vinculado.")

    empresa = dispositivo.empresa
    contrato = validar_contrato_operativo(empresa)

    puntos_prefetch = Prefetch(
        "puntos_control",
        queryset=PuntoControl.objects.por_empresa(empresa)
        .filter(activo=True)
        .order_by("orden_secuencial", "nombre"),
        to_attr="puntos_activos",
    )
    instalacion = (
        Instalacion.objects.por_empresa(empresa)
        .filter(id=dispositivo.instalacion_id, activa=True)
        .prefetch_related(puntos_prefetch)
        .first()
    )
    if instalacion is None:
        raise PermissionDenied("La instalación asociada al dispositivo no se encuentra activa.")

    instalacion_payload = _serializar_instalacion_precarga(instalacion)

    guardias_qs = (
        Usuario.objects.por_empresa(empresa)
        .filter(rol=Usuario.Rol.GUARDIA, is_active=True)
        .exclude(pin_ronda="")
        .prefetch_related("instalaciones_asignadas")
        .order_by("first_name", "last_name", "username")
    )
    guardias_payload = [
        {
            "id": str(g.id),
            "nombre_completo": g.get_full_name().strip() or g.username,
            "pin_hash": calcular_pin_hash(empresa.id, g.pin_ronda),
        }
        for g in guardias_qs
        if len(g.pin_ronda) == 4 and _guardia_autorizado_en_instalacion(g, instalacion.id)
    ]

    turnos = list(
        Turno.objects.por_empresa(empresa)
        .filter(
            instalacion=instalacion,
            estado__in=[Turno.Estado.PROGRAMADO, Turno.Estado.EN_CURSO],
        )
        .order_by("inicio_programado")
    )

    return RespuestaPrecargaMovil(
        version_esquema="2.0",
        modo="DISPOSITIVO",
        generado_en=timezone.now().isoformat(),
        empresa={
            "id": str(empresa.id),
            "nombre": str(empresa),
            "zona_horaria": empresa.zona_horaria,
            "sal_pin": str(empresa.id).lower(),
            "estado_contrato": contrato.estado,  # type: ignore[typeddict-item]
            "permite_operacion": contrato.permite_operacion,
        },
        dispositivo={
            "id": str(dispositivo.id),
            "nombre_dispositivo": dispositivo.nombre_dispositivo,
            "instalacion_id": str(instalacion.id),
        },
        instalacion=instalacion_payload,
        guardia=None,
        guardias=guardias_payload,
        turnos_activos=[
            {
                "id": str(t.id),
                "instalacion_id": str(t.instalacion_id),
                "guardia_id": str(t.guardia_id),
                "inicio_programado": t.inicio_programado.isoformat(),
                "fin_programado": t.fin_programado.isoformat(),
                "intervalo_ronda_minutos": t.intervalo_ronda_minutos,
                "tolerancia_atraso_minutos": t.tolerancia_atraso_minutos,
                "estado": t.estado,  # type: ignore[typeddict-item]
            }
            for t in turnos
        ],
        instalaciones=[instalacion_payload],
    )


def construir_precarga_movil(usuario: Usuario) -> RespuestaPrecargaMovil:
    """Construye el paquete de precarga Offline-First aislado por empresa y sin exponer firmas HMAC."""
    if not usuario.empresa_id:
        raise PermissionDenied("El usuario autenticado no pertenece a ninguna empresa.")

    empresa = usuario.empresa
    contrato = validar_contrato_operativo(empresa)

    turnos = list(
        Turno.objects.por_empresa(empresa)
        .filter(
            guardia=usuario,
            estado__in=[Turno.Estado.PROGRAMADO, Turno.Estado.EN_CURSO],
        )
        .select_related("instalacion")
        .order_by("inicio_programado")
    )

    puntos_prefetch = Prefetch(
        "puntos_control",
        queryset=PuntoControl.objects.por_empresa(empresa)
        .filter(activo=True)
        .order_by("orden_secuencial", "nombre"),
        to_attr="puntos_activos",
    )
    asignadas_ids = set(
        usuario.instalaciones_asignadas.filter(empresa=empresa, activa=True).values_list(
            "id", flat=True
        )
    )
    if asignadas_ids:
        ids_precarga = asignadas_ids | {t.instalacion_id for t in turnos}
        instalaciones_qs = (
            Instalacion.objects.por_empresa(empresa)
            .filter(id__in=ids_precarga, activa=True)
            .prefetch_related(puntos_prefetch)
            .order_by("nombre")
        )
    else:
        instalaciones_qs = (
            Instalacion.objects.por_empresa(empresa)
            .filter(activa=True)
            .prefetch_related(puntos_prefetch)
            .order_by("nombre")
        )

    instalaciones_payload = [_serializar_instalacion_precarga(inst) for inst in instalaciones_qs]

    return RespuestaPrecargaMovil(
        version_esquema="2.0",
        modo="USUARIO",
        generado_en=timezone.now().isoformat(),
        empresa={
            "id": str(empresa.id),
            "nombre": str(empresa),
            "zona_horaria": empresa.zona_horaria,
            "sal_pin": str(empresa.id).lower(),
            "estado_contrato": contrato.estado,  # type: ignore[typeddict-item]
            "permite_operacion": contrato.permite_operacion,
        },
        dispositivo=None,
        instalacion=instalaciones_payload[0] if len(instalaciones_payload) == 1 else None,
        guardia={
            "id": str(usuario.id),
            "usuario": usuario.username,
            "nombre_completo": usuario.get_full_name().strip() or usuario.username,
            "rol": usuario.rol,
        },
        turnos_activos=[
            {
                "id": str(t.id),
                "instalacion_id": str(t.instalacion_id),
                "guardia_id": str(t.guardia_id),
                "inicio_programado": t.inicio_programado.isoformat(),
                "fin_programado": t.fin_programado.isoformat(),
                "intervalo_ronda_minutos": t.intervalo_ronda_minutos,
                "tolerancia_atraso_minutos": t.tolerancia_atraso_minutos,
                "estado": t.estado,  # type: ignore[typeddict-item]
            }
            for t in turnos
        ],
        instalaciones=instalaciones_payload,
    )


def sincronizar_lote_movil(
    *,
    usuario: Usuario | None = None,
    dispositivo: DispositivoInstalacion | None = None,
    datos_validados: dict[str, Any],
    direccion_ip: str | None = None,
    agente_usuario: str = "",
) -> RespuestaSincronizarMovil:
    """Procesa en lote rondas, marcajes QR y novedades offline con savepoint por ítem e idempotencia.

    Soporta:
        - Modo ``DISPOSITIVO`` (``dispositivo`` autenticado por token): valida por cada ítem
          que ``instalacion_id == dispositivo.instalacion_id`` y que ``guardia_id`` (del ítem o
          fallback en raíz) corresponda a un ``GUARDIA`` activo de la empresa autorizado para esa
          instalación.
        - Modo ``USUARIO`` (retrocompatible): ignora ``guardia_id`` del cliente y usa ``usuario``.
    """
    modo_dispositivo = dispositivo is not None
    if modo_dispositivo:
        assert dispositivo is not None
        if (
            not dispositivo.esta_vinculado
            or not dispositivo.empresa.activa
            or not dispositivo.instalacion.activa
        ):
            raise PermissionDenied("El dispositivo no se encuentra activo o vinculado.")
        empresa = dispositivo.empresa
        instalacion_dispositivo_id: uuid.UUID | None = dispositivo.instalacion_id
    else:
        if usuario is None or not usuario.empresa_id:
            raise PermissionDenied("El usuario autenticado no pertenece a ninguna empresa.")
        empresa = usuario.empresa
        instalacion_dispositivo_id = None

    validar_contrato_operativo(empresa)

    guardia_raiz_id: uuid.UUID | None = datos_validados.get("guardia_id")
    cache_guardias: dict[uuid.UUID, Usuario | None] = {}

    def _resolver_guardia_item(item_guardia_id: uuid.UUID | None) -> tuple[Usuario | None, str | None]:
        if not modo_dispositivo:
            return usuario, None
        gid = item_guardia_id or guardia_raiz_id
        if gid is None:
            return None, "Debes indicar un guardia_id válido para sincronizar en modo dispositivo."
        if gid not in cache_guardias:
            candidato = (
                Usuario.objects.por_empresa(empresa)
                .filter(id=gid, rol=Usuario.Rol.GUARDIA, is_active=True)
                .prefetch_related("instalaciones_asignadas")
                .first()
            )
            if (
                candidato is not None
                and instalacion_dispositivo_id is not None
                and _guardia_autorizado_en_instalacion(candidato, instalacion_dispositivo_id)
            ):
                cache_guardias[gid] = candidato
            else:
                cache_guardias[gid] = None
        resuelto = cache_guardias[gid]
        if resuelto is None:
            return None, "Guardia no autorizado, inactivo o sin acceso a la instalación del dispositivo."
        return resuelto, None

    ahora_servidor = timezone.now()
    dispositivo_id: str = (
        str(dispositivo.id) if dispositivo is not None else datos_validados.get("dispositivo_id", "")
    )
    resultados_rondas: list[ResultadoItemSincronizado] = []
    resultados_marcajes: list[ResultadoItemSincronizado] = []
    resultados_novedades: list[ResultadoItemSincronizado] = []
    rondas_por_uuid: dict[str, EjecucionRonda] = {}
    marcajes_por_uuid: dict[str, RegistroRonda] = {}

    resumen = {
        "rondas_creadas": 0,
        "rondas_actualizadas": 0,
        "rondas_duplicadas": 0,
        "rondas_rechazadas": 0,
        "marcajes_creados": 0,
        "marcajes_duplicados": 0,
        "marcajes_rechazados": 0,
        "novedades_creadas": 0,
        "novedades_duplicadas": 0,
        "novedades_rechazadas": 0,
    }

    estados_turno_vigente = [Turno.Estado.PROGRAMADO, Turno.Estado.EN_CURSO]
    estados_terminales_ronda = {
        EjecucionRonda.Estado.FINALIZADA,
        EjecucionRonda.Estado.INCOMPLETA,
    }
    rondas_tocadas_ids: set[uuid.UUID] = set()

    # 1. Procesar ejecuciones de ronda (inicio, estado, duración y cierre)
    for ronda_item in datos_validados.get("rondas", []):
        uuid_ronda: uuid.UUID = ronda_item["uuid_cliente"]
        if (
            instalacion_dispositivo_id is not None
            and ronda_item["instalacion_id"] != instalacion_dispositivo_id
        ):
            resumen["rondas_rechazadas"] += 1
            resultados_rondas.append(
                {
                    "uuid_cliente": str(uuid_ronda),
                    "estado": "RECHAZADO",
                    "id_servidor": None,
                    "estado_validacion": None,
                    "motivo_rechazo": "Instalación no autorizada para este dispositivo.",
                }
            )
            continue

        guardia_ronda, motivo_guardia = _resolver_guardia_item(ronda_item.get("guardia_id"))
        if guardia_ronda is None:
            resumen["rondas_rechazadas"] += 1
            resultados_rondas.append(
                {
                    "uuid_cliente": str(uuid_ronda),
                    "estado": "RECHAZADO",
                    "id_servidor": None,
                    "estado_validacion": None,
                    "motivo_rechazo": motivo_guardia or "Guardia no autorizado.",
                }
            )
            continue

        instalacion_ronda = (
            Instalacion.objects.por_empresa(empresa)
            .filter(id=ronda_item["instalacion_id"], activa=True)
            .first()
        )
        turno_ronda: Turno | None = None
        if ronda_item.get("turno_id") is not None:
            turno_ronda = (
                Turno.objects.por_empresa(empresa)
                .filter(
                    id=ronda_item["turno_id"],
                    instalacion_id=ronda_item["instalacion_id"],
                    instalacion__activa=True,
                    guardia=guardia_ronda,
                    estado__in=estados_turno_vigente,
                )
                .first()
            )
            if turno_ronda is None:
                resumen["rondas_rechazadas"] += 1
                resultados_rondas.append(
                    {
                        "uuid_cliente": str(uuid_ronda),
                        "estado": "RECHAZADO",
                        "id_servidor": None,
                        "estado_validacion": None,
                        "motivo_rechazo": "Turno no autorizado para esta ronda.",
                    }
                )
                continue

        if instalacion_ronda is None:
            resumen["rondas_rechazadas"] += 1
            resultados_rondas.append(
                {
                    "uuid_cliente": str(uuid_ronda),
                    "estado": "RECHAZADO",
                    "id_servidor": None,
                    "estado_validacion": None,
                    "motivo_rechazo": "Instalación no autorizada o inactiva.",
                }
            )
            continue

        iniciada = ronda_item["iniciada_en_dispositivo"]
        finalizada = ronda_item.get("finalizada_en_dispositivo")
        duracion = ronda_item.get("duracion_segundos")
        if duracion is None and finalizada is not None and finalizada >= iniciada:
            duracion = max(0, int((finalizada - iniciada).total_seconds()))

        puntos_esperados = ronda_item.get("puntos_esperados") or (
            PuntoControl.objects.por_empresa(empresa)
            .filter(instalacion=instalacion_ronda, activo=True)
            .count()
        )

        existente_ronda = (
            EjecucionRonda.objects.por_empresa(empresa)
            .filter(uuid_cliente=uuid_ronda)
            .first()
        )
        if existente_ronda is not None:
            if existente_ronda.guardia_id != guardia_ronda.id:
                resumen["rondas_rechazadas"] += 1
                resultados_rondas.append(
                    {
                        "uuid_cliente": str(uuid_ronda),
                        "estado": "RECHAZADO",
                        "id_servidor": None,
                        "estado_validacion": None,
                        "motivo_rechazo": "La ronda pertenece a otro guardia.",
                    }
                )
                continue

            nuevo_estado = ronda_item.get("estado", existente_ronda.estado)
            degrada_estado = (
                existente_ronda.estado in estados_terminales_ronda
                and nuevo_estado == EjecucionRonda.Estado.EN_CURSO
            ) or (
                existente_ronda.estado == EjecucionRonda.Estado.FINALIZADA
                and nuevo_estado == EjecucionRonda.Estado.INCOMPLETA
            )
            sin_cambios_terminales = (
                existente_ronda.estado in estados_terminales_ronda
                and nuevo_estado == existente_ronda.estado
                and (
                    finalizada is None
                    or finalizada == existente_ronda.finalizada_en_dispositivo
                )
                and (
                    not ronda_item.get("observacion_cierre")
                    or ronda_item["observacion_cierre"] == existente_ronda.observacion_cierre
                )
                and int(ronda_item.get("puntos_marcados") or 0) <= existente_ronda.puntos_marcados
            )
            if degrada_estado or sin_cambios_terminales:
                rondas_por_uuid[str(uuid_ronda)] = existente_ronda
                rondas_tocadas_ids.add(existente_ronda.id)
                resumen["rondas_duplicadas"] += 1
                resultados_rondas.append(
                    {
                        "uuid_cliente": str(uuid_ronda),
                        "estado": "DUPLICADO_IDEMPOTENTE",
                        "id_servidor": str(existente_ronda.id),
                        "estado_validacion": existente_ronda.estado,
                        "motivo_rechazo": None,
                    }
                )
                continue

            with transaction.atomic():
                existente_ronda.estado = nuevo_estado
                if finalizada is not None:
                    existente_ronda.finalizada_en_dispositivo = finalizada
                if duracion is not None:
                    existente_ronda.duracion_segundos = duracion
                if ronda_item.get("puntos_marcados"):
                    existente_ronda.puntos_marcados = max(
                        existente_ronda.puntos_marcados, int(ronda_item["puntos_marcados"])
                    )
                if ronda_item.get("observacion_cierre"):
                    existente_ronda.observacion_cierre = ronda_item["observacion_cierre"]
                if dispositivo is not None and existente_ronda.dispositivo_id is None:
                    existente_ronda.dispositivo = dispositivo
                existente_ronda.sincronizado_en_servidor = ahora_servidor
                existente_ronda.save(
                    update_fields=[
                        "estado",
                        "finalizada_en_dispositivo",
                        "duracion_segundos",
                        "puntos_marcados",
                        "observacion_cierre",
                        "dispositivo",
                        "sincronizado_en_servidor",
                        "actualizado_en",
                    ]
                )
            rondas_por_uuid[str(uuid_ronda)] = existente_ronda
            rondas_tocadas_ids.add(existente_ronda.id)
            resumen["rondas_actualizadas"] += 1
            resultados_rondas.append(
                {
                    "uuid_cliente": str(uuid_ronda),
                    "estado": "ACTUALIZADO",
                    "id_servidor": str(existente_ronda.id),
                    "estado_validacion": existente_ronda.estado,
                    "motivo_rechazo": None,
                }
            )
            continue

        try:
            with transaction.atomic():
                nueva_ronda = EjecucionRonda.objects.create(
                    empresa=empresa,
                    uuid_cliente=uuid_ronda,
                    instalacion=instalacion_ronda,
                    turno=turno_ronda,
                    guardia=guardia_ronda,
                    dispositivo=dispositivo,
                    estado=ronda_item.get("estado", EjecucionRonda.Estado.EN_CURSO),
                    iniciada_en_dispositivo=iniciada,
                    finalizada_en_dispositivo=finalizada,
                    duracion_segundos=duracion,
                    puntos_esperados=puntos_esperados,
                    puntos_marcados=int(ronda_item.get("puntos_marcados") or 0),
                    observacion_cierre=ronda_item.get("observacion_cierre", ""),
                    sincronizado_en_servidor=ahora_servidor,
                )
        except IntegrityError:
            duplicada_ronda = (
                EjecucionRonda.objects.por_empresa(empresa)
                .filter(uuid_cliente=uuid_ronda, guardia=guardia_ronda)
                .first()
            )
            if duplicada_ronda is not None:
                rondas_por_uuid[str(uuid_ronda)] = duplicada_ronda
                rondas_tocadas_ids.add(duplicada_ronda.id)
                resumen["rondas_duplicadas"] += 1
                resultados_rondas.append(
                    {
                        "uuid_cliente": str(uuid_ronda),
                        "estado": "DUPLICADO_IDEMPOTENTE",
                        "id_servidor": str(duplicada_ronda.id),
                        "estado_validacion": duplicada_ronda.estado,
                        "motivo_rechazo": None,
                    }
                )
            continue

        rondas_por_uuid[str(uuid_ronda)] = nueva_ronda
        rondas_tocadas_ids.add(nueva_ronda.id)
        resumen["rondas_creadas"] += 1
        resultados_rondas.append(
            {
                "uuid_cliente": str(uuid_ronda),
                "estado": "CREADO",
                "id_servidor": str(nueva_ronda.id),
                "estado_validacion": nueva_ronda.estado,
                "motivo_rechazo": None,
            }
        )

    for item in datos_validados.get("marcajes", []):
        uuid_cli: uuid.UUID = item["uuid_cliente"]
        if (
            instalacion_dispositivo_id is not None
            and item["instalacion_id"] != instalacion_dispositivo_id
        ):
            resumen["marcajes_rechazados"] += 1
            resultados_marcajes.append(
                {
                    "uuid_cliente": str(uuid_cli),
                    "estado": "RECHAZADO",
                    "id_servidor": None,
                    "estado_validacion": None,
                    "motivo_rechazo": "Instalación no autorizada para este dispositivo.",
                }
            )
            continue

        guardia_item, motivo_guardia = _resolver_guardia_item(item.get("guardia_id"))
        if guardia_item is None:
            resumen["marcajes_rechazados"] += 1
            resultados_marcajes.append(
                {
                    "uuid_cliente": str(uuid_cli),
                    "estado": "RECHAZADO",
                    "id_servidor": None,
                    "estado_validacion": None,
                    "motivo_rechazo": motivo_guardia or "Guardia no autorizado.",
                }
            )
            continue

        existente = (
            RegistroRonda.objects.por_empresa(empresa)
            .filter(uuid_cliente=uuid_cli)
            .first()
        )
        if existente is not None:
            if existente.guardia_id != guardia_item.id:
                resumen["marcajes_rechazados"] += 1
                resultados_marcajes.append(
                    {
                        "uuid_cliente": str(uuid_cli),
                        "estado": "RECHAZADO",
                        "id_servidor": None,
                        "estado_validacion": None,
                        "motivo_rechazo": "El identificador de cliente ya pertenece a otro guardia.",
                    }
                )
                continue
            marcajes_por_uuid[str(uuid_cli)] = existente
            if existente.ejecucion_ronda_id:
                rondas_tocadas_ids.add(existente.ejecucion_ronda_id)
            resumen["marcajes_duplicados"] += 1
            resultados_marcajes.append(
                {
                    "uuid_cliente": str(uuid_cli),
                    "estado": "DUPLICADO_IDEMPOTENTE",
                    "id_servidor": str(existente.id),
                    "estado_validacion": existente.estado_validacion,
                    "motivo_rechazo": None,
                }
            )
            continue

        turno_id_item = item.get("turno_id")
        turno: Turno | None = None
        if turno_id_item is not None:
            turno = (
                Turno.objects.por_empresa(empresa)
                .filter(
                    id=turno_id_item,
                    instalacion_id=item["instalacion_id"],
                    instalacion__activa=True,
                    guardia=guardia_item,
                    estado__in=estados_turno_vigente,
                )
                .first()
            )
        punto = (
            PuntoControl.objects.por_empresa(empresa)
            .select_related("instalacion")
            .filter(
                id=item["punto_control_id"],
                instalacion_id=item["instalacion_id"],
                instalacion__activa=True,
                activo=True,
            )
            .first()
        )
        if (turno_id_item is not None and turno is None) or not punto:
            resumen["marcajes_rechazados"] += 1
            registrar_auditoria(
                accion="MARCAJE_RECHAZADO_NO_AUTORIZADO",
                entidad="RegistroRonda",
                entidad_id=str(uuid_cli),
                empresa=empresa,
                usuario=guardia_item,
                resultado=AuditoriaAccion.Resultado.DENEGADO,
                direccion_ip=direccion_ip,
                agente_usuario=agente_usuario,
                detalle={
                    "dispositivo_id": dispositivo_id,
                    "turno_id": str(turno_id_item) if turno_id_item is not None else None,
                    "instalacion_id": str(item["instalacion_id"]),
                    "punto_control_id": str(item["punto_control_id"]),
                },
            )
            resultados_marcajes.append(
                {
                    "uuid_cliente": str(uuid_cli),
                    "estado": "RECHAZADO",
                    "id_servidor": None,
                    "estado_validacion": None,
                    "motivo_rechazo": "Turno, instalación activa o punto de control no autorizado.",
                }
            )
            continue

        archivo_foto: ContentFile | None = None
        if item.get("evidencia_base64"):
            try:
                archivo_foto = decodificar_y_sanitizar_evidencia(
                    item["evidencia_base64"], item["evidencia_mime"]
                )
            except ValidationError as exc:
                resumen["marcajes_rechazados"] += 1
                resultados_marcajes.append(
                    {
                        "uuid_cliente": str(uuid_cli),
                        "estado": "RECHAZADO",
                        "id_servidor": None,
                        "estado_validacion": None,
                        "motivo_rechazo": exc.messages[0],
                    }
                )
                continue
        elif punto.requiere_foto:
            resumen["marcajes_rechazados"] += 1
            resultados_marcajes.append(
                {
                    "uuid_cliente": str(uuid_cli),
                    "estado": "RECHAZADO",
                    "id_servidor": None,
                    "estado_validacion": None,
                    "motivo_rechazo": "Este punto de control exige evidencia fotográfica.",
                }
            )
            continue

        _auditar_anomalia_temporal(
            usuario=guardia_item,
            entidad="RegistroRonda",
            uuid_cliente=uuid_cli,
            registrado_en_dispositivo=item["registrado_en_dispositivo"],
            ahora_servidor=ahora_servidor,
            dispositivo_id=dispositivo_id,
            direccion_ip=direccion_ip,
            agente_usuario=agente_usuario,
        )

        qr_valido, datos_qr, motivo_fallo_qr = validar_codigo_qr_firmado(
            item["qr_escaneado"], empresa_esperada_id=empresa.id
        )
        coincide_qr = (
            qr_valido
            and datos_qr is not None
            and datos_qr["punto_id"] == str(punto.id)
            and datos_qr["instalacion_id"] == str(punto.instalacion_id)
        )
        if coincide_qr:
            estado_validacion = _evaluar_geocerca_y_atraso(
                punto=punto,
                turno=turno,
                latitud=item.get("latitud"),
                longitud=item.get("longitud"),
                registrado_en_dispositivo=item["registrado_en_dispositivo"],
            )
        else:
            estado_validacion = RegistroRonda.EstadoValidacion.QR_INVALIDO
            registrar_auditoria(
                accion="QR_INVALIDO_DETECTADO",
                entidad="RegistroRonda",
                entidad_id=str(uuid_cli),
                empresa=empresa,
                usuario=guardia_item,
                resultado=AuditoriaAccion.Resultado.DENEGADO,
                direccion_ip=direccion_ip,
                agente_usuario=agente_usuario,
                detalle={
                    "dispositivo_id": dispositivo_id,
                    "motivo_fallo": motivo_fallo_qr or "PUNTO_O_INSTALACION_NO_COINCIDE",
                    "punto_control_id": str(punto.id),
                },
            )

        ejecucion_asociada: EjecucionRonda | None = None
        if item.get("ejecucion_ronda_uuid_cliente"):
            clave_ejr = str(item["ejecucion_ronda_uuid_cliente"])
            candidata_ejr = rondas_por_uuid.get(clave_ejr)
            if (
                candidata_ejr is not None
                and candidata_ejr.instalacion_id == punto.instalacion_id
                and candidata_ejr.guardia_id == guardia_item.id
            ):
                ejecucion_asociada = candidata_ejr
            else:
                ejecucion_asociada = (
                    EjecucionRonda.objects.por_empresa(empresa)
                    .filter(
                        uuid_cliente=item["ejecucion_ronda_uuid_cliente"],
                        instalacion_id=punto.instalacion_id,
                        guardia=guardia_item,
                    )
                    .first()
                )

        segundos_tramo = item.get("segundos_desde_anterior")
        if segundos_tramo is None and ejecucion_asociada is not None:
            ultimo_marcaje = (
                RegistroRonda.objects.por_empresa(empresa)
                .filter(
                    ejecucion_ronda=ejecucion_asociada,
                    registrado_en_dispositivo__lte=item["registrado_en_dispositivo"],
                )
                .order_by("-registrado_en_dispositivo")
                .first()
            )
            referencia_tiempo = (
                ultimo_marcaje.registrado_en_dispositivo
                if ultimo_marcaje is not None
                else ejecucion_asociada.iniciada_en_dispositivo
            )
            segundos_tramo = max(
                0,
                int((item["registrado_en_dispositivo"] - referencia_tiempo).total_seconds()),
            )

        try:
            with transaction.atomic():
                registro = RegistroRonda.objects.create(
                    empresa=empresa,
                    uuid_cliente=uuid_cli,
                    ejecucion_ronda=ejecucion_asociada,
                    turno=turno,
                    instalacion=punto.instalacion,
                    punto_control=punto,
                    guardia=guardia_item,
                    qr_escaneado=item["qr_escaneado"],
                    latitud=item.get("latitud"),
                    longitud=item.get("longitud"),
                    precision_gps_metros=item.get("precision_gps_metros"),
                    segundos_desde_anterior=segundos_tramo,
                    capturado_sin_conexion=item.get("capturado_sin_conexion", True),
                    sin_novedad=bool(item.get("sin_novedad", False)),
                    estado_validacion=estado_validacion,
                    observacion=item.get("observacion", ""),
                    evidencia_fotografica=archivo_foto,
                    registrado_en_dispositivo=item["registrado_en_dispositivo"],
                    sincronizado_en_servidor=ahora_servidor,
                )
                if ejecucion_asociada is not None:
                    rondas_tocadas_ids.add(ejecucion_asociada.id)
                    total_distintos = (
                        RegistroRonda.objects.por_empresa(empresa)
                        .filter(ejecucion_ronda=ejecucion_asociada)
                        .values("punto_control_id")
                        .distinct()
                        .count()
                    )
                    if total_distintos > ejecucion_asociada.puntos_marcados:
                        ejecucion_asociada.puntos_marcados = total_distintos
                        ejecucion_asociada.save(update_fields=["puntos_marcados", "actualizado_en"])
        except IntegrityError:
            duplicado = (
                RegistroRonda.objects.por_empresa(empresa)
                .filter(uuid_cliente=uuid_cli, guardia=guardia_item)
                .first()
            )
            if duplicado is not None:
                marcajes_por_uuid[str(uuid_cli)] = duplicado
                resumen["marcajes_duplicados"] += 1
                resultados_marcajes.append(
                    {
                        "uuid_cliente": str(uuid_cli),
                        "estado": "DUPLICADO_IDEMPOTENTE",
                        "id_servidor": str(duplicado.id),
                        "estado_validacion": duplicado.estado_validacion,
                        "motivo_rechazo": None,
                    }
                )
            else:
                resumen["marcajes_rechazados"] += 1
                resultados_marcajes.append(
                    {
                        "uuid_cliente": str(uuid_cli),
                        "estado": "RECHAZADO",
                        "id_servidor": None,
                        "estado_validacion": None,
                        "motivo_rechazo": "Conflicto de identificador de cliente.",
                    }
                )
            continue

        marcajes_por_uuid[str(uuid_cli)] = registro
        resumen["marcajes_creados"] += 1
        resultados_marcajes.append(
            {
                "uuid_cliente": str(uuid_cli),
                "estado": "CREADO",
                "id_servidor": str(registro.id),
                "estado_validacion": registro.estado_validacion,
                "motivo_rechazo": None,
            }
        )

    for nov in datos_validados.get("novedades", []):
        uuid_cli = nov["uuid_cliente"]
        if (
            instalacion_dispositivo_id is not None
            and nov["instalacion_id"] != instalacion_dispositivo_id
        ):
            resumen["novedades_rechazadas"] += 1
            resultados_novedades.append(
                {
                    "uuid_cliente": str(uuid_cli),
                    "estado": "RECHAZADO",
                    "id_servidor": None,
                    "estado_validacion": None,
                    "motivo_rechazo": "Instalación no autorizada para este dispositivo.",
                }
            )
            continue

        guardia_nov, motivo_guardia = _resolver_guardia_item(nov.get("guardia_id"))
        if guardia_nov is None:
            resumen["novedades_rechazadas"] += 1
            resultados_novedades.append(
                {
                    "uuid_cliente": str(uuid_cli),
                    "estado": "RECHAZADO",
                    "id_servidor": None,
                    "estado_validacion": None,
                    "motivo_rechazo": motivo_guardia or "Guardia no autorizado.",
                }
            )
            continue

        existente_nov = (
            NovedadRonda.objects.por_empresa(empresa)
            .filter(uuid_cliente=uuid_cli)
            .first()
        )
        if existente_nov is not None:
            if existente_nov.guardia_id != guardia_nov.id:
                resumen["novedades_rechazadas"] += 1
                resultados_novedades.append(
                    {
                        "uuid_cliente": str(uuid_cli),
                        "estado": "RECHAZADO",
                        "id_servidor": None,
                        "estado_validacion": None,
                        "motivo_rechazo": "El identificador de novedad ya pertenece a otro guardia.",
                    }
                )
                continue
            if existente_nov.ejecucion_ronda_id:
                rondas_tocadas_ids.add(existente_nov.ejecucion_ronda_id)
            resumen["novedades_duplicadas"] += 1
            resultados_novedades.append(
                {
                    "uuid_cliente": str(uuid_cli),
                    "estado": "DUPLICADO_IDEMPOTENTE",
                    "id_servidor": str(existente_nov.id),
                    "estado_validacion": existente_nov.estado,
                    "motivo_rechazo": None,
                }
            )
            continue

        turno_id_nov = nov.get("turno_id")
        turno: Turno | None = None
        if turno_id_nov is not None:
            turno = (
                Turno.objects.por_empresa(empresa)
                .filter(
                    id=turno_id_nov,
                    instalacion_id=nov["instalacion_id"],
                    instalacion__activa=True,
                    guardia=guardia_nov,
                    estado__in=estados_turno_vigente,
                )
                .first()
            )
        instalacion = (
            Instalacion.objects.por_empresa(empresa)
            .filter(id=nov["instalacion_id"], activa=True)
            .first()
        )
        if (turno_id_nov is not None and turno is None) or not instalacion:
            resumen["novedades_rechazadas"] += 1
            registrar_auditoria(
                accion="NOVEDAD_RECHAZADA_NO_AUTORIZADA",
                entidad="NovedadRonda",
                entidad_id=str(uuid_cli),
                empresa=empresa,
                usuario=guardia_nov,
                resultado=AuditoriaAccion.Resultado.DENEGADO,
                direccion_ip=direccion_ip,
                agente_usuario=agente_usuario,
                detalle={
                    "dispositivo_id": dispositivo_id,
                    "turno_id": str(turno_id_nov) if turno_id_nov is not None else None,
                    "instalacion_id": str(nov["instalacion_id"]),
                },
            )
            resultados_novedades.append(
                {
                    "uuid_cliente": str(uuid_cli),
                    "estado": "RECHAZADO",
                    "id_servidor": None,
                    "estado_validacion": None,
                    "motivo_rechazo": "Turno o instalación activa no autorizado para esta empresa.",
                }
            )
            continue

        archivo_foto_nov: ContentFile | None = None
        if nov.get("evidencia_base64"):
            try:
                archivo_foto_nov = decodificar_y_sanitizar_evidencia(
                    nov["evidencia_base64"], nov["evidencia_mime"]
                )
            except ValidationError as exc:
                resumen["novedades_rechazadas"] += 1
                resultados_novedades.append(
                    {
                        "uuid_cliente": str(uuid_cli),
                        "estado": "RECHAZADO",
                        "id_servidor": None,
                        "estado_validacion": None,
                        "motivo_rechazo": exc.messages[0],
                    }
                )
                continue

        fotos_sanitizadas: list[tuple[uuid.UUID, int, ContentFile]] = []
        error_multimedia: str | None = None
        for idx_foto, foto_item in enumerate(nov.get("fotos") or [], start=1):
            try:
                archivo_galeria = decodificar_y_sanitizar_evidencia(
                    foto_item["evidencia_base64"], foto_item["evidencia_mime"]
                )
            except ValidationError as exc:
                error_multimedia = exc.messages[0]
                break
            fotos_sanitizadas.append(
                (
                    foto_item["uuid_cliente"],
                    int(foto_item.get("orden") or idx_foto),
                    archivo_galeria,
                )
            )
        if error_multimedia is not None:
            resumen["novedades_rechazadas"] += 1
            resultados_novedades.append(
                {
                    "uuid_cliente": str(uuid_cli),
                    "estado": "RECHAZADO",
                    "id_servidor": None,
                    "estado_validacion": None,
                    "motivo_rechazo": error_multimedia,
                }
            )
            continue

        archivo_audio_nov: ContentFile | None = None
        if nov.get("audio_base64"):
            try:
                archivo_audio_nov = decodificar_y_validar_audio(
                    nov["audio_base64"], nov["audio_mime"]
                )
            except ValidationError as exc:
                resumen["novedades_rechazadas"] += 1
                resultados_novedades.append(
                    {
                        "uuid_cliente": str(uuid_cli),
                        "estado": "RECHAZADO",
                        "id_servidor": None,
                        "estado_validacion": None,
                        "motivo_rechazo": exc.messages[0],
                    }
                )
                continue

        _auditar_anomalia_temporal(
            usuario=guardia_nov,
            entidad="NovedadRonda",
            uuid_cliente=uuid_cli,
            registrado_en_dispositivo=nov["registrado_en_dispositivo"],
            ahora_servidor=ahora_servidor,
            dispositivo_id=dispositivo_id,
            direccion_ip=direccion_ip,
            agente_usuario=agente_usuario,
        )

        registro_asociado = None
        if nov.get("registro_ronda_uuid_cliente"):
            clave_ronda = str(nov["registro_ronda_uuid_cliente"])
            candidato = marcajes_por_uuid.get(clave_ronda)
            turno_esperado_id = turno.id if turno is not None else None
            if (
                candidato is not None
                and candidato.turno_id == turno_esperado_id
                and candidato.instalacion_id == instalacion.id
                and candidato.guardia_id == guardia_nov.id
            ):
                registro_asociado = candidato
            else:
                filtro_registro: dict[str, Any] = {
                    "uuid_cliente": nov["registro_ronda_uuid_cliente"],
                    "instalacion": instalacion,
                    "guardia": guardia_nov,
                }
                if turno is not None:
                    filtro_registro["turno"] = turno
                else:
                    filtro_registro["turno__isnull"] = True
                registro_asociado = (
                    RegistroRonda.objects.por_empresa(empresa)
                    .filter(**filtro_registro)
                    .first()
                )

        ejecucion_nov: EjecucionRonda | None = None
        if nov.get("ejecucion_ronda_uuid_cliente"):
            clave_ejr = str(nov["ejecucion_ronda_uuid_cliente"])
            candidata_nov_ejr = rondas_por_uuid.get(clave_ejr)
            if (
                candidata_nov_ejr is not None
                and candidata_nov_ejr.instalacion_id == instalacion.id
                and candidata_nov_ejr.guardia_id == guardia_nov.id
            ):
                ejecucion_nov = candidata_nov_ejr
            else:
                ejecucion_nov = (
                    EjecucionRonda.objects.por_empresa(empresa)
                    .filter(
                        uuid_cliente=nov["ejecucion_ronda_uuid_cliente"],
                        instalacion=instalacion,
                        guardia=guardia_nov,
                    )
                    .first()
                )
        elif registro_asociado is not None:
            ejecucion_nov = registro_asociado.ejecucion_ronda

        try:
            with transaction.atomic():
                novedad = NovedadRonda.objects.create(
                    empresa=empresa,
                    uuid_cliente=uuid_cli,
                    ejecucion_ronda=ejecucion_nov,
                    turno=turno,
                    instalacion=instalacion,
                    registro_ronda=registro_asociado,
                    guardia=guardia_nov,
                    categoria=nov.get("categoria", "GENERAL"),
                    severidad=nov.get("severidad", NovedadRonda.Severidad.MEDIA),
                    titulo=nov["titulo"],
                    descripcion=nov["descripcion"],
                    latitud=nov.get("latitud"),
                    longitud=nov.get("longitud"),
                    evidencia_fotografica=archivo_foto_nov,
                    audio_novedad=archivo_audio_nov,
                    registrado_en_dispositivo=nov["registrado_en_dispositivo"],
                    sincronizado_en_servidor=ahora_servidor,
                )
                for foto_uuid, foto_orden, foto_archivo in fotos_sanitizadas:
                    FotoNovedad.objects.create(
                        empresa=empresa,
                        novedad=novedad,
                        uuid_cliente=foto_uuid,
                        archivo=foto_archivo,
                        orden=foto_orden,
                    )
                if registro_asociado is not None and registro_asociado.sin_novedad:
                    registro_asociado.sin_novedad = False
                    registro_asociado.save(update_fields=["sin_novedad", "actualizado_en"])
                novedad_id_str = str(novedad.id)
                empresa_id_str = str(empresa.id)
                transaction.on_commit(
                    lambda nid=novedad_id_str, eid=empresa_id_str: _encolar_alerta_novedad_segura(
                        nid, eid
                    )
                )
        except IntegrityError:
            duplicada = (
                NovedadRonda.objects.por_empresa(empresa)
                .filter(uuid_cliente=uuid_cli, guardia=guardia_nov)
                .first()
            )
            if duplicada is not None:
                if duplicada.ejecucion_ronda_id:
                    rondas_tocadas_ids.add(duplicada.ejecucion_ronda_id)
                resumen["novedades_duplicadas"] += 1
                resultados_novedades.append(
                    {
                        "uuid_cliente": str(uuid_cli),
                        "estado": "DUPLICADO_IDEMPOTENTE",
                        "id_servidor": str(duplicada.id),
                        "estado_validacion": duplicada.estado,
                        "motivo_rechazo": None,
                    }
                )
            else:
                resumen["novedades_rechazadas"] += 1
                resultados_novedades.append(
                    {
                        "uuid_cliente": str(uuid_cli),
                        "estado": "RECHAZADO",
                        "id_servidor": None,
                        "estado_validacion": None,
                        "motivo_rechazo": "Conflicto de identificador de novedad.",
                    }
                )
            continue

        if ejecucion_nov is not None:
            rondas_tocadas_ids.add(ejecucion_nov.id)

        resumen["novedades_creadas"] += 1
        resultados_novedades.append(
            {
                "uuid_cliente": str(uuid_cli),
                "estado": "CREADO",
                "id_servidor": str(novedad.id),
                "estado_validacion": novedad.estado,
                "motivo_rechazo": None,
            }
        )

    for ronda_id in rondas_tocadas_ids:
        _recalcular_metricas_ejecucion_ronda(empresa, ronda_id)

    return RespuestaSincronizarMovil(
        sincronizado_en_servidor=ahora_servidor.isoformat(),
        resumen=resumen,
        rondas=resultados_rondas,
        marcajes=resultados_marcajes,
        novedades=resultados_novedades,
    )


def _recalcular_metricas_ejecucion_ronda(empresa: Empresa, ronda_id: uuid.UUID) -> None:
    """Recalcula en servidor puntos escaneados, duración y ``tiene_novedad`` de una ronda."""
    with transaction.atomic():
        ronda = (
            EjecucionRonda.objects.por_empresa(empresa)
            .filter(id=ronda_id)
            .first()
        )
        if ronda is None:
            return

        # Vincular novedades que apuntan a un marcaje de esta ronda pero sin ejecucion_ronda
        NovedadRonda.objects.por_empresa(empresa).filter(
            ejecucion_ronda__isnull=True,
            registro_ronda__ejecucion_ronda=ronda,
        ).update(ejecucion_ronda=ronda)

        total_distintos = (
            RegistroRonda.objects.por_empresa(empresa)
            .filter(ejecucion_ronda=ronda)
            .values("punto_control_id")
            .distinct()
            .count()
        )
        nuevos_puntos = max(ronda.puntos_marcados, total_distintos)

        nueva_duracion = ronda.duracion_segundos
        if (
            nueva_duracion is None
            and ronda.finalizada_en_dispositivo is not None
            and ronda.finalizada_en_dispositivo >= ronda.iniciada_en_dispositivo
        ):
            nueva_duracion = max(
                0,
                int((ronda.finalizada_en_dispositivo - ronda.iniciada_en_dispositivo).total_seconds()),
            )

        tiene_nov = (
            NovedadRonda.objects.por_empresa(empresa)
            .filter(Q(ejecucion_ronda=ronda) | Q(registro_ronda__ejecucion_ronda=ronda))
            .exists()
        )

        campos_actualizar: list[str] = []
        if nuevos_puntos != ronda.puntos_marcados:
            ronda.puntos_marcados = nuevos_puntos
            campos_actualizar.append("puntos_marcados")
        if nueva_duracion != ronda.duracion_segundos:
            ronda.duracion_segundos = nueva_duracion
            campos_actualizar.append("duracion_segundos")
        if tiene_nov != ronda.tiene_novedad:
            ronda.tiene_novedad = tiene_nov
            campos_actualizar.append("tiene_novedad")

        if campos_actualizar:
            campos_actualizar.append("actualizado_en")
            ronda.save(update_fields=campos_actualizar)


def procesar_lote_rondas(
    *,
    usuario: Usuario | None = None,
    dispositivo: DispositivoInstalacion | None = None,
    datos_validados: dict[str, Any],
    direccion_ip: str | None = None,
    agente_usuario: str = "",
) -> RespuestaSincronizarMovil:
    """Alias oficial de dominio que delega en ``sincronizar_lote_movil`` con transacción por ítem."""
    return sincronizar_lote_movil(
        usuario=usuario,
        dispositivo=dispositivo,
        datos_validados=datos_validados,
        direccion_ip=direccion_ip,
        agente_usuario=agente_usuario,
    )


def _parsear_uuid_opcional(valor: str | None) -> uuid.UUID | None:
    if not valor:
        return None
    try:
        return uuid.UUID(str(valor).strip())
    except ValueError:
        return None


def _parsear_fecha_opcional(valor: str | None) -> date | None:
    if not valor:
        return None
    try:
        return date.fromisoformat(str(valor).strip())
    except ValueError:
        return None


def eliminar_ejecucion_ronda_empresa(
    empresa: Empresa,
    *,
    ronda_id: uuid.UUID,
    actor: Usuario,
    direccion_ip: str | None = None,
    agente_usuario: str = "",
) -> int:
    """Elimina una EjecucionRonda y sus marcajes asociados aislados estrictamente por empresa."""
    ronda = (
        EjecucionRonda.objects.por_empresa(empresa)
        .select_related("instalacion", "guardia")
        .filter(id=ronda_id)
        .first()
    )
    if ronda is None:
        raise PermissionDenied("La ronda solicitada no existe o no pertenece a tu empresa.")

    with transaction.atomic():
        marcajes_qs = RegistroRonda.objects.por_empresa(empresa).filter(ejecucion_ronda=ronda)
        cantidad_marcajes = marcajes_qs.count()
        NovedadRonda.objects.por_empresa(empresa).filter(ejecucion_ronda=ronda).update(
            ejecucion_ronda=None
        )
        marcajes_qs.delete()
        detalle = {
            "instalacion": ronda.instalacion.nombre,
            "guardia": ronda.guardia.username,
            "marcajes_eliminados": cantidad_marcajes,
        }
        ronda_id_str = str(ronda.id)
        ronda.delete()
        registrar_auditoria(
            accion="RONDA_ELIMINADA",
            entidad="EjecucionRonda",
            entidad_id=ronda_id_str,
            empresa=empresa,
            usuario=actor,
            resultado=AuditoriaAccion.Resultado.EXITOSO,
            direccion_ip=direccion_ip,
            agente_usuario=agente_usuario,
            detalle=detalle,
        )
    return cantidad_marcajes


def eliminar_registro_ronda_empresa(
    empresa: Empresa,
    *,
    registro_id: uuid.UUID,
    actor: Usuario,
    direccion_ip: str | None = None,
    agente_usuario: str = "",
) -> None:
    """Elimina un marcaje individual aislado estrictamente por empresa."""
    registro = (
        RegistroRonda.objects.por_empresa(empresa)
        .select_related("instalacion", "punto_control", "guardia")
        .filter(id=registro_id)
        .first()
    )
    if registro is None:
        raise PermissionDenied("El marcaje solicitado no existe o no pertenece a tu empresa.")

    with transaction.atomic():
        detalle = {
            "instalacion": registro.instalacion.nombre,
            "punto": registro.punto_control.codigo_interno,
            "guardia": registro.guardia.username,
        }
        reg_id_str = str(registro.id)
        registro.delete()
        registrar_auditoria(
            accion="MARCAJE_ELIMINADO",
            entidad="RegistroRonda",
            entidad_id=reg_id_str,
            empresa=empresa,
            usuario=actor,
            resultado=AuditoriaAccion.Resultado.EXITOSO,
            direccion_ip=direccion_ip,
            agente_usuario=agente_usuario,
            detalle=detalle,
        )


def obtener_rondas_en_vivo(
    empresa: Empresa | None,
    *,
    instalacion_id: str = "",
    guardia_id: str = "",
    fecha: str = "",
    novedad: str = "",
    limite: int = 100,
    permitir_todas_empresas: bool = False,
) -> dict[str, Any]:
    """Obtiene ejecuciones de rondas, marcajes y novedades aislados por ``empresa``.

    Si ``empresa`` es ``None``, solo se permite cuando ``permitir_todas_empresas=True``
    (uso exclusivo de ``SuperAdministrador``) acotado a empresas activas.
    """
    if empresa is None and not permitir_todas_empresas:
        raise PermissionDenied("Se requiere una empresa activa para consultar rondas.")

    if empresa is not None:
        base_ejecuciones = EjecucionRonda.objects.por_empresa(empresa)
        base_registros = RegistroRonda.objects.por_empresa(empresa)
        base_novedades = NovedadRonda.objects.por_empresa(empresa)
    else:
        base_ejecuciones = EjecucionRonda.objects.filter(empresa__activa=True)
        base_registros = RegistroRonda.objects.filter(empresa__activa=True)
        base_novedades = NovedadRonda.objects.filter(empresa__activa=True)

    ejecuciones_qs = (
        base_ejecuciones
        .select_related("empresa", "instalacion", "guardia", "turno")
        .annotate(total_novedades=Count("novedades", distinct=True))
        .prefetch_related(
            Prefetch(
                "marcajes",
                queryset=base_registros
                .select_related("punto_control")
                .order_by("registrado_en_dispositivo", "creado_en", "id"),
            ),
            Prefetch(
                "novedades",
                queryset=base_novedades.order_by("registrado_en_dispositivo", "creado_en", "id"),
            ),
        )
        .order_by("-iniciada_en_dispositivo")
    )
    registros_qs = (
        base_registros
        .select_related("empresa", "instalacion", "punto_control", "guardia", "turno", "ejecucion_ronda")
        .prefetch_related("novedades")
        .order_by("-registrado_en_dispositivo")
    )
    novedades_qs = (
        base_novedades
        .select_related("empresa", "instalacion", "guardia", "turno", "registro_ronda", "ejecucion_ronda")
        .order_by("-registrado_en_dispositivo")
    )

    inst_uuid = _parsear_uuid_opcional(instalacion_id)
    if inst_uuid is not None:
        ejecuciones_qs = ejecuciones_qs.filter(instalacion_id=inst_uuid)
        registros_qs = registros_qs.filter(instalacion_id=inst_uuid)
        novedades_qs = novedades_qs.filter(instalacion_id=inst_uuid)

    grd_uuid = _parsear_uuid_opcional(guardia_id)
    if grd_uuid is not None:
        ejecuciones_qs = ejecuciones_qs.filter(guardia_id=grd_uuid)
        registros_qs = registros_qs.filter(guardia_id=grd_uuid)
        novedades_qs = novedades_qs.filter(guardia_id=grd_uuid)

    fecha_obj = _parsear_fecha_opcional(fecha)
    if fecha_obj is not None:
        ejecuciones_qs = ejecuciones_qs.filter(iniciada_en_dispositivo__date=fecha_obj)
        registros_qs = registros_qs.filter(registrado_en_dispositivo__date=fecha_obj)
        novedades_qs = novedades_qs.filter(registrado_en_dispositivo__date=fecha_obj)

    filtro_novedad = (novedad or "").strip().lower()
    if filtro_novedad == "con":
        ejecuciones_qs = ejecuciones_qs.filter(tiene_novedad=True)
    elif filtro_novedad == "sin":
        ejecuciones_qs = ejecuciones_qs.filter(tiene_novedad=False)

    ejecuciones_ronda = list(ejecuciones_qs[:50])
    registros = list(registros_qs[:limite])
    registros_sin_ronda = [r for r in registros if r.ejecucion_ronda_id is None]
    novedades = list(novedades_qs[:limite])

    return {
        "ejecuciones_ronda": ejecuciones_ronda,
        "registros": registros,
        "registros_sin_ronda": registros_sin_ronda,
        "novedades": novedades,
        "resumen": {
            "total_rondas": len(ejecuciones_ronda),
            "rondas_completadas": sum(
                1 for r in ejecuciones_ronda if r.estado == EjecucionRonda.Estado.FINALIZADA
            ),
            "rondas_incompletas": sum(
                1 for r in ejecuciones_ronda if r.estado == EjecucionRonda.Estado.INCOMPLETA
            ),
            "rondas_en_curso": sum(
                1 for r in ejecuciones_ronda if r.estado == EjecucionRonda.Estado.EN_CURSO
            ),
            "rondas_con_novedad": sum(1 for r in ejecuciones_ronda if r.tiene_novedad),
            "total_registros": len(registros),
            "validos": sum(
                1 for r in registros if r.estado_validacion == RegistroRonda.EstadoValidacion.VALIDO
            ),
            "atrasados": sum(
                1
                for r in registros
                if r.estado_validacion == RegistroRonda.EstadoValidacion.ATRASADO
            ),
            "fuera_geocerca": sum(
                1
                for r in registros
                if r.estado_validacion == RegistroRonda.EstadoValidacion.FUERA_GEOCERCA
            ),
            "qr_invalidos": sum(
                1
                for r in registros
                if r.estado_validacion == RegistroRonda.EstadoValidacion.QR_INVALIDO
            ),
            "novedades_abiertas": sum(
                1 for n in novedades if n.estado != NovedadRonda.Estado.RESUELTA
            ),
        },
        "actualizado_en": timezone.now(),
    }


def obtener_detalle_ronda(
    ronda_id: uuid.UUID,
    *,
    empresa: Empresa | None,
    permitir_todas_empresas: bool = False,
) -> dict[str, Any]:
    """Obtiene el detalle completo y datos GPS seguros para Leaflet de una ``EjecucionRonda``.

    Aplica aislamiento multi-empresa estricto (anti-IDOR): si la ronda no existe o pertenece
    a otra empresa lanza ``Http404``.
    """
    if empresa is None and not permitir_todas_empresas:
        raise PermissionDenied("Se requiere una empresa activa para consultar el detalle de ronda.")

    if empresa is not None:
        ronda = (
            EjecucionRonda.objects.por_empresa(empresa)
            .select_related("empresa", "instalacion", "guardia", "turno")
            .filter(id=ronda_id)
            .first()
        )
    else:
        ronda = (
            EjecucionRonda.objects.select_related("empresa", "instalacion", "guardia", "turno")
            .filter(id=ronda_id, empresa__activa=True)
            .first()
        )

    if ronda is None:
        raise Http404("La ronda solicitada no existe.")

    empresa_ronda = ronda.empresa
    fotos_prefetch = Prefetch(
        "fotos",
        queryset=FotoNovedad.objects.por_empresa(empresa_ronda).order_by(
            "orden", "creado_en", "id"
        ),
    )
    marcajes = list(
        RegistroRonda.objects.por_empresa(empresa_ronda)
        .filter(ejecucion_ronda=ronda)
        .select_related("punto_control")
        .prefetch_related(
            Prefetch(
                "novedades",
                queryset=NovedadRonda.objects.por_empresa(empresa_ronda)
                .prefetch_related(fotos_prefetch)
                .order_by("registrado_en_dispositivo", "creado_en", "id"),
            )
        )
        .order_by("registrado_en_dispositivo", "creado_en", "id")
    )
    novedades = list(
        NovedadRonda.objects.por_empresa(empresa_ronda)
        .filter(Q(ejecucion_ronda=ronda) | Q(registro_ronda__ejecucion_ronda=ronda))
        .select_related("registro_ronda", "registro_ronda__punto_control")
        .prefetch_related(fotos_prefetch)
        .distinct()
        .order_by("registrado_en_dispositivo", "creado_en", "id")
    )

    puntos_escaneados_ids = {m.punto_control_id for m in marcajes}
    puntos_faltantes = list(
        PuntoControl.objects.por_empresa(empresa_ronda)
        .filter(instalacion=ronda.instalacion, activo=True)
        .exclude(id__in=puntos_escaneados_ids)
        .order_by("orden_secuencial", "nombre")
    )

    marcajes_mapa: list[dict[str, Any]] = []
    marcaje_ids: set[uuid.UUID] = set()
    for orden, marcaje in enumerate(marcajes, start=1):
        marcaje_ids.add(marcaje.id)
        novedades_marcaje = []
        for nov in marcaje.novedades.all():
            fotos_urls = [item_foto["url"] for item_foto in nov.galeria_fotos]
            novedades_marcaje.append(
                {
                    "id": str(nov.id),
                    "titulo": nov.titulo,
                    "descripcion": nov.descripcion,
                    "severidad": nov.severidad,
                    "severidad_etiqueta": nov.get_severidad_display(),
                    "foto_url": fotos_urls[0] if fotos_urls else None,
                    "fotos_urls": fotos_urls,
                    "audio_url": nov.audio_novedad.url if nov.audio_novedad else None,
                    "hora_legible": timezone.localtime(nov.registrado_en_dispositivo).strftime("%H:%M:%S"),
                }
            )
        tiene_gps = marcaje.latitud is not None and marcaje.longitud is not None
        marcajes_mapa.append(
            {
                "orden": orden,
                "id": str(marcaje.id),
                "punto_codigo": marcaje.punto_control.codigo_interno,
                "punto_nombre": marcaje.punto_control.nombre,
                "latitud": float(marcaje.latitud) if marcaje.latitud is not None else None,
                "longitud": float(marcaje.longitud) if marcaje.longitud is not None else None,
                "precision_gps_metros": (
                    float(marcaje.precision_gps_metros)
                    if marcaje.precision_gps_metros is not None
                    else None
                ),
                "tiene_gps": tiene_gps,
                "hora_dispositivo_legible": timezone.localtime(
                    marcaje.registrado_en_dispositivo
                ).strftime("%H:%M:%S"),
                "hora_servidor_legible": timezone.localtime(
                    marcaje.sincronizado_en_servidor
                ).strftime("%H:%M:%S"),
                "tiempo_tramo_legible": marcaje.tiempo_tramo_legible,
                "estado_validacion": marcaje.estado_validacion,
                "estado_validacion_etiqueta": marcaje.get_estado_validacion_display(),
                "capturado_sin_conexion": bool(marcaje.capturado_sin_conexion),
                "sin_novedad": bool(marcaje.sin_novedad and not novedades_marcaje),
                "observacion": marcaje.observacion,
                "foto_url": marcaje.evidencia_fotografica.url if marcaje.evidencia_fotografica else None,
                "tiene_novedad": bool(novedades_marcaje),
                "novedades": novedades_marcaje,
            }
        )

    novedades_sin_marcaje = []
    for nov in novedades:
        if nov.registro_ronda_id is None or nov.registro_ronda_id not in marcaje_ids:
            fotos_urls = [item_foto["url"] for item_foto in nov.galeria_fotos]
            novedades_sin_marcaje.append(
                {
                    "id": str(nov.id),
                    "titulo": nov.titulo,
                    "descripcion": nov.descripcion,
                    "severidad": nov.severidad,
                    "severidad_etiqueta": nov.get_severidad_display(),
                    "latitud": float(nov.latitud) if nov.latitud is not None else None,
                    "longitud": float(nov.longitud) if nov.longitud is not None else None,
                    "foto_url": fotos_urls[0] if fotos_urls else None,
                    "fotos_urls": fotos_urls,
                    "audio_url": nov.audio_novedad.url if nov.audio_novedad else None,
                    "hora_legible": timezone.localtime(nov.registrado_en_dispositivo).strftime("%H:%M:%S"),
                }
            )

    tiene_coordenadas_mapa = any(m["tiene_gps"] for m in marcajes_mapa) or any(
        n["latitud"] is not None and n["longitud"] is not None for n in novedades_sin_marcaje
    )

    instalacion = ronda.instalacion
    datos_mapa: dict[str, Any] = {
        "ronda_id": str(ronda.id),
        "instalacion": {
            "nombre": instalacion.nombre,
            "codigo": instalacion.codigo,
            "latitud": (
                float(instalacion.latitud_referencia)
                if instalacion.latitud_referencia is not None
                else None
            ),
            "longitud": (
                float(instalacion.longitud_referencia)
                if instalacion.longitud_referencia is not None
                else None
            ),
            "radio_geocerca_metros": instalacion.radio_geocerca_metros,
        },
        "marcajes": marcajes_mapa,
        "novedades_sin_marcaje": novedades_sin_marcaje,
    }

    return {
        "empresa": empresa_ronda,
        "ronda": ronda,
        "marcajes": marcajes,
        "novedades": novedades,
        "puntos_faltantes": puntos_faltantes,
        "tiene_coordenadas_mapa": tiene_coordenadas_mapa,
        "datos_mapa": datos_mapa,
    }


def obtener_datos_reporte_empresa(
    empresa: Empresa,
    *,
    instalacion_id: str = "",
    fecha_desde: str = "",
    fecha_hasta: str = "",
) -> dict[str, Any]:
    """Construye KPIs y listados de cumplimiento de rondas para el reporte imprimible por empresa."""
    registros_qs = (
        RegistroRonda.objects.por_empresa(empresa)
        .select_related("instalacion", "punto_control", "guardia", "turno")
        .order_by("-registrado_en_dispositivo")
    )
    novedades_qs = (
        NovedadRonda.objects.por_empresa(empresa)
        .select_related("instalacion", "guardia", "turno")
        .order_by("-registrado_en_dispositivo")
    )

    inst_uuid = _parsear_uuid_opcional(instalacion_id)
    if inst_uuid is not None:
        registros_qs = registros_qs.filter(instalacion_id=inst_uuid)
        novedades_qs = novedades_qs.filter(instalacion_id=inst_uuid)

    desde_obj = _parsear_fecha_opcional(fecha_desde)
    if desde_obj is not None:
        registros_qs = registros_qs.filter(registrado_en_dispositivo__date__gte=desde_obj)
        novedades_qs = novedades_qs.filter(registrado_en_dispositivo__date__gte=desde_obj)

    hasta_obj = _parsear_fecha_opcional(fecha_hasta)
    if hasta_obj is not None:
        registros_qs = registros_qs.filter(registrado_en_dispositivo__date__lte=hasta_obj)
        novedades_qs = novedades_qs.filter(registrado_en_dispositivo__date__lte=hasta_obj)

    registros = list(registros_qs[:500])
    novedades = list(novedades_qs[:200])
    total = len(registros)
    validos = sum(
        1 for r in registros if r.estado_validacion == RegistroRonda.EstadoValidacion.VALIDO
    )
    cumplimiento_pct = round((validos / total) * 100.0, 1) if total > 0 else 0.0

    return {
        "empresa": empresa,
        "registros": registros,
        "novedades": novedades,
        "kpis": {
            "total_rondas": total,
            "total_marcajes": total,
            "rondas_validas": validos,
            "marcajes_validos": validos,
            "rondas_atrasadas": sum(
                1
                for r in registros
                if r.estado_validacion == RegistroRonda.EstadoValidacion.ATRASADO
            ),
            "marcajes_atrasados": sum(
                1
                for r in registros
                if r.estado_validacion == RegistroRonda.EstadoValidacion.ATRASADO
            ),
            "rondas_fuera_geocerca": sum(
                1
                for r in registros
                if r.estado_validacion == RegistroRonda.EstadoValidacion.FUERA_GEOCERCA
            ),
            "rondas_qr_invalido": sum(
                1
                for r in registros
                if r.estado_validacion == RegistroRonda.EstadoValidacion.QR_INVALIDO
            ),
            "total_novedades": len(novedades),
            "novedades_criticas": sum(
                1
                for n in novedades
                if n.severidad in {NovedadRonda.Severidad.ALTA, NovedadRonda.Severidad.CRITICA}
            ),
            "porcentaje_cumplimiento": cumplimiento_pct,
        },
        "generado_en": timezone.now(),
        "filtros": {
            "instalacion_id": instalacion_id,
            "fecha_desde": fecha_desde,
            "fecha_hasta": fecha_hasta,
        },
    }

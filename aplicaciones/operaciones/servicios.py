"""Servicios de dominio del módulo de operaciones, códigos QR HMAC y gestión de empresa."""
from __future__ import annotations

import base64
import hashlib
import hmac
import io
import re
import secrets
import uuid
from datetime import datetime, time, timedelta
from decimal import Decimal
from typing import Any

import qrcode
from qrcode.constants import ERROR_CORRECT_M

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import IntegrityError, transaction
from django.db.models import QuerySet
from django.utils import timezone

from aplicaciones.comun.seguridad_qr import (
    generar_codigo_qr_firmado,
    validar_codigo_qr_firmado,
)
from aplicaciones.contratos.servicios import (
    obtener_contrato_vigente,
    validar_vigencia_contrato,
    verificar_limites_plan,
)
from aplicaciones.cuentas.models import AuditoriaAccion, Empresa, Usuario
from aplicaciones.cuentas.servicios import derivar_pin_desde_rut, registrar_auditoria
from aplicaciones.operaciones.models import (
    DispositivoInstalacion,
    Instalacion,
    PuntoControl,
    Turno,
)

ROLES_PERSONAL_GESTIONABLE: set[str] = {
    Usuario.Rol.GUARDIA,
    Usuario.Rol.SUPERVISOR,
}

ALFABETO_CODIGO_VINCULACION: str = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
HORAS_EXPIRACION_CODIGO_VINCULACION: int = 24
_REGEX_PIN_4: re.Pattern[str] = re.compile(r"^\d{4}$")


def generar_token_qr(punto: PuntoControl) -> str:
    """Genera el token QR firmado con HMAC-SHA256 en formato ``empresa_id|instalacion_id|punto_id|firma``."""
    if not punto.empresa_id or not punto.instalacion_id or not punto.id:
        raise ValidationError(
            "El punto de control debe tener empresa, instalación e identificador válidos."
        )
    if punto.instalacion.empresa_id != punto.empresa_id:
        raise PermissionDenied(
            "Inconsistencia multi-empresa: la instalación no pertenece a la empresa del punto."
        )
    return generar_codigo_qr_firmado(
        empresa_id=punto.empresa_id,
        instalacion_id=punto.instalacion_id,
        punto_id=punto.id,
    )


def validar_token_qr(token: str, empresa: Empresa) -> PuntoControl:
    """Valida firma HMAC-SHA256 y pertenencia estricta a ``empresa``, devolviendo el ``PuntoControl``.

    - Lanza ``PermissionDenied`` si el token corresponde a otra empresa (aislamiento Zero-Trust).
    - Lanza ``ValidationError`` si el formato, UUID, firma HMAC o punto activo son inválidos.
    """
    es_valido, datos, motivo = validar_codigo_qr_firmado(
        token,
        empresa_esperada_id=empresa.id,
    )
    if not es_valido or datos is None:
        if motivo == "EMPRESA_NO_COINCIDE":
            raise PermissionDenied(
                "El código QR escaneado pertenece a otra empresa y no está autorizado."
            )
        raise ValidationError(
            f"Código QR inválido o adulterado ({motivo or 'ERROR_VALIDACION'})."
        )

    punto = (
        PuntoControl.objects.por_empresa(empresa)
        .select_related("instalacion", "empresa")
        .filter(
            id=datos["punto_id"],
            instalacion_id=datos["instalacion_id"],
            activo=True,
            instalacion__activa=True,
        )
        .first()
    )
    if punto is None:
        raise ValidationError(
            "El punto de control asociado al código QR no existe o se encuentra inactivo."
        )

    token_esperado = generar_token_qr(punto)
    if not hmac.compare_digest(token.strip(), token_esperado):
        raise ValidationError("La firma HMAC del código QR no coincide con el punto registrado.")

    return punto


def generar_qr_data_uri(token: str) -> str:
    """Genera una imagen PNG en Data URI (Base64) escaneable para el token QR firmado."""
    qr = qrcode.QRCode(
        version=None,
        error_correction=ERROR_CORRECT_M,
        box_size=8,
        border=2,
    )
    qr.add_data(token)
    qr.make(fit=True)
    imagen = qr.make_image(fill_color="#0F172A", back_color="#FFFFFF")
    buffer = io.BytesIO()
    imagen.save(buffer, format="PNG")
    codificado = base64.b64encode(buffer.getvalue()).decode("ascii")
    return f"data:image/png;base64,{codificado}"


def obtener_puntos_para_etiquetas_qr(
    empresa: Empresa,
    instalacion_id: str | uuid.UUID | None = None,
) -> QuerySet[PuntoControl]:
    """Obtiene los puntos de control activos de la empresa para impresión de etiquetas QR."""
    consulta = (
        PuntoControl.objects.por_empresa(empresa)
        .select_related("instalacion", "empresa")
        .filter(activo=True, instalacion__activa=True)
        .order_by("instalacion__nombre", "orden_secuencial", "nombre")
    )
    if instalacion_id:
        try:
            inst_uuid = uuid.UUID(str(instalacion_id))
        except ValueError:
            return consulta.none()
        consulta = consulta.filter(instalacion_id=inst_uuid)
    return consulta


def obtener_instalaciones_activas(empresa: Empresa) -> QuerySet[Instalacion]:
    """Lista las instalaciones activas pertenecientes exclusivamente a ``empresa``."""
    return Instalacion.objects.por_empresa(empresa).filter(activa=True).order_by("nombre")


def _validar_coordenadas(
    latitud: Decimal | None,
    longitud: Decimal | None,
) -> None:
    if latitud is not None and (latitud < Decimal("-90") or latitud > Decimal("90")):
        raise ValidationError("La latitud debe estar entre -90 y 90 grados.")
    if longitud is not None and (longitud < Decimal("-180") or longitud > Decimal("180")):
        raise ValidationError("La longitud debe estar entre -180 y 180 grados.")


def obtener_resumen_gestion_empresa(empresa: Empresa) -> dict[str, Any]:
    """Obtiene conteos operativos aislados por ``empresa`` y topes del plan vigente."""
    contrato = obtener_contrato_vigente(empresa)
    instalaciones_activas = Instalacion.objects.por_empresa(empresa).filter(activa=True).count()
    puntos_activos = PuntoControl.objects.por_empresa(empresa).filter(activo=True).count()
    guardias_activos = (
        Usuario.objects.por_empresa(empresa)
        .filter(rol=Usuario.Rol.GUARDIA, is_active=True)
        .count()
    )
    turnos_vigentes = (
        Turno.objects.por_empresa(empresa)
        .filter(estado__in=[Turno.Estado.PROGRAMADO, Turno.Estado.EN_CURSO])
        .count()
    )
    return {
        "instalaciones_activas": instalaciones_activas,
        "puntos_activos": puntos_activos,
        "guardias_activos": guardias_activos,
        "turnos_vigentes": turnos_vigentes,
        "max_instalaciones": int(contrato.plan.max_instalaciones) if contrato else 0,
        "max_puntos_control": int(contrato.plan.max_puntos_control) if contrato else 0,
        "max_guardias": int(contrato.plan.max_guardias) if contrato else 0,
        "plan_nombre": contrato.plan.nombre if contrato else "Sin plan",
        "estado_contrato": contrato.estado if contrato else "SIN_CONTRATO",
        "permite_operacion": bool(contrato and contrato.permite_operacion),
    }


# =============================================================================
# Instalaciones
# =============================================================================
def listar_instalaciones_empresa(empresa: Empresa) -> QuerySet[Instalacion]:
    """Lista todas las instalaciones pertenecientes exclusivamente a ``empresa``."""
    return Instalacion.objects.por_empresa(empresa).order_by("nombre")


def crear_instalacion_empresa(
    empresa: Empresa,
    *,
    codigo: str,
    nombre: str,
    direccion: str = "",
    latitud_referencia: Decimal | None = None,
    longitud_referencia: Decimal | None = None,
    radio_geocerca_metros: int = 150,
    tolerancia_atraso_minutos: int = 15,
    frecuencia_ronda_minutos: int = 60,
    sin_rondas_desde: time | None = None,
    sin_rondas_hasta: time | None = None,
    cantidad_qr_inicial: int = 0,
    actor: Usuario,
    direccion_ip: str | None = None,
    agente_usuario: str = "",
) -> Instalacion:
    """Crea una instalación verificando contrato, cuotas del plan y genera N puntos QR opcionales."""
    verificar_limites_plan(empresa, "instalaciones", cantidad_adicional=1)

    cod = codigo.strip().upper()
    nom = nombre.strip()
    if not cod or not nom:
        raise ValidationError("El código interno y el nombre de la instalación son obligatorios.")
    if radio_geocerca_metros <= 0:
        raise ValidationError("El radio de geocerca debe ser mayor a cero metros.")
    if tolerancia_atraso_minutos < 0:
        raise ValidationError("La tolerancia de atraso no puede ser negativa.")
    if frecuencia_ronda_minutos < 0:
        raise ValidationError("La frecuencia de ronda no puede ser negativa.")
    if (sin_rondas_desde is None) != (sin_rondas_hasta is None):
        raise ValidationError(
            "Debes indicar tanto la hora de inicio como de término de la franja sin rondas."
        )
    if cantidad_qr_inicial < 0 or cantidad_qr_inicial > 100:
        raise ValidationError("La cantidad de puntos QR iniciales debe estar entre 0 y 100.")
    _validar_coordenadas(latitud_referencia, longitud_referencia)

    if cantidad_qr_inicial > 0:
        verificar_limites_plan(empresa, "puntos_qr", cantidad_adicional=cantidad_qr_inicial)

    if Instalacion.objects.por_empresa(empresa).filter(codigo__iexact=cod).exists():
        raise ValidationError(f"Ya existe una instalación con el código '{cod}' en esta empresa.")

    with transaction.atomic():
        instalacion = Instalacion.objects.create(
            empresa=empresa,
            codigo=cod,
            nombre=nom,
            direccion=direccion.strip(),
            latitud_referencia=latitud_referencia,
            longitud_referencia=longitud_referencia,
            radio_geocerca_metros=radio_geocerca_metros,
            tolerancia_atraso_minutos=tolerancia_atraso_minutos,
            frecuencia_ronda_minutos=frecuencia_ronda_minutos,
            sin_rondas_desde=sin_rondas_desde,
            sin_rondas_hasta=sin_rondas_hasta,
            activa=True,
        )
        for indice in range(1, cantidad_qr_inicial + 1):
            PuntoControl.objects.create(
                empresa=empresa,
                instalacion=instalacion,
                codigo_interno=f"QR-{indice:02d}",
                nombre=f"Punto {indice:02d}",
                orden_secuencial=indice,
                activo=True,
            )
        registrar_auditoria(
            accion="INSTALACION_CREADA",
            entidad="Instalacion",
            entidad_id=str(instalacion.id),
            empresa=empresa,
            usuario=actor,
            resultado=AuditoriaAccion.Resultado.EXITOSO,
            direccion_ip=direccion_ip,
            agente_usuario=agente_usuario,
            detalle={
                "codigo": instalacion.codigo,
                "nombre": instalacion.nombre,
                "frecuencia_ronda_minutos": instalacion.frecuencia_ronda_minutos,
                "cantidad_qr_inicial": cantidad_qr_inicial,
            },
        )
    return instalacion


def editar_instalacion_empresa(
    empresa: Empresa,
    *,
    instalacion_id: uuid.UUID,
    codigo: str,
    nombre: str,
    direccion: str = "",
    latitud_referencia: Decimal | None = None,
    longitud_referencia: Decimal | None = None,
    radio_geocerca_metros: int = 150,
    tolerancia_atraso_minutos: int = 15,
    frecuencia_ronda_minutos: int = 60,
    sin_rondas_desde: time | None = None,
    sin_rondas_hasta: time | None = None,
    activa: bool = True,
    actor: Usuario,
    direccion_ip: str | None = None,
    agente_usuario: str = "",
) -> Instalacion:
    """Edita una instalación aislada estrictamente por ``empresa`` con auditoría."""
    validar_vigencia_contrato(empresa)

    cod = codigo.strip().upper()
    nom = nombre.strip()
    if not cod or not nom:
        raise ValidationError("El código interno y el nombre de la instalación son obligatorios.")
    if radio_geocerca_metros <= 0:
        raise ValidationError("El radio de geocerca debe ser mayor a cero metros.")
    if tolerancia_atraso_minutos < 0:
        raise ValidationError("La tolerancia de atraso no puede ser negativa.")
    if frecuencia_ronda_minutos < 0:
        raise ValidationError("La frecuencia de ronda no puede ser negativa.")
    if (sin_rondas_desde is None) != (sin_rondas_hasta is None):
        raise ValidationError(
            "Debes indicar tanto la hora de inicio como de término de la franja sin rondas."
        )
    _validar_coordenadas(latitud_referencia, longitud_referencia)

    with transaction.atomic():
        instalacion = (
            Instalacion.objects.por_empresa(empresa)
            .select_for_update()
            .filter(id=instalacion_id)
            .first()
        )
        if instalacion is None:
            raise PermissionDenied("La instalación solicitada no pertenece a tu empresa.")

        if not instalacion.activa and activa:
            verificar_limites_plan(empresa, "instalaciones", cantidad_adicional=1)

        if (
            Instalacion.objects.por_empresa(empresa)
            .filter(codigo__iexact=cod)
            .exclude(id=instalacion.id)
            .exists()
        ):
            raise ValidationError(
                f"Ya existe otra instalación con el código '{cod}' en esta empresa."
            )

        instalacion.codigo = cod
        instalacion.nombre = nom
        instalacion.direccion = direccion.strip()
        instalacion.latitud_referencia = latitud_referencia
        instalacion.longitud_referencia = longitud_referencia
        instalacion.radio_geocerca_metros = radio_geocerca_metros
        instalacion.tolerancia_atraso_minutos = tolerancia_atraso_minutos
        instalacion.frecuencia_ronda_minutos = frecuencia_ronda_minutos
        instalacion.sin_rondas_desde = sin_rondas_desde
        instalacion.sin_rondas_hasta = sin_rondas_hasta
        instalacion.activa = bool(activa)
        instalacion.save(
            update_fields=[
                "codigo",
                "nombre",
                "direccion",
                "latitud_referencia",
                "longitud_referencia",
                "radio_geocerca_metros",
                "tolerancia_atraso_minutos",
                "frecuencia_ronda_minutos",
                "sin_rondas_desde",
                "sin_rondas_hasta",
                "activa",
                "actualizado_en",
            ]
        )
        registrar_auditoria(
            accion="INSTALACION_EDITADA",
            entidad="Instalacion",
            entidad_id=str(instalacion.id),
            empresa=empresa,
            usuario=actor,
            resultado=AuditoriaAccion.Resultado.EXITOSO,
            direccion_ip=direccion_ip,
            agente_usuario=agente_usuario,
            detalle={
                "codigo": instalacion.codigo,
                "nombre": instalacion.nombre,
                "activa": instalacion.activa,
            },
        )
    return instalacion


# =============================================================================
# Puntos de Control QR
# =============================================================================
def listar_puntos_empresa(
    empresa: Empresa,
    instalacion_id: str | uuid.UUID | None = None,
) -> QuerySet[PuntoControl]:
    """Lista los puntos de control QR pertenecientes exclusivamente a ``empresa``."""
    consulta = (
        PuntoControl.objects.por_empresa(empresa)
        .select_related("instalacion")
        .order_by("instalacion__nombre", "orden_secuencial", "nombre")
    )
    if instalacion_id:
        try:
            inst_uuid = uuid.UUID(str(instalacion_id))
        except ValueError:
            return consulta.none()
        consulta = consulta.filter(instalacion_id=inst_uuid)
    return consulta


def crear_punto_control_empresa(
    empresa: Empresa,
    *,
    instalacion_id: uuid.UUID,
    codigo_interno: str,
    nombre: str,
    ubicacion_detalle: str = "",
    orden_secuencial: int = 1,
    latitud: Decimal | None = None,
    longitud: Decimal | None = None,
    requiere_foto: bool = False,
    actor: Usuario,
    direccion_ip: str | None = None,
    agente_usuario: str = "",
) -> PuntoControl:
    """Crea un punto QR firmado HMAC-SHA256 verificando límite del plan y pertenencia."""
    verificar_limites_plan(empresa, "puntos_qr", cantidad_adicional=1)

    cod = codigo_interno.strip().upper()
    nom = nombre.strip()
    if not cod or not nom:
        raise ValidationError("El código interno y el nombre del punto son obligatorios.")
    if orden_secuencial < 1:
        raise ValidationError("El orden secuencial debe ser mayor o igual a 1.")
    _validar_coordenadas(latitud, longitud)

    instalacion = Instalacion.objects.por_empresa(empresa).filter(id=instalacion_id).first()
    if instalacion is None:
        raise PermissionDenied("La instalación seleccionada no pertenece a tu empresa.")

    if (
        PuntoControl.objects.por_empresa(empresa)
        .filter(instalacion=instalacion, codigo_interno__iexact=cod)
        .exists()
    ):
        raise ValidationError(
            f"Ya existe un punto con código '{cod}' en la instalación '{instalacion.nombre}'."
        )

    with transaction.atomic():
        punto = PuntoControl.objects.create(
            empresa=empresa,
            instalacion=instalacion,
            codigo_interno=cod,
            nombre=nom,
            ubicacion_detalle=ubicacion_detalle.strip(),
            orden_secuencial=orden_secuencial,
            latitud=latitud,
            longitud=longitud,
            requiere_foto=bool(requiere_foto),
            activo=True,
        )
        registrar_auditoria(
            accion="PUNTO_CONTROL_CREADO",
            entidad="PuntoControl",
            entidad_id=str(punto.id),
            empresa=empresa,
            usuario=actor,
            resultado=AuditoriaAccion.Resultado.EXITOSO,
            direccion_ip=direccion_ip,
            agente_usuario=agente_usuario,
            detalle={
                "instalacion_id": str(instalacion.id),
                "codigo_interno": punto.codigo_interno,
                "nombre": punto.nombre,
            },
        )
    return punto


def crear_puntos_control_lote_empresa(
    empresa: Empresa,
    *,
    instalacion_id: uuid.UUID,
    puntos_datos: list[dict[str, Any]],
    actor: Usuario,
    direccion_ip: str | None = None,
    agente_usuario: str = "",
) -> list[PuntoControl]:
    """Crea múltiples puntos QR firmados HMAC-SHA256 en una sola transacción atómica."""
    if not puntos_datos:
        raise ValidationError("Debes ingresar al menos un punto de control QR.")
    if len(puntos_datos) > 100:
        raise ValidationError("Puedes crear un máximo de 100 puntos de control por lote.")

    verificar_limites_plan(empresa, "puntos_qr", cantidad_adicional=len(puntos_datos))

    instalacion = Instalacion.objects.por_empresa(empresa).filter(id=instalacion_id).first()
    if instalacion is None:
        raise PermissionDenied("La instalación seleccionada no pertenece a tu empresa.")

    codigos_existentes = {
        c.upper()
        for c in PuntoControl.objects.por_empresa(empresa)
        .filter(instalacion=instalacion)
        .values_list("codigo_interno", flat=True)
    }
    codigos_lote: set[str] = set()
    normalizados: list[dict[str, Any]] = []

    for indice, dato in enumerate(puntos_datos, start=1):
        cod = str(dato.get("codigo_interno", "")).strip().upper()
        nom = str(dato.get("nombre", "")).strip()
        if not cod or not nom:
            raise ValidationError(
                f"Punto #{indice}: el código interno y el nombre del punto son obligatorios."
            )
        if cod in codigos_lote:
            raise ValidationError(
                f"Punto #{indice}: el código '{cod}' está repetido dentro del mismo lote."
            )
        if cod in codigos_existentes:
            raise ValidationError(
                f"Punto #{indice}: ya existe un punto con código '{cod}' en '{instalacion.nombre}'."
            )
        orden = int(dato.get("orden_secuencial", indice) or indice)
        if orden < 1:
            raise ValidationError(f"Punto #{indice}: el orden secuencial debe ser mayor o igual a 1.")
        lat = dato.get("latitud")
        lon = dato.get("longitud")
        _validar_coordenadas(lat, lon)

        codigos_lote.add(cod)
        normalizados.append(
            {
                "codigo_interno": cod,
                "nombre": nom,
                "ubicacion_detalle": str(dato.get("ubicacion_detalle", "")).strip(),
                "orden_secuencial": orden,
                "latitud": lat,
                "longitud": lon,
                "requiere_foto": bool(dato.get("requiere_foto", False)),
            }
        )

    creados: list[PuntoControl] = []
    with transaction.atomic():
        for item in normalizados:
            punto = PuntoControl.objects.create(
                empresa=empresa,
                instalacion=instalacion,
                codigo_interno=item["codigo_interno"],
                nombre=item["nombre"],
                ubicacion_detalle=item["ubicacion_detalle"],
                orden_secuencial=item["orden_secuencial"],
                latitud=item["latitud"],
                longitud=item["longitud"],
                requiere_foto=item["requiere_foto"],
                activo=True,
            )
            creados.append(punto)

        registrar_auditoria(
            accion="PUNTOS_CONTROL_CREADOS_LOTE" if len(creados) > 1 else "PUNTO_CONTROL_CREADO",
            entidad="PuntoControl",
            entidad_id=str(creados[0].id),
            empresa=empresa,
            usuario=actor,
            resultado=AuditoriaAccion.Resultado.EXITOSO,
            direccion_ip=direccion_ip,
            agente_usuario=agente_usuario,
            detalle={
                "instalacion_id": str(instalacion.id),
                "cantidad": len(creados),
                "codigos": [p.codigo_interno for p in creados],
            },
        )
    return creados


def editar_punto_control_empresa(
    empresa: Empresa,
    *,
    punto_id: uuid.UUID,
    instalacion_id: uuid.UUID,
    codigo_interno: str,
    nombre: str,
    ubicacion_detalle: str = "",
    orden_secuencial: int = 1,
    latitud: Decimal | None = None,
    longitud: Decimal | None = None,
    requiere_foto: bool = False,
    activo: bool = True,
    actor: Usuario,
    direccion_ip: str | None = None,
    agente_usuario: str = "",
) -> PuntoControl:
    """Edita un punto de control QR aislado por ``empresa`` y regenera firma si cambia instalación."""
    validar_vigencia_contrato(empresa)

    cod = codigo_interno.strip().upper()
    nom = nombre.strip()
    if not cod or not nom:
        raise ValidationError("El código interno y el nombre del punto son obligatorios.")
    if orden_secuencial < 1:
        raise ValidationError("El orden secuencial debe ser mayor o igual a 1.")
    _validar_coordenadas(latitud, longitud)

    instalacion = Instalacion.objects.por_empresa(empresa).filter(id=instalacion_id).first()
    if instalacion is None:
        raise PermissionDenied("La instalación seleccionada no pertenece a tu empresa.")

    with transaction.atomic():
        punto = (
            PuntoControl.objects.por_empresa(empresa)
            .select_for_update()
            .filter(id=punto_id)
            .first()
        )
        if punto is None:
            raise PermissionDenied("El punto de control solicitado no pertenece a tu empresa.")

        if not punto.activo and activo:
            verificar_limites_plan(empresa, "puntos_qr", cantidad_adicional=1)

        if (
            PuntoControl.objects.por_empresa(empresa)
            .filter(instalacion=instalacion, codigo_interno__iexact=cod)
            .exclude(id=punto.id)
            .exists()
        ):
            raise ValidationError(
                f"Ya existe otro punto con código '{cod}' en la instalación '{instalacion.nombre}'."
            )

        punto.instalacion = instalacion
        punto.codigo_interno = cod
        punto.nombre = nom
        punto.ubicacion_detalle = ubicacion_detalle.strip()
        punto.orden_secuencial = orden_secuencial
        punto.latitud = latitud
        punto.longitud = longitud
        punto.requiere_foto = bool(requiere_foto)
        punto.activo = bool(activo)
        punto.save()

        registrar_auditoria(
            accion="PUNTO_CONTROL_EDITADO",
            entidad="PuntoControl",
            entidad_id=str(punto.id),
            empresa=empresa,
            usuario=actor,
            resultado=AuditoriaAccion.Resultado.EXITOSO,
            direccion_ip=direccion_ip,
            agente_usuario=agente_usuario,
            detalle={
                "instalacion_id": str(instalacion.id),
                "codigo_interno": punto.codigo_interno,
                "activo": punto.activo,
            },
        )
    return punto


# =============================================================================
# Personal (Guardias y Supervisores)
# =============================================================================
def _resolver_instalaciones_asignables(
    empresa: Empresa,
    instalaciones_ids: list[uuid.UUID] | None,
) -> list[Instalacion]:
    """Valida que todas las instalaciones a asignar pertenezcan estrictamente a ``empresa``."""
    if not instalaciones_ids:
        return []
    ids_unicos = list(dict.fromkeys(instalaciones_ids))
    encontradas = list(Instalacion.objects.por_empresa(empresa).filter(id__in=ids_unicos))
    if len(encontradas) != len(ids_unicos):
        raise PermissionDenied(
            "Una o más instalaciones seleccionadas no pertenecen a tu empresa."
        )
    return encontradas


def listar_personal_empresa(empresa: Empresa) -> QuerySet[Usuario]:
    """Lista guardias y supervisores pertenecientes exclusivamente a ``empresa``."""
    return (
        Usuario.objects.por_empresa(empresa)
        .filter(rol__in=ROLES_PERSONAL_GESTIONABLE)
        .prefetch_related("instalaciones_asignadas")
        .order_by("rol", "first_name", "last_name", "username")
    )


def listar_guardias_activos_empresa(empresa: Empresa) -> QuerySet[Usuario]:
    """Lista solo guardias activos pertenecientes a ``empresa`` para asignación de turnos."""
    return (
        Usuario.objects.por_empresa(empresa)
        .filter(rol=Usuario.Rol.GUARDIA, is_active=True)
        .order_by("first_name", "last_name", "username")
    )


def _validar_pin_guardia_empresa(
    empresa: Empresa,
    *,
    pin_ronda: str,
    excluir_usuario_id: uuid.UUID | None = None,
) -> str:
    """Valida formato de 4 dígitos y unicidad de ``pin_ronda`` entre guardias activos de ``empresa``."""
    pin_limpio = (pin_ronda or "").strip()
    if not _REGEX_PIN_4.match(pin_limpio):
        raise ValidationError(
            "El PIN de ronda del guardia debe tener exactamente 4 dígitos numéricos."
        )
    consulta = Usuario.objects.por_empresa(empresa).filter(
        rol=Usuario.Rol.GUARDIA,
        is_active=True,
        pin_ronda=pin_limpio,
    )
    if excluir_usuario_id is not None:
        consulta = consulta.exclude(id=excluir_usuario_id)
    colision = consulta.first()
    if colision is not None:
        nombre_otro = colision.get_full_name().strip() or colision.username
        raise ValidationError(
            f"El PIN {pin_limpio} ya está asignado a otro guardia activo ({nombre_otro}). "
            "Ingresa un PIN de 4 dígitos distinto."
        )
    return pin_limpio


def crear_personal_empresa(
    empresa: Empresa,
    *,
    username: str,
    password: str = "",
    rol: str,
    first_name: str = "",
    last_name: str = "",
    rut_documento: str = "",
    pin_ronda: str = "",
    telefono: str = "",
    email: str = "",
    instalaciones_ids: list[uuid.UUID] | None = None,
    actor: Usuario,
    direccion_ip: str | None = None,
    agente_usuario: str = "",
) -> Usuario:
    """Crea un guardia o supervisor para ``empresa`` respetando límites del plan y PIN único."""
    validar_vigencia_contrato(empresa)

    rol_limpio = rol.strip()
    if rol_limpio not in ROLES_PERSONAL_GESTIONABLE:
        raise ValidationError("Solo se permite crear personal con rol Guardia o Supervisor.")

    if rol_limpio == Usuario.Rol.GUARDIA:
        verificar_limites_plan(empresa, "guardias", cantidad_adicional=1)

    usuario_limpio = username.strip()
    if not usuario_limpio:
        raise ValidationError("El nombre de usuario es obligatorio.")

    password_limpia = password or ""
    if rol_limpio == Usuario.Rol.GUARDIA:
        if password_limpia and len(password_limpia) < 10:
            raise ValidationError("La contraseña debe tener al menos 10 caracteres.")
    else:
        if len(password_limpia) < 10:
            raise ValidationError("La contraseña debe tener al menos 10 caracteres.")

    if Usuario.objects.filter(username__iexact=usuario_limpio).exists():
        raise ValidationError(f"El nombre de usuario '{usuario_limpio}' ya está en uso.")

    rut_limpio = rut_documento.strip()[:32]
    pin_limpio = (pin_ronda or "").strip()
    if rol_limpio == Usuario.Rol.GUARDIA:
        if not pin_limpio and rut_limpio:
            pin_limpio = derivar_pin_desde_rut(rut_limpio)
        if pin_limpio:
            pin_limpio = _validar_pin_guardia_empresa(empresa, pin_ronda=pin_limpio)
        elif not password_limpia:
            raise ValidationError(
                "Debes indicar un PIN de ronda de 4 dígitos o un RUT válido para derivarlo automáticamente."
            )
    else:
        pin_limpio = ""

    instalaciones_asignar = (
        _resolver_instalaciones_asignables(empresa, instalaciones_ids)
        if instalaciones_ids is not None
        else []
    )

    try:
        with transaction.atomic():
            nuevo = Usuario.objects.create_user(
                username=usuario_limpio,
                password=password_limpia if password_limpia else None,
                email=email.strip(),
                first_name=first_name.strip()[:150],
                last_name=last_name.strip()[:150],
                empresa=empresa,
                rol=rol_limpio,
                rut_documento=rut_limpio,
                pin_ronda=pin_limpio,
                telefono=telefono.strip()[:30],
                is_active=True,
            )
            if not password_limpia:
                nuevo.set_unusable_password()
                nuevo.save(update_fields=["password"])
            if instalaciones_ids is not None:
                nuevo.instalaciones_asignadas.set(instalaciones_asignar)
            registrar_auditoria(
                accion="PERSONAL_CREADO",
                entidad="Usuario",
                entidad_id=str(nuevo.id),
                empresa=empresa,
                usuario=actor,
                resultado=AuditoriaAccion.Resultado.EXITOSO,
                direccion_ip=direccion_ip,
                agente_usuario=agente_usuario,
                detalle={
                    "username": nuevo.username,
                    "rol": nuevo.rol,
                    "tiene_pin_ronda": bool(nuevo.pin_ronda),
                    "instalaciones_asignadas": [str(i.id) for i in instalaciones_asignar],
                },
            )
    except IntegrityError as exc:
        if rol_limpio == Usuario.Rol.GUARDIA and pin_limpio:
            _validar_pin_guardia_empresa(empresa, pin_ronda=pin_limpio)
        raise ValidationError(
            "No fue posible crear el integrante por un conflicto de unicidad en la empresa."
        ) from exc
    return nuevo


def editar_personal_empresa(
    empresa: Empresa,
    *,
    usuario_id: uuid.UUID,
    first_name: str,
    last_name: str,
    rol: str,
    rut_documento: str,
    telefono: str,
    email: str,
    is_active: bool,
    pin_ronda: str | None = None,
    nueva_password: str = "",
    instalaciones_ids: list[uuid.UUID] | None = None,
    actor: Usuario,
    direccion_ip: str | None = None,
    agente_usuario: str = "",
) -> Usuario:
    """Edita un guardia o supervisor perteneciente exclusivamente a ``empresa``."""
    validar_vigencia_contrato(empresa)

    rol_limpio = rol.strip()
    if rol_limpio not in ROLES_PERSONAL_GESTIONABLE:
        raise ValidationError("Solo se permite asignar rol Guardia o Supervisor.")

    if nueva_password and len(nueva_password) < 10:
        raise ValidationError("La nueva contraseña debe tener al menos 10 caracteres.")

    instalaciones_asignar = (
        _resolver_instalaciones_asignables(empresa, instalaciones_ids)
        if instalaciones_ids is not None
        else None
    )

    rut_limpio = rut_documento.strip()[:32]
    try:
        with transaction.atomic():
            miembro = (
                Usuario.objects.por_empresa(empresa)
                .select_for_update()
                .filter(id=usuario_id, rol__in=ROLES_PERSONAL_GESTIONABLE)
                .first()
            )
            if miembro is None:
                raise PermissionDenied("El usuario solicitado no pertenece al equipo de tu empresa.")

            era_guardia_activo = miembro.rol == Usuario.Rol.GUARDIA and miembro.is_active
            sera_guardia_activo = rol_limpio == Usuario.Rol.GUARDIA and bool(is_active)
            if not era_guardia_activo and sera_guardia_activo:
                verificar_limites_plan(empresa, "guardias", cantidad_adicional=1)

            if rol_limpio == Usuario.Rol.GUARDIA:
                if pin_ronda is not None:
                    pin_final = pin_ronda.strip()
                else:
                    pin_final = miembro.pin_ronda
                if not pin_final and rut_limpio:
                    derivado = derivar_pin_desde_rut(rut_limpio)
                    if len(derivado) == 4:
                        pin_final = derivado
                if pin_final:
                    if not _REGEX_PIN_4.match(pin_final):
                        raise ValidationError(
                            "El PIN de ronda del guardia debe tener exactamente 4 dígitos numéricos."
                        )
                    if bool(is_active):
                        pin_final = _validar_pin_guardia_empresa(
                            empresa,
                            pin_ronda=pin_final,
                            excluir_usuario_id=miembro.id,
                        )
            else:
                pin_final = ""

            miembro.first_name = first_name.strip()[:150]
            miembro.last_name = last_name.strip()[:150]
            miembro.rol = rol_limpio
            miembro.rut_documento = rut_limpio
            miembro.pin_ronda = pin_final
            miembro.telefono = telefono.strip()[:30]
            miembro.email = email.strip()
            miembro.is_active = bool(is_active)
            if nueva_password:
                miembro.set_password(nueva_password)
            miembro.save()
            if instalaciones_asignar is not None:
                miembro.instalaciones_asignadas.set(instalaciones_asignar)

            registrar_auditoria(
                accion="PERSONAL_EDITADO",
                entidad="Usuario",
                entidad_id=str(miembro.id),
                empresa=empresa,
                usuario=actor,
                resultado=AuditoriaAccion.Resultado.EXITOSO,
                direccion_ip=direccion_ip,
                agente_usuario=agente_usuario,
                detalle={
                    "username": miembro.username,
                    "rol": miembro.rol,
                    "is_active": miembro.is_active,
                    "tiene_pin_ronda": bool(miembro.pin_ronda),
                    "cambio_password": bool(nueva_password),
                },
            )
    except IntegrityError as exc:
        if rol_limpio == Usuario.Rol.GUARDIA and pin_ronda:
            _validar_pin_guardia_empresa(
                empresa, pin_ronda=pin_ronda, excluir_usuario_id=usuario_id
            )
        raise ValidationError(
            "No fue posible actualizar el integrante por un conflicto de unicidad en la empresa."
        ) from exc
    return miembro


# =============================================================================
# Turnos
# =============================================================================
def listar_turnos_empresa(empresa: Empresa) -> QuerySet[Turno]:
    """Lista los turnos operativos pertenecientes exclusivamente a ``empresa``."""
    return (
        Turno.objects.por_empresa(empresa)
        .select_related("instalacion", "guardia")
        .order_by("-inicio_programado")
    )


def crear_turno_empresa(
    empresa: Empresa,
    *,
    instalacion_id: uuid.UUID,
    guardia_id: uuid.UUID,
    inicio_programado: datetime,
    fin_programado: datetime,
    intervalo_ronda_minutos: int = 60,
    tolerancia_atraso_minutos: int = 15,
    estado: str = Turno.Estado.PROGRAMADO,
    actor: Usuario,
    direccion_ip: str | None = None,
    agente_usuario: str = "",
) -> Turno:
    """Crea un turno validando contrato, pertenencia de instalación/guardia y rango horario."""
    validar_vigencia_contrato(empresa)

    if estado not in Turno.Estado.values:
        raise ValidationError(f"Estado de turno no válido: '{estado}'.")
    if fin_programado <= inicio_programado:
        raise ValidationError("La hora de término debe ser posterior a la hora de inicio.")
    if intervalo_ronda_minutos <= 0:
        raise ValidationError("El intervalo de ronda debe ser mayor a cero minutos.")
    if tolerancia_atraso_minutos < 0:
        raise ValidationError("La tolerancia de atraso no puede ser negativa.")

    instalacion = (
        Instalacion.objects.por_empresa(empresa).filter(id=instalacion_id, activa=True).first()
    )
    if instalacion is None:
        raise PermissionDenied("La instalación seleccionada no existe o no pertenece a tu empresa.")

    guardia = (
        Usuario.objects.por_empresa(empresa)
        .filter(id=guardia_id, rol=Usuario.Rol.GUARDIA, is_active=True)
        .first()
    )
    if guardia is None:
        raise PermissionDenied("El guardia seleccionado no está activo o no pertenece a tu empresa.")

    with transaction.atomic():
        turno = Turno.objects.create(
            empresa=empresa,
            instalacion=instalacion,
            guardia=guardia,
            inicio_programado=inicio_programado,
            fin_programado=fin_programado,
            intervalo_ronda_minutos=intervalo_ronda_minutos,
            tolerancia_atraso_minutos=tolerancia_atraso_minutos,
            estado=estado,
        )
        registrar_auditoria(
            accion="TURNO_CREADO",
            entidad="Turno",
            entidad_id=str(turno.id),
            empresa=empresa,
            usuario=actor,
            resultado=AuditoriaAccion.Resultado.EXITOSO,
            direccion_ip=direccion_ip,
            agente_usuario=agente_usuario,
            detalle={
                "instalacion_id": str(instalacion.id),
                "guardia_id": str(guardia.id),
                "estado": turno.estado,
            },
        )
    return turno


def editar_turno_empresa(
    empresa: Empresa,
    *,
    turno_id: uuid.UUID,
    instalacion_id: uuid.UUID,
    guardia_id: uuid.UUID,
    inicio_programado: datetime,
    fin_programado: datetime,
    intervalo_ronda_minutos: int = 60,
    tolerancia_atraso_minutos: int = 15,
    estado: str = Turno.Estado.PROGRAMADO,
    actor: Usuario,
    direccion_ip: str | None = None,
    agente_usuario: str = "",
) -> Turno:
    """Edita un turno operativo perteneciente exclusivamente a ``empresa`` con auditoría."""
    validar_vigencia_contrato(empresa)

    if estado not in Turno.Estado.values:
        raise ValidationError(f"Estado de turno no válido: '{estado}'.")
    if fin_programado <= inicio_programado:
        raise ValidationError("La hora de término debe ser posterior a la hora de inicio.")
    if intervalo_ronda_minutos <= 0:
        raise ValidationError("El intervalo de ronda debe ser mayor a cero minutos.")
    if tolerancia_atraso_minutos < 0:
        raise ValidationError("La tolerancia de atraso no puede ser negativa.")

    instalacion = Instalacion.objects.por_empresa(empresa).filter(id=instalacion_id).first()
    if instalacion is None:
        raise PermissionDenied("La instalación seleccionada no pertenece a tu empresa.")

    guardia = (
        Usuario.objects.por_empresa(empresa)
        .filter(id=guardia_id, rol=Usuario.Rol.GUARDIA)
        .first()
    )
    if guardia is None:
        raise PermissionDenied("El guardia seleccionado no pertenece a tu empresa.")

    with transaction.atomic():
        turno = (
            Turno.objects.por_empresa(empresa)
            .select_for_update()
            .filter(id=turno_id)
            .first()
        )
        if turno is None:
            raise PermissionDenied("El turno solicitado no pertenece a tu empresa.")

        turno.instalacion = instalacion
        turno.guardia = guardia
        turno.inicio_programado = inicio_programado
        turno.fin_programado = fin_programado
        turno.intervalo_ronda_minutos = intervalo_ronda_minutos
        turno.tolerancia_atraso_minutos = tolerancia_atraso_minutos
        turno.estado = estado
        turno.save(
            update_fields=[
                "instalacion",
                "guardia",
                "inicio_programado",
                "fin_programado",
                "intervalo_ronda_minutos",
                "tolerancia_atraso_minutos",
                "estado",
                "actualizado_en",
            ]
        )
        registrar_auditoria(
            accion="TURNO_EDITADO",
            entidad="Turno",
            entidad_id=str(turno.id),
            empresa=empresa,
            usuario=actor,
            resultado=AuditoriaAccion.Resultado.EXITOSO,
            direccion_ip=direccion_ip,
            agente_usuario=agente_usuario,
            detalle={
                "instalacion_id": str(instalacion.id),
                "guardia_id": str(guardia.id),
                "estado": turno.estado,
            },
        )
    return turno


# =============================================================================
# Dispositivos por Instalación (Modo Dispositivo Offline-First con PIN)
# =============================================================================
def normalizar_codigo_vinculacion(codigo: str) -> str:
    """Normaliza un código de vinculación quitando guiones/espacios y pasando a mayúsculas."""
    return re.sub(r"[^A-Z0-9]", "", (codigo or "").strip().upper())


def calcular_hash_secreto(valor: str) -> str:
    """Calcula digest SHA-256 hexadecimal en minúsculas para tokens o códigos de un solo uso."""
    return hashlib.sha256(valor.encode("utf-8")).hexdigest()


def generar_codigo_vinculacion_legible() -> str:
    """Genera un código de vinculación de 8 caracteres ``XXXX-XXXX`` sin caracteres ambiguos."""
    crudo = "".join(secrets.choice(ALFABETO_CODIGO_VINCULACION) for _ in range(8))
    return f"{crudo[:4]}-{crudo[4:]}"


def listar_dispositivos_empresa(
    empresa: Empresa,
    instalacion_id: str | uuid.UUID | None = None,
) -> QuerySet[DispositivoInstalacion]:
    """Lista los dispositivos de instalación pertenecientes exclusivamente a ``empresa``."""
    consulta = (
        DispositivoInstalacion.objects.por_empresa(empresa)
        .select_related("instalacion", "creado_por", "revocado_por")
        .order_by("-creado_en")
    )
    if instalacion_id:
        try:
            inst_uuid = uuid.UUID(str(instalacion_id))
        except ValueError:
            return consulta.none()
        consulta = consulta.filter(instalacion_id=inst_uuid)
    return consulta


def crear_dispositivo_instalacion_empresa(
    empresa: Empresa,
    *,
    instalacion_id: uuid.UUID,
    nombre_dispositivo: str = "",
    actor: Usuario,
    direccion_ip: str | None = None,
    agente_usuario: str = "",
) -> tuple[DispositivoInstalacion, str]:
    """Crea un dispositivo pendiente con código de vinculación de un solo uso (vigencia 24h)."""
    validar_vigencia_contrato(empresa)

    instalacion = (
        Instalacion.objects.por_empresa(empresa).filter(id=instalacion_id, activa=True).first()
    )
    if instalacion is None:
        raise PermissionDenied(
            "La instalación seleccionada no existe, está inactiva o no pertenece a tu empresa."
        )

    codigo_legible = generar_codigo_vinculacion_legible()
    codigo_norm = normalizar_codigo_vinculacion(codigo_legible)
    codigo_hash = calcular_hash_secreto(codigo_norm)
    ahora = timezone.now()
    expira_en = ahora + timedelta(hours=HORAS_EXPIRACION_CODIGO_VINCULACION)

    with transaction.atomic():
        dispositivo = DispositivoInstalacion.objects.create(
            empresa=empresa,
            instalacion=instalacion,
            nombre_dispositivo=(nombre_dispositivo or "").strip()[:120],
            codigo_vinculacion_hash=codigo_hash,
            codigo_vinculacion_expira_en=expira_en,
            activo=True,
            creado_por=actor,
        )
        registrar_auditoria(
            accion="DISPOSITIVO_CREADO",
            entidad="DispositivoInstalacion",
            entidad_id=str(dispositivo.id),
            empresa=empresa,
            usuario=actor,
            resultado=AuditoriaAccion.Resultado.EXITOSO,
            direccion_ip=direccion_ip,
            agente_usuario=agente_usuario,
            detalle={
                "instalacion_id": str(instalacion.id),
                "nombre_dispositivo": dispositivo.nombre_dispositivo,
                "expira_en": expira_en.isoformat(),
            },
        )
    return dispositivo, codigo_legible


def vincular_dispositivo_por_codigo(
    *,
    codigo_vinculacion: str,
    nombre_dispositivo: str = "",
    direccion_ip: str | None = None,
    agente_usuario: str = "",
) -> tuple[DispositivoInstalacion, str]:
    """Canjea atómicamente un código de vinculación de un solo uso por un ``token_dispositivo``."""
    codigo_norm = normalizar_codigo_vinculacion(codigo_vinculacion)
    if len(codigo_norm) != 8:
        raise ValidationError("El código de vinculación debe contener 8 caracteres alfanuméricos.")

    codigo_hash = calcular_hash_secreto(codigo_norm)
    ahora = timezone.now()

    with transaction.atomic():
        dispositivo = (
            DispositivoInstalacion.objects.select_for_update()
            .select_related("empresa", "instalacion")
            .filter(
                codigo_vinculacion_hash=codigo_hash,
                activo=True,
                revocado_en__isnull=True,
                vinculado_en__isnull=True,
            )
            .first()
        )
        if dispositivo is None:
            raise ValidationError("Código de vinculación inválido, expirado o ya utilizado.")

        if (
            dispositivo.codigo_vinculacion_expira_en is None
            or ahora > dispositivo.codigo_vinculacion_expira_en
        ):
            raise ValidationError(
                "El código de vinculación ha expirado. Solicita un nuevo código al supervisor."
            )

        if not dispositivo.empresa.activa or not dispositivo.instalacion.activa:
            raise PermissionDenied(
                "La empresa o instalación asociada al dispositivo no se encuentra activa."
            )

        validar_vigencia_contrato(dispositivo.empresa)

        token_dispositivo = secrets.token_urlsafe(32)
        dispositivo.token_hash = calcular_hash_secreto(token_dispositivo)
        dispositivo.token_prefijo = token_dispositivo[:8]
        dispositivo.codigo_vinculacion_hash = ""
        dispositivo.codigo_vinculacion_expira_en = None
        dispositivo.vinculado_en = ahora
        dispositivo.ultimo_uso_en = ahora
        nombre_limpio = (nombre_dispositivo or "").strip()[:120]
        if nombre_limpio:
            dispositivo.nombre_dispositivo = nombre_limpio
        dispositivo.save(
            update_fields=[
                "token_hash",
                "token_prefijo",
                "codigo_vinculacion_hash",
                "codigo_vinculacion_expira_en",
                "vinculado_en",
                "ultimo_uso_en",
                "nombre_dispositivo",
                "actualizado_en",
            ]
        )

        registrar_auditoria(
            accion="DISPOSITIVO_VINCULADO",
            entidad="DispositivoInstalacion",
            entidad_id=str(dispositivo.id),
            empresa=dispositivo.empresa,
            usuario=dispositivo.creado_por,
            resultado=AuditoriaAccion.Resultado.EXITOSO,
            direccion_ip=direccion_ip,
            agente_usuario=agente_usuario,
            detalle={
                "modo": "CODIGO_VINCULACION",
                "instalacion_id": str(dispositivo.instalacion_id),
                "nombre_dispositivo": dispositivo.nombre_dispositivo,
                "token_prefijo": dispositivo.token_prefijo,
            },
        )
    return dispositivo, token_dispositivo


def vincular_dispositivo_directo_empresa(
    empresa: Empresa,
    *,
    instalacion_id: uuid.UUID,
    nombre_dispositivo: str = "",
    actor: Usuario,
    direccion_ip: str | None = None,
    agente_usuario: str = "",
) -> tuple[DispositivoInstalacion, str]:
    """Crea y vincula directamente un dispositivo por un Supervisor/Admin autenticado."""
    if (
        not actor.is_authenticated
        or not actor.is_active
        or actor.empresa_id != empresa.id
        or actor.rol not in {Usuario.Rol.ADMINISTRADOR_EMPRESA, Usuario.Rol.SUPERVISOR}
    ):
        raise PermissionDenied(
            "Solo un Administrador de Empresa o Supervisor activo puede vincular dispositivos."
        )

    validar_vigencia_contrato(empresa)

    instalacion = (
        Instalacion.objects.por_empresa(empresa).filter(id=instalacion_id, activa=True).first()
    )
    if instalacion is None:
        raise PermissionDenied(
            "La instalación seleccionada no existe, está inactiva o no pertenece a tu empresa."
        )

    ahora = timezone.now()
    token_dispositivo = secrets.token_urlsafe(32)

    with transaction.atomic():
        dispositivo = DispositivoInstalacion.objects.create(
            empresa=empresa,
            instalacion=instalacion,
            nombre_dispositivo=(nombre_dispositivo or "").strip()[:120],
            token_hash=calcular_hash_secreto(token_dispositivo),
            token_prefijo=token_dispositivo[:8],
            codigo_vinculacion_hash="",
            codigo_vinculacion_expira_en=None,
            vinculado_en=ahora,
            ultimo_uso_en=ahora,
            activo=True,
            creado_por=actor,
        )
        registrar_auditoria(
            accion="DISPOSITIVO_VINCULADO",
            entidad="DispositivoInstalacion",
            entidad_id=str(dispositivo.id),
            empresa=empresa,
            usuario=actor,
            resultado=AuditoriaAccion.Resultado.EXITOSO,
            direccion_ip=direccion_ip,
            agente_usuario=agente_usuario,
            detalle={
                "modo": "DIRECTO_SUPERVISOR",
                "instalacion_id": str(instalacion.id),
                "nombre_dispositivo": dispositivo.nombre_dispositivo,
                "token_prefijo": dispositivo.token_prefijo,
            },
        )
    return dispositivo, token_dispositivo


def revocar_dispositivo_instalacion_empresa(
    empresa: Empresa,
    *,
    dispositivo_id: uuid.UUID,
    actor: Usuario,
    direccion_ip: str | None = None,
    agente_usuario: str = "",
) -> DispositivoInstalacion:
    """Revoca inmediatamente un dispositivo de ``empresa`` impidiendo cualquier acceso futuro."""
    ahora = timezone.now()
    with transaction.atomic():
        dispositivo = (
            DispositivoInstalacion.objects.por_empresa(empresa)
            .select_for_update()
            .select_related("instalacion")
            .filter(id=dispositivo_id)
            .first()
        )
        if dispositivo is None:
            raise PermissionDenied("El dispositivo solicitado no pertenece a tu empresa.")

        dispositivo.activo = False
        dispositivo.revocado_en = ahora
        dispositivo.revocado_por = actor
        dispositivo.codigo_vinculacion_hash = ""
        dispositivo.codigo_vinculacion_expira_en = None
        dispositivo.save(
            update_fields=[
                "activo",
                "revocado_en",
                "revocado_por",
                "codigo_vinculacion_hash",
                "codigo_vinculacion_expira_en",
                "actualizado_en",
            ]
        )
        registrar_auditoria(
            accion="DISPOSITIVO_REVOCADO",
            entidad="DispositivoInstalacion",
            entidad_id=str(dispositivo.id),
            empresa=empresa,
            usuario=actor,
            resultado=AuditoriaAccion.Resultado.EXITOSO,
            direccion_ip=direccion_ip,
            agente_usuario=agente_usuario,
            detalle={
                "instalacion_id": str(dispositivo.instalacion_id),
                "nombre_dispositivo": dispositivo.nombre_dispositivo,
                "token_prefijo": dispositivo.token_prefijo,
            },
        )
    return dispositivo

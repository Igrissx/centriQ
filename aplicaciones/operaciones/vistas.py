"""Vistas delgadas del módulo de operaciones (etiquetas QR y gestión operativa de empresa)."""
from __future__ import annotations

import ipaddress
import json
import uuid
from datetime import datetime, time
from decimal import Decimal, InvalidOperation

from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied, ValidationError
from django.http import (
    HttpRequest,
    HttpResponse,
    HttpResponseBadRequest,
    HttpResponseForbidden,
)
from django.shortcuts import render
from django.utils import timezone
from django.views.decorators.debug import sensitive_post_parameters
from django.views.decorators.http import require_GET, require_POST

from aplicaciones.contratos.servicios import requiere_contrato_activo
from aplicaciones.cuentas.models import Empresa, Usuario
from aplicaciones.operaciones.models import Turno
from aplicaciones.operaciones.servicios import (
    crear_dispositivo_instalacion_empresa,
    crear_instalacion_empresa,
    crear_personal_empresa,
    crear_punto_control_empresa,
    crear_puntos_control_lote_empresa,
    crear_turno_empresa,
    editar_instalacion_empresa,
    editar_personal_empresa,
    editar_punto_control_empresa,
    editar_turno_empresa,
    generar_qr_data_uri,
    generar_token_qr,
    listar_dispositivos_empresa,
    listar_guardias_activos_empresa,
    listar_instalaciones_empresa,
    listar_personal_empresa,
    listar_puntos_empresa,
    listar_turnos_empresa,
    obtener_instalaciones_activas,
    obtener_puntos_para_etiquetas_qr,
    obtener_resumen_gestion_empresa,
    revocar_dispositivo_instalacion_empresa,
)

ROLES_PANEL_OPERACIONES = {
    Usuario.Rol.ADMINISTRADOR_EMPRESA,
    Usuario.Rol.SUPERVISOR,
}


def _extraer_ip_cliente(request: HttpRequest) -> str | None:
    candidatos: list[str] = []
    reenviada = request.META.get("HTTP_X_FORWARDED_FOR")
    if reenviada:
        candidatos.append(reenviada.split(",")[0].strip())
    remota = request.META.get("REMOTE_ADDR")
    if remota:
        candidatos.append(remota.strip())
    for ip_str in candidatos:
        try:
            return str(ipaddress.ip_address(ip_str))
        except ValueError:
            continue
    return None


def _exigir_empresa_operaciones(request: HttpRequest) -> Empresa:
    """Valida aislamiento estricto por empresa activa y rol ADMIN_EMPRESA/SUPERVISOR."""
    usuario = request.user
    empresa = getattr(usuario, "empresa", None)
    if (
        not usuario.is_authenticated
        or not usuario.is_active
        or not getattr(usuario, "empresa_id", None)
        or empresa is None
        or not empresa.activa
        or getattr(usuario, "rol", None) not in ROLES_PANEL_OPERACIONES
    ):
        raise PermissionDenied(
            "Acceso denegado: requiere empresa activa y rol de Administrador de Empresa o Supervisor."
        )
    return empresa


def _adjuntar_toast_htmx(
    respuesta: HttpResponse,
    titulo: str,
    icono: str = "success",
) -> HttpResponse:
    respuesta["HX-Trigger"] = json.dumps(
        {"centriq:toast": {"icono": icono, "titulo": titulo}}
    )
    return respuesta


def _respuesta_error_htmx(mensaje: str, *, prohibido: bool = False) -> HttpResponse:
    respuesta: HttpResponse = (
        HttpResponseForbidden(mensaje) if prohibido else HttpResponseBadRequest(mensaje)
    )
    return _adjuntar_toast_htmx(respuesta, titulo=mensaje, icono="error")


def _parsear_decimal_opcional(valor: str) -> Decimal | None:
    limpio = (valor or "").strip()
    if not limpio:
        return None
    try:
        return Decimal(limpio)
    except (InvalidOperation, ValueError) as exc:
        raise ValueError("Coordenada numérica inválida.") from exc


def _parsear_booleano_post(valor: str | None) -> bool:
    return (valor or "").strip().lower() in {"on", "true", "1", "si", "sí", "yes"}


def _parsear_fecha_hora_local(valor: str) -> datetime:
    dt = datetime.fromisoformat((valor or "").strip())
    if timezone.is_naive(dt):
        return timezone.make_aware(dt, timezone.get_current_timezone())
    return dt


def _parsear_hora_opcional(valor: str) -> time | None:
    limpio = (valor or "").strip()
    if not limpio:
        return None
    return time.fromisoformat(limpio)


def _parsear_lista_uuids(valores: list[str]) -> list[uuid.UUID]:
    resultado: list[uuid.UUID] = []
    for valor in valores:
        limpio = (valor or "").strip()
        if not limpio:
            continue
        resultado.append(uuid.UUID(limpio))
    return resultado


@login_required
@require_GET
def impresion_etiquetas_qr_vista(request: HttpRequest) -> HttpResponse:
    """``GET /panel/etiquetas-qr/`` — Etiquetas QR firmadas HMAC-SHA256 aisladas por empresa."""
    empresa = _exigir_empresa_operaciones(request)
    instalacion_id = request.GET.get("instalacion", "").strip()

    puntos = list(
        obtener_puntos_para_etiquetas_qr(empresa, instalacion_id=instalacion_id or None)
    )
    for punto in puntos:
        token = generar_token_qr(punto)
        punto.token_qr = token  # type: ignore[attr-defined]
        punto.qr_data_uri = generar_qr_data_uri(token)  # type: ignore[attr-defined]
    instalaciones = list(obtener_instalaciones_activas(empresa))

    return render(
        request,
        "panel/impresion_etiquetas_qr.html",
        {
            "empresa": empresa,
            "puntos": puntos,
            "instalaciones": instalaciones,
            "filtro_instalacion": instalacion_id,
        },
    )


@login_required
@require_GET
def gestion_empresa_vista(request: HttpRequest) -> HttpResponse:
    """``GET /panel/gestion/`` — Centro de gestión operativa aislado por empresa."""
    empresa = _exigir_empresa_operaciones(request)
    return render(
        request,
        "panel/gestion_empresa.html",
        {
            "empresa": empresa,
            "resumen": obtener_resumen_gestion_empresa(empresa),
            "instalaciones": listar_instalaciones_empresa(empresa),
            "puntos": listar_puntos_empresa(empresa),
            "personal": listar_personal_empresa(empresa),
            "guardias": listar_guardias_activos_empresa(empresa),
            "turnos": listar_turnos_empresa(empresa),
            "dispositivos": listar_dispositivos_empresa(empresa),
        },
    )


# =============================================================================
# Instalaciones (HTMX POST)
# =============================================================================
@login_required
@require_POST
@requiere_contrato_activo
def crear_instalacion_vista(request: HttpRequest) -> HttpResponse:
    """``POST /panel/gestion/instalaciones/crear/``"""
    empresa = _exigir_empresa_operaciones(request)
    try:
        lat = _parsear_decimal_opcional(request.POST.get("latitud_referencia", ""))
        lon = _parsear_decimal_opcional(request.POST.get("longitud_referencia", ""))
        radio = int(request.POST.get("radio_geocerca_metros", "150").strip() or "150")
        tolerancia = int(request.POST.get("tolerancia_atraso_minutos", "15").strip() or "15")
        frecuencia = int(request.POST.get("frecuencia_ronda_minutos", "60").strip() or "60")
        sin_desde = _parsear_hora_opcional(request.POST.get("sin_rondas_desde", ""))
        sin_hasta = _parsear_hora_opcional(request.POST.get("sin_rondas_hasta", ""))
        cantidad_qr = int(request.POST.get("cantidad_qr_inicial", "0").strip() or "0")
    except ValueError:
        return _respuesta_error_htmx(
            "Verifica coordenadas, radio de geocerca, frecuencia, horarios y cantidad de QR."
        )

    try:
        crear_instalacion_empresa(
            empresa,
            codigo=request.POST.get("codigo", ""),
            nombre=request.POST.get("nombre", ""),
            direccion=request.POST.get("direccion", ""),
            latitud_referencia=lat,
            longitud_referencia=lon,
            radio_geocerca_metros=radio,
            tolerancia_atraso_minutos=tolerancia,
            frecuencia_ronda_minutos=frecuencia,
            sin_rondas_desde=sin_desde,
            sin_rondas_hasta=sin_hasta,
            cantidad_qr_inicial=cantidad_qr,
            actor=request.user,  # type: ignore[arg-type]
            direccion_ip=_extraer_ip_cliente(request),
            agente_usuario=request.META.get("HTTP_USER_AGENT", ""),
        )
    except ValidationError as exc:
        return _respuesta_error_htmx(exc.messages[0])
    except PermissionDenied as exc:
        return _respuesta_error_htmx(str(exc), prohibido=True)

    respuesta = render(
        request,
        "panel/parciales/tabla_instalaciones.html",
        {
            "instalaciones": listar_instalaciones_empresa(empresa),
            "puntos": listar_puntos_empresa(empresa),
            "resumen": obtener_resumen_gestion_empresa(empresa),
        },
    )
    titulo = (
        f"Instalación creada con {cantidad_qr} puntos QR"
        if cantidad_qr > 0
        else "Instalación creada"
    )
    return _adjuntar_toast_htmx(respuesta, titulo=titulo)


@login_required
@require_POST
@requiere_contrato_activo
def editar_instalacion_vista(
    request: HttpRequest,
    instalacion_id: uuid.UUID,
) -> HttpResponse:
    """``POST /panel/gestion/instalaciones/<uuid:instalacion_id>/editar/``"""
    empresa = _exigir_empresa_operaciones(request)
    try:
        lat = _parsear_decimal_opcional(request.POST.get("latitud_referencia", ""))
        lon = _parsear_decimal_opcional(request.POST.get("longitud_referencia", ""))
        radio = int(request.POST.get("radio_geocerca_metros", "150").strip() or "150")
        tolerancia = int(request.POST.get("tolerancia_atraso_minutos", "15").strip() or "15")
        frecuencia = int(request.POST.get("frecuencia_ronda_minutos", "60").strip() or "60")
        sin_desde = _parsear_hora_opcional(request.POST.get("sin_rondas_desde", ""))
        sin_hasta = _parsear_hora_opcional(request.POST.get("sin_rondas_hasta", ""))
    except ValueError:
        return _respuesta_error_htmx(
            "Verifica coordenadas, radio de geocerca, frecuencia y horarios."
        )

    try:
        editar_instalacion_empresa(
            empresa,
            instalacion_id=instalacion_id,
            codigo=request.POST.get("codigo", ""),
            nombre=request.POST.get("nombre", ""),
            direccion=request.POST.get("direccion", ""),
            latitud_referencia=lat,
            longitud_referencia=lon,
            radio_geocerca_metros=radio,
            tolerancia_atraso_minutos=tolerancia,
            frecuencia_ronda_minutos=frecuencia,
            sin_rondas_desde=sin_desde,
            sin_rondas_hasta=sin_hasta,
            activa=_parsear_booleano_post(request.POST.get("activa")),
            actor=request.user,  # type: ignore[arg-type]
            direccion_ip=_extraer_ip_cliente(request),
            agente_usuario=request.META.get("HTTP_USER_AGENT", ""),
        )
    except ValidationError as exc:
        return _respuesta_error_htmx(exc.messages[0])
    except PermissionDenied as exc:
        return _respuesta_error_htmx(str(exc), prohibido=True)

    respuesta = render(
        request,
        "panel/parciales/tabla_instalaciones.html",
        {
            "instalaciones": listar_instalaciones_empresa(empresa),
            "resumen": obtener_resumen_gestion_empresa(empresa),
        },
    )
    return _adjuntar_toast_htmx(respuesta, titulo="Instalación actualizada")


# =============================================================================
# Puntos de Control QR (HTMX POST)
# =============================================================================
@login_required
@require_POST
@requiere_contrato_activo
def crear_punto_control_vista(request: HttpRequest) -> HttpResponse:
    """``POST /panel/gestion/puntos/crear/`` — Soporta alta individual o en lote."""
    empresa = _exigir_empresa_operaciones(request)
    try:
        instalacion_uuid = uuid.UUID(request.POST.get("instalacion_id", "").strip())
    except ValueError:
        return _respuesta_error_htmx("Debes seleccionar una instalación válida.")

    lote_crudo = request.POST.get("puntos_lote_json", "").strip()
    cantidad_creada = 1

    if lote_crudo:
        try:
            items_crudos = json.loads(lote_crudo)
            if not isinstance(items_crudos, list):
                raise ValueError("Formato de lote inválido.")
            puntos_preparados = []
            for idx, item in enumerate(items_crudos, start=1):
                if not isinstance(item, dict):
                    raise ValueError("Elemento de lote inválido.")
                puntos_preparados.append(
                    {
                        "codigo_interno": str(item.get("codigo_interno", "")),
                        "nombre": str(item.get("nombre", "")),
                        "ubicacion_detalle": str(item.get("ubicacion_detalle", "")),
                        "orden_secuencial": int(str(item.get("orden_secuencial", idx)).strip() or idx),
                        "latitud": _parsear_decimal_opcional(str(item.get("latitud", "") or "")),
                        "longitud": _parsear_decimal_opcional(str(item.get("longitud", "") or "")),
                        "requiere_foto": bool(item.get("requiere_foto", False)),
                    }
                )
        except (ValueError, TypeError, json.JSONDecodeError):
            return _respuesta_error_htmx("Verifica el orden secuencial y las coordenadas de cada punto.")

        try:
            creados = crear_puntos_control_lote_empresa(
                empresa,
                instalacion_id=instalacion_uuid,
                puntos_datos=puntos_preparados,
                actor=request.user,  # type: ignore[arg-type]
                direccion_ip=_extraer_ip_cliente(request),
                agente_usuario=request.META.get("HTTP_USER_AGENT", ""),
            )
            cantidad_creada = len(creados)
        except ValidationError as exc:
            return _respuesta_error_htmx(exc.messages[0])
        except PermissionDenied as exc:
            return _respuesta_error_htmx(str(exc), prohibido=True)
    else:
        try:
            orden = int(request.POST.get("orden_secuencial", "1").strip() or "1")
            lat = _parsear_decimal_opcional(request.POST.get("latitud", ""))
            lon = _parsear_decimal_opcional(request.POST.get("longitud", ""))
        except ValueError:
            return _respuesta_error_htmx("Verifica instalación, orden secuencial y coordenadas.")

        try:
            crear_punto_control_empresa(
                empresa,
                instalacion_id=instalacion_uuid,
                codigo_interno=request.POST.get("codigo_interno", ""),
                nombre=request.POST.get("nombre", ""),
                ubicacion_detalle=request.POST.get("ubicacion_detalle", ""),
                orden_secuencial=orden,
                latitud=lat,
                longitud=lon,
                requiere_foto=_parsear_booleano_post(request.POST.get("requiere_foto")),
                actor=request.user,  # type: ignore[arg-type]
                direccion_ip=_extraer_ip_cliente(request),
                agente_usuario=request.META.get("HTTP_USER_AGENT", ""),
            )
        except ValidationError as exc:
            return _respuesta_error_htmx(exc.messages[0])
        except PermissionDenied as exc:
            return _respuesta_error_htmx(str(exc), prohibido=True)

    respuesta = render(
        request,
        "panel/parciales/tabla_puntos.html",
        {
            "puntos": listar_puntos_empresa(empresa),
            "resumen": obtener_resumen_gestion_empresa(empresa),
        },
    )
    titulo_toast = (
        f"{cantidad_creada} puntos QR creados y firmados"
        if cantidad_creada > 1
        else "Punto QR creado y firmado"
    )
    return _adjuntar_toast_htmx(respuesta, titulo=titulo_toast)


@login_required
@require_POST
@requiere_contrato_activo
def editar_punto_control_vista(
    request: HttpRequest,
    punto_id: uuid.UUID,
) -> HttpResponse:
    """``POST /panel/gestion/puntos/<uuid:punto_id>/editar/``"""
    empresa = _exigir_empresa_operaciones(request)
    try:
        instalacion_uuid = uuid.UUID(request.POST.get("instalacion_id", "").strip())
        orden = int(request.POST.get("orden_secuencial", "1").strip() or "1")
        lat = _parsear_decimal_opcional(request.POST.get("latitud", ""))
        lon = _parsear_decimal_opcional(request.POST.get("longitud", ""))
    except ValueError:
        return _respuesta_error_htmx("Verifica instalación, orden secuencial y coordenadas.")

    try:
        editar_punto_control_empresa(
            empresa,
            punto_id=punto_id,
            instalacion_id=instalacion_uuid,
            codigo_interno=request.POST.get("codigo_interno", ""),
            nombre=request.POST.get("nombre", ""),
            ubicacion_detalle=request.POST.get("ubicacion_detalle", ""),
            orden_secuencial=orden,
            latitud=lat,
            longitud=lon,
            requiere_foto=_parsear_booleano_post(request.POST.get("requiere_foto")),
            activo=_parsear_booleano_post(request.POST.get("activo")),
            actor=request.user,  # type: ignore[arg-type]
            direccion_ip=_extraer_ip_cliente(request),
            agente_usuario=request.META.get("HTTP_USER_AGENT", ""),
        )
    except ValidationError as exc:
        return _respuesta_error_htmx(exc.messages[0])
    except PermissionDenied as exc:
        return _respuesta_error_htmx(str(exc), prohibido=True)

    respuesta = render(
        request,
        "panel/parciales/tabla_puntos.html",
        {
            "puntos": listar_puntos_empresa(empresa),
            "resumen": obtener_resumen_gestion_empresa(empresa),
        },
    )
    return _adjuntar_toast_htmx(respuesta, titulo="Punto QR actualizado")


# =============================================================================
# Personal — Guardias y Supervisores (HTMX POST)
# =============================================================================
@sensitive_post_parameters("password", "nueva_password", "pin_ronda")
@login_required
@require_POST
@requiere_contrato_activo
def crear_personal_vista(request: HttpRequest) -> HttpResponse:
    """``POST /panel/gestion/personal/crear/``"""
    empresa = _exigir_empresa_operaciones(request)
    try:
        instalaciones_ids = _parsear_lista_uuids(request.POST.getlist("instalaciones_ids"))
    except ValueError:
        return _respuesta_error_htmx("Identificadores de instalaciones inválidos.")

    try:
        crear_personal_empresa(
            empresa,
            username=request.POST.get("username", ""),
            password=request.POST.get("password", ""),
            rol=request.POST.get("rol", Usuario.Rol.GUARDIA),
            first_name=request.POST.get("first_name", ""),
            last_name=request.POST.get("last_name", ""),
            rut_documento=request.POST.get("rut_documento", ""),
            pin_ronda=request.POST.get("pin_ronda", ""),
            telefono=request.POST.get("telefono", ""),
            email=request.POST.get("email", ""),
            instalaciones_ids=instalaciones_ids,
            actor=request.user,  # type: ignore[arg-type]
            direccion_ip=_extraer_ip_cliente(request),
            agente_usuario=request.META.get("HTTP_USER_AGENT", ""),
        )
    except ValidationError as exc:
        return _respuesta_error_htmx(exc.messages[0])
    except PermissionDenied as exc:
        return _respuesta_error_htmx(str(exc), prohibido=True)

    respuesta = render(
        request,
        "panel/parciales/tabla_personal.html",
        {
            "personal": listar_personal_empresa(empresa),
            "guardias": listar_guardias_activos_empresa(empresa),
            "resumen": obtener_resumen_gestion_empresa(empresa),
        },
    )
    return _adjuntar_toast_htmx(respuesta, titulo="Integrante del equipo creado")


@sensitive_post_parameters("password", "nueva_password", "pin_ronda")
@login_required
@require_POST
@requiere_contrato_activo
def editar_personal_vista(
    request: HttpRequest,
    usuario_id: uuid.UUID,
) -> HttpResponse:
    """``POST /panel/gestion/personal/<uuid:usuario_id>/editar/``"""
    empresa = _exigir_empresa_operaciones(request)
    try:
        instalaciones_ids = _parsear_lista_uuids(request.POST.getlist("instalaciones_ids"))
    except ValueError:
        return _respuesta_error_htmx("Identificadores de instalaciones inválidos.")

    try:
        editar_personal_empresa(
            empresa,
            usuario_id=usuario_id,
            first_name=request.POST.get("first_name", ""),
            last_name=request.POST.get("last_name", ""),
            rol=request.POST.get("rol", Usuario.Rol.GUARDIA),
            rut_documento=request.POST.get("rut_documento", ""),
            pin_ronda=(
                request.POST.get("pin_ronda", "")
                if "pin_ronda" in request.POST
                else None
            ),
            telefono=request.POST.get("telefono", ""),
            email=request.POST.get("email", ""),
            is_active=_parsear_booleano_post(request.POST.get("is_active")),
            nueva_password=request.POST.get("nueva_password", ""),
            instalaciones_ids=instalaciones_ids,
            actor=request.user,  # type: ignore[arg-type]
            direccion_ip=_extraer_ip_cliente(request),
            agente_usuario=request.META.get("HTTP_USER_AGENT", ""),
        )
    except ValidationError as exc:
        return _respuesta_error_htmx(exc.messages[0])
    except PermissionDenied as exc:
        return _respuesta_error_htmx(str(exc), prohibido=True)

    respuesta = render(
        request,
        "panel/parciales/tabla_personal.html",
        {
            "personal": listar_personal_empresa(empresa),
            "guardias": listar_guardias_activos_empresa(empresa),
            "resumen": obtener_resumen_gestion_empresa(empresa),
        },
    )
    return _adjuntar_toast_htmx(respuesta, titulo="Integrante actualizado")


# =============================================================================
# Turnos (HTMX POST)
# =============================================================================
@login_required
@require_POST
@requiere_contrato_activo
def crear_turno_vista(request: HttpRequest) -> HttpResponse:
    """``POST /panel/gestion/turnos/crear/``"""
    empresa = _exigir_empresa_operaciones(request)
    try:
        instalacion_uuid = uuid.UUID(request.POST.get("instalacion_id", "").strip())
        guardia_uuid = uuid.UUID(request.POST.get("guardia_id", "").strip())
        inicio = _parsear_fecha_hora_local(request.POST.get("inicio_programado", ""))
        fin = _parsear_fecha_hora_local(request.POST.get("fin_programado", ""))
        intervalo = int(request.POST.get("intervalo_ronda_minutos", "60").strip() or "60")
        tolerancia = int(request.POST.get("tolerancia_atraso_minutos", "15").strip() or "15")
    except ValueError:
        return _respuesta_error_htmx("Verifica instalación, guardia, fechas e intervalos.")

    estado = request.POST.get("estado", Turno.Estado.PROGRAMADO).strip() or Turno.Estado.PROGRAMADO
    try:
        crear_turno_empresa(
            empresa,
            instalacion_id=instalacion_uuid,
            guardia_id=guardia_uuid,
            inicio_programado=inicio,
            fin_programado=fin,
            intervalo_ronda_minutos=intervalo,
            tolerancia_atraso_minutos=tolerancia,
            estado=estado,
            actor=request.user,  # type: ignore[arg-type]
            direccion_ip=_extraer_ip_cliente(request),
            agente_usuario=request.META.get("HTTP_USER_AGENT", ""),
        )
    except ValidationError as exc:
        return _respuesta_error_htmx(exc.messages[0])
    except PermissionDenied as exc:
        return _respuesta_error_htmx(str(exc), prohibido=True)

    respuesta = render(
        request,
        "panel/parciales/tabla_turnos.html",
        {
            "turnos": listar_turnos_empresa(empresa),
            "resumen": obtener_resumen_gestion_empresa(empresa),
        },
    )
    return _adjuntar_toast_htmx(respuesta, titulo="Turno programado")


@login_required
@require_POST
@requiere_contrato_activo
def editar_turno_vista(
    request: HttpRequest,
    turno_id: uuid.UUID,
) -> HttpResponse:
    """``POST /panel/gestion/turnos/<uuid:turno_id>/editar/``"""
    empresa = _exigir_empresa_operaciones(request)
    try:
        instalacion_uuid = uuid.UUID(request.POST.get("instalacion_id", "").strip())
        guardia_uuid = uuid.UUID(request.POST.get("guardia_id", "").strip())
        inicio = _parsear_fecha_hora_local(request.POST.get("inicio_programado", ""))
        fin = _parsear_fecha_hora_local(request.POST.get("fin_programado", ""))
        intervalo = int(request.POST.get("intervalo_ronda_minutos", "60").strip() or "60")
        tolerancia = int(request.POST.get("tolerancia_atraso_minutos", "15").strip() or "15")
    except ValueError:
        return _respuesta_error_htmx("Verifica instalación, guardia, fechas e intervalos.")

    estado = request.POST.get("estado", Turno.Estado.PROGRAMADO).strip() or Turno.Estado.PROGRAMADO
    try:
        editar_turno_empresa(
            empresa,
            turno_id=turno_id,
            instalacion_id=instalacion_uuid,
            guardia_id=guardia_uuid,
            inicio_programado=inicio,
            fin_programado=fin,
            intervalo_ronda_minutos=intervalo,
            tolerancia_atraso_minutos=tolerancia,
            estado=estado,
            actor=request.user,  # type: ignore[arg-type]
            direccion_ip=_extraer_ip_cliente(request),
            agente_usuario=request.META.get("HTTP_USER_AGENT", ""),
        )
    except ValidationError as exc:
        return _respuesta_error_htmx(exc.messages[0])
    except PermissionDenied as exc:
        return _respuesta_error_htmx(str(exc), prohibido=True)

    respuesta = render(
        request,
        "panel/parciales/tabla_turnos.html",
        {
            "turnos": listar_turnos_empresa(empresa),
            "resumen": obtener_resumen_gestion_empresa(empresa),
        },
    )
    return _adjuntar_toast_htmx(respuesta, titulo="Turno actualizado")


# =============================================================================
# Dispositivos por Instalación (HTMX GET / POST)
# =============================================================================
@login_required
@require_GET
def listar_dispositivos_vista(request: HttpRequest) -> HttpResponse:
    """``GET /panel/gestion/dispositivos/`` — Lista dispositivos filtrables por instalación."""
    empresa = _exigir_empresa_operaciones(request)
    filtro_instalacion = request.GET.get("instalacion", "").strip()
    return render(
        request,
        "panel/parciales/tabla_dispositivos.html",
        {
            "dispositivos": listar_dispositivos_empresa(
                empresa, instalacion_id=filtro_instalacion or None
            ),
            "instalaciones": listar_instalaciones_empresa(empresa),
            "filtro_instalacion": filtro_instalacion,
        },
    )


@login_required
@require_POST
@requiere_contrato_activo
def crear_dispositivo_vista(request: HttpRequest) -> HttpResponse:
    """``POST /panel/gestion/dispositivos/crear/`` — Genera código/enlace de vinculación (24h)."""
    empresa = _exigir_empresa_operaciones(request)
    try:
        instalacion_uuid = uuid.UUID(request.POST.get("instalacion_id", "").strip())
    except ValueError:
        return _respuesta_error_htmx("Debes seleccionar una instalación válida.")

    try:
        dispositivo, codigo_legible = crear_dispositivo_instalacion_empresa(
            empresa,
            instalacion_id=instalacion_uuid,
            nombre_dispositivo=request.POST.get("nombre_dispositivo", ""),
            actor=request.user,  # type: ignore[arg-type]
            direccion_ip=_extraer_ip_cliente(request),
            agente_usuario=request.META.get("HTTP_USER_AGENT", ""),
        )
    except ValidationError as exc:
        return _respuesta_error_htmx(exc.messages[0])
    except PermissionDenied as exc:
        return _respuesta_error_htmx(str(exc), prohibido=True)

    enlace_vinculacion = request.build_absolute_uri(f"/pwa/?vincular={codigo_legible}")
    datos_vinculacion = {
        "dispositivo_id": str(dispositivo.id),
        "codigo_vinculacion": codigo_legible,
        "enlace_vinculacion": enlace_vinculacion,
        "expira_en": (
            dispositivo.codigo_vinculacion_expira_en.isoformat()
            if dispositivo.codigo_vinculacion_expira_en
            else ""
        ),
        "expira_en_dt": dispositivo.codigo_vinculacion_expira_en,
        "instalacion_nombre": dispositivo.instalacion.nombre,
        "nombre_dispositivo": dispositivo.nombre_dispositivo,
    }
    respuesta = render(
        request,
        "panel/parciales/tabla_dispositivos.html",
        {
            "dispositivos": listar_dispositivos_empresa(empresa),
            "instalaciones": listar_instalaciones_empresa(empresa),
            "vinculacion_generada": datos_vinculacion,
        },
    )
    respuesta["HX-Trigger"] = json.dumps(
        {
            "centriq:dispositivo_vinculacion": {
                "dispositivo_id": datos_vinculacion["dispositivo_id"],
                "codigo_vinculacion": datos_vinculacion["codigo_vinculacion"],
                "enlace_vinculacion": datos_vinculacion["enlace_vinculacion"],
                "expira_en": datos_vinculacion["expira_en"],
                "instalacion_nombre": datos_vinculacion["instalacion_nombre"],
                "nombre_dispositivo": datos_vinculacion["nombre_dispositivo"],
            },
        },
        ensure_ascii=True,
    )
    return respuesta


@login_required
@require_POST
def revocar_dispositivo_vista(
    request: HttpRequest,
    dispositivo_id: uuid.UUID,
) -> HttpResponse:
    """``POST /panel/gestion/dispositivos/<uuid:dispositivo_id>/revocar/``"""
    empresa = _exigir_empresa_operaciones(request)
    try:
        revocar_dispositivo_instalacion_empresa(
            empresa,
            dispositivo_id=dispositivo_id,
            actor=request.user,  # type: ignore[arg-type]
            direccion_ip=_extraer_ip_cliente(request),
            agente_usuario=request.META.get("HTTP_USER_AGENT", ""),
        )
    except ValidationError as exc:
        return _respuesta_error_htmx(exc.messages[0])
    except PermissionDenied as exc:
        return _respuesta_error_htmx(str(exc), prohibido=True)

    respuesta = render(
        request,
        "panel/parciales/tabla_dispositivos.html",
        {
            "dispositivos": listar_dispositivos_empresa(empresa),
            "instalaciones": listar_instalaciones_empresa(empresa),
        },
    )
    return _adjuntar_toast_htmx(respuesta, titulo="Dispositivo revocado")

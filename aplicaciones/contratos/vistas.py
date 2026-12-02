"""Vistas delgadas del Panel SuperAdmin para gestión de contratos, empresas y planes (HTMX)."""
from __future__ import annotations

import ipaddress
import json
import uuid
from collections.abc import Callable
from datetime import date
from decimal import Decimal, InvalidOperation
from functools import wraps
from typing import ParamSpec, TypeVar

from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied, ValidationError
from django.http import HttpRequest, HttpResponse, HttpResponseBadRequest
from django.shortcuts import get_object_or_404, render
from django.views.decorators.debug import sensitive_post_parameters
from django.views.decorators.http import require_GET, require_POST

from aplicaciones.contratos.models import ContratoEmpresa, PlanSuscripcion
from aplicaciones.contratos.servicios import (
    cambiar_estado_contrato,
    cambiar_estado_empresa_superadmin,
    crear_contrato_superadmin,
    crear_empresa_superadmin,
    crear_plan_superadmin,
    editar_contrato_superadmin,
    editar_empresa_superadmin,
    editar_plan_superadmin,
    listar_contratos_superadmin,
    listar_empresas_superadmin,
    listar_planes_superadmin,
    obtener_resumen_superadmin,
)
from aplicaciones.cuentas.models import Empresa

P = ParamSpec("P")
R = TypeVar("R", bound=HttpResponse)


def _adjuntar_toast_htmx(
    respuesta: HttpResponse,
    titulo: str,
    icono: str = "success",
) -> HttpResponse:
    respuesta["HX-Trigger"] = json.dumps(
        {"centriq:toast": {"icono": icono, "titulo": titulo}}
    )
    return respuesta


def _respuesta_error_htmx(mensaje: str) -> HttpResponse:
    respuesta = HttpResponseBadRequest(mensaje)
    return _adjuntar_toast_htmx(respuesta, titulo=mensaje, icono="error")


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


def _solo_superadmin(vista: Callable[P, R]) -> Callable[P, R]:
    """Restringe el acceso exclusivamente al rol ``SuperAdministrador``."""

    @login_required
    @wraps(vista)
    def envoltorio(request: HttpRequest, *args: P.args, **kwargs: P.kwargs) -> R:
        if not request.user.is_active or not getattr(request.user, "es_super_administrador", False):
            raise PermissionDenied(
                "Acceso denegado: este panel es exclusivo para SuperAdministrador."
            )
        return vista(request, *args, **kwargs)  # type: ignore[arg-type]

    return envoltorio  # type: ignore[return-value]


@_solo_superadmin
@require_GET
def panel_superadmin_vista(request: HttpRequest) -> HttpResponse:
    """``GET /superadmin/`` — Tablero principal SaaS de empresas y contratos."""
    filtro_q = request.GET.get("q", "").strip()
    filtro_estado = request.GET.get("estado", "").strip()

    contratos = listar_contratos_superadmin(estado=filtro_estado, busqueda=filtro_q)
    resumen = obtener_resumen_superadmin()
    kpis = {
        **resumen,
        "contratos_suspendidos": (
            resumen["contratos_suspendidos"] + resumen["contratos_vencidos"]
        ),
    }
    alertas_vencimiento = list(
        ContratoEmpresa.objects.select_related("empresa", "plan")
        .filter(
            estado__in=[
                ContratoEmpresa.Estado.POR_VENCER,
                ContratoEmpresa.Estado.VENCIDO,
            ]
        )
        .order_by("fecha_vencimiento")[:10]
    )

    return render(
        request,
        "superadmin/panel_superadmin.html",
        {
            "kpis": kpis,
            "alertas_vencimiento": alertas_vencimiento,
            "contratos": contratos,
            "empresas": listar_empresas_superadmin(),
            "planes": listar_planes_superadmin(),
            "filtro_q": filtro_q,
            "filtro_estado": filtro_estado,
        },
    )


@_solo_superadmin
@require_GET
def tabla_contratos_vista(request: HttpRequest) -> HttpResponse:
    """``GET /superadmin/contratos/tabla/`` — Parcial HTMX de tabla de contratos."""
    filtro_q = request.GET.get("q", "").strip()
    filtro_estado = request.GET.get("estado", "").strip()
    contratos = listar_contratos_superadmin(estado=filtro_estado, busqueda=filtro_q)
    return render(
        request,
        "superadmin/parciales/tabla_contratos.html",
        {
            "contratos": contratos,
            "filtro_q": filtro_q,
            "filtro_estado": filtro_estado,
        },
    )


@_solo_superadmin
@require_POST
def cambiar_estado_contrato_vista(
    request: HttpRequest,
    contrato_id: uuid.UUID,
) -> HttpResponse:
    """``POST /superadmin/contratos/<uuid:contrato_id>/estado/`` — Actualiza estado con auditoría."""
    nuevo_estado = request.POST.get("estado", "").strip()
    get_object_or_404(ContratoEmpresa, id=contrato_id)

    try:
        cambiar_estado_contrato(
            contrato_id=contrato_id,
            nuevo_estado=nuevo_estado,
            actor=request.user,  # type: ignore[arg-type]
            direccion_ip=_extraer_ip_cliente(request),
            agente_usuario=request.META.get("HTTP_USER_AGENT", ""),
        )
    except ValidationError as exc:
        return _respuesta_error_htmx(exc.messages[0])

    contratos = listar_contratos_superadmin()
    respuesta = render(
        request,
        "superadmin/parciales/tabla_contratos.html",
        {"contratos": contratos},
    )
    return _adjuntar_toast_htmx(respuesta, titulo="Estado de contrato actualizado")


@sensitive_post_parameters("admin_password")
@_solo_superadmin
@require_POST
def crear_empresa_vista(request: HttpRequest) -> HttpResponse:
    """``POST /superadmin/empresas/crear/`` — Crea empresa y opcionalmente su administrador."""
    try:
        crear_empresa_superadmin(
            razon_social=request.POST.get("razon_social", ""),
            nombre_fantasia=request.POST.get("nombre_fantasia", ""),
            rut_identificador=request.POST.get("rut_identificador", ""),
            correo_contacto=request.POST.get("correo_contacto", ""),
            telefono_contacto=request.POST.get("telefono_contacto", ""),
            admin_username=request.POST.get("admin_username", ""),
            admin_password=request.POST.get("admin_password", ""),
            admin_nombre=request.POST.get("admin_nombre", ""),
            actor=request.user,  # type: ignore[arg-type]
            direccion_ip=_extraer_ip_cliente(request),
            agente_usuario=request.META.get("HTTP_USER_AGENT", ""),
        )
    except ValidationError as exc:
        return _respuesta_error_htmx(exc.messages[0])

    respuesta = render(
        request,
        "superadmin/parciales/tabla_empresas.html",
        {"empresas": listar_empresas_superadmin()},
    )
    return _adjuntar_toast_htmx(respuesta, titulo="Empresa creada")


@_solo_superadmin
@require_POST
def cambiar_estado_empresa_vista(
    request: HttpRequest,
    empresa_id: uuid.UUID,
) -> HttpResponse:
    """``POST /superadmin/empresas/<uuid:empresa_id>/estado/`` — Activa/desactiva empresa."""
    empresa = get_object_or_404(Empresa, id=empresa_id)
    crudo = request.POST.get("activa", "").strip().lower()
    if crudo in {"true", "1", "si", "sí", "yes", "on"}:
        nuevo_estado = True
    elif crudo in {"false", "0", "no", "off"}:
        nuevo_estado = False
    else:
        nuevo_estado = not empresa.activa

    cambiar_estado_empresa_superadmin(
        empresa_id=empresa.id,
        activa=nuevo_estado,
        actor=request.user,  # type: ignore[arg-type]
        direccion_ip=_extraer_ip_cliente(request),
        agente_usuario=request.META.get("HTTP_USER_AGENT", ""),
    )
    respuesta = render(
        request,
        "superadmin/parciales/tabla_empresas.html",
        {"empresas": listar_empresas_superadmin()},
    )
    titulo = "Empresa activada" if nuevo_estado else "Empresa desactivada"
    return _adjuntar_toast_htmx(respuesta, titulo=titulo)


@_solo_superadmin
@require_POST
def crear_plan_vista(request: HttpRequest) -> HttpResponse:
    """``POST /superadmin/planes/crear/`` — Crea un plan de suscripción SaaS."""
    try:
        max_inst = int(request.POST.get("max_instalaciones", "0"))
        max_pts = int(request.POST.get("max_puntos_control", "0"))
        max_grd = int(request.POST.get("max_guardias", "0"))
        precio = Decimal(request.POST.get("precio_mensual_clp", "0").strip() or "0")
    except (ValueError, InvalidOperation):
        return _respuesta_error_htmx(
            "Los límites y el precio mensual deben ser valores numéricos válidos."
        )

    try:
        crear_plan_superadmin(
            codigo=request.POST.get("codigo", ""),
            nombre=request.POST.get("nombre", ""),
            max_instalaciones=max_inst,
            max_puntos_control=max_pts,
            max_guardias=max_grd,
            precio_mensual_clp=precio,
            descripcion=request.POST.get("descripcion", ""),
            actor=request.user,  # type: ignore[arg-type]
            direccion_ip=_extraer_ip_cliente(request),
            agente_usuario=request.META.get("HTTP_USER_AGENT", ""),
        )
    except ValidationError as exc:
        return _respuesta_error_htmx(exc.messages[0])

    respuesta = render(
        request,
        "superadmin/parciales/tabla_planes.html",
        {"planes": listar_planes_superadmin()},
    )
    return _adjuntar_toast_htmx(respuesta, titulo="Plan de suscripción creado")


@_solo_superadmin
@require_POST
def crear_contrato_vista(request: HttpRequest) -> HttpResponse:
    """``POST /superadmin/contratos/crear/`` — Crea un contrato SaaS para una empresa."""
    try:
        empresa_uuid = uuid.UUID(request.POST.get("empresa_id", "").strip())
        plan_uuid = uuid.UUID(request.POST.get("plan_id", "").strip())
        fecha_inicio = date.fromisoformat(request.POST.get("fecha_inicio", "").strip())
        fecha_vencimiento = date.fromisoformat(request.POST.get("fecha_vencimiento", "").strip())
        dias_aviso = int(request.POST.get("dias_aviso_previo", "15").strip() or "15")
    except ValueError:
        return _respuesta_error_htmx(
            "Datos inválidos: verifica empresa, plan, fechas y días de aviso previo."
        )

    bloqueo_crudo = request.POST.get("bloqueo_automatico", "")
    bloqueo_automatico = bloqueo_crudo.strip().lower() in {"on", "true", "1", "si", "sí", "yes"}
    estado = request.POST.get("estado", ContratoEmpresa.Estado.ACTIVO).strip() or ContratoEmpresa.Estado.ACTIVO

    try:
        crear_contrato_superadmin(
            empresa_id=empresa_uuid,
            plan_id=plan_uuid,
            fecha_inicio=fecha_inicio,
            fecha_vencimiento=fecha_vencimiento,
            estado=estado,
            dias_aviso_previo=dias_aviso,
            bloqueo_automatico=bloqueo_automatico,
            observaciones=request.POST.get("observaciones", ""),
            actor=request.user,  # type: ignore[arg-type]
            direccion_ip=_extraer_ip_cliente(request),
            agente_usuario=request.META.get("HTTP_USER_AGENT", ""),
        )
    except ValidationError as exc:
        return _respuesta_error_htmx(exc.messages[0])

    respuesta = render(
        request,
        "superadmin/parciales/tabla_contratos.html",
        {"contratos": listar_contratos_superadmin()},
    )
    return _adjuntar_toast_htmx(respuesta, titulo="Contrato creado")


@_solo_superadmin
@require_POST
def editar_empresa_vista(
    request: HttpRequest,
    empresa_id: uuid.UUID,
) -> HttpResponse:
    """``POST /superadmin/empresas/<uuid:empresa_id>/editar/`` — Edita una empresa SaaS."""
    get_object_or_404(Empresa, id=empresa_id)
    try:
        editar_empresa_superadmin(
            empresa_id=empresa_id,
            razon_social=request.POST.get("razon_social", ""),
            nombre_fantasia=request.POST.get("nombre_fantasia", ""),
            rut_identificador=request.POST.get("rut_identificador", ""),
            correo_contacto=request.POST.get("correo_contacto", ""),
            telefono_contacto=request.POST.get("telefono_contacto", ""),
            actor=request.user,  # type: ignore[arg-type]
            direccion_ip=_extraer_ip_cliente(request),
            agente_usuario=request.META.get("HTTP_USER_AGENT", ""),
        )
    except ValidationError as exc:
        return _respuesta_error_htmx(exc.messages[0])

    respuesta = render(
        request,
        "superadmin/parciales/tabla_empresas.html",
        {"empresas": listar_empresas_superadmin()},
    )
    return _adjuntar_toast_htmx(respuesta, titulo="Empresa actualizada")


@_solo_superadmin
@require_POST
def editar_plan_vista(
    request: HttpRequest,
    plan_id: uuid.UUID,
) -> HttpResponse:
    """``POST /superadmin/planes/<uuid:plan_id>/editar/`` — Edita un plan de suscripción."""
    get_object_or_404(PlanSuscripcion, id=plan_id)
    try:
        max_inst = int(request.POST.get("max_instalaciones", "0"))
        max_pts = int(request.POST.get("max_puntos_control", "0"))
        max_grd = int(request.POST.get("max_guardias", "0"))
        precio = Decimal(request.POST.get("precio_mensual_clp", "0").strip() or "0")
    except (ValueError, InvalidOperation):
        return _respuesta_error_htmx(
            "Los límites y el precio mensual deben ser valores numéricos válidos."
        )

    activo_crudo = request.POST.get("activo", "")
    activo = activo_crudo.strip().lower() in {"on", "true", "1", "si", "sí", "yes"}

    try:
        editar_plan_superadmin(
            plan_id=plan_id,
            codigo=request.POST.get("codigo", ""),
            nombre=request.POST.get("nombre", ""),
            max_instalaciones=max_inst,
            max_puntos_control=max_pts,
            max_guardias=max_grd,
            precio_mensual_clp=precio,
            descripcion=request.POST.get("descripcion", ""),
            activo=activo,
            actor=request.user,  # type: ignore[arg-type]
            direccion_ip=_extraer_ip_cliente(request),
            agente_usuario=request.META.get("HTTP_USER_AGENT", ""),
        )
    except ValidationError as exc:
        return _respuesta_error_htmx(exc.messages[0])

    respuesta = render(
        request,
        "superadmin/parciales/tabla_planes.html",
        {"planes": listar_planes_superadmin()},
    )
    return _adjuntar_toast_htmx(respuesta, titulo="Plan actualizado")


@_solo_superadmin
@require_POST
def editar_contrato_vista(
    request: HttpRequest,
    contrato_id: uuid.UUID,
) -> HttpResponse:
    """``POST /superadmin/contratos/<uuid:contrato_id>/editar/`` — Edita un contrato SaaS."""
    get_object_or_404(ContratoEmpresa, id=contrato_id)
    try:
        plan_uuid = uuid.UUID(request.POST.get("plan_id", "").strip())
        fecha_inicio = date.fromisoformat(request.POST.get("fecha_inicio", "").strip())
        fecha_vencimiento = date.fromisoformat(request.POST.get("fecha_vencimiento", "").strip())
        dias_aviso = int(request.POST.get("dias_aviso_previo", "15").strip() or "15")
    except ValueError:
        return _respuesta_error_htmx(
            "Datos inválidos: verifica plan, fechas y días de aviso previo."
        )

    bloqueo_crudo = request.POST.get("bloqueo_automatico", "")
    bloqueo_automatico = bloqueo_crudo.strip().lower() in {"on", "true", "1", "si", "sí", "yes"}
    estado = request.POST.get("estado", ContratoEmpresa.Estado.ACTIVO).strip()

    try:
        editar_contrato_superadmin(
            contrato_id=contrato_id,
            plan_id=plan_uuid,
            fecha_inicio=fecha_inicio,
            fecha_vencimiento=fecha_vencimiento,
            estado=estado,
            dias_aviso_previo=dias_aviso,
            bloqueo_automatico=bloqueo_automatico,
            observaciones=request.POST.get("observaciones", ""),
            actor=request.user,  # type: ignore[arg-type]
            direccion_ip=_extraer_ip_cliente(request),
            agente_usuario=request.META.get("HTTP_USER_AGENT", ""),
        )
    except ValidationError as exc:
        return _respuesta_error_htmx(exc.messages[0])

    respuesta = render(
        request,
        "superadmin/parciales/tabla_contratos.html",
        {"contratos": listar_contratos_superadmin()},
    )
    return _adjuntar_toast_htmx(respuesta, titulo="Contrato actualizado")

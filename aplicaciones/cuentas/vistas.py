"""Vistas del módulo de cuentas: redirección inicial, inicio y cierre de sesión auditados."""
from __future__ import annotations

import ipaddress

from django.contrib.auth import authenticate, login, logout
from django.http import HttpRequest, HttpResponse
from django.shortcuts import redirect, render
from django.utils.http import url_has_allowed_host_and_scheme
from django.views.decorators.cache import never_cache
from django.views.decorators.csrf import csrf_protect
from django.views.decorators.debug import sensitive_post_parameters
from django.views.decorators.http import require_http_methods, require_POST

from aplicaciones.cuentas.models import AuditoriaAccion, Usuario
from aplicaciones.cuentas.servicios import registrar_auditoria


def _extraer_ip_cliente(request: HttpRequest) -> str | None:
    """Extrae y valida la IP del cliente evitando valores malformados en auditoría."""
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


def _ruta_inicio_segun_rol(usuario: Usuario) -> str:
    """Determina la ruta de inicio correspondiente al rol del usuario autenticado."""
    if getattr(usuario, "es_super_administrador", False):
        return "/superadmin/"
    if getattr(usuario, "rol", None) == Usuario.Rol.GUARDIA:
        return "/pwa/"
    return "/panel/"


def _validar_destino_next(request: HttpRequest, destino: str) -> str | None:
    """Valida el parámetro ``next`` contra Open Redirect usando hosts y esquema permitidos."""
    candidato = (destino or "").strip()
    if not candidato:
        return None
    if url_has_allowed_host_and_scheme(
        url=candidato,
        allowed_hosts={request.get_host()},
        require_https=request.is_secure(),
    ):
        return candidato
    return None


def inicio_vista(request: HttpRequest) -> HttpResponse:
    """Redirige la ruta raíz ``/`` al panel correspondiente según el rol autenticado."""
    usuario = request.user
    if not usuario.is_authenticated:
        return redirect("/cuentas/ingresar/?next=/")
    return redirect(_ruta_inicio_segun_rol(usuario))  # type: ignore[arg-type]


@sensitive_post_parameters("password")
@csrf_protect
@never_cache
@require_http_methods(["GET", "POST"])
def iniciar_sesion_vista(request: HttpRequest) -> HttpResponse:
    """``GET/POST /cuentas/ingresar/`` — Inicio de sesión oficial seguro y auditado."""
    if request.user.is_authenticated:
        return redirect(_ruta_inicio_segun_rol(request.user))  # type: ignore[arg-type]

    destino_next = (
        request.POST.get("next") if request.method == "POST" else request.GET.get("next", "")
    ) or ""
    error = ""
    username_ingresado = ""

    if request.method == "POST":
        username_ingresado = request.POST.get("username", "").strip()
        clave_ingresada = request.POST.get("password", "")
        direccion_ip = _extraer_ip_cliente(request)
        agente_usuario = request.META.get("HTTP_USER_AGENT", "")

        usuario = authenticate(request, username=username_ingresado, password=clave_ingresada)
        if usuario is None or not usuario.is_active:
            registrar_auditoria(
                accion="INICIO_SESION",
                entidad="Usuario",
                entidad_id="",
                empresa=None,
                usuario=None,
                resultado=AuditoriaAccion.Resultado.DENEGADO,
                direccion_ip=direccion_ip,
                agente_usuario=agente_usuario,
                detalle={
                    "username": username_ingresado[:150],
                    "motivo": "CREDENCIALES_INVALIDAS",
                },
            )
            error = "Usuario o contraseña incorrectos. Verifica tus credenciales e intenta nuevamente."
        else:
            empresa = getattr(usuario, "empresa", None)
            if not getattr(usuario, "es_super_administrador", False) and (
                empresa is None or not empresa.activa
            ):
                registrar_auditoria(
                    accion="INICIO_SESION",
                    entidad="Usuario",
                    entidad_id=str(usuario.id),
                    empresa=empresa,
                    usuario=usuario,  # type: ignore[arg-type]
                    resultado=AuditoriaAccion.Resultado.DENEGADO,
                    direccion_ip=direccion_ip,
                    agente_usuario=agente_usuario,
                    detalle={
                        "rol": getattr(usuario, "rol", ""),
                        "motivo": "EMPRESA_INACTIVA_O_SIN_EMPRESA",
                    },
                )
                error = (
                    "Acceso denegado: tu empresa se encuentra desactivada o sin asignación vigente."
                )
            else:
                login(request, usuario)
                registrar_auditoria(
                    accion="INICIO_SESION",
                    entidad="Usuario",
                    entidad_id=str(usuario.id),
                    empresa=empresa,
                    usuario=usuario,  # type: ignore[arg-type]
                    resultado=AuditoriaAccion.Resultado.EXITOSO,
                    direccion_ip=direccion_ip,
                    agente_usuario=agente_usuario,
                    detalle={"rol": getattr(usuario, "rol", "")},
                )
                destino_seguro = _validar_destino_next(request, destino_next)
                if destino_seguro and destino_seguro != "/":
                    return redirect(destino_seguro)
                return redirect(_ruta_inicio_segun_rol(usuario))  # type: ignore[arg-type]

    return render(
        request,
        "cuentas/ingresar.html",
        {
            "next": destino_next,
            "error": error,
            "username": username_ingresado,
        },
    )


@sensitive_post_parameters("password")
@csrf_protect
@never_cache
@require_http_methods(["GET", "POST"])
def iniciar_sesion_pwa_vista(request: HttpRequest) -> HttpResponse:
    """``GET/POST /pwa/ingresar/`` — Inicio de sesión móvil independiente para guardias."""
    roles_pwa = {
        Usuario.Rol.GUARDIA,
        Usuario.Rol.SUPERVISOR,
        Usuario.Rol.ADMINISTRADOR_EMPRESA,
    }
    if request.user.is_authenticated:
        if getattr(request.user, "rol", None) in roles_pwa and getattr(request.user, "empresa_id", None):
            return redirect("/pwa/")
        return redirect(_ruta_inicio_segun_rol(request.user))  # type: ignore[arg-type]

    error = ""
    username_ingresado = ""

    if request.method == "POST":
        username_ingresado = request.POST.get("username", "").strip()
        clave_ingresada = request.POST.get("password", "")
        direccion_ip = _extraer_ip_cliente(request)
        agente_usuario = request.META.get("HTTP_USER_AGENT", "")

        usuario = authenticate(request, username=username_ingresado, password=clave_ingresada)
        if usuario is None or not usuario.is_active:
            registrar_auditoria(
                accion="INICIO_SESION_PWA",
                entidad="Usuario",
                entidad_id="",
                empresa=None,
                usuario=None,
                resultado=AuditoriaAccion.Resultado.DENEGADO,
                direccion_ip=direccion_ip,
                agente_usuario=agente_usuario,
                detalle={
                    "username": username_ingresado[:150],
                    "motivo": "CREDENCIALES_INVALIDAS",
                },
            )
            error = "Usuario o contraseña incorrectos. Verifica tus datos e intenta de nuevo."
        else:
            empresa = getattr(usuario, "empresa", None)
            rol = getattr(usuario, "rol", "")
            if rol not in roles_pwa or empresa is None or not empresa.activa:
                registrar_auditoria(
                    accion="INICIO_SESION_PWA",
                    entidad="Usuario",
                    entidad_id=str(usuario.id),
                    empresa=empresa,
                    usuario=usuario,  # type: ignore[arg-type]
                    resultado=AuditoriaAccion.Resultado.DENEGADO,
                    direccion_ip=direccion_ip,
                    agente_usuario=agente_usuario,
                    detalle={
                        "rol": rol,
                        "motivo": "ROL_O_EMPRESA_NO_AUTORIZADA_PWA",
                    },
                )
                error = (
                    "Esta app es exclusiva para personal operativo en terreno con empresa activa."
                )
            else:
                login(request, usuario)
                registrar_auditoria(
                    accion="INICIO_SESION_PWA",
                    entidad="Usuario",
                    entidad_id=str(usuario.id),
                    empresa=empresa,
                    usuario=usuario,  # type: ignore[arg-type]
                    resultado=AuditoriaAccion.Resultado.EXITOSO,
                    direccion_ip=direccion_ip,
                    agente_usuario=agente_usuario,
                    detalle={"rol": rol},
                )
                return redirect("/pwa/")

    return render(
        request,
        "pwa/ingresar.html",
        {
            "error": error,
            "username": username_ingresado,
        },
    )


@require_POST
def cerrar_sesion_vista(request: HttpRequest) -> HttpResponse:
    """``POST /cuentas/salir/`` — Registra auditoría de cierre de sesión y finaliza la sesión."""
    usuario = request.user
    origen = (request.POST.get("origen") or "").strip().lower()
    if usuario.is_authenticated:
        registrar_auditoria(
            accion="CIERRE_SESION",
            entidad="Usuario",
            entidad_id=str(usuario.id),
            empresa=getattr(usuario, "empresa", None),
            usuario=usuario,  # type: ignore[arg-type]
            resultado=AuditoriaAccion.Resultado.EXITOSO,
            direccion_ip=_extraer_ip_cliente(request),
            agente_usuario=request.META.get("HTTP_USER_AGENT", ""),
            detalle={"rol": getattr(usuario, "rol", ""), "origen": origen or "web"},
        )
    logout(request)
    if origen == "pwa":
        return redirect("/pwa/ingresar/")
    return redirect("/cuentas/ingresar/")

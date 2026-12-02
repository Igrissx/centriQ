"""Vistas API REST v1, Panel de Supervisión (HTMX) y PWA Offline-First de rondas."""
from __future__ import annotations

import ipaddress
import json
import uuid
from pathlib import Path

from django.conf import settings
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied, ValidationError
from django.http import FileResponse, Http404, HttpRequest, HttpResponse, HttpResponseForbidden
from django.shortcuts import render
from django.views.decorators.csrf import ensure_csrf_cookie
from django.views.decorators.http import require_GET, require_POST
from rest_framework import status
from rest_framework.authentication import SessionAuthentication
from rest_framework.permissions import AllowAny, IsAuthenticated
from rest_framework.request import Request
from rest_framework.response import Response
from rest_framework.throttling import SimpleRateThrottle
from rest_framework.views import APIView
from rest_framework_simplejwt.authentication import JWTAuthentication

from aplicaciones.contratos.servicios import RequiereContratoActivoMixin
from aplicaciones.cuentas.models import Empresa, Usuario
from aplicaciones.operaciones.models import Instalacion
from aplicaciones.operaciones.servicios import (
    vincular_dispositivo_directo_empresa,
    vincular_dispositivo_por_codigo,
)
from aplicaciones.rondas.autenticacion import AutenticacionDispositivoInstalacion
from aplicaciones.rondas.permisos import (
    EsDispositivoOPersonalMovilAutorizado,
    ROLES_MOVILES_PERMITIDOS,
)
from aplicaciones.rondas.serializadores import (
    PeticionSincronizarMovilSerializador,
    PeticionVincularDispositivoSerializador,
)
from aplicaciones.rondas.servicios import (
    construir_precarga_dispositivo,
    construir_precarga_movil,
    eliminar_ejecucion_ronda_empresa,
    eliminar_registro_ronda_empresa,
    obtener_datos_reporte_empresa,
    obtener_detalle_ronda,
    obtener_rondas_en_vivo,
    procesar_lote_rondas,
)

ROLES_SUPERVISION = {
    Usuario.Rol.ADMINISTRADOR_EMPRESA,
    Usuario.Rol.SUPERVISOR,
}


def _extraer_ip_cliente(request: Request | HttpRequest) -> str | None:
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


def _exigir_empresa_y_rol(request: HttpRequest, roles_permitidos: set[str]) -> Empresa:
    """Valida aislamiento multi-empresa, empresa activa y rol permitido para vistas web."""
    usuario = request.user
    empresa = getattr(usuario, "empresa", None)
    if (
        not usuario.is_authenticated
        or not usuario.is_active
        or not getattr(usuario, "empresa_id", None)
        or empresa is None
        or not empresa.activa
        or getattr(usuario, "rol", None) not in roles_permitidos
    ):
        raise PermissionDenied(
            "Acceso denegado: no cuenta con empresa activa o rol autorizado."
        )
    return empresa


def _normalizar_filtro_novedad(valor: str) -> str:
    limpio = valor.strip().lower()
    return limpio if limpio in {"con", "sin"} else ""


def _resolver_contexto_supervision(
    request: HttpRequest,
    *,
    origen_parametros: str = "GET",
) -> tuple[Empresa | None, bool, list[Empresa], str]:
    """Resuelve empresa activa y permisos para supervisión.

    - ``ADMIN_EMPRESA`` y ``SUPERVISOR`` quedan aislados a ``request.user.empresa`` e
      ignoran cualquier parámetro ``empresa`` enviado por el cliente.
    - ``SUPER_ADMIN`` puede filtrar opcionalmente por ``?empresa=<uuid>``.
    """
    usuario = request.user
    if not usuario.is_authenticated or not usuario.is_active:
        raise PermissionDenied("Acceso denegado: sesión inactiva.")

    es_superadmin = (
        getattr(usuario, "rol", None) == Usuario.Rol.SUPER_ADMINISTRADOR
        or bool(usuario.is_superuser)
    )
    if es_superadmin:
        empresas = list(Empresa.objects.filter(activa=True).order_by("razon_social"))
        fuente = request.POST if origen_parametros == "POST" else request.GET
        raw_empresa = fuente.get("empresa", "").strip()
        empresa_seleccionada: Empresa | None = None
        if raw_empresa:
            try:
                emp_uuid = uuid.UUID(raw_empresa)
            except ValueError:
                emp_uuid = None
            if emp_uuid is not None:
                empresa_seleccionada = next((e for e in empresas if e.id == emp_uuid), None)
        filtro_empresa = str(empresa_seleccionada.id) if empresa_seleccionada is not None else ""
        return empresa_seleccionada, True, empresas, filtro_empresa

    empresa = _exigir_empresa_y_rol(request, ROLES_SUPERVISION)
    return empresa, False, [], ""


# =============================================================================
# 1. API REST v1 — PWA Móvil Offline-First
# =============================================================================
class ThrottleVinculacionDispositivo(SimpleRateThrottle):
    """Límite estricto por IP para el canje público de códigos de vinculación."""

    scope = "vinculacion_dispositivo"

    def get_rate(self) -> str:
        return "10/minute"

    def get_cache_key(self, request: Request, view: APIView) -> str | None:
        return self.cache_format % {
            "scope": self.scope,
            "ident": self.get_ident(request),
        }


class VincularDispositivoMovilVista(APIView):
    """``POST /api/v1/movil/dispositivo/vincular/`` — Vincula un dispositivo a una instalación.

    Soporta dos modos:
        1. Canje público por ``codigo_vinculacion`` de un solo uso (con throttle estricto).
        2. Vinculación directa autenticada por Supervisor/Admin enviando ``instalacion_id``.
    """

    authentication_classes = [JWTAuthentication, SessionAuthentication]
    permission_classes = [AllowAny]
    throttle_classes = [ThrottleVinculacionDispositivo]

    def post(self, request: Request) -> Response:
        serializador = PeticionVincularDispositivoSerializador(data=request.data)
        serializador.is_valid(raise_exception=True)
        datos = serializador.validated_data
        ip_cliente = _extraer_ip_cliente(request)
        agente = request.META.get("HTTP_USER_AGENT", "")

        try:
            if datos.get("codigo_vinculacion"):
                dispositivo, token_dispositivo = vincular_dispositivo_por_codigo(
                    codigo_vinculacion=datos["codigo_vinculacion"],
                    nombre_dispositivo=datos.get("nombre_dispositivo", ""),
                    direccion_ip=ip_cliente,
                    agente_usuario=agente,
                )
            else:
                usuario = request.user
                if not usuario or not usuario.is_authenticated:
                    return Response(
                        {"detail": "Se requiere autenticación de supervisor o un código de vinculación."},
                        status=status.HTTP_401_UNAUTHORIZED,
                    )
                empresa = getattr(usuario, "empresa", None)
                if empresa is None or not empresa.activa:
                    return Response(
                        {"detail": "El usuario autenticado no pertenece a una empresa activa."},
                        status=status.HTTP_403_FORBIDDEN,
                    )
                dispositivo, token_dispositivo = vincular_dispositivo_directo_empresa(
                    empresa,
                    instalacion_id=datos["instalacion_id"],
                    nombre_dispositivo=datos.get("nombre_dispositivo", ""),
                    actor=usuario,  # type: ignore[arg-type]
                    direccion_ip=ip_cliente,
                    agente_usuario=agente,
                )
        except ValidationError as exc:
            return Response({"detail": exc.messages[0]}, status=status.HTTP_400_BAD_REQUEST)
        except PermissionDenied as exc:
            return Response({"detail": str(exc)}, status=status.HTTP_403_FORBIDDEN)

        return Response(
            {
                "dispositivo": {
                    "id": str(dispositivo.id),
                    "nombre_dispositivo": dispositivo.nombre_dispositivo,
                    "vinculado_en": (
                        dispositivo.vinculado_en.isoformat() if dispositivo.vinculado_en else ""
                    ),
                },
                "token_dispositivo": token_dispositivo,
                "empresa": {
                    "id": str(dispositivo.empresa.id),
                    "nombre": str(dispositivo.empresa),
                    "zona_horaria": dispositivo.empresa.zona_horaria,
                    "sal_pin": str(dispositivo.empresa.id).lower(),
                },
                "instalacion": {
                    "id": str(dispositivo.instalacion.id),
                    "codigo": dispositivo.instalacion.codigo,
                    "nombre": dispositivo.instalacion.nombre,
                    "direccion": dispositivo.instalacion.direccion,
                },
            },
            status=status.HTTP_200_OK,
        )


class PrecargaMovilVista(RequiereContratoActivoMixin, APIView):
    """``GET /api/v1/movil/precarga/`` — Descarga instalación, puntos QR y hashes PIN/QR."""

    authentication_classes = [
        AutenticacionDispositivoInstalacion,
        JWTAuthentication,
        SessionAuthentication,
    ]
    permission_classes = [IsAuthenticated, EsDispositivoOPersonalMovilAutorizado]

    def get(self, request: Request) -> Response:
        dispositivo = getattr(request, "dispositivo_instalacion", None)
        try:
            if dispositivo is not None:
                datos = construir_precarga_dispositivo(dispositivo)
            else:
                datos = construir_precarga_movil(request.user)  # type: ignore[arg-type]
        except PermissionDenied as exc:
            return Response({"detail": str(exc)}, status=status.HTTP_403_FORBIDDEN)
        return Response(datos, status=status.HTTP_200_OK)


class SincronizarMovilVista(RequiereContratoActivoMixin, APIView):
    """``POST /api/v1/movil/sincronizar/`` — Ingesta idempotente en lote desde la PWA."""

    authentication_classes = [
        AutenticacionDispositivoInstalacion,
        JWTAuthentication,
        SessionAuthentication,
    ]
    permission_classes = [IsAuthenticated, EsDispositivoOPersonalMovilAutorizado]

    def post(self, request: Request) -> Response:
        serializador = PeticionSincronizarMovilSerializador(data=request.data)
        serializador.is_valid(raise_exception=True)
        dispositivo = getattr(request, "dispositivo_instalacion", None)
        try:
            if dispositivo is not None:
                resultado = procesar_lote_rondas(
                    dispositivo=dispositivo,
                    datos_validados=serializador.validated_data,
                    direccion_ip=_extraer_ip_cliente(request),
                    agente_usuario=request.META.get("HTTP_USER_AGENT", ""),
                )
            else:
                resultado = procesar_lote_rondas(
                    usuario=request.user,  # type: ignore[arg-type]
                    datos_validados=serializador.validated_data,
                    direccion_ip=_extraer_ip_cliente(request),
                    agente_usuario=request.META.get("HTTP_USER_AGENT", ""),
                )
        except PermissionDenied as exc:
            return Response({"detail": str(exc)}, status=status.HTTP_403_FORBIDDEN)
        return Response(resultado, status=status.HTTP_200_OK)


# =============================================================================
# 2. Panel de Supervisión Web (HTMX, aislado por empresa)
# =============================================================================
@login_required
@require_GET
def panel_supervision_vista(request: HttpRequest) -> HttpResponse:
    """``GET /panel/`` — Tablero principal de supervisión en vivo aislado por empresa."""
    empresa, es_superadmin, empresas, filtro_empresa = _resolver_contexto_supervision(
        request, origen_parametros="GET"
    )

    filtro_instalacion = request.GET.get("instalacion", "").strip()
    filtro_guardia = request.GET.get("guardia", "").strip()
    filtro_fecha = request.GET.get("fecha", "").strip()
    filtro_novedad = _normalizar_filtro_novedad(request.GET.get("novedad", ""))

    if empresa is not None:
        instalaciones = list(
            Instalacion.objects.por_empresa(empresa).filter(activa=True).order_by("nombre")
        )
        guardias = list(
            Usuario.objects.por_empresa(empresa)
            .filter(rol=Usuario.Rol.GUARDIA, is_active=True)
            .order_by("first_name", "last_name", "username")
        )
    else:
        instalaciones = list(
            Instalacion.objects.filter(empresa__activa=True, activa=True)
            .select_related("empresa")
            .order_by("empresa__razon_social", "nombre")
        )
        guardias = list(
            Usuario.objects.filter(
                empresa__activa=True,
                rol=Usuario.Rol.GUARDIA,
                is_active=True,
            )
            .select_related("empresa")
            .order_by("first_name", "last_name", "username")
        )

    datos_vivo = obtener_rondas_en_vivo(
        empresa,
        instalacion_id=filtro_instalacion,
        guardia_id=filtro_guardia,
        fecha=filtro_fecha,
        novedad=filtro_novedad,
        permitir_todas_empresas=es_superadmin,
    )

    return render(
        request,
        "panel/supervision.html",
        {
            "empresa": empresa,
            "es_superadmin": es_superadmin,
            "empresas": empresas,
            "instalaciones": instalaciones,
            "guardias": guardias,
            "filtro_empresa": filtro_empresa,
            "filtro_instalacion": filtro_instalacion,
            "filtro_guardia": filtro_guardia,
            "filtro_fecha": filtro_fecha,
            "filtro_novedad": filtro_novedad,
            **datos_vivo,
        },
    )


@login_required
@require_GET
def rondas_en_vivo_parcial_vista(request: HttpRequest) -> HttpResponse:
    """``GET /panel/rondas/vivo/`` — Parcial HTMX filtrable por empresa, instalación, guardia, fecha y novedad."""
    empresa, es_superadmin, empresas, filtro_empresa = _resolver_contexto_supervision(
        request, origen_parametros="GET"
    )
    filtro_instalacion = request.GET.get("instalacion", "").strip()
    filtro_guardia = request.GET.get("guardia", "").strip()
    filtro_fecha = request.GET.get("fecha", "").strip()
    filtro_novedad = _normalizar_filtro_novedad(request.GET.get("novedad", ""))

    datos_vivo = obtener_rondas_en_vivo(
        empresa,
        instalacion_id=filtro_instalacion,
        guardia_id=filtro_guardia,
        fecha=filtro_fecha,
        novedad=filtro_novedad,
        permitir_todas_empresas=es_superadmin,
    )
    return render(
        request,
        "panel/parciales/tabla_rondas_vivo.html",
        {
            "empresa": empresa,
            "es_superadmin": es_superadmin,
            "empresas": empresas,
            "filtro_empresa": filtro_empresa,
            "filtro_instalacion": filtro_instalacion,
            "filtro_guardia": filtro_guardia,
            "filtro_fecha": filtro_fecha,
            "filtro_novedad": filtro_novedad,
            **datos_vivo,
        },
    )


@login_required
@require_GET
def detalle_ronda_vista(request: HttpRequest, ronda_id: uuid.UUID) -> HttpResponse:
    """``GET /panel/rondas/<uuid:ronda_id>/`` — Detalle de ronda con mapa GPS interactivo."""
    empresa, es_superadmin, _, _ = _resolver_contexto_supervision(
        request, origen_parametros="GET"
    )
    datos_detalle = obtener_detalle_ronda(
        ronda_id,
        empresa=empresa,
        permitir_todas_empresas=es_superadmin,
    )
    return render(
        request,
        "panel/detalle_ronda.html",
        {
            "es_superadmin": es_superadmin,
            **datos_detalle,
        },
    )


@login_required
@require_POST
def eliminar_ejecucion_ronda_vista(request: HttpRequest, ronda_id: uuid.UUID) -> HttpResponse:
    """``POST /panel/rondas/<uuid:ronda_id>/eliminar/`` — Elimina una ronda y refresca el panel."""
    empresa = _exigir_empresa_y_rol(request, ROLES_SUPERVISION)
    try:
        eliminar_ejecucion_ronda_empresa(
            empresa,
            ronda_id=ronda_id,
            actor=request.user,  # type: ignore[arg-type]
            direccion_ip=_extraer_ip_cliente(request),
            agente_usuario=request.META.get("HTTP_USER_AGENT", ""),
        )
    except PermissionDenied as exc:
        return HttpResponseForbidden(str(exc))

    datos_vivo = obtener_rondas_en_vivo(
        empresa,
        instalacion_id=request.POST.get("instalacion", "").strip(),
        guardia_id=request.POST.get("guardia", "").strip(),
        fecha=request.POST.get("fecha", "").strip(),
        novedad=_normalizar_filtro_novedad(request.POST.get("novedad", "")),
    )
    respuesta = render(
        request,
        "panel/parciales/tabla_rondas_vivo.html",
        {"empresa": empresa, "es_superadmin": False, **datos_vivo},
    )
    respuesta["HX-Trigger"] = json.dumps(
        {"centriq:toast": {"icono": "success", "titulo": "Ronda eliminada"}},
        ensure_ascii=False,
    )
    return respuesta


@login_required
@require_POST
def eliminar_registro_ronda_vista(request: HttpRequest, registro_id: uuid.UUID) -> HttpResponse:
    """``POST /panel/rondas/marcaje/<uuid:registro_id>/eliminar/`` — Elimina un marcaje suelto."""
    empresa = _exigir_empresa_y_rol(request, ROLES_SUPERVISION)
    try:
        eliminar_registro_ronda_empresa(
            empresa,
            registro_id=registro_id,
            actor=request.user,  # type: ignore[arg-type]
            direccion_ip=_extraer_ip_cliente(request),
            agente_usuario=request.META.get("HTTP_USER_AGENT", ""),
        )
    except PermissionDenied as exc:
        return HttpResponseForbidden(str(exc))

    datos_vivo = obtener_rondas_en_vivo(
        empresa,
        instalacion_id=request.POST.get("instalacion", "").strip(),
        guardia_id=request.POST.get("guardia", "").strip(),
        fecha=request.POST.get("fecha", "").strip(),
        novedad=_normalizar_filtro_novedad(request.POST.get("novedad", "")),
    )
    respuesta = render(
        request,
        "panel/parciales/tabla_rondas_vivo.html",
        {"empresa": empresa, "es_superadmin": False, **datos_vivo},
    )
    respuesta["HX-Trigger"] = json.dumps(
        {"centriq:toast": {"icono": "success", "titulo": "Marcaje eliminado"}},
        ensure_ascii=False,
    )
    return respuesta


@login_required
@require_GET
def reporte_empresa_vista(request: HttpRequest) -> HttpResponse:
    """``GET /panel/reporte/`` — Reporte imprimible de cumplimiento de rondas por empresa."""
    empresa = _exigir_empresa_y_rol(request, ROLES_SUPERVISION)

    datos_reporte = obtener_datos_reporte_empresa(
        empresa,
        instalacion_id=request.GET.get("instalacion", "").strip(),
        fecha_desde=request.GET.get("fecha_desde", "").strip(),
        fecha_hasta=request.GET.get("fecha_hasta", "").strip(),
    )
    return render(request, "panel/reporte_empresa.html", datos_reporte)


# =============================================================================
# 3. PWA Guardia Offline-First (/pwa/, /pwa/manifest.json, /pwa/sw.js)
# =============================================================================
@require_GET
@ensure_csrf_cookie
def pwa_ronda_vista(request: HttpRequest) -> HttpResponse:
    """``GET /pwa/`` — Shell móvil Offline-First (soporta modo dispositivo sin sesión Django)."""
    usuario = request.user
    empresa: Empresa | None = None
    guardia: Usuario | None = None
    if (
        usuario.is_authenticated
        and usuario.is_active
        and getattr(usuario, "empresa_id", None)
        and getattr(usuario, "empresa", None) is not None
        and usuario.empresa.activa
        and getattr(usuario, "rol", None) in ROLES_MOVILES_PERMITIDOS
    ):
        empresa = usuario.empresa
        guardia = usuario  # type: ignore[assignment]

    return render(
        request,
        "pwa/ronda.html",
        {
            "empresa": empresa,
            "guardia": guardia,
        },
    )


def _servir_archivo_pwa(nombre_archivo: str, content_type: str) -> HttpResponse:
    """Sirve un archivo estático de ``estaticos/pwa/`` sin permitir traversal de rutas."""
    directorio_pwa: Path = (Path(settings.BASE_DIR) / "estaticos" / "pwa").resolve()
    ruta_objetivo = (directorio_pwa / nombre_archivo).resolve()
    if ruta_objetivo.parent != directorio_pwa or not ruta_objetivo.is_file():
        raise Http404(f"Archivo PWA no encontrado: {nombre_archivo}")
    return FileResponse(ruta_objetivo.open("rb"), content_type=content_type)


@require_GET
def pwa_manifest_vista(request: HttpRequest) -> HttpResponse:
    """``GET /pwa/manifest.json`` — Manifiesto instalable de la PWA."""
    respuesta = _servir_archivo_pwa("manifest.json", "application/manifest+json; charset=utf-8")
    respuesta["Cache-Control"] = "no-cache"
    return respuesta


@require_GET
def pwa_service_worker_vista(request: HttpRequest) -> HttpResponse:
    """``GET /pwa/sw.js`` — Service Worker servido con alcance ``/pwa/``."""
    respuesta = _servir_archivo_pwa("sw.js", "application/javascript; charset=utf-8")
    respuesta["Service-Worker-Allowed"] = "/pwa/"
    respuesta["Cache-Control"] = "no-cache"
    return respuesta

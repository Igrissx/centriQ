"""Permisos DRF de aislamiento por rol y empresa para la API móvil."""
from __future__ import annotations

from rest_framework.permissions import BasePermission
from rest_framework.request import Request
from rest_framework.views import APIView

from aplicaciones.cuentas.models import Usuario

ROLES_MOVILES_PERMITIDOS = {
    Usuario.Rol.GUARDIA,
    Usuario.Rol.SUPERVISOR,
    Usuario.Rol.ADMINISTRADOR_EMPRESA,
}


class EsPersonalMovilAutorizado(BasePermission):
    """Permite acceso únicamente a usuarios activos con empresa asignada y rol operativo."""

    message = "No tienes permisos de personal móvil autorizado para operar en esta empresa."

    def has_permission(self, request: Request, view: APIView) -> bool:
        usuario = request.user
        if not usuario or not usuario.is_authenticated or not usuario.is_active:
            return False
        empresa = getattr(usuario, "empresa", None)
        if not getattr(usuario, "empresa_id", None) or empresa is None or not empresa.activa:
            return False
        return getattr(usuario, "rol", None) in ROLES_MOVILES_PERMITIDOS


class EsDispositivoOPersonalMovilAutorizado(BasePermission):
    """Permite acceso a un ``DispositivoInstalacion`` activo o a personal móvil autenticado."""

    message = "Se requiere un dispositivo vinculado activo o personal móvil autorizado."

    def has_permission(self, request: Request, view: APIView) -> bool:
        dispositivo = getattr(request, "dispositivo_instalacion", None)
        if dispositivo is not None and getattr(request.user, "es_dispositivo", False):
            return bool(
                dispositivo.esta_vinculado
                and dispositivo.empresa.activa
                and dispositivo.instalacion.activa
            )
        return EsPersonalMovilAutorizado().has_permission(request, view)

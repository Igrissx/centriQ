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

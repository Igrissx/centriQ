"""Autenticación DRF por token revocable de dispositivo vinculado a una instalación."""
from __future__ import annotations

from datetime import timedelta

from django.core.exceptions import PermissionDenied as DjangoPermissionDenied
from django.utils import timezone
from rest_framework.authentication import BaseAuthentication
from rest_framework.exceptions import AuthenticationFailed, PermissionDenied
from rest_framework.request import Request

from aplicaciones.contratos.servicios import validar_vigencia_contrato
from aplicaciones.operaciones.models import DispositivoInstalacion
from aplicaciones.operaciones.servicios import calcular_hash_secreto
from aplicaciones.rondas.contratos_api import (
    CABECERA_TOKEN_DISPOSITIVO,
    ESQUEMA_AUTH_DISPOSITIVO,
)

_INTERVALO_ACTUALIZACION_USO = timedelta(minutes=5)


class PrincipalDispositivo:
    """Identidad autenticada en DRF para un ``DispositivoInstalacion`` activo."""

    is_authenticated: bool = True
    is_active: bool = True
    is_anonymous: bool = False
    es_dispositivo: bool = True
    rol: str = "DISPOSITIVO"

    def __init__(self, dispositivo: DispositivoInstalacion) -> None:
        self.dispositivo = dispositivo
        self.id = dispositivo.id
        self.pk = dispositivo.id
        self.empresa = dispositivo.empresa
        self.empresa_id = dispositivo.empresa_id
        self.instalacion = dispositivo.instalacion
        self.instalacion_id = dispositivo.instalacion_id

    def __str__(self) -> str:
        return f"Dispositivo({self.dispositivo.id})"


def extraer_token_dispositivo(request: Request) -> str | None:
    """Extrae el token desde ``X-Dispositivo-Token`` o ``Authorization: Dispositivo <token>``."""
    token_cabecera = request.headers.get(CABECERA_TOKEN_DISPOSITIVO)
    if token_cabecera is not None:
        return token_cabecera.strip()

    auth_header = request.headers.get("Authorization", "").strip()
    if not auth_header:
        return None
    partes = auth_header.split(None, 1)
    if len(partes) == 2 and partes[0].lower() == ESQUEMA_AUTH_DISPOSITIVO.lower():
        return partes[1].strip()
    return None


class AutenticacionDispositivoInstalacion(BaseAuthentication):
    """Autentica peticiones móviles mediante ``X-Dispositivo-Token`` o ``Authorization: Dispositivo``."""

    keyword = ESQUEMA_AUTH_DISPOSITIVO

    def authenticate_header(self, request: Request) -> str:
        return f'{self.keyword} realm="CentriQ"'

    def authenticate(
        self, request: Request
    ) -> tuple[PrincipalDispositivo, DispositivoInstalacion] | None:
        token_plano = extraer_token_dispositivo(request)
        if token_plano is None:
            return None

        if not token_plano:
            raise AuthenticationFailed("Token de dispositivo vacío o malformado.")

        token_hash = calcular_hash_secreto(token_plano)
        dispositivo = (
            DispositivoInstalacion.objects.select_related("empresa", "instalacion")
            .filter(token_hash=token_hash)
            .first()
        )
        if (
            dispositivo is None
            or not dispositivo.activo
            or dispositivo.revocado_en is not None
            or dispositivo.vinculado_en is None
        ):
            raise AuthenticationFailed(
                "Dispositivo inválido o revocado. Solicita un nuevo código de vinculación."
            )

        if not dispositivo.empresa.activa or not dispositivo.instalacion.activa:
            raise AuthenticationFailed(
                "La empresa o instalación asociada a este dispositivo no se encuentra activa."
            )

        try:
            validar_vigencia_contrato(dispositivo.empresa)
        except DjangoPermissionDenied as exc:
            raise PermissionDenied(str(exc)) from exc

        ahora = timezone.now()
        if (
            dispositivo.ultimo_uso_en is None
            or (ahora - dispositivo.ultimo_uso_en) > _INTERVALO_ACTUALIZACION_USO
        ):
            DispositivoInstalacion.objects.filter(id=dispositivo.id).update(ultimo_uso_en=ahora)
            dispositivo.ultimo_uso_en = ahora

        setattr(request, "dispositivo_instalacion", dispositivo)
        if hasattr(request, "_request"):
            setattr(request._request, "dispositivo_instalacion", dispositivo)

        return (PrincipalDispositivo(dispositivo), dispositivo)

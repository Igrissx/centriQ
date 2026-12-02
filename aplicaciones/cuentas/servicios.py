"""Servicios de dominio del módulo de cuentas y auditoría."""
from __future__ import annotations

import hashlib
import re
import uuid
from typing import Any

from aplicaciones.cuentas.models import AuditoriaAccion, Empresa, Usuario
from aplicaciones.rondas.contratos_api import PREFIJO_HASH_PIN


def calcular_pin_hash(empresa_id: uuid.UUID | str, pin_ronda: str) -> str:
    """Calcula el hash SHA-256 canónico de un PIN de 4 dígitos con sal por empresa.

    Fórmula única (Python y JS PWA):
        ``SHA-256(UTF-8("centriq-pin-v1:" + str(empresa_id).strip().lower() + ":" + pin_ronda.strip()))``
        -> digest hexadecimal en minúsculas de 64 caracteres.
    """
    sal_pin = str(empresa_id).strip().lower()
    pin_limpio = (pin_ronda or "").strip()
    mensaje = f"{PREFIJO_HASH_PIN}:{sal_pin}:{pin_limpio}"
    return hashlib.sha256(mensaje.encode("utf-8")).hexdigest()


def derivar_pin_desde_rut(rut_documento: str) -> str:
    """Extrae los primeros 4 dígitos numéricos del RUT/documento para prellenar ``pin_ronda``."""
    return re.sub(r"\D", "", rut_documento or "")[:4]


def registrar_auditoria(
    *,
    accion: str,
    entidad: str,
    entidad_id: str = "",
    empresa: Empresa | None = None,
    usuario: Usuario | None = None,
    resultado: str = AuditoriaAccion.Resultado.EXITOSO,
    direccion_ip: str | None = None,
    agente_usuario: str = "",
    detalle: dict[str, Any] | None = None,
) -> AuditoriaAccion:
    """Registra un evento inmutable en la bitácora de auditoría."""
    return AuditoriaAccion.objects.create(
        empresa=empresa or (usuario.empresa if usuario else None),
        usuario=usuario,
        accion=accion,
        entidad=entidad,
        entidad_id=str(entidad_id),
        resultado=resultado,
        direccion_ip=direccion_ip,
        agente_usuario=agente_usuario[:255],
        detalle=detalle or {},
    )

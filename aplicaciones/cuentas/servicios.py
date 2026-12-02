"""Servicios de dominio del módulo de cuentas y auditoría."""
from __future__ import annotations

from typing import Any

from aplicaciones.cuentas.models import AuditoriaAccion, Empresa, Usuario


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

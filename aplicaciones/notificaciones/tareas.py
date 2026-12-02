"""Tareas asíncronas Celery del módulo de notificaciones de CentriQ."""
from __future__ import annotations

import logging
import smtplib
import uuid
from typing import Any

from celery import Task, shared_task

from aplicaciones.notificaciones.servicios import (
    detectar_rondas_atrasadas,
    notificar_novedad_inmediata,
    procesar_vencimiento_contratos,
)

logger = logging.getLogger(__name__)

_ERRORES_REINTENTABLES = (smtplib.SMTPException, OSError)


@shared_task(
    bind=True,
    name="notificaciones.verificar_rondas_atrasadas",
    max_retries=3,
    default_retry_delay=60,
)
def verificar_rondas_atrasadas(self: Task) -> dict[str, int]:
    """Tarea periódica (cada 5 min) para detectar turnos con rondas atrasadas y alertar."""
    try:
        return detectar_rondas_atrasadas()
    except _ERRORES_REINTENTABLES as exc:
        logger.warning("Fallo transitorio en verificar_rondas_atrasadas; reintentando: %s", exc)
        raise self.retry(exc=exc)


@shared_task(
    bind=True,
    name="notificaciones.verificar_vencimiento_contratos",
    max_retries=3,
    default_retry_delay=300,
)
def verificar_vencimiento_contratos(self: Task) -> dict[str, int]:
    """Tarea diaria para detectar contratos por vencer (30/15/5 días) o vencidos y notificar."""
    try:
        return procesar_vencimiento_contratos()
    except _ERRORES_REINTENTABLES as exc:
        logger.warning(
            "Fallo transitorio en verificar_vencimiento_contratos; reintentando: %s", exc
        )
        raise self.retry(exc=exc)


@shared_task(
    bind=True,
    name="notificaciones.despachar_alerta_novedad_inmediata",
    max_retries=3,
    default_retry_delay=30,
)
def despachar_alerta_novedad_inmediata(
    self: Task,
    novedad_id: str,
    empresa_id: str,
) -> dict[str, Any]:
    """Despacha aviso en panel y correo HTML inmediato para una novedad recién sincronizada."""
    try:
        novedad_uuid = uuid.UUID(str(novedad_id))
        empresa_uuid = uuid.UUID(str(empresa_id))
    except ValueError:
        logger.warning(
            "Parámetros UUID inválidos en despachar_alerta_novedad_inmediata: "
            "novedad_id=%r empresa_id=%r",
            novedad_id,
            empresa_id,
        )
        return {
            "encontrada": False,
            "aviso_creado": False,
            "correo_enviado": False,
        }

    try:
        return notificar_novedad_inmediata(
            novedad_id=novedad_uuid,
            empresa_id=empresa_uuid,
        )
    except _ERRORES_REINTENTABLES as exc:
        logger.warning(
            "Fallo transitorio enviando alerta de novedad %s (empresa %s); reintentando: %s",
            novedad_uuid,
            empresa_uuid,
            exc,
        )
        raise self.retry(exc=exc)

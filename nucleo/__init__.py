"""Paquete principal de configuración del núcleo de CentriQ."""
from __future__ import annotations

from nucleo.celery import app as celery_app

__all__ = ("celery_app",)

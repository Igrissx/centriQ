"""Configuración de la aplicación cuentas."""
from __future__ import annotations

from django.apps import AppConfig


class CuentasConfig(AppConfig):
    """Configuración del módulo de cuentas, empresas y auditoría."""

    default_auto_field = "django.db.models.BigAutoField"
    name = "aplicaciones.cuentas"
    verbose_name = "Cuentas y Auditoría"

"""Configuración de la aplicación operaciones."""
from __future__ import annotations

from django.apps import AppConfig


class OperacionesConfig(AppConfig):
    """Configuración del módulo de operaciones en terreno."""

    default_auto_field = "django.db.models.BigAutoField"
    name = "aplicaciones.operaciones"
    verbose_name = "Operaciones e Instalaciones"

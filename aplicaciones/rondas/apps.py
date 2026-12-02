"""Configuración de la aplicación rondas."""
from __future__ import annotations

from django.apps import AppConfig


class RondasConfig(AppConfig):
    """Configuración del módulo de registro de rondas y novedades."""

    default_auto_field = "django.db.models.BigAutoField"
    name = "aplicaciones.rondas"
    verbose_name = "Rondas y Novedades"

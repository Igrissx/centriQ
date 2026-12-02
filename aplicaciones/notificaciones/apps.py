"""Configuración de la aplicación notificaciones."""
from __future__ import annotations

from django.apps import AppConfig


class NotificacionesConfig(AppConfig):
    """Configuración del módulo de avisos y alertas del sistema."""

    default_auto_field = "django.db.models.BigAutoField"
    name = "aplicaciones.notificaciones"
    verbose_name = "Notificaciones y Avisos"

"""Configuración de la aplicación contratos."""
from __future__ import annotations

from django.apps import AppConfig


class ContratosConfig(AppConfig):
    """Configuración del módulo de planes y contratos SaaS."""

    default_auto_field = "django.db.models.BigAutoField"
    name = "aplicaciones.contratos"
    verbose_name = "Contratos y Suscripciones SaaS"

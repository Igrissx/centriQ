"""Registro en administración Django para avisos del sistema."""
from __future__ import annotations

from django.contrib import admin

from aplicaciones.notificaciones.models import AvisoSistema


@admin.register(AvisoSistema)
class AvisoSistemaAdmin(admin.ModelAdmin):
    list_display = ("titulo", "empresa", "tipo", "nivel", "leido", "enviado_correo", "creado_en")
    list_filter = ("tipo", "nivel", "leido", "enviado_correo", "empresa")
    search_fields = ("titulo", "mensaje", "huella_deduplicacion")

"""Registro en administración Django para rondas y novedades."""
from __future__ import annotations

from django.contrib import admin

from aplicaciones.rondas.models import NovedadRonda, RegistroRonda


@admin.register(RegistroRonda)
class RegistroRondaAdmin(admin.ModelAdmin):
    list_display = (
        "punto_control",
        "guardia",
        "empresa",
        "estado_validacion",
        "capturado_sin_conexion",
        "registrado_en_dispositivo",
        "sincronizado_en_servidor",
    )
    list_filter = ("estado_validacion", "capturado_sin_conexion", "empresa", "instalacion")
    search_fields = ("uuid_cliente", "punto_control__codigo_interno", "guardia__username")
    readonly_fields = ("sincronizado_en_servidor",)


@admin.register(NovedadRonda)
class NovedadRondaAdmin(admin.ModelAdmin):
    list_display = ("titulo", "severidad", "estado", "instalacion", "empresa", "registrado_en_dispositivo")
    list_filter = ("severidad", "estado", "empresa", "instalacion")
    search_fields = ("titulo", "descripcion", "uuid_cliente")

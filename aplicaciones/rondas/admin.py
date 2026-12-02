"""Registro en administración Django para rondas y novedades."""
from __future__ import annotations

from django.contrib import admin

from aplicaciones.rondas.models import EjecucionRonda, FotoNovedad, NovedadRonda, RegistroRonda


@admin.register(EjecucionRonda)
class EjecucionRondaAdmin(admin.ModelAdmin):
    list_display = (
        "instalacion",
        "guardia",
        "empresa",
        "estado",
        "puntos_marcados",
        "puntos_esperados",
        "tiene_novedad",
        "duracion_segundos",
        "iniciada_en_dispositivo",
        "finalizada_en_dispositivo",
    )
    list_filter = ("estado", "tiene_novedad", "empresa", "instalacion")
    search_fields = ("uuid_cliente", "guardia__username", "instalacion__nombre")
    readonly_fields = ("sincronizado_en_servidor",)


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


class FotoNovedadInline(admin.TabularInline):
    model = FotoNovedad
    extra = 0
    fields = ("orden", "uuid_cliente", "archivo", "empresa", "creado_en")
    readonly_fields = ("creado_en",)


@admin.register(NovedadRonda)
class NovedadRondaAdmin(admin.ModelAdmin):
    list_display = ("titulo", "severidad", "estado", "instalacion", "empresa", "registrado_en_dispositivo")
    list_filter = ("severidad", "estado", "empresa", "instalacion")
    search_fields = ("titulo", "descripcion", "uuid_cliente")
    inlines = (FotoNovedadInline,)


@admin.register(FotoNovedad)
class FotoNovedadAdmin(admin.ModelAdmin):
    list_display = ("novedad", "empresa", "orden", "uuid_cliente", "creado_en")
    list_filter = ("empresa",)
    search_fields = ("uuid_cliente", "novedad__titulo")
    readonly_fields = ("creado_en",)

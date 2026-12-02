"""Registro en administración Django para instalaciones, puntos de control y turnos."""
from __future__ import annotations

from django.contrib import admin
from django.http import HttpRequest

from aplicaciones.cuentas.servicios import registrar_auditoria
from aplicaciones.operaciones.models import (
    DispositivoInstalacion,
    Instalacion,
    PuntoControl,
    Turno,
)


@admin.register(Instalacion)
class InstalacionAdmin(admin.ModelAdmin):
    list_display = ("codigo", "nombre", "empresa", "radio_geocerca_metros", "activa")
    list_filter = ("activa", "empresa")
    search_fields = ("codigo", "nombre", "direccion")


@admin.register(PuntoControl)
class PuntoControlAdmin(admin.ModelAdmin):
    list_display = ("codigo_interno", "nombre", "instalacion", "empresa", "orden_secuencial", "activo")
    list_filter = ("activo", "requiere_foto", "empresa", "instalacion")
    search_fields = ("codigo_interno", "nombre")
    readonly_fields = ("codigo_qr_firmado",)

    def save_model(self, request: HttpRequest, obj: PuntoControl, form: object, change: bool) -> None:
        super().save_model(request, obj, form, change)
        registrar_auditoria(
            accion="PUNTO_QR_ACTUALIZADO_ADMIN" if change else "PUNTO_QR_CREADO_ADMIN",
            entidad="PuntoControl",
            entidad_id=str(obj.id),
            empresa=obj.empresa,
            usuario=request.user,  # type: ignore[arg-type]
            detalle={"codigo_interno": obj.codigo_interno, "instalacion_id": str(obj.instalacion_id)},
        )

    def delete_model(self, request: HttpRequest, obj: PuntoControl) -> None:
        registrar_auditoria(
            accion="PUNTO_QR_ELIMINADO_ADMIN",
            entidad="PuntoControl",
            entidad_id=str(obj.id),
            empresa=obj.empresa,
            usuario=request.user,  # type: ignore[arg-type]
            detalle={"codigo_interno": obj.codigo_interno, "instalacion_id": str(obj.instalacion_id)},
        )
        super().delete_model(request, obj)


@admin.register(Turno)
class TurnoAdmin(admin.ModelAdmin):
    list_display = ("instalacion", "guardia", "empresa", "inicio_programado", "fin_programado", "estado")
    list_filter = ("estado", "empresa", "instalacion")
    search_fields = ("guardia__username", "instalacion__nombre")


@admin.register(DispositivoInstalacion)
class DispositivoInstalacionAdmin(admin.ModelAdmin):
    list_display = (
        "nombre_dispositivo",
        "instalacion",
        "empresa",
        "activo",
        "vinculado_en",
        "ultimo_uso_en",
        "revocado_en",
    )
    list_filter = ("activo", "empresa", "instalacion")
    search_fields = ("nombre_dispositivo", "instalacion__nombre", "token_prefijo")
    readonly_fields = (
        "token_hash",
        "token_prefijo",
        "codigo_vinculacion_hash",
        "vinculado_en",
        "ultimo_uso_en",
        "revocado_en",
    )

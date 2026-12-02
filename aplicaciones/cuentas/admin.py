"""Registro en el panel de administración Django para cuentas y auditoría inmutable."""
from __future__ import annotations

from django.contrib import admin
from django.contrib.auth.admin import UserAdmin
from django.http import HttpRequest

from aplicaciones.cuentas.models import AuditoriaAccion, Empresa, Usuario


@admin.register(Empresa)
class EmpresaAdmin(admin.ModelAdmin):
    list_display = ("razon_social", "rut_identificador", "correo_contacto", "activa", "creado_en")
    list_filter = ("activa",)
    search_fields = ("razon_social", "nombre_fantasia", "rut_identificador")


@admin.register(Usuario)
class UsuarioAdmin(UserAdmin):
    list_display = ("username", "email", "empresa", "rol", "pin_ronda", "is_active")
    list_filter = ("rol", "is_active", "empresa")
    fieldsets = UserAdmin.fieldsets + (
        (
            "Contexto CentriQ",
            {"fields": ("empresa", "rol", "rut_documento", "pin_ronda", "telefono")},
        ),
    )


@admin.register(AuditoriaAccion)
class AuditoriaAccionAdmin(admin.ModelAdmin):
    """Bitácora estrictamente de solo lectura en el panel administrativo."""

    list_display = ("creado_en", "empresa", "usuario", "accion", "entidad", "resultado")
    list_filter = ("resultado", "entidad", "empresa")
    search_fields = ("accion", "entidad", "entidad_id")
    readonly_fields = (
        "id",
        "empresa",
        "usuario",
        "accion",
        "entidad",
        "entidad_id",
        "resultado",
        "direccion_ip",
        "agente_usuario",
        "detalle",
        "creado_en",
        "actualizado_en",
    )

    def has_add_permission(self, request: HttpRequest) -> bool:
        return False

    def has_change_permission(self, request: HttpRequest, obj: object = None) -> bool:
        return False

    def has_delete_permission(self, request: HttpRequest, obj: object = None) -> bool:
        return False

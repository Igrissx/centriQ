"""Registro en administración Django para planes y contratos con auditoría."""
from __future__ import annotations

from django.contrib import admin
from django.http import HttpRequest

from aplicaciones.contratos.models import ContratoEmpresa, PlanSuscripcion
from aplicaciones.cuentas.servicios import registrar_auditoria


@admin.register(PlanSuscripcion)
class PlanSuscripcionAdmin(admin.ModelAdmin):
    list_display = ("codigo", "nombre", "max_instalaciones", "max_puntos_control", "max_guardias", "activo")
    list_filter = ("activo",)
    search_fields = ("codigo", "nombre")


@admin.register(ContratoEmpresa)
class ContratoEmpresaAdmin(admin.ModelAdmin):
    list_display = ("empresa", "plan", "estado", "fecha_inicio", "fecha_vencimiento")
    list_filter = ("estado", "plan")
    search_fields = ("empresa__razon_social", "empresa__rut_identificador")

    def save_model(self, request: HttpRequest, obj: ContratoEmpresa, form: object, change: bool) -> None:
        super().save_model(request, obj, form, change)
        registrar_auditoria(
            accion="CONTRATO_ACTUALIZADO_ADMIN" if change else "CONTRATO_CREADO_ADMIN",
            entidad="ContratoEmpresa",
            entidad_id=str(obj.id),
            empresa=obj.empresa,
            usuario=request.user,  # type: ignore[arg-type]
            detalle={"estado": obj.estado, "plan": obj.plan.codigo},
        )

    def delete_model(self, request: HttpRequest, obj: ContratoEmpresa) -> None:
        registrar_auditoria(
            accion="CONTRATO_ELIMINADO_ADMIN",
            entidad="ContratoEmpresa",
            entidad_id=str(obj.id),
            empresa=obj.empresa,
            usuario=request.user,  # type: ignore[arg-type]
            detalle={"estado": obj.estado, "plan": obj.plan.codigo},
        )
        super().delete_model(request, obj)

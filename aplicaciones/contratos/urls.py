"""Rutas del Panel SuperAdmin del módulo de contratos."""
from __future__ import annotations

from django.urls import path

from aplicaciones.contratos.vistas import (
    cambiar_estado_contrato_vista,
    cambiar_estado_empresa_vista,
    crear_contrato_vista,
    crear_empresa_vista,
    crear_plan_vista,
    editar_contrato_vista,
    editar_empresa_vista,
    editar_plan_vista,
    panel_superadmin_vista,
    tabla_contratos_vista,
)

app_name = "contratos"

urlpatterns = [
    path("", panel_superadmin_vista, name="panel_superadmin"),
    path("contratos/tabla/", tabla_contratos_vista, name="tabla_contratos"),
    path("contratos/crear/", crear_contrato_vista, name="crear_contrato"),
    path(
        "contratos/<uuid:contrato_id>/editar/",
        editar_contrato_vista,
        name="editar_contrato",
    ),
    path(
        "contratos/<uuid:contrato_id>/estado/",
        cambiar_estado_contrato_vista,
        name="cambiar_estado_contrato",
    ),
    path("empresas/crear/", crear_empresa_vista, name="crear_empresa"),
    path(
        "empresas/<uuid:empresa_id>/editar/",
        editar_empresa_vista,
        name="editar_empresa",
    ),
    path(
        "empresas/<uuid:empresa_id>/estado/",
        cambiar_estado_empresa_vista,
        name="cambiar_estado_empresa",
    ),
    path("planes/crear/", crear_plan_vista, name="crear_plan"),
    path(
        "planes/<uuid:plan_id>/editar/",
        editar_plan_vista,
        name="editar_plan",
    ),
]

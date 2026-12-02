"""Rutas web del módulo de operaciones (Panel de Supervisión y Gestión de Empresa)."""
from __future__ import annotations

from django.urls import path

from aplicaciones.operaciones.vistas import (
    crear_dispositivo_vista,
    crear_instalacion_vista,
    crear_personal_vista,
    crear_punto_control_vista,
    crear_turno_vista,
    editar_instalacion_vista,
    editar_personal_vista,
    editar_punto_control_vista,
    editar_turno_vista,
    gestion_empresa_vista,
    impresion_etiquetas_qr_vista,
    listar_dispositivos_vista,
    revocar_dispositivo_vista,
)

app_name = "operaciones"

urlpatterns = [
    path("etiquetas-qr/", impresion_etiquetas_qr_vista, name="impresion_etiquetas_qr"),
    path("gestion/", gestion_empresa_vista, name="gestion_empresa"),
    path(
        "gestion/instalaciones/crear/",
        crear_instalacion_vista,
        name="crear_instalacion",
    ),
    path(
        "gestion/instalaciones/<uuid:instalacion_id>/editar/",
        editar_instalacion_vista,
        name="editar_instalacion",
    ),
    path(
        "gestion/puntos/crear/",
        crear_punto_control_vista,
        name="crear_punto_control",
    ),
    path(
        "gestion/puntos/<uuid:punto_id>/editar/",
        editar_punto_control_vista,
        name="editar_punto_control",
    ),
    path(
        "gestion/personal/crear/",
        crear_personal_vista,
        name="crear_personal",
    ),
    path(
        "gestion/personal/<uuid:usuario_id>/editar/",
        editar_personal_vista,
        name="editar_personal",
    ),
    path(
        "gestion/turnos/crear/",
        crear_turno_vista,
        name="crear_turno",
    ),
    path(
        "gestion/turnos/<uuid:turno_id>/editar/",
        editar_turno_vista,
        name="editar_turno",
    ),
    path(
        "gestion/dispositivos/",
        listar_dispositivos_vista,
        name="listar_dispositivos",
    ),
    path(
        "gestion/dispositivos/crear/",
        crear_dispositivo_vista,
        name="crear_dispositivo",
    ),
    path(
        "gestion/dispositivos/<uuid:dispositivo_id>/revocar/",
        revocar_dispositivo_vista,
        name="revocar_dispositivo",
    ),
]

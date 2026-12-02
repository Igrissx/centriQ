"""Rutas de API móvil v1, Panel de Supervisión y PWA Offline-First de rondas."""
from __future__ import annotations

from django.urls import path

from aplicaciones.cuentas.vistas import iniciar_sesion_pwa_vista
from aplicaciones.rondas.vistas import (
    PrecargaMovilVista,
    SincronizarMovilVista,
    VincularDispositivoMovilVista,
    detalle_ronda_vista,
    eliminar_ejecucion_ronda_vista,
    eliminar_registro_ronda_vista,
    panel_supervision_vista,
    pwa_manifest_vista,
    pwa_ronda_vista,
    pwa_service_worker_vista,
    reporte_empresa_vista,
    rondas_en_vivo_parcial_vista,
)

app_name = "rondas"

# API REST v1 — montada en /api/v1/movil/
urlpatterns = [
    path(
        "dispositivo/vincular/",
        VincularDispositivoMovilVista.as_view(),
        name="movil_vincular_dispositivo",
    ),
    path("precarga/", PrecargaMovilVista.as_view(), name="movil_precarga"),
    path("sincronizar/", SincronizarMovilVista.as_view(), name="movil_sincronizar"),
]

# Panel de Supervisión Web — montado en /panel/
urlpatterns_panel = [
    path("", panel_supervision_vista, name="supervision"),
    path("supervision/", panel_supervision_vista, name="supervision_alias"),
    path("rondas/vivo/", rondas_en_vivo_parcial_vista, name="rondas_vivo"),
    path("rondas/<uuid:ronda_id>/", detalle_ronda_vista, name="detalle_ronda"),
    path("rondas/<uuid:ronda_id>/eliminar/", eliminar_ejecucion_ronda_vista, name="eliminar_ronda"),
    path(
        "rondas/marcaje/<uuid:registro_id>/eliminar/",
        eliminar_registro_ronda_vista,
        name="eliminar_marcaje",
    ),
    path("reporte/", reporte_empresa_vista, name="reporte_empresa"),
]

# PWA Guardia Offline-First — montada en /pwa/
urlpatterns_pwa = [
    path("", pwa_ronda_vista, name="ronda"),
    path("ingresar/", iniciar_sesion_pwa_vista, name="ingresar"),
    path("manifest.json", pwa_manifest_vista, name="manifest"),
    path("sw.js", pwa_service_worker_vista, name="service_worker"),
]

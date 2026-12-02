"""Enrutamiento raíz de URLs de CentriQ."""
from __future__ import annotations

from django.conf import settings
from django.conf.urls.static import static
from django.contrib import admin
from django.urls import include, path

from aplicaciones.cuentas.vistas import (
    cerrar_sesion_vista,
    iniciar_sesion_vista,
    inicio_vista,
)
from aplicaciones.rondas import urls as rondas_urls

urlpatterns = [
    path("", inicio_vista, name="inicio"),
    path("admin/", admin.site.urls),
    path("cuentas/ingresar/", iniciar_sesion_vista, name="cuentas_ingresar"),
    path("cuentas/salir/", cerrar_sesion_vista, name="cuentas_salir"),
    # API REST v1 — Autenticación JWT (SimpleJWT) y PWA Móvil Offline-First
    path("api/v1/auth/", include("aplicaciones.cuentas.urls")),
    path("api/v1/movil/", include("aplicaciones.rondas.urls")),
    # Panel SuperAdmin (exclusivo SuperAdministrador)
    path("superadmin/", include("aplicaciones.contratos.urls")),
    # Panel de Supervisión (aislado por empresa)
    path("panel/", include("aplicaciones.operaciones.urls")),
    path("panel/", include((rondas_urls.urlpatterns_panel, "panel"))),
    # PWA Guardia Offline-First
    path("pwa/", include((rondas_urls.urlpatterns_pwa, "pwa"))),
    # Notificaciones
    path("notificaciones/", include("aplicaciones.notificaciones.urls")),
]

if settings.DEBUG:
    urlpatterns += static(settings.MEDIA_URL, document_root=settings.MEDIA_ROOT)

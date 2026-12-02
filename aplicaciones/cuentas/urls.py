"""Rutas de autenticación JWT (SimpleJWT) del módulo de cuentas."""
from __future__ import annotations

from django.urls import path
from rest_framework_simplejwt.views import TokenObtainPairView, TokenRefreshView

app_name = "cuentas"

urlpatterns = [
    path("token/", TokenObtainPairView.as_view(), name="token_obtener"),
    path("token/refresh/", TokenRefreshView.as_view(), name="token_refrescar"),
]

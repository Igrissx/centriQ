"""Configuración ASGI para despliegue asíncrono de CentriQ."""
from __future__ import annotations

import os

from django.core.asgi import get_asgi_application

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "nucleo.settings")

application = get_asgi_application()

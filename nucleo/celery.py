"""Configuración de Celery para tareas asíncronas y programadas de CentriQ."""
from __future__ import annotations

import os

from celery import Celery

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "nucleo.settings")

app = Celery("centriq")
app.config_from_object("django.conf:settings", namespace="CELERY")
app.autodiscover_tasks(related_name="tareas")

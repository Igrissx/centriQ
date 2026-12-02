#!/usr/bin/env python
"""Utilidad de línea de comandos para tareas administrativas de CentriQ."""
from __future__ import annotations

import os
import sys


def main() -> None:
    """Ejecuta comandos administrativos de Django."""
    os.environ.setdefault("DJANGO_SETTINGS_MODULE", "nucleo.settings")
    try:
        from django.core.management import execute_from_command_line
    except ImportError as exc:
        raise ImportError(
            "No se pudo importar Django. Verifica que el entorno virtual (.venv) "
            "esté activado y las dependencias de requirements.txt instaladas."
        ) from exc
    execute_from_command_line(sys.argv)


if __name__ == "__main__":
    main()

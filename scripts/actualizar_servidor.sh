#!/usr/bin/env bash
# ==============================================================================
# CentriQ — Script de Actualización Segura en Servidor Linux (Ubuntu/Debian)
#
# Uso:
#   chmod +x scripts/actualizar_servidor.sh
#   ./scripts/actualizar_servidor.sh
#
# Variables opcionales para adaptar a tus nombres de servicios systemd:
#   RAMA_GIT=main
#   SERVICIO_WEB=centriq
#   SERVICIO_CELERY_WORKER=centriq-celery
#   SERVICIO_CELERY_BEAT=centriq-celery-beat
#   RECARGAR_NGINX=true
# ==============================================================================
set -euo pipefail

DIRECTORIO_PROYECTO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
RAMA_GIT="${RAMA_GIT:-main}"
PYTHON_VENV="${PYTHON_VENV:-$DIRECTORIO_PROYECTO/.venv/bin/python}"
PIP_VENV="${PIP_VENV:-$DIRECTORIO_PROYECTO/.venv/bin/pip}"
SERVICIO_WEB="${SERVICIO_WEB:-centriq}"
SERVICIO_CELERY_WORKER="${SERVICIO_CELERY_WORKER:-centriq-celery}"
SERVICIO_CELERY_BEAT="${SERVICIO_CELERY_BEAT:-centriq-celery-beat}"
RECARGAR_NGINX="${RECARGAR_NGINX:-true}"

cd "$DIRECTORIO_PROYECTO"

echo "============================================================"
echo "  Actualizando CentriQ en: $DIRECTORIO_PROYECTO"
echo "============================================================"

if [[ ! -f "$DIRECTORIO_PROYECTO/.env" ]]; then
  echo "[ERROR] No se encontró el archivo .env en $DIRECTORIO_PROYECTO"
  exit 1
fi

if [[ ! -x "$PYTHON_VENV" ]]; then
  echo "[ERROR] No se encontró el entorno virtual en $PYTHON_VENV"
  exit 1
fi

echo ""
echo "[1/6] Descargando cambios desde origin/$RAMA_GIT..."
git fetch origin "$RAMA_GIT"
git pull --ff-only origin "$RAMA_GIT"

echo ""
echo "[2/6] Actualizando dependencias Python..."
"$PIP_VENV" install -r requirements.txt

echo ""
echo "[3/6] Verificando configuración de Django..."
"$PYTHON_VENV" manage.py check

echo ""
echo "[4/6] Aplicando migraciones de base de datos..."
"$PYTHON_VENV" manage.py migrate --noinput

echo ""
echo "[5/6] Recolectando archivos estáticos..."
"$PYTHON_VENV" manage.py collectstatic --noinput

echo ""
echo "[6/6] Reiniciando servicios del sistema..."
reiniciar_si_existe() {
  local nombre_servicio="$1"
  if command -v systemctl >/dev/null 2>&1 && systemctl list-unit-files "${nombre_servicio}.service" 2>/dev/null | grep -q "${nombre_servicio}.service"; then
    echo "  -> Reiniciando ${nombre_servicio}.service..."
    sudo systemctl restart "${nombre_servicio}.service"
    sudo systemctl is-active --quiet "${nombre_servicio}.service" && echo "     OK (${nombre_servicio} activo)"
  else
    echo "  -> Servicio ${nombre_servicio}.service no encontrado (omitido)"
  fi
}

reiniciar_si_existe "$SERVICIO_WEB"
reiniciar_si_existe "$SERVICIO_CELERY_WORKER"
reiniciar_si_existe "$SERVICIO_CELERY_BEAT"

if [[ "$RECARGAR_NGINX" == "true" ]] && command -v systemctl >/dev/null 2>&1 && systemctl is-active --quiet nginx; then
  echo "  -> Recargando nginx..."
  sudo nginx -t && sudo systemctl reload nginx
fi

echo ""
echo "============================================================"
echo "  Actualización completada con éxito."
echo "  Último commit: $(git log -1 --oneline)"
echo "============================================================"

#!/usr/bin/env bash
# Actualiza el bot con la última versión y reinicia los contenedores.
# - Instalación con git clone: trae los cambios del repositorio.
# - Instalación desde zip (botón «Instalar en tu VPS»): usa update-zip.sh con el paquete nuevo.
set -euo pipefail
cd "$(dirname "$0")"
if [ -d ../.git ]; then
  branch=$(git rev-parse --abbrev-ref HEAD)
  git fetch origin "$branch"
  if ! git merge --ff-only "origin/$branch" 2>/dev/null; then
    # The repository history was rewritten (forced push from the platform): this server only deploys, so it follows origin exactly.
    # Local edits to tracked files are saved first; .env files, data and backups are untracked and are never touched.
    if ! git diff --quiet HEAD; then
      patch="$HOME/cambios_locales_$(date +%Y%m%d_%H%M%S).patch"
      git diff HEAD > "$patch"
      echo "Había cambios locales en archivos del repositorio: guardados en $patch"
    fi
    echo "El historial del repositorio cambió (actualización forzada): se alinea con origin/$branch (versión anterior: $(git rev-parse --short HEAD))"
    git reset --hard "origin/$branch"
  fi
else
  echo "Esta instalación se hizo desde un zip. Descarga el paquete nuevo en el panel (Instalar en tu VPS → Descargar) y ejecuta:"
  echo "    bash update-zip.sh /ruta/al/ai-trader-XXXX.zip"
  exit 1
fi
docker compose up -d --build
docker image prune -f >/dev/null
docker builder prune -af --filter "until=24h" >/dev/null 2>&1 || true
echo "Actualizado. Logs: docker compose logs -f backend"

#!/usr/bin/env bash
# Copyright (C) 2026 Pushkar Purohit - AGPL-3.0
# Builds and starts the dashboard service. Safe to run again.
#   bash install.sh NGINX_CONF [QFX_IMPORTER_PATH]
# The API key is read from your nginx config and never printed.
set -euo pipefail
cd "$(dirname "$0")"
CONF="${1:?Usage: bash install.sh /path/to/nginx/default.conf [/path/to/qfx_importer.py]}"
IMPORTER="${2:-}"
[ "$(id -u)" -ne 0 ] || { echo "ERROR: run this as your normal user, without sudo."; exit 1; }
[ -r "$CONF" ] || { echo "ERROR: cannot read $CONF"; exit 1; }

if [ -z "$IMPORTER" ]; then
  IMPORTER=$( (crontab -l 2>/dev/null || true) | grep -v '^ *#' | grep -oE '[^ "'"'"']*qfx_importer\.py' | head -1 || true)
fi
case "$IMPORTER" in "~/"*) IMPORTER="$HOME/${IMPORTER#\~/}";; '$HOME/'*) IMPORTER="$HOME/${IMPORTER#\$HOME/}";; esac
[ -n "$IMPORTER" ] && [ -f "$IMPORTER" ] || { echo "ERROR: qfx_importer.py not found through cron. Give its full path as the second argument."; exit 1; }
IMPORTER=$(realpath "$IMPORTER")
[ -r "$IMPORTER" ] || { echo "ERROR: your user cannot read $IMPORTER"; exit 1; }

KEY=$(grep -oiE 'x-api-key +"[^"]+"' "$CONF" | head -1 | cut -d'"' -f2 || true)
[ -n "$KEY" ] || { echo "ERROR: no x-api-key line in $CONF"; exit 1; }

mkdir -p data && chmod 700 data
TZV=$(cat /etc/timezone 2>/dev/null || timedatectl show -p Timezone --value 2>/dev/null || echo UTC)
( umask 077; printf "ACTUAL_API_KEY='%s'\nIMPORTER_PATH='%s'\nSVC_UID=%s\nSVC_GID=%s\nSVC_TZ=%s\n" "$KEY" "$IMPORTER" "$(id -u)" "$(id -g)" "$TZV" > .env )
chmod 600 .env
echo "Importer: $IMPORTER"

docker compose build
docker compose run --rm --no-deps dashboard-service python3 /app/service.py --check
docker compose up -d
for _ in 1 2 3 4 5 6 7 8 9 10; do
  if curl -fs --noproxy 127.0.0.1 http://127.0.0.1:5008/health; then echo; echo "OK: the service is running."; exit 0; fi
  sleep 1
done
echo "ERROR: the service did not start. See: docker logs dashboard-service"; exit 1

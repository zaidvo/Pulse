#!/bin/sh
# Single-database uploader for a WSL installation with Odoo cron disabled.
set -eu
db=${1:?Supply the local database name}
case "$db" in -*|*[!A-Za-z0-9_-]*) exit 2 ;; esac
pending=$(docker exec odoo18-db psql -X -U odoo -d "$db" -Atc "SELECT 1 FROM pos_sync_stage WHERE state IN ('pending','review') LIMIT 1")
[ "$pending" = 1 ] || exit 0
docker exec -i odoo18-web sh -c 'exec odoo shell --no-http -d "$1" --db_host="$HOST" -r "$USER" -w "$PASSWORD" --log-level=error' sh "$db" <<'PY'
from odoo.tools import config
if not int(config['max_cron_threads']) and env.ref('pos_sync.cron_upload').active:
    env['pos.sync.stage']._cron_upload()
    env.cr.commit()
    print('POS Sync checked', env.cr.dbname)

PY

#!/bin/sh
# Poll even when the sales queue is empty.
set -eu
db=${1:?Supply the local database name}
case "$db" in -*|*[!A-Za-z0-9_-]*) exit 2 ;; esac
docker exec -i odoo18-web sh -c 'exec odoo shell --no-http -d "$1" --db_host="$HOST" -r "$USER" -w "$PASSWORD" --log-level=error' sh "$db" <<'PY'
import os
from odoo.tools import config

if os.getenv('POS_SYNC_ROLE') != 'till' or int(config['max_cron_threads']):
    raise RuntimeError('Expected a till with max_cron_threads = 0')
applied = env['central.sync.change']._pull_once()
env.cr.commit()
print('Central to till:', env.cr.dbname, 'applied', applied)
PY

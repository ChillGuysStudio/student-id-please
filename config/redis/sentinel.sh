#!/bin/sh
# Start one Sentinel. Sentinel rewrites its file with the current primary, and the volume keeps it across restarts.
set -eu
conf=/data/sentinel.conf
if [ ! -f "$conf" ]; then
	cat > "$conf" <<CONF
port 26379
sentinel resolve-hostnames yes
sentinel announce-hostnames yes
sentinel announce-ip $(hostname)
requirepass $REDIS_PASSWORD
sentinel sentinel-pass $REDIS_PASSWORD
sentinel monitor dms redis-1 6379 2
sentinel auth-pass dms $REDIS_PASSWORD
sentinel down-after-milliseconds dms 2000
sentinel failover-timeout dms 5000
sentinel parallel-syncs dms 1
CONF
fi
# The image entrypoint gives /data to the redis user and drops root. Sentinel rewrites the file there.
exec docker-entrypoint.sh redis-server "$conf" --sentinel

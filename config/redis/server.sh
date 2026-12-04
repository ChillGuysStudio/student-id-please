#!/bin/sh
# Start one chat Redis server. Ask the Sentinels for the current primary, so a restarted server rejoins as a replica.
# On the first start no Sentinel runs yet, and redis-1 becomes the primary.
set -eu
self=$(hostname)
primary=
for sentinel in redis-sentinel-1 redis-sentinel-2 redis-sentinel-3; do
	primary=$(REDISCLI_AUTH="$REDIS_PASSWORD" timeout 2 redis-cli -h "$sentinel" -p 26379 \
		sentinel get-master-addr-by-name dms 2>/dev/null | head -n 1) || primary=
	[ -n "$primary" ] && break
done
[ -n "$primary" ] || primary=redis-1
# Tickets live 30 seconds and Pub/Sub keeps nothing, so the servers write nothing to disk.
set -- redis-server --requirepass "$REDIS_PASSWORD" --masterauth "$REDIS_PASSWORD" \
	--replica-announce-ip "$self" --save '' --appendonly no
[ "$primary" = "$self" ] || set -- "$@" --replicaof "$primary" 6379
# The image entrypoint drops root before it starts the server.
exec docker-entrypoint.sh "$@"

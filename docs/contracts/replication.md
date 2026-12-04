# Database replication contract

Each private service database has three copies and fails over without an operator. This contract covers the PostgreSQL databases of Player, Session, Moderation, Discord DMs, and Server Rules, the MongoDB deployments of Applicant, Credential, and University Record, and the chat Redis of Discord DMs. Each service has its own deployment.

`broker-db`, `warehouse-db`, and each cache node have one copy. A cache node holds only copies, as the [cache contract](cache.md) defines. If `broker-db` stops, the Broker accepts no topic event until it returns, and its volume keeps the accepted ones. The warehouse can be loaded again from the sources.

## Guarantees

| Event | PostgreSQL | MongoDB | Chat Redis |
| --- | --- | --- | --- |
| The primary stops cleanly | Writes resume in about 2 seconds | Driver retries hide the election | Writes resume within 10 seconds |
| The primary is killed | Writes resume within 25 seconds | Writes resume within 15 seconds | Writes resume within 10 seconds |
| A standby or secondary is lost | No interruption | No interruption | No interruption |
| One etcd member is lost | No interruption, and a failover still works | Not used | Not used |
| Two etcd members are lost | No interruption while every node is up, and no failover until a majority returns | Not used | Not used |
| Every node restarts | Data is kept, and writes resume after one node leads | Data is kept, and writes resume after an election | Open tickets are lost, and writes resume when the servers run |

An acknowledged PostgreSQL or MongoDB write survives the loss of any one node. The chat Redis keeps no durable data, as [Chat Redis](#chat-redis) explains. A client can see a connection error during a failover, and the service reports it as a failed dependency under its existing rules.

## PostgreSQL

[Patroni](https://patroni.readthedocs.io/) runs beside PostgreSQL on each node. The nodes of one database compete for a leader key in etcd. The holder is the primary. When the key expires, the most current synchronous standby takes it and promotes itself. A returning primary rejoins as a standby, and `pg_rewind` removes the changes that it did not replicate.

The image is `ghcr.io/zalando/spilo-17`. It includes Patroni and PostgreSQL 17 for AMD64 and ARM64. The containers run Patroni directly with the repository's configuration and do not start the image's connection pooler, scheduler, or extensions. Server Rules moves from PostgreSQL 18 to 17, so that one image serves every database.

Three etcd members hold the leader keys of all five databases, each under its own scope. A key changes only when a majority, two of the three members, agrees, so a failover still works with one member lost.

| Setting | Value | Reason |
| --- | --- | --- |
| Nodes for each database | 3 | Two copies remain after one node is lost. |
| `synchronous_mode` | `true` | A commit waits for one standby, so a promotion loses no acknowledged write. With no standby left, the primary continues alone. |
| `failsafe_mode` | `true` | Without an etcd majority, the primary continues while it reaches every other member. Without this setting, every database becomes read-only when etcd loses its majority. |
| `ttl`, `loop_wait`, `retry_timeout` | 20, 3, 3 seconds | 20 seconds is the smallest `ttl` that Patroni accepts. It bounds the time to notice a killed primary. |
| Base backup checkpoint | `fast` | A lazy checkpoint delays a new standby by more than a minute. |
| `max_slot_wal_keep_size` | 512 MB | A standby that stays down cannot fill the primary's disk. |
| `shared_buffers` | 64 MB | The nodes of all databases share one laptop. |

With `synchronous_mode`, a primary that runs alone has one copy of new writes until a standby returns.

The Patroni REST API changes cluster state, so its write endpoints require a password. Replication and superuser passwords come from `.env`. No node publishes a host port. etcd has no authentication and is reachable only on the container network.

### Nodes and volumes

Nodes are declared services named `<database>-1` to `<database>-3`, with one volume each. They are not scaled with `--scale`, because a node needs its own volume and a stable address. A new named volume belongs to root, so the start script corrects its ownership and drops privileges before it starts Patroni.

### Connections

Clients list every node and ask for the primary. There is no proxy.

| Client | Driver | Connection setting |
| --- | --- | --- |
| Player, Session, Moderation | psycopg through SQLAlchemy | `?host=a,b,c&port=5432,5432,5432`. The services try the hosts in parallel for at most 1 second and require a writable one. |
| Discord DMs | asyncpg through SQLAlchemy | `?host=a:5432&host=b:5432&host=c:5432`. The service requires a writable host. |
| Server Rules | JDBC | `jdbc:postgresql://a:5432,b:5432,c:5432/db?targetServerType=primary&connectTimeout=3` |
| ETL | pgx | `postgres://a:5432,b:5432,c:5432/db?target_session_attrs=prefer-standby` |

These settings need no service code. A pool checks a connection before use and replaces one that points to a former primary, which refuses writes.

A frozen node, such as a paused container, does not close its sockets. A standby is promoted within the same 25 seconds, but a client that already waits on the frozen node waits until its own timeout. asyncpg `command_timeout` and JDBC `socketTimeout` end the wait. libpq has no equivalent, so a psycopg call waits until the node returns. The HTTP task timeout still answers the caller.

## MongoDB

Each deployment is a replica set with three data-bearing members and majority writes. An arbiter in place of the third member is not enough. With one data-bearing member lost, a majority write cannot complete, so a failover would not restore writes.

Members of one set share a keyfile from a generated secret in `.local/stack`. A keyfile generated in each container would differ between members. Only the first member creates the replica set and its users, on empty volumes. Applicant and Credential connect as a user that can read and write only their own database. The administrator user of each set creates the replica set and the warehouse role, and runs the checks. The second and third members copy their data when they join. If the volume of the first member is lost while the others keep theirs, an operator must restore the member by hand. Each member has its own volume and a 256 MB cache, and the health check rules of [development](../development.md) apply.

| Client | Connection setting |
| --- | --- |
| Applicant, Credential, University Record | `mongodb://a,b,c/db?replicaSet=rs0&w=majority&retryWrites=true&serverSelectionTimeoutMS=600&connectTimeoutMS=500&heartbeatFrequencyMS=500&waitQueueTimeoutMS=600&socketTimeoutMS=5000` without `directConnection` |
| ETL | The same hosts with `readPreference=secondaryPreferred` |

## Chat Redis

Discord DMs keeps its single-use chat tickets in Redis and sends each committed message to the other replicas over Redis Pub/Sub. PostgreSQL stores every message first, so Redis holds no sole copy. A ticket lives 30 seconds.

`redis-1` to `redis-3` are one primary and two replicas. Three Sentinels, `redis-sentinel-1` to `redis-sentinel-3`, watch the primary under the name `dms`. When the primary does not answer for 2 seconds and two Sentinels agree, they promote a replica and point the other servers at it.

| Setting | Value | Reason |
| --- | --- | --- |
| Servers | 3 | Two copies remain after one server is lost. |
| Sentinels and quorum | 3 and 2 | A promotion needs a majority, so one lost Sentinel cannot block it or start one alone. |
| `down-after-milliseconds` | 2000 | Tickets live 30 seconds, so a short outage matters. A shorter value promoted on scheduling pauses of the laptop. |
| Persistence | None | A ticket outlives no restart that matters, and Pub/Sub keeps nothing. |

Each server asks the Sentinels for the primary when it starts, so a returning former primary joins as a replica. On the first start no Sentinel runs, and `redis-1` is the primary. Each Sentinel keeps its view in its own volume. Servers and Sentinels require `REDIS_PASSWORD` and publish no host port.

Discord DMs lists the Sentinels in `REDIS_SENTINELS` and asks them for the primary on each new connection, so it needs no restart after a promotion. A command can fail while the Sentinels promote. Ticket requests and new sockets then return `503 STORAGE_UNAVAILABLE`, which no breaker counts, as [storage outages](resilience.md#storage-outages) define, and a message sent in that time reaches the other replicas only through REST history. A replica's readiness follows PostgreSQL only, because every replica shares the same Redis.

Redis replication is asynchronous. A ticket written in the last moment before a primary is killed can be lost, and the client then requests a new one.

A Sentinel enters TILT mode for 30 seconds when its clock jumps backwards or it pauses for more than 2 seconds, and in TILT it promotes no replica. On a host whose clock steps back, for example when two time services adjust it, a failover then waits until TILT ends. `redis-cli -p 26379 info sentinel` in a Sentinel container shows `sentinel_tilt:1` while TILT lasts.

## Migrations, health, and registration

- Schema migrations use the same connection settings, so they run on the primary. Replicas of one service start together, so a migration holds its existing lock.
- A service with no reachable primary reports unready. Discovery treats it as an unready instance, not as a removal. A failover must not leave an instance durably removed after the database returns, so services answer `STORAGE_UNAVAILABLE`, as [storage outages](resilience.md#storage-outages) defines.
- The health check of a PostgreSQL node uses the Patroni `readiness` endpoint. It passes for the leader and for a running standby.
- The role script of the [warehouse contract](warehouse.md) runs against the primary. The roles replicate to the standbys.

## Existing volumes

Single-node volumes are not converted. A stack from an earlier release starts with new volumes. To keep data, dump it from the earlier stack and restore it into the new primary.

## Tools that were not chosen

| Tool | Reason |
| --- | --- |
| Streaming replication with manual promotion | Nothing detects a lost primary or prevents two primaries. |
| `pg_auto_failover` | The published image stops at PostgreSQL 15. |
| Stolon | The published images stop at PostgreSQL 15. |
| repmgr | The maintained public image was withdrawn. The legacy copy has had no update since August 2025. |
| A failover manager of our own | Leader election and fencing are the hard part, and Patroni already solves them. |
| Redis Cluster for the chat Redis | Pub/Sub messages then cross every shard, and three primaries with replicas need six servers for one small data set. |

## Measurements

Measured on 2026-11-25 on the demonstration laptop, with a client that inserted ten rows each second and recorded each acknowledgement. Each PostgreSQL failure ran on two nodes, and each MongoDB failure on three.

| Case | Longest interruption | Acknowledged writes lost |
| --- | --- | --- |
| PostgreSQL, `docker compose stop` of the primary | 1.5 s | 0 of 537 |
| PostgreSQL, `docker kill` of the primary | 20.8 s | 0 of 353 |
| PostgreSQL, `docker pause` of the primary, client timeout of 3 s | 22.8 s | 0 of 338 |
| PostgreSQL, `docker kill` of the standby | None | 0 of 536 |
| Single etcd killed, `failsafe_mode` off | 34.6 s, until etcd returned | 0 of 365 |
| Single etcd killed, `failsafe_mode` on | None | 0 of 675 |
| MongoDB, `docker stop` of the primary | None, slowest write 0.5 s | 0 of 395 |
| MongoDB, `docker kill` of the primary | 10.4 s | 0 of 313 |

With three PostgreSQL nodes, all nodes were stopped and then all were killed. The 1,000 rows were present both times, and the database was writable after 4 and 6 seconds.

Idle PostgreSQL nodes used 64 MB for the primary and 50 MB for each standby, and the single etcd node used 17 MB. Fifteen nodes need about 0.85 GB, compared with 0.2 GB for the five single databases. MongoDB members used 90 to 200 MB after load. The four additional members need about 0.5 GB. With the default heartbeat of 2 seconds, one of three killed primaries left majority writes slow for 3 seconds after the election. With `heartbeatIntervalMillis` at 500, none of eight did, so the replica sets use 500. Measured again on 2026-12-03 with three etcd members and a separate replica set for each MongoDB service: each etcd member used 19 to 50 MB, and the nine MongoDB members used 40 to 151 MB.

Measured on 2026-12-04 for the chat Redis with `scripts/check_failover.py redis`: across nine kills of the primary, another server accepted writes after 1.8 to 3.1 seconds, and every killed server rejoined as a replica with both markers. With all three servers stopped, chat negotiation returned `503 REALTIME_UNAVAILABLE`, channels and history returned `200`, Discovery removed no Discord DMs replica, and chat worked again once the servers started. Before the servers had fixed addresses, a restart of all three left the Sentinels with stale addresses, and the next failover promoted no server.

The connection settings were tested with the published Player, Session, Moderation, and Discord DMs images, the JDBC driver of the Server Rules image, and the pgx version of the ETL.

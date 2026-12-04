# Set up development

CPR checks require Git, Python 3, and a shell. Docker is needed only to run service images. Private source checkout is optional.

The [discovery and resilience contract](contracts/resilience.md) defines configuration names and service acceptance cases for replicas and Discovery. The [demonstration guide](demonstration.md) shows how to start, scale, and observe the stack on a prepared laptop.

## Clone CPR

```sh
git clone --no-recurse-submodules --branch dev https://github.com/ChillGuysStudio/student-id-please.git
cd student-id-please
```

## Run public images

Compose sends client REST through the public gateway on `127.0.0.1:8080`, and the gateway sends it to the Message Broker over REST. Service-to-service traffic is typed gRPC on port `50051` of the container network. Every process sets `DISCOVERY_GRPC_URL=http://discovery:50051`, and every Broker caller sets `BROKER_GRPC_URL=http://message-broker:50051`. The gateway's `:8083` listener serves only `/healthz` and has no host port. The `dms-proxy` Caddy container publishes `127.0.0.1:8009` for the chat WebSocket that negotiation returns. Chat frames and database connections do not pass through the gateway or the Broker. Prometheus and Grafana publish `127.0.0.1:9090` and `127.0.0.1:3000`, and no service publishes its metrics port `9464`.

The stack runs one Discovery, one Gateway, and two replicas of each domain service. Domain services scale with `docker compose up -d --no-deps --scale <service>=<count> <service>`, and each replica generates its own instance ID. Discord DMs scales the same way with `--scale discord-dms=N`. Its replicas have no host port, and `dms-proxy` balances chat connections across them. Every service image defaults to `latest` in `compose.yaml`, for example `${PLAYER_IMAGE:-tirppy/student-id-player-service:latest}`. To pin a version, set the matching `*_IMAGE` key in `.env` to `owner/repo:version`, for example `PLAYER_IMAGE=tirppy/student-id-player-service:3.0.0`. An unset or empty key means `latest`. [`releases/services.json`](releases/services.json) lists the released versions. The Compose project is `student-id-please`.

1. Use Python 3 and OpenSSL to generate fresh development keys and configuration:

	```sh
	python3 scripts/setup.py
	```

	The command creates ignored `.env` and `.local/stack/` files without printing credentials. It refuses existing configuration. The generated Player key matches the gateway's pinned public key. Receiver-hop credentials differ from caller credentials. Keys are for local development only.

2. Review the generated `.env`. To pin an image version, add the matching `*_IMAGE` key. The generator also pins the gateway public key and configures receiver-hop credentials through `SERVICE_TOKENS.gateway`. Copy your Discord webhook into `DISCOVERY_DISCORD_WEBHOOK_URL` if you want real alerts. Keep `.env` and `.local/` out of commits.
3. Validate Compose without printing resolved values. `scripts/setup.py` also generates the control tokens that `.env.example` lists:

	```sh
	docker compose config --quiet
	```

4. Pull the public images. `docker compose up` uses the local copies, so run this again to update them:

	```sh
	docker compose pull
	```

5. Start the deployment:

	```sh
	docker compose up -d --wait
	```

6. Seed the University Record reference catalog. Without it, starting a session fails with `409 DEPENDENCY_REJECTED`. Run the command once on a fresh stack:

	```sh
	python3 scripts/seed_university_catalog.py
	```

	The script registers a local seed player, stores its credentials in `.local/stack/seed-admin.json`, grants it admin for the import, and revokes admin afterwards. It prints the number of created, already present, and failed entries. Running it again is safe.

7. Create the read-only roles that the ETL uses. The services must have created their tables, so run the command after the stack is up:

	```sh
	python3 scripts/warehouse_roles.py
	```

	The script reads `WAREHOUSE_READER_PASSWORD` from `.env` and grants the columns of the [warehouse contract](contracts/warehouse.md). Running it again is safe.

8. Inspect container status:

	```sh
	docker compose ps
	```

Docker selects the host's native platform from each published manifest. No AMD64 platform is forced. If the image lacks a
matching platform, its owner must publish that platform rather than rely on
runtime emulation.

Each bind mount ends in `:ro,z`. On an SELinux host such as Fedora, `z` makes Docker relabel the file so containers can read it. Hosts without SELinux ignore the option. Use lowercase `z`, because several services mount the same key files. Promtail is the exception: it reads Docker's own log directory, which must keep its label, so it runs with `security_opt: [label=disable]` instead. On Fedora, run the stack with Docker Engine 25 or later and its Compose plugin, for example Docker's `docker-ce` and `docker-compose-plugin` packages, not Podman. `docker compose version` must report v2.

Java services select their current gateway adapters. Moderation and DMs use `AUTH_MODE=gateway`. Session's peer clients default to gRPC, not mocks. The Message Broker keeps topic events, deliveries, and subscriptions in `broker-db`. It applies its schema at startup.

Every domain service and Gateway has a health check, so `--wait` returns after their APIs answer. The Moderation outbox publisher has none and counts as ready once it runs. Do not dump `docker compose config`, service environments, or unsanitized logs into evidence. Use `docker compose config --quiet`.

The Java services share one set of JVM limits in `compose.yaml`, `x-java-memory`. Without them each JVM sizes its heap for the whole host. The MongoDB servers limit their cache to 256 MB each. Their health checks run every 30 seconds after startup, because each probe starts `mongosh`. `start_interval` needs Docker Engine 25 or later.

The PostgreSQL and MongoDB databases of the private services have three copies each, as the [replication contract](contracts/replication.md) defines. The volumes of an earlier release hold one copy and are not converted. An earlier `.env` lacks the newer passwords, settings, and replica set keys: `python3 scripts/setup.py --add-missing` adds them and changes no existing value. Use a fresh clone for the volumes. To keep data, dump it from the earlier stack and restore it into the new primary.

Run `docker compose down` to stop the stack and keep its data. Add `--volumes` only for a disposable project whose stored data you intend to delete.

## Scale and observe the stack

The [demonstration guide](demonstration.md#scale-a-service) shows how to scale a service, follow its logs, stop one replica, and scale it back. The [guided demo](../postman/GUIDED-DEMO.md) runs the public HTTP flows through Postman or Newman.

## Install CPR hooks

Python 3 and Git are required. Run:

```sh
sh scripts/install-hooks.sh
```

The installer sets this clone's `core.hooksPath` to `.githooks`. If you already use another hook directory, inspect it before running the installer with `--force`.

Run the local repository checks with the commands below. They test CPR workflow tools, not service code or APIs.

```sh
PYTHONDONTWRITEBYTECODE=1 python3 -m unittest discover -s tests -v
python3 .github/scripts/check_docs.py
```

To check the commits on your task branch, fetch CPR without submodules, then run:

```sh
git fetch --no-recurse-submodules origin dev
python3 .github/scripts/check_commits.py origin/dev HEAD
```

## Check out your two services

Replace `PROFILE` with `andrei`, `adrian`, `alexei`, or `alexandru` from the [team table](../README.md#team-and-services):

```sh
python3 scripts/services.py init PROFILE
```

The profile settings are stored in this clone's `.git/config`. They do not change other clones, `.gitmodules`, or CPR's recorded service commits. People using the same clone share these settings.

The command disables recursive Git operations, marks other submodules inactive, and checks out only your two services at the commits recorded by CPR. It does not contact the other private repositories or delete their existing checkouts.

To make those two local checkouts match updated CPR pins, run:

```sh
python3 scripts/services.py update PROFILE
```

The command refuses dirty service worktrees. It also refuses to detach a service task branch when the requested pin differs. Finish that work or switch the service to a detached checkout before updating.

Read each private repository's own workflow before starting implementation work. CPR submodules normally have detached HEADs. Do not assume a CPR branch also creates a service branch.

For a manual update, specify both paths and omit `--recursive`:

```sh
git -c submodule.recurse=false -c fetch.recurseSubmodules=false submodule update --init -- moderation-service discord-dms-service
```

Avoid bare `git submodule update --init`, recursive cloning, and `--remote` updates. An ordinary CPR fetch or pull must not require access to every service.

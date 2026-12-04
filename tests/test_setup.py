"""Check generated adapter configuration without Docker or private service checkouts."""
import importlib.util
import json
import re
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("setup", ROOT / "scripts/setup.py")
setup = importlib.util.module_from_spec(spec)
spec.loader.exec_module(setup)


def read_env(path):
    return {name: value[1:-1] for name, value in
            (line.split("=", 1) for line in path.read_text().splitlines())}


class SetupTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.keys = patch.object(setup, "rsa_pair", return_value={"keys": [{"kid": "gateway-v1"}]})
        self.keys.start()
        self.addCleanup(self.keys.stop)
        self.openssl = patch.object(setup.shutil, "which", return_value="openssl")
        self.openssl.start()
        self.addCleanup(self.openssl.stop)

    def test_runtime_and_current_receiver_adapters_match(self):
        setup.prepare(self.root, 28080, 18009)
        directory = self.root / ".local/stack"
        runtime = read_env(directory / "gateway.env")
        broker = read_env(directory / "broker.env")
        receivers = json.loads(broker["BROKER_RECEIVERS"])
        credentials = json.loads(broker["BROKER_SERVICE_TOKENS"])
        names = json.loads(broker["BROKER_CALLER_NAMES"])
        self.assertEqual(names, json.loads(runtime["GATEWAY_CALLER_NAMES"]))
        self.assertEqual(names["university_record"], "university_record")
        self.assertEqual(names["discord-dms"], "discord-dms")
        self.assertEqual(json.loads(runtime["GATEWAY_RECEIVERS"]),
                         {owner: {"Target": value["Target"], "Audience": value["Audience"]}
                          for owner, value in receivers.items()})
        self.assertEqual(set(receivers), set(setup.OWNERS))
        self.assertEqual(runtime["GATEWAY_BROKER_URL"], "http://message-broker:8080")
        self.assertEqual(runtime["BROKER_GRPC_URL"], "http://message-broker:50051")
        self.assertEqual(runtime["GATEWAY_BROKER_TOKEN"], broker["BROKER_GATEWAY_TOKEN"])
        for name in ("GATEWAY_SERVICE_TOKENS", "GATEWAY_EXTERNAL_WS_URL", "GATEWAY_PLAYER_URL", "GATEWAY_DMS_URL"):
            self.assertNotIn(name, runtime)
        self.assertEqual((broker["BROKER_SIGNING_KEY_FILE"], broker["BROKER_KEY_ID"]),
                         ("/keys/broker-private.pem", "broker-v1"))
        self.assertEqual((broker["BROKER_GATEWAY_PUBLIC_KEY_FILE"], broker["BROKER_GATEWAY_KEY_ID"]),
                         ("/keys/gateway-public.pem", "gateway-v1"))
        config = read_env(self.root / ".env")
        controls = [config[f"{name}_CONTROL_TOKEN"] for name in setup.CONTROL_NAMES]
        all_tokens = (list(credentials.values()) + [value["HopToken"] for value in receivers.values()] +
                      [broker["BROKER_GATEWAY_TOKEN"]] + controls)
        self.assertEqual(len(all_tokens), len(set(all_tokens)))
        self.assertTrue(all(len(token) >= 43 for token in all_tokens))
        for variable, caller in setup.CALLER_VARIABLES.items():
            self.assertEqual(config[variable], credentials[caller])
        for owner in setup.OWNERS:
            settings = read_env(directory / f"{owner}.env")
            self.assertEqual(settings["AUTH_MODE"], "gateway")
            self.assertEqual(settings["BROKER_HOP_TOKEN"], receivers[owner]["HopToken"])
            self.assertEqual(settings["BROKER_KEY_ID"], "broker-v1")
            self.assertEqual(settings["BROKER_ASSERTION_ISSUER"], "student-id-broker")
            self.assertNotIn("BROKER_URL", settings)
            for name in ("GATEWAY_HOP_TOKEN", "GATEWAY_RULES_RECEIVER_TOKEN", "SERVICE_TOKENS", "GATEWAY_URL",
                         "GATEWAY_SERVICE_TOKEN", "GATEWAY_INTERNAL_URL", "GATEWAY_CALLER_TOKEN",
                         "INTERNAL_GATEWAY_URL", "RULES_SERVICE_TOKEN"):
                self.assertNotIn(name, settings)
            if owner in ("applicant", "credential"):
                self.assertEqual(json.loads(settings["GATEWAY_JWKS_JSON"])["keys"][0]["kid"], "gateway-v1")
                self.assertIn("BROKER_JWKS_JSON", settings)
                self.assertNotIn("BROKER_PUBLIC_KEY_FILE", settings)
            else:
                self.assertEqual(settings["BROKER_PUBLIC_KEY_FILE"], "/keys/broker-public.pem")
            if owner in ("player", "moderation", "discord-dms"):
                self.assertNotIn("BROKER_SERVICE_TOKEN", settings)
            else:
                self.assertEqual(settings["BROKER_GRPC_URL"], "http://message-broker:50051")
                self.assertEqual(settings["BROKER_SERVICE_TOKEN"], credentials[names[owner]])
            if owner in ("player", "session"):
                self.assertEqual(settings["GATEWAY_ASSERTION_AUDIENCE"], receivers[owner]["Audience"])
                self.assertEqual(settings["GATEWAY_ASSERTION_ISSUER"], "student-id-gateway")
                self.assertEqual(settings["MAX_CONCURRENT_TASKS"], "100")
                self.assertEqual(settings["TASK_TIMEOUT_SECONDS"], "30")
                self.assertNotIn("GATEWAY_JWKS_URL", settings)
                self.assertNotIn("PLAYER_JWKS_URL", settings)
                if owner == "session":
                    self.assertEqual(settings["JWT_PUBLIC_KEY_PATH"], "/keys/player-public.pem")
                continue
            self.assertEqual(settings["GATEWAY_AUDIENCE"], receivers[owner]["Audience"])
        self.assertFalse([name for name in config if name.endswith("_IMAGE")])
        self.assertFalse([name for name in config if "INSTANCE_ID" in name or "REPLICA" in name])
        self.assertNotIn("COMPOSE_FILE", config)
        self.assertEqual(config["DMS_PORT"], "18009")
        self.assertNotIn("DMS_PORT_2", config)
        self.assertFalse((self.root / "compose.replicas.yaml").exists())
        self.assertEqual(config["DISCOVERY_DISCORD_WEBHOOK_URL"], "")
        self.assertGreaterEqual(len(config["BROKER_DB_PASSWORD"]), 43)
        self.assertFalse([name for name in config if "RABBITMQ" in name or name.endswith("_BROKER_PASSWORD")])
        self.assertNotIn("PLAYER_VERSION", config)
        self.assertEqual(config["TRANSACTION_MODE"], "saga")
        self.assertEqual((self.root / ".env").stat().st_mode & 0o777, 0o600)
        self.assertEqual(directory.stat().st_mode & 0o777, 0o700)

    def test_existing_configuration_is_never_overwritten(self):
        (self.root / ".env").write_text("existing development file")
        with self.assertRaisesRegex(ValueError, "unchanged"):
            setup.prepare(self.root)
        self.assertEqual((self.root / ".env").read_text(), "existing development file")
        self.assertFalse((self.root / ".local").exists())

    def test_add_missing_completes_an_earlier_configuration(self):
        setup.prepare(self.root)
        env = self.root / ".env"
        lines = env.read_text().splitlines()
        kept = [line for line in lines if not line.startswith(("WAREHOUSE_READER_PASSWORD=", "TRANSACTION_MODE="))]
        env.write_text("\n".join(kept))
        (self.root / ".local/stack/mongo-credential.key").unlink()
        before = read_env(env)
        names, keys = setup.add_missing(self.root)
        self.assertEqual(names, ["TRANSACTION_MODE", "WAREHOUSE_READER_PASSWORD"])
        self.assertEqual(keys, ["mongo-credential.key"])
        after = read_env(env)
        self.assertEqual({k: after[k] for k in before}, before)
        self.assertEqual(after["TRANSACTION_MODE"], "saga")
        self.assertGreater(len(after["WAREHOUSE_READER_PASSWORD"]), 30)
        self.assertEqual(setup.add_missing(self.root), ([], []))

    def test_add_missing_needs_an_existing_configuration(self):
        with self.assertRaisesRegex(ValueError, "No configuration"):
            setup.add_missing(self.root)
        self.assertFalse((self.root / ".env").exists())

    def test_invalid_ports_create_nothing(self):
        for ports in ((8080, 8080), (0, 8009), (8080, 70000), (70000, 8009)):
            with self.assertRaises(ValueError):
                setup.prepare(self.root, *ports)
            self.assertFalse((self.root / ".env").exists())

    def test_compose_images_default_to_latest(self):
        compose = (ROOT / "compose.yaml").read_text()
        self.assertNotIn("_IMAGE:?", compose)
        self.assertEqual(len(re.findall(r"image: \$\{[A-Z_]+_IMAGE:-[a-z0-9._-]+/[a-z0-9._-]+:latest\}", compose)), 13)

    def test_bind_mounts_carry_the_shared_selinux_label(self):
        # On SELinux hosts such as Fedora, a bind mount without `z` is unreadable inside the container.
        # `Z` would give each file a private label, but the key files are shared by several services.
        mounts = re.findall(r"^\s+- (\./\S+)$", (ROOT / "compose.yaml").read_text(), re.MULTILINE)
        self.assertTrue(mounts)
        for mount in mounts:
            options = mount.rsplit(":", 1)[1].split(",")
            self.assertIn("z", options, mount)
            self.assertNotIn("Z", options, mount)

    def test_compose_exposes_only_public_gateway_and_chat_proxy(self):
        compose = (ROOT / "compose.yaml").read_text()
        self.assertEqual(compose.count("    ports:\n"), 4)
        self.assertIn("      - '127.0.0.1:${GATEWAY_PORT:-8080}:8080'\n", compose)
        self.assertIn("      - '127.0.0.1:${DMS_PORT:-8009}:8009'\n", compose)
        self.assertNotIn("http://session:8002", compose)
        self.assertNotIn("http://player:8001", compose)
        self.assertNotIn("EXTERNAL_SERVICES_MODE: mock", compose)
        self.assertNotIn("PLAYER_JWKS_URL:", compose)
        self.assertNotIn("OUTGOING_SERVICE_TOKEN:", compose)
        self.assertNotIn("GATEWAY_URL:", compose)
        for name in ("GATEWAY_INTERNAL_URL", "INTERNAL_GATEWAY_URL", "PLAYER_URL:", "RULES_URL:"):
            self.assertNotIn(name, compose)
        self.assertIn("INSTANCE_HTTP_URL: http://gateway:8083", compose)
        self.assertIn("INSTANCE_HTTP_URL: http://message-broker:8080", compose)
        self.assertNotIn("BROKER_URL:", compose)
        self.assertEqual(compose.count("BROKER_GRPC_URL: http://message-broker:50051"), 4)
        self.assertIn("  DISCOVERY_GRPC_URL: http://discovery:50051\n", compose)
        for name in ("DISCOVERY_URL", "INSTANCE_WS_URL", "SESSION_URL:", "UNIVERSITY_URL:", "PLAYER_MODE:",
                     "EXTERNAL_SERVICES_MODE:", "DMS_PORT_2"):
            self.assertNotIn(name, compose)
        self.assertIn("player-public.pem:/keys/player-public.pem:ro", compose)
        self.assertNotIn("player-public-key:", compose)
        self.assertIn("SPRING_PROFILES_ACTIVE: gateway", compose)
        self.assertIn("broker-public.pem:/keys/broker-public.pem:ro", compose)
        self.assertNotIn("slot", compose)
        self.assertNotIn("pull_policy", compose)
        self.assertNotIn("INSTANCE_ID", compose)
        self.assertEqual(compose.count("INSTANCE_HTTP_URL"), 2)

    def test_events_use_the_broker_and_its_database(self):
        compose = (ROOT / "compose.yaml").read_text()
        for name in ("rabbitmq", "RABBITMQ", "BROKER_PRODUCERS", "_BROKER_PASSWORD", "broker-data:", "start_broker"):
            self.assertNotIn(name, compose)
        self.assertFalse((ROOT / "scripts/start_broker.sh").exists())
        self.assertIn("\n  broker-db:\n    image: postgres:17-alpine\n", compose)
        self.assertIn("      - broker-db-data:/var/lib/postgresql/data\n", compose)
        self.assertIn("BROKER_DATABASE_URL: postgres://broker:${BROKER_DB_PASSWORD:?", compose)
        self.assertRegex(compose, r"\n  moderation-publisher:\n(    .*\n)*      BROKER_SERVICE_TOKEN: "
                         r"\$\{MODERATION_SERVICE_TOKEN:\?")

    def test_domain_services_scale_natively(self):
        compose = (ROOT / "compose.yaml").read_text()
        for service in ("player", "session", "applicant", "credential", "university-record", "server-rules",
                        "moderation", "discord-dms"):
            self.assertRegex(compose, rf"\n  {service}:\n    deploy:\n      replicas: 2\n", service)
        self.assertEqual(compose.count("replicas: 2"), 8)
        self.assertIn("GATEWAY_CHAT_WS_URL: ws://localhost:${DMS_PORT:-8009}", compose)

    def test_session_selects_the_transaction_mode_and_postgres_can_prepare(self):
        compose = (ROOT / "compose.yaml").read_text()
        session = re.split(r"\n  [a-z0-9-]+:\n", compose.split("\n  session:\n", 1)[1], maxsplit=1)[0]
        self.assertIn("      TRANSACTION_MODE: ${TRANSACTION_MODE:-saga}\n", session)
        # Only Session reads the mode. The Broker and every participant serve both protocols.
        self.assertEqual(len(re.findall(r"^ +TRANSACTION_MODE:", compose, re.MULTILINE)), 1)
        self.assertIn("\nTRANSACTION_MODE=saga\n", (ROOT / ".env.example").read_text())
        # Two-phase commit prepares transactions in Session and Player, which PostgreSQL refuses at its default of 0.
        config = (ROOT / "config/patroni/patroni.yml").read_text()
        self.assertRegex(config, r"\n        max_prepared_transactions: 100\n")

    def test_replicated_databases_have_three_patroni_nodes(self):
        compose = (ROOT / "compose.yaml").read_text()
        roles = (ROOT / "scripts/warehouse_roles.py").read_text()
        for name in ("player-db", "session-db", "moderation-db", "dms-db", "rules-db"):
            for node in (f"{name}-1", f"{name}-2", f"{name}-3"):
                block = compose.split(f"\n  {node}:\n", 1)[1].split("/home/postgres/pgdata\n", 1)[0]
                self.assertIn(f"    <<: *{name}\n    hostname: {node}\n", block)
                self.assertNotIn("ports:", block)
            self.assertNotIn(f"\n  {name}:\n", compose)
            self.assertIn(f'    "{name}": (', roles)
        config = (ROOT / "config/patroni/patroni.yml").read_text()
        for setting in ("synchronous_mode: true", "failsafe_mode: true", "ttl: 20"):
            self.assertIn(setting, config)
        for script in ("start.sh", "post_bootstrap.sh"):
            self.assertTrue((ROOT / "config/patroni" / script).stat().st_mode & 0o111, script)

    def test_etcd_has_three_members_in_one_cluster(self):
        compose = (ROOT / "compose.yaml").read_text()
        cluster = "--initial-cluster=etcd-1=http://etcd-1:2380,etcd-2=http://etcd-2:2380,etcd-3=http://etcd-3:2380\n"
        for n in (1, 2, 3):
            block = compose.split(f"\n  etcd-{n}:\n", 1)[1].split(":/data\n", 1)[0]
            self.assertIn("    <<: *etcd\n", block)
            self.assertIn(f"--name=etcd-{n}\n", block)
            self.assertIn(f"--advertise-client-urls=http://etcd-{n}:2379\n", block)
            self.assertIn(cluster, block)
            self.assertIn(f"etcd-data-{n}", block)
            self.assertNotIn("ports:", block)
        self.assertNotIn("\n  etcd:\n", compose)
        patroni = compose.split("x-patroni: &patroni\n", 1)[1].split("\nx-player-db:", 1)[0]
        self.assertIn("  PATRONI_ETCD3_HOSTS: etcd-1:2379,etcd-2:2379,etcd-3:2379\n", patroni)
        for n in (1, 2, 3):
            self.assertIn(f"    etcd-{n}:\n      condition: service_healthy\n", patroni)

    def test_chat_redis_has_three_servers_and_three_sentinels(self):
        compose = (ROOT / "compose.yaml").read_text()
        self.assertNotIn("\n  redis:\n", compose)
        for n in (1, 2, 3):
            server = compose.split(f"\n  redis-{n}:\n", 1)[1].split("\n  redis-", 1)[0]
            self.assertIn("    <<: *chat-redis\n", server)
            self.assertIn(f"    hostname: redis-{n}", server)
            block = compose.split(f"\n  redis-sentinel-{n}:\n", 1)[1].split("-data-", 1)[0]
            self.assertIn("    <<: *redis-sentinel\n", block)
            self.assertIn(f"    hostname: redis-sentinel-{n}\n", block)
            self.assertIn(f"redis-sentinel-data-{n}:\n", compose.split("\nvolumes:\n", 1)[1])
        self.assertNotIn("ports:", compose.split("x-chat-redis: &chat-redis\n", 1)[1].split("\n\n", 1)[0])
        sentinel = (ROOT / "config/redis/sentinel.sh").read_text()
        self.assertIn("sentinel monitor dms redis-1 6379 2\n", sentinel)
        self.assertIn("requirepass $REDIS_PASSWORD\n", sentinel)
        dms = compose.split("\n  discord-dms:\n", 1)[1].split("\n  dms-proxy:\n", 1)[0]
        self.assertIn("REDIS_SENTINELS: redis-sentinel-1:26379,redis-sentinel-2:26379,redis-sentinel-3:26379\n", dms)
        self.assertIn("REDIS_MASTER_NAME: dms\n", dms)
        self.assertNotIn("REDIS_URL", dms)
        for n in (1, 2, 3):
            self.assertIn(f"      redis-sentinel-{n}:\n        condition: service_healthy\n", dms)

    def test_mongodb_members_know_the_warehouse_reader_password(self):
        compose = (ROOT / "compose.yaml").read_text()
        for name in ("applicant", "credential", "university"):
            anchor = compose.split(f"\nx-{name}-mongodb: &{name}-mongodb\n", 1)[1].split("\nx-", 1)[0]
            self.assertIn("WAREHOUSE_READER_PASSWORD: ${WAREHOUSE_READER_PASSWORD:?", anchor)

    def test_etl_runs_every_minute(self):
        compose = (ROOT / "compose.yaml").read_text()
        self.assertIn("      ETL_INTERVAL: ${ETL_INTERVAL:-1m}\n", compose)

    def test_java_services_and_mongodb_have_memory_limits(self):
        compose = (ROOT / "compose.yaml").read_text()
        self.assertIn("-Xmx128m", compose.split("x-java-memory: &java-memory\n", 1)[1].split("\n\n", 1)[0])
        for name in ("applicant", "credential", "university-record", "server-rules"):
            block = compose.split(f"\n  {name}:\n", 1)[1].split("\n    healthcheck:\n", 1)[0]
            self.assertIn("      <<: [*registration, *java-memory, *cache]\n", block, name)
        self.assertEqual(compose.count("--wiredTigerCacheSizeGB, '0.25'"), 1)
        self.assertEqual(compose.count("  start_interval: 3s\n"), 1)

    def test_cache_is_bounded_private_and_separate(self):
        compose = (ROOT / "compose.yaml").read_text()
        self.assertIn("\n  cache-2:\n", compose)
        self.assertIn("\n  cache-3:\n", compose)
        block = compose.split("\n  cache-1:\n", 1)[1].split("\n  redis-1:\n", 1)[0]
        for setting in ("--maxmemory, 48mb", "--maxmemory-policy, allkeys-lru", "--save, ''", "--appendonly, 'no'", "--requirepass"):
            self.assertIn(setting, block)
        self.assertNotIn("ports:", block)
        self.assertNotIn("volumes:", block)
        self.assertEqual(compose.count("*cache]"), 8)
        self.assertIn("  CACHE_NODES: cache-1:6379,cache-2:6379,cache-3:6379\n", compose)
        for name in ("cache-2", "cache-3"):
            node = re.split(r"\n  [a-z]", compose.split(f"\n  {name}:\n", 1)[1], maxsplit=1)[0]
            self.assertIn("--maxmemory, 48mb", node)
        self.assertNotIn("cache-1", compose.split("\n  redis-1:\n", 1)[1].split("\n  applicant-mongodb-1:\n", 1)[0])

    def test_mongodb_replica_sets_have_three_members_and_one_key(self):
        compose = (ROOT / "compose.yaml").read_text()
        for name, key in (("applicant-mongodb", "mongo-applicant.key"), ("credential-mongodb", "mongo-credential.key"),
                          ("university-mongodb", "mongo-university.key")):
            for member in (f"{name}-1", f"{name}-2", f"{name}-3"):
                block = compose.split(f"\n  {member}:\n", 1)[1].split(":/data/db\n", 1)[0]
                self.assertIn(f"    <<: *{name}\n    hostname: {member}\n", block)
                self.assertIn(f"./.local/stack/{key}:/run/replica-set.key:ro,z", block)
                self.assertNotIn("ports:", block)
                self.assertEqual("MONGO_INITDB_ROOT_USERNAME" in block, member.endswith("-1"), member)
            self.assertNotIn(f"\n  {name}:\n", compose)
        self.assertNotIn("directConnection", compose)
        self.assertEqual(compose.count("MONGO_INITDB_ROOT_USERNAME:"), 3)
        setup.prepare(self.root)
        keys = [(self.root / ".local/stack" / key).read_text()
                for key in ("mongo-applicant.key", "mongo-credential.key", "mongo-university.key")]
        self.assertEqual(len(set(keys)), 3)
        for key in keys:
            self.assertRegex(key, r"^[A-Za-z0-9+/]{6,1024}\n$")

    def test_monitoring_services_bind_to_localhost_and_publish_no_metrics_port(self):
        compose = (ROOT / "compose.yaml").read_text()
        self.assertRegex(compose, r"\n  prometheus:\n(    .*\n|      .*\n)*    image: prom/prometheus:v3\.1\.0\n")
        self.assertRegex(compose, r"\n  grafana:\n(    .*\n|      .*\n)*    image: grafana/grafana:11\.4\.0\n")
        self.assertIn("      - '127.0.0.1:${PROMETHEUS_PORT:-9090}:9090'\n", compose)
        self.assertIn("      - '127.0.0.1:${GRAFANA_PORT:-3000}:3000'\n", compose)
        self.assertNotIn("9464:", compose.replace("':9464'", ""))
        self.assertEqual(compose.count("METRICS_ADDRESS: ':9464'"), 2)
        self.assertIn("      GF_AUTH_ANONYMOUS_ENABLED: 'false'\n", compose)
        self.assertIn("      GF_SECURITY_ADMIN_PASSWORD: ${GRAFANA_ADMIN_PASSWORD:?", compose)
        self.assertIn("--storage.tsdb.retention.time=2d", compose)
        self.assertIn("  prometheus-data:\n", compose)
        self.assertNotIn("grafana-data", compose)
        self.assertEqual(compose.count('"prometheus":"${PROMETHEUS_CONTROL_TOKEN:?'), 1)
        discovery = compose.split("\n  discovery:\n", 1)[1].split("\n  etcd-1:", 1)[0]
        self.assertIn('"prometheus":"${PROMETHEUS_CONTROL_TOKEN:?', discovery)
        registration = compose.split("\nservices:", 1)[0]
        self.assertNotIn("PROMETHEUS_CONTROL_TOKEN", registration)

    def test_prometheus_and_grafana_configuration_follow_the_contract(self):
        prometheus = (ROOT / "config/prometheus/prometheus.yml").read_text()
        self.assertIn("url: http://discovery:8081/sd/v1/targets", prometheus)
        self.assertIn("files: [/etc/prometheus/control-token]", prometheus)
        self.assertIn("scrape_interval: 5s", prometheus)
        self.assertNotIn("relabel", prometheus)
        datasource = (ROOT / "config/grafana/provisioning/datasources/prometheus.yaml").read_text()
        self.assertIn("uid: prometheus", datasource)
        self.assertIn("url: http://prometheus:9090", datasource)
        self.assertIn("allowUiUpdates: false", (ROOT / "config/grafana/provisioning/dashboards/student-id.yaml").read_text())
        for name, uid, panels in (("services", "student-id-services", 10), ("broker", "student-id-broker", 15)):
            dashboard = json.loads((ROOT / f"config/grafana/dashboards/{name}.json").read_text())
            self.assertEqual(dashboard["uid"], uid)
            self.assertEqual(len(dashboard["panels"]), panels)
            self.assertEqual(dashboard["templating"]["list"][0]["definition"],
                             "label_values(student_id_requests_total, service)")
            for panel in dashboard["panels"]:
                self.assertEqual(panel["datasource"]["uid"], "prometheus")
                self.assertTrue(all(target["expr"] for target in panel["targets"]))

    def test_log_collection_is_read_only_bounded_and_unpublished(self):
        compose = (ROOT / "compose.yaml").read_text()
        self.assertRegex(compose, r"\n  loki:\n(    .*\n|      .*\n)*    image: grafana/loki:3\.3\.2\n")
        self.assertRegex(compose, r"\n  promtail:\n(    .*\n|      .*\n)*    image: grafana/promtail:3\.3\.2\n")
        loki = compose.split("\n  loki:\n", 1)[1].split("\n  promtail:\n", 1)[0]
        promtail = compose.split("\n  promtail:\n", 1)[1].split("\n  grafana:\n", 1)[0]
        self.assertNotIn("ports:", loki)
        self.assertNotIn("ports:", promtail)
        self.assertIn(":/var/lib/docker/containers:ro\n", promtail)
        # SELinux hosts: no relabel of Docker's log directory, so Promtail runs unlabeled.
        self.assertIn("    security_opt: [label=disable]\n", promtail)
        self.assertEqual(compose.count("label=disable"), 1)
        self.assertNotIn("docker.sock", compose)
        self.assertIn("  loki-data:\n", compose)
        self.assertIn("retention_period: 72h", (ROOT / "config/loki/loki.yml").read_text())
        promtail_config = (ROOT / "config/promtail/promtail.yml").read_text()
        self.assertIn("/var/lib/docker/containers/*/*-json.log", promtail_config)
        self.assertIn("url: http://loki:3100/loki/api/v1/push", promtail_config)
        self.assertEqual(re.findall(r"labels:\n((?:          \w+:\n)+)", promtail_config)[0].split(), ["service:", "level:"])
        datasource = (ROOT / "config/grafana/provisioning/datasources/loki.yaml").read_text()
        self.assertIn("uid: loki", datasource)
        self.assertIn("url: http://loki:3100", datasource)
        dashboard = json.loads((ROOT / "config/grafana/dashboards/logs.json").read_text())
        self.assertEqual(dashboard["uid"], "student-id-logs")
        self.assertEqual([variable["name"] for variable in dashboard["templating"]["list"]], ["service", "level", "search", "request_id"])
        self.assertEqual([panel["type"] for panel in dashboard["panels"]], ["timeseries", "logs", "logs", "logs"])
        for panel in dashboard["panels"]:
            self.assertEqual(panel["datasource"]["uid"], "loki")
            self.assertTrue(all(target["expr"] for target in panel["targets"]))

    def test_monitoring_secrets_are_generated_and_the_token_file_is_readable(self):
        setup.prepare(self.root)
        config = read_env(self.root / ".env")
        self.assertGreaterEqual(len(config["GRAFANA_ADMIN_PASSWORD"]), 43)
        token_file = self.root / ".local/stack/prometheus-control-token"
        self.assertEqual(token_file.read_text(), config["PROMETHEUS_CONTROL_TOKEN"])
        self.assertEqual(token_file.stat().st_mode & 0o777, 0o444)
        others = [value for name, value in config.items() if name.endswith("_CONTROL_TOKEN")
                  and name != "PROMETHEUS_CONTROL_TOKEN"]
        self.assertNotIn(config["PROMETHEUS_CONTROL_TOKEN"], others)

    def test_chat_proxy_balances_dms_replicas(self):
        compose = (ROOT / "compose.yaml").read_text()
        self.assertRegex(compose, r"\n  dms-proxy:\n(    .*\n)*    image: caddy:2\.8-alpine\n")
        self.assertIn("./config/dms-proxy.Caddyfile:/etc/caddy/Caddyfile:ro,z", compose)
        self.assertRegex(compose, r"\n  dms-proxy:\n(    .*\n|      .*\n)*    depends_on:\n      discord-dms:\n"
                         r"        condition: service_healthy\n")
        caddyfile = (ROOT / "config/dms-proxy.Caddyfile").read_text()
        self.assertIn("dynamic a discord-dms 8000", caddyfile)
        self.assertIn("lb_policy least_conn", caddyfile)


if __name__ == "__main__":
    unittest.main()

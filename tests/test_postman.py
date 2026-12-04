"""Guard the read-only public and private Discovery health HTTP checks collection."""

import json
import re
from pathlib import Path
import unittest


ROOT = Path(__file__).resolve().parents[1]
COLLECTION = ROOT / "postman/http-checks.postman_collection.json"
ENVIRONMENT = ROOT / "postman/http-checks.postman_environment.json"


class HttpChecksCollectionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.collection = json.loads(COLLECTION.read_text())
        cls.environment = json.loads(ENVIRONMENT.read_text())

    def test_safe_public_folder_contains_only_anonymous_gets(self):
        folders = {folder["name"]: folder["item"] for folder in self.collection["item"]}
        self.assertEqual(set(folders), {"Safe public smoke", "Private Discovery health"})
        public = folders["Safe public smoke"]
        self.assertEqual(len(public), 4)
        for item in public:
            request = item["request"]
            self.assertEqual(request["method"], "GET")
            self.assertTrue(request["url"].startswith("{{gateway_url}}/"))
            self.assertNotIn("header", request)
            self.assertNotIn("body", request)
        self.assertEqual(
            {item["request"]["url"] for item in public},
            {"{{gateway_url}}/healthz", "{{gateway_url}}/internal/v1/status", "{{gateway_url}}/internal/v1/discovery/instances", "{{gateway_url}}/api/v1/players/me"},
        )

    def test_private_folder_reads_only_discovery_health(self):
        # Discovery serves its registry and status over gRPC. Its HTTP listener keeps only /healthz.
        private = self.collection["item"][1]["item"]
        self.assertEqual(len(private), 1)
        request = private[0]["request"]
        self.assertEqual((request["method"], request["url"]), ("GET", "{{discovery_url}}/healthz"))
        self.assertNotIn("header", request)
        self.assertNotIn("body", request)
        self.assertIn("pm.test(", "\n".join(private[0]["event"][0]["script"]["exec"]))
        values = {entry["key"]: entry["value"] for entry in self.environment["values"]}
        self.assertEqual(values, {"gateway_url": "http://127.0.0.1:8080", "discovery_url": "http://discovery:8081"})

GUIDED = ROOT / "postman/guided-demo.postman_collection.json"
GUIDED_ROUTES = {
    ("POST", "/api/v1/players"), ("POST", "/api/v1/auth/login"), ("POST", "/api/v1/auth/refresh"),
    ("POST", "/api/v1/auth/logout"), ("GET", "/.well-known/jwks.json"), ("GET", "/api/v1/players/me"),
    ("PATCH", "/api/v1/players/me"), ("GET", "/api/v1/players/{id}"), ("GET", "/api/v1/friendships"),
    ("POST", "/api/v1/friendships"), ("PUT", "/api/v1/friendships/{id}/acceptance"),
    ("DELETE", "/api/v1/friendships/{id}"), ("POST", "/api/v1/teams"), ("GET", "/api/v1/teams/{id}"),
    ("DELETE", "/api/v1/teams/{id}"), ("POST", "/api/v1/teams/{id}/members"),
    ("DELETE", "/api/v1/teams/{id}/members/{id}"), ("GET", "/api/v1/sessions"), ("POST", "/api/v1/sessions"),
    ("GET", "/api/v1/sessions/{id}"), ("DELETE", "/api/v1/sessions/{id}"),
    ("POST", "/api/v1/sessions/{id}/participants"), ("PUT", "/api/v1/sessions/{id}/roles"),
    ("POST", "/api/v1/sessions/{id}/start"), ("POST", "/api/v1/sessions/{id}/cases"),
    ("GET", "/api/v1/sessions/{id}/cases/{id}/status"), ("POST", "/api/v1/sessions/{id}/end"),
    ("GET", "/api/v1/admin/logs"), ("GET", "/api/v1/admin/broker/topics"), ("GET", "/api/v1/admin/broker/dead-letters"),
    ("GET", "/api/v1/admin/broker/sagas"),
}
CONTRACTS = ROOT / "docs/contracts"


class GuidedDemoCollectionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.items = [item for folder in json.loads(GUIDED.read_text())["item"] for item in folder["item"]]

    def test_requests_are_numbered_in_order(self):
        self.assertEqual([item["name"][:2] for item in self.items], [f"{n:02d}" for n in range(1, len(self.items) + 1)])
        self.assertTrue(self.items[27]["name"].startswith("28 ") and self.items[28]["name"].startswith("29 "))

    def test_mutations_carry_idempotency_keys_and_every_request_asserts(self):
        for item in self.items:
            with self.subTest(request=item["name"]):
                request = item["request"]
                headers = {header["key"]: header["value"] for header in request["header"]}
                if request["method"] != "GET":
                    self.assertEqual(headers.get("Idempotency-Key"), "{{request_key}}")
                tests = "\n".join("\n".join(e["script"]["exec"]) for e in item["event"] if e["listen"] == "test")
                self.assertIn("pm.test(", tests)

    def test_player_session_and_admin_routes_are_covered(self):
        covered = {route(item["request"]) for item in self.items}
        self.assertEqual(GUIDED_ROUTES - covered, set())

    def script(self, item, listen="test"):
        return "\n".join("\n".join(e["script"]["exec"]) for e in item["event"] if e["listen"] == listen)

    def statuses(self, item):
        status = re.search(r"pm\.expect\(pm\.response\.code\)\.to\.(?:equal\((\d{3})\)|be\.oneOf\(\[([\d, ]+)\]\))", self.script(item))
        return set(re.findall(r"\d{3}", status.group(1) or status.group(2)))

    def test_end_shift_accepts_a_running_saga_and_waits_for_ended(self):
        end = next(i for i, item in enumerate(self.items) if item["name"].startswith("39 "))
        self.assertEqual(route(self.items[end]["request"]), ("POST", "/api/v1/sessions/{id}/end"))
        self.assertEqual(self.statuses(self.items[end]), {"200", "202"})
        poll = self.items[end + 1]
        self.assertEqual(route(poll["request"]), ("GET", "/api/v1/sessions/{id}"))
        self.assertIn('data.status === "ending"', self.script(poll))
        self.assertIn("pm.execution.setNextRequest(pm.info.requestName)", self.script(poll))
        self.assertIn('data.status === "ended"', self.script(poll))

    def test_saga_listing_checks_success_validation_and_denial(self):
        sagas = [item for item in self.items if route(item["request"]) == ("GET", "/api/v1/admin/broker/sagas")]
        statuses = set().union(*(self.statuses(item) for item in sagas))
        self.assertEqual(statuses, {"200", "400", "401", "403"})
        administrator = [item for item in sagas if "Bearer {{admin_token}}" in json.dumps(item["request"]["header"])]
        self.assertTrue(administrator and self.items[-len(administrator):] == administrator)
        queries = {item["request"]["url"].partition("?")[2] for item in administrator}
        for parameter in ("limit=", "cursor=", "flow=", "state="):
            self.assertTrue(any(parameter in query for query in queries), parameter)
        listing = self.script(administrator[0])
        for expected in ("hold-shift", "award-shift", "finish-end", "completed", "last_error_kind", "payload",
                         '"protocol"', '"2pc"', '"committed"', '[1, "session", "end-shift", "done"]'):
            self.assertIn(expected, listing)
        # Pages after the first filter by the final state that the first request found, so both protocols pass.
        self.assertTrue(all("state={{end_shift_state}}" in item["request"]["url"] for item in administrator[1:3]))

    def test_case_start_accepts_a_pending_or_ready_case(self):
        start = next(item for item in self.items if item["name"].startswith("33 "))
        self.assertEqual(route(start["request"]), ("POST", "/api/v1/sessions/{id}/cases"))
        self.assertEqual(self.statuses(start), {"202"})
        self.assertIn('data.state === "pending" || (data.state === "ready"', self.script(start))


def route(request):
    url = request["url"] if isinstance(request["url"], str) else request["url"]["raw"]
    path = re.sub(r"^\{\{[a-z_]+\}\}", "", url).partition("?")[0]
    return request["method"], re.sub(r"\{\{[A-Za-z0-9_]+\}\}", "{id}", path)


def documented_routes():
    """Routes in the API contract and every contract it links, directly or through another contract."""
    seen, pending = set(), [CONTRACTS / "api.md"]
    while pending:
        path = pending.pop().resolve()
        if path in seen or not path.is_file():
            continue
        seen.add(path)
        for link in re.findall(r"\]\(([^)#\s]+\.md)", path.read_text()):
            target = (path.parent / link).resolve()
            if target.parent == CONTRACTS.resolve():
                pending.append(target)
    routes = set()
    for path in seen:
        for method, route_path in re.findall(r"\b(GET|POST|PUT|PATCH|DELETE) (/[^\s`?|<)]*)", path.read_text()):
            routes.add((method, re.sub(r"\{[a-z_]+\}", "{id}", route_path)))
    return routes


class DocumentedRouteTests(unittest.TestCase):
    def requests(self, items):
        for item in items:
            if "item" in item:
                yield from self.requests(item["item"])
            else:
                yield item

    def test_every_collection_request_matches_a_documented_route(self):
        documented = documented_routes()
        for path in sorted((ROOT / "postman").glob("*.json")):
            if path.name.endswith("environment.json"):
                continue
            for item in self.requests(json.loads(path.read_text())["item"]):
                with self.subTest(collection=path.name, request=item["name"]):
                    self.assertIn(route(item["request"]), documented)


SERVICE_COLLECTIONS = sorted((ROOT / "postman").glob("*-service.json"))


class ServiceCollectionTests(unittest.TestCase):
    def requests(self, items):
        for item in items:
            if "item" in item:
                yield from self.requests(item["item"])
            else:
                yield item["request"]

    def test_expected_service_collections_exist(self):
        self.assertEqual(
            [path.name for path in SERVICE_COLLECTIONS],
            [
                "applicant-service.json",
                "credential-service.json",
                "discord-dms-service.json",
                "moderation-service.json",
                "server-rules-service.json",
                "university-record-service.json",
            ],
        )

    def test_collections_use_the_gateway_and_no_lab_names(self):
        for path in SERVICE_COLLECTIONS:
            with self.subTest(collection=path.name):
                text = path.read_text()
                collection = json.loads(text)
                variables = {entry["key"]: entry["value"] for entry in collection["variable"]}
                self.assertEqual(variables["gateway_url"], "http://127.0.0.1:8080")
                self.assertIsNone(re.search(r"\blab[ -]?\d", text, re.IGNORECASE))
                for request in self.requests(collection["item"]):
                    url = request["url"] if isinstance(request["url"], str) else request["url"]["raw"]
                    self.assertTrue(url.startswith("{{gateway_url}}/api/v1/") or url.startswith("{{gateway_url}}/.well-known/"), url)

    def items(self, items):
        for item in items:
            if "item" in item:
                yield from self.items(item["item"])
            else:
                yield item

    def test_collections_assert_success_and_denial_without_stored_tokens(self):
        for path in SERVICE_COLLECTIONS:
            with self.subTest(collection=path.name):
                collection = json.loads(path.read_text())
                for entry in collection["variable"]:
                    if entry["key"].endswith("_token"):
                        self.assertEqual(entry["value"], "", entry["key"])
                shared = any(event["listen"] == "test" for event in collection.get("event", []))
                successes, denials = 0, 0
                for item in self.items(collection["item"]):
                    scripts = "\n".join("\n".join(event["script"]["exec"]) for event in item.get("event", []) if event["listen"] == "test")
                    self.assertTrue(shared or "pm.test(" in scripts, item["name"])
                    self.assertNotIn("Authorization", {header["key"] for header in item["request"].get("header", [])}, item["name"])
                    expected = re.findall(r"have\.status\((\d{3})\)", scripts) or [item["name"][:3]]
                    successes += any(code.startswith("2") for code in expected)
                    denials += any(code in {"401", "403"} for code in expected)
                self.assertGreater(successes, 0)
                self.assertGreater(denials, 0)


class ServiceRunnerTests(unittest.TestCase):
    def test_runner_covers_exactly_the_service_collections(self):
        source = (ROOT / "tools/newman/services.cjs").read_text()
        listed = re.search(r"const SERVICES = \[([^\]]+)\]", source).group(1)
        names = re.findall(r"'([a-z-]+)'", listed)
        self.assertEqual(names, [path.name.removesuffix("-service.json") for path in SERVICE_COLLECTIONS])

    def test_runner_option_and_request_paths_are_documented(self):
        demonstration = (ROOT / "docs/demonstration.md").read_text()
        self.assertIn("./scripts/run_newman.sh --service applicant", demonstration)
        guide = (ROOT / "postman/GUIDED-DEMO.md").read_text()
        self.assertIn("## Follow a request through the services", guide)
        self.assertIn("docker compose logs --no-log-prefix message-broker | grep <request-id>", guide)
        # Every mapped request number exists in the guided collection.
        collection = json.loads(GUIDED.read_text())
        numbers = {item["name"][:2] for folder in collection["item"] for item in folder["item"]}
        table = guide.split("## Follow a request through the services")[1].split("## Newman")[0]
        for line in table.splitlines():
            if line.startswith("| ") and line[2].isdigit():
                for first, last in re.findall(r"(\d\d)(?:\u2013(\d\d))?", line.split("|")[1]):
                    for number in range(int(first), int(last or first) + 1):
                        self.assertIn(f"{number:02d}", numbers)


if __name__ == "__main__":
    unittest.main()

#!/usr/bin/env python3
"""Check that ending a shift and starting a case run as sagas, survive failures, and compensate.

Needs Session in TRANSACTION_MODE=saga, the default. Runs eight cases on the
running stack. Ending a shift: a normal run, a Player outage that delays the
saga, a permanent failure that compensates, a Broker restart mid-saga, and a
repeated step. Starting a case: a normal run, a Credential outage that delays
the saga, and a permanent failure that compensates. Each case uses a new shift
with three players, and prints the saga from the administrator listing. The
check stops and starts containers, so run nothing else that does at the same
time. It prints no credentials. Name cases as arguments to run only those:
normal, player-outage, compensation, broker-restart, repeated-step, case-normal,
case-outage, case-compensation.
"""
import importlib.util
import json
from pathlib import Path
import subprocess
import sys
import time
import uuid

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("seed", ROOT / "scripts/seed_university_catalog.py")
seed = importlib.util.module_from_spec(spec)
spec.loader.exec_module(seed)
BASE = seed.gateway_url()
DATABASES = {"session-db": "session_db", "player-db": "player_db"}
# Where each case service stores its cases: replica set, database, and collection.
CASE_STORES = {"applicant": ("applicant-mongodb", "applicant", "applicant_cases"),
               "credential": ("credential-mongodb", "credential", "credential_cases"),
               "university_record": ("university-mongodb", "university_records", "university_cases")}
ENTRY = "applicant"


def compose(*args, check=True, timeout=120):
    result = subprocess.run(["docker", "compose", *args], cwd=ROOT, capture_output=True, text=True, timeout=timeout)
    if check and result.returncode:
        raise RuntimeError(f"docker compose {args[0]} failed: {result.stderr.strip()[-300:]}")
    return result.stdout


def primary(name):
    for node in (f"{name}-{n}" for n in (1, 2, 3)):
        out = compose("exec", "-T", node, "psql", "-h", "/tmp", "-U", "postgres", "-AtqX", "-c",
                      "SELECT pg_is_in_recovery()", check=False)
        if out.strip() == "f":
            return node
    raise RuntimeError(name + " has no primary")


def sql(name, statement):
    """Run a read on a database primary and return its rows."""
    if name == "broker-db":
        command = ["exec", "-T", "broker-db", "psql", "-U", "broker", "-d", "broker"]
    else:
        command = ["exec", "-T", primary(name), "psql", "-h", "/tmp", "-U", "postgres", "-d", DATABASES[name]]
    out = compose(*command, "-AtqX", "-v", "ON_ERROR_STOP=1", "-c", statement)
    return [line.split("|") for line in out.splitlines() if line]


def until(what, check, limit=90):
    deadline = time.monotonic() + limit
    while time.monotonic() < deadline:
        value = check()
        if value:
            return value
        time.sleep(0.5)
    raise RuntimeError(f"{what} did not happen within {limit} seconds")


def register(label):
    name = "tx" + uuid.uuid4().hex[:12]
    creds = {"username": name, "email": name + "@example.test", "password": uuid.uuid4().hex}
    status, player = seed.call(BASE, "POST", "/api/v1/players", {**creds, "display_name": "Transaction check " + label})
    assert status == 201, f"register: HTTP {status}"
    return player["player_id"], seed.login(BASE, creds)


def ok(name, expected, method, path, body=None, token=None):
    status, result = seed.call(BASE, method, path, body, token)
    assert status == expected, f"{name}: HTTP {status} {result.get('code', '')}"
    return result


def shift():
    """Start a shift with an owner and the two Junior Moderators it needs. Return the owner's token and the session ID."""
    owner, token = register("owner")
    team = ok("team", 201, "POST", "/api/v1/teams", {"name": "Transaction check " + uuid.uuid4().hex[:8]}, token)
    juniors = [register(f"junior {n}") for n in (1, 2)]
    for player_id, junior in juniors:
        friendship = ok("friend request", 201, "POST", "/api/v1/friendships", {"recipient_id": player_id}, token)
        ok("friend acceptance", 200, "PUT", f"/api/v1/friendships/{friendship['friendship_id']}/acceptance", {}, junior)
        ok("team member", 200, "POST", f"/api/v1/teams/{team['team_id']}/members", {"player_id": player_id}, token)
    sid = ok("session", 201, "POST", "/api/v1/sessions", {"team_id": team["team_id"]}, token)["session_id"]
    for _, junior in juniors:
        ok("join", 200, "POST", f"/api/v1/sessions/{sid}/participants", {}, junior)
    kinds = ["enrollment", "outlook_group", "course", "academic_year", "schedule", "fcim_message"]
    ok("permissions", 200, "PUT", f"/api/v1/sessions/{sid}/record-permissions", {"permissions": [
        {"player_id": player_id, "session_id": sid, "record_kinds": kinds[n * 3:n * 3 + 3]}
        for n, (player_id, _) in enumerate(juniors)]}, token)
    assert ok("start", 200, "POST", f"/api/v1/sessions/{sid}/start", {}, token)["status"] == "active"
    return token, sid


def end(token, sid, key):
    return seed.call(BASE, "POST", f"/api/v1/sessions/{sid}/end", {}, token, key)


def saga(sid):
    """Return the saga state and its steps as (operation, state, attempts) from broker-db, newest saga last."""
    rows = sql("broker-db", "SELECT s.saga_id, s.state, st.operation, st.state, st.attempts, st.compensation_attempts "
               "FROM sagas s JOIN saga_steps st USING (saga_id) WHERE s.saga_id IN (SELECT saga_id FROM saga_steps "
               f"WHERE operation = 'award-shift' AND payload->>'session_id' = '{sid}') ORDER BY s.created_at, st.position")
    sagas = {}
    for saga_id, state, operation, step, attempts, compensations in rows:
        sagas.setdefault(saga_id, [state, []])[1].append((operation, step, int(attempts), int(compensations)))
    return list(sagas.values())


def state(sid):
    """Return the latest saga state, the session status, and the shift's ledger rows by kind."""
    sagas = saga(sid)
    status = sql("session-db", f"SELECT status FROM sessions WHERE id = '{sid}'")[0][0]
    rows = sql("player-db", "SELECT kind, count(*) FROM progression_ledger "
               f"WHERE source_id = '{sid}' AND kind IN ('shift', 'shift_reversal') AND saga_id IS NOT NULL GROUP BY kind")
    return (sagas[-1][0] if sagas else None), status, {kind: int(n) for kind, n in rows}


def settled(sid, final):
    return until(final, lambda: (lambda value: value if value[0] == final else None)(state(sid)))


def player_ready():
    """Wait until Player serves requests through the Broker again. A registration reaches Player."""
    def registers():
        name = "sagaready" + uuid.uuid4().hex[:10]
        return seed.call(BASE, "POST", "/api/v1/players", {"username": name, "email": name + "@example.test",
                         "password": uuid.uuid4().hex, "display_name": "Saga check readiness"})[0] == 201
    until("Player ready", registers, 120)


def listing(sid):
    """Return the shift's latest saga from the administrator listing, as one line."""
    saga_id = sql("broker-db", "SELECT saga_id FROM saga_steps WHERE operation = 'award-shift' "
                  f"AND payload->>'session_id' = '{sid}' ORDER BY saga_id")
    return listed("end-shift", {row[0] for row in saga_id})


def listed(flow, wanted):
    """Return the newest listed saga or transaction of `flow` whose ID is in `wanted`, as one line."""
    # After a Broker restart, requests reach Player again a little later than the saga completes.
    player_ready()
    creds = seed.load_credentials(BASE)
    seed.set_admin(creds["player_id"], "--grant")
    try:
        token = seed.login(BASE, creds)
        page = ok("listing", 200, "GET", f"/api/v1/admin/broker/sagas?limit=20&flow={flow}", token=token)
    finally:
        seed.set_admin(creds["player_id"], "--revoke")
    items = [item for item in page["items"] if item["saga_id"] in wanted]
    assert items, "the listing does not show the saga"
    item = items[0]
    steps = " ".join(f"{s['operation']}={s['state']}/{s['attempts']}" + (f"+{s['compensation_attempts']}c" if s["compensation_attempts"] else "")
                     for s in item["steps"])
    cause = item["cause"] and " cause " + ":".join(filter(None, (item["cause"]["kind"], item["cause"].get("code"))))
    return f"{item['protocol']} {item['state']}: {steps}{cause or ''}"


def mode():
    """Session's TRANSACTION_MODE, as Compose passes it."""
    return compose("exec", "-T", "session", "printenv", "TRANSACTION_MODE", check=False).strip() or "saga"


def start_case(token, sid, key, entry=ENTRY):
    return seed.call(BASE, "POST", f"/api/v1/sessions/{sid}/cases", {"entry_service": entry}, token, key)


def case_status(token, sid, case_id):
    status, body = seed.call(BASE, "GET", f"/api/v1/sessions/{sid}/cases/{case_id}/status", token=token)
    return body.get("state") if status == 200 else body.get("code", f"HTTP {status}")


def session_case(case_id):
    """Session's own state of the case, and the state of its accepted attempt."""
    rows = sql("session-db", "SELECT c.state, coalesce(a.status, '') FROM cases c LEFT JOIN accepted_attempts a "
               f"ON a.attempt_id = c.request_id WHERE c.case_id = '{case_id}'")
    return tuple(rows[0]) if rows else None


def case_saga(case_id):
    """The case flow's saga state and its steps as `service:operation=state`, from broker-db."""
    rows = sql("broker-db", "SELECT s.saga_id, s.state, st.service, st.operation, st.state FROM sagas s "
               "JOIN saga_steps st USING (saga_id) WHERE s.saga_id IN (SELECT saga_id FROM saga_steps "
               f"WHERE payload->>'case_id' = '{case_id}') ORDER BY st.position")
    if not rows:
        return None, None, []
    return rows[0][0], rows[0][1], [f"{service}:{operation}={step}" for _, _, service, operation, step in rows]


def stored(case_id):
    """The state of the case in each case service's MongoDB, or None where the service has no document."""
    found = {}
    for service, (replica_set, database, collection) in CASE_STORES.items():
        # Applicant and Credential key a case by its ID as a string, University Record by the UUID.
        script = ("db.getMongo().setReadPref('primaryPreferred'); const d = db.getSiblingDB('%s').%s.findOne("
                  "{_id: {$in: ['%s', UUID('%s')]}}, {state: 1}); print(JSON.stringify(d ? String(d.state) : null))"
                  % (database, collection, case_id, case_id))
        for node in (f"{replica_set}-{n}" for n in (1, 2, 3)):
            result = subprocess.run(["docker", "compose", "exec", "-T", node, "sh", "-c",
                                     'mongosh --quiet -u "$MONGO_ADMIN_USERNAME" -p "$MONGO_ADMIN_PASSWORD" '
                                     "--authenticationDatabase admin --host 127.0.0.1 --file /dev/stdin"],
                                    cwd=ROOT, input=script, capture_output=True, text=True, timeout=60)
            if result.returncode == 0 and result.stdout.strip():
                value = json.loads(result.stdout.strip().splitlines()[-1])
                found[service] = value and value.upper()
                break
        else:
            raise RuntimeError(f"{replica_set} did not answer")
    return found


def service_ready(service):
    """Wait until every container of `service` is running and healthy again."""
    def healthy():
        rows = [json.loads(line) for line in compose("ps", "--format", "json", service).splitlines() if line.strip()]
        return rows and all(row.get("State") == "running" and row.get("Health") in ("", "healthy") for row in rows)
    until(service + " healthy", healthy, 180)


def opened(token, sid):
    """Start another case with a new key once the case services answer again, and wait until it is ready."""
    def started():
        status, body = start_case(token, sid, str(uuid.uuid4()))
        return body if status == 202 else None
    case_id = until("a new case start", started, 120)["case_id"]
    until("the new case ready", lambda: case_status(token, sid, case_id) == "ready")
    return case_id


def paused(containers):
    subprocess.run(["docker", "pause", *containers], check=True, capture_output=True)


def unpaused(containers):
    subprocess.run(["docker", "unpause", *containers], capture_output=True)


def case(title, run):
    started = time.monotonic()
    try:
        detail = run()
    except Exception as failure:  # Report every case, then fail.
        print(f"FAIL  {title}: {failure}", flush=True)
        return False
    finally:
        player_ready()
    print(f"ok    {title} ({time.monotonic() - started:.1f} s)\n      {detail}", flush=True)
    return True


def normal():
    token, sid = shift()
    key = str(uuid.uuid4())
    status, body = end(token, sid, key)
    assert status == 200 and body["status"] == "ended", f"end: HTTP {status}"
    assert state(sid) == ("completed", "ended", {"shift": 3}), state(sid)
    again = end(token, sid, key)
    assert again[0] == 200 and again[1] == body, "a retry with the same key returned another response"
    return "200 ended, 3 award rows, retry returned the same 200. Listing: " + listing(sid)


def player_outage():
    token, sid = shift()
    compose("stop", "player")
    try:
        status, body = end(token, sid, str(uuid.uuid4()))
        during = state(sid)
    finally:
        compose("start", "player")
    assert status == 202 and body["status"] == "ending", f"end: HTTP {status} {body.get('status')}"
    assert during == ("running", "ending", {}), during
    player_ready()
    final = settled(sid, "completed")
    assert final == ("completed", "ended", {"shift": 3}), final
    return "202 ending while Player was stopped, then completed with 3 award rows. Listing: " + listing(sid)


def compensation():
    token, sid = shift()
    owner = sql("session-db", f"SELECT owner_id FROM sessions WHERE id = '{sid}'")[0][0]
    # An earlier award with other values makes Player reject this saga's award for good.
    sql("player-db", "INSERT INTO progression_ledger (id, player_id, kind, source_id, delta) "
        f"VALUES ('{uuid.uuid4()}', '{owner}', 'shift', '{sid}', 7) RETURNING id")
    key = str(uuid.uuid4())
    status, body = end(token, sid, key)
    assert status in (202, 409), f"end: HTTP {status}"
    final = settled(sid, "compensated")
    assert final == ("compensated", "active", {}), final
    again = end(token, sid, key)
    assert (again[0], again[1].get("code")) == (409, "PROGRESSION_REJECTED"), f"retry: HTTP {again[0]} {again[1].get('code')}"
    return (f"end {status}, saga compensated, shift active again, no award rows; the retry returned "
            "409 PROGRESSION_REJECTED. Listing: " + listing(sid))


def broker_restart():
    token, sid = shift()
    containers = compose("ps", "-q", "player").split()
    paused(containers)
    try:
        status, body = end(token, sid, str(uuid.uuid4()))
        during = state(sid)
        compose("stop", "message-broker")
    finally:
        unpaused(containers)
    compose("start", "message-broker")
    assert status == 202 and body["status"] == "ending", f"end: HTTP {status} {body.get('status')}"
    assert during[:2] == ("running", "ending"), during
    final = settled(sid, "completed")
    assert final == ("completed", "ended", {"shift": 3}), final
    steps = saga(sid)[-1][1]
    assert steps[0][2] == 1, f"hold-shift ran again: {steps[0]}"
    return "202 ending, the Broker restarted mid-saga, recovery completed it. Listing: " + listing(sid)


def repeated_step():
    token, sid = shift()
    containers = compose("ps", "-q", "player").split()
    paused(containers)
    try:
        status, _ = end(token, sid, str(uuid.uuid4()))
        # Recovery sends the award again while the first call still waits in the paused Player.
        until("a repeated award", lambda: saga(sid)[-1][1][1][2] >= 2, 30)
    finally:
        unpaused(containers)
    assert status == 202, f"end: HTTP {status}"
    final = settled(sid, "completed")
    assert final == ("completed", "ended", {"shift": 3}), final
    attempts = saga(sid)[-1][1][1][2]
    return f"the award was sent {attempts} times and applied once: 3 award rows. Listing: " + listing(sid)


CASE_STEPS = ["session:hold-case", "applicant:initialize-case", "credential:project-case",
              "university_record:project-case", "session:open-case"]
READY = {"applicant": "READY", "credential": "READY", "university_record": "READY"}
NOWHERE = {"applicant": None, "credential": None, "university_record": None}


def case_normal():
    token, sid = shift()
    key = str(uuid.uuid4())
    status, body = start_case(token, sid, key)
    assert status == 202 and body["state"] in ("pending", "ready"), f"start: HTTP {status} {body.get('code', '')}"
    case_id = body["case_id"]
    until("case ready", lambda: case_status(token, sid, case_id) == "ready")
    saga_id, final, steps = case_saga(case_id)
    assert (final, steps) == ("completed", [step + "=done" for step in CASE_STEPS]), (final, steps)
    assert stored(case_id) == READY, stored(case_id)
    again = start_case(token, sid, key)
    assert again[0] == 202 and again[1]["case_id"] == case_id, f"retry: HTTP {again[0]}"
    return (f"202 {body['state']}, then ready in all three case services; the retry returned the same case. "
            "Listing: " + listed("initialize-case-applicant", {saga_id}))


def case_outage():
    token, sid = shift()
    compose("stop", "credential")
    try:
        status, body = start_case(token, sid, str(uuid.uuid4()))
        case_id = body.get("case_id")
        during = case_saga(case_id)[1:] if case_id else None
        session = session_case(case_id) if case_id else None
    finally:
        compose("start", "credential")
    assert status == 202 and body["state"] == "pending", f"start: HTTP {status} {body.get('state', body.get('code'))}"
    assert during[0] == "running" and "credential:project-case=pending" in during[1], during
    assert session[0] == "pending", session
    service_ready("credential")
    until("case ready", lambda: case_status(token, sid, case_id) == "ready", 180)
    saga_id, final, steps = case_saga(case_id)
    assert final == "completed" and stored(case_id) == READY, (final, stored(case_id))
    return ("202 pending while Credential was stopped, then ready in all three case services. "
            "Listing: " + listed("initialize-case-applicant", {saga_id}))


def case_compensation():
    token, sid = shift()
    containers = compose("ps", "-q", "credential").split()
    paused(containers)
    try:
        key = str(uuid.uuid4())
        status, body = start_case(token, sid, key)
        case_id = body.get("case_id")
        assert status == 202 and case_id, f"start: HTTP {status} {body.get('code', '')}"
        until("Applicant's initialize-case", lambda: "applicant:initialize-case=done" in case_saga(case_id)[2], 30)
        # A failed accepted attempt allows no further case effects, so Credential's project-case is refused for good.
        sql("session-db", "UPDATE accepted_attempts SET status = 'failed' WHERE attempt_id = "
            f"(SELECT request_id FROM cases WHERE case_id = '{case_id}') RETURNING attempt_id")
    finally:
        unpaused(containers)
    until("compensation", lambda: case_saga(case_id)[1] == "compensated", 120)
    saga_id, _, steps = case_saga(case_id)
    assert "applicant:initialize-case=compensated" in steps and "session:hold-case=compensated" in steps, steps
    assert session_case(case_id)[0] == "failed", session_case(case_id)
    assert stored(case_id) == NOWHERE, stored(case_id)
    assert case_status(token, sid, case_id) == "CASE_INITIALIZATION_FAILED"
    again = start_case(token, sid, key)
    assert (again[0], again[1].get("code")) == (409, "CASE_INITIALIZATION_FAILED"), f"retry: HTTP {again[0]}"
    opened(token, sid)
    return ("Credential refused project-case for good, the saga compensated, no case service keeps the case, "
            "the retry returned 409 CASE_INITIALIZATION_FAILED, and a new case started in the free slot. "
            "Listing: " + listed("initialize-case-applicant", {saga_id}))


CASES = {"normal": ("normal run", normal), "player-outage": ("Player outage delays the saga", player_outage),
         "compensation": ("permanent failure compensates", compensation),
         "broker-restart": ("Broker restart mid-saga", broker_restart),
         "repeated-step": ("repeated step", repeated_step),
         "case-normal": ("case start, normal run", case_normal),
         "case-outage": ("case start, Credential outage delays the saga", case_outage),
         "case-compensation": ("case start, permanent failure compensates", case_compensation)}


def main(names):
    """Run the named cases, or all of them, in order."""
    unknown = set(names) - set(CASES)
    if unknown:
        sys.exit("unknown case: " + ", ".join(sorted(unknown)) + ". Cases: " + ", ".join(CASES))
    if mode() != "saga":
        sys.exit(f"Session runs TRANSACTION_MODE={mode()}. Run this check with saga, or run check_transactions.py.")
    results = [case(*CASES[name]) for name in names or CASES]
    sys.exit(0 if all(results) else 1)


if __name__ == "__main__":
    main(sys.argv[1:])

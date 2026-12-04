# Session service

Session owns shift lifecycle, roster, roles, current case references, and aggregate scoring.

## Public image

The image is [`tirppy/student-id-session-service`](https://hub.docker.com/r/tirppy/student-id-session-service/tags). Set `SESSION_IMAGE` in `.env` to pin a version. The default is `latest` in [Compose](../../compose.yaml). The standalone API address is `http://localhost:8002`, not client ingress. In Compose, clients use the gateway.

Source code is in the [private repository](https://github.com/Tirppy/student-id-session-service). Public images run without private-source access.

## Dependencies

The service needs PostgreSQL, Player identity, the cache nodes, `DecisionScored` delivery, and the Message Broker, which coordinates the case-start and end-shift [transactions](../contracts/transactions.md).

PostgreSQL is the source of roles, state, and scores. The cache nodes hold copies of common reads.

`EXTERNAL_SERVICES_MODE=mock` replaces evidence and policy dependencies with contract fixtures. Those fixtures do not generate applicant facts or choose admission outcomes.

Integrated mode uses real Rules, University Record, Applicant, and Credential URLs. Snapshot creation and permission checks must reach those services. Session keeps the case state itself and polls no case service.

Internal player-context requests need both service authentication and the initiating player identity.

## Configuration

Gateway-mode settings, outgoing authentication and peer URLs live in [`compose.yaml`](../../compose.yaml) and the files [`scripts/setup.py`](../../scripts/setup.py) generates. The released image is recorded in [`docs/releases/services.json`](../releases/services.json).

The shared deployment reads [`.env.example`](../../.env.example).

- `SESSION_DB_PASSWORD` supplies the database password.
- `SESSION_SERVICE_TOKEN` identifies Session to its peers.
- `MODERATION_SERVICE_TOKEN` and `DISCORD_DMS_SERVICE_TOKEN` configure accepted internal callers.
- `CACHE_NODES` and `CACHE_PASSWORD` configure the cache.
- `TRANSACTION_MODE` selects the protocol of new case-start and end-shift transactions: `saga`, the default, or `2pc`. Session refuses to start with any other value.

## Contracts and checks

[Service APIs](../contracts/api.md), [HTTP conventions](../contracts/http.md), and [event definitions](../contracts/events.md) define the shared behavior. [Integration principles](../integration.md) describe mocked and integrated deployments.

The [guided demo collection](../../postman/GUIDED-DEMO.md) sends this service's public requests through the Gateway. The [HTTP conventions](../contracts/http.md) define expected failure and retry behavior.

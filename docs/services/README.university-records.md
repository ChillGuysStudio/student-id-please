# University Record service

University Record owns university reference data, stable identities, snapshots, case facts, and record permissions.

## Public image

The image is [`maxnoragami/university-record-service`](https://hub.docker.com/r/maxnoragami/university-record-service/tags). Set `UNIVERSITY_RECORD_IMAGE` in `.env` to pin a version. The default is `latest` in [Compose](../../compose.yaml). The standalone API address is `http://localhost:8006`, not client ingress. In Compose, clients use the gateway.

Source code is in the [private repository](https://github.com/MaxNoragami/university-record-service). Public images run without private-source access.

## Dependencies

The service needs MongoDB with a replica set, verified Session context, and the Message Broker, which sends it the steps of the [case transaction](../contracts/transactions.md#case-operations).

Reference CRUD changes future snapshots. Case records and pinned snapshots remain immutable.

Stable student IDs and university mailboxes commit through one identity reservation operation. Failed propagation does not free an identity.

Mocked generation and authorization still exercise the real case handler and permission checks.

Integrated checks verify Session, all permitted service callers, and the case transaction's steps through the Broker.

## Configuration

The shared deployment reads [`.env.example`](../../.env.example).

- `UNIVERSITY_MONGO_PASSWORD` supplies database credentials.
- `UNIVERSITY_ADMIN_TOKEN` configures administrative access.
- `SESSION_SERVICE_TOKEN`, `MODERATION_SERVICE_TOKEN`, and the DMs caller credential must agree with the accepted caller configuration.

## Contracts and checks

[Service APIs](../contracts/api.md), [HTTP conventions](../contracts/http.md), and [event definitions](../contracts/events.md) define the shared behavior. [Integration principles](../integration.md) describe mocked and integrated deployments.

The [retained workload agreement](../contracts/retained-workload.md) defines snapshot reads with explicit session/attempt context and independent local snapshot and reservation checks. Its receiver-before-policy rollout lists the remaining owner work. Merged reservation and event receiver repairs are not deployment evidence, and this agreement enables no Gateway route.

The [University Record Postman collection](../../postman/university-record-service.json) sends this service's public requests through the Gateway. Its `gateway_url` variable defaults to `http://127.0.0.1:8080`. The [HTTP conventions](../contracts/http.md) define expected failure and retry behavior.

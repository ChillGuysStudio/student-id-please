# Applicant service

Applicant owns profile presets and immutable presented claims for a case.

## Public image

The image is [`mcittkmims/applicant-service`](https://hub.docker.com/r/mcittkmims/applicant-service/tags). Set `APPLICANT_IMAGE` in `.env` to pin a version. The default is `latest` in [Compose](../../compose.yaml). The standalone API address is `http://localhost:8081`, not client ingress. In Compose, clients use the gateway.

Source code is in the [private repository](https://github.com/mcittkmims/applicant-service). Public images run without private-source access.

## Dependencies

The service needs MongoDB with a replica set, Session context, and the pinned university snapshot.

The `applicant` database belongs to this service even when MongoDB infrastructure is shared.

As the generating service, Applicant's `initialize-case` step returns only its claims section. Its `project-case` step derives claims from the other service's step result and the snapshot.

Mocked peers supply the same snapshot, identity, and Session shapes as real peers. They do not supply a prebuilt complete case for every service.

Integrated generation preserves identity reservations and checks that Session reports the case `ready` once all three case services stored their records.

## Configuration

The shared deployment reads [`.env.example`](../../.env.example).

- `MONGODB_URI` identifies the service database and replica set.
- The CPR Compose file supplies the address of the Applicant MongoDB replica set and the service's own database user.
- Peer URLs and caller credentials follow the private service configuration.

## Contracts and checks

[Service APIs](../contracts/api.md), [HTTP conventions](../contracts/http.md), and [event definitions](../contracts/events.md) define the shared behavior. [Integration principles](../integration.md) describe mocked and integrated deployments.

The [Applicant Postman collection](../../postman/applicant-service.json) sends this service's public requests through the Gateway. Its `gateway_url` variable defaults to `http://127.0.0.1:8080`. The [HTTP conventions](../contracts/http.md) define expected failure and retry behavior.

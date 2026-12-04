# Player service

Player owns accounts, authentication, friendships, teams, and persistent progression.

## Public image

The image is [`tirppy/student-id-player-service`](https://hub.docker.com/r/tirppy/student-id-player-service/tags). Set `PLAYER_IMAGE` in `.env` to pin a version. The default is `latest` in [Compose](../../compose.yaml). The standalone API address is `http://localhost:8001`, not client ingress. In Compose, clients use the gateway.

Source code is in the [private repository](https://github.com/Tirppy/student-id-player-service). Public images run without private-source access.

## Dependencies

The service needs PostgreSQL, a persistent RSA signing key, progression event consumers, and the Message Broker, which sends the `award-shift` step of the end-shift [transaction](../contracts/transactions.md).

Player issues the access tokens that peer services verify. The public key endpoint is `/.well-known/jwks.json`.

A signing-key volume preserves token verification across container recreation. Token issuer and audience must match the peer configuration.

When event fixtures replace Broker deliveries, they use the same typed progression handler and authenticated producer identity. Integrated checks verify actual broker delivery and one progression update.

## Configuration

Gateway-mode settings live in [`compose.yaml`](../../compose.yaml) and the files [`scripts/setup.py`](../../scripts/setup.py) generates. The released image is recorded in [`docs/releases/services.json`](../releases/services.json).

The shared deployment reads [`.env.example`](../../.env.example).

- `PLAYER_DB_PASSWORD` supplies the database password.
- `SESSION_SERVICE_TOKEN` and `MODERATION_SERVICE_TOKEN` identify the accepted internal callers.

## Contracts and checks

[Service APIs](../contracts/api.md), [HTTP conventions](../contracts/http.md), and [event definitions](../contracts/events.md) define the shared behavior. [Integration principles](../integration.md) describe mocked and integrated deployments.

The [guided demo collection](../../postman/GUIDED-DEMO.md) sends this service's public requests through the Gateway. The [HTTP conventions](../contracts/http.md) define expected failure and retry behavior.

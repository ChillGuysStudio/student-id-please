# Distributed transactions

Two flows change several databases. Ending a shift changes Session and Player: Session ends the shift, and Player awards XP to every participant. Starting a case changes Session, Applicant, Credential, and University Record: the selected service generates the case, the other two derive their records from it, and Session opens the case. The Message Broker coordinates both flows with one of two protocols:

- **Two-phase commit.** Every participant holds its change prepared until the Broker decides. All databases commit, or none does.
- **Saga.** Each step commits in one service's own database. When a step fails for good, compensations undo the steps that already committed, in reverse order.

`TRANSACTION_MODE` selects the protocol for every new transaction. The saga is the default.

## Choosing the protocol

| `TRANSACTION_MODE` | Protocol |
| --- | --- |
| `saga`, or unset | Saga |
| `2pc` | Two-phase commit |

Only Session reads the setting, because Session starts both flows. The Broker coordinates both protocols, and every participant serves both, so no other service changes with the setting. Session refuses to start with any other value. Compose passes `${TRANSACTION_MODE:-saga}`, so `TRANSACTION_MODE=2pc docker compose up -d` recreates Session in two-phase mode.

A transaction keeps the protocol that it started with. After a switch, the Broker and its participants finish or recover each earlier transaction with its own protocol, so a switch needs no drain.

## Flow catalogue

The Broker knows each flow by name, like a topic. A flow names its initiator, and for each protocol its steps in a fixed order. Starting a case uses one flow for each service that can generate a case, so every flow has fixed services. In the table, `<entry>` is the generating service and `<other>` is each of the other two, in the order `applicant`, `credential`, `university_record`.

| Flow | Initiator | Two-phase participants, in prepare order | Saga steps, in order |
| --- | --- | --- | --- |
| `end-shift` | `session` | `session` `end-shift`, `player` `award-shift`, prepared at once | `session` `hold-shift`, `player` `award-shift`, `session` `finish-end` |
| `initialize-case-applicant`<br>`initialize-case-credential`<br>`initialize-case-university-record` | `session` | `<entry>` `initialize-case`, then each `<other>` `project-case`, then `session` `open-case` | `session` `hold-case`, `<entry>` `initialize-case`, each `<other>` `project-case`, `session` `open-case` |

The initiator can also be a participant. A flow that prepares in order sends each `Prepare` after the earlier participant voted, because a later participant needs the earlier one's result.

### Saga step kinds

| Flow | Step | Kind | Compensation |
| --- | --- | --- | --- |
| `end-shift` | `session` `hold-shift`: the shift becomes `ending` | Compensable, applied by the initiator | `reopen-shift`: the shift becomes `active` again |
|  | `player` `award-shift`: XP for each participant | Pivot | `revoke-shift-award`: a reversing ledger entry |
|  | `session` `finish-end`: the shift becomes `ended` | Retriable | None |
| `initialize-case-*` | `session` `hold-case`: the case is `pending` in the current-case slot | Compensable, applied by the initiator | `release-case`: the case fails and the slot is free |
|  | `<entry>` `initialize-case`: the case and its evidence | Compensable | `discard-case` |
|  | first `<other>` `project-case`: that service's records | Compensable | `discard-case` |
|  | second `<other>` `project-case` | Pivot | `discard-case` |
|  | `session` `open-case`: the case becomes `ready` | Retriable | None |

A compensable step can be undone. The pivot is the last step that can still be undone. A retriable step runs only after the pivot is done, and it is retried until it succeeds. Once the pivot is done, the saga only moves forward.

`discard-case` runs on every case service when a case saga compensates, including a service whose step never ran. University Record may hold a subject binding for the case from an earlier step, and its `discard-case` removes it.

### Payloads and results

Each step and its compensation, and each two-phase `Prepare`, `Commit`, and `Abort` of one participant, receive the same payload: a UTF-8 JSON object of at most 64 KiB. The participant validates it, and an invalid payload is a rejection with `422 INVALID_STEP`. The Broker stores payloads as `jsonb`, so a participant compares parsed values, never bytes.

```text
EndShiftPayload = {session_id: Id, actor_id: Id, revision: Int, idempotency_identity: string, request_sha256: string}
HoldShiftPayload = {session_id: Id, actor_id: Id, idempotency_identity: string, request_sha256: string}
AwardShiftPayload = {session_id: Id, participant_ids: Id[], score: Int}
FinishEndPayload = {session_id: Id, idempotency_identity: string, request_sha256: string}
CaseStepPayload = {session_id: Id, attempt_id: Id, case_id: Id, entry_service: "applicant" | "credential" | "university_record"}
```

`initialize-case`, `project-case`, `discard-case`, `hold-case`, `open-case`, and `release-case` take `CaseStepPayload`. `participant_ids` and `score` come from the session as Session froze it. Player awards `max(0, score)` XP to each participant once per shift.

A step can return a result: a JSON object of at most 64 KiB in `result_json`. The Broker stores it with the step and sends the results of the earlier steps to each later call, as `inputs_json`, a JSON object keyed by the service name. `initialize-case` returns the case's `CaseInitializedPayload` from the [case contract](cases.md). `project-case` reads it from `inputs_json` under the generating service's name, and derives its records from it as the case contract defines. A repeated call returns the stored result again. The Broker never logs a result, and the [listing](#transaction-listing) never shows one.

## Roles and calls

[`sagas.proto`](../../proto/student_id/sagas/v1/sagas.proto) and [`transactions.proto`](../../proto/student_id/transactions/v1/transactions.proto) define the services. `BrokerService/ListSagas` in [`broker.proto`](../../proto/student_id/broker/v1/broker.proto) serves the [listing](#transaction-listing).

| RPC | Caller and credential | Served by |
| --- | --- | --- |
| `SagaCoordinatorService/StartSaga`, `TransactionCoordinatorService/RunTransaction` | The flow's initiator, service credential | The Message Broker |
| `SagaParticipantService/RunStep`, `Compensate` | The Broker, hop credential and workload assertion | One ready replica of the step's service |
| `TransactionParticipantService/Prepare`, `Commit`, `Abort` | The Broker, hop credential and workload assertion | One ready replica of the participant |
| `BrokerService/ListSagas` | `gateway` or `operator`, control credential | The Message Broker |

`StartSaga` and `RunTransaction` take the same authentication as `BrokerService/PublishEvent`. Gateway is refused. The Broker checks, in order:

| Check | Error |
| --- | --- |
| The caller authenticates | `UNAUTHENTICATED UNAUTHORIZED` (401) |
| The ID is a UUID, and the steps or participants match the flow's services and operations in order, with payloads that parse as JSON objects of at most 64 KiB | `INVALID_ARGUMENT INVALID_SAGA` or `INVALID_TRANSACTION` (422) |
| The flow is in the catalogue | `NOT_FOUND UNKNOWN_FLOW` (404) |
| The caller is the flow's initiator | `PERMISSION_DENIED FLOW_FORBIDDEN` (403) |
| A saga or transaction with this ID either does not exist or has an equal request | `ABORTED SAGA_ID_CONFLICT` or `TRANSACTION_ID_CONFLICT` (409) |
| `broker-db` accepts the write | `UNAVAILABLE STORE_UNAVAILABLE` (503) |

Two requests are equal when their flow and every step's service, operation, and payload are equal, with payloads compared as `jsonb` values. Saga and transaction IDs share no namespace check: an ID used by one protocol is never sent to the other.

The Broker calls a participant as it [pushes an event](grpc.md#push-delivery). The metadata is the receiver's hop credential, a Broker workload assertion with `azp` set to the initiator, and `idempotency-key` set to `<saga_id>:<operation>` for a saga, or to the `transaction_id` for two-phase commit. `x-request-id` is the starting request's ID for calls within that request, and the saga or transaction ID for calls that recovery makes. The participant accepts the call when the hop and assertion verify, `azp` is the flow's initiator, and it serves the flow and operation. Each call goes to one ready replica that the [load rule](routing.md#load) selects, and it is never rerouted. A connection error, a timeout, and a `5xx` count toward that replica's breaker, as [bounded calls](resilience.md#bounded-calls-and-failure-accounting) define. `STORAGE_UNAVAILABLE`, `PARTICIPANT_BUSY`, every other `4xx`, and a call that the Broker cuts off itself do not count.

`CompensateRequest.operation` names the step that the compensation undoes, for example `award-shift`, not the compensation. A step and its compensation therefore share the `idempotency-key` and the participant's lock, on purpose: both act on the same step of the same saga.

## Two-phase commit

### Transaction ID

The initiator chooses the `transaction_id` and keeps it until the transaction ends. Session stores one ID per idempotency identity, with the exact participant requests that it sends, in its own short transaction before it calls the Broker. A retry of the same request resends the stored requests unchanged and joins the same transaction. When `RunTransaction` returns `aborted`, Session replaces the stored ID and requests in the same step that builds its error response. Session holds no database lock while it waits for the Broker, because the Broker prepares Session on its own connection.

### Phase one

1. The Broker inserts the transaction with state `preparing` and its participants into `broker-db`. Its prepare deadline is the earlier of the flow's prepare time after the insert and 250 ms before the caller's gRPC deadline: 1 second for `end-shift`, and 4 seconds for a case flow, whose participants generate data. A caller deadline that leaves less than 250 ms is refused before the insert with `DEADLINE_EXCEEDED TASK_TIMEOUT` (504). When the transaction already exists with an equal request, the call joins it and waits for its decision instead.
2. The Broker sends `Prepare` with that deadline, to every participant at once or in order as the flow defines. It sends each `Prepare` once. A failed prepare is not retried, and in an ordered flow no later `Prepare` is sent.
3. A participant applies the operation as if it would commit, and makes it durable without making it visible. It answers `prepared`, with its result if the operation has one. The [participant rules](#two-phase-participant-rules) say how for PostgreSQL and for MongoDB.
4. If the operation had already been applied, the participant changes nothing and answers `read_only`, with its stored result. Nothing waits for phase two on that participant.
5. If the operation fails a business rule, the participant changes nothing and returns the error with its `ErrorDetail` and a `4xx` `http_status`. That is a no vote.

### Decision

The decision is the commit point. The Broker writes it to `broker-db` before it sends any phase-two call, in one transaction with every vote that it received:

- When every participant answered `prepared` or `read_only` before the deadline, the state becomes `committing`.
- When any participant rejected the operation, failed, timed out, or had no eligible replica, the state becomes `aborting` with the cause. The Broker does not wait for the remaining votes.

The write changes the state only while it is still `preparing`, so a concurrent decision by [recovery](#recovery) cannot be overwritten. A request whose write finds another decision adopts the stored one. If `broker-db` refuses the write, no decision exists, and `RunTransaction` returns `STORE_UNAVAILABLE`. Recovery then aborts the transaction.

### Phase two

The Broker sends `Commit` or `Abort`, with the participant's payload, to every participant whose stored vote is not `read_only`. That includes a participant whose `Prepare` timed out or was never sent, because it may have prepared, and because an `Abort` must reach every case service, as [case operations](#case-operations) require. A participant that prepared nothing answers `Abort` with `OK`.

The Broker retries a phase-two call until the participant answers `OK`: first within the request, then from recovery after 1, 5, and 30 seconds, then every 30 seconds without limit. When every participant has answered, the state becomes `committed` or `aborted`.

`RunTransaction` returns after the decision and one bounded round of phase two. The request gives each of its own phase-two calls at most 250 ms, and starts the round only while at least 250 ms of its budget remain. A participant that answers later is finished by recovery. A call that joins a transaction returns as soon as the transaction is decided. A call whose own deadline arrives before the decision returns `DEADLINE_EXCEEDED TASK_TIMEOUT` (504), and a retry joins the transaction. `outcome` is the decision. `completed` is true when every participant acknowledged phase two. `cause` names the participant and `kind` of an abort: `rejected` with the participant's `code` and `http_status`, `busy` for `PARTICIPANT_BUSY`, `timeout` when the `Prepare` call itself timed out, `unavailable`, or `deadline`. `deadline` covers a vote that arrived after the prepare deadline, a call that could not be sent before it, and a presumed abort by recovery, which names no participant.

### Two-phase participant rules

Each participant keeps a transaction log in its own database, keyed by `transaction_id`, with the state `prepared`, `committed`, or `aborted`. In PostgreSQL a committed entry keeps the state `prepared`, because `COMMIT PREPARED` makes the prepared row visible, and the table below calls it committed. The key turns every race into a defined result.

| Call | Prepared and not decided | Committed | Aborted | No entry |
| --- | --- | --- | --- | --- |
| `Prepare` | Waits for the key, then rejects with `409 TRANSACTION_CLOSED` | `read_only` with the stored result | Rejects with `409 TRANSACTION_CLOSED` | Prepares |
| `Commit` | Makes the change visible, then `OK` | `OK` | `FAILED_PRECONDITION TRANSACTION_NOT_PREPARED` (412) | `FAILED_PRECONDITION TRANSACTION_NOT_PREPARED` (412) |
| `Abort` | Removes the prepared change and records `aborted`, then `OK` | `FAILED_PRECONDITION TRANSACTION_COMMITTED` (412) | `OK` | Records `aborted`, then `OK` |

A `Prepare` that arrives after its `Abort` therefore finds the `aborted` entry and prepares nothing. An unknown flow or operation is rejected with `404 UNKNOWN_FLOW`. A payload that fails validation is rejected with `422 INVALID_STEP`, and a malformed `transaction_id` or a missing deadline with `422 INVALID_TRANSACTION`. A participant that already holds the case as prepared for another transaction rejects with `409 PARTICIPANT_BUSY`. A participant refuses to start a `Prepare` after its deadline, with `409 TRANSACTION_CLOSED`. It rejects with `409 PARTICIPANT_BUSY` when it cannot get its locks before the deadline. Contention is expected, so it counts toward no breaker. An `Abort` or `Commit` that arrives while a `Prepare` is still running waits for it until shortly before its own deadline, then returns `ABORTED PARTICIPANT_BUSY` (409), and the Broker retries it. Entries older than 7 days may be deleted.

The two `FAILED_PRECONDITION` results mean that the coordinator and a participant disagree. That is an operational fault, not a business result. The Broker logs it at `ERROR` as `transaction_conflict`, keeps the transaction unresolved, and keeps retrying, so it stays visible until an operator acts.

**PostgreSQL participants**, Session and Player, prepare with PostgreSQL itself. The participant applies the operation in one database transaction, with `lock_timeout` set to the time left before the deadline and only transaction-level advisory locks, because PostgreSQL refuses to prepare a transaction that holds a session-level one. Instead of committing, it inserts its `transaction_log` row with state `prepared` and runs `PREPARE TRANSACTION 'student-id:<transaction_id>:<service>'`. With synchronous replication, the prepared transaction is then on two nodes. `Commit` runs `COMMIT PREPARED`. `Abort` runs `ROLLBACK PREPARED`, which also rolls back the row, and then inserts an `aborted` row in a second short transaction with `ON CONFLICT DO NOTHING`. `Commit` and `Abort` work on any connection to the primary, also after a participant restart or a PostgreSQL failover, because a prepared transaction belongs to the database.

```text
transaction_log(transaction_id uuid primary key, state text, created_at timestamptz)
```

**MongoDB participants**, Applicant, Credential, and University Record, have no prepared transactions, so they keep the prepared state as data. `Prepare` writes the case's documents with the state `PREPARED`, and inserts the log document `{_id: transaction_id, state: "prepared", case_id}` in the same MongoDB transaction with majority write concern. Every read of a case returns only documents in state `READY`, so a prepared case is invisible, and the unique case ID holds its place against a second case with the same ID. `Commit` sets the documents to `READY` and the log to `committed` in one MongoDB transaction. `Abort` deletes the documents and any subject binding of the case, and sets the log to `aborted`, in one MongoDB transaction. A prepared case can always commit, because `Prepare` already checked every rule. The collection is named `transaction_log` in each service.

## Saga

### State machine

A saga is `running` until its last step is done, and then `completed`. When a step fails for good, the saga becomes `compensating`, and then `compensated` once every compensation has succeeded. `completed` and `compensated` are final.

| Step state | Meaning |
| --- | --- |
| `pending` | Not run yet, or its last attempt failed and it waits for a retry |
| `done` | The participant answered `OK` |
| `failed` | The step failed for good. It caused the compensation. |
| `compensated` | Its compensation answered `OK` |
| `skipped` | The saga compensated before this step ran, and the flow does not compensate it |

The Broker runs one step at a time, in order. It writes each result to `broker-db` before it sends the next call, so a restart never repeats a step that it recorded as done. A participant still handles a repeated call safely, because a call can succeed while its answer is lost.

### Forward retries

A step result is one of three kinds:

- `OK`: the step is done, and the next step runs.
- A rejection, an error with an `ErrorDetail` whose `http_status` is `4xx`, except `409 PARTICIPANT_BUSY` and `429`: the step failed for good, and the saga compensates.
- Anything else, including `5xx`, `STORAGE_UNAVAILABLE`, `PARTICIPANT_BUSY`, a timeout, a connection error, or no eligible replica: the step stays `pending` and is retried after 1, 5, and 30 seconds, then every 30 seconds.

A participant outage therefore delays the saga. Up to and including the pivot, the retries stop at whichever comes first: 25 attempts of one step, or the saga's deadline 10 minutes after it started. The saga then compensates with the cause `attempts` or `deadline`. A retriable step after the pivot has no attempt limit or deadline. It is retried until it succeeds, because the steps before it can no longer be undone.

### Compensation

Compensation is possible only while the pivot is not done. It runs in reverse order, for every step that is `done`, for the step that failed, and in a case flow for every case service step that never ran. A step that timed out may have committed, so its compensation runs too. A step that was rejected or never ran committed nothing, and its compensation runs to block a late duplicate and, for University Record, to remove a subject binding, as the participant rules below require. The other steps that never ran become `skipped`.

A compensation is retried on the same schedule until it answers `OK`, with no attempt limit and no deadline. It must not fail for good. A compensation that is rejected, and a retriable step that is rejected, both mean that the coordinator and the participant disagree. The Broker logs it at `ERROR` as `saga_conflict` and keeps retrying. The rules below make this impossible in normal operation, so no automatic repair exists. An operator finds the saga in the [listing](#transaction-listing), compares it with the participant's `saga_log`, and corrects the participant's data, after which the next retry succeeds.

### Saga participant rules

Each participant keeps a saga log in its own database, keyed by saga ID and operation: the `saga_log` table in PostgreSQL, and the `saga_log` collection in MongoDB. A step and its compensation take the same lock, the transaction-level advisory lock `saga:<saga_id>:<operation>` in PostgreSQL and the log document in MongoDB, so they never run at the same time.

A participant whose case already exists with the same values under another saga or transaction treats the step as applied: a saga step records `applied` and answers `applied` false, and a `Prepare` records a committed entry and votes `read_only`. A wrong `idempotency-key` is rejected with `422 INVALID_STEP`.

| Call | Entry `applied` | Entry `compensated` | No entry |
| --- | --- | --- | --- |
| `RunStep` | `OK`, `applied` false, the stored result | Rejects with `409 SAGA_COMPENSATED` | Applies the step and inserts `applied` with its result in one transaction, then `OK`, `applied` true |
| `Compensate` | Undoes the step and sets `compensated` in one transaction, then `OK`, `applied` true | `OK`, `applied` false | Inserts `compensated`, then `OK`, `applied` false |

A step that arrives after its compensation therefore finds the `compensated` entry and changes nothing. A compensation that arrives before its step leaves the entry behind, so that the step never runs. A step that cannot get its lock or entry in time answers `409 PARTICIPANT_BUSY`, which is retried. University Record's `discard-case` removes the case's subject binding even when it inserts the entry, because the generating service may have created the binding.

## Shift operations

**Session's local part.** Session runs the checks of the end operation under the existing `request:` and `session:` advisory locks.

| Condition | Session's answer |
| --- | --- |
| The session is already ended, or the idempotency identity already has a stored response | `read_only`, or `OK` with `applied` false |
| The session is missing or the actor is not its owner | `404 SESSION_NOT_FOUND` or `403 SESSION_FORBIDDEN` |
| A case or scoring event is unfinished | `409 CASE_UNFINISHED` |
| The session is not active | `409 INVALID_SESSION_STATE` |
| Two-phase only: `revision` differs from the session's revision | `409 SESSION_CHANGED` |

- **Two-phase `end-shift`** sets the status to `ended`, sets `ended_at`, increments `revision`, and stores the `200` response under the idempotency identity, all prepared.
- **Saga `hold-shift`** sets the status to `ending`, increments `revision`, stores the saga ID and the step requests under the idempotency identity, and inserts its `saga_log` row. An `ending` shift accepts no case start, decision, or other change, as an `ended` shift does.
- **Saga `reopen-shift`** sets the shift back to `active` and increments `revision`, only while it is `ending` under this saga ID. It stores the response `409 PROGRESSION_REJECTED` under the idempotency identity, with the cause in `details`. A shift that is already `ended` is never reopened. Session rejects it with `409 SHIFT_ENDED`.
- **Saga `finish-end`** sets the shift to `ended` only while it is `ending` under this saga ID. It sets `ended_at` and stores the `200` response. A shift that this saga already ended answers `OK`, `applied` false. A shift that belongs to another saga, or whose `hold-shift` row is `compensated`, is rejected with `409 SAGA_COMPENSATED`.

**Player's `award-shift`** uses the progression ledger under the advisory locks `progression:shift:<session_id>` and `player:<id>`, taken in ascending player ID order. It inserts one `progression_ledger` row of kind `shift` with `delta = max(0, score)` for each participant, records the saga or transaction ID and the session ID on each row, and recomputes each player's XP. A shift has at most one award that no `shift_reversal` offsets, which is its active award.

| Condition | Player's answer |
| --- | --- |
| This saga's or transaction's award exists | `OK` with `applied` false, or `read_only` |
| The shift has an active award from earlier, with the same participants and score | `OK` with `applied` false, or `read_only`. Nothing is recorded, so a compensation reverses nothing. |
| The shift has an active award with other values | `409 AWARD_CONFLICT` |
| A participant does not exist | `404 PLAYER_NOT_FOUND` |
| An XP total would exceed 2^31 - 1 | `422 XP_OVERFLOW` |

Player's compensation `revoke-shift-award` inserts one row of kind `shift_reversal` with the negated `delta` for each `shift` row of that saga, and recomputes XP. XP stays `max(0, sum of the ledger)`.

## Case operations

The steps reuse the [case contract](cases.md): its deterministic generation, its retained-authority checks with Session, its subject reservation, and its derivation rules. The transaction replaces the `CaseInitialized` event. No service publishes or consumes it for a new case, and the topic leaves the [queue contract](queues.md).

**Session's `hold-case`** runs in the case-start request, under the existing `session:` lock and the request's idempotency identity. It runs the checks of the case-start operation, reserves the current-case slot with a new `attempt_id` and `case_id`, records the accepted attempt for the retained-authority checks, and stores the saga ID or transaction ID with the step requests. The case is `pending`. In two-phase mode Session commits this part before it calls `RunTransaction`, as it stores its transaction ID.

**`initialize-case`** in the generating service runs the case contract's initialization: the retained-authority check, the subject reservation at University Record, the generation, and the storage of its own records. It publishes no event. Its result is the `CaseInitializedPayload` of the case.

**`project-case`** in each other service returns no result. It runs the case contract's derivation from that payload, with the retained-authority check for effect `case_project`. The flow name proves which service generated the case, in place of an event's producer. A payload whose `case_id`, `session_id`, or attempt does not match `CaseStepPayload` is rejected with `409 CASE_CONFLICT`.

**`discard-case`** and a two-phase `Abort` find the case by the payload's `case_id`. `discard-case` deletes every record of the case in that service that no other transaction holds as prepared, its stored generation choices, and in University Record the subject binding of the case, and an identity that this case created and nothing else uses. A reference identity keeps its other bindings. It never fails for an absent case.

**Session's `open-case`** sets the case to `ready` only while the case is `pending` under this saga or transaction ID. A case that is already `ready` answers `OK` with `applied` false, or `read_only`. A case that this saga or transaction no longer holds is rejected with `409 SAGA_COMPENSATED` or `409 CASE_CONFLICT`. In two-phase mode, an `Abort` of `open-case`, also one with no earlier `Prepare`, sets a case that is `pending` under this transaction to `failed` and frees the current-case slot. A transaction that recovery presumes aborted therefore frees the slot even when the client never retries.

**Session's `release-case`** sets the case to `failed` and frees the current-case slot, only while the case is `pending` under this saga ID. It stores the response `409 CASE_INITIALIZATION_FAILED` under the idempotency identity, with the cause in `details`. A case that is `ready` is never released. Session rejects it with `409 CASE_OPENED`.

| Condition | Answer of `initialize-case` or `project-case` |
| --- | --- |
| Session's attempt no longer allows effects, or does not match the payload | `409 ATTEMPT_CLOSED` |
| The case already exists in this service with other values | `409 CASE_CONFLICT` |
| The case already exists with the same values | `OK` with `applied` false, or `read_only`, with the stored result |
| University Record refuses the subject binding | `409 IDENTITY_CONFLICT` |

## Starting a flow and the responses

No deadline travels on an HTTP hop. Gateway gives its attempt at a public request `OUTBOUND_TASK_TIMEOUT_SECONDS`, 2 seconds by default, and the Broker cuts that attempt 250 ms earlier. Session therefore ends its `StartSaga` or `RunTransaction` call for a public request 1.5 seconds after the request arrived: the Broker's 250 ms, and 250 ms for Session's own work after the call. A call that ends at this bound counts as no answer in the tables below, and as no Broker failure.

### End a shift

`POST /api/v1/sessions/{session_id}/end` keeps its route, its owner rule, its `Idempotency-Key` rule, and its existing checks. When the session is already ended, it returns `200` without a transaction.

**Saga.**

1. Session runs `hold-shift` in its own transaction and commits it. The saga is then recorded in Session, even if the Broker is down.
2. Session calls `StartSaga` with the stored saga ID and steps, holding no database lock.
3. The Broker inserts the saga and its steps, records the initiator's step as done, and runs the next steps within the call's budget. It returns when the saga is final, when a step attempt failed and must wait for a retry, or 250 ms before the caller's deadline. Each step call within the request gets at most 250 ms for `end-shift` and at most `T` for a case flow. A call cut off this way is the Broker's own doing and counts toward no breaker, and recovery retries it.
4. A Session relay starts every stored saga that `StartSaga` has not accepted yet. It retries after 1, 5, and 30 seconds, then every 30 seconds, with the same request.

| Result | Response |
| --- | --- |
| `completed` | `200 Session` in `ended`, the stored response of `finish-end` |
| `running`, a Broker error, or no answer | `202 Session` in `ending`. The saga continues in the Broker or the relay. |
| `compensating` or `compensated` | `409 PROGRESSION_REJECTED` with the cause in `details`. Reads show the shift `ending` until Session's compensation has run, and then `active`. |

A retry with the same key returns the stored response once one exists. Until then, it returns `202` with the current session.

**Two-phase commit.** Session reads the session, stores the transaction ID, and calls `RunTransaction`.

| Result of `RunTransaction` | Response |
| --- | --- |
| `committed` | If Session's own part is still prepared, the handler runs the same idempotent `Commit` logic that the participant RPC uses. It then returns the stored `200` response. |
| `aborted`, Session rejected | Session's own error from the table above. The shift stays as it was. |
| `aborted`, Player rejected | `409 PROGRESSION_REJECTED`, with Player's `code` in `details`. The shift stays active. |
| `aborted` for `busy`, `timeout`, `unavailable`, or `deadline` | `503 TRANSACTION_ABORTED` with `Retry-After: 1`. The shift stays active. |
| `STORE_UNAVAILABLE`, `TASK_TIMEOUT`, or the Broker cannot be reached | `503 COORDINATOR_UNAVAILABLE` with `Retry-After: 1`. A retry with the same key joins the transaction. |

A committed transaction never returns an error to the caller, even if Player's phase two is still retrying. In two-phase mode the shift never enters `ending`. A shift whose transaction is undecided stays `active` to every reader, because the prepared change is not visible.

### Start a case

`POST /api/v1/sessions/{session_id}/cases` keeps its route, its Moderator rule, its `Idempotency-Key` rule, and its existing checks. Session picks the flow from `entry_service`, runs `hold-case`, and starts the flow. The response is `202 CaseStatus`, as before, with the case state.

| Protocol and result | Response |
| --- | --- |
| Saga `completed`, two-phase `committed` | `202 CaseStatus` with `state: ready` |
| Saga `running`, a Broker error, or no answer | `202 CaseStatus` with `state: pending`. The saga continues, and the case becomes `ready` when `open-case` runs. |
| Saga `compensating` or `compensated` | `409 CASE_INITIALIZATION_FAILED` with the cause in `details`. The slot is free once `release-case` has run. |
| Two-phase `aborted`, a participant rejected | `409 CASE_INITIALIZATION_FAILED` with the participant's `code` in `details`. Session frees the slot and stores nothing under the idempotency identity, so a retry with the same key starts a new case. |
| Two-phase `aborted` for `busy`, `timeout`, `unavailable`, or `deadline` | `503 TRANSACTION_ABORTED` with `Retry-After: 1`. Session frees the slot. |
| Two-phase `STORE_UNAVAILABLE`, `TASK_TIMEOUT`, or the Broker cannot be reached | `503 COORDINATOR_UNAVAILABLE` with `Retry-After: 1`. The case stays `pending`, and a retry with the same key joins the transaction. |

`GET /api/v1/sessions/{session_id}/cases/{case_id}/status` and `SessionService.GetCaseStatus` read the case state from Session's own database. A failed case returns `409 CASE_INITIALIZATION_FAILED`. Session no longer asks the three case services, because `open-case` runs only after all three stored their records. A `pending` case accepts no decision, as before.

## Isolation

A saga gives up isolation between its steps. Other readers see each step as it commits:

- A participant's XP can rise while the shift is still `ending`. If the saga compensates, a reversing ledger entry takes the XP away again.
- A case service can serve its records of a case that is still `pending` in Session. Nobody reads them before the case is `ready`, because every client route of a case checks Session's case state first, and a decision needs a `ready` case.
- `ending` and `pending` are semantic locks in Session. No case start, decision, or second end changes the shift until the saga is final.
- No service waits for another service's lock.

Two-phase commit keeps isolation. Prepared changes are invisible, and readers see all of a transaction's changes at once, after the commit.

## Blocking

Two-phase commit blocks by design. Between the prepare and the decision, a participant holds its locks: the session row, each awarded player's row, their advisory locks, and in a case service the place of the case ID.

- Other writes to that session or those players wait. Each request waits only within its own deadline and then fails as it does today for a slow store. Reads are not blocked.
- When the Broker or `broker-db` is down after a prepare, the locks stay held until the Broker resolves the transaction. Nothing else can release them safely, because only the Broker knows whether it decided to commit.
- A PostgreSQL primary without a synchronous standby confirms a `PREPARE TRANSACTION` on one node only. If that primary is lost before a standby copies it, `Commit` returns `TRANSACTION_NOT_PREPARED` until an operator acts. With `synchronous_mode`, that happens only after a standby was already lost.
- `broker-db` is a single PostgreSQL instance. A lost `broker-db` loses the decisions of unfinished transactions. An operator then reads the prepared transactions with `SELECT gid FROM pg_prepared_xacts` in Session and Player, and the `prepared` entries of each case service's `transaction_log`, and ends them by hand.

A saga holds no lock across services. A Broker outage delays a saga, and its shift stays `ending` or its case `pending` until the Broker returns.

## Recovery

A Broker task resolves sagas and transactions that their requests did not finish. It runs when the Broker starts and then every second. It claims rows with `FOR UPDATE SKIP LOCKED` and leases each claimed row for `T` plus 1 second, so two Broker instances never work on the same row at once. `T` is the outbound task timeout of the [resilience contract](resilience.md#configuration), 2 seconds by default.

| Protocol and state | Recovery |
| --- | --- |
| Two-phase `preparing`, prepare deadline passed more than 1 second ago | Decides `aborting`. The votes are lost if the Broker restarted, so the transaction is presumed aborted, and every participant is sent `Abort`. |
| Two-phase `committing` or `aborting` | Sends the pending phase-two calls on the retry schedule |
| Saga `running`, next step `pending` | Runs the step on the retry schedule |
| Saga `running`, deadline passed, pivot not done | Becomes `compensating` with the cause `deadline` |
| Saga `running`, pivot done | Runs the retriable step until it succeeds |
| Saga `compensating` | Runs the remaining compensations in reverse order |
| Final states | Nothing |

A recovered call that was in flight when the Broker stopped has no recorded result, so recovery sends it again. That repeat is safe, because the participant rules make every call repeatable. A participant never decides alone.

## Transaction listing

The Broker serves `BrokerService.ListSagas` to the `gateway` and `operator` control principals. It lists sagas and two-phase transactions together. Other authenticated callers receive `PERMISSION_DENIED FORBIDDEN`. At most two listings run at once. A third returns `UNAVAILABLE TASK_LIMIT_EXCEEDED`.

| Request field | Rule |
| --- | --- |
| `page_size` | `1` to `100`. `0` means `20`. |
| `page_token` | Empty for the first page, otherwise a `next_page_token` from an earlier page |
| `flow`, `state` | Optional exact filters. A flow outside the catalogue, or a state that no protocol has, returns `INVALID_ARGUMENT VALIDATION_ERROR`. |

Items are newest first. `next_page_token` is empty on the last page. A malformed token returns `INVALID_ARGUMENT VALIDATION_ERROR`. If `broker-db` does not answer within one second, the call returns `UNAVAILABLE STORE_UNAVAILABLE`.

Each item has `protocol`, `saga` or `2pc`, and holds the ID, flow, initiator, state, cause, times, and its steps. A saga's states are `running`, `compensating`, `completed`, and `compensated`. A transaction's states are `preparing`, `committing`, `aborting`, `committed`, and `aborted`. A saga step has the step states above. A transaction step counts its phase-two calls in `attempts`, and has the participant's vote as its state, `pending`, `prepared`, `read_only`, `rejected`, or `failed`, and `done` once it acknowledged phase two. An item never holds a payload, a result, a participant ID, or any credential.

Gateway exposes the listing to administrators:

```text
GET /api/v1/admin/broker/sagas?limit=Int&cursor=String&flow=String&state=String
```

Gateway handles it exactly like `GET /api/v1/admin/broker/dead-letters`:

- It verifies the administrator and accepts only these four query parameters. `limit` maps to `page_size`, and `cursor` to `page_token`.
- It makes one call with its control credential, allows 3 seconds, and accepts a response of at most 256 KiB.
- A Broker `INVALID_ARGUMENT` returns `400 VALIDATION_ERROR`, and any other Broker failure `503 DEPENDENCY_UNAVAILABLE`.
- Anonymous callers receive `401`, and authenticated non-administrators `403`.

```json
{
  "items": [
    {
      "saga_id": "6f1c2a8e-4b7d-4e19-9a3c-2d5e8f0b1c47",
      "protocol": "saga",
      "flow": "end-shift",
      "initiator": "session",
      "state": "completed",
      "cause": null,
      "created_at": "2026-11-27T10:00:00Z",
      "deadline": "2026-11-27T10:10:00Z",
      "updated_at": "2026-11-27T10:00:00.120Z",
      "finished_at": "2026-11-27T10:00:00.120Z",
      "steps": [
        {"position": 1, "service": "session", "operation": "hold-shift", "state": "done", "attempts": 1, "compensation_attempts": 0, "last_status": null, "last_error_kind": ""},
        {"position": 2, "service": "player", "operation": "award-shift", "state": "done", "attempts": 1, "compensation_attempts": 0, "last_status": 200, "last_error_kind": ""},
        {"position": 3, "service": "session", "operation": "finish-end", "state": "done", "attempts": 1, "compensation_attempts": 0, "last_status": 200, "last_error_kind": ""}
      ]
    }
  ],
  "next_cursor": null
}
```

`saga_id` holds the transaction ID for a two-phase item. `cause` is `null` or `{operation, kind, code}`. `deadline` is the saga deadline, or the prepare deadline of a transaction. `finished_at` is `null` until the item is final.

## Broker storage

Migration `004_sagas.sql` added the saga tables. Migration `006_transactions.sql` adds the two-phase tables again and a result column to both protocols.

```text
sagas(saga_id uuid primary key, flow text, initiator text, state text, deadline timestamptz,
  cause jsonb, created_at timestamptz, updated_at timestamptz, finished_at timestamptz,
  next_attempt_at timestamptz)

saga_steps(saga_id uuid, position int, service text, operation text, compensation text,
  payload jsonb, result jsonb, state text, attempts int, compensation_attempts int, last_status int,
  last_error_kind text, primary key (saga_id, position))

transactions(transaction_id uuid primary key, flow text, initiator text, state text,
  prepare_deadline timestamptz, cause jsonb, created_at timestamptz,
  decided_at timestamptz, completed_at timestamptz, next_attempt_at timestamptz)

transaction_participants(transaction_id uuid, position int, service text, operation text,
  payload jsonb, result jsonb, vote text, completed boolean, attempts int, last_status int,
  last_error_kind text, primary key (transaction_id, position))
```

Finished sagas and transactions stay for inspection.

## Configuration

PostgreSQL refuses `PREPARE TRANSACTION` while `max_prepared_transactions` is 0, its default. Every PostgreSQL cluster sets it to 100, equal to `max_connections`, so every connection can leave one prepared transaction pending. Each slot costs a few hundred bytes of shared memory. Patroni keeps the setting in its cluster configuration, so the standbys get the same value, which PostgreSQL requires of a standby. The setting needs a server restart. A new cluster takes it from `config/patroni/patroni.yml` at bootstrap. An existing cluster needs `patronictl edit-config --set postgresql.parameters.max_prepared_transactions=100` and then `patronictl restart --pending`.

## Logs and metrics

The Broker writes these records. None of them contains a payload, a result, or a participant ID.

- `saga_started`, `saga_compensating`, `saga_completed`, `saga_compensated`, and `saga_conflict`, and `saga_step` for each call, with `saga_id`, `flow`, `phase` (`forward` or `compensate`), `operation`, `target_service`, `target_instance_id`, `attempt`, `outcome`, `duration_ms`, and `error_kind` on failure: `DEBUG` on success and `WARN` on failure
- `transaction_decided` at `INFO` with `transaction_id`, `flow`, `outcome`, `duration_ms`, and for an abort `cause_service`, `cause_kind`, and `cause_code`
- `transaction_completed` at `INFO` when phase two finishes
- `transaction_call` for each participant call, with `transaction_id`, `phase` (`prepare`, `commit`, or `abort`), `target_service`, `target_instance_id`, `attempt`, `outcome`, `duration_ms`, and `error_kind` on failure: `DEBUG` on success and `WARN` on failure
- `transaction_conflict` at `ERROR`

Session writes `transaction_mode` at `INFO` at startup with the selected `protocol`.

| Metric | Type | Labels | Meaning |
| --- | --- | --- | --- |
| `student_id_broker_sagas_total` | Counter | `flow`, `outcome` | Final sagas: `completed` or `compensated` |
| `student_id_broker_saga_duration_seconds` | Histogram | `flow`, `outcome` | Time from the start to the final state |
| `student_id_broker_saga_steps_total` | Counter | `flow`, `operation`, `phase`, `outcome` | Step and compensation calls: `ok`, `retry`, or `rejected` |
| `student_id_broker_sagas_unresolved` | Gauge | `flow`, `state` | Sagas in `running` or `compensating`, read from `broker-db` every 5 seconds |
| `student_id_broker_transactions_total` | Counter | `flow`, `outcome` | Two-phase decisions: `committed` or `aborted` |
| `student_id_broker_transaction_duration_seconds` | Histogram | `flow`, `outcome` | Time from the insert to the decision |
| `student_id_broker_transactions_unresolved` | Gauge | `flow`, `state` | Transactions in `preparing`, `committing`, or `aborting`, read from `broker-db` every 5 seconds |

## Failure cases

| Case | Saga | Two-phase commit |
| --- | --- | --- |
| Normal end of a shift | `200`, the shift is `ended`, and each participant has the XP | The same |
| Player has no ready replica or its database is down | `202` in `ending`. The award is retried, and the saga completes once Player answers. | `503 TRANSACTION_ABORTED`. Nothing changed, and a retry starts a new transaction. |
| Player rejects the award | Compensation reopens the shift, and a retry returns `409 PROGRESSION_REJECTED`. | `409 PROGRESSION_REJECTED`. Nothing changed. |
| Normal case start | `202` with `state: ready` | The same |
| A case service is down | `202` with `state: pending`. The step is retried, and the case becomes `ready` once the service answers. | `503 TRANSACTION_ABORTED`, the slot is free, and nothing of the case remains. |
| A case service rejects its step | Compensation discards the case in every case service, including a subject binding, and releases the slot. The start returns `409 CASE_INITIALIZATION_FAILED`. | `409 CASE_INITIALIZATION_FAILED`. Abort removes every prepared record and the subject binding. |
| The Broker restarts mid-flow | Recovery resumes at the first step that is not recorded as done. | Recovery aborts an undecided transaction and finishes phase two of a decided one. |
| A call is repeated | `OK` with `applied` false, and no second change | `read_only` or `OK`, and no second change |

## What changes

- `TRANSACTION_MODE` selects saga or two-phase commit. Two-phase commit returns for both flows, next to the saga.
- Starting a case runs as a distributed transaction. `CaseInitialized` is no longer published or consumed for new cases, and Session reads case readiness from its own state.
- The case-start response adds `409 CASE_INITIALIZATION_FAILED`, `503 TRANSACTION_ABORTED`, and `503 COORDINATOR_UNAVAILABLE`, and returns `state: ready` when the case opened within the request.
- In two-phase mode, the end-shift response uses `200`, `409 SESSION_CHANGED`, `409 PROGRESSION_REJECTED`, `503 TRANSACTION_ABORTED`, and `503 COORDINATOR_UNAVAILABLE`, as release v5.0.5 did, and never `202`.
- The listing shows both protocols, with `protocol` on each item.
- Every PostgreSQL cluster sets `max_prepared_transactions` to 100 again.

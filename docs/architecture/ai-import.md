# AI-assisted job description import — proposed architecture

**Status:** Approved architecture; additive revision `0006_ai_budget_ledger`
follows `0005_user_profile` and passed a reported isolated PostgreSQL test run.
AI remains disabled. The design review was recorded on 2026-12-14 at `c01ca4f`.
See the [milestone log](../ai-import-development-log.md) and [decisions](decisions/ai-001-global-budget-serialization.md).

## Existing implementation and boundary

The backend has [strict pasted-text and preview contracts](../../backend/app/import_schemas.py)
and a [pure, default-disabled budget policy](../../backend/app/ai_budget_policy.py).
The request is limited to 24,000 UTF-8 bytes; the preview suggests company,
job title, and location without status, application date, or user identity.
The policy fixes a EUR 10 monthly authorization cap and EUR 8 default warning,
using integer micro-euros and UTC month starts. The 64 focused offline tests
for these two modules passed during Task 2B.1. Revision `0006` and the ORM
source define the three ledger tables, with a default-suspended control row.
No import endpoint, provider integration, atomic reservation, dispatch worker,
settlement operation, or reconciliation procedure exists.
Manual entry and owner-scoped application CRUD remain the active path.

Existing database selection and migration guards remain authoritative. The
revision lineage is `0005_user_profile` → `0006_ai_budget_ledger`. At the
reported verification checkpoint, revision `0006` source had been authored and
passed isolated PostgreSQL integration testing in a disposable environment;
this does not assert a Git commit, production migration, or deployment.
Migration `0004` defines a dormant email outbox, which AI import
must not activate or reuse.

## Authored three-table schema and proposed ledger operations

All amounts are integer micro-euros. The application-wide cap is fixed at
10,000,000 per UTC calendar month; the warning threshold defaults to 8,000,000
and includes reserved plus settled liabilities. These are authorization
controls, not a guarantee of the provider's final invoice.

| Table | Schema source and proposed runtime use |
| --- | --- |
| `ai_budget_control` | Singleton `id SMALLINT PRIMARY KEY CHECK (id = 1)`; suspension and `recovery_required` flags, bounded reason code, `generation BIGINT`, nullable designated-worker UUID and recovery-verification timestamp, update timestamp. Revision `0006` seeds one row with suspension and recovery required, reason `not_activated`, generation 0 and no worker or verification timestamp. The check requires a suspended row to have recovery required and a non-`none` reason; a non-suspended row requires reason `none`, a designated worker and recovery verification. Missing or unreadable control state must deny future AI work. |
| `ai_budget_months` | `month_start_utc DATE PRIMARY KEY` constrained to day 1; `reserved_micro_eur BIGINT NOT NULL` in `[0, 10000000]`; `settled_micro_eur NUMERIC(38,0) NOT NULL` and nonnegative; `aggregate_valid BOOLEAN NOT NULL`; timestamps. An invalid aggregate is never presented as authoritative. |
| `ai_budget_attempts` | UUID primary key; `request` or `incident` kind; month FK and nullable user FK with `ON DELETE SET NULL`; nullable UUID idempotency key and versioned 32-byte fingerprint; state and timestamps. Requests reserve 1–10,000,000 micro-euros; incidents reserve zero, have no user/key/fingerprint or dispatch claim, and require an incident code. Settled rows carry exactly one nonnegative ordinary BIGINT charge or exceptional `NUMERIC(38,0)` charge. The exceptional value exceeds signed BIGINT and requires `individual_overflow` or `unexpected_charge` classification. Claimed requests use a dispatch-owner UUID, nonnegative BIGINT generation, claim time and normally a provider-request UUID; the nullable provider reference is bounded to 128 characters. `(user_id, idempotency_key)` and non-null `provider_request_id` are unique; `(month_start_utc, state, created_at)` is indexed. |

Schema checks pair fingerprint, key version, and idempotency key while replay
is supported, require exactly one charge representation for settlement, and
require no charge fields for reserved, uncertain or released rows. A claimed
request has owner, generation and claim time together. The schema requires an
uncertain row's code and timestamp together; a future service must establish
no-charge evidence before release. Identity erasure is limited to settled or
released attempts and clears user, key, fingerprint and provider identifiers;
unresolved attempts retain reconciliation-critical references until approved
alternative evidence exists. No job text, prompt, response, API key,
raw provider error, or bearer token belongs in these tables or ORM reprs.
Database checks cannot alone make dispatch fields immutable; conditional writes
and restricted mutation permissions must enforce that rule.

```mermaid
erDiagram
    USERS o|--o{ AI_BUDGET_ATTEMPTS : initiated
    AI_BUDGET_MONTHS ||--o{ AI_BUDGET_ATTEMPTS : accounts_for
    AI_BUDGET_CONTROL {
        smallint id PK "singleton = 1"
        boolean suspended
        boolean recovery_required
        string reason_code
        uuid designated_worker_id "nullable"
        bigint generation
        datetime recovery_verified_at "nullable"
        datetime updated_at
    }
    AI_BUDGET_MONTHS {
        date month_start_utc PK
        bigint reserved_micro_eur
        numeric settled_micro_eur "NUMERIC(38,0)"
        boolean aggregate_valid
        datetime created_at
        datetime updated_at
    }
    AI_BUDGET_ATTEMPTS {
        uuid id PK
        date month_start_utc FK
        int user_id FK "nullable after deletion"
        string attempt_kind "request or incident"
        uuid idempotency_key "nullable after erasure"
        binary fingerprint "32 bytes; nullable after erasure"
        string fingerprint_key_version
        string state
        bigint reserved_micro_eur
        bigint actual_micro_eur "nullable"
        numeric exceptional_actual_micro_eur "NUMERIC(38,0); nullable"
        string incident_code "nullable"
        uuid dispatch_owner "nullable"
        bigint dispatch_generation "nullable"
        datetime dispatch_claimed_at "nullable"
        uuid provider_request_id "nullable; unique when present"
        string provider_reference "nullable"
        string uncertainty_code "nullable"
        datetime uncertain_at "nullable"
        datetime finalized_at "nullable"
        datetime identity_erased_at "nullable"
        datetime created_at
        datetime updated_at
    }
```

## Authorization, dispatch, and accounting

Every ledger mutation locks the control row first, then affected month rows
in chronological order, then the attempt. Duplicate lookup under the control
lock precedes month creation; a duplicate with a matching retained fingerprint
returns the existing state without another reservation or provider call.
Unique-key conflict handling must likewise return the committed attempt or
fail closed. The reservation and irreversible dispatch claim each commit
before an external call. No database lock is held during that call.

```mermaid
sequenceDiagram
    actor User
    participant API as Authenticated API
    participant DB as PostgreSQL ledger
    participant Worker as Designated worker (proposed)
    participant Provider as AI provider (not integrated)
    User->>API: Preview request with UUIDv4 idempotency key
    API->>DB: Lock control and check suspension and prior months
    API->>DB: Look up key and, only if new, create month, reserve, and insert
    alt Existing duplicate attempt
        DB-->>API: Existing state without a new reservation
        API-->>User: No new dispatch
    else Denied reservation
        DB-->>API: Insufficient capacity or failed eligibility
        API-->>User: No dispatch
    else Ambiguous reservation commit
        DB-->>API: Commit outcome unknown
        API-->>User: No dispatch and verify ledger before recovery
    else Definitely committed new reservation
        DB-->>API: New attempt committed
        API->>Worker: Committed new attempt identifier
        Worker->>DB: Lock control, month, and attempt, then recheck and claim once
        alt Denied dispatch claim
            DB-->>Worker: Ineligible or suspended with no claim
            Worker-->>API: No provider call
        else Ambiguous dispatch-claim commit
            DB-->>Worker: Commit outcome unknown
            Worker-->>API: Quarantine without a provider call
        else Definitely committed eligible dispatch claim
            DB-->>Worker: Exclusive claim committed
            Worker->>Provider: Initiate one bounded request outside DB transaction
            Provider-->>Worker: Result, definite failure, or uncertainty
            Worker->>DB: Settle, evidence-based release, or retain uncertainty
        end
    end
```

Only a definitely committed **new** reservation followed by a definitely
committed eligible claim permits the designated worker to initiate a provider
request. Dispatch claiming must recheck suspension, account eligibility,
attempt state, current-month restrictions, and unresolved prior-month
liabilities. A call
already authorized by a definitely committed claim may finish and settle after
suspension, but no new claim may begin. A claim with an ambiguous commit never
authorizes a provider call, even if a later read finds it committed. It is
quarantined for evidence-based reconciliation; ownership is never
automatically reassigned. One designated dispatch worker is the initial MVP
restriction, backed by durable unresolved-attempt tracking and mandatory
recovery verification. It does not ensure exactly-once provider execution.

```mermaid
stateDiagram-v2
    state "Reserved, unclaimed" as ReservedUnclaimed
    state "Reserved, claimed" as ReservedClaimed
    [*] --> ReservedUnclaimed: committed reservation
    ReservedUnclaimed --> ReservedClaimed: definite irreversible claim
    ReservedUnclaimed --> Released: established non-dispatch and no liability
    ReservedClaimed --> Settled: verified actual charge
    ReservedClaimed --> Released: reliable no-charge evidence
    ReservedClaimed --> Uncertain: unknown acceptance or charge
    Uncertain --> Settled: reconciled charge
    Uncertain --> Released: reconciled no-charge evidence
    Settled --> [*]
    Released --> [*]
    note right of ReservedClaimed
        Claim is never reassigned.
        No automatic redispatch.
    end note
    note right of Uncertain
        Liability stays reserved.
        No automatic redispatch.
    end note
```

```mermaid
flowchart LR
    control["1. Lock singleton control row"] --> months["2. Lock affected UTC month rows<br/>oldest first"]
    months --> attempt["3. Lock attempt row"]
    attempt --> commit["Commit or roll back ledger changes"]
    commit -.-> provider["Provider call only after definite<br/>reservation and claim commits"]
    classDef boundary fill:#fff4df,stroke:#9b7226,color:#4d3916
    class provider boundary
```

An absent or unreadable control row prevents reliable AI ledger operations and
fails closed; it is not evidence that suspension was persisted. A readable
`suspended = true` row denies new reservations and dispatch claims, while
allowing valid settlement, evidence-based release, and authorized
reconciliation under the same lock order. Manual application management is
independent. Reservation is denied if the control row is suspended, any month
aggregate is invalid (including a prior month), any prior-month liability
remains unresolved, or the current month's
settled plus reserved plus proposed amount exceeds the cap. The control lock
serializes these checks with reconciliation across month boundaries.
Ordinary settlement requires a valid prior dispatch claim and verified actual
charge. Unclaimed reservations may be released only after establishing both
non-dispatch and absence of liability; claimed attempts require reliable
no-charge evidence. Uncertain liabilities remain reserved until evidence-based
reconciliation. Unexpected charges outside the expected lifecycle trigger
incident handling and suspension, never silent omission. Settlement records
verified actual charges even when they exceed a reservation or the cap; those
overages durably suspend new AI spending in the same transaction.
If a monthly sum cannot fit `NUMERIC(38,0)`, the attempt retains its actual
charge, the month becomes `aggregate_valid = false`, and control is suspended;
the aggregate is marked non-authoritative. Attempt-level actual liabilities
remain preserved. An invalid aggregate blocks new authorization and dispatch
across calendar months. Its validity may be restored only after accurate
reconstruction and verification of the internal total; external billing
reconciliation alone cannot make an inaccurate internal aggregate valid. If
accurate reconstruction is impossible, spending remains suspended. Resumption
requires authorized recovery verification and durable control-state updates.
The exceptional path requires explicit implementation and fault-injection tests
before live provider activation.
The pure policy accepts settled values only through signed BIGINT maximum:
an aggregate above that range must be denied without calling its capacity
function. Never clamp a liability to fit a policy or column.

Database failure is not a persisted suspension. On an unknown or failed
commit, the process stops AI work; recovery must establish the committed
state and provider billing evidence before any worker resumes. An unresolved
attempt is not released merely because its age or lease expired. The manual
application form and CRUD remain usable when AI is unavailable.

## Privacy, verification, and activation gates

The request fingerprint is a dedicated-key, versioned HMAC over unambiguous
length-prefixed user ID, contract version, and exact validated UTF-8 text.
Its key is never stored in the ledger. Idempotency is scoped to the user and
bounded by retention: after approved erasure, reuse of an old key cannot
reliably be recognized. Account deletion may null the FK but must not remove
unresolved billing evidence. Retention and deletion periods require legal and
privacy review; this design alone does not establish GDPR compliance.

1. **Migration source and isolated verification:** Additive revision
   `0006_ai_budget_ledger`, its ORM schema, stack table allowlist and disposable
   PostgreSQL fixture expectations were authored together.
   The operator reports successful isolated PostgreSQL integration verification
   at revision `0006`. Schema checks do not implement or prove runtime ledger
   authorization and concurrency.
2. **Future migration execution:** Review the source and checks, verify the
   exact isolated target and current revision, then obtain separate approval
   for each database operation. The reported disposable test run does not
   authorize another migration or establish production deployment.
3. **Live provider activation:** Implement and verify ledger operations,
   concurrency controls, fault-injection tests, privacy decisions, provider
   billing evidence, reconciliation, and recovery enforcement. Separately
   approved isolated PostgreSQL tests must cover cap and month-boundary races,
   duplicates, claims, rollback, and migration guards. Verify pricing and
   exchange-rate assumptions, provider idempotency evidence, designated-worker
   enforcement, and provider-level spending safeguards. AI remains disabled
   until these controls exist. Neither the application authorization cap nor a
   single worker independently guarantees an exact EUR 10 provider invoice.

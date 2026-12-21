# Phase 2F.1 — AI import foundation milestone log

This log records source milestones and remaining gates. The [architecture
proposal](architecture/ai-import.md) and its six linked ADRs contain the design;
this log does not authorize provider calls, migrations, or infrastructure work.

| Checkpoint | Evidence | Status |
| --- | --- | --- |
| Task 1 — import preview contracts | Commit `86a0836`; strict pasted-text request and unsaved company/title/location suggestions | Implemented offline; no endpoint or provider |
| Task 2B/2B.1 — budget policy | Commit `c01ca4f`; default-disabled configuration, fixed EUR 10 authorization cap, EUR 8 warning, UTC months, BIGINT-bounded settled liabilities | Implemented offline; 64 focused tests passed during Task 2B.1; atomic reservation remains unimplemented |
| Task 2C — ledger architecture and schema | [Architecture](architecture/ai-import.md), [AI-001](architecture/decisions/ai-001-global-budget-serialization.md) through [AI-006](architecture/decisions/ai-006-designated-worker.md); additive revision `0006_ai_budget_ledger` follows `0005_user_profile` | Schema source authored and verified in a disposable PostgreSQL run; runtime ledger operations and AI activation pending |
| Isolated verification — operator-reported | Offline regression: 1,552 passed in 81.84s; isolated PostgreSQL integration: 37 passed in 186.47s; 1,589 combined, zero failures | Revision `0006_ai_budget_ledger` verified in the disposable PostgreSQL test run; one existing Starlette/httpx deprecation warning per suite |

Revision `0006_ai_budget_ledger` is additive after `0005_user_profile`.
At the reported verification checkpoint, its source and tests had been authored;
this record makes no claim about a later Git commit or production deployment.
The operator reports that
the revised disposable [PostgreSQL test harness](architecture/decisions/infra-001-postgres-test-network-and-recovery.md)
completed creation, provisioning, six database identity checks, integration
tests, and normal cleanup. Independent post-cleanup name checks found no matching
container or network; the temporary shell variables were cleared. The earlier
failed environment was separately recovered, with its failed receipt preserved.
Failed-state recovery under the revised harness remains unverified live. AI
remains disabled; these tests do not establish atomic reservation, dispatch,
settlement, or provider behavior.

## Review findings BD-001 through BD-006

| Finding | Classification and resolution |
| --- | --- |
| BD-001 — settled liabilities above cap | **Corrected implementation defect:** the first pure validator capped settled liabilities at EUR 10. Commit `c01ca4f` allows nonnegative settled amounts through signed BIGINT maximum while keeping reservations capped. Ledger schema was authored for revision `0006`; accounting operations remain unimplemented. |
| BD-002 — ambiguous dispatch claim | **Design finding:** an unknown claim-commit outcome never authorizes a provider call; quarantine for reconciliation. No dispatch code exists. |
| BD-003 — claim-time eligibility | **Design finding:** recheck suspension, account eligibility, attempt state, and month restrictions before a new claim. Previously authorized in-flight calls may settle. Concurrent account deactivation remains a live-integration risk to resolve. |
| BD-004 — aggregate overflow | **Design finding:** preserve actual attempt charge, mark month aggregate invalid, suspend spending, and reconcile. The exact exceptional SQL path remains to implement and test. |
| BD-005 — erasure and replay | **Design finding:** retain reconciliation-critical data on unresolved attempts; allow later identity erasure with state-specific constraints. Idempotency cannot be guaranteed after erasure; legal retention remains unresolved. |
| BD-006 — failed durable suspension | **Design finding:** a failed database transaction is not persisted suspension. Stop AI activity and verify ledger and provider state before recovery. No recovery procedure exists yet. |

## Remaining gates

The additive `0006_ai_budget_ledger` migration, ORM schema and test-guard source
were authored and passed the reported isolated verification. Any new migration execution requires
separate target-specific approval. Before activating a provider, implement and
verify atomic ledger operations, exclusive dispatch, settlement, durable
suspension, designated-worker enforcement, reconciliation and recovery controls,
privacy retention decisions, provider pricing/billing checks, and separately
approved PostgreSQL concurrency verification. Manual application entry stays
available. Neither the EUR 10 application authorization cap nor a single
worker independently guarantees an exact provider invoice.

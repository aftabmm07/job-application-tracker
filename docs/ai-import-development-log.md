# Phase 2F.1 — AI import foundation milestone log

This log records source milestones and remaining gates. The [architecture
proposal](architecture/ai-import.md) and its six linked ADRs contain the design;
this log does not authorize provider calls, migrations, or infrastructure work.

| Checkpoint | Evidence | Status |
| --- | --- | --- |
| Task 1 — import preview contracts | Commit `86a0836`; strict pasted-text request and unsaved company/title/location suggestions | Implemented offline; no endpoint or provider |
| Task 2B/2B.1 — budget policy | Commit `c01ca4f`; default-disabled configuration, fixed EUR 10 authorization cap, EUR 8 warning, UTC months, BIGINT-bounded settled liabilities | Implemented offline; 64 focused tests passed during Task 2B.1; no ledger or atomic reservation |
| Task 2C — ledger architecture | [Proposed architecture](architecture/ai-import.md), [AI-001](architecture/decisions/ai-001-global-budget-serialization.md) through [AI-006](architecture/decisions/ai-006-designated-worker.md) | Documentation only; not migrated or active |

## Review findings BD-001 through BD-006

| Finding | Classification and resolution |
| --- | --- |
| BD-001 — settled liabilities above cap | **Corrected implementation defect:** the first pure validator capped settled liabilities at EUR 10. Commit `c01ca4f` allows nonnegative settled amounts through signed BIGINT maximum while keeping reservations capped. No database accounting exists yet. |
| BD-002 — ambiguous dispatch claim | **Design finding:** an unknown claim-commit outcome never authorizes a provider call; quarantine for reconciliation. No dispatch code exists. |
| BD-003 — claim-time eligibility | **Design finding:** recheck suspension, account eligibility, attempt state, and month restrictions before a new claim. Previously authorized in-flight calls may settle. Concurrent account deactivation remains a live-integration risk to resolve. |
| BD-004 — aggregate overflow | **Design finding:** preserve actual attempt charge, mark month aggregate invalid, suspend spending, and reconcile. The exact exceptional SQL path remains to implement and test. |
| BD-005 — erasure and replay | **Design finding:** retain reconciliation-critical data on unresolved attempts; allow later identity erasure with state-specific constraints. Idempotency cannot be guaranteed after erasure; legal retention remains unresolved. |
| BD-006 — failed durable suspension | **Design finding:** a failed database transaction is not persisted suspension. Stop AI activity and verify ledger and provider state before recovery. No recovery procedure exists yet. |

## Remaining gates

Before authoring an additive migration after `0005_user_profile`, finalize
aggregate-overflow incident handling, erasure constraints, account-deletion
behavior, and source-level migration/test-guard updates. Before activating a
provider, implement atomic ledger operations, exclusive dispatch, durable
suspension, one designated worker, reconciliation and recovery controls,
privacy retention decisions, provider pricing/billing checks, and separately
approved PostgreSQL concurrency verification. Manual application entry stays
available. Neither the EUR 10 application authorization cap nor a single
worker independently guarantees an exact provider invoice.

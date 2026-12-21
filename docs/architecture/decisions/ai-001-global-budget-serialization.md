# AI-001 — Global budget serialization

**Status:** Approved design; not implemented. See [AI import architecture](../ai-import.md).

## Decision

Use one persistent control row, locked with PostgreSQL `SELECT ... FOR UPDATE`,
for every AI authorization, dispatch claim, settlement, and reconciliation.
Lock affected UTC month rows in chronological order, then the attempt row.
If the control row is missing or unreadable, AI ledger operations cannot be
verified and fail closed; this does not establish that suspension was persisted.
A readable suspended row denies new reservations and dispatch claims but permits
valid settlement, evidence-based release, and authorized reconciliation under
the required lock order. Deny new authorization or dispatch when unresolved
prior-month liabilities or invalid month aggregates exist. Manual application
management remains independent. The EUR 10 monthly cap is fixed in policy;
the EUR 8 warning includes settled and reserved amounts.

## Why and limits

A singleton row gives a visible, durable synchronization point. A transaction
advisory lock would also serialize cooperating writers but is easier to omit
or use with a mismatched key. Every future writer must follow this lock order;
offline SQLite checks cannot prove PostgreSQL concurrency behavior. The pure
budget-capacity function is a snapshot check, not an atomic reservation.

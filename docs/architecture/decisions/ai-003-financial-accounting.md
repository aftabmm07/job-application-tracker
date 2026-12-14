# AI-003 — Financial accounting and overflow protection

**Status:** Approved design; not implemented. See [AI import architecture](../ai-import.md).

## Decision

Use integer micro-euros: BIGINT for each actual charge and reservation,
`NUMERIC(38,0)` for a UTC month's settled aggregate. The authorization cap is
10,000,000 micro-euros; a verified actual charge may exceed its reservation or
the cap. Preserve that attempt-level liability and suspend new AI spending.
If an aggregate cannot be represented, persist the actual charge and mark the
aggregate invalid in the same transaction. An invalid aggregate is never an
authoritative total and blocks new authorization and dispatch across calendar
months. Actual attempt-level liabilities remain preserved. Restore aggregate
validity only after accurate reconstruction and verification of the internal
total. External billing reconciliation alone does not repair an inaccurate
internal aggregate. If accurate reconstruction is impossible, spending remains
suspended; resumption requires authorized recovery verification and durable
control-state updates. An aggregate above signed BIGINT range is denied by the
authorization layer without passing it to the current BIGINT-limited pure policy.

## Why and limits

Clamping a charge would hide financial exposure. The exceptional overflow
path, aggregate recomputation, and provider-currency reconciliation need
explicit implementation and tests. An internal EUR 10 authorization cap does
not independently guarantee the provider's final invoice.

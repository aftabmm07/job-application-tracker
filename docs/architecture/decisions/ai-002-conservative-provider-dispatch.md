# AI-002 — Conservative provider dispatch

**Status:** Approved design; not implemented. See [AI import architecture](../ai-import.md).

## Decision

Commit the reservation, then an irreversible, exclusive dispatch claim before
making one provider call. Claiming rechecks global suspension, account
eligibility, state, month restrictions, and unresolved prior-month liabilities.
No database transaction or lock spans the external call. A claim with an
ambiguous commit outcome never authorizes that process to call the provider;
quarantine it for reconciliation even if a later read finds it committed.
Never automatically reassign a claimed attempt or redispatch after uncertainty.

## Why and limits

This favors a stranded reservation over an accidental second bill. A call
already authorized by a definitely committed claim may settle after suspension;
no new claim starts. Exactly-once ledger transitions and exclusive automatic
claiming do not prove exactly-once external execution. Provider idempotency
and charge evidence require separate verification.

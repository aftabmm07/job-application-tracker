# AI-005 — Failure recovery and reconciliation

**Status:** Approved design; not implemented. See [AI import architecture](../ai-import.md).

## Decision

Keep uncertain charges reserved until evidence-based settlement or definite
no-charge release. Persist application-wide suspension following unexpected
charges, accounting discrepancies, or invalid aggregates. Never infer that a
failed transaction persisted suspension. On database failure or ambiguous
commit, stop AI work and require recovery verification of ledger state and
provider evidence before resuming. Manual application management remains
independent of AI availability.

## Why and limits

Automatic timeout release or redispatch can conceal or duplicate billing.
Suspension recovery needs an authorized, audited procedure and fault-injection
tests. Provider billing may follow different dates, exchange rates, or fees;
application-side authorization cannot guarantee the provider invoice.

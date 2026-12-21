# AI-004 — Idempotency and data privacy

**Status:** Approved design; not implemented. See [AI import architecture](../ai-import.md).

## Decision

Require a user-scoped UUIDv4 idempotency key and unique ledger constraint.
Compare a versioned HMAC-SHA-256 fingerprint, made with a dedicated key over
length-prefixed user ID, contract version, and exact validated UTF-8 request
bytes, before returning an existing attempt. Do not store job text, prompts,
responses, or secrets in the ledger. Erase identity fields and optional
provider references only after financial resolution and an approved retention
decision; unresolved attempts retain reconciliation-critical evidence.

## Why and limits

Concurrent duplicates must resolve to one attempt and never cause a second
automatic dispatch. HMAC key rotation must preserve verification for the
supported idempotency period. After erasure, an old key cannot reliably be
recognized upon reuse: the guarantee is bounded by retention. Account deletion
and retention periods require privacy and legal review; a nullable user FK
preserves financial totals without claiming that all remaining data is anonymous.

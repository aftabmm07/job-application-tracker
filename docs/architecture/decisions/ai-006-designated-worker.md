# AI-006 — One designated dispatch worker for the initial MVP

**Status:** Approved design; not implemented. See [AI import architecture](../ai-import.md).

## Decision

Initially permit live provider dispatch from one designated worker only.
Persist every unresolved attempt and require reconciliation/recovery
verification before that worker resumes after a failure. The database claim
remains irreversible and exclusive; the worker count is an additional
operational restriction, not a replacement for transaction predicates.

## Why and limits

One worker reduces the initial operational surface but cannot prevent an
ambiguous provider acceptance, duplicate process startup, crash, or database
failure. Worker designation, startup fencing, unresolved-attempt inspection,
and single-worker enforcement still require implementation and verification.

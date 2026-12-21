# INFRA-001 — Disposable PostgreSQL test networking and failed recovery

**Status:** Operator-reported isolated PostgreSQL 17 run verified the corrected
normal lifecycle through controlled cleanup; revised failed-state recovery
remains unverified live. No current resource state is implied.

The host-based PostgreSQL test harness requests a dedicated bridge and a fixed
`127.0.0.1:55433` publish. In an observed Docker Desktop/WSL run, the PostgreSQL
container on an internal bridge became healthy while Docker reported no actual
published port. The harness correctly refused to connect. The exact Docker
networking mechanism was not established. The operator later removed that
failed container and network through controlled manual recovery, retaining the
private failed receipt.

For this disposable harness only, use a dedicated **non-internal** bridge with
inter-container communication disabled, IPv6 disabled and exactly one verified
PostgreSQL member while running. The network must have zero members before
startup and after exit. This dedicated bridge does not guarantee outbound isolation.
Verify immutable IDs, labels, tmpfs, configured and actual loopback port bindings,
then perform a bounded host TCP probe during creation. Later database connections
recheck provenance; PostgreSQL identity is verified separately on every
physical connection. A non-internal bridge may allow outbound traffic from the
container; that increased exposure is accepted for this test environment only.
It does not change application Compose networking or authorize protected data
access. A containerized runner on an internal bridge remains an unimplemented,
more complex alternative.

The receipt's approved configuration contains an exact
`host-loopback-bridge-v2` architecture marker. Its envelope format stays at
version 1 for browser and reporting consumers. Historical receipts without the
new marker fail validation; they are never rewritten or adopted.

New receipts use the effective Linux user's private persistent state directory,
outside `/tmp` and the repository. A stable 0600 lock file protects atomic
receipt replacement; receipt contents and directory metadata are synchronized
before the next operation. The two-hour authorization limit is unchanged.
The writer checks temporary, destination and installed receipt identity around
replacement; uncertain persistence blocks subsequent harness mutations. The
returned immutable container ID is persisted before metadata inspection, then
the creation timestamp is persisted before startup. A failure immediately after
Docker creation can still precede ID persistence and requires manual review.
Expired receipts remain evidence, never authority to resume. Historical
temporary receipts are not migrated or adopted. The later offline regression
and normal-lifecycle isolated PostgreSQL run passed; failed-state recovery
under the revised harness still requires separate live verification. The
earlier missing-receipt run required exceptional, separately approved one-time
recovery; that approval cannot be reused.

A later approved creation reached `CONTAINER_CREATE` on the non-internal bridge.
The container was `created` and not running; Docker had not allocated its runtime
network endpoint, so its sole expected attachment reported an empty `NetworkID`
and empty endpoint/address fields. The network had zero members. The prior
validator rejected the empty ID before `docker start`. The operator reports
controlled removal of both resources and preservation of the failed receipt.
The source now accepts this metadata only in the never-started `created` state,
when `EndpointID`, `IPAddress`, `Gateway` and `MacAddress` are individually empty;
IPv6 is independently disabled at network level.
Running attachments require the exact immutable network ID; exited containers
may be detached or retain the expected attachment with that exact ID. Host
network mode, names, labels, storage, ports and network membership checks remain.
Static regression source was added. At that historical checkpoint, network and
container creation were observed while startup, runtime port publication, host
TCP reachability and PostgreSQL connectivity remained unverified. A later
operator-reported run completed those normal-lifecycle checks. The residual
context-resolution race between separate Docker calls remains outside this guard.

Normal cleanup cannot consume failed receipts. Separately approved failed-state
recovery locks an unexpired private receipt and verifies the recorded Docker
daemon, immutable resource IDs, labels, storage and network membership before
each scoped mutation. It can remove an identified container and its own empty
network, or an identified empty network only when a valid failed receipt records
the immutable network ID and `NETWORK_CREATE` failure stage, records no container
ID, confirms the expected container name is absent, and verifies exact ownership
and empty network membership. Missing
or ambiguous provenance, extra members, an expired receipt or interrupted lease
stops recovery. It never deletes by name, force-removes, removes volumes or
requires PostgreSQL availability. An interrupted recovery remains leased for
manual review; successful recovery retains an audit tombstone without the
disposable password. The original creation/operation failure code remains
separate from any recovery failure code. Normal cleanup revalidates the stopped
container and confirms full-ID resource absence. Inspection failure never
counts as absence. Normal cleanup was verified in the later disposable run;
revised failed-state recovery remains unverified live;
separate Docker calls cannot eliminate administrator races.
Missing or malformed network membership metadata is refused; zero membership
must be explicit. Protected PostgreSQL environment keys must be unique.
Keyboard interruption retains a recovery lease when persistence succeeds; if
persistence is uncertain, the last durable lease blocks automatic retry.
Terminal success uses a separate receipt value, so interruption near final
replacement does not overwrite a possibly committed terminal tombstone. These
source-level corrections passed the later reported offline regression. Their
failure-injection cases do not prove live failed-state recovery.

The operator reported 1,552 offline tests and 37 isolated PostgreSQL integration
tests passed, with zero failures and one existing Starlette/httpx deprecation
warning per suite. The disposable run verified six database identities and
Alembic revision `0006_ai_budget_ledger`, then completed controlled normal
cleanup; independent name checks found no matching container or network.
The migration source and related tests remain uncommitted at the documented
working-tree checkpoint. This does not verify AI ledger concurrency, dispatch,
settlement or provider behavior, and does not authorize another run.

Recovery has two narrowly scoped metadata exceptions: a known unpublished
runtime port on a running failed container and the deferred network endpoint
of a never-started `created` container. Normal provisioning and running
validation keep exact port and runtime network-ID checks.

Creation and recovery expose fixed stage codes, not raw Docker errors or
credentials. Any new provisioning, recovery or database test run requires
separate operator approval under the [integration-test runbook](../../postgres-integration-tests.md).

# Receipt-bound PostgreSQL 17 tests — NOT APPROVED TO PROVISION

Task #61.3F changes harness/tests/documentation only. Obtain a **second read-only
safety review**, then separate explicit approval for every infrastructure and
PostgreSQL operation below. Nothing here authorizes execution. Never use project
Compose, `job-tracker-db`, `postgres_data`, backups, restore/rehearsal databases,
or `scripts.rehearse_postgres` for these tests.

## What the workflow enforces

Creation generates a fresh 128-bit run ID, separate 256-bit password, and random
receipt nonce internally. It refuses inherited run/credential/receipt variables;
there is no option to adopt a container. New receipts use the effective Linux
user's persistent home directory at
`~/.local/state/jobtracker-postgres-tests/<run-id>/receipt.json`,
outside the repository and `/tmp`. The application-owned receipt directories are
0700 and the receipt and stable lock files are 0600. The stable lock remains held
while an atomically replaced receipt is synchronized. Symlinks, hardlinks, wrong
ownership/permissions, modified approved configuration, and receipts older than
two hours are rejected. Expiry ends authorization without deleting the retained
evidence or renewing the lease. Historical `/tmp` receipts are not searched,
migrated or adopted. Do not print, copy, commit or upload receipts: they hold the
disposable password. Restrictive permissions are not encryption.
Receipt replacement checks the synchronized temporary file, expected destination,
and installed file identities. A failed or uncertain write stops further harness
mutations. Separate filesystem checks cannot eliminate hostile same-user races.

The generated PostgreSQL role is a superuser only inside this new disposable
cluster, allowing its test databases to be created. It is never a project or
production credential.

The receipt binds the run and approved settings, including the exact
`host-loopback-bridge-v2` network architecture, to the Docker context, local
Unix-socket endpoint, daemon ID, image ID, network ID and immutable container ID.
Remote SSH/TCP contexts and Docker endpoint environment overrides are rejected.
Immediately before each network/container mutation, the context/endpoint tuple is
rechecked, the daemon ID is checked through the saved Unix endpoint, and the
mutation uses `--host <saved-unix-endpoint>` instead of resolving a mutable context.
A privileged process replacing that socket/daemon between checks remains outside
the trusted-host boundary; these checks cannot make separate Docker RPCs atomic.
This supports local Linux/WSL Docker through a local Unix socket; other platforms
need a separately reviewed adaptation. A hostile same-user process, Docker
administrator, or Unix-socket proxy is outside this protection boundary.

Creation checks exact container/network names and reserves `127.0.0.1:55433`
before any network/container creation. Failed Docker queries never mean "absent".
Docker performs the final atomic name/binding checks; port races fail closed.
The immutable container ID is recorded only after `docker create` succeeds and
is persisted immediately before metadata inspection and again with its creation
timestamp **before `docker start`**, which initializes PostgreSQL. A failure
between successful creation and the first receipt write can still leave an
unrecorded container requiring separate manual review.
Only the newly created container is started. A bounded Docker health check waits
for its loopback PostgreSQL readiness; no external PostgreSQL connection occurs
in the creation helper. Creation approval therefore includes initialization and
readiness probes inside this new disposable container.

There is no automatic stop/remove/replacement after any failure. A failed create
may leave a network or stopped container, and its receipt is marked failed.
Creation failures print only the private receipt's path to stderr (visible even
when stdout is captured); they never print its contents or credentials. Use that
locator to request recovery review, not to reset state or authorize cleanup.
A hard kill before this diagnostic can still leave an undisplayed receipt in the
owner-only run directory; discovering those resources needs separate review.
Partial provisioning likewise becomes failed, not an invitation to retry/adopt.
Request a separately reviewed recovery procedure for those exact resources.

Operations acquire an exclusive stable lock file and a fresh nonce bound to the
operator PID, Linux boot ID and process start time. A nonce only authorizes the
current operation while that process lives. State transitions are single-use:

`created → provisioned → validated → tested → consumed`

Intermediate leases are `provisioning`, `validating`, `testing`, and `cleaning`.
Repeated operations, overlapping operations, interrupted leases, failed/expired
receipts and consumed receipts are refused. Cleanup is also allowed from a valid
created/provisioned/validated state, with separate approval. Any completed pytest
process produces state `tested`, and its exit code is propagated unchanged:
0 is success, 1 is failed tests, 2 is interruption, 3 is an internal error,
4 is a usage error, and 5 means no tests collected. `tested` records an attempted
run, not a passing verdict. A subprocess exception/timeout instead produces
`failed`, requiring recovery review. Interrupted persistence retains the last
durable lease where available; uncertain outcomes require separate review. Never
edit a receipt to reset state.

## Network and storage arrangement

Each run creates its **own non-internal user-defined bridge**, with inter-container
communication disabled (`com.docker.network.bridge.enable_icc=false`) and default
host binding `127.0.0.1`. The dedicated network must show zero members before
container startup and after container exit, and exactly the approved container
while it is running. No existing network is attached. PostgreSQL is published
only at **127.0.0.1:55433**. Default networking,
extra members, changed network options or a different binding cause refusal.

The non-internal bridge may allow outbound traffic from the disposable container.
That trade-off was approved for the host-based harness after the internal bridge
failed to publish its requested host port on the observed Docker Desktop/WSL setup.
Separate bridges isolate unrelated containers; the exact published loopback binding
and a bounded host TCP probe are required during creation. Later database
connections rely on fresh resource-provenance checks and PostgreSQL identity
verification, not a repeated TCP probe. This is **not** complete host or outbound
isolation or protection from privileged
Docker users, modified host firewall rules, or every Docker Desktop networking
variation. See [Docker bridge documentation](https://docs.docker.com/engine/network/drivers/bridge/).
If localhost publishing fails, stop and review the platform; do not bypass the
configured/actual binding check. A later operator-reported run completed startup,
host reachability, PostgreSQL integration tests and normal cleanup under the
corrected source; other platform variations remain unverified.

The official [PostgreSQL 17 Bookworm Dockerfile](https://github.com/docker-library/postgres/blob/master/17/bookworm/Dockerfile)
uses `/var/lib/postgresql/data` for both PGDATA and VOLUME. The workflow verifies
those image settings and uses the inspected immutable image ID. Its only storage
mount is tmpfs at that path (`rw,nosuid,size=1g`), overriding the image volume.
Actual image, timestamps, mounts, labels, privilege settings, startup command,
network and both configured/actual port bindings are verified before PostgreSQL
access. Bind mounts, persistent volumes and shared containers are refused.
No Docker socket or host database paths are mounted.

## Database and reporting guards

Only `postgresql+psycopg`, literal `127.0.0.1:55433`, the generated role, and the
six exact databases `<role>_{api,fresh,legacy,bigint,char,timestamp}` are allowed.
`jobtracker_db`, port 5432, URL query overrides, DSNs, libpq services and unrelated
`PG*` environment overrides are rejected before DBAPI connection. An environment
run/password alone cannot authorize execution without a current receipt lease.
Every new physical connection verifies live Docker provenance before connecting,
then PostgreSQL 17, the server startup marker, database, role, public schema and
PGDATA before caller SQL. Migrations use these supplied connections, not .env
migration URLs. Do not start Uvicorn: its unused runtime engine uses port 5432;
API tests override the shared dependency and block accidental fallback calls.

The test command removes all inherited `PYTEST_*` settings before importing
pytest, then sets a fixed empty `PYTEST_ADDOPTS` and disables distribution plugin
autoload. This removes `PYTEST_PLUGINS`, `PYTEST_DEBUG` and other inherited pytest
injection/debug settings. Ini `addopts` is ignored by the runner, and the approved
reporting plugin is explicitly loaded early with `-p`. The required safe-reporting plugin enforces FD capture, short tracebacks,
no locals/full tracebacks/live logging, and refuses debuggers/debug logs.
Debug flags are also rejected before pytest can open a debug file.
Built-in pytest file logging is forced to the null device for both CLI and ini
settings before the logging plugin opens a file. Requested log files are neither
created nor truncated; unredacted records never reach those files. It redacts
registered/environment secrets, PostgreSQL URLs, password/token fields, bearer
and CSRF-sized tokens, full cookie lines, captured output and JUnit failure reports.
The parent captures and redacts child stdout/stderr again before displaying it.
Cookie assertions check booleans instead of printing complete header values.
Offline tests intentionally fail using synthetic secrets to exercise this path,
including inherited-plugin injection and CLI/ini file logging. This does not
sanction custom file handlers or third-party exporters.

Do not bypass the runner, enable shell tracing/SQL echo, add reporting plugins,
dump Docker inspection output, print receipts, use debugger/profiler artifacts,
or upload arbitrary raw logs. Redaction is defence in depth, not a guarantee for
arbitrary binary encodings, malicious plugins or custom external exporters.

## Historical blocker — Docker Desktop isolated-network connectivity (October 2026)

**Historical status:** The internal-network configuration failed. A later
operator-reported run of the corrected non-internal harness completed its normal
lifecycle and isolated PostgreSQL integration tests; the failure evidence below
remains relevant to why the network design changed.

An explicitly authorized attempt to create a disposable PostgreSQL 17 test environment encountered a networking incompatibility with the current Docker Desktop/WSL setup.

The disposable container was running and healthy, and Docker recorded the requested host binding `127.0.0.1:55433:5432`. However, inspection showed that the port was not actually published (`NetworkSettings.Ports` reported `{"5432/tcp": []}`). A direct TCP connection from WSL to the container's internal-network address also timed out.

The harness correctly refuses this configuration because its provenance validation requires the configured and actual port bindings to match.

**Historical verified offline results:** At an earlier source checkpoint, all
62 tests in `tests/test_postgres_provenance.py` passed, including missing-port
and internal-network regression checks. At that source-only checkpoint, later
cases had not yet run; the subsequent 1,552-test offline milestone below
supersedes that execution status.

**At that historical checkpoint, not verified:** Live PostgreSQL integration tests, database migrations against the disposable cluster, and the complete database-backed authentication workflow.

**Historical recovery:** The operator reports that the failed container and network
were removed after a separately controlled identity review. The private failed
receipt was preserved; it is not reusable. This record does not verify current
Docker state or authorize cleanup of any other resource.

**Source decision:** Use a dedicated non-internal bridge while retaining one-member
membership, disabled inter-container communication, IPv6 disabled, exact loopback
publishing, immutable IDs, receipt authorization and database identity guards.
The non-internal network and a container were created and inspected in a later
approved run. At that checkpoint, startup, runtime port publication, host TCP
reachability and PostgreSQL connectivity remained unverified. A subsequent
operator-reported run completed those normal-lifecycle checks.
Do not substitute
the original project database or bypass receipt authorization.

**Later observed pre-start failure:** In an approved run using the dedicated
non-internal bridge, Docker created the container but did not start it. The
configured network mode named the exact immutable network ID, while the sole
runtime network attachment had an empty `NetworkID`, endpoint ID and address
fields; the dedicated network had zero members. The pre-start provenance check
rejected that metadata at `CONTAINER_CREATE`. After separately controlled manual
recovery, both disposable resources were removed, their absence verified and
the failed receipt preserved. That evidence alone did not establish creation or
connectivity; the later successful normal-lifecycle run is recorded below.

The source now permits that deferred runtime endpoint **only while Docker reports
`Status=created` and `Running=false`**, with the exact configured network mode,
sole expected network name, empty `EndpointID`, `IPAddress`, `Gateway` and
`MacAddress` fields, and zero network members. Network-level IPv6 remains
independently disabled.
Running containers still require the exact runtime network ID and published
loopback port. Previously stopped (`exited`) containers may show no attachment
or the expected attachment with its exact network ID; an empty ID is refused.
Mocked regression cases reproduce the reported metadata and reject incorrect
IDs, names, lifecycle states and extra attachments. The later offline regression
passed, and the normal lifecycle was exercised against the disposable cluster;
failed-state recovery under the revised harness remains unverified live.

A containerized test runner on an internal network remains an unimplemented
alternative. See [INFRA-001](architecture/decisions/infra-001-postgres-test-network-and-recovery.md).

## Successful isolated verification — operator-reported

On the corrected harness, an approved disposable PostgreSQL 17 Bookworm run on
Docker Engine 29.8.2 (Linux amd64, WSL) used a dedicated non-internal bridge and
loopback port `55433`. Environment creation, provisioning, validation of all six
database identities, integration testing, and controlled normal cleanup
succeeded. Alembic revision `0006_ai_budget_ledger` was verified during the
isolated PostgreSQL suite. The operator reported 1,552 offline tests passed in
81.84s and 37 isolated PostgreSQL tests passed in 186.47s: 1,589 combined,
zero failures. Each suite emitted one existing Starlette/httpx deprecation
warning. Independent post-cleanup container and network name checks found no
matching resources; temporary shell variables were cleared. This is historical
execution evidence, not proof of current Docker state or approval for another
run. AI remains disabled. The tests do not establish unimplemented ledger
concurrency, dispatch, settlement, reconciliation or provider behavior.

## Failed-state recovery — separate approval required

The normal `cleanup` command never accepts a failed receipt. Before recovery,
explicitly opt in with `RUN_ISOLATED_POSTGRES_TESTS=1` in a dedicated shell and
identify the exact, separately approved receipt path. Do not rely on an inherited
`PG_TEST_RECEIPT` value or reconstruct a path from a run ID. Replace the
`<approved-absolute-receipt-path>` placeholder below with the reviewed exact private path;
the example is not an executable approval. The source provides
`recover` only for a valid, unexpired failed receipt with no active operation
lease. A separate operator review must establish the exact private receipt and
approved resource identities before authorizing this command:

```bash
RUN_ISOLATED_POSTGRES_TESTS=1 python -m scripts.postgres_test_environment recover --receipt "<approved-absolute-receipt-path>" --approve-isolated-operation --approve-failed-recovery
```

Recovery holds an exclusive receipt lock. It requires the saved Docker endpoint
and daemon, recorded immutable network ID and ownership labels. If a container
ID and creation timestamp were recorded, it verifies image, labels, tmpfs,
network and configured binding before stopping/removing that exact ID. It
permits two lifecycle-specific recovery exceptions: the known empty runtime
port binding for a running container, and a deferred network endpoint for a
never-started `created` container with the expected network name, empty runtime
ID and four empty endpoint/address fields. Neither exception applies to normal
running-container validation or to a previously stopped container.
An empty recorded network may be removed only when creation failed during the
network stage, before container creation, and after its ID, labels, options and
empty membership are verified. A container-create failure with no recorded
container ID remains ambiguous and requires manual review. No resource is removed
by name alone. Cleanup and recovery confirm full-ID absence using successful
inventories; an inspection failure never proves absence.
Missing or ambiguous IDs, extra members, expired receipts and interrupted
leases require manual review; never edit a receipt to retry. An interrupted
recovery stays leased. A successful recovery retains an audit tombstone but
erases its disposable password. No database connection is required for recovery.

Creation diagnostics use fixed safe stages: `PREFLIGHT`, `NETWORK_CREATE`,
`CONTAINER_CREATE`, `STARTUP`, `HEALTH`, `RUNTIME_BINDING`, `REACHABILITY`.
Refused recovery reports `RECOVERY_REFUSED`; interrupted recovery records
`RECOVERY_INTERRUPTED` separately from the original failure code. No raw subprocess output,
receipt nonce, password or connection URL is displayed. Normal creation and
cleanup were exercised against live Docker; failed-state recovery under the
revised path has not been live-verified.

## Offline validation — no infrastructure approval needed

Use the locked Python 3.14.4 Linux/WSL environment from setup.md. From `backend/`:

```bash
RUN_POSTGRES_OWNERSHIP_TESTS=0 RUN_ISOLATED_POSTGRES_TESTS=0 \
  python -m pytest -q --ignore=tests/postgresql --ignore=tests/test_postgres_ownership.py
git diff --check
```

These tests block real Psycopg connections. Docker and port reservation in the
safety tests are mocked; they never operate infrastructure. The integration suite
retains duplicate registration, login rotation, logout/renewal, lock-wait expiry,
timeout rollback, concurrent cleanup, ownership and migration coverage. It is
not enabled in CI. The separately approved isolated PostgreSQL run above
executed the integration suite; this documentation update runs no tests.

## Exact proposed commands — DO NOT EXECUTE before review and approval

Use a fresh dedicated Bash shell and the locked virtualenv, from `backend/`.
No `PG_TEST_*`, libpq `PG*`, `DOCKER_HOST`, `DOCKER_CONTEXT`, TLS override or tracing
settings should be inherited. Do not unset a remote endpoint merely to bypass a
refusal: review/select the intended local Docker context first.

If the image is not already present, this is a **separately approved** image
acquisition example, only after confirming `default` is the intended local
Unix-socket context. Substitute another context only after review:

```bash
docker --context default pull postgres:17-bookworm
```

Do not use a raw `docker run`/`create` command. The workflow below performs the
preflights, creates the private receipt, network and container, verifies them,
and polls container health with a 45-second budget (each Docker call also has
a 30-second timeout). Every operation is checked;
there is no fallback or automatic resource removal.

```bash
set -euo pipefail
export RUN_ISOLATED_POSTGRES_TESTS=1
pg_test_receipt="$(python -m scripts.postgres_test_environment create --approve-isolated-operation)"
export PG_TEST_RECEIPT="$pg_test_receipt"
printf 'Receipt for review: %s\n' "$PG_TEST_RECEIPT"
```

The assignment is deliberately separate from `export`: creation failure must
propagate to the shell. Creation's stdout contains only the receipt path, not credentials, and command
substitution captures it. The explicit `printf` then displays that non-secret
locator so it can be retained if the shell later exits. Stop after creation and obtain approval for subsequent steps.
Each operation below separately requires approval; execute in this order:

```bash
python -m scripts.postgres_test_environment provision --receipt "$PG_TEST_RECEIPT" --approve-isolated-operation
python -m scripts.postgres_test_environment validate --receipt "$PG_TEST_RECEIPT" --approve-isolated-operation
python -m scripts.postgres_test_environment test --receipt "$PG_TEST_RECEIPT" --approve-isolated-operation
```

Provisioning requires exactly the initial empty API database and PostgreSQL's
three default databases; it creates only the five run-specific databases above.
Validation checks all six identities. The runner executes the existing PostgreSQL
suite sequentially (no xdist), using independent sessions and real commits, at
most two hashing workers, unchanged Argon2id, bounded synchronization/database
timeouts, and a 600-second subprocess deadline. Live Docker checks add overhead;
lock observers are opened before holding row locks. Synthetic API rows are removed
only inside the approved disposable API database; migration databases are single-use.

If a command fails, **stop**. Do not continue with later lines, rerun provisioning,
reset a receipt, change the network, or adopt an existing container. Any nonzero pytest
exit under `set -e` also exits this dedicated shell; retain the displayed receipt
path securely for a separately approved cleanup from another dedicated shell.

## Exact proposed cleanup — separate approval required

After saving only redacted test results, use the same receipt. If opening another
shell, re-export `RUN_ISOLATED_POSTGRES_TESTS=1` and the **exact displayed receipt
path**, never reconstruct credentials or generate a replacement receipt.

```bash
python -m scripts.postgres_test_environment cleanup --receipt "$PG_TEST_RECEIPT" --approve-isolated-operation
unset PG_TEST_RECEIPT RUN_ISOLATED_POSTGRES_TESTS
```

Cleanup verifies the receipt/endpoint, immutable ID, live configuration, network
membership and PostgreSQL marker before stopping that exact ID. It rechecks
stopped-container provenance before removal, verifies an empty owned network,
then confirms full-ID absence for the removed container and network.
It uses no `-v`, volume prune, Compose teardown or database-drop command. The
consumed receipt stays as a private tombstone with its password removed; it
cannot be reused. Stale receipts, stopped/unreachable containers, failed leases
or changed resources require a separately reviewed recovery procedure. There is
intentionally no recovery/adoption bypass in this implementation.

### Historical email verification migration completeness

At that historical checkpoint, head was `0003_email_verification_tokens`, following `0002_auth_models`.
Fresh disposable databases now include `email_verification_tokens`; the API fixture
requires that table and checks it is empty before each test. Fixture cleanup deletes
synthetic verification rows before users. Fresh and legacy migration expectations
include the new head/table. No creation receipts, connection guards or approval
requirements change. Offline SQLite checks alone do not validate PostgreSQL
behavior; the later isolated integration run verified revision
`0006_ai_budget_ledger` on its disposable PostgreSQL target.
Do not reuse an existing disposable environment or treat example names as approval.

"""Add dormant AI budget accounting schema; no provider or dispatcher is enabled."""

from alembic import op
import sqlalchemy as sa

revision = "0006_ai_budget_ledger"
down_revision = "0005_user_profile"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "ai_budget_control",
        sa.Column("id", sa.SmallInteger(), nullable=False),
        sa.Column("suspended", sa.Boolean(), server_default=sa.true(), nullable=False),
        sa.Column("reason_code", sa.String(32), server_default="not_activated", nullable=False),
        sa.Column("recovery_required", sa.Boolean(), server_default=sa.true(), nullable=False),
        sa.Column("designated_worker_id", sa.Uuid(as_uuid=True), nullable=True),
        sa.Column("generation", sa.BigInteger(), server_default="0", nullable=False),
        sa.Column("recovery_verified_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.PrimaryKeyConstraint("id", name="pk_ai_budget_control"),
        sa.CheckConstraint("id = 1", name="ck_ai_budget_control_singleton"),
        sa.CheckConstraint("generation >= 0", name="ck_ai_budget_control_generation"),
        sa.CheckConstraint(
            "reason_code IN ('none', 'not_activated', 'over_reservation', "
            "'unexpected_charge', 'aggregate_invalid', 'accounting_discrepancy', "
            "'reconciliation_failed', 'database_recovery')",
            name="ck_ai_budget_control_reason",
        ),
        sa.CheckConstraint(
            "(suspended AND recovery_required AND reason_code <> 'none') OR "
            "(NOT suspended AND NOT recovery_required AND reason_code = 'none' "
            "AND designated_worker_id IS NOT NULL AND recovery_verified_at IS NOT NULL)",
            name="ck_ai_budget_control_recovery_state",
        ),
    )
    # A missing row fails closed; the source migration creates exactly one
    # suspended row. No runtime path activates AI or clears recovery_required.
    op.execute(sa.text(
        "INSERT INTO ai_budget_control "
        "(id, suspended, reason_code, recovery_required, generation) "
        "VALUES (1, TRUE, 'not_activated', TRUE, 0)"
    ))

    op.create_table(
        "ai_budget_months",
        sa.Column("month_start_utc", sa.Date(), nullable=False),
        sa.Column("reserved_micro_eur", sa.BigInteger(), server_default="0", nullable=False),
        sa.Column("settled_micro_eur", sa.Numeric(38, 0), server_default="0", nullable=False),
        sa.Column("aggregate_valid", sa.Boolean(), server_default=sa.true(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.PrimaryKeyConstraint("month_start_utc", name="pk_ai_budget_months"),
        # SQLAlchemy compiles extract() for each dialect; PostgreSQL receives
        # EXTRACT(DAY FROM ...), while disposable SQLite uses strftime().
        sa.CheckConstraint(
            sa.func.coalesce(sa.extract("day", sa.column("month_start_utc", sa.Date())), 0) == 1,
            name="ck_ai_budget_months_first_day",
        ),
        sa.CheckConstraint(
            "reserved_micro_eur BETWEEN 0 AND 10000000",
            name="ck_ai_budget_months_reserved_range",
        ),
        sa.CheckConstraint(
            "settled_micro_eur >= 0 AND "
            "settled_micro_eur <= 99999999999999999999999999999999999999",
            name="ck_ai_budget_months_settled_finite_range",
        ),
        sa.CheckConstraint("updated_at >= created_at", name="ck_ai_budget_months_timestamps"),
    )

    # Incident rows have zero reservation and cannot claim dispatch. Future
    # service code must deduplicate billing evidence; a provider reference is
    # intentionally not unique because its semantics have not been verified.
    # Financial arithmetic must validate integer inputs and compare exact
    # totals before assigning to NUMERIC(38,0); this migration does no billing.
    op.create_table(
        "ai_budget_attempts",
        sa.Column("id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("attempt_kind", sa.String(16), server_default="request", nullable=False),
        sa.Column("month_start_utc", sa.Date(), nullable=False),
        sa.Column("user_id", sa.Integer(), nullable=True),
        sa.Column("idempotency_key", sa.Uuid(as_uuid=True), nullable=True),
        sa.Column("fingerprint", sa.LargeBinary(32), nullable=True),
        sa.Column("fingerprint_key_version", sa.String(32), nullable=True),
        sa.Column("state", sa.String(16), nullable=False),
        sa.Column("reserved_micro_eur", sa.BigInteger(), nullable=False),
        sa.Column("actual_micro_eur", sa.BigInteger(), nullable=True),
        sa.Column("exceptional_actual_micro_eur", sa.Numeric(38, 0), nullable=True),
        sa.Column("incident_code", sa.String(32), nullable=True),
        sa.Column("dispatch_owner", sa.Uuid(as_uuid=True), nullable=True),
        sa.Column("dispatch_generation", sa.BigInteger(), nullable=True),
        sa.Column("dispatch_claimed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("provider_request_id", sa.Uuid(as_uuid=True), nullable=True),
        sa.Column("provider_reference", sa.String(128), nullable=True),
        sa.Column("uncertainty_code", sa.String(32), nullable=True),
        sa.Column("uncertain_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("finalized_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("identity_erased_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.PrimaryKeyConstraint("id", name="pk_ai_budget_attempts"),
        sa.ForeignKeyConstraint(
            ["month_start_utc"], ["ai_budget_months.month_start_utc"],
            name="fk_ai_budget_attempts_month", ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["user_id"], ["users.id"], name="fk_ai_budget_attempts_user", ondelete="SET NULL",
        ),
        sa.UniqueConstraint("user_id", "idempotency_key", name="uq_ai_budget_attempts_user_key"),
        sa.UniqueConstraint("provider_request_id", name="uq_ai_budget_attempts_provider_request_id"),
        sa.CheckConstraint("attempt_kind IN ('request', 'incident')", name="ck_ai_budget_attempts_kind"),
        sa.CheckConstraint(
            "state IN ('reserved', 'uncertain', 'settled', 'released')",
            name="ck_ai_budget_attempts_state",
        ),
        sa.CheckConstraint(
            "(attempt_kind = 'request' AND reserved_micro_eur BETWEEN 1 AND 10000000) OR "
            "(attempt_kind = 'incident' AND reserved_micro_eur = 0)",
            name="ck_ai_budget_attempts_reservation",
        ),
        sa.CheckConstraint(
            "fingerprint IS NULL OR length(fingerprint) = 32",
            name="ck_ai_budget_attempts_fingerprint_length",
        ),
        sa.CheckConstraint(
            "fingerprint_key_version IS NULL OR length(fingerprint_key_version) BETWEEN 1 AND 32",
            name="ck_ai_budget_attempts_key_version",
        ),
        sa.CheckConstraint(
            "(attempt_kind = 'incident' AND user_id IS NULL AND idempotency_key IS NULL "
            "AND fingerprint IS NULL AND fingerprint_key_version IS NULL "
            "AND incident_code IS NOT NULL AND state <> 'reserved') OR "
            "(attempt_kind = 'request' AND (identity_erased_at IS NOT NULL OR "
            "(idempotency_key IS NOT NULL AND fingerprint IS NOT NULL "
            "AND fingerprint_key_version IS NOT NULL)))",
            name="ck_ai_budget_attempts_identity_kind",
        ),
        sa.CheckConstraint(
            "identity_erased_at IS NULL OR (state IN ('settled', 'released') "
            "AND user_id IS NULL AND idempotency_key IS NULL AND fingerprint IS NULL "
            "AND fingerprint_key_version IS NULL AND provider_request_id IS NULL "
            "AND provider_reference IS NULL)",
            name="ck_ai_budget_attempts_erasure",
        ),
        sa.CheckConstraint(
            "incident_code IS NULL OR incident_code IN "
            "('unexpected_charge', 'individual_overflow', 'aggregate_overflow', "
            "'accounting_discrepancy')",
            name="ck_ai_budget_attempts_incident_code",
        ),
        sa.CheckConstraint(
            "(dispatch_owner IS NULL AND dispatch_generation IS NULL "
            "AND dispatch_claimed_at IS NULL) OR "
            "(dispatch_owner IS NOT NULL AND dispatch_generation IS NOT NULL "
            "AND dispatch_generation >= 0 AND dispatch_claimed_at IS NOT NULL)",
            name="ck_ai_budget_attempts_claim_tuple",
        ),
        sa.CheckConstraint(
            "(attempt_kind <> 'incident' OR "
            "(dispatch_owner IS NULL AND provider_request_id IS NULL)) AND "
            "(provider_request_id IS NULL OR dispatch_owner IS NOT NULL) AND "
            "(dispatch_owner IS NULL OR provider_request_id IS NOT NULL "
            "OR identity_erased_at IS NOT NULL)",
            name="ck_ai_budget_attempts_dispatch_eligibility",
        ),
        sa.CheckConstraint(
            "uncertainty_code IS NULL OR uncertainty_code IN "
            "('timeout', 'transport', 'commit_unknown', 'billing_unknown', 'other')",
            name="ck_ai_budget_attempts_uncertainty_code",
        ),
        sa.CheckConstraint(
            "(uncertainty_code IS NULL AND uncertain_at IS NULL) OR "
            "(uncertainty_code IS NOT NULL AND uncertain_at IS NOT NULL)",
            name="ck_ai_budget_attempts_uncertainty_pair",
        ),
        sa.CheckConstraint(
            "(state IN ('reserved', 'uncertain') AND finalized_at IS NULL "
            "AND actual_micro_eur IS NULL AND exceptional_actual_micro_eur IS NULL) OR "
            "(state = 'settled' AND finalized_at IS NOT NULL AND "
            "((actual_micro_eur IS NOT NULL AND exceptional_actual_micro_eur IS NULL) OR "
            "(actual_micro_eur IS NULL AND exceptional_actual_micro_eur IS NOT NULL))) OR "
            "(state = 'released' AND finalized_at IS NOT NULL "
            "AND actual_micro_eur IS NULL AND exceptional_actual_micro_eur IS NULL)",
            name="ck_ai_budget_attempts_financial_state",
        ),
        sa.CheckConstraint(
            "(state <> 'reserved' OR uncertainty_code IS NULL) AND "
            "(state <> 'uncertain' OR uncertainty_code IS NOT NULL) AND "
            "(attempt_kind <> 'request' OR state <> 'uncertain' OR dispatch_owner IS NOT NULL) AND "
            "(attempt_kind <> 'request' OR state <> 'settled' OR dispatch_owner IS NOT NULL "
            "OR coalesce(incident_code, '') = 'unexpected_charge')",
            name="ck_ai_budget_attempts_transition_shape",
        ),
        sa.CheckConstraint(
            "actual_micro_eur IS NULL OR actual_micro_eur >= 0",
            name="ck_ai_budget_attempts_actual_nonnegative",
        ),
        sa.CheckConstraint(
            "exceptional_actual_micro_eur IS NULL OR "
            "(incident_code IS NOT NULL AND "
            "coalesce(incident_code, '') IN ('individual_overflow', 'unexpected_charge') AND "
            "exceptional_actual_micro_eur > 9223372036854775807 AND "
            "exceptional_actual_micro_eur <= 99999999999999999999999999999999999999 "
            ")",
            name="ck_ai_budget_attempts_exceptional_finite_range",
        ),
        sa.CheckConstraint(
            "updated_at >= created_at AND "
            "(dispatch_claimed_at IS NULL OR "
            "(dispatch_claimed_at >= created_at AND updated_at >= dispatch_claimed_at)) AND "
            "(uncertain_at IS NULL OR (uncertain_at >= created_at "
            "AND updated_at >= uncertain_at AND "
            "(dispatch_claimed_at IS NULL OR uncertain_at >= dispatch_claimed_at))) AND "
            "(finalized_at IS NULL OR (finalized_at >= created_at "
            "AND updated_at >= finalized_at AND "
            "(dispatch_claimed_at IS NULL OR finalized_at >= dispatch_claimed_at) AND "
            "(uncertain_at IS NULL OR finalized_at >= uncertain_at))) AND "
            "(identity_erased_at IS NULL OR (finalized_at IS NOT NULL "
            "AND identity_erased_at >= finalized_at AND updated_at >= identity_erased_at))",
            name="ck_ai_budget_attempts_timestamps",
        ),
    )
    op.create_index(
        "ix_ai_budget_attempts_month_state_created",
        "ai_budget_attempts", ["month_start_utc", "state", "created_at"],
    )


def downgrade():
    raise RuntimeError("AI budget ledger downgrade could discard financial records; it is intentionally disabled")

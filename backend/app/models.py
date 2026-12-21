from datetime import UTC, date, datetime
from decimal import Decimal
import secrets
from uuid import UUID

from sqlalchemy import (BigInteger, Boolean, CheckConstraint, Date, ForeignKey, Index,
                        Integer, LargeBinary, Numeric, PrimaryKeyConstraint,
                        SmallInteger, String, Text, UniqueConstraint, Uuid, column,
                        extract, func, false, true)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship, validates

from app.utc_datetime import UTCDateTime


class Base(DeclarativeBase):
    pass


class JobApplication(Base):
    __tablename__ = "job_applications"

    id: Mapped[int] = mapped_column(
        Integer, primary_key=True, autoincrement=True
    )

    company_name: Mapped[str] = mapped_column(
        String(150), nullable=False
    )

    job_title: Mapped[str] = mapped_column(
        String(200), nullable=False
    )

    location: Mapped[str | None] = mapped_column(
        String(150), nullable=True
    )

    status: Mapped[str] = mapped_column(
        String(30), nullable=False, default="saved"
    )

    application_date: Mapped[date | None] = mapped_column(
        Date, nullable=True
    )

    job_description: Mapped[str | None] = mapped_column(
        Text, nullable=True
    )

    created_at: Mapped[datetime] = mapped_column(
        UTCDateTime(),
        nullable=False,
        server_default=func.now()
    )

    user_id: Mapped[int | None] = mapped_column(
        ForeignKey("users.id", name="fk_job_applications_user_id_users", ondelete="RESTRICT"),
        nullable=True, index=True,
    )
    user: Mapped["User | None"] = relationship(back_populates="applications")


class User(Base):
    __tablename__ = "users"
    __table_args__ = (
        UniqueConstraint("email", name="uq_users_email"),
        CheckConstraint("email = lower(trim(email)) AND length(email) BETWEEN 3 AND 320", name="ck_users_normalized_email"),
        CheckConstraint("substr(password_hash, 1, 10) = '$argon2id$' AND length(password_hash) <= 255", name="ck_users_argon2id_hash"),
        CheckConstraint("NOT is_active OR email_verified_at IS NOT NULL", name="ck_users_active_verified"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    email: Mapped[str] = mapped_column(String(320), nullable=False)
    password_hash: Mapped[str] = mapped_column(String(255), nullable=False)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), server_default=func.now(), nullable=False)
    is_active: Mapped[bool] = mapped_column(Boolean, default=False, server_default=false(), nullable=False)
    email_verified_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)
    full_name: Mapped[str | None] = mapped_column(String(120), nullable=True)
    professional_headline: Mapped[str | None] = mapped_column(String(160), nullable=True)
    location: Mapped[str | None] = mapped_column(String(120), nullable=True)
    linkedin_url: Mapped[str | None] = mapped_column(String(500), nullable=True)
    github_url: Mapped[str | None] = mapped_column(String(500), nullable=True)
    portfolio_url: Mapped[str | None] = mapped_column(String(500), nullable=True)

    applications: Mapped[list[JobApplication]] = relationship(back_populates="user", passive_deletes="all")
    sessions: Mapped[list["AuthSession"]] = relationship(back_populates="user", passive_deletes="all")

    @validates("email")
    def normalize_email(self, key, value):
        # Syntax validation belongs to the future registration request schema.
        return value.strip().lower()


class AuthSession(Base):
    __tablename__ = "sessions"
    __table_args__ = (
        Index("ix_sessions_token_hash", "token_hash", unique=True),
        Index("ix_sessions_user_id", "user_id"),
        Index("ix_sessions_expires_at", "expires_at"),
        Index("ix_sessions_idle_expires_at", "idle_expires_at"),
        CheckConstraint("length(token_hash) = 32", name="ck_sessions_sha256_length"),
        CheckConstraint("expires_at > created_at", name="ck_sessions_absolute_expiration"),
        CheckConstraint("last_activity_at >= created_at AND last_activity_at < expires_at", name="ck_sessions_last_activity"),
        CheckConstraint("idle_expires_at > last_activity_at AND idle_expires_at <= expires_at", name="ck_sessions_idle_expiration"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    # Store hashlib.sha256(raw_token).digest(), never the raw bearer token.
    token_hash: Mapped[bytes] = mapped_column(LargeBinary(32), nullable=False)
    user_id: Mapped[int | None] = mapped_column(
        ForeignKey("users.id", name="fk_sessions_user_id_users", ondelete="CASCADE"), nullable=True,
    )
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=lambda: datetime.now(UTC), server_default=func.now(), nullable=False)
    expires_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False)
    last_activity_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False)
    idle_expires_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False)
    user: Mapped[User | None] = relationship(back_populates="sessions")

class EmailVerificationToken(Base):
    __tablename__ = "email_verification_tokens"

    __table_args__ = (
        Index(
            "ix_email_verification_tokens_token_hash",
            "token_hash",
            unique=True,
        ),
        CheckConstraint(
            "length(token_hash) = 32",
            name="ck_email_verification_tokens_sha256_length",
        ),
        CheckConstraint(
            "expires_at > created_at",
            name="ck_email_verification_tokens_expiration",
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)

    user_id: Mapped[int] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )

    token_hash: Mapped[bytes] = mapped_column(
        LargeBinary(32),
        nullable=False,
    )

    created_at: Mapped[datetime] = mapped_column(
        UTCDateTime(),
        nullable=False,
    )

    expires_at: Mapped[datetime] = mapped_column(
        UTCDateTime(),
        nullable=False,
    )

    consumed_at: Mapped[datetime | None] = mapped_column(
        UTCDateTime(),
        nullable=True,
    )


class EmailVerificationOutbox(Base):
    """Dormant delivery metadata; no bearer token, link, or email content."""

    __tablename__ = "email_verification_outbox"
    __table_args__ = (
        UniqueConstraint("token_id", name="uq_email_verification_outbox_token_id"),
        Index("ix_email_verification_outbox_due", "state", "next_attempt_at"),
        Index("ix_email_verification_outbox_lease", "state", "lease_expires_at"),
        CheckConstraint("length(nonce) = 32", name="ck_email_verification_outbox_nonce_length"),
        CheckConstraint("length(key_version) BETWEEN 1 AND 32", name="ck_email_verification_outbox_key_version"),
        CheckConstraint(
            "state IN ('queued', 'leased', 'delivered', 'cancelled', 'uncertain')",
            name="ck_email_verification_outbox_state",
        ),
        CheckConstraint("expires_at > created_at", name="ck_email_verification_outbox_expiration"),
        CheckConstraint(
            "next_attempt_at >= created_at AND next_attempt_at <= expires_at",
            name="ck_email_verification_outbox_schedule",
        ),
        CheckConstraint("attempts >= 0", name="ck_email_verification_outbox_attempts"),
        CheckConstraint("fencing_generation >= 0", name="ck_email_verification_outbox_generation"),
        CheckConstraint(
            "(state = 'leased' AND lease_owner IS NOT NULL AND length(lease_owner) = 16 "
            "AND lease_expires_at IS NOT NULL) OR "
            "(state <> 'leased' AND lease_owner IS NULL AND lease_expires_at IS NULL)",
            name="ck_email_verification_outbox_lease_state",
        ),
        CheckConstraint(
            "failure_category IS NULL OR failure_category IN "
            "('transport', 'timeout', 'storage', 'configuration', 'uncertain', 'other')",
            name="ck_email_verification_outbox_failure_category",
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    token_id: Mapped[int] = mapped_column(
        ForeignKey("email_verification_tokens.id", name="fk_email_verification_outbox_token_id", ondelete="CASCADE"),
        nullable=False,
    )
    nonce: Mapped[bytes] = mapped_column(LargeBinary(32), nullable=False, default=lambda: secrets.token_bytes(32))
    key_version: Mapped[str] = mapped_column(String(32), nullable=False)
    state: Mapped[str] = mapped_column(String(16), nullable=False, default="queued", server_default="queued")
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False)
    next_attempt_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False)
    expires_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False)
    attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")
    lease_expires_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)
    lease_owner: Mapped[bytes | None] = mapped_column(LargeBinary(16), nullable=True)
    fencing_generation: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")
    failure_category: Mapped[str | None] = mapped_column(String(32), nullable=True)

    def __repr__(self):
        return "<EmailVerificationOutbox>"


class AiBudgetControl(Base):
    """Dormant singleton for future global AI authorization and recovery."""

    __tablename__ = "ai_budget_control"
    __table_args__ = (
        PrimaryKeyConstraint("id", name="pk_ai_budget_control"),
        CheckConstraint("id = 1", name="ck_ai_budget_control_singleton"),
        CheckConstraint("generation >= 0", name="ck_ai_budget_control_generation"),
        CheckConstraint(
            "reason_code IN ('none', 'not_activated', 'over_reservation', "
            "'unexpected_charge', 'aggregate_invalid', 'accounting_discrepancy', "
            "'reconciliation_failed', 'database_recovery')",
            name="ck_ai_budget_control_reason",
        ),
        CheckConstraint(
            "(suspended AND recovery_required AND reason_code <> 'none') OR "
            "(NOT suspended AND NOT recovery_required AND reason_code = 'none' "
            "AND designated_worker_id IS NOT NULL AND recovery_verified_at IS NOT NULL)",
            name="ck_ai_budget_control_recovery_state",
        ),
    )

    id: Mapped[int] = mapped_column(SmallInteger, primary_key=True)
    suspended: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=true())
    reason_code: Mapped[str] = mapped_column(String(32), nullable=False, server_default="not_activated")
    recovery_required: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=true())
    designated_worker_id: Mapped[UUID | None] = mapped_column(Uuid(as_uuid=True), nullable=True)
    generation: Mapped[int] = mapped_column(BigInteger, nullable=False, server_default="0")
    recovery_verified_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False, server_default=func.now())

    def __repr__(self):
        return "<AiBudgetControl>"


class AiBudgetMonth(Base):
    """Integer micro-euro totals; invalid aggregates are never authoritative."""

    __tablename__ = "ai_budget_months"
    __table_args__ = (
        PrimaryKeyConstraint("month_start_utc", name="pk_ai_budget_months"),
        CheckConstraint(
            func.coalesce(extract("day", column("month_start_utc", Date())), 0) == 1,
            name="ck_ai_budget_months_first_day",
        ),
        CheckConstraint(
            "reserved_micro_eur BETWEEN 0 AND 10000000",
            name="ck_ai_budget_months_reserved_range",
        ),
        CheckConstraint(
            "settled_micro_eur >= 0 AND "
            "settled_micro_eur <= 99999999999999999999999999999999999999",
            name="ck_ai_budget_months_settled_finite_range",
        ),
        CheckConstraint("updated_at >= created_at", name="ck_ai_budget_months_timestamps"),
    )

    month_start_utc: Mapped[date] = mapped_column(Date, primary_key=True)
    reserved_micro_eur: Mapped[int] = mapped_column(BigInteger, nullable=False, server_default="0")
    settled_micro_eur: Mapped[Decimal] = mapped_column(Numeric(38, 0), nullable=False, server_default="0")
    aggregate_valid: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=true())
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False, server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False, server_default=func.now())

    def __repr__(self):
        return "<AiBudgetMonth>"


class AiBudgetAttempt(Base):
    """Dormant accounting metadata; never persist job text or provider content.

    Schema checks only row shape. A future service must deduplicate independent
    provider charges before creating incident rows, preserve oversized charges
    on their original request when one exists, and reconcile every uncertain
    liability before authorizing more spending. Claim fields are retained on
    terminal erasure; their historical immutability needs conditional writes.
    """

    __tablename__ = "ai_budget_attempts"
    __table_args__ = (
        PrimaryKeyConstraint("id", name="pk_ai_budget_attempts"),
        UniqueConstraint("user_id", "idempotency_key", name="uq_ai_budget_attempts_user_key"),
        UniqueConstraint("provider_request_id", name="uq_ai_budget_attempts_provider_request_id"),
        Index("ix_ai_budget_attempts_month_state_created", "month_start_utc", "state", "created_at"),
        CheckConstraint("attempt_kind IN ('request', 'incident')", name="ck_ai_budget_attempts_kind"),
        CheckConstraint(
            "state IN ('reserved', 'uncertain', 'settled', 'released')",
            name="ck_ai_budget_attempts_state",
        ),
        CheckConstraint(
            "(attempt_kind = 'request' AND reserved_micro_eur BETWEEN 1 AND 10000000) OR "
            "(attempt_kind = 'incident' AND reserved_micro_eur = 0)",
            name="ck_ai_budget_attempts_reservation",
        ),
        CheckConstraint(
            "fingerprint IS NULL OR length(fingerprint) = 32",
            name="ck_ai_budget_attempts_fingerprint_length",
        ),
        CheckConstraint(
            "fingerprint_key_version IS NULL OR length(fingerprint_key_version) BETWEEN 1 AND 32",
            name="ck_ai_budget_attempts_key_version",
        ),
        CheckConstraint(
            "(attempt_kind = 'incident' AND user_id IS NULL AND idempotency_key IS NULL "
            "AND fingerprint IS NULL AND fingerprint_key_version IS NULL "
            "AND incident_code IS NOT NULL AND state <> 'reserved') OR "
            "(attempt_kind = 'request' AND (identity_erased_at IS NOT NULL OR "
            "(idempotency_key IS NOT NULL AND fingerprint IS NOT NULL "
            "AND fingerprint_key_version IS NOT NULL)))",
            name="ck_ai_budget_attempts_identity_kind",
        ),
        CheckConstraint(
            "identity_erased_at IS NULL OR (state IN ('settled', 'released') "
            "AND user_id IS NULL AND idempotency_key IS NULL AND fingerprint IS NULL "
            "AND fingerprint_key_version IS NULL AND provider_request_id IS NULL "
            "AND provider_reference IS NULL)",
            name="ck_ai_budget_attempts_erasure",
        ),
        CheckConstraint(
            "incident_code IS NULL OR incident_code IN "
            "('unexpected_charge', 'individual_overflow', 'aggregate_overflow', "
            "'accounting_discrepancy')",
            name="ck_ai_budget_attempts_incident_code",
        ),
        CheckConstraint(
            "(dispatch_owner IS NULL AND dispatch_generation IS NULL "
            "AND dispatch_claimed_at IS NULL) OR "
            "(dispatch_owner IS NOT NULL AND dispatch_generation IS NOT NULL "
            "AND dispatch_generation >= 0 AND dispatch_claimed_at IS NOT NULL)",
            name="ck_ai_budget_attempts_claim_tuple",
        ),
        CheckConstraint(
            "(attempt_kind <> 'incident' OR "
            "(dispatch_owner IS NULL AND provider_request_id IS NULL)) AND "
            "(provider_request_id IS NULL OR dispatch_owner IS NOT NULL) AND "
            "(dispatch_owner IS NULL OR provider_request_id IS NOT NULL "
            "OR identity_erased_at IS NOT NULL)",
            name="ck_ai_budget_attempts_dispatch_eligibility",
        ),
        CheckConstraint(
            "uncertainty_code IS NULL OR uncertainty_code IN "
            "('timeout', 'transport', 'commit_unknown', 'billing_unknown', 'other')",
            name="ck_ai_budget_attempts_uncertainty_code",
        ),
        CheckConstraint(
            "(uncertainty_code IS NULL AND uncertain_at IS NULL) OR "
            "(uncertainty_code IS NOT NULL AND uncertain_at IS NOT NULL)",
            name="ck_ai_budget_attempts_uncertainty_pair",
        ),
        CheckConstraint(
            "(state IN ('reserved', 'uncertain') AND finalized_at IS NULL "
            "AND actual_micro_eur IS NULL AND exceptional_actual_micro_eur IS NULL) OR "
            "(state = 'settled' AND finalized_at IS NOT NULL AND "
            "((actual_micro_eur IS NOT NULL AND exceptional_actual_micro_eur IS NULL) OR "
            "(actual_micro_eur IS NULL AND exceptional_actual_micro_eur IS NOT NULL))) OR "
            "(state = 'released' AND finalized_at IS NOT NULL "
            "AND actual_micro_eur IS NULL AND exceptional_actual_micro_eur IS NULL)",
            name="ck_ai_budget_attempts_financial_state",
        ),
        CheckConstraint(
            "(state <> 'reserved' OR uncertainty_code IS NULL) AND "
            "(state <> 'uncertain' OR uncertainty_code IS NOT NULL) AND "
            "(attempt_kind <> 'request' OR state <> 'uncertain' OR dispatch_owner IS NOT NULL) AND "
            "(attempt_kind <> 'request' OR state <> 'settled' OR dispatch_owner IS NOT NULL "
            "OR coalesce(incident_code, '') = 'unexpected_charge')",
            name="ck_ai_budget_attempts_transition_shape",
        ),
        CheckConstraint(
            "actual_micro_eur IS NULL OR actual_micro_eur >= 0",
            name="ck_ai_budget_attempts_actual_nonnegative",
        ),
        CheckConstraint(
            "exceptional_actual_micro_eur IS NULL OR "
            "(incident_code IS NOT NULL AND "
            "coalesce(incident_code, '') IN ('individual_overflow', 'unexpected_charge') AND "
            "exceptional_actual_micro_eur > 9223372036854775807 AND "
            "exceptional_actual_micro_eur <= 99999999999999999999999999999999999999 "
            ")",
            name="ck_ai_budget_attempts_exceptional_finite_range",
        ),
        CheckConstraint(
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

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True)
    attempt_kind: Mapped[str] = mapped_column(String(16), nullable=False, server_default="request")
    month_start_utc: Mapped[date] = mapped_column(
        ForeignKey("ai_budget_months.month_start_utc", name="fk_ai_budget_attempts_month", ondelete="RESTRICT"),
        nullable=False,
    )
    user_id: Mapped[int | None] = mapped_column(
        ForeignKey("users.id", name="fk_ai_budget_attempts_user", ondelete="SET NULL"), nullable=True,
    )
    idempotency_key: Mapped[UUID | None] = mapped_column(Uuid(as_uuid=True), nullable=True)
    fingerprint: Mapped[bytes | None] = mapped_column(LargeBinary(32), nullable=True)
    fingerprint_key_version: Mapped[str | None] = mapped_column(String(32), nullable=True)
    state: Mapped[str] = mapped_column(String(16), nullable=False)
    reserved_micro_eur: Mapped[int] = mapped_column(BigInteger, nullable=False)
    actual_micro_eur: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    exceptional_actual_micro_eur: Mapped[Decimal | None] = mapped_column(Numeric(38, 0), nullable=True)
    incident_code: Mapped[str | None] = mapped_column(String(32), nullable=True)
    dispatch_owner: Mapped[UUID | None] = mapped_column(Uuid(as_uuid=True), nullable=True)
    dispatch_generation: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    dispatch_claimed_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)
    provider_request_id: Mapped[UUID | None] = mapped_column(Uuid(as_uuid=True), nullable=True)
    provider_reference: Mapped[str | None] = mapped_column(String(128), nullable=True)
    uncertainty_code: Mapped[str | None] = mapped_column(String(32), nullable=True)
    uncertain_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)
    finalized_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)
    identity_erased_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False, server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False, server_default=func.now())

    def __repr__(self):
        return "<AiBudgetAttempt>"

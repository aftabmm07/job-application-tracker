"""Disposable SQLite schema tests; PostgreSQL NUMERIC and locking need separate approval."""

import ast
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from uuid import uuid4

import pytest
from sqlalchemy import CheckConstraint, create_engine, delete, event, func, insert, select, text, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.models import AiBudgetAttempt, AiBudgetControl, AiBudgetMonth, Base, User
from app.migration_safety import STACK_TABLES_BY_REVISION

CREATED = datetime(2030, 1, 1, tzinfo=UTC)
CLAIMED = CREATED + timedelta(minutes=1)
UNCERTAIN = CREATED + timedelta(minutes=2)
FINALIZED = CREATED + timedelta(minutes=3)
ERASED = CREATED + timedelta(minutes=4)
UPDATED = CREATED + timedelta(minutes=5)


@pytest.fixture
def db(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'ledger.sqlite'}")

    @event.listens_for(engine, "connect")
    def enforce_foreign_keys(dbapi_connection, _record):
        previous = dbapi_connection.autocommit
        dbapi_connection.autocommit = True
        try:
            dbapi_connection.execute("PRAGMA foreign_keys=ON")
        finally:
            dbapi_connection.autocommit = previous

    try:
        Base.metadata.create_all(engine)
        with Session(engine) as session:
            assert session.scalar(text("PRAGMA foreign_keys")) == 1
            session.add(AiBudgetControl(id=1))
            session.add(AiBudgetMonth(month_start_utc=date(2030, 1, 1)))
            session.commit()
            yield session
    finally:
        engine.dispose()


def request_values(user_id=None, **changes):
    values = dict(
        id=uuid4(), attempt_kind="request", month_start_utc=date(2030, 1, 1),
        user_id=user_id, idempotency_key=uuid4(), fingerprint=b"f" * 32,
        fingerprint_key_version="v1", state="reserved", reserved_micro_eur=1000,
        created_at=CREATED, updated_at=UPDATED,
    )
    values.update(changes)
    return values


def test_model_registration_and_revision_inventory_are_exact():
    assert {"ai_budget_control", "ai_budget_months", "ai_budget_attempts"} <= set(Base.metadata.tables)
    previous = STACK_TABLES_BY_REVISION["0005_user_profile"]
    assert STACK_TABLES_BY_REVISION["0006_ai_budget_ledger"] == previous | {
        "ai_budget_control", "ai_budget_months", "ai_budget_attempts",
    }
    assert AiBudgetAttempt.__table__.c.user_id.type.__class__.__name__ == "Integer"
    assert AiBudgetAttempt.__table__.c.exceptional_actual_micro_eur.type.precision == 38
    assert AiBudgetMonth.__table__.c.settled_micro_eur.type.scale == 0
    assert {constraint.name for constraint in AiBudgetAttempt.__table__.constraints
            if isinstance(constraint, CheckConstraint)} >= {
        "ck_ai_budget_attempts_identity_kind", "ck_ai_budget_attempts_claim_tuple",
        "ck_ai_budget_attempts_financial_state", "ck_ai_budget_attempts_erasure",
    }


def test_control_starts_suspended_and_month_is_zero(db):
    control = db.get(AiBudgetControl, 1)
    month = db.get(AiBudgetMonth, date(2030, 1, 1))
    assert control.suspended and control.recovery_required
    assert control.reason_code == "not_activated"
    assert month.reserved_micro_eur == 0 and month.settled_micro_eur == 0
    assert month.aggregate_valid
    assert "not_activated" not in repr(control)


def test_control_and_month_reject_unsafe_values(db):
    for row in (
        AiBudgetControl(id=2),
        AiBudgetMonth(month_start_utc=date(2030, 1, 2)),
        AiBudgetMonth(month_start_utc=date(2030, 2, 1), reserved_micro_eur=-1),
        AiBudgetMonth(month_start_utc=date(2030, 3, 1), reserved_micro_eur=10_000_001),
        AiBudgetMonth(month_start_utc=date(2030, 4, 1), settled_micro_eur=-1),
    ):
        with pytest.raises(IntegrityError):
            with db.begin_nested():
                db.add(row)
                db.flush()
    with pytest.raises(IntegrityError):
        with db.begin_nested():
            db.execute(update(AiBudgetControl).where(AiBudgetControl.id == 1).values(suspended=False))


@pytest.mark.parametrize("changes", [
    {"generation": -1},
    {"reason_code": "none"},
    {"reason_code": "unrecognized"},
    {"recovery_required": False},
    {"suspended": False, "recovery_required": False, "reason_code": "none",
     "recovery_verified_at": CREATED},
    {"suspended": False, "recovery_required": False, "reason_code": "none",
     "designated_worker_id": uuid4()},
    {"suspended": False, "recovery_required": True, "reason_code": "none",
     "designated_worker_id": uuid4(), "recovery_verified_at": CREATED},
])
def test_control_state_invalid_combinations_are_rejected(db, changes):
    with pytest.raises(IntegrityError):
        with db.begin_nested():
            db.execute(update(AiBudgetControl).where(AiBudgetControl.id == 1).values(**changes))


def test_structurally_valid_active_control_is_possible_without_enabling_ai(db):
    worker = uuid4()
    db.execute(update(AiBudgetControl).where(AiBudgetControl.id == 1).values(
        suspended=False, recovery_required=False, reason_code="none",
        designated_worker_id=worker, recovery_verified_at=CREATED, generation=1))
    db.flush()
    control = db.get(AiBudgetControl, 1)
    db.refresh(control)
    assert (control.suspended, control.recovery_required, control.reason_code,
            control.designated_worker_id, control.generation) == (False, False, "none", worker, 1)


def test_sqlite_month_date_check_rejects_invalid_text(db):
    db.execute(text("INSERT INTO ai_budget_months (month_start_utc) VALUES ('2030-02-01')"))
    for invalid in ("2030-02-02", "not-a-date"):
        with pytest.raises(IntegrityError):
            with db.begin_nested():
                db.execute(text("INSERT INTO ai_budget_months (month_start_utc) VALUES (:value)"),
                           {"value": invalid})


@pytest.mark.parametrize("changes", [
    {"state": "uncertain", "uncertainty_code": "timeout", "uncertain_at": UNCERTAIN},
    {"state": "settled", "finalized_at": FINALIZED, "actual_micro_eur": 10},
    {"state": "released", "finalized_at": FINALIZED, "actual_micro_eur": 10},
    {"dispatch_owner": uuid4()},
    {"provider_request_id": uuid4()},
    {"fingerprint": b"short"},
    {"reserved_micro_eur": 0},
    {"reserved_micro_eur": 10_000_001},
    {"attempt_kind": "incident"},
    {"exceptional_actual_micro_eur": 10_000_000},
])
def test_contradictory_request_shapes_are_rejected(db, changes):
    with pytest.raises(IntegrityError):
        with db.begin_nested():
            db.execute(insert(AiBudgetAttempt).values(**request_values(**changes)))


def test_valid_claimed_uncertain_and_settled_shapes(db):
    claim = dict(dispatch_owner=uuid4(), dispatch_generation=1,
                 dispatch_claimed_at=CLAIMED, provider_request_id=uuid4())
    db.execute(insert(AiBudgetAttempt).values(**request_values(**claim)))
    db.execute(insert(AiBudgetAttempt).values(**request_values(**(
        claim | {"provider_request_id": uuid4(), "state": "uncertain",
                 "uncertainty_code": "timeout", "uncertain_at": UNCERTAIN}))))
    db.execute(insert(AiBudgetAttempt).values(**request_values(**(
        claim | {"provider_request_id": uuid4(), "state": "settled",
                 "actual_micro_eur": 10_200_000, "finalized_at": FINALIZED}))))
    db.commit()
    assert db.scalar(select(AiBudgetAttempt).where(AiBudgetAttempt.state == "settled")).actual_micro_eur == 10_200_000


def test_idempotency_key_unique_per_retained_user(db):
    users = [User(email=f"fictional-ledger-{number}@example.com",
                  password_hash="$argon2id$synthetic-test-hash") for number in (1, 2)]
    db.add_all(users)
    db.flush()
    key = uuid4()
    db.execute(insert(AiBudgetAttempt).values(**request_values(users[0].id, idempotency_key=key)))
    with pytest.raises(IntegrityError):
        with db.begin_nested():
            db.execute(insert(AiBudgetAttempt).values(**request_values(users[0].id, idempotency_key=key)))
    db.execute(insert(AiBudgetAttempt).values(**request_values(users[1].id, idempotency_key=key)))
    assert db.scalar(select(func.count()).select_from(AiBudgetAttempt)) == 2


def test_provider_request_id_unique_when_present_and_nullable_before_claim(db):
    provider_id = uuid4()
    first = request_values(dispatch_owner=uuid4(), dispatch_generation=1,
                           dispatch_claimed_at=CLAIMED, provider_request_id=provider_id)
    db.execute(insert(AiBudgetAttempt).values(**first))
    db.execute(insert(AiBudgetAttempt).values(**request_values(
        dispatch_owner=uuid4(), dispatch_generation=1,
        dispatch_claimed_at=CLAIMED, provider_request_id=uuid4())))
    with pytest.raises(IntegrityError):
        with db.begin_nested():
            db.execute(insert(AiBudgetAttempt).values(**request_values(
                dispatch_owner=uuid4(), dispatch_generation=1,
                dispatch_claimed_at=CLAIMED, provider_request_id=provider_id)))
    db.execute(insert(AiBudgetAttempt).values(**request_values()))
    db.execute(insert(AiBudgetAttempt).values(**request_values()))
    assert db.scalar(select(func.count()).select_from(AiBudgetAttempt)) == 4


def test_negative_actual_charge_rejected_on_otherwise_valid_claimed_settlement(db):
    valid = request_values(
        state="settled", actual_micro_eur=0, finalized_at=FINALIZED,
        dispatch_owner=uuid4(), dispatch_generation=1,
        dispatch_claimed_at=CLAIMED, provider_request_id=uuid4(),
    )
    db.execute(insert(AiBudgetAttempt).values(**valid))
    with pytest.raises(IntegrityError):
        with db.begin_nested():
            db.execute(insert(AiBudgetAttempt).values(**(valid | {
                "id": uuid4(), "provider_request_id": uuid4(), "actual_micro_eur": -1,
            })))


def test_ordinary_and_exceptional_actual_charges_are_mutually_exclusive(db):
    valid = request_values(
        state="settled", actual_micro_eur=100, finalized_at=FINALIZED,
        dispatch_owner=uuid4(), dispatch_generation=1,
        dispatch_claimed_at=CLAIMED, provider_request_id=uuid4(),
    )
    db.execute(insert(AiBudgetAttempt).values(**valid))
    with pytest.raises(IntegrityError):
        with db.begin_nested():
            db.execute(insert(AiBudgetAttempt).values(**(valid | {
                "id": uuid4(), "provider_request_id": uuid4(),
                "incident_code": "individual_overflow",
                "exceptional_actual_micro_eur": Decimal(10**25),
            })))


def test_oversized_unexpected_charge_settles_original_unclaimed_request_once(db):
    values = request_values(
        state="settled", finalized_at=FINALIZED, incident_code="unexpected_charge",
        exceptional_actual_micro_eur=Decimal(10**25),
    )
    db.execute(insert(AiBudgetAttempt).values(**values))
    db.commit()
    rows = db.scalars(select(AiBudgetAttempt)).all()
    assert len(rows) == 1 and rows[0].id == values["id"]
    assert rows[0].dispatch_owner is None
    assert rows[0].exceptional_actual_micro_eur is not None


@pytest.mark.parametrize("classification", [None, "accounting_discrepancy"])
def test_exceptional_amount_requires_valid_nonnull_classification(db, classification):
    values = request_values(
        state="settled", finalized_at=FINALIZED,
        dispatch_owner=uuid4(), dispatch_generation=1,
        dispatch_claimed_at=CLAIMED, provider_request_id=uuid4(),
        exceptional_actual_micro_eur=Decimal(10**25), incident_code=classification,
    )
    with pytest.raises(IntegrityError):
        with db.begin_nested():
            db.execute(insert(AiBudgetAttempt).values(**values))


def test_unclaimed_ordinary_oversized_settlement_is_rejected(db):
    values = request_values(
        state="settled", finalized_at=FINALIZED,
        exceptional_actual_micro_eur=Decimal(10**25), incident_code="individual_overflow",
    )
    with pytest.raises(IntegrityError):
        with db.begin_nested():
            db.execute(insert(AiBudgetAttempt).values(**values))


def test_claimed_oversized_settlement_is_valid(db):
    values = request_values(
        state="settled", finalized_at=FINALIZED,
        dispatch_owner=uuid4(), dispatch_generation=1,
        dispatch_claimed_at=CLAIMED, provider_request_id=uuid4(),
        exceptional_actual_micro_eur=Decimal(10**25), incident_code="individual_overflow",
    )
    db.execute(insert(AiBudgetAttempt).values(**values))
    db.commit()
    assert db.scalar(select(AiBudgetAttempt.exceptional_actual_micro_eur)) is not None


def test_full_lifecycle_timestamp_order_is_valid(db):
    values = request_values(
        state="settled", actual_micro_eur=100, finalized_at=FINALIZED,
        dispatch_owner=uuid4(), dispatch_generation=1,
        dispatch_claimed_at=CLAIMED, provider_request_id=None,
        uncertainty_code="timeout", uncertain_at=UNCERTAIN,
        idempotency_key=None, fingerprint=None, fingerprint_key_version=None,
        identity_erased_at=ERASED,
    )
    db.execute(insert(AiBudgetAttempt).values(**values))
    db.commit()
    assert db.scalar(select(AiBudgetAttempt.identity_erased_at)) == ERASED


@pytest.mark.parametrize("change", [
    {"created_at": CLAIMED + timedelta(seconds=1)},
    {"uncertain_at": CREATED},
    {"finalized_at": CLAIMED},
    {"updated_at": FINALIZED - timedelta(seconds=1)},
])
def test_out_of_order_claim_uncertainty_finalization_or_update_is_rejected(db, change):
    values = request_values(
        state="settled", actual_micro_eur=100, finalized_at=FINALIZED,
        dispatch_owner=uuid4(), dispatch_generation=1,
        dispatch_claimed_at=CLAIMED, provider_request_id=uuid4(),
        uncertainty_code="timeout", uncertain_at=UNCERTAIN,
    ) | change
    with pytest.raises(IntegrityError):
        with db.begin_nested():
            db.execute(insert(AiBudgetAttempt).values(**values))


@pytest.mark.parametrize("erased_at", [UNCERTAIN, UPDATED + timedelta(minutes=1)])
def test_identity_erasure_must_follow_finalization_and_update(db, erased_at):
    values = request_values(
        state="settled", actual_micro_eur=100, finalized_at=FINALIZED,
        dispatch_owner=uuid4(), dispatch_generation=1,
        dispatch_claimed_at=CLAIMED, provider_request_id=None,
        idempotency_key=None, fingerprint=None, fingerprint_key_version=None,
        identity_erased_at=erased_at,
    )
    with pytest.raises(IntegrityError):
        with db.begin_nested():
            db.execute(insert(AiBudgetAttempt).values(**values))


def test_unclaimed_release_is_structurally_valid_but_evidence_is_service_owned(db):
    db.execute(insert(AiBudgetAttempt).values(**request_values(
        state="released", finalized_at=FINALIZED,
    )))
    db.commit()
    assert db.scalar(select(AiBudgetAttempt.state)) == "released"


def test_incident_is_zero_reservation_and_never_dispatch_eligible(db):
    incident = dict(id=uuid4(), attempt_kind="incident", month_start_utc=date(2030, 1, 1),
                    state="uncertain", reserved_micro_eur=0, incident_code="unexpected_charge",
                    uncertainty_code="billing_unknown", uncertain_at=UNCERTAIN,
                    created_at=CREATED, updated_at=UPDATED)
    db.execute(insert(AiBudgetAttempt).values(**incident))
    with pytest.raises(IntegrityError):
        with db.begin_nested():
            db.execute(insert(AiBudgetAttempt).values(
                **(incident | {"id": uuid4(), "dispatch_owner": uuid4(),
                             "dispatch_generation": 1, "dispatch_claimed_at": CLAIMED,
                             "provider_request_id": uuid4()})))
    db.commit()
    assert db.scalar(select(AiBudgetAttempt.id).where(AiBudgetAttempt.attempt_kind == "incident")) == incident["id"]


def test_terminal_erasure_preserves_historical_claim_tuple(db):
    user = User(email="fictional-erasure@example.com", password_hash="$argon2id$synthetic-test-hash")
    db.add(user)
    db.flush()
    user_id = user.id
    owner = uuid4()
    db.execute(insert(AiBudgetAttempt).values(**request_values(user_id=user_id,
        state="settled", actual_micro_eur=100, finalized_at=FINALIZED,
        dispatch_owner=owner, dispatch_generation=2, dispatch_claimed_at=CLAIMED,
        provider_request_id=uuid4(), provider_reference="opaque-reference",
    )))
    db.commit()
    row = db.scalar(select(AiBudgetAttempt))
    original_id = row.id
    claim = (row.dispatch_owner, row.dispatch_generation, row.dispatch_claimed_at)
    amount = row.actual_micro_eur
    assert row.user_id == user_id
    assert claim == (owner, 2, CLAIMED)
    db.execute(update(AiBudgetAttempt).where(AiBudgetAttempt.id == original_id).values(
        user_id=None, idempotency_key=None, fingerprint=None, fingerprint_key_version=None,
        provider_request_id=None, provider_reference=None, identity_erased_at=ERASED,
    ))
    db.commit()
    db.expire_all()
    row = db.get(AiBudgetAttempt, original_id)
    assert (row.dispatch_owner, row.dispatch_generation, row.dispatch_claimed_at) == claim
    assert row.actual_micro_eur == amount and row.reserved_micro_eur == 1000
    assert (row.user_id, row.idempotency_key, row.fingerprint,
            row.fingerprint_key_version, row.provider_request_id,
            row.provider_reference) == (None,) * 6
    assert row.identity_erased_at == ERASED
    with pytest.raises(IntegrityError):
        with db.begin_nested():
            db.execute(insert(AiBudgetAttempt).values(**request_values(
                identity_erased_at=ERASED, idempotency_key=None, fingerprint=None,
                fingerprint_key_version=None,
            )))
    with pytest.raises(IntegrityError):
        with db.begin_nested():
            db.execute(insert(AiBudgetAttempt).values(**request_values(
                state="settled", actual_micro_eur=1, finalized_at=FINALIZED,
                dispatch_owner=uuid4(), dispatch_generation=2, dispatch_claimed_at=CLAIMED,
                identity_erased_at=ERASED, idempotency_key=None, fingerprint=None,
                fingerprint_key_version=None, provider_reference="retained-reference",
            )))


def test_account_deletion_keeps_unresolved_financial_attempt(db):
    user = User(email="fictional-ledger@example.com", password_hash="$argon2id$synthetic-test-hash")
    db.add(user)
    db.flush()
    identifier = user.id
    db.execute(insert(AiBudgetAttempt).values(**request_values(user_id=identifier)))
    db.commit()
    db.execute(delete(User).where(User.id == identifier))
    db.commit()
    row = db.scalar(select(AiBudgetAttempt))
    assert row.user_id is None and row.state == "reserved"
    assert row.idempotency_key is not None and row.fingerprint is not None


def test_migration_declares_data_preserving_downgrade_refusal():
    source = (Path(__file__).resolve().parents[1] / "alembic/versions/0006_ai_budget_ledger.py").read_text()
    tree = ast.parse(source)
    downgrade = next(node for node in tree.body if isinstance(node, ast.FunctionDef)
                     and node.name == "downgrade")
    assert any(isinstance(node, ast.Raise) for node in ast.walk(downgrade))
    assert "0005_user_profile" in source
    assert "INSERT INTO ai_budget_control" in source

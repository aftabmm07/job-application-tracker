"""Opt-in PostgreSQL NUMERIC checks; synthetic writes always roll back."""

from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from uuid import uuid4

import pytest
from sqlalchemy import insert, select, text, update
from sqlalchemy.exc import DataError, IntegrityError

from app.models import AiBudgetAttempt, AiBudgetMonth, User

CREATED = datetime(2030, 1, 1, tzinfo=UTC)
CLAIMED = CREATED + timedelta(minutes=1)
FINALIZED = CREATED + timedelta(minutes=3)
UPDATED = CREATED + timedelta(minutes=5)
MAX_BIGINT = 2**63 - 1
MAX_NUMERIC38 = Decimal("9" * 38)


@pytest.fixture
def ledger_connection(pg_engine):
    connection = pg_engine.connect()
    transaction = connection.begin()
    try:
        connection.execute(insert(AiBudgetMonth).values(month_start_utc=date(2030, 1, 1)))
        user_id = connection.execute(insert(User).values(
            email="fictional-ledger@example.com",
            password_hash="$argon2id$synthetic-test-hash",
        ).returning(User.id)).scalar_one()
        yield connection, user_id
    finally:
        if transaction.is_active:
            transaction.rollback()
        connection.close()


def settled_request(user_id, **changes):
    row = dict(
        id=uuid4(), attempt_kind="request", month_start_utc=date(2030, 1, 1),
        user_id=user_id, idempotency_key=uuid4(), fingerprint=b"f" * 32,
        fingerprint_key_version="v1", state="settled", reserved_micro_eur=1000,
        dispatch_owner=uuid4(), dispatch_generation=1, dispatch_claimed_at=CLAIMED,
        provider_request_id=uuid4(), actual_micro_eur=1, finalized_at=FINALIZED,
        created_at=CREATED, updated_at=UPDATED,
    )
    row.update(changes)
    return row


def reject_insert(connection, row, exceptions=(IntegrityError, DataError)):
    with pytest.raises(exceptions):
        with connection.begin_nested():
            connection.execute(insert(AiBudgetAttempt).values(**row))


def test_postgresql_month_date_check_rejects_infinity_and_non_first_day(ledger_connection):
    connection, _ = ledger_connection
    connection.execute(text("INSERT INTO ai_budget_months (month_start_utc) VALUES (DATE '2030-02-01')"))
    for invalid in ("infinity", "-infinity", "2030-02-02"):
        with pytest.raises(IntegrityError):
            with connection.begin_nested():
                connection.execute(text(
                    "INSERT INTO ai_budget_months (month_start_utc) VALUES (CAST(:value AS DATE))"
                ), {"value": invalid})


def test_postgresql_bigint_boundary_and_first_oversized_integer(ledger_connection):
    connection, user_id = ledger_connection
    ordinary = settled_request(user_id, actual_micro_eur=MAX_BIGINT)
    connection.execute(insert(AiBudgetAttempt).values(**ordinary))
    assert connection.scalar(select(AiBudgetAttempt.actual_micro_eur).where(
        AiBudgetAttempt.id == ordinary["id"])) == MAX_BIGINT

    reject_insert(connection, settled_request(user_id, actual_micro_eur=MAX_BIGINT + 1), (DataError,))
    exceptional = settled_request(
        user_id, actual_micro_eur=None,
        exceptional_actual_micro_eur=Decimal(MAX_BIGINT + 1),
        incident_code="individual_overflow",
    )
    connection.execute(insert(AiBudgetAttempt).values(**exceptional))
    assert connection.scalar(select(AiBudgetAttempt.exceptional_actual_micro_eur).where(
        AiBudgetAttempt.id == exceptional["id"])) == Decimal(MAX_BIGINT + 1)


@pytest.mark.parametrize("classification", [None, "accounting_discrepancy"])
def test_postgresql_exceptional_amount_requires_valid_classification(ledger_connection, classification):
    connection, user_id = ledger_connection
    reject_insert(connection, settled_request(
        user_id, actual_micro_eur=None,
        exceptional_actual_micro_eur=Decimal(MAX_BIGINT + 1),
        incident_code=classification,
    ), (IntegrityError,))


def test_postgresql_unclaimed_oversized_unexpected_charge_uses_original_attempt(ledger_connection):
    connection, user_id = ledger_connection
    row = settled_request(
        user_id, actual_micro_eur=None,
        exceptional_actual_micro_eur=Decimal(MAX_BIGINT + 1),
        incident_code="unexpected_charge", dispatch_owner=None,
        dispatch_generation=None, dispatch_claimed_at=None, provider_request_id=None,
    )
    connection.execute(insert(AiBudgetAttempt).values(**row))
    attempts = connection.execute(select(AiBudgetAttempt.id, AiBudgetAttempt.exceptional_actual_micro_eur)).all()
    assert [tuple(item) for item in attempts] == [(row["id"], Decimal(MAX_BIGINT + 1))]


def test_postgresql_numeric38_maximum_is_exact(ledger_connection):
    connection, user_id = ledger_connection
    connection.execute(update(AiBudgetMonth).where(
        AiBudgetMonth.month_start_utc == date(2030, 1, 1)
    ).values(settled_micro_eur=MAX_NUMERIC38))
    assert connection.scalar(select(AiBudgetMonth.settled_micro_eur)) == MAX_NUMERIC38
    row = settled_request(
        user_id, actual_micro_eur=None,
        exceptional_actual_micro_eur=MAX_NUMERIC38,
        incident_code="individual_overflow",
    )
    connection.execute(insert(AiBudgetAttempt).values(**row))
    assert connection.scalar(select(AiBudgetAttempt.exceptional_actual_micro_eur)) == MAX_NUMERIC38


def test_postgresql_numeric38_overflow_is_rejected(ledger_connection):
    connection, user_id = ledger_connection
    beyond = Decimal(10**38)
    with pytest.raises((DataError, IntegrityError)):
        with connection.begin_nested():
            connection.execute(update(AiBudgetMonth).where(
                AiBudgetMonth.month_start_utc == date(2030, 1, 1)
            ).values(settled_micro_eur=beyond))
    reject_insert(connection, settled_request(
        user_id, actual_micro_eur=None,
        exceptional_actual_micro_eur=beyond, incident_code="individual_overflow",
    ))


@pytest.mark.parametrize("special", ["NaN", "Infinity", "-Infinity"])
def test_postgresql_rejects_nonfinite_month_and_exceptional_amounts(ledger_connection, special):
    connection, user_id = ledger_connection
    with pytest.raises((IntegrityError, DataError)):
        with connection.begin_nested():
            connection.execute(text(
                "INSERT INTO ai_budget_months (month_start_utc, settled_micro_eur) "
                "VALUES ('2030-02-01', CAST(:special AS NUMERIC))"
            ), {"special": special})
    reject_insert(connection, settled_request(
        user_id, actual_micro_eur=None,
        exceptional_actual_micro_eur=Decimal(special), incident_code="individual_overflow",
    ))

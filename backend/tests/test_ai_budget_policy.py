"""Offline checks for AI settings and pure budget arithmetic."""

from datetime import datetime, timedelta, timezone

import pytest

from app.ai_budget_policy import (
    AiBudgetConfigurationError, AiBudgetSettings, DEFAULT_WARNING_MICRO_EUR,
    MAX_SETTLED_MICRO_EUR, MONTHLY_CAP_MICRO_EUR, has_budget_capacity,
    utc_calendar_month, warning_reached,
)


def test_default_is_disabled_with_fixed_cap_and_warning():
    settings = AiBudgetSettings.from_environment({})
    assert settings.enabled is False
    assert settings.monthly_cap_micro_eur == 10_000_000
    assert settings.warning_micro_eur == 8_000_000


def test_explicit_enable_and_lower_warning():
    settings = AiBudgetSettings.from_environment({
        "AI_IMPORT_ENABLED": "true", "AI_BUDGET_WARNING_MICRO_EUR": "7000000",
    })
    assert settings.enabled is True
    assert settings.warning_micro_eur == 7_000_000


@pytest.mark.parametrize("values", [
    {"AI_IMPORT_ENABLED": "True"}, {"AI_IMPORT_ENABLED": "yes"},
    {"AI_BUDGET_WARNING_MICRO_EUR": "-1"},
    {"AI_BUDGET_WARNING_MICRO_EUR": "8000000.0"},
    {"AI_BUDGET_WARNING_MICRO_EUR": "10000001"},
    {"AI_BUDGET_WARNING_MICRO_EUR": ""},
    {"AI_MONTHLY_BUDGET_MICRO_EUR": "10000001"},
    {"AI_MONTHLY_BUDGET_MICRO_EUR": "10000000"},
])
def test_invalid_environment_fails_closed_without_values_in_errors(values):
    with pytest.raises(AiBudgetConfigurationError) as error:
        AiBudgetSettings.from_environment(values)
    assert all(value not in str(error.value) for value in values.values() if value)


@pytest.mark.parametrize("settings", [
    {"enabled": 1}, {"monthly_cap_micro_eur": 10_000_001},
    {"monthly_cap_micro_eur": 10_000_000.0}, {"warning_micro_eur": True},
    {"warning_micro_eur": -1},
])
def test_direct_settings_construction_cannot_bypass_policy(settings):
    with pytest.raises(AiBudgetConfigurationError):
        AiBudgetSettings(**settings)


def test_exact_cap_one_micro_euro_over_and_existing_over_budget_liabilities():
    assert has_budget_capacity(9_999_999, 0, 1)
    assert not has_budget_capacity(9_999_999, 0, 2)
    assert not has_budget_capacity(9_000_000, 1_000_001, 1)
    assert not has_budget_capacity(10_000_000, 0, 1)


@pytest.mark.parametrize("settled", [10_000_000, 10_000_001, 10_200_000,
                                     MAX_SETTLED_MICRO_EUR])
def test_valid_over_budget_settled_liabilities_block_reservations_and_warn(settled):
    assert not has_budget_capacity(settled, 0, 1)
    assert warning_reached(settled, 0)


def test_combined_liabilities_exceeding_cap_block_reservation():
    assert not has_budget_capacity(9_900_000, 200_000, 1)
    assert warning_reached(9_900_000, 200_000)


def test_warning_includes_reservations_at_exact_eight_euros():
    assert not warning_reached(7_999_998, 1)
    assert warning_reached(7_999_999, 1)
    assert warning_reached(0, DEFAULT_WARNING_MICRO_EUR)


@pytest.mark.parametrize("bad", [-1, True, False, 1.0, "1"])
def test_invalid_amount_types_and_negative_values_are_rejected(bad):
    for position in range(3):
        args = [1, 1, 1]
        args[position] = bad
        with pytest.raises(ValueError):
            has_budget_capacity(*args)
    with pytest.raises(ValueError):
        warning_reached(bad, 0)


def test_settled_liability_above_signed_bigint_is_rejected():
    with pytest.raises(ValueError):
        has_budget_capacity(MAX_SETTLED_MICRO_EUR + 1, 0, 1)
    with pytest.raises(ValueError):
        warning_reached(MAX_SETTLED_MICRO_EUR + 1, 0)


@pytest.mark.parametrize("position", [1, 2])
def test_reserved_and_proposed_amounts_above_cap_are_rejected(position):
    amounts = [0, 0, 1]
    amounts[position] = MONTHLY_CAP_MICRO_EUR + 1
    with pytest.raises(ValueError):
        has_budget_capacity(*amounts)


def test_warning_threshold_and_reserved_total_above_cap_are_rejected():
    with pytest.raises(ValueError):
        warning_reached(0, MONTHLY_CAP_MICRO_EUR + 1)
    with pytest.raises(ValueError):
        warning_reached(0, 0, MONTHLY_CAP_MICRO_EUR + 1)


def test_zero_reservation_is_rejected():
    with pytest.raises(ValueError):
        has_budget_capacity(0, 0, 0)


def test_utc_month_boundaries_and_year_rollover():
    assert utc_calendar_month(datetime(2026, 12, 31, 23, 59, tzinfo=timezone.utc)).isoformat() == "2026-12-01"
    assert utc_calendar_month(datetime(2027, 1, 1, tzinfo=timezone.utc)).isoformat() == "2027-01-01"
    berlin = timezone(timedelta(hours=1))
    assert utc_calendar_month(datetime(2027, 1, 1, 0, 30, tzinfo=berlin)).isoformat() == "2026-12-01"


@pytest.mark.parametrize("instant", [datetime(2026, 1, 1), None, "2026-01-01"])
def test_naive_or_invalid_timestamps_are_rejected(instant):
    with pytest.raises(ValueError, match="timezone-aware"):
        utc_calendar_month(instant)


def test_policy_has_no_persistent_counter_or_database_dependency():
    assert has_budget_capacity(0, 0, MONTHLY_CAP_MICRO_EUR)
    assert has_budget_capacity(0, 0, MONTHLY_CAP_MICRO_EUR)

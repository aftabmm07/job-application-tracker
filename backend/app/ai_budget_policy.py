"""Pure, provider-independent AI budget policy. No ledger or concurrency control."""

from dataclasses import dataclass
from datetime import date, datetime, timezone
from collections.abc import Mapping
import os
import re


MONTHLY_CAP_MICRO_EUR = 10_000_000
DEFAULT_WARNING_MICRO_EUR = 8_000_000
MAX_SETTLED_MICRO_EUR = 2**63 - 1


class AiBudgetConfigurationError(ValueError):
    """Invalid AI configuration; messages never contain supplied values."""


def _amount(value: int, name: str, maximum: int = MONTHLY_CAP_MICRO_EUR) -> int:
    if type(value) is not int or not 0 <= value <= maximum:
        raise ValueError(f"{name} must be a nonnegative integer micro-euro amount within its limit")
    return value


@dataclass(frozen=True)
class AiBudgetSettings:
    enabled: bool = False
    monthly_cap_micro_eur: int = MONTHLY_CAP_MICRO_EUR
    warning_micro_eur: int = DEFAULT_WARNING_MICRO_EUR

    def __post_init__(self) -> None:
        if (type(self.enabled) is not bool
                or type(self.monthly_cap_micro_eur) is not int
                or self.monthly_cap_micro_eur != MONTHLY_CAP_MICRO_EUR):
            raise AiBudgetConfigurationError("AI monthly budget is fixed and enabled must be boolean")
        if (type(self.warning_micro_eur) is not int
                or not 0 <= self.warning_micro_eur <= MONTHLY_CAP_MICRO_EUR):
            raise AiBudgetConfigurationError("AI warning threshold is invalid")

    @classmethod
    def from_environment(cls, values: Mapping[str, str]) -> "AiBudgetSettings":
        enabled = values.get("AI_IMPORT_ENABLED", "false")
        if enabled not in {"true", "false"}:
            raise AiBudgetConfigurationError("AI_IMPORT_ENABLED must be true or false")
        if "AI_MONTHLY_BUDGET_MICRO_EUR" in values:
            raise AiBudgetConfigurationError("AI monthly budget is fixed and cannot be overridden")
        warning = values.get("AI_BUDGET_WARNING_MICRO_EUR", str(DEFAULT_WARNING_MICRO_EUR))
        if not isinstance(warning, str) or not re.fullmatch(r"[0-9]{1,8}", warning):
            raise AiBudgetConfigurationError("AI_BUDGET_WARNING_MICRO_EUR is invalid")
        warning_amount = int(warning)
        if not 0 <= warning_amount <= MONTHLY_CAP_MICRO_EUR:
            raise AiBudgetConfigurationError("AI_BUDGET_WARNING_MICRO_EUR is outside the monthly cap")
        return cls(enabled == "true", MONTHLY_CAP_MICRO_EUR, warning_amount)


def get_ai_budget_settings() -> AiBudgetSettings:
    """Read only AI settings; deliberately do not load the ordinary project .env."""
    return AiBudgetSettings.from_environment(os.environ)


def utc_calendar_month(instant: datetime) -> date:
    if not isinstance(instant, datetime) or instant.tzinfo is None or instant.utcoffset() is None:
        raise ValueError("A timezone-aware timestamp is required")
    utc = instant.astimezone(timezone.utc)
    return date(utc.year, utc.month, 1)


def has_budget_capacity(settled: int, reserved: int, proposed: int) -> bool:
    """Check a snapshot only; database writes must separately enforce the cap atomically."""
    settled = _amount(settled, "settled", MAX_SETTLED_MICRO_EUR)
    reserved = _amount(reserved, "reserved")
    proposed = _amount(proposed, "proposed")
    if proposed == 0:
        raise ValueError("proposed reservation must be positive")
    return settled + reserved + proposed <= MONTHLY_CAP_MICRO_EUR


def warning_reached(settled: int, reserved: int, threshold: int = DEFAULT_WARNING_MICRO_EUR) -> bool:
    settled = _amount(settled, "settled", MAX_SETTLED_MICRO_EUR)
    reserved = _amount(reserved, "reserved")
    threshold = _amount(threshold, "threshold")
    return settled + reserved >= threshold

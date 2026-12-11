"""Storage charges: plain Python and Decimal (never float). The LLM never does this math.

Everything comes from data/policy.yaml (a SAMPLE POLICY). How days are counted is explained
there and in the README; the one function that counts them is days_used(), shared by
calc_charges() and the Phase 6 label.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation

from pydantic import BaseModel

from core.timeline import Timeline

CENT = Decimal("0.01")


class ChargeError(Exception):
    """The charge cannot be calculated (bad policy, unknown size class, ...).

    Never guess a price: the caller (for example the agent) must send the case to a human.
    """


NOT_LOADED_REASON = "export reported not loaded; storage treatment depends on carrier terms"


def _guard(container: Timeline) -> None:
    """Cases no tariff arithmetic can settle: they must go to a human, never to a guess."""
    if container.direction not in ("import", "export"):
        raise ChargeError(f"{container.container_no}: direction is unknown")
    if container.direction == "export" and container.state == "not_loaded":
        raise ChargeError(NOT_LOADED_REASON)


# ------------------------------------------------------------------ day counting
def days_used(start: datetime, end: datetime) -> int:
    """Calendar days used between start and end (the ONE day-counting rule).

    The start day is day 0 and is not counted; day 1 is the next calendar date; any part of a
    calendar day counts as a full day, and the end day counts as used. Never negative.
        Mon 22:30 -> Mon 23:00 = 0      Mon 22:30 -> Tue 00:15 = 1      Mon 22:30 -> Fri 00:15 = 4
    """
    return max(0, (end.date() - start.date()).days)


def chargeable_days(used: int, free_days: int) -> int:
    """Days beyond the free time. A container is 'over free time' when this is above 0."""
    return max(0, used - free_days)


# ------------------------------------------------------------------ policy
@dataclass(frozen=True)
class ChargePolicy:
    currency: str
    free_days: dict[str, int]
    base_rates: dict[str, Decimal]
    escalation_after: int | None  # chargeable days at the base rate before the tier starts
    escalated_rates: dict[str, Decimal]
    size_by_length_code: dict[str, str]


def _money(value, where: str) -> Decimal:
    try:
        amount = Decimal(str(value))  # str() of a YAML number is exactly what was written
    except InvalidOperation as exc:
        raise ChargeError(f"policy {where}: {value!r} is not a number") from exc
    if not amount.is_finite() or amount < 0:
        raise ChargeError(f"policy {where}: {value!r} must be a non-negative number")
    return amount


def parse_charge_policy(policy: dict) -> ChargePolicy:
    try:
        free = {k: int(v) for k, v in policy["free_days"].items()}
        base = {str(k): _money(v, f"daily_rates[{k}]") for k, v in policy["daily_rates"].items()}
        sizes = {str(k): str(v) for k, v in policy["size_class_by_length_code"].items()}
        currency = str(policy.get("currency", ""))
    except (KeyError, AttributeError, TypeError, ValueError) as exc:
        raise ChargeError(f"policy is missing or has a bad charge setting: {exc!r}") from exc
    if not {"import", "export"} <= set(free):
        raise ChargeError("policy free_days needs both 'import' and 'export'")
    tier = policy.get("escalation")
    after, esc = None, {}
    if tier:  # at most one tier; no block = no escalation
        try:
            after = int(tier["after_chargeable_days"])
            esc = {str(k): _money(v, f"escalation.daily_rates[{k}]")
                   for k, v in tier["daily_rates"].items()}
        except (KeyError, AttributeError, TypeError, ValueError) as exc:
            raise ChargeError(f"policy escalation block is bad: {exc!r}") from exc
        if after < 0:
            raise ChargeError("policy escalation.after_chargeable_days must be >= 0")
    return ChargePolicy(currency, free, base, after, esc, sizes)


def size_class(iso_type: str | None, cp: ChargePolicy) -> str:
    """'20' or '40' from the first character of the ISO type code, using the policy lookup."""
    if not iso_type:
        raise ChargeError("cannot determine the size class: the container has no ISO type code")
    try:
        return cp.size_by_length_code[iso_type[0]]
    except KeyError:
        raise ChargeError(
            f"cannot determine the size class from ISO type code {iso_type!r} "
            f"(first character {iso_type[0]!r} is not in policy size_class_by_length_code)"
        ) from None


# ------------------------------------------------------------------ result + calculation
class ChargeResult(BaseModel):
    container_no: str
    direction: str
    size_class: str
    currency: str
    dwell_start: datetime | None
    dwell_end: datetime | None  # the gate-out / loaded time, or as_of while ongoing
    ongoing: bool  # True = still in the yard: this is the charge SO FAR
    free_days: int
    days_used: int
    chargeable_days: int
    base_days: int  # chargeable days at base_rate
    escalated_days: int  # chargeable days at escalated_rate (0 if there is no tier)
    base_rate: Decimal
    escalated_rate: Decimal | None
    total: Decimal
    note: str | None = None


def calc_charges(container: Timeline, policy: dict) -> ChargeResult:
    """Charges for one container. `container` is its Timeline (built for some as_of time).

    Raises ChargeError if the charge cannot be calculated; never guesses.
    """
    cp = parse_charge_policy(policy)
    _guard(container)
    size = size_class(container.iso_type, cp)
    if size not in cp.base_rates:
        raise ChargeError(f"policy daily_rates has no rate for size class {size!r}")
    if cp.escalation_after is not None and size not in cp.escalated_rates:
        raise ChargeError(f"policy escalation has no rate for size class {size!r}")
    free = cp.free_days[container.direction]
    base_rate = cp.base_rates[size]
    esc_rate = cp.escalated_rates[size] if cp.escalation_after is not None else None

    used = chargeable = base_days = esc_days = 0
    note = None
    start, end = container.dwell_start, container.dwell_end
    if start is None or end is None:
        note = "the storage clock has not started (no discharge / gate-in event up to as_of)"
    else:
        if end < start:
            note = "end time is before start time (check the data); counted as 0 days"
        used = days_used(start, end)
        chargeable = chargeable_days(used, free)
        if cp.escalation_after is None:
            base_days = chargeable
        else:
            base_days = min(chargeable, cp.escalation_after)
            esc_days = chargeable - base_days
    total = base_days * base_rate
    if esc_rate is not None:
        total += esc_days * esc_rate
    return ChargeResult(
        container_no=container.container_no, direction=container.direction, size_class=size,
        currency=cp.currency, dwell_start=start, dwell_end=end, ongoing=container.ongoing,
        free_days=free, days_used=used, chargeable_days=chargeable, base_days=base_days,
        escalated_days=esc_days, base_rate=base_rate, escalated_rate=esc_rate,
        total=total.quantize(CENT, rounding=ROUND_HALF_UP), note=note,
    )


# ------------------------------------------------------------------ free time
class FreeTimeResult(BaseModel):
    container_no: str
    direction: str
    free_days: int
    days_used: int  # same day counter as the charges (days_used)
    free_days_remaining: int  # free_days - days_used, never below 0
    free_time_ends_on: date | None  # the LAST free calendar day (days_used == free_days that day)
    free_time_expired: bool  # True once chargeable days are above 0 (the day AFTER ends_on)
    ongoing: bool  # True = still in the yard, so these figures are as of as_of
    note: str | None = None


def free_time_status(container: Timeline, policy: dict) -> FreeTimeResult:
    """Free time left, from the same day counter and policy free days as calc_charges.

    The last free day is start date + free days: on that day days_used equals the free days and
    chargeable days are 0; the next calendar day chargeable days are 1.
    Needs no size class (free days do not depend on it). Raises ChargeError for the cases that
    must go to a human (unknown direction, export reported not loaded).
    """
    cp = parse_charge_policy(policy)
    _guard(container)
    free = cp.free_days[container.direction]
    start, end = container.dwell_start, container.dwell_end
    if start is None or end is None:
        return FreeTimeResult(
            container_no=container.container_no, direction=container.direction, free_days=free,
            days_used=0, free_days_remaining=free, free_time_ends_on=None,
            free_time_expired=False, ongoing=container.ongoing,
            note="the storage clock has not started (no discharge / gate-in event up to as_of)")
    used = days_used(start, end)
    return FreeTimeResult(
        container_no=container.container_no, direction=container.direction, free_days=free,
        days_used=used, free_days_remaining=max(0, free - used),
        free_time_ends_on=start.date() + timedelta(days=free),
        free_time_expired=chargeable_days(used, free) > 0, ongoing=container.ongoing)

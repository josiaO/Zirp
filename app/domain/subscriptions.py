"""Parking subscriptions (Season / VIP / VVIP ...): pricing and periods. Pure, no database.

The site sets each plan's terms: the billing unit (day, week, month, year),
the price for ONE car for ONE unit, the minimum and maximum number of units a
customer may buy, and discount tiers:

* by length — e.g. 3+ months 5 % off, 12+ months 15 % off;
* by number of cars — e.g. 2+ cars 10 % off.

``cars`` is how many of the account's cars may be inside at the same time
("seats"). Paying for one car keeps the one-car-at-a-time rule of a private
owner; paying for all of them lets all of them in together.

Discounts are applied one after the other (length first, then cars) and the
total is rounded to whole currency units for TZS. The server always prices a
purchase itself; a browser only ever displays the server's quote.
"""

from __future__ import annotations

import calendar
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal

DAY = "DAY"
WEEK = "WEEK"
MONTH = "MONTH"
YEAR = "YEAR"
UNITS = (DAY, WEEK, MONTH, YEAR)
UNIT_LABELS = {DAY: ("day", "days"), WEEK: ("week", "weeks"), MONTH: ("month", "months"), YEAR: ("year", "years")}

# Group billing modes
BILLING_MANUAL = "MANUAL"              # staff manage each car's validity dates (default, unchanged behaviour)
BILLING_SUBSCRIPTION = "SUBSCRIPTION"  # access comes from a paid subscription covering today
BILLING_MODES = (BILLING_MANUAL, BILLING_SUBSCRIPTION)

# Subscription states
PENDING = "PENDING"      # chosen and priced, waiting for the money
ACTIVE = "ACTIVE"        # paid: covers starts_at .. ends_at
FAILED = "FAILED"        # payment failed or expired; never covered anything
CANCELLED = "CANCELLED"  # stopped by staff (refund handled outside)
STATES = (PENDING, ACTIVE, FAILED, CANCELLED)

MAX_UNITS_LIMIT = 520     # sanity cap (10 years of weeks)
MAX_CARS_LIMIT = 500


class PricingError(ValueError):
    """The requested purchase does not fit the plan's terms."""


@dataclass(frozen=True)
class Tier:
    minimum: int      # units (length tiers) or cars (car tiers)
    percent: Decimal  # 0 < percent < 100


@dataclass(frozen=True)
class PlanTerms:
    unit: str
    price_per_unit: Decimal          # one car, one unit
    currency: str = "TZS"
    min_units: int = 1
    max_units: int = 12
    length_tiers: tuple[Tier, ...] = ()
    car_tiers: tuple[Tier, ...] = ()


@dataclass(frozen=True)
class Quote:
    unit: str
    units: int
    cars: int
    currency: str
    price_per_unit: Decimal
    subtotal: Decimal
    length_percent: Decimal
    length_discount: Decimal
    car_percent: Decimal
    car_discount: Decimal
    total: Decimal
    lines: tuple[str, ...] = field(default=())

    def as_dict(self) -> dict:
        return {
            "unit": self.unit,
            "units": self.units,
            "cars": self.cars,
            "currency": self.currency,
            "price_per_unit": _num(self.price_per_unit),
            "subtotal": _num(self.subtotal),
            "length_percent": _num(self.length_percent),
            "length_discount": _num(self.length_discount),
            "car_percent": _num(self.car_percent),
            "car_discount": _num(self.car_discount),
            "discount_total": _num(self.length_discount + self.car_discount),
            "total": _num(self.total),
            "lines": list(self.lines),
        }


def _num(value: Decimal) -> float | int:
    return int(value) if value == value.to_integral_value() else float(value)


def _dec(value) -> Decimal:
    try:
        result = Decimal(str(value))
    except Exception as exc:  # noqa: BLE001 - any bad literal is a pricing error
        raise PricingError(f"Not a number: {value!r}") from exc
    if not result.is_finite():
        raise PricingError(f"Not a number: {value!r}")
    return result


def parse_tiers(raw, *, what: str) -> tuple[Tier, ...]:
    """Accept [{"min": 3, "percent": 5}, ...] or "3:5, 12:15"; validate and sort."""
    items: list[tuple] = []
    if raw in (None, "", []):
        return ()
    if isinstance(raw, str):
        for chunk in raw.replace(";", ",").split(","):
            chunk = chunk.strip()
            if not chunk:
                continue
            if ":" not in chunk:
                raise PricingError(f"{what} discount '{chunk}' must look like 3:10 (from 3 {what}, 10 % off)")
            left, right = chunk.split(":", 1)
            items.append((left.strip(), right.strip().rstrip("%")))
    else:
        for item in raw:
            if isinstance(item, dict):
                items.append((item.get("min", item.get("minimum")), item.get("percent")))
            else:
                items.append(tuple(item))
    tiers: dict[int, Decimal] = {}
    for minimum, percent in items:
        try:
            m = int(str(minimum))
        except ValueError as exc:
            raise PricingError(f"{what} discount: '{minimum}' is not a whole number") from exc
        p = _dec(percent)
        if m < 2:
            raise PricingError(f"{what} discount must start at 2 or more {what}")
        if not (Decimal(0) < p < Decimal(100)):
            raise PricingError(f"{what} discount must be between 0 and 100 %")
        tiers[m] = p
    return tuple(Tier(m, tiers[m]) for m in sorted(tiers))


def tiers_text(tiers: tuple[Tier, ...]) -> str:
    return ", ".join(f"{t.minimum}:{_num(t.percent)}" for t in tiers)


def tiers_json(tiers: tuple[Tier, ...]) -> list[dict]:
    return [{"min": t.minimum, "percent": _num(t.percent)} for t in tiers]


def validate_terms(terms: PlanTerms) -> PlanTerms:
    if terms.unit not in UNITS:
        raise PricingError(f"Billing unit must be one of {', '.join(UNITS)}")
    if terms.price_per_unit <= 0:
        raise PricingError("Set a price above zero")
    if not (1 <= terms.min_units <= terms.max_units <= MAX_UNITS_LIMIT):
        raise PricingError(f"Minimum and maximum length must satisfy 1 <= minimum <= maximum <= {MAX_UNITS_LIMIT}")
    return terms


def best_percent(tiers: tuple[Tier, ...], amount: int) -> Decimal:
    best = Decimal(0)
    for tier in tiers:
        if amount >= tier.minimum:
            best = tier.percent
    return best


def _round_money(value: Decimal, currency: str) -> Decimal:
    places = Decimal("1") if currency.upper() == "TZS" else Decimal("0.01")
    return value.quantize(places, rounding=ROUND_HALF_UP)


def quote(terms: PlanTerms, *, units: int, cars: int) -> Quote:
    validate_terms(terms)
    units = int(units)
    cars = int(cars)
    if not (terms.min_units <= units <= terms.max_units):
        raise PricingError(f"Choose between {terms.min_units} and {terms.max_units} {unit_label(terms.unit, 2)}")
    if not (1 <= cars <= MAX_CARS_LIMIT):
        raise PricingError("Choose at least one car")
    currency = (terms.currency or "TZS").upper()
    subtotal = terms.price_per_unit * units * cars
    length_percent = best_percent(terms.length_tiers, units)
    after_length = subtotal * (Decimal(100) - length_percent) / Decimal(100)
    car_percent = best_percent(terms.car_tiers, cars)
    after_cars = after_length * (Decimal(100) - car_percent) / Decimal(100)
    total = _round_money(after_cars, currency)
    length_discount = _round_money(subtotal - after_length, currency)
    car_discount = (_round_money(subtotal, currency) - length_discount) - total
    lines = [f"{cars} car{'s' if cars != 1 else ''} x {units} {unit_label(terms.unit, units)} x "
             f"{currency} {_num(terms.price_per_unit):,} = {currency} {_num(_round_money(subtotal, currency)):,}"]
    if length_percent:
        lines.append(f"{_num(length_percent)} % off for {units} {unit_label(terms.unit, units)}: -{currency} {_num(length_discount):,}")
    if car_percent:
        lines.append(f"{_num(car_percent)} % off for {cars} cars: -{currency} {_num(car_discount):,}")
    lines.append(f"Total {currency} {_num(total):,}")
    return Quote(
        unit=terms.unit, units=units, cars=cars, currency=currency, price_per_unit=terms.price_per_unit,
        subtotal=_round_money(subtotal, currency), length_percent=length_percent, length_discount=length_discount,
        car_percent=car_percent, car_discount=car_discount, total=total, lines=tuple(lines),
    )


def unit_label(unit: str, count: int) -> str:
    one, many = UNIT_LABELS.get(unit, ("unit", "units"))
    return one if count == 1 else many


def add_units(start: datetime, unit: str, units: int) -> datetime:
    """End of a period: calendar months/years (31 Jan + 1 month = 28/29 Feb), days, weeks."""
    if unit == DAY:
        return start + timedelta(days=units)
    if unit == WEEK:
        return start + timedelta(weeks=units)
    months = units * (12 if unit == YEAR else 1)
    if unit not in (MONTH, YEAR):
        raise PricingError(f"Unknown billing unit {unit}")
    month_index = start.month - 1 + months
    year = start.year + month_index // 12
    month = month_index % 12 + 1
    day = min(start.day, calendar.monthrange(year, month)[1])
    return start.replace(year=year, month=month, day=day)


def next_start(now: datetime, covered_until: datetime | None) -> datetime:
    """A renewal starts when the current paid period ends; otherwise now."""
    if covered_until is not None and covered_until > now:
        return covered_until
    return now

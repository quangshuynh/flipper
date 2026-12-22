"""The fees the owner expects to pay, as named profiles that can be edited.

A profile is an assumption about future sales. What was really charged on a sale is recorded with
that sale and is never taken from here. Published fees can be copied in as a start (see
``marketplace/fees.py``). The copy belongs to the owner: a later version of Flipper with other
published fees does not change it.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Mapping
from dataclasses import dataclass
from decimal import Decimal
from typing import TYPE_CHECKING

from inventory.amounts import (
    clean_text,
    format_percent,
    format_money,
    parse_day,
    parse_percent,
    parse_url,
    parse_usd,
)
from inventory.errors import InventoryValidationError, RecordNotFoundError
from marketplace.channels import channel_label
from marketplace.fees import FEE_PRESETS, FeePreset, preset
from marketplace.listings import platform_key
from sales.profitability import FeeSchedule

if TYPE_CHECKING:
    from inventory.store import InventoryStore

NAME_MAX = 80
NOTE_MAX = 1000
SOURCE_MAX = 500

# Form field -> (label, field of FeeSchedule). A blank is refused, because a fee that nobody filled
# in must not turn into "no fee".
_RATES = {
    "percent": ("marketplace percentage", "percent_bps"),
    "promoted": ("promoted listing rate", "promoted_bps"),
    "payment_percent": ("payment processing percentage", "payment_percent_bps"),
}
_AMOUNTS = {
    "fixed": ("fixed fee per order", "fixed_cents"),
    "minimum": ("minimum marketplace fee", "minimum_cents"),
    "payment_fixed": ("fixed payment processing fee", "payment_fixed_cents"),
}
_SWITCHES = ("on_buyer_shipping", "on_sales_tax")


class FeeProfileNotFoundError(RecordNotFoundError):
    """No fee profile has the requested number."""


@dataclass(frozen=True)
class ProfileFacts:
    """What the owner enters about a profile. ``buyer_tax_bps`` is ``None`` while unknown."""

    name: str
    platform: str
    schedule: FeeSchedule
    buyer_tax_bps: int | None = None
    source_url: str = ""
    checked_on: str | None = None
    note: str = ""


@dataclass(frozen=True)
class FeeProfile:
    """One stored profile, with how many items and how many open possible purchases use it."""

    internal_id: int
    facts: ProfileFacts
    item_count: int
    prospect_count: int
    created_at: str
    updated_at: str

    @property
    def name(self) -> str:
        return self.facts.name

    @property
    def schedule(self) -> FeeSchedule:
        return self.facts.schedule

    @property
    def label(self) -> str:
        """The marketplace's display name."""
        return channel_label(self.facts.platform)

    @property
    def summary(self) -> str:
        return describe_fees(self.schedule, self.facts.buyer_tax_bps)

    @property
    def usage(self) -> str:
        """What uses it, such as "3 items and 1 possible purchase", or an empty text."""
        counts = (
            (self.item_count, "item", "items"),
            (self.prospect_count, "possible purchase", "possible purchases"),
        )
        return " and ".join(
            f"{count} {one if count == 1 else many}" for count, one, many in counts if count
        )


def describe_fees(schedule: FeeSchedule, buyer_tax_bps: int | None = None) -> str:
    """Say in one line what is charged on what, so an estimate can be checked by hand."""
    parts = []
    base = ["price"]
    if schedule.on_buyer_shipping:
        base.append("shipping")
    if schedule.on_sales_tax:
        base.append("sales tax")
    charged_on = " + ".join(base)
    if schedule.percent_bps:
        parts.append(f"{format_percent(schedule.percent_bps)}% of {charged_on}")
    if schedule.fixed_cents:
        parts.append(f"{format_money(schedule.fixed_cents)} per order")
    if schedule.minimum_cents:
        parts.append(f"at least {format_money(schedule.minimum_cents)}")
    if schedule.promoted_bps:
        parts.append(f"{format_percent(schedule.promoted_bps)}% promotion on {charged_on}")
    if schedule.payment_percent_bps:
        parts.append(
            f"{format_percent(schedule.payment_percent_bps)}% payment processing on everything "
            "the buyer pays"
        )
    if schedule.payment_fixed_cents:
        parts.append(f"{format_money(schedule.payment_fixed_cents)} payment processing")
    if not parts:
        return "No fees"
    if schedule.depends_on_sales_tax:
        parts.append(
            "sales tax rate unknown"
            if buyer_tax_bps is None
            else f"assumes {format_percent(buyer_tax_bps)}% sales tax"
        )
    return ", ".join(parts)


def parse_profile(fields: Mapping[str, str], *, now: str | None = None) -> ProfileFacts:
    """Read a submitted form. Every fee has to be filled in, with 0 where there is none.

    ``now`` is a UTC timestamp, and nobody can have checked the fees later than that.
    """
    name = clean_text(fields.get("name", ""), "profile name", NAME_MAX)
    if not name:
        raise InventoryValidationError("profile name is required")
    values: dict[str, int | bool] = {}
    for field, (label, target) in _RATES.items():
        values[target] = _required(parse_percent(fields.get(field), label), label)
    for field, (label, target) in _AMOUNTS.items():
        values[target] = _required(parse_usd(fields.get(field), label), label)
    for field in _SWITCHES:
        values[field] = fields.get(field) == "yes"
    return ProfileFacts(
        name=name,
        platform=platform_key(fields.get("platform")),
        schedule=FeeSchedule(**values),
        buyer_tax_bps=parse_percent(fields.get("buyer_tax"), "buyer's sales tax rate"),
        source_url=parse_url(fields.get("source_url"), "source address", limit=SOURCE_MAX) or "",
        checked_on=parse_day(fields.get("checked_on"), "date checked", now=now, required=False),
        note=clean_text(fields.get("note", ""), "note", NOTE_MAX, multiline=True),
    )


def profile_fields(facts: ProfileFacts) -> dict[str, str]:
    """Prefill a form: the inverse of :func:`parse_profile`."""
    schedule = facts.schedule
    rates = {name: format_percent(getattr(schedule, key)) for name, (_, key) in _RATES.items()}
    amounts = {
        name: f"{Decimal(getattr(schedule, key)).scaleb(-2):.2f}"
        for name, (_, key) in _AMOUNTS.items()
    }
    return {
        "name": facts.name,
        "platform": facts.platform,
        **rates,
        **amounts,
        **{name: "yes" if getattr(schedule, name) else "" for name in _SWITCHES},
        "buyer_tax": "" if facts.buyer_tax_bps is None else format_percent(facts.buyer_tax_bps),
        "source_url": facts.source_url,
        "checked_on": facts.checked_on or "",
        "note": facts.note,
    }


def preset_facts(published: FeePreset) -> ProfileFacts:
    """Turn published fees into the owner's own starting values, with every caveat in the note."""
    return ProfileFacts(
        name=published.name,
        platform=published.platform,
        schedule=published.schedule,
        buyer_tax_bps=published.buyer_tax_bps,
        source_url=published.source_url,
        checked_on=published.checked_on.isoformat(),
        note="\n".join((published.summary, *published.notes)),
    )


class FeeProfiles:
    """Reads and changes the owner's fee profiles."""

    def __init__(self, store: InventoryStore) -> None:
        self._store = store

    def list(self) -> list[FeeProfile]:
        with self._store.reading() as connection:
            rows = connection.execute(f"{_SELECT} ORDER BY name COLLATE NOCASE").fetchall()
        return [_profile(row) for row in rows]

    def get(self, profile_id: int) -> FeeProfile:
        with self._store.reading() as connection:
            return profile_in(connection, profile_id)

    def create(self, facts: ProfileFacts) -> FeeProfile:
        with self._store.transaction() as connection:
            _require_free_name(connection, facts.name)
            at = self._store.now()
            values = {**_columns(facts), "created_at": at, "updated_at": at}
            cursor = connection.execute(
                f"""INSERT INTO fee_profiles ({", ".join(values)})
                VALUES ({", ".join("?" for _ in values)})""",
                tuple(values.values()),
            )
            return profile_in(connection, cursor.lastrowid)

    def from_preset(self, key: str) -> FeeProfile:
        """Return the owner's copy of published fees, and make it when there is none yet."""
        try:
            facts = preset_facts(preset(key))
        except KeyError as exc:
            raise InventoryValidationError("choose published fees from the list") from exc
        name = facts.name.casefold()
        return next((own for own in self.list() if own.name.casefold() == name), None) or (
            self.create(facts)
        )

    def update(self, profile_id: int, facts: ProfileFacts) -> FeeProfile:
        """Change a profile. Estimates of every item that uses it follow at once."""
        with self._store.transaction() as connection:
            profile = profile_in(connection, profile_id)
            _require_free_name(connection, facts.name, except_for=profile.internal_id)
            values = {**_columns(facts), "updated_at": self._store.now()}
            connection.execute(
                f"""UPDATE fee_profiles SET {", ".join(f"{name} = ?" for name in values)}
                WHERE internal_id = ?""",
                (*values.values(), profile.internal_id),
            )
            return profile_in(connection, profile.internal_id)

    def delete(self, profile_id: int) -> None:
        """Remove a profile. Items that used it have no fees chosen afterwards."""
        with self._store.transaction() as connection:
            profile = profile_in(connection, profile_id)
            connection.execute(
                "DELETE FROM fee_profiles WHERE internal_id = ?", (profile.internal_id,)
            )

    def unused_presets(self) -> list[FeePreset]:
        """Published fees that have not been copied yet, going by their name."""
        taken = {profile.name.casefold() for profile in self.list()}
        return [each for each in FEE_PRESETS if each.name.casefold() not in taken]


_SELECT = """SELECT fee_profiles.*, (
        SELECT COUNT(*) FROM item_pricing
        WHERE item_pricing.fee_profile_internal_id = fee_profiles.internal_id) AS item_count, (
        SELECT COUNT(*) FROM prospect_plans
        JOIN prospects ON prospects.internal_id = prospect_plans.prospect_internal_id
        WHERE prospect_plans.fee_profile_internal_id = fee_profiles.internal_id
        AND prospects.status = 'watching') AS prospect_count
    FROM fee_profiles"""


def profile_in(connection: sqlite3.Connection, profile_id: int | None) -> FeeProfile:
    """Return one profile as the caller's transaction sees it, or raise."""
    row = connection.execute(f"{_SELECT} WHERE internal_id = ?", (profile_id,)).fetchone()
    if row is None:
        raise FeeProfileNotFoundError("the fee profile was not found")
    return _profile(row)


def _profile(row: sqlite3.Row) -> FeeProfile:
    names = [target for _, target in (*_RATES.values(), *_AMOUNTS.values())]
    schedule = FeeSchedule(
        **{name: row[name] for name in names}, **{name: bool(row[name]) for name in _SWITCHES}
    )
    return FeeProfile(
        internal_id=row["internal_id"],
        facts=ProfileFacts(
            name=row["name"],
            platform=row["platform"],
            schedule=schedule,
            buyer_tax_bps=row["buyer_tax_bps"],
            source_url=row["source_url"],
            checked_on=row["checked_on"],
            note=row["note"],
        ),
        item_count=row["item_count"],
        prospect_count=row["prospect_count"],
        created_at=row["created_at"],
        updated_at=row["updated_at"],
    )


def _columns(facts: ProfileFacts) -> dict[str, str | int | None]:
    names = [target for _, target in (*_RATES.values(), *_AMOUNTS.values())]
    return {
        "name": facts.name,
        "platform": facts.platform,
        **{name: getattr(facts.schedule, name) for name in names},
        **{name: int(getattr(facts.schedule, name)) for name in _SWITCHES},
        "buyer_tax_bps": facts.buyer_tax_bps,
        "source_url": facts.source_url,
        "checked_on": facts.checked_on,
        "note": facts.note,
    }


def _required(value: int | None, label: str) -> int:
    if value is None:
        raise InventoryValidationError(f"{label} is required; enter 0 if there is none")
    return value


def _require_free_name(
    connection: sqlite3.Connection, name: str, *, except_for: int | None = None
) -> None:
    for row in connection.execute("SELECT internal_id, name FROM fee_profiles"):
        if row["internal_id"] != except_for and row["name"].casefold() == name.casefold():
            raise InventoryValidationError(f"there is already a fee profile named {row['name']}")

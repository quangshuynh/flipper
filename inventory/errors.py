"""Errors shared by the inventory store and the modules that extend it."""

from __future__ import annotations


class InventoryValidationError(ValueError):
    """An inventory value is invalid."""


class InventoryNotFoundError(LookupError):
    """No inventory record has the requested human-facing ID."""


class RecordNotFoundError(LookupError):
    """No expense, listing, offer, or other numbered record has the requested ID."""

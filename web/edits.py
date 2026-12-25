"""Forms that change something that is already stored.

A page can stay open for days, on the phone or in another tab, while the same record is changed
somewhere else. Its form still holds the values of that day, and saving it would put them back
without a word. So every such form says what it was opened with, and a newer value is never
replaced before the owner has seen it.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping
from dataclasses import dataclass
from functools import cached_property

from inventory.errors import InventoryValidationError

OPENED_WITH = "opened_with"  # the hidden field


class OutdatedFormError(InventoryValidationError):
    """The record was changed after the page with its form was opened."""

    def __init__(self) -> None:
        super().__init__(
            "this was changed after you opened the page, so nothing was saved yet. What is new is "
            "marked below. Check it, then save again"
        )


def _mark(text: str) -> str:
    """Stand for the text of one field. A browser sends other line ends than the stored ones."""
    plain = text.replace("\r\n", "\n").strip()
    return hashlib.sha256(plain.encode()).hexdigest()[:12]


_BLANK = _mark("")


@dataclass(frozen=True)
class EditForm:
    """One such form, as it is opened or as it came back.

    Fields that are missing are blank, which is how an unticked box looks in both places.
    """

    scope: str  # what the ids of its fields start with
    stored: Mapping[str, str]  # what the fields would show if the page was opened now
    sent: Mapping[str, str] | None = None

    def check(self) -> None:
        """Refuse to replace values that the owner has not seen."""
        if self.newer:
            raise OutdatedFormError

    @cached_property
    def newer(self) -> frozenset[str]:
        """The fields that were stored since, with something else than what was sent.

        Going back to a page and saving it once more is no such case: what is stored came from the
        same form, so nothing would be lost.
        """
        if self.sent is None or OPENED_WITH not in self.sent:
            return frozenset()
        return frozenset(
            name
            for name in {*self.stored, *self._opened}
            if _mark(self.stored.get(name, "")) not in (self._before(name), self._sent(name))
        )

    @cached_property
    def values(self) -> dict[str, str]:
        """What the fields show: what was typed, and what is new wherever nothing was typed."""
        if self.sent is None:
            return dict(self.stored)
        untouched = {name for name in self.newer if not self.is_typed(name)}
        return dict(self.sent) | {name: self.stored.get(name, "") for name in untouched}

    @property
    def opened_with(self) -> str:
        """What the hidden field holds: a mark for each value that the owner can see."""
        if self.sent is not None and not self.newer and OPENED_WITH in self.sent:
            return self.sent[OPENED_WITH]
        marks = {name: _mark(value) for name, value in sorted(self.stored.items())}
        return json.dumps({name: mark for name, mark in marks.items() if mark != _BLANK})

    def is_typed(self, name: str) -> bool:
        """Whether the owner changed this field before sending the form."""
        return self._sent(name) != self._before(name)

    @cached_property
    def _opened(self) -> Mapping[str, str]:
        try:
            marks = json.loads((self.sent or {})[OPENED_WITH])
        except (ValueError, RecursionError):
            return {}
        return marks if isinstance(marks, dict) else {}

    def _before(self, name: str) -> str:
        return self._opened.get(name, _BLANK)

    def _sent(self, name: str) -> str:
        return _mark((self.sent or {}).get(name, ""))

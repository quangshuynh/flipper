"""The frame around every page about one item: finding it, its tabs, and messages for a form."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Annotated, Any

from fastapi import HTTPException, Path, Request

from inventory.errors import InventoryValidationError, RecordNotFoundError
from inventory.store import InventoryNotFoundError, InventoryRecord, InventoryStore
from web.buying_advice import listed
from web.context import render, sentence

IN_STOCK = ("acquired", "listed")
# The number of a record in an address. SQLite cannot even look for a larger one.
RecordKey = Annotated[int, Path(le=2**63 - 1)]

# What a service raises when the owner has to correct something. The text of each says what.
CORRECTABLE = (InventoryValidationError, RecordNotFoundError)


@dataclass(frozen=True)
class Tab:
    key: str
    label: str
    path: str  # below /inventory/Q0001


TABS = (
    Tab("overview", "Overview", ""),
    Tab("details", "Details", "/details"),
    Tab("costs", "Costs", "/costs"),
    Tab("research", "Research", "/research"),
    Tab("pricing", "Pricing", "/pricing"),
    Tab("listing", "Listing text", "/listing"),
    Tab("selling", "Selling", "/selling"),
    Tab("history", "History", "/history"),
)


def find_item(store: InventoryStore, inventory_id: str) -> InventoryRecord:
    """Return the item of a page address, or answer that there is no such page."""
    try:
        return store.get(inventory_id)
    except InventoryNotFoundError as exc:
        raise HTTPException(status_code=404, detail="Inventory item not found") from exc


def item_page(request: Request, record: InventoryRecord, tab: str, template: str, **context):
    """Render one tab of an item. Messages come from the address unless the caller has one."""
    query = request.query_params
    return render(
        request,
        f"item/{template}.html",
        section="inventory",
        title=f"{record.inventory_id} {record.title}",
        record=record,
        tab=tab,
        tabs=TABS,
        in_stock=record.status in IN_STOCK,
        **{
            "message": query.get("message", ""),
            "error_message": query.get("error_message", ""),
            **context,
        },
    )


def refusals(problems: Mapping[str, str] | None, **on_page: bool) -> dict[str, Any]:
    """Say why a form was refused beside it, or at the top of a page that lost the form.

    A page that was opened before something else happened can still send a form that is gone by
    now, such as a second sale of the same item.
    """
    problems = problems or {}
    lost = [text for form, text in problems.items() if not on_page[form]]
    at_the_top = {"error_message": " ".join([*lost, "Nothing was saved."])} if lost else {}
    return {"problems": problems, **at_the_top}


def asking(names: Sequence[str], number: str, *, again: bool) -> str:
    """Say which unknown costs of an item or a sale Flipper asks for from now on, or does not."""
    if names:
        costs = listed(names)
        return (
            f"Flipper asks for the {costs} again."
            if again
            else f"Flipper does not ask for the {costs} any more."
        )
    already = "asks for every unknown cost" if again else "was not asking for any cost"
    return f"Nothing changed. Flipper {already} of {number}."


def explain(error: Exception) -> str:
    """Turn the text of an error into a sentence for the page."""
    text = str(error).strip()
    if not text:
        return "That did not work. Nothing was changed."
    return sentence(text[0].upper() + text[1:])

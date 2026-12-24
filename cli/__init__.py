"""The commands for everything the owner can record about an item.

``main.py`` builds the parser and owns the older commands. It calls :func:`add_commands` once and
then runs whatever ``handler`` the chosen command has set.
"""

from __future__ import annotations

from cli import (
    costs,
    exports,
    history,
    items,
    listing_text,
    purchases,
    reports,
    research,
    sales,
    selling,
)
from cli.common import Parser, add_group, check_numbers, print_error
from cli.items import print_known
from cli.purchases import add_listing_link_options, add_new_item_command

__all__ = [
    "Parser",
    "add_commands",
    "add_listing_link_options",
    "add_new_item_command",
    "check_numbers",
    "print_error",
    "print_known",
]


def add_commands(commands, inventory) -> None:
    """Add the groups that belong to this package, and more commands to the ``inventory`` group."""
    items.add_commands(inventory)
    history.add_commands(inventory)
    costs.add_cost_commands(inventory)
    research.add_value_command(inventory)
    selling.add_price_command(inventory)
    listing_text.add_listing_text_command(inventory)

    prospects = add_group(commands, "prospects", "keep possible purchases until you decide")
    research.add_prospect_commands(prospects)
    purchases.add_buy_command(prospects)
    research.add_comparable_commands(
        add_group(commands, "comparables", "keep prices of similar items")
    )
    selling.add_listing_commands(add_group(commands, "listings", "keep where items are listed"))
    selling.add_offer_commands(add_group(commands, "offers", "keep what buyers offered"))
    sales.add_sale_commands(
        add_group(commands, "sales", "record sales, what they cost you, and returns")
    )
    selling.add_fee_commands(add_group(commands, "fees", "keep the selling fees you expect to pay"))
    reports.add_report_commands(add_group(commands, "reports", "see how the business is doing"))
    exports.add_export_commands(
        add_group(commands, "export", "take your records to other programs", attachments=True)
    )

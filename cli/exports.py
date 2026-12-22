"""Commands for one file with everything that is recorded, for a spreadsheet or another program."""

from __future__ import annotations

import argparse
from pathlib import Path

from backup.portable import PortableExport, export_portable, verify_export
from cli.common import add_command, counted, moment, print_wrapped
from inventory.store import InventoryStore


def add_export_commands(exports) -> None:
    create = add_command(
        exports,
        "create",
        _create,
        "write everything that is recorded into one new ZIP file",
        more="It holds every record as CSV and JSON. Attached files and serial numbers are left "
        "out unless you ask for them. An export is not a backup: Flipper cannot load it again.",
    )
    create.add_argument(
        "--output", type=Path, default=Path(), help="folder to write it to (default: this one)"
    )
    create.add_argument(
        "--attachments", action="store_true", help="add the files that you attached to items"
    )
    create.add_argument("--serials", action="store_true", help="add the serial numbers")
    verify = add_command(
        exports, "verify", _verify, "check that an export is complete and unchanged"
    )
    verify.add_argument("file", type=Path)


def _create(store: InventoryStore, args: argparse.Namespace) -> None:
    export = export_portable(
        store.path,
        args.output,
        attachment_root=args.attachment_root,
        include_attachments=args.attachments,
        include_serials=args.serials,
    )
    print(f"Wrote {export.path.resolve()}")
    _print_contents(export)
    print_wrapped(
        "Keep the file private. It is not a backup, because Flipper cannot load it again. For "
        "that, use backup create."
    )


def _verify(store: InventoryStore, args: argparse.Namespace) -> None:
    export = verify_export(args.file)
    print(f"Complete and unchanged: {export.path}")
    print(f"  Written: {moment(export.created_at)}")
    _print_contents(export)


def _print_contents(export: PortableExport) -> None:
    rows = export.row_counts
    kinds = {"inventory_items": "item", "sales": "sale", "prospects": "possible purchase"}
    named = ", ".join(counted(rows.get(table, 0), noun) for table, noun in kinds.items())
    print(f"  {named}, and everything recorded about them")
    files, serials = rows.get("inventory_attachments", 0), rows.get("item_serials", 0)
    if files:
        attached = counted(files, "attached file")
        included = export.attachment_count
        print(f"  {attached}" if included else f"  Without {attached} (add --attachments)")
    if serials:
        numbers = counted(serials, "serial number")
        print(f"  {numbers}" if export.serials_included else f"  Without {numbers} (add --serials)")

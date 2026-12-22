"""The ``demo`` commands: create a demonstration and open it in the browser."""

from __future__ import annotations

import argparse
import sys
from datetime import date, datetime, timezone
from pathlib import Path

from demo.server import DEFAULT_PORT, HOST, serve_demo
from demo.service import DEFAULT_FOLDER, DemoError, create_demo, open_demo
from inventory.store import InventoryStore
from research.prospects import Prospects
from web.lan import LanStartupError, parse_port


def add_commands(commands: argparse._SubParsersAction) -> None:
    """Add the ``demo`` group to the command line."""
    demo = commands.add_parser("demo", help="try Flipper with invented records")
    actions = demo.add_subparsers(dest="demo_command", required=True)
    create = actions.add_parser(
        "create",
        help="build a database with invented records in a folder of its own",
        description=(
            "Build a complete demo database. It never touches your own records: a folder that "
            "holds anything else is refused."
        ),
    )
    _add_folder(create)
    create.add_argument(
        "--today",
        type=_day,
        metavar="YYYY-MM-DD",
        help="the day on which the demo ends (default: today)",
    )
    create.add_argument(
        "--replace", action="store_true", help="delete the demo in this folder and build it again"
    )
    create.set_defaults(handler=run_create)
    serve = actions.add_parser(
        "serve",
        help="open the demo in the web app, on this computer only",
        description=(
            "Run the web app on the demo, which is created first if there is none. Your .env "
            "settings are ignored, so eBay, Discord, AI and sign-in are switched off."
        ),
    )
    _add_folder(serve)
    serve.add_argument(
        "--port",
        type=_port,
        default=DEFAULT_PORT,
        help=f"port on {HOST} (default {DEFAULT_PORT})",
    )
    serve.set_defaults(handler=run_serve)


def _add_folder(command: argparse.ArgumentParser) -> None:
    command.add_argument(
        "--folder",
        type=Path,
        default=DEFAULT_FOLDER,
        help="where the demo is kept (default: data/demo)",
    )


def _day(value: str) -> date:
    try:
        day = datetime.strptime(value, "%Y-%m-%d").date()
    except ValueError as exc:
        raise argparse.ArgumentTypeError("use a real date written as YYYY-MM-DD") from exc
    if not 2000 <= day.year < 2100:
        raise argparse.ArgumentTypeError("choose a day between 2000 and 2099")
    return day


def _port(value: str) -> int:
    try:
        return parse_port(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(str(exc)) from exc


def _today() -> date:
    """The calendar day in UTC, by which every date in Flipper is checked."""
    return datetime.now(timezone.utc).date()


def run_create(args: argparse.Namespace) -> int:
    try:
        demo = create_demo(args.folder, today=args.today or _today(), replace=args.replace)
    except (DemoError, OSError) as exc:
        return _failed(exc)
    store = InventoryStore(demo.database)
    print(f"Created a demo database: {demo.database}")
    print(
        f"It holds {len(store.list())} items, {len(Prospects(store).list())} possible purchases "
        f"and {len(store.list_sales())} sales. Everything in it is invented."
    )
    if demo.leftover is not None:
        print(f"The previous demo could not be deleted completely: {demo.leftover}")
    elsewhere = "" if demo.folder == DEFAULT_FOLDER.resolve() else f' --folder "{demo.folder}"'
    print(f"Open it with: python main.py demo serve{elsewhere}")
    return 0


def run_serve(args: argparse.Namespace) -> int:
    try:
        serve_demo(open_demo(args.folder, today=_today()), args.port)
    except (DemoError, LanStartupError, OSError) as exc:
        return _failed(exc)
    return 0


def _failed(exc: Exception) -> int:
    print(f"Error: {exc}", file=sys.stderr)
    return 1

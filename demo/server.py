"""Run the web app on the demonstration, with nothing of the owner's own settings left in it.

The web app reads its settings from the environment, and it fills in what is missing there from the
``.env`` file. A name that is present but blank counts as present, so blanking every setting, in
this process only, keeps out eBay, Discord, AI, the password, and the real database at once.
"""

from __future__ import annotations

import os
from collections.abc import Callable, Mapping

from dotenv import dotenv_values

from demo.service import REPOSITORY_ROOT, Demo
from storage_config import ATTACHMENT_ROOT_ENV, INVENTORY_DB_ENV
from web.lan import SHUTDOWN_GRACE_SECONDS, check_port_available

HOST = "127.0.0.1"
DEFAULT_PORT = 8001  # beside the real app, which uses 8000
_OWN_SETTINGS = ("DISCORD_", "EBAY_", "FLIPPER_", "GROQ_")


def serve_demo(
    demo: Demo,
    port: int = DEFAULT_PORT,
    *,
    runner: Callable[..., object] | None = None,
    output: Callable[[str], object] = print,
) -> None:
    """Print the address and serve the demonstration on this computer only, until interrupted."""
    check_port_available(HOST, port)
    os.environ.update(demo_environment(demo, os.environ))

    from web.app import app  # imported after the settings are in place

    if runner is None:
        import uvicorn

        runner = uvicorn.run
    output(f"The demo is at http://{HOST}:{port}")
    output("Everything in it is invented. eBay, Discord, AI and sign-in are switched off.")
    output("Press Ctrl+C to stop.")
    runner(
        app,
        host=HOST,
        port=port,
        proxy_headers=False,
        server_header=False,
        timeout_graceful_shutdown=SHUTDOWN_GRACE_SECONDS,
    )


def demo_environment(demo: Demo, environ: Mapping[str, str]) -> dict[str, str]:
    """Return what has to change in ``environ``: every own setting blank, except the storage."""
    names = {name for name in environ if name.upper().startswith(_OWN_SETTINGS)}
    names.update(dotenv_values(REPOSITORY_ROOT / ".env"))
    return dict.fromkeys(names, "") | {
        INVENTORY_DB_ENV: str(demo.database),
        ATTACHMENT_ROOT_ENV: str(demo.attachments),
    }

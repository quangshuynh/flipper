"""Browser-like test clients for Flipper's web security boundary."""

import base64
import hashlib

from fastapi.testclient import TestClient

LOCAL_ORIGIN = "http://localhost"


def session_secret(name: str = "the tests") -> str:
    """Return a made-up session secret that hosted mode accepts, the same one every time.

    It is worked out instead of spelled out, so that no scanner reports it as a real secret.
    """
    digest = hashlib.sha256(f"made up for {name}".encode()).digest()
    return base64.urlsafe_b64encode(digest).decode().rstrip("=")


def local_client(app, **kwargs) -> TestClient:
    """A loopback client sending its own Origin, like a local browser using Flipper's forms."""
    headers = {"Origin": LOCAL_ORIGIN, **kwargs.pop("headers", {})}
    return TestClient(
        app, base_url=LOCAL_ORIGIN, client=("127.0.0.1", 50000), headers=headers, **kwargs
    )

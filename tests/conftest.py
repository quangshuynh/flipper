import dotenv
import pytest

# The app reads a developer's real .env while it is imported, so this comes before any such import:
# tests run with the same settings on every computer.
dotenv.load_dotenv = lambda *args, **kwargs: False

from anyio.from_thread import start_blocking_portal  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

import web.security as web_security  # noqa: E402


@pytest.fixture(scope="session", autouse=True)
def one_event_loop():
    """Every request of a test uses the same event loop, as in a running server.

    A test client starts one for each request otherwise. On Windows every event loop opens a
    connection to itself. Several test runs at once used up all free ports that way, and then a
    test waited forever.
    """
    with start_blocking_portal() as portal, pytest.MonkeyPatch.context() as patch:
        patch.setattr(TestClient, "portal", portal)
        yield


@pytest.fixture(autouse=True)
def isolated_web_security_environment(monkeypatch):
    """Tests run in local mode without a password unless they configure security explicitly."""
    for name in web_security.SECURITY_ENV_NAMES:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(web_security, "login_throttle", web_security.LoginThrottle())

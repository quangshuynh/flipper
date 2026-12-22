import dotenv
import pytest

# The app reads a developer's real .env while it is imported, so this comes before any such import:
# tests run with the same settings on every computer.
dotenv.load_dotenv = lambda *args, **kwargs: False

import web.security as web_security  # noqa: E402


@pytest.fixture(autouse=True)
def isolated_web_security_environment(monkeypatch):
    """Tests run in local mode without a password unless they configure security explicitly."""
    for name in web_security.SECURITY_ENV_NAMES:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(web_security, "login_throttle", web_security.LoginThrottle())

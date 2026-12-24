from urllib.parse import parse_qs, urlsplit

import pytest
import requests
from keyring.errors import KeyringError

from ebay.seller_oauth import (
    FINANCES_SCOPE,
    FULFILLMENT_READONLY_SCOPE,
    TRADING_SCOPE,
    SELLER_SCOPES,
    SellerNotConfiguredError,
    SellerNotConnectedError,
    SellerOAuthClient,
    SellerOAuthConfig,
    SellerOAuthError,
    SellerReconnectError,
    SellerUnreachableError,
)


class Response:
    def __init__(self, status=200, body=None):
        self.status_code = status
        self._body = body or {}

    def json(self):
        return self._body


class Session:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []

    def post(self, url, **kwargs):
        self.calls.append((url, kwargs))
        return self.responses.pop(0)


class Store:
    def __init__(self):
        self.values = {}

    def get_password(self, service, username):
        return self.values.get((service, username))

    def set_password(self, service, username, password):
        self.values[(service, username)] = password

    def delete_password(self, service, username):
        del self.values[(service, username)]


def client(responses=(), clock=lambda: 100):
    config = SellerOAuthConfig("production", "client", "secret", "the-runame")
    return SellerOAuthClient(
        config, session=Session(responses), credential_store=Store(), clock=clock
    )


def test_authorization_url_has_exact_scope_and_state():
    oauth = client()
    parsed = urlsplit(oauth.authorization_url("state-value"))
    query = parse_qs(parsed.query)
    assert parsed.netloc == "auth.ebay.com"
    assert query == {
        "client_id": ["client"],
        "redirect_uri": ["the-runame"],
        "response_type": ["code"],
        "scope": [" ".join(SELLER_SCOPES)],
        "state": ["state-value"],
    }


def test_redirect_state_is_verified():
    assert client().parse_redirect("https://example.test/?code=abc&state=good", "good") == "abc"
    with pytest.raises(SellerOAuthError, match="state"):
        client().parse_redirect("https://example.test/?code=secret-code&state=bad", "good")


def test_code_exchange_stores_only_refresh_and_reuses_access_token():
    oauth = client(
        [Response(body={"access_token": "access", "refresh_token": "refresh", "expires_in": 3600})]
    )
    oauth.exchange_code("one-time-code")
    assert list(oauth._store.values.values()) == ["refresh"]
    assert oauth.access_token() == "access"
    assert len(oauth._session.calls) == 1


def test_refreshes_near_expiry_and_uses_required_scope():
    now = [100.0]
    oauth = client(
        [
            Response(body={"access_token": "first", "expires_in": 120}),
            Response(body={"access_token": "second", "expires_in": 120}),
        ],
        clock=lambda: now[0],
    )
    oauth._store.set_password(oauth._service, "client", "refresh-secret")
    assert oauth.access_token() == "first"
    assert oauth.access_token() == "first"
    now[0] = 161
    assert oauth.access_token() == "second"
    assert oauth._session.calls[-1][1]["data"]["scope"] == " ".join(SELLER_SCOPES)
    assert set(SELLER_SCOPES) == {FULFILLMENT_READONLY_SCOPE, FINANCES_SCOPE, TRADING_SCOPE}


def test_disconnected_and_revoked_refresh_are_safe():
    oauth = client()
    with pytest.raises(SellerNotConnectedError):
        oauth.access_token()
    oauth = client(
        [Response(400, {"error": "invalid_grant", "error_description": "refresh-secret"})]
    )
    oauth._store.set_password(oauth._service, "client", "refresh-secret")
    with pytest.raises(SellerOAuthError) as error:
        oauth.access_token()
    assert "refresh-secret" not in str(error.value)


def test_old_refresh_token_scope_failure_requests_reconnect():
    oauth = client([Response(400, {"error": "invalid_scope"})])
    oauth._store.set_password(oauth._service, "client", "old-refresh-secret")
    with pytest.raises(SellerOAuthError, match="reconnect"):
        oauth.access_token()


@pytest.mark.parametrize("reason", ["invalid_grant", "invalid_scope"])
def test_a_refused_authorization_is_told_from_one_that_was_never_given(reason):
    oauth = client([Response(400, {"error": reason})])
    oauth._store.set_password(oauth._service, "client", "old-refresh-secret")
    with pytest.raises(SellerReconnectError):
        oauth.access_token()


@pytest.mark.parametrize("answer", [requests.ConnectionError("offline"), 500, 503, "no JSON", []])
def test_an_ebay_that_gives_no_answer_is_told_from_a_refusal(answer):
    class Unanswering:
        def post(self, url, **kwargs):
            if isinstance(answer, Exception):
                raise answer
            return Response(answer) if isinstance(answer, int) else Malformed()

    class Malformed(Response):
        def json(self):
            if answer == "no JSON":
                raise ValueError(answer)
            return answer

    oauth = client()
    oauth._session = Unanswering()
    oauth._store.set_password(oauth._service, "client", "refresh-secret")
    with pytest.raises(SellerUnreachableError):
        oauth.access_token()


def test_keys_that_ebay_does_not_know_are_named_as_the_reason():
    oauth = client([Response(401, {"error": "invalid_client"})])
    oauth._store.set_password(oauth._service, "client", "refresh-secret")
    with pytest.raises(SellerOAuthError, match="check the keys of your eBay application") as error:
        oauth.access_token()
    assert not isinstance(error.value, (SellerReconnectError, SellerUnreachableError))


def test_missing_keys_are_told_from_a_wrong_setting(monkeypatch):
    for name in ("ENV", "CLIENT_ID", "CLIENT_SECRET", "RUNAME"):
        monkeypatch.setenv(f"EBAY_SELLER_{name}", "")
    with pytest.raises(SellerNotConfiguredError, match="EBAY_SELLER_RUNAME"):
        SellerOAuthConfig.from_environment()

    monkeypatch.setenv("EBAY_SELLER_ENV", "live")
    with pytest.raises(SellerOAuthError) as error:
        SellerOAuthConfig.from_environment()
    assert not isinstance(error.value, SellerNotConfiguredError)


def test_failed_exchange_does_not_leak_code_or_secret():
    oauth = client([Response(400, {"error": "bad", "error_description": "secret"})])
    with pytest.raises(SellerOAuthError) as error:
        oauth.exchange_code("authorization-secret")
    message = str(error.value)
    assert "authorization-secret" not in message
    assert "secret" not in message


@pytest.mark.parametrize("environment", ["production", "sandbox"])
def test_connection_status_uses_selected_environment_and_credential_namespace(
    monkeypatch, environment
):
    monkeypatch.setenv("EBAY_SELLER_ENV", environment)
    monkeypatch.setenv("EBAY_SELLER_CLIENT_ID", "client")
    monkeypatch.setenv("EBAY_SELLER_CLIENT_SECRET", "secret")
    monkeypatch.setenv("EBAY_SELLER_RUNAME", "runame")
    store = Store()
    store.set_password(f"flipper.ebay.seller.{environment}", "client", "refresh")

    status = SellerOAuthConfig.connection_status_from_environment(store)

    assert status.environment == environment
    assert status.configured is True
    assert status.connected is True


def test_connection_status_distinguishes_missing_token_and_configuration(monkeypatch):
    monkeypatch.setenv("EBAY_SELLER_ENV", "production")
    monkeypatch.setenv("EBAY_SELLER_CLIENT_ID", "client")
    monkeypatch.setenv("EBAY_SELLER_CLIENT_SECRET", "secret")
    monkeypatch.setenv("EBAY_SELLER_RUNAME", "runame")
    assert SellerOAuthConfig.connection_status_from_environment(Store()).connected is False

    monkeypatch.delenv("EBAY_SELLER_RUNAME", raising=False)
    status = SellerOAuthConfig.connection_status_from_environment(Store())
    assert status.configured is False
    assert status.connected is False


def test_connection_status_handles_credential_store_failure(monkeypatch):
    class FailingStore(Store):
        def get_password(self, service, username):
            raise KeyringError("synthetic credential failure")

    monkeypatch.setenv("EBAY_SELLER_ENV", "production")
    monkeypatch.setenv("EBAY_SELLER_CLIENT_ID", "client")
    monkeypatch.setenv("EBAY_SELLER_CLIENT_SECRET", "secret")
    monkeypatch.setenv("EBAY_SELLER_RUNAME", "runame")

    status = SellerOAuthConfig.connection_status_from_environment(FailingStore())

    assert status.configured is True
    assert status.connected is None


@pytest.mark.parametrize("blank", ["", "  "])
def test_a_blank_environment_counts_as_not_set(monkeypatch, blank):
    monkeypatch.setenv("EBAY_SELLER_ENV", blank)
    assert SellerOAuthConfig.selected_environment() == "production"

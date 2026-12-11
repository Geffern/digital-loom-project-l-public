import hashlib

import pytest

from mass_assistant.auth import (
    authenticate,
    complete_login,
    create_login_request,
    create_user,
    get_session_resident,
    hash_password,
    logout_session,
    logout_thread,
    resolve_resident,
    set_password,
    verify_password,
)
from mass_assistant.sql.database import connect
from mass_assistant.sql.service import RMVService

EMAIL = "jordan.rivera@example.test"
PASSWORD = "Correct horse battery staple 42!"


def test_password_hash_is_salted_and_preserves_password_exactly():
    first = hash_password(PASSWORD)
    second = hash_password(PASSWORD)
    assert first != second
    assert PASSWORD not in first
    assert verify_password(PASSWORD, first)
    assert not verify_password(PASSWORD.lower(), first)
    assert not verify_password(" " + PASSWORD, first)
    assert not verify_password(PASSWORD + " ", first)


@pytest.mark.parametrize("encoded", ["", "plain-password", "scrypt$bad", None, 123])
def test_malformed_hash_denies_authentication(encoded):
    assert verify_password(PASSWORD, encoded) is False


def test_database_password_login_and_email_normalization(database_url):
    create_user("  Jordan.Rivera@example.test ", PASSWORD, "R001", database_url)
    token = authenticate(" JORDAN.RIVERA@EXAMPLE.TEST ", PASSWORD, database_url)
    assert token
    assert get_session_resident(token, database_url) == "R001"
    with connect(database_url) as connection:
        account = connection.execute("SELECT * FROM app_users").fetchone()
        session = connection.execute("SELECT * FROM auth_sessions").fetchone()
    assert account["email"] == EMAIL
    assert account["password_hash"] != PASSWORD
    assert verify_password(PASSWORD, account["password_hash"])
    assert session["token_hash"] == hashlib.sha256(token.encode()).hexdigest()
    assert token != session["token_hash"]
    assert token not in str(session)


@pytest.mark.parametrize(
    ("email", "password"),
    [
        (EMAIL, "wrong password"),
        ("unknown@example.test", PASSWORD),
        ("' OR 1=1 --", PASSWORD),
        (EMAIL, "' OR 1=1 --"),
        ("", PASSWORD),
        (EMAIL, ""),
    ],
)
def test_bad_credentials_do_not_create_a_session(database_url, email, password):
    create_user(EMAIL, PASSWORD, "R001", database_url)
    assert authenticate(email, password, database_url) is None
    with connect(database_url) as connection:
        assert connection.execute("SELECT count(*) AS n FROM auth_sessions").fetchone()["n"] == 0
        assert connection.execute("SELECT count(*) AS n FROM residents").fetchone()["n"] == 30


def test_bad_stored_hash_denies_login(database_url):
    create_user(EMAIL, PASSWORD, "R001", database_url)
    with connect(database_url) as connection:
        connection.execute("UPDATE app_users SET password_hash = 'corrupt'")
    assert authenticate(EMAIL, PASSWORD, database_url) is None


def test_logout_and_expiry_are_rechecked_for_existing_service(database_url, signed_in):
    service = RMVService(database_url, session_token=signed_in)
    assert service.get_status()["ok"]
    logout_session(signed_in, database_url)
    assert get_session_resident(signed_in, database_url) is None
    assert service.get_status()["error"]["code"] == "UNAUTHENTICATED"

    another_token = authenticate(EMAIL, PASSWORD, database_url)
    assert another_token
    with connect(database_url) as connection:
        connection.execute("UPDATE auth_sessions SET expires_at = CURRENT_TIMESTAMP - INTERVAL '1 second'")
    assert get_session_resident(another_token, database_url) is None
    assert RMVService(database_url, session_token=another_token).get_status()["error"]["code"] == "UNAUTHENTICATED"


def test_disabling_account_revokes_access_immediately(database_url, signed_in):
    with connect(database_url) as connection:
        connection.execute("UPDATE app_users SET active = FALSE WHERE email = %s", (EMAIL,))
    assert authenticate(EMAIL, PASSWORD, database_url) is None
    assert get_session_resident(signed_in, database_url) is None
    assert RMVService(database_url, session_token=signed_in).get_status()["error"]["code"] == "UNAUTHENTICATED"


def test_portal_login_binds_only_originating_thread(database_url):
    create_user(EMAIL, PASSWORD, "R001", database_url)
    request = create_login_request("thread-one", database_url)
    assert complete_login(request, EMAIL, "wrong password", database_url) is None
    assert RMVService(database_url, thread_id="thread-one").get_status()["error"]["code"] == "UNAUTHENTICATED"
    token = complete_login(request, EMAIL, PASSWORD, database_url)
    assert token
    assert RMVService(database_url, thread_id="thread-one").get_status()["data"]["resident_id"] == "R001"
    assert RMVService(database_url, thread_id="thread-two").get_status()["error"]["code"] == "UNAUTHENTICATED"
    assert complete_login(request, EMAIL, PASSWORD, database_url) is None
    assert complete_login("invented-request", EMAIL, PASSWORD, database_url) is None
    logout_thread("thread-one", database_url)
    assert get_session_resident(token, database_url) is None
    assert RMVService(database_url, thread_id="thread-one").get_status()["error"]["code"] == "UNAUTHENTICATED"


def test_expired_login_request_cannot_establish_session(database_url):
    create_user(EMAIL, PASSWORD, "R001", database_url)
    request = create_login_request("expired-thread", database_url)
    with connect(database_url) as connection:
        connection.execute("UPDATE login_requests SET expires_at = CURRENT_TIMESTAMP - INTERVAL '1 second'")
    assert complete_login(request, EMAIL, PASSWORD, database_url) is None


def test_reopening_signin_invalidates_old_links_and_old_thread_session(database_url):
    create_user(EMAIL, PASSWORD, "R001", database_url)
    old_request = create_login_request("reopen-thread", database_url)
    current_request = create_login_request("reopen-thread", database_url)
    assert complete_login(old_request, EMAIL, PASSWORD, database_url) is None
    token = complete_login(current_request, EMAIL, PASSWORD, database_url)
    assert get_session_resident(token, database_url) == "R001"
    pending = create_login_request("reopen-thread", database_url)
    assert get_session_resident(token, database_url) is None
    logout_thread("reopen-thread", database_url)
    assert complete_login(pending, EMAIL, PASSWORD, database_url) is None


def test_database_password_reset_replaces_password_and_revokes_sessions(database_url, signed_in):
    updated_password = "Updated secure passphrase 2026!"
    assert set_password(EMAIL, updated_password, database_url)
    assert authenticate(EMAIL, PASSWORD, database_url) is None
    assert get_session_resident(signed_in, database_url) is None
    assert get_session_resident(authenticate(EMAIL, updated_password, database_url), database_url) == "R001"
    assert set_password("unknown@example.test", updated_password, database_url) is False


def test_resident_environment_variable_does_not_authenticate(database_url, monkeypatch):
    monkeypatch.setenv("RMV_DEMO_RESIDENT_ID", "R001")
    assert RMVService(database_url).get_status()["error"]["code"] == "UNAUTHENTICATED"
    assert RMVService(database_url, session_token="R001").get_status()["error"]["code"] == "UNAUTHENTICATED"
    with connect(database_url) as connection:
        assert resolve_resident(connection) is None

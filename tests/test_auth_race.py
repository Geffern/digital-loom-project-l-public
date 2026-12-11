"""A completed password reset must revoke even a sign-in already in flight."""

import threading
import time
from concurrent.futures import ThreadPoolExecutor

from mass_assistant import auth
from mass_assistant.sql.database import connect


def test_password_reset_waits_for_inflight_login_and_revokes_its_session(database_url, monkeypatch):
    email = "jordan.rivera@example.test"
    old_password = "Before reset password 42!"
    new_password = "After reset password 84!"
    auth.create_user(email, old_password, "R001", database_url)
    read_account = threading.Event()
    release_login = threading.Event()
    reset_connected = threading.Event()
    role = threading.local()
    reset_pid = []
    original_connect = auth.connect
    original_verify = auth.verify_password

    def controlled_connect(url=None):
        connection = original_connect(url)
        if getattr(role, "name", None) == "reset":
            reset_pid.append(connection.info.backend_pid)
            reset_connected.set()
        return connection

    def paused_verify(password, encoded):
        if getattr(role, "name", None) == "login":
            read_account.set()
            assert release_login.wait(10), "The test did not release the paused sign-in."
        return original_verify(password, encoded)

    def sign_in():
        role.name = "login"
        return auth.authenticate(email, old_password, database_url)

    def reset():
        role.name = "reset"
        return auth.set_password(email, new_password, database_url)

    monkeypatch.setattr(auth, "connect", controlled_connect)
    monkeypatch.setattr(auth, "verify_password", paused_verify)
    with ThreadPoolExecutor(max_workers=2) as workers:
        login_future = workers.submit(sign_in)
        try:
            assert read_account.wait(10), "Sign-in never read the account row."
            reset_future = workers.submit(reset)
            assert reset_connected.wait(10), "The reset never connected to PostgreSQL."
            # Observe the reset actually waiting on the account lock, rather
            # than relying on a short sleep or scheduler ordering to infer it.
            blocked = False
            deadline = time.monotonic() + 10
            with connect(database_url) as observer:
                observer.autocommit = True
                while time.monotonic() < deadline:
                    row = observer.execute(
                        "SELECT wait_event_type FROM pg_stat_activity WHERE pid=%s", (reset_pid[0],),
                    ).fetchone()
                    if row and row["wait_event_type"] == "Lock":
                        blocked = True
                        break
                    if reset_future.done():
                        break
                    time.sleep(0.01)
            assert blocked, "Password reset completed while sign-in still held the previous password."
        finally:
            release_login.set()
        token = login_future.result(timeout=10)
        assert reset_future.result(timeout=10)
    assert token
    assert auth.get_session_resident(token, database_url) is None
    assert auth.authenticate(email, old_password, database_url) is None
    assert auth.authenticate(email, new_password, database_url)

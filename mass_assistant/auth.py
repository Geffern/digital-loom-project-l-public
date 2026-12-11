"""Password authentication for the local, synthetic RMV demonstration.

Only salted password hashes and hashes of bearer tokens are stored. Thread
identifiers must come from the trusted launcher/runtime, never model arguments.
"""

from __future__ import annotations

import argparse
import base64
import getpass
import hashlib
import hmac
import secrets

from mass_assistant.sql.database import connect

_SCRYPT_N = 32768
_SCRYPT_R = 8
_SCRYPT_P = 1
_MAX_PASSWORD_LENGTH = 1024


def _encoded(value: bytes) -> str:
    return base64.b64encode(value).decode("ascii")


def hash_password(password: str) -> str:
    """Hash an existing password, including short legacy passwords on import."""
    if not isinstance(password, str) or not password or len(password) > _MAX_PASSWORD_LENGTH:
        raise ValueError("Password must contain between 1 and 1024 characters.")
    salt = secrets.token_bytes(16)
    derived = hashlib.scrypt(
        password.encode("utf-8"), salt=salt, n=_SCRYPT_N, r=_SCRYPT_R,
        p=_SCRYPT_P, dklen=32, maxmem=64 * 1024 * 1024,
    )
    return f"scrypt${_SCRYPT_N}${_SCRYPT_R}${_SCRYPT_P}${_encoded(salt)}${_encoded(derived)}"


def verify_password(password: str, encoded: str) -> bool:
    """Reject unknown/corrupt hash formats without executing arbitrary costs."""
    if not isinstance(password, str) or not password or len(password) > _MAX_PASSWORD_LENGTH:
        return False
    try:
        algorithm, n, r, p, salt, expected = encoded.split("$")
        if (algorithm, n, r, p) != ("scrypt", str(_SCRYPT_N), str(_SCRYPT_R), str(_SCRYPT_P)):
            return False
        salt_bytes = base64.b64decode(salt, validate=True)
        expected_bytes = base64.b64decode(expected, validate=True)
        if len(salt_bytes) != 16 or len(expected_bytes) != 32:
            return False
        derived = hashlib.scrypt(
            password.encode("utf-8"), salt=salt_bytes, n=_SCRYPT_N,
            r=_SCRYPT_R, p=_SCRYPT_P, dklen=32, maxmem=64 * 1024 * 1024,
        )
        return hmac.compare_digest(derived, expected_bytes)
    except (AttributeError, TypeError, ValueError):
        return False


# Unknown accounts still perform the password derivation; callers receive the
# same result for an unknown email, inactive account, and incorrect password.
_DUMMY_HASH = hash_password(secrets.token_urlsafe(32))


def _email(email: str) -> str:
    return email.strip().lower() if isinstance(email, str) else ""


def _token_hash(token: str) -> str | None:
    if not isinstance(token, str) or not token or len(token) > 256:
        return None
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def _valid_thread(thread_id: str) -> bool:
    return isinstance(thread_id, str) and bool(thread_id.strip()) and len(thread_id) <= 512


def _duration(seconds: int) -> int:
    if isinstance(seconds, bool) or not isinstance(seconds, int) or not 1 <= seconds <= 86400:
        raise ValueError("Lifetime must be between 1 and 86400 seconds.")
    return seconds


def _lock_thread(connection, thread_id: str) -> None:
    connection.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))", ("rmv-auth:" + thread_id,))


def validate_new_password(password: str) -> None:
    """Apply the same new-password policy to individual and batch provisioning."""
    if not isinstance(password, str) or not 12 <= len(password) <= _MAX_PASSWORD_LENGTH:
        raise ValueError("New passwords must contain between 12 and 1024 characters.")


def create_user(email: str, password: str, resident_id: str, database_url=None) -> None:
    """Operator-only provisioning. The model has no account-management tool."""
    normalized = _email(email)
    if not normalized or "@" not in normalized or len(normalized) > 320:
        raise ValueError("Provide a valid email address.")
    validate_new_password(password)
    if not isinstance(resident_id, str) or not resident_id.strip():
        raise ValueError("Provide the synthetic resident ID for this account.")
    encoded = hash_password(password)
    with connect(database_url) as connection:
        connection.execute(
            "INSERT INTO app_users (email,resident_id,password_hash) VALUES (%s,%s,%s)",
            (normalized, resident_id, encoded),
        )


def set_password(email: str, password: str, database_url=None) -> bool:
    """Operator-only password reset, revoking the account's active sessions."""
    validate_new_password(password)
    encoded = hash_password(password)
    with connect(database_url) as connection:
        row = connection.execute(
            "UPDATE app_users SET password_hash=%s WHERE email=%s RETURNING resident_id",
            (encoded, _email(email)),
        ).fetchone()
        if not row:
            return False
        connection.execute(
            "UPDATE auth_sessions SET revoked_at=CURRENT_TIMESTAMP WHERE resident_id=%s AND revoked_at IS NULL",
            (row["resident_id"],),
        )
        return True


def _credentials(connection, email, password):
    row = connection.execute(
        # Hold the account row until session insertion commits. A concurrent
        # password reset then revokes that session, or commits first and makes
        # this sign-in check the new hash instead of the previous password.
        "SELECT resident_id,password_hash,active FROM app_users WHERE email=%s FOR UPDATE",
        (_email(email),),
    ).fetchone()
    valid = verify_password(password, row["password_hash"] if row else _DUMMY_HASH)
    return row["resident_id"] if row and row["active"] and valid else None


def _new_session(connection, resident_id, thread_id, session_seconds):
    token = secrets.token_urlsafe(32)
    if thread_id is not None:
        connection.execute(
            "UPDATE auth_sessions SET revoked_at=CURRENT_TIMESTAMP WHERE thread_id=%s AND revoked_at IS NULL",
            (thread_id,),
        )
    connection.execute(
        "INSERT INTO auth_sessions (token_hash,resident_id,thread_id,created_at,expires_at) "
        "VALUES (%s,%s,%s,CURRENT_TIMESTAMP,CURRENT_TIMESTAMP + (%s * INTERVAL '1 second'))",
        (_token_hash(token), resident_id, thread_id, session_seconds),
    )
    return token


def authenticate(email: str, password: str, database_url=None, *, thread_id=None, session_seconds=3600) -> str | None:
    """Check database credentials and return a fresh opaque session token."""
    _duration(session_seconds)
    if thread_id is not None and not _valid_thread(thread_id):
        raise ValueError("A trusted thread identifier is required.")
    with connect(database_url) as connection:
        if thread_id is not None:
            _lock_thread(connection, thread_id)
        resident_id = _credentials(connection, email, password)
        return _new_session(connection, resident_id, thread_id, session_seconds) if resident_id else None


def resolve_resident(connection, *, session_token=None, thread_id=None) -> str | None:
    """Recheck expiry, revocation and account state for every protected call."""
    if session_token is not None:
        token_hash = _token_hash(session_token)
        if not token_hash:
            return None
        row = connection.execute(
            "SELECT s.resident_id FROM auth_sessions s JOIN app_users u USING (resident_id) "
            "WHERE s.token_hash=%s AND s.revoked_at IS NULL AND s.expires_at>CURRENT_TIMESTAMP AND u.active",
            (token_hash,),
        ).fetchone()
    elif _valid_thread(thread_id):
        row = connection.execute(
            "SELECT s.resident_id FROM auth_sessions s JOIN app_users u USING (resident_id) "
            "WHERE s.thread_id=%s AND s.revoked_at IS NULL AND s.expires_at>CURRENT_TIMESTAMP AND u.active "
            "ORDER BY s.created_at DESC LIMIT 1",
            (thread_id,),
        ).fetchone()
    else:
        return None
    return row["resident_id"] if row else None


def get_session_resident(token: str, database_url=None) -> str | None:
    with connect(database_url) as connection:
        return resolve_resident(connection, session_token=token)


def get_thread_resident(thread_id: str, database_url=None) -> str | None:
    with connect(database_url) as connection:
        return resolve_resident(connection, thread_id=thread_id)


def create_login_request(thread_id: str, database_url=None, *, request_seconds=600) -> str:
    """Issue a short-lived browser capability bound to one trusted agent thread."""
    if not _valid_thread(thread_id):
        raise ValueError("A trusted thread identifier is required.")
    _duration(request_seconds)
    token = secrets.token_urlsafe(32)
    with connect(database_url) as connection:
        _lock_thread(connection, thread_id)
        # Reopening sign-in invalidates old links and old sign-ins for this chat.
        connection.execute(
            "UPDATE login_requests SET expires_at=CURRENT_TIMESTAMP WHERE thread_id=%s AND completed_at IS NULL",
            (thread_id,),
        )
        connection.execute(
            "UPDATE auth_sessions SET revoked_at=CURRENT_TIMESTAMP WHERE thread_id=%s AND revoked_at IS NULL",
            (thread_id,),
        )
        connection.execute(
            "INSERT INTO login_requests (request_hash,thread_id,created_at,expires_at) "
            "VALUES (%s,%s,CURRENT_TIMESTAMP,CURRENT_TIMESTAMP + (%s * INTERVAL '1 second'))",
            (_token_hash(token), thread_id, request_seconds),
        )
    return token


def pending_login_request(thread_id: str, request_token: str, database_url=None) -> bool:
    """Check a chat link without consuming it or opening a new session."""
    request_hash = _token_hash(request_token)
    if not _valid_thread(thread_id) or not request_hash:
        return False
    with connect(database_url) as connection:
        request = connection.execute(
            "SELECT 1 FROM login_requests WHERE thread_id=%s AND request_hash=%s "
            "AND completed_at IS NULL AND expires_at>CURRENT_TIMESTAMP",
            (thread_id, request_hash),
        ).fetchone()
    return request is not None


def complete_login(request_token: str, email: str, password: str, database_url=None, *, session_seconds=3600) -> str | None:
    """Consume a valid browser request after a correct database password check."""
    request_hash = _token_hash(request_token)
    if not request_hash:
        return None
    _duration(session_seconds)
    with connect(database_url) as connection:
        # Read the thread first, then take the same lock as request creation.
        request = connection.execute(
            "SELECT thread_id FROM login_requests WHERE request_hash=%s", (request_hash,),
        ).fetchone()
        if not request:
            return None
        _lock_thread(connection, request["thread_id"])
        request = connection.execute(
            "SELECT thread_id FROM login_requests WHERE request_hash=%s "
            "AND completed_at IS NULL AND expires_at>CURRENT_TIMESTAMP FOR UPDATE",
            (request_hash,),
        ).fetchone()
        if not request:
            return None
        resident_id = _credentials(connection, email, password)
        if not resident_id:
            return None
        token = _new_session(connection, resident_id, request["thread_id"], session_seconds)
        connection.execute(
            "UPDATE login_requests SET completed_at=CURRENT_TIMESTAMP WHERE request_hash=%s", (request_hash,),
        )
        return token


def logout_session(token: str, database_url=None) -> None:
    token_hash = _token_hash(token)
    if not token_hash:
        return
    with connect(database_url) as connection:
        connection.execute(
            "UPDATE auth_sessions SET revoked_at=CURRENT_TIMESTAMP WHERE token_hash=%s AND revoked_at IS NULL",
            (token_hash,),
        )


def logout_thread(thread_id: str, database_url=None) -> None:
    if not _valid_thread(thread_id):
        return
    with connect(database_url) as connection:
        _lock_thread(connection, thread_id)
        connection.execute(
            "UPDATE auth_sessions SET revoked_at=CURRENT_TIMESTAMP WHERE thread_id=%s AND revoked_at IS NULL",
            (thread_id,),
        )
        connection.execute(
            "UPDATE login_requests SET expires_at=CURRENT_TIMESTAMP WHERE thread_id=%s AND completed_at IS NULL",
            (thread_id,),
        )


def main() -> int:
    parser = argparse.ArgumentParser(description="Manage synthetic resident password accounts in PostgreSQL.")
    commands = parser.add_subparsers(dest="command", required=True)
    create = commands.add_parser("create-user", help="Link a database password account to a synthetic resident")
    create.add_argument("email")
    create.add_argument("resident_id")
    reset = commands.add_parser("set-password", help="Set an account password and revoke its sessions")
    reset.add_argument("email")
    args = parser.parse_args()
    password = getpass.getpass("Password (at least 12 characters): ")
    if password != getpass.getpass("Confirm password: "):
        parser.error("Passwords do not match.")
    if args.command == "create-user":
        create_user(args.email, password, args.resident_id)
    elif not set_password(args.email, password):
        parser.error("Account was not found.")
    print("Database password account updated.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

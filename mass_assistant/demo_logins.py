"""Provision password accounts for the existing 30-person synthetic demo."""

import getpass
import json
import os
import secrets
import sys
import tempfile
from pathlib import Path

import psycopg

from mass_assistant.auth import hash_password, validate_new_password, verify_password
from mass_assistant.sql.database import (
    ORIGINAL_DEMO_IDENTITIES,
    ROOT,
    SCHEMA_LOCK,
    SCHEMA_VERSION,
    connect,
    website_demo_resident_ids,
)
from mass_assistant.sql.eligibility import renewal_eligibility


class DemoPasswordRequired(ValueError):
    """New demo logins need an explicit operator-supplied password."""


def _demo_residents(connection):
    versions = [row["version"] for row in connection.execute("SELECT version FROM schema_migrations ORDER BY version")]
    if versions != [SCHEMA_VERSION]:
        raise ValueError("Demo logins require the initialized application schema.")
    # Load only the transaction-local canonical fixture, without expanding or
    # updating any resident, license, hold, or policy record.
    connection.execute((ROOT / "sql/expand_demo.sql").read_text(encoding="utf-8"))
    expected = {
        resident_id: (full_name, email, license_id, license_number)
        for resident_id, full_name, email, license_id, license_number in ORIGINAL_DEMO_IDENTITIES
    }
    expected.update({
        row["resident_id"]: (row["full_name"], row["email"], row["license_id"], row["license_number"])
        for row in connection.execute("SELECT * FROM _project_l_demo_expansion")
    })
    residents = list(connection.execute(
        "SELECT resident_id,full_name,email FROM residents WHERE NOT (resident_id = ANY(%s)) ORDER BY resident_id",
        (website_demo_resident_ids(connection),),
    ))
    if {row["resident_id"] for row in residents} != set(expected):
        raise ValueError("Demo login seeding requires exactly the synthetic R001-R030 cohort; no accounts were changed.")
    for resident in residents:
        name, email, license_id, number = expected[resident["resident_id"]]
        license_record = connection.execute(
            "SELECT resident_id,license_number FROM licenses WHERE license_id=%s", (license_id,),
        ).fetchone()
        if (
            resident["full_name"] != name or resident["email"] != email
            or license_record != {"resident_id": resident["resident_id"], "license_number": number}
        ):
            raise ValueError("Demo fixture identities do not match; no accounts were changed.")
    return residents


def _reference(connection, residents, users, created):
    metadata = {row["key"]: row["value"] for row in connection.execute("SELECT key,value FROM demo_metadata")}
    if not {"demo_date", "renewal_window_days", "expired_grace_days"}.issubset(metadata):
        raise ValueError("Demo policy metadata is incomplete; no accounts were changed.")
    accounts = []
    for resident in residents:
        user = users[resident["resident_id"]]
        licenses = list(connection.execute("SELECT * FROM licenses WHERE resident_id=%s ORDER BY license_id", (resident["resident_id"],)))
        eligible, blockers = None, []
        if len(licenses) != 1:
            scenario = "Trusted license selection required" if licenses else "No linked license"
        else:
            record = licenses[0]
            reasons = [row["reason"] for row in connection.execute(
                "SELECT reason FROM holds WHERE license_id=%s AND resolved=0 ORDER BY hold_id", (record["license_id"],),
            )]
            assessment = renewal_eligibility(record, metadata, reasons)
            eligible, blockers = assessment["eligible"], assessment["reasons"]
            if not eligible:
                scenario = "; ".join(blockers)
            elif assessment["days_until_expiry"] < 0:
                scenario = "Eligible online renewal within demo expiry grace period"
            else:
                scenario = "Eligible online renewal"
        accounts.append({
            "resident_id": resident["resident_id"], "full_name": resident["full_name"],
            "email": user["email"], "account_status": "created" if resident["resident_id"] in created else "existing",
            "active": user["active"], "license_ids": [record["license_id"] for record in licenses],
            "eligible": eligible, "scenario": scenario, "blockers": blockers,
        })
    return {"demo": True, "as_of": metadata["demo_date"], "created": len(created), "existing": len(accounts) - len(created), "accounts": accounts}


def _read_credentials(path: Path) -> dict[str, str]:
    try:
        saved = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    except (UnicodeError, json.JSONDecodeError):
        raise ValueError("The existing demo credentials file is invalid.") from None
    if not isinstance(saved, dict) or saved.get("demo") is not True or not isinstance(saved.get("accounts"), list):
        raise ValueError("The existing demo credentials file is invalid.")
    passwords = {}
    for account in saved["accounts"]:
        if not isinstance(account, dict) or not isinstance(account.get("email"), str):
            raise ValueError("The existing demo credentials file is invalid.")
        password = account.get("password")
        if password is not None:
            validate_new_password(password)
            passwords[account["email"]] = password
    return passwords


def _write_credentials(path: Path, reference, passwords: dict[str, str]):
    data = {**reference, "accounts": [
        {**account, "password": passwords.get(account["email"])} for account in reference["accounts"]
    ]}
    path.parent.mkdir(parents=True, exist_ok=True)
    # NamedTemporaryFile creates a private file. Replace atomically so an
    # interrupted write leaves the previous complete credential list readable.
    output = tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False)
    temporary_path = Path(output.name)
    try:
        with output:
            # In Compose, the bootstrap runs as root to write to the host bind
            # mount. Give the credential file to the owner of that directory.
            if hasattr(os, "geteuid") and os.geteuid() == 0:
                owner = path.parent.stat()
                if owner.st_uid != 0 or owner.st_gid != os.getegid():
                    os.fchown(output.fileno(), owner.st_uid, owner.st_gid)
            json.dump(data, output, indent=2)
            output.write("\n")
            output.flush()
            os.fsync(output.fileno())
        temporary_path.replace(path)
    finally:
        temporary_path.unlink(missing_ok=True)


def seed_demo_logins(password: str | None = None, database_url=None, *, credentials_file: Path | None = None):
    """Create missing demo logins atomically; preserve every existing user row."""
    with connect(database_url) as connection:
        # Use the same lock order as cohort expansion and business operations.
        connection.execute("SELECT pg_advisory_xact_lock(%s)", (SCHEMA_LOCK,))
        connection.execute("SELECT pg_advisory_xact_lock(hashtext(current_schema()), 74101)")
        connection.execute("LOCK TABLE app_users IN SHARE ROW EXCLUSIVE MODE")
        residents = _demo_residents(connection)
        existing = list(connection.execute("SELECT email,resident_id,active,password_hash FROM app_users"))
        users = {row["resident_id"]: row for row in existing}
        emails = {row["email"]: row["resident_id"] for row in existing}
        missing = [row for row in residents if row["resident_id"] not in users]
        # Resolve all collisions before hashing or inserting, including legacy
        # aliases that happen to occupy another fixture's canonical email.
        if any(row["email"] in emails for row in missing):
            raise ValueError("A demo login email belongs to another resident; no accounts were changed.")
        if missing and password:
            validate_new_password(password)
        if missing and not password and credentials_file is None:
            raise DemoPasswordRequired("Provide a demo password for the missing logins.")
        saved_passwords = {} if credentials_file is None else _read_credentials(credentials_file)
        known_passwords = {}
        if credentials_file is not None:
            for user in existing:
                if not user["active"]:
                    continue
                candidates = dict.fromkeys((saved_passwords.get(user["email"]), password))
                for candidate in candidates:
                    if candidate and verify_password(candidate, user["password_hash"]):
                        known_passwords[user["email"]] = candidate
                        break

        created = set()
        for resident in missing:
            email = resident["email"]
            new_password = password or saved_passwords.get(email) or secrets.token_urlsafe(24)
            connection.execute(
                "INSERT INTO app_users (email,resident_id,password_hash) VALUES (%s,%s,%s)",
                (email, resident["resident_id"], hash_password(new_password)),
            )
            users[resident["resident_id"]] = {"email": email, "active": True}
            known_passwords[email] = new_password
            created.add(resident["resident_id"])
        # The reference uses SELECTs and shared rules; no authentication,
        # password reset, session creation/revocation, or audit-producing calls.
        reference = _reference(connection, residents, users, created)
        if credentials_file is not None:
            # An export error rolls back the new logins. If the database commit
            # is interrupted after export, the next run reuses the saved values.
            _write_credentials(credentials_file, reference, known_passwords)
        return reference


def format_reference(result):
    """Return a human-readable reference without passwords or session tokens."""
    rows = [("Resident", "Name", "Login email", "Account", "License(s)", "Current demo scenario")]
    for account in result["accounts"]:
        state = account["account_status"] if account["active"] else "existing/disabled"
        rows.append((account["resident_id"], account["full_name"], account["email"], state, ",".join(account["license_ids"]), account["scenario"]))
    widths = [max(len(row[index]) for row in rows) for index in range(5)]
    lines = [f"Created {result['created']} missing demo logins; preserved {result['existing']} existing accounts.",
             "Existing passwords and disabled accounts are preserved.",
             f"Scenarios use the stored demo date {result['as_of']} and current records.", ""]
    lines.extend(" | ".join(value.ljust(widths[index]) if index < 5 else value for index, value in enumerate(row)) for row in rows)
    return "\n".join(lines)


def run_seed_command(*, json_output=False, credentials_file=None):
    """Provision unattended demo credentials or prompt for a password privately."""
    try:
        try:
            result = seed_demo_logins(os.environ.get("DEMO_LOGIN_PASSWORD"), credentials_file=credentials_file)
        except DemoPasswordRequired:
            if not sys.stdin.isatty():
                raise ValueError("Set DEMO_LOGIN_PASSWORD in local configuration or run this command in an interactive terminal.") from None
            password = getpass.getpass("Demo password for NEW logins (12-1024 characters): ")
            if password != getpass.getpass("Confirm demo password: "):
                raise ValueError("Passwords do not match.")
            result = seed_demo_logins(password)
        print(json.dumps(result, indent=2) if json_output else format_reference(result))
        return 0
    except ValueError as error:
        print(str(error), file=sys.stderr)
        return 1
    except OSError:
        print("Could not read or write the local demo credentials file. No accounts were changed.", file=sys.stderr)
        return 1
    except psycopg.Error:
        print("Demo login seeding failed. Check PostgreSQL and initialize the 30-person demo first. No accounts were changed.", file=sys.stderr)
        return 1

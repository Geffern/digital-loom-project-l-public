"""PostgreSQL connections and non-destructive schema initialization."""

import argparse
import os
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import urlsplit

import psycopg
from dotenv import load_dotenv
from psycopg.rows import dict_row

ROOT = Path(__file__).resolve().parent.parent
load_dotenv(ROOT.parent / ".env")
SCHEMA_VERSION = 2
SCHEMA_LOCK = 208517001
DATA_TABLES = (
    "demo_metadata", "residents", "licenses", "holds", "renewal_drafts",
    "approvals", "receipts", "audit_events", "app_users", "auth_sessions", "login_requests",
)
ORIGINAL_DEMO_IDENTITIES = (
    ("R001", "Jordan Rivera", "jordan.rivera@example.test", "LIC1001", "DEMO-MA-1001"),
    ("R002", "Maya Patel", "maya.patel@example.test", "LIC1002", "DEMO-MA-1002"),
    ("R003", "Theo Bennett", "theo.bennett@example.test", "LIC1003", "DEMO-MA-1003"),
    ("R004", "Elena Park", "elena.park@example.test", "LIC1004", "DEMO-MA-1004"),
    ("R005", "Sam Chen", "sam.chen@example.test", "LIC1005", "DEMO-MA-1005"),
    ("R006", "Avery Morgan", "avery.morgan@example.test", "LIC1006", "DEMO-MA-1006"),
)


def configured_database_url(database_url=None):
    """Require an explicit PostgreSQL URL; never silently create a local store."""
    value = database_url if database_url is not None else os.environ.get("DATABASE_URL")
    if not isinstance(value, str) or not value.strip():
        raise ValueError("Set DATABASE_URL to your PostgreSQL database connection URL.")
    try:
        parsed = urlsplit(value)
        valid = parsed.scheme in ("postgresql", "postgres") and bool(parsed.hostname) and bool(parsed.path.strip("/"))
    except ValueError:
        valid = False
    if not valid:
        raise ValueError("DATABASE_URL must be a PostgreSQL URL containing a host and database name.")
    return value


def connect(database_url=None):
    return psycopg.connect(configured_database_url(database_url), row_factory=dict_row, connect_timeout=10)


def initialize_schema(connection, *, seed=True):
    """Initialize inside the caller's transaction, so imports can roll back too."""
    connection.execute("SELECT pg_advisory_xact_lock(%s)", (SCHEMA_LOCK,))
    exists = connection.execute(
        "SELECT 1 FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace "
        "WHERE n.nspname = current_schema() AND c.relname = 'schema_migrations' AND c.relkind = 'r'"
    ).fetchone()
    if exists:
        versions = [row["version"] for row in connection.execute("SELECT version FROM schema_migrations ORDER BY version")]
        if versions != [SCHEMA_VERSION]:
            raise ValueError(f"Unsupported PostgreSQL schema versions: {versions}")
        return {"schema_version": SCHEMA_VERSION, "seeded": False}

    # Do not overwrite existing application tables or an unrelated schema.
    existing = connection.execute(
        "SELECT tablename FROM pg_tables WHERE schemaname = current_schema() LIMIT 1"
    ).fetchone()
    if existing:
        raise ValueError("Initialization requires an empty PostgreSQL schema; existing tables were left unchanged.")
    connection.execute((ROOT / "sql/001_initial.sql").read_text(encoding="utf-8"))
    if seed:
        connection.execute((ROOT / "sql/seed.sql").read_text(encoding="utf-8"))
        _expand_demo_residents(connection)
    connection.execute(
        "INSERT INTO schema_migrations (version, applied_at) VALUES (%s, %s)",
        (SCHEMA_VERSION, datetime.now(UTC).isoformat()),
    )
    return {"schema_version": SCHEMA_VERSION, "seeded": bool(seed)}


def initialize_database(database_url=None, *, seed=True):
    """Create the schema once. Existing databases are validated, never reset."""
    with connect(database_url) as connection:
        return initialize_schema(connection, seed=seed)


def website_demo_resident_ids(connection):
    """Identify isolated website accounts without accepting extra manual fixtures."""
    record = connection.execute(
        "SELECT to_regclass(format('%I.%I', current_schema(), 'web_visitors')) AS visitors"
    ).fetchone()
    if record["visitors"] is None:
        return []
    return [row["demo_resident_id"] for row in connection.execute(
        "SELECT demo_resident_id FROM web_visitors WHERE demo_resident_id IS NOT NULL"
    )]


def _expand_demo_residents(connection):
    # Match the backend's workflow lock while preserving all existing progress.
    connection.execute("SELECT pg_advisory_xact_lock(hashtext(current_schema()), 74101)")
    if not connection.execute("SELECT 1 FROM demo_metadata WHERE key = 'demo_date'").fetchone():
        raise ValueError("Expansion requires the existing synthetic demo fixtures.")
    for resident_id, full_name, email, license_id, license_number in ORIGINAL_DEMO_IDENTITIES:
        row = connection.execute(
            "SELECT r.full_name, r.email, l.resident_id, l.license_number "
            "FROM residents r JOIN licenses l ON l.resident_id = r.resident_id "
            "WHERE r.resident_id = %s AND l.license_id = %s",
            (resident_id, license_id),
        ).fetchone()
        expected = {"full_name": full_name, "email": email, "resident_id": resident_id, "license_number": license_number}
        if row != expected:
            raise ValueError("Expansion requires the six original synthetic resident identities and license owners.")
    website_residents = website_demo_resident_ids(connection)
    if connection.execute(
        "SELECT 1 FROM residents WHERE resident_id NOT IN "
        "(SELECT 'R' || lpad(n::text, 3, '0') FROM generate_series(1, 30) n) "
        "AND NOT (resident_id = ANY(%s)) LIMIT 1", (website_residents,),
    ).fetchone():
        raise ValueError("Expansion only supports the synthetic 30-resident fixture set; other residents were left unchanged.")

    connection.execute((ROOT / "sql/expand_demo.sql").read_text(encoding="utf-8"))
    conflicts = connection.execute(
        "SELECT 1 FROM _project_l_demo_expansion e JOIN residents r USING (resident_id) "
        "WHERE (r.full_name, r.date_of_birth, r.mailing_address, r.email) "
        "IS DISTINCT FROM (e.full_name, e.date_of_birth, e.mailing_address, e.email) "
        "UNION ALL SELECT 1 FROM _project_l_demo_expansion e JOIN licenses l USING (license_id) "
        "WHERE (l.resident_id, l.license_number) IS DISTINCT FROM (e.resident_id, e.license_number) "
        "UNION ALL SELECT 1 FROM _project_l_demo_expansion e JOIN residents r ON r.email = e.email "
        "WHERE r.resident_id <> e.resident_id "
        "UNION ALL SELECT 1 FROM _project_l_demo_expansion e JOIN licenses l ON l.license_number = e.license_number "
        "WHERE l.license_id <> e.license_id "
        "UNION ALL SELECT 1 FROM _project_l_demo_expansion e JOIN holds h USING (hold_id) "
        "WHERE h.license_id <> e.license_id LIMIT 1"
    ).fetchone()
    if conflicts:
        raise ValueError("A synthetic fixture ID conflicts with an existing identity or license owner; no records were changed.")
    residents_added = connection.execute(
        "INSERT INTO residents (resident_id,full_name,date_of_birth,mailing_address,email) "
        "SELECT resident_id,full_name,date_of_birth,mailing_address,email FROM _project_l_demo_expansion "
        "ON CONFLICT (resident_id) DO NOTHING"
    ).rowcount
    licenses_added = connection.execute(
        "INSERT INTO licenses (license_id,resident_id,license_number,license_class,status,expires_on,renewal_channel,version) "
        "SELECT license_id,resident_id,license_number,license_class,status,expires_on,renewal_channel,1 "
        "FROM _project_l_demo_expansion ON CONFLICT (license_id) DO NOTHING"
    ).rowcount
    holds_added = connection.execute(
        "INSERT INTO holds (hold_id,license_id,reason,resolved) "
        "SELECT hold_id,license_id,'Mock document review must be completed before renewal.',0 "
        "FROM _project_l_demo_expansion WHERE hold_id IS NOT NULL ON CONFLICT (hold_id) DO NOTHING"
    ).rowcount
    connection.execute("DROP TABLE _project_l_demo_expansion")
    total = connection.execute(
        "SELECT count(*) AS count FROM residents WHERE NOT (resident_id = ANY(%s))", (website_residents,),
    ).fetchone()["count"]
    return {"residents_added": residents_added, "licenses_added": licenses_added, "holds_added": holds_added, "residents_total": total}


def expand_demo_residents(database_url=None):
    """Add the missing synthetic R007-R030 fixtures without resetting progress.

    Existing passwords, sessions, approvals, receipts and audit events are not
    touched. This operator action is never exposed as an agent tool.
    """
    with connect(database_url) as connection:
        connection.execute("SELECT pg_advisory_xact_lock(%s)", (SCHEMA_LOCK,))
        versions = [row["version"] for row in connection.execute("SELECT version FROM schema_migrations ORDER BY version")]
        if versions != [SCHEMA_VERSION]:
            raise ValueError(f"Unsupported PostgreSQL schema versions: {versions}")
        return _expand_demo_residents(connection)


def main():
    parser = argparse.ArgumentParser(description="Initialize the synthetic RMV PostgreSQL database without resetting data.")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--empty", action="store_true", help="Create schema without synthetic residents or licenses.")
    mode.add_argument("--expand-demo", action="store_true", help="Expand the existing six-person synthetic demo to 30 without resetting records.")
    args = parser.parse_args()
    if args.expand_demo:
        result = expand_demo_residents()
        print(f"Synthetic demo ready: {result['residents_total']} residents; added {result['residents_added']} residents, {result['licenses_added']} licenses and {result['holds_added']} holds.")
        return
    result = initialize_database(seed=not args.empty)
    print(f"PostgreSQL schema version {result['schema_version']} is ready; fixtures added: {result['seeded']}.")


if __name__ == "__main__":
    main()

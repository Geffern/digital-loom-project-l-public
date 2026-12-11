"""Read an existing SQLite demo snapshot and atomically import into PostgreSQL.

SQLite is used only here, as a read-only migration source. The live application
uses PostgreSQL exclusively. Existing destination records are never overwritten.
"""

import argparse
import hashlib
import json
import sqlite3
from pathlib import Path

from psycopg import sql

from .database import DATA_TABLES, connect, initialize_schema

SOURCE_COLUMNS = {
    "demo_metadata": ("key", "value"),
    "residents": ("resident_id", "full_name", "date_of_birth", "mailing_address", "email"),
    "licenses": ("license_id", "resident_id", "license_number", "license_class", "status", "expires_on", "renewal_channel", "version"),
    "holds": ("hold_id", "license_id", "reason", "resolved"),
    "renewal_drafts": ("draft_id", "resident_id", "license_id", "draft_json", "draft_hash", "license_version", "created_at"),
    "approvals": ("approval_id", "draft_id", "resident_id", "draft_hash", "approved_at"),
    "receipts": ("receipt_id", "draft_id", "resident_id", "license_id", "receipt_json", "created_at"),
    "audit_events": ("event_id", "resident_id", "event_type", "entity_id", "outcome", "detail_json", "created_at"),
}


def _read_legacy_users(path, mapping_path, residents):
    if mapping_path and not path:
        raise ValueError("A resident mapping requires --users-json.")
    if not path:
        return []
    # Imported passwords may predate current password-creation requirements.
    from mass_assistant.auth import hash_password

    users = json.loads(Path(path).read_text(encoding="utf-8"))
    mapping = json.loads(Path(mapping_path).read_text(encoding="utf-8")) if mapping_path else {}
    if not isinstance(users, dict) or not isinstance(mapping, dict):
        raise ValueError("Legacy users and resident mapping files must be JSON objects.")
    if any(not isinstance(key, str) or not isinstance(value, str) for key, value in mapping.items()):
        raise ValueError("Resident mapping must map email strings to resident ID strings.")
    mapping = {key.strip().lower(): value for key, value in mapping.items()}
    resident_ids = {row["resident_id"] for row in residents}
    result, seen_emails, seen_residents = [], set(), set()
    for record in users.values():
        if not isinstance(record, dict) or not isinstance(record.get("email"), str) or not isinstance(record.get("Password"), str):
            raise ValueError("Each legacy user must have string email and Password fields.")
        email = record["email"].strip().lower()
        if not email or "@" not in email or not record["Password"]:
            raise ValueError("Legacy credentials contain an empty or invalid field.")
        candidates = [row["resident_id"] for row in residents if row["email"].strip().lower() == email]
        resident_id = mapping.get(email)
        if resident_id is None:
            if len(candidates) != 1:
                raise ValueError("A legacy account has no unique resident email match; provide an explicit --resident-mapping file.")
            resident_id = candidates[0]
        if resident_id not in resident_ids:
            raise ValueError("Resident mapping references an unknown resident; no destination data was changed.")
        if email in seen_emails or resident_id in seen_residents:
            raise ValueError("Legacy credentials contain duplicate email or resident mappings.")
        seen_emails.add(email)
        seen_residents.add(resident_id)
        result.append((email, resident_id, hash_password(record["Password"])))
    if set(mapping) - seen_emails:
        raise ValueError("Resident mapping contains an email absent from the legacy users file.")
    return result


def migrate_sqlite(source, database_url=None, *, users_json=None, resident_mapping=None):
    """Import version-1 data with all-or-nothing destination changes.

    ``resident_mapping`` optionally names a JSON file mapping legacy account
    email addresses to reviewed resident IDs. Never infer identity by position.
    The return value contains table counts only, never credentials or URLs.
    """
    path = Path(source).expanduser().resolve()
    if not path.is_file():
        raise FileNotFoundError("The SQLite migration source must be an existing file.")
    original = sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=10)
    original.row_factory = sqlite3.Row
    try:
        original.execute("PRAGMA query_only = ON")
        original.execute("BEGIN")
        versions = [row[0] for row in original.execute("SELECT version FROM schema_migrations ORDER BY version")]
        if versions != [1]:
            raise ValueError(f"Expected SQLite schema version 1; found {versions}.")
        if original.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
            raise ValueError("SQLite integrity check failed; no destination data was changed.")
        if original.execute("PRAGMA foreign_key_check").fetchall():
            raise ValueError("SQLite foreign key check failed; no destination data was changed.")

        snapshot = {}
        for table, columns in SOURCE_COLUMNS.items():
            actual = tuple(row["name"] for row in original.execute(f'PRAGMA table_info("{table}")'))
            if actual != columns:
                raise ValueError(f"Unexpected source columns for {table}; no destination data was changed.")
            snapshot[table] = original.execute(f'SELECT * FROM "{table}"').fetchall()
        for draft in snapshot["renewal_drafts"]:
            try:
                payload = json.loads(draft["draft_json"])
                canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
                valid = hashlib.sha256(canonical.encode()).hexdigest() == draft["draft_hash"]
            except (TypeError, ValueError):
                valid = False
            if not valid:
                raise ValueError("A saved SQLite draft fails its review hash check; no destination data was changed.")
        credentials = _read_legacy_users(users_json, resident_mapping, snapshot["residents"])

        with connect(database_url) as destination:
            initialize_schema(destination, seed=False)
            # Serialize imports and block application writes while checking emptiness.
            destination.execute(sql.SQL("LOCK TABLE {} IN ACCESS EXCLUSIVE MODE").format(
                sql.SQL(", ").join(sql.Identifier(table) for table in DATA_TABLES)
            ))
            for table in DATA_TABLES:
                if destination.execute(sql.SQL("SELECT 1 FROM {} LIMIT 1").format(sql.Identifier(table))).fetchone():
                    raise ValueError("Migration requires an empty PostgreSQL destination; existing records were left unchanged.")
            counts = {}
            with destination.cursor() as cursor:
                for table, columns in SOURCE_COLUMNS.items():
                    rows = snapshot[table]
                    if rows:
                        query = sql.SQL("INSERT INTO {} ({}) VALUES ({})").format(
                            sql.Identifier(table),
                            sql.SQL(", ").join(sql.Identifier(column) for column in columns),
                            sql.SQL(", ").join(sql.Placeholder() for _ in columns),
                        )
                        cursor.executemany(query, [tuple(row) for row in rows])
                    counts[table] = len(rows)
                if credentials:
                    cursor.executemany(
                        "INSERT INTO app_users (email, resident_id, password_hash) VALUES (%s, %s, %s)", credentials
                    )
                counts["app_users"] = len(credentials)
            for table, expected in counts.items():
                actual = destination.execute(sql.SQL("SELECT count(*) AS count FROM {}").format(sql.Identifier(table))).fetchone()["count"]
                if actual != expected:
                    raise ValueError(f"Migration row count verification failed for {table}.")
            destination.execute(
                "SELECT setval(pg_get_serial_sequence('audit_events', 'event_id'), "
                "GREATEST(COALESCE(MAX(event_id), 1), 1), COALESCE(MAX(event_id), 0) >= 1) FROM audit_events"
            )
        return counts
    finally:
        original.close()


def main():
    parser = argparse.ArgumentParser(description="Copy a read-only SQLite demo snapshot into an empty PostgreSQL database.")
    parser.add_argument("source", help="Path to existing version-1 SQLite demo database.")
    parser.add_argument("--users-json", help="Optional legacy users JSON; passwords are salted and hashed during import.")
    parser.add_argument("--resident-mapping", help="Optional reviewed JSON object mapping legacy email to resident ID.")
    args = parser.parse_args()
    counts = migrate_sqlite(args.source, users_json=args.users_json, resident_mapping=args.resident_mapping)
    print("SQLite source preserved. PostgreSQL import complete:")
    for table, count in counts.items():
        print(f"  {table}: {count}")


if __name__ == "__main__":
    main()

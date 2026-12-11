import hashlib
import json
import sqlite3

import pytest

from mass_assistant.auth import authenticate, get_session_resident, verify_password
from mass_assistant.sql.database import connect, initialize_database
from mass_assistant.sql.migrate_sqlite import migrate_sqlite


def file_digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def add_saved_workflow(path):
    payload = json.dumps({"simulation": True, "resident_id": "R001", "fee_cents": 5000}, sort_keys=True, separators=(",", ":"))
    draft_hash = hashlib.sha256(payload.encode()).hexdigest()
    with sqlite3.connect(path) as connection:
        connection.execute("INSERT INTO renewal_drafts VALUES (?,?,?,?,?,?,?)", ("DRAFT-old", "R001", "LIC1001", payload, draft_hash, 1, "2026-10-22T12:00:00Z"))
        connection.execute("INSERT INTO approvals VALUES (?,?,?,?,?)", ("APPROVAL-old", "DRAFT-old", "R001", draft_hash, "2026-10-22T12:00:00Z"))
        connection.execute("INSERT INTO receipts VALUES (?,?,?,?,?,?)", ("RECEIPT-old", "DRAFT-old", "R001", "LIC1001", payload, "2026-10-22T12:00:00Z"))
        connection.execute("INSERT INTO audit_events VALUES (?,?,?,?,?,?,?)", (42, "R001", "execute_renewal", "DRAFT-old", "success", payload, "2026-10-22T12:00:00Z"))


def test_sqlite_migration_preserves_every_business_table_and_source_bytes(empty_database_url, legacy_sqlite):
    add_saved_workflow(legacy_sqlite)
    before = file_digest(legacy_sqlite)
    result = migrate_sqlite(legacy_sqlite, empty_database_url)
    assert result
    assert file_digest(legacy_sqlite) == before
    with sqlite3.connect(legacy_sqlite) as source, connect(empty_database_url) as target:
        source.row_factory = sqlite3.Row
        for table in ["demo_metadata", "residents", "licenses", "holds", "renewal_drafts", "approvals", "receipts", "audit_events"]:
            old_rows = [dict(row) for row in source.execute(f"SELECT * FROM {table}")]
            new_rows = [dict(row) for row in target.execute(f"SELECT * FROM {table}")]
            assert sorted(old_rows, key=repr) == sorted(new_rows, key=repr), table
        assert target.execute("SELECT version FROM schema_migrations").fetchone()["version"] == 2
        event = target.execute("INSERT INTO audit_events(resident_id,event_type,entity_id,outcome,detail_json,created_at) VALUES (NULL,'after_import',NULL,'success','{}','2026-10-22T12:00:00Z') RETURNING event_id").fetchone()
        assert event["event_id"] > 42


def test_migration_refuses_nonempty_target_without_changing_it(database_url, legacy_sqlite):
    before = file_digest(legacy_sqlite)
    with pytest.raises(ValueError):
        migrate_sqlite(legacy_sqlite, database_url)
    assert file_digest(legacy_sqlite) == before
    with connect(database_url) as connection:
        assert connection.execute("SELECT count(*) AS n FROM residents").fetchone()["n"] == 30
        assert connection.execute("SELECT count(*) AS n FROM audit_events").fetchone()["n"] == 0


def test_legacy_json_passwords_are_hashed_and_linked_by_explicit_mapping(empty_database_url, legacy_sqlite, tmp_path):
    users = tmp_path / "users.json"
    users.write_text(json.dumps({"legacy": {"email": "old@example.test", "Password": "12#aB"}}), encoding="utf-8")
    mapping = tmp_path / "resident-map.json"
    mapping.write_text(json.dumps({"old@example.test": "R001"}), encoding="utf-8")
    before = file_digest(legacy_sqlite)
    migrate_sqlite(legacy_sqlite, empty_database_url, users_json=users, resident_mapping=mapping)
    assert file_digest(legacy_sqlite) == before
    token = authenticate("old@example.test", "12#aB", empty_database_url)
    assert token
    assert get_session_resident(token, empty_database_url) == "R001"
    with connect(empty_database_url) as connection:
        user = connection.execute("SELECT * FROM app_users").fetchone()
    assert user["password_hash"] != "12#aB"
    assert verify_password("12#aB", user["password_hash"])


def test_unmapped_legacy_account_fails_without_partially_importing(empty_database_url, legacy_sqlite, tmp_path):
    users = tmp_path / "users.json"
    users.write_text(json.dumps({"legacy": {"email": "unmatched@example.test", "Password": "12#aB"}}), encoding="utf-8")
    with pytest.raises(ValueError):
        migrate_sqlite(legacy_sqlite, empty_database_url, users_json=users)
    with connect(empty_database_url) as connection:
        assert connection.execute("SELECT count(*) AS n FROM information_schema.tables WHERE table_schema = current_schema()").fetchone()["n"] == 0


def test_sqlite_foreign_key_corruption_fails_without_partial_import(empty_database_url, legacy_sqlite):
    with sqlite3.connect(legacy_sqlite) as source:
        source.execute("PRAGMA foreign_keys = OFF")
        source.execute("UPDATE licenses SET resident_id = 'MISSING' WHERE license_id='LIC1001'")
    before = file_digest(legacy_sqlite)
    with pytest.raises(ValueError):
        migrate_sqlite(legacy_sqlite, empty_database_url)
    assert file_digest(legacy_sqlite) == before
    with connect(empty_database_url) as connection:
        assert connection.execute("SELECT count(*) AS n FROM information_schema.tables WHERE table_schema = current_schema()").fetchone()["n"] == 0


def test_sqlite_draft_hash_mismatch_fails_without_partial_import(empty_database_url, legacy_sqlite):
    add_saved_workflow(legacy_sqlite)
    with sqlite3.connect(legacy_sqlite) as source:
        source.execute("UPDATE renewal_drafts SET draft_hash = ?", ("0" * 64,))
    before = file_digest(legacy_sqlite)
    with pytest.raises(ValueError):
        migrate_sqlite(legacy_sqlite, empty_database_url)
    assert file_digest(legacy_sqlite) == before
    with connect(empty_database_url) as connection:
        assert connection.execute("SELECT count(*) AS n FROM information_schema.tables WHERE table_schema = current_schema()").fetchone()["n"] == 0


def test_initialization_is_repeatable_without_reseeding_existing_data(empty_database_url):
    initialize_database(empty_database_url)
    with connect(empty_database_url) as connection:
        connection.execute("UPDATE licenses SET version = 7 WHERE license_id='LIC1001'")
    initialize_database(empty_database_url)
    with connect(empty_database_url) as connection:
        assert connection.execute("SELECT version FROM licenses WHERE license_id='LIC1001'").fetchone()["version"] == 7
        assert connection.execute("SELECT count(*) AS n FROM residents").fetchone()["n"] == 30


def test_runtime_rejects_sqlite_and_missing_database_settings(monkeypatch):
    monkeypatch.delenv("DATABASE_URL", raising=False)
    with pytest.raises((ValueError, RuntimeError)):
        connect()
    with pytest.raises(ValueError):
        connect("sqlite:///old.sqlite3")

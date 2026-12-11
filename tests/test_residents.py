"""The expanded synthetic cohort preserves existing residents and workflows."""

from collections import Counter
from datetime import date

import pytest

from mass_assistant.auth import authenticate, create_user
from mass_assistant.sql.database import DATA_TABLES, connect, expand_demo_residents
from mass_assistant.sql.migrate_sqlite import migrate_sqlite
from mass_assistant.sql.service import RMVService

PASSWORD = "Synthetic cohort test passphrase 42!"


def snapshot(database_url):
    """Capture all fixed application tables, including existing auth/workflow data."""
    with connect(database_url) as connection:
        return {
            table: sorted([dict(row) for row in connection.execute(f"SELECT * FROM {table}")], key=repr)
            for table in DATA_TABLES
        }


def test_fresh_demo_has_thirty_residents_with_five_of_each_scenario(database_url):
    with connect(database_url) as connection:
        residents = connection.execute("SELECT resident_id,email FROM residents ORDER BY resident_id").fetchall()
        licenses = connection.execute("SELECT * FROM licenses ORDER BY license_id").fetchall()
        holds = {row["license_id"] for row in connection.execute("SELECT license_id FROM holds WHERE resolved=0")}
        today = date.fromisoformat(connection.execute("SELECT value FROM demo_metadata WHERE key='demo_date'").fetchone()["value"])
        assert connection.execute("SELECT count(*) AS n FROM app_users").fetchone()["n"] == 0
    assert [row["resident_id"] for row in residents] == [f"R{number:03d}" for number in range(1, 31)]
    assert [row["license_id"] for row in licenses] == [f"LIC{1000 + number}" for number in range(1, 31)]
    assert [row["resident_id"] for row in licenses] == [row["resident_id"] for row in residents]
    assert len({row["email"] for row in residents}) == 30
    assert all(row["email"].endswith("@example.test") for row in residents)
    scenarios = Counter()
    for record in licenses:
        days = (date.fromisoformat(record["expires_on"]) - today).days
        if record["status"] == "suspended":
            scenarios["suspended"] += 1
        elif record["renewal_channel"] == "in_person":
            scenarios["in_person"] += 1
        elif record["license_id"] in holds:
            scenarios["hold"] += 1
        elif days > 180:
            scenarios["early"] += 1
        elif days < 0:
            assert days >= -365
            scenarios["expired_grace"] += 1
        else:
            scenarios["eligible"] += 1
    assert scenarios == dict.fromkeys(["suspended", "in_person", "hold", "early", "expired_grace", "eligible"], 5)


def test_expanding_original_six_preserves_passwords_sessions_and_completed_workflow(empty_database_url, legacy_sqlite):
    migrate_sqlite(legacy_sqlite, empty_database_url)
    create_user("jordan.rivera@example.test", PASSWORD, "R001", empty_database_url)
    token = authenticate("jordan.rivera@example.test", PASSWORD, empty_database_url)
    service = RMVService(empty_database_url, session_token=token)
    draft = service.prepare_renewal("LIC1001")["data"]
    assert service.confirm_draft(draft["draft_id"], draft["draft_hash"])["ok"]
    receipt = service.execute_renewal(draft["draft_id"])["data"]
    before = snapshot(empty_database_url)

    result = expand_demo_residents(empty_database_url)
    assert result == {"residents_added": 24, "licenses_added": 24, "holds_added": 4, "residents_total": 30}
    after = snapshot(empty_database_url)
    for table in DATA_TABLES:
        if table in {"residents", "licenses", "holds"}:
            assert all(row in after[table] for row in before[table]), table
        else:
            assert after[table] == before[table], table
    assert service.get_receipt(receipt["receipt_id"])["data"] == receipt
    assert authenticate("jordan.rivera@example.test", PASSWORD, empty_database_url)


def test_expansion_is_repeatable_and_preserves_progress_for_added_residents(empty_database_url, legacy_sqlite):
    migrate_sqlite(legacy_sqlite, empty_database_url)
    expand_demo_residents(empty_database_url)
    with connect(empty_database_url) as connection:
        connection.execute("UPDATE licenses SET expires_on='2032-11-05',version=8 WHERE license_id='LIC1007'")
        connection.execute("UPDATE holds SET resolved=1 WHERE license_id='LIC1009'")
    before = snapshot(empty_database_url)
    assert expand_demo_residents(empty_database_url) == {
        "residents_added": 0, "licenses_added": 0, "holds_added": 0, "residents_total": 30,
    }
    assert snapshot(empty_database_url) == before


@pytest.mark.parametrize("conflict", ["resident", "license"])
def test_conflicting_fixture_identity_rolls_back_expansion(empty_database_url, legacy_sqlite, conflict):
    migrate_sqlite(legacy_sqlite, empty_database_url)
    with connect(empty_database_url) as connection:
        if conflict == "resident":
            connection.execute(
                "INSERT INTO residents VALUES ('R007','Different fixture identity','1990-01-01','Synthetic alternate address','different@example.test')"
            )
        else:
            connection.execute(
                "INSERT INTO licenses VALUES ('LIC1007','R001','OTHER-DEMO-1007','D','active','2026-11-05','online',1)"
            )
    before = snapshot(empty_database_url)
    with pytest.raises(ValueError):
        expand_demo_residents(empty_database_url)
    assert snapshot(empty_database_url) == before


@pytest.mark.parametrize("mismatch", ["metadata", "original_identity"])
def test_expansion_rejects_a_database_without_original_demo_identity(empty_database_url, legacy_sqlite, mismatch):
    migrate_sqlite(legacy_sqlite, empty_database_url)
    with connect(empty_database_url) as connection:
        if mismatch == "metadata":
            connection.execute("DELETE FROM demo_metadata WHERE key='demo_date'")
        else:
            connection.execute("UPDATE residents SET email='different@example.test' WHERE resident_id='R001'")
    before = snapshot(empty_database_url)
    with pytest.raises(ValueError):
        expand_demo_residents(empty_database_url)
    assert snapshot(empty_database_url) == before


def test_added_resident_password_signin_is_bound_to_own_license(database_url):
    with connect(database_url) as connection:
        email = connection.execute("SELECT email FROM residents WHERE resident_id='R030'").fetchone()["email"]
    create_user(email, PASSWORD, "R030", database_url)
    token = authenticate(email, PASSWORD, database_url)
    assert token
    service = RMVService(database_url, session_token=token)
    status = service.get_status()
    assert status["ok"] and status["data"]["resident_id"] == "R030"
    assert [record["license_id"] for record in status["data"]["licenses"]] == ["LIC1030"]
    assert service.get_status("LIC1001")["error"]["code"] == "FORBIDDEN"

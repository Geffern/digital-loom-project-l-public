"""Bulk demo provisioning preserves existing authentication and workflow state."""

import json
import os
import stat
import threading
from collections import Counter
from concurrent.futures import ThreadPoolExecutor

import psycopg
import pytest
from psycopg import sql

from mass_assistant.auth import (
    authenticate,
    complete_login,
    create_login_request,
    create_user,
    get_session_resident,
    get_thread_resident,
    verify_password,
)
from mass_assistant.demo_logins import DemoPasswordRequired, seed_demo_logins
from mass_assistant.sql.database import DATA_TABLES, connect
from mass_assistant.sql.service import RMVService

PASSWORD = "New synthetic batch password 42!"
EXISTING_PASSWORD = "Existing synthetic account password 84!"
ALIAS = "legacy.jordan@example.test"


def snapshot(database_url):
    with connect(database_url) as connection:
        return {
            table: sorted(
                [dict(row) for row in connection.execute(sql.SQL("SELECT * FROM {}").format(sql.Identifier(table)))],
                key=repr,
            )
            for table in (*DATA_TABLES, "schema_migrations")
        }


def by_resident(result):
    return {account["resident_id"]: account for account in result["accounts"]}


def test_seed_creates_thirty_salted_logins_and_reruns_without_resetting(database_url):
    before = snapshot(database_url)
    result = seed_demo_logins(PASSWORD, database_url)
    after = snapshot(database_url)
    assert result["demo"] is True
    assert (result["created"], result["existing"]) == (30, 0)
    assert result["as_of"] == "2026-10-22"
    assert sorted(by_resident(result)) == [f"R{number:03d}" for number in range(1, 31)]
    assert len(after["app_users"]) == 30
    assert len({row["password_hash"] for row in after["app_users"]}) == 30
    assert all(verify_password(PASSWORD, row["password_hash"]) for row in after["app_users"])
    assert all(account["account_status"] == "created" and account["active"] for account in result["accounts"])
    assert PASSWORD not in json.dumps(result)
    assert "scrypt$" not in json.dumps(result)
    for table in before:
        if table != "app_users":
            assert after[table] == before[table], table

    # Exercise authentication for every new identity, rather than relying only
    # on account row counts or the provisioning function's own report.
    for account in result["accounts"]:
        token = authenticate(account["email"], PASSWORD, database_url)
        assert token and get_session_resident(token, database_url) == account["resident_id"]

    before_rerun = snapshot(database_url)
    rerun = seed_demo_logins(database_url=database_url)
    assert (rerun["created"], rerun["existing"]) == (0, 30)
    assert all(account["account_status"] == "existing" for account in rerun["accounts"])
    assert snapshot(database_url) == before_rerun
    seed_demo_logins("A different batch password 99!", database_url)
    assert snapshot(database_url) == before_rerun


def test_seed_preserves_alias_disabled_account_sessions_requests_and_renewal(database_url):
    create_user(ALIAS, EXISTING_PASSWORD, "R001", database_url)
    create_user("maya.patel@example.test", EXISTING_PASSWORD, "R002", database_url)
    token = authenticate(ALIAS, EXISTING_PASSWORD, database_url, thread_id="existing-demo-chat")
    disabled_token = authenticate("maya.patel@example.test", EXISTING_PASSWORD, database_url)
    request = create_login_request("pending-demo-request", database_url)
    with connect(database_url) as connection:
        connection.execute("UPDATE app_users SET active=FALSE WHERE resident_id='R002'")
    service = RMVService(database_url, session_token=token)
    draft = service.prepare_renewal()["data"]
    assert service.confirm_draft(draft["draft_id"], draft["draft_hash"])["ok"]
    receipt = service.execute_renewal(draft["draft_id"])["data"]
    before = snapshot(database_url)

    result = seed_demo_logins(PASSWORD, database_url)
    after = snapshot(database_url)
    assert (result["created"], result["existing"]) == (28, 2)
    accounts = by_resident(result)
    assert accounts["R001"]["email"] == ALIAS
    assert accounts["R001"]["account_status"] == "existing"
    assert accounts["R002"]["account_status"] == "existing"
    assert accounts["R002"]["active"] is False
    for table in before:
        if table == "app_users":
            assert all(row in after[table] for row in before[table])
        else:
            assert after[table] == before[table], table

    assert get_session_resident(token, database_url) == "R001"
    assert get_thread_resident("existing-demo-chat", database_url) == "R001"
    assert get_session_resident(disabled_token, database_url) is None
    assert authenticate(ALIAS, PASSWORD, database_url) is None
    assert authenticate(ALIAS, EXISTING_PASSWORD, database_url)
    assert authenticate("maya.patel@example.test", EXISTING_PASSWORD, database_url) is None
    assert service.get_receipt(receipt["receipt_id"])["data"] == receipt
    assert complete_login(request, ALIAS, EXISTING_PASSWORD, database_url)
    assert get_thread_resident("pending-demo-request", database_url) == "R001"


def test_credentials_file_generates_and_retains_working_passwords(database_url, tmp_path):
    path = tmp_path / "demo-users.json"
    first = seed_demo_logins(database_url=database_url, credentials_file=path)
    saved = by_resident(json.loads(path.read_text(encoding="utf-8")))
    assert first["created"] == len(saved) == 30
    assert len({account["password"] for account in saved.values()}) == 30
    assert all("password" not in account for account in first["accounts"])
    if os.name == "posix":
        assert stat.S_IMODE(path.stat().st_mode) == 0o600
    for resident_id, account in saved.items():
        token = authenticate(account["email"], account["password"], database_url)
        assert token and get_session_resident(token, database_url) == resident_id

    rerun = seed_demo_logins(PASSWORD, database_url, credentials_file=path)
    regenerated = by_resident(json.loads(path.read_text(encoding="utf-8")))
    assert rerun["created"] == 0
    assert all(regenerated[key]["password"] == saved[key]["password"] for key in saved)


def test_credentials_file_preserves_existing_logins_and_exports_only_known_passwords(database_url, tmp_path):
    create_user(ALIAS, EXISTING_PASSWORD, "R001", database_url)
    create_user("maya.patel@example.test", PASSWORD, "R002", database_url)
    create_user("theo.bennett@example.test", PASSWORD, "R003", database_url)
    with connect(database_url) as connection:
        connection.execute("UPDATE app_users SET active=FALSE WHERE resident_id='R003'")
    before = snapshot(database_url)
    path = tmp_path / "demo-users.json"
    path.write_text("invalid file", encoding="utf-8")
    with pytest.raises(ValueError, match="credentials file is invalid"):
        seed_demo_logins(PASSWORD, database_url, credentials_file=path)
    assert snapshot(database_url) == before
    path.unlink()

    result = seed_demo_logins(PASSWORD, database_url, credentials_file=path)
    assert (result["created"], result["existing"]) == (27, 3)
    credentials = by_resident(json.loads(path.read_text(encoding="utf-8")))
    assert credentials["R001"]["email"] == ALIAS
    assert credentials["R001"]["password"] is None
    assert credentials["R002"]["password"] == PASSWORD
    assert credentials["R003"]["password"] is None
    assert credentials["R004"]["password"] == PASSWORD
    assert all(row in snapshot(database_url)["app_users"] for row in before["app_users"])


def test_failed_credential_export_rolls_back_new_logins(database_url, tmp_path, monkeypatch):
    def fail(*_args):
        raise OSError("failed to save credentials")

    monkeypatch.setattr("mass_assistant.demo_logins._write_credentials", fail)
    before = snapshot(database_url)
    with pytest.raises(OSError, match="failed to save credentials"):
        seed_demo_logins(database_url=database_url, credentials_file=tmp_path / "demo-users.json")
    assert snapshot(database_url) == before


@pytest.mark.parametrize("password,error", [
    (None, DemoPasswordRequired),
    ("", DemoPasswordRequired),
    ("too short", ValueError),
    ("x" * 1025, ValueError),
])
def test_missing_or_invalid_password_creates_no_partial_accounts(database_url, password, error):
    before = snapshot(database_url)
    with pytest.raises(error) as failure:
        seed_demo_logins(password, database_url)
    if error is ValueError:
        assert not isinstance(failure.value, DemoPasswordRequired)
    assert snapshot(database_url) == before


def test_fixture_email_bound_to_another_resident_is_rejected_atomically(database_url):
    create_user("jordan.rivera@example.test", EXISTING_PASSWORD, "R002", database_url)
    before = snapshot(database_url)
    with pytest.raises(ValueError):
        seed_demo_logins(PASSWORD, database_url)
    assert snapshot(database_url) == before


def test_late_insert_failure_rolls_back_every_new_login(database_url):
    with connect(database_url) as connection:
        connection.execute("ALTER TABLE app_users ADD CONSTRAINT reject_last_demo_account CHECK (resident_id <> 'R030')")
    before = snapshot(database_url)
    with pytest.raises(psycopg.Error):
        seed_demo_logins(PASSWORD, database_url)
    assert snapshot(database_url) == before


@pytest.mark.parametrize("mismatch", [
    "name", "email", "license_owner", "license_number", "missing_resident",
    "extra_resident", "schema_version", "metadata",
])
def test_seed_refuses_noncanonical_demo_data_without_writing(database_url, mismatch):
    mutations = {
        "name": ("UPDATE residents SET full_name='Different fixture identity' WHERE resident_id='R030'",),
        "email": ("UPDATE residents SET email='other@example.test' WHERE resident_id='R030'",),
        "license_owner": ("UPDATE licenses SET resident_id='R001' WHERE license_id='LIC1030'",),
        "license_number": ("UPDATE licenses SET license_number='OTHER-DEMO-1030' WHERE license_id='LIC1030'",),
        "missing_resident": (
            "DELETE FROM licenses WHERE resident_id='R030'", "DELETE FROM residents WHERE resident_id='R030'",
        ),
        "extra_resident": (
            "INSERT INTO residents VALUES ('R031','Extra synthetic resident','1990-01-01','Synthetic address','extra@example.test')",
        ),
        "schema_version": ("UPDATE schema_migrations SET version=999",),
        "metadata": ("DELETE FROM demo_metadata WHERE key='demo_date'",),
    }
    with connect(database_url) as connection:
        for statement in mutations[mismatch]:
            connection.execute(statement)
    before = snapshot(database_url)
    with pytest.raises(ValueError):
        seed_demo_logins(PASSWORD, database_url)
    assert snapshot(database_url) == before


def test_seed_does_not_initialize_an_empty_database_schema(empty_database_url):
    with pytest.raises((ValueError, psycopg.Error)):
        seed_demo_logins(PASSWORD, empty_database_url)
    with connect(empty_database_url) as connection:
        assert not connection.execute("SELECT tablename FROM pg_tables WHERE schemaname=current_schema()").fetchall()


def test_reference_uses_current_progress_and_frozen_demo_policy_without_side_effects(database_url):
    initial = seed_demo_logins(PASSWORD, database_url)
    baseline = by_resident(initial)
    scenarios = Counter(account["scenario"] for account in initial["accounts"])
    assert len(scenarios) == 6 and set(scenarios.values()) == {5}
    assert all(baseline[f"R{number:03d}"]["eligible"] is (number in {1, 2}) for number in range(1, 7))
    with connect(database_url) as connection:
        connection.execute("UPDATE licenses SET expires_on='2031-11-05',version=2 WHERE license_id='LIC1001'")
        connection.execute("UPDATE holds SET resolved=1 WHERE license_id='LIC1003'")
        connection.execute(
            "INSERT INTO licenses VALUES ('LIC-EXTRA','R002','DEMO-MA-EXTRA','D','active','2026-11-05','online',1)"
        )
    before = snapshot(database_url)
    current = seed_demo_logins(database_url=database_url)
    assert snapshot(database_url) == before
    assert current["as_of"] == "2026-10-22"
    accounts = by_resident(current)
    assert accounts["R001"]["eligible"] is False and accounts["R001"]["blockers"]
    assert accounts["R001"]["scenario"] != baseline["R001"]["scenario"]
    assert accounts["R003"]["eligible"] is True and accounts["R003"]["blockers"] == []
    assert accounts["R003"]["scenario"] != baseline["R003"]["scenario"]
    assert accounts["R002"]["eligible"] is None
    assert set(accounts["R002"]["license_ids"]) == {"LIC-EXTRA", "LIC1002"}


def test_concurrent_seed_runs_create_each_login_once(database_url):
    start = threading.Barrier(2)

    def provision():
        start.wait(timeout=10)
        return seed_demo_logins(PASSWORD, database_url)

    with ThreadPoolExecutor(max_workers=2) as workers:
        futures = [workers.submit(provision) for _ in range(2)]
        results = [future.result(timeout=120) for future in futures]
    assert sorted(result["created"] for result in results) == [0, 30]
    assert sorted(result["existing"] for result in results) == [0, 30]
    with connect(database_url) as connection:
        users = connection.execute("SELECT email,resident_id,password_hash FROM app_users").fetchall()
    assert len(users) == len({row["email"] for row in users}) == len({row["resident_id"] for row in users}) == 30
    assert all(verify_password(PASSWORD, row["password_hash"]) for row in users)

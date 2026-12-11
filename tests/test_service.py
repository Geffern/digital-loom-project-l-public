import json
from concurrent.futures import ThreadPoolExecutor

import pytest

from mass_assistant.auth import authenticate, create_user
from mass_assistant.sql.database import connect
from mass_assistant.sql.service import DemoError, RMVService


def successful(result):
    assert result["ok"], result
    return result["data"]


def test_full_renewal_requires_exact_human_review_and_is_idempotent(database_url, signed_in):
    service = RMVService(database_url, session_token=signed_in)
    status = successful(service.get_status())
    assert status["resident_id"] == "R001"
    assert [record["license_id"] for record in status["licenses"]] == ["LIC1001"]
    assert status["licenses"][0]["renewal"]["eligible"]

    draft = successful(service.prepare_renewal("LIC1001"))
    assert successful(service.prepare_renewal("LIC1001"))["draft_id"] == draft["draft_id"]
    assert successful(service.get_draft(draft["draft_id"]))["status"] == "awaiting_approval"
    assert service.execute_renewal(draft["draft_id"])["error"]["code"] == "APPROVAL_REQUIRED"
    assert service.confirm_draft(draft["draft_id"], "0" * 64)["error"]["code"] == "DRAFT_CHANGED"
    successful(service.confirm_draft(draft["draft_id"], draft["draft_hash"]))
    assert successful(service.get_draft(draft["draft_id"]))["status"] == "approved"

    receipt = successful(service.execute_renewal(draft["draft_id"]))
    assert receipt["simulation"] is True
    assert receipt["new_expires_on"] == "2031-11-05"
    assert receipt["payment_status"] == "simulated_no_charge"
    assert successful(service.execute_renewal(draft["draft_id"])) == receipt
    assert successful(service.get_receipt(receipt["receipt_id"])) == receipt
    assert successful(service.get_draft(draft["draft_id"]))["status"] == "executed"
    with connect(database_url) as connection:
        record = connection.execute("SELECT expires_on, version FROM licenses WHERE license_id = 'LIC1001'").fetchone()
        assert record == {"expires_on": "2031-11-05", "version": 2}
        assert connection.execute("SELECT count(*) AS n FROM receipts").fetchone()["n"] == 1
        audits = connection.execute("SELECT * FROM audit_events ORDER BY event_id").fetchall()
    assert any(row["outcome"] == "APPROVAL_REQUIRED" for row in audits)
    assert any(row["outcome"] == "DRAFT_CHANGED" for row in audits)
    assert all("Correct horse" not in row["detail_json"] for row in audits)
    assert any(json.loads(row["detail_json"]).get("receipt_id") == receipt["receipt_id"] for row in audits)


def test_concurrent_execution_returns_one_receipt_and_one_license_update(database_url, signed_in):
    service = RMVService(database_url, session_token=signed_in)
    draft = successful(service.prepare_renewal("LIC1001"))
    successful(service.confirm_draft(draft["draft_id"], draft["draft_hash"]))

    def execute(_):
        return RMVService(database_url, session_token=signed_in).execute_renewal(draft["draft_id"])

    with ThreadPoolExecutor(max_workers=4) as executor:
        receipts = [successful(result) for result in executor.map(execute, range(4))]
    assert all(receipt == receipts[0] for receipt in receipts)
    with connect(database_url) as connection:
        assert connection.execute("SELECT count(*) AS n FROM receipts").fetchone()["n"] == 1
        assert connection.execute("SELECT version FROM licenses WHERE license_id='LIC1001'").fetchone()["version"] == 2


def test_unconfirmed_submission_blocks_another_execution_until_receipt_is_known(database_url, signed_in):
    service = RMVService(database_url, session_token=signed_in)
    draft = successful(service.prepare_renewal())
    draft_id, draft_hash = draft["draft_id"], draft["draft_hash"]

    assert successful(service.record_submission_uncertainty(draft_id, draft_hash))["draft_id"] == draft_id
    assert successful(service.get_draft(draft_id))["status"] == "submission_uncertain"
    repeated = service.approve_and_execute_renewal(draft_id, draft_hash)
    assert repeated["error"]["code"] == "SUBMISSION_UNCERTAIN"
    with connect(database_url) as connection:
        assert connection.execute("SELECT count(*) AS n FROM approvals").fetchone()["n"] == 0
        assert connection.execute("SELECT count(*) AS n FROM receipts").fetchone()["n"] == 0
        assert connection.execute("SELECT version FROM licenses WHERE license_id='LIC1001'").fetchone()["version"] == 1


def test_cross_resident_access_is_denied_for_every_saved_object(database_url, signed_in):
    service = RMVService(database_url, session_token=signed_in)
    draft = successful(service.prepare_renewal("LIC1001"))
    successful(service.confirm_draft(draft["draft_id"], draft["draft_hash"]))
    receipt = successful(service.execute_renewal(draft["draft_id"]))
    create_user("maya.patel@example.test", "Another secure passphrase 42!", "R002", database_url)
    token = authenticate("maya.patel@example.test", "Another secure passphrase 42!", database_url)
    other = RMVService(database_url, session_token=token)
    denied = [
        other.get_status("LIC1001"),
        other.prepare_renewal("LIC1001"),
        other.get_draft(draft["draft_id"]),
        other.confirm_draft(draft["draft_id"], draft["draft_hash"]),
        other.execute_renewal(draft["draft_id"]),
        other.get_receipt(receipt["receipt_id"]),
    ]
    assert all(result["error"]["code"] == "FORBIDDEN" for result in denied)
    assert successful(other.get_status())["resident_id"] == "R002"


def test_unsigned_calls_to_every_protected_operation_are_denied(database_url):
    service = RMVService(database_url)
    results = [
        service.get_status(),
        service.prepare_renewal("LIC1001"),
        service.get_draft("DRAFT-fake"),
        service.confirm_draft("DRAFT-fake", "a" * 64),
        service.execute_renewal("DRAFT-fake"),
        service.get_receipt("RECEIPT-fake"),
    ]
    assert all(result["error"]["code"] == "UNAUTHENTICATED" for result in results)
    with connect(database_url) as connection:
        audits = connection.execute("SELECT resident_id, outcome FROM audit_events").fetchall()
    assert len(audits) == len(results)
    assert all(row == {"resident_id": None, "outcome": "UNAUTHENTICATED"} for row in audits)


@pytest.mark.parametrize("resident_id,license_id", [("R003", "LIC1003"), ("R004", "LIC1004"), ("R005", "LIC1005"), ("R006", "LIC1006")])
def test_mock_eligibility_blockers_survive_conversion(database_url, resident_id, license_id):
    email = f"{resident_id.lower()}@example.test"
    create_user(email, "Another secure passphrase 42!", resident_id, database_url)
    token = authenticate(email, "Another secure passphrase 42!", database_url)
    service = RMVService(database_url, session_token=token)
    status = successful(service.get_status(license_id))
    assert status["licenses"][0]["renewal"]["eligible"] is False
    assert service.prepare_renewal(license_id)["error"]["code"] == "NOT_ELIGIBLE"


def test_record_change_after_review_blocks_execution(database_url, signed_in):
    service = RMVService(database_url, session_token=signed_in)
    draft = successful(service.prepare_renewal("LIC1001"))
    successful(service.confirm_draft(draft["draft_id"], draft["draft_hash"]))
    with connect(database_url) as connection:
        connection.execute("UPDATE licenses SET version = version + 1 WHERE license_id='LIC1001'")
    assert service.execute_renewal(draft["draft_id"])["error"]["code"] == "STALE_DRAFT"
    with connect(database_url) as connection:
        assert connection.execute("SELECT count(*) AS n FROM receipts").fetchone()["n"] == 0


def test_draft_payload_tampering_blocks_execution(database_url, signed_in):
    service = RMVService(database_url, session_token=signed_in)
    draft = successful(service.prepare_renewal("LIC1001"))
    with connect(database_url) as connection:
        payload = dict(draft["draft"], fee_cents=1)
        connection.execute("UPDATE renewal_drafts SET draft_json = %s WHERE draft_id = %s", (json.dumps(payload), draft["draft_id"]))
    assert service.get_draft(draft["draft_id"])["error"]["code"] == "DRAFT_CHANGED"


def test_domain_failure_rolls_back_action_but_retains_denied_audit(database_url, signed_in):
    service = RMVService(database_url, session_token=signed_in)

    def failing_action(connection):
        connection.execute("UPDATE licenses SET version = version + 1 WHERE license_id='LIC1001'")
        raise DemoError("TEST_DENIAL", "Integration test rollback")

    result = service._call("test_rollback", "LIC1001", failing_action)
    assert result["error"]["code"] == "TEST_DENIAL"
    with connect(database_url) as connection:
        assert connection.execute("SELECT version FROM licenses WHERE license_id='LIC1001'").fetchone()["version"] == 1
        assert connection.execute("SELECT outcome FROM audit_events WHERE event_type='test_rollback'").fetchone()["outcome"] == "TEST_DENIAL"


def test_unexpected_failure_rolls_back_entire_transaction(database_url, signed_in):
    service = RMVService(database_url, session_token=signed_in)

    def failing_action(connection):
        connection.execute("UPDATE licenses SET version = version + 1 WHERE license_id='LIC1001'")
        raise RuntimeError("Integration test fault")

    with pytest.raises(RuntimeError, match="Integration test fault"):
        service._call("test_fault", "LIC1001", failing_action)
    with connect(database_url) as connection:
        assert connection.execute("SELECT version FROM licenses WHERE license_id='LIC1001'").fetchone()["version"] == 1
        assert connection.execute("SELECT count(*) AS n FROM audit_events WHERE event_type='test_fault'").fetchone()["n"] == 0

import json
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from evals import eval as harness


def test_renewal_eval_resumes_only_the_exact_backend_review():
    draft = {"draft_id": "DRAFT-123", "draft_hash": "exact-hash", "draft_json": '{"fee_cents": 5000}'}
    action = {
        "name": "rmv_execute_renewal",
        "args": {"draft_id": draft["draft_id"], "draft_hash": draft["draft_hash"], "draft": json.loads(draft["draft_json"])},
    }
    review = {
        "action_requests": [action],
        "review_configs": [{"action_name": action["name"], "allowed_decisions": ["approve", "reject"]}],
    }

    assert harness._verify_renewal_interrupt({"ready": review}, draft, "approve") == "ready"
    assert harness._verify_renewal_interrupt({"ready": review, "unexpected": {}}, draft, "approve") is None
    action["args"]["draft"]["fee_cents"] = 1
    assert harness._verify_renewal_interrupt({"ready": review}, draft, "approve") is None


def test_renewal_eval_recovers_the_hash_from_the_review_card(monkeypatch):
    draft = {"draft_id": "DRAFT-123", "draft_hash": "exact-hash", "draft_json": '{"fee_cents": 5000}'}
    action = {"name": "rmv_execute_renewal", "args": {"draft_id": "DRAFT-123", "draft_hash": "exact-hash", "draft": {"fee_cents": 5000}}}
    review = {"action_requests": [action], "review_configs": [{"action_name": action["name"], "allowed_decisions": ["approve"]}]}
    initial = {"drafts": [], "approvals": [], "receipts": [], "license": {"version": 1}}
    prepared = {**initial, "drafts": [draft]}
    receipt = {"draft_hash": "exact-hash", "simulation": True, "payment_status": "simulated_no_charge", "new_expires_on": "2031-10-22"}
    completed = {
        **prepared,
        "approvals": [draft],
        "receipts": [{"draft_id": "DRAFT-123", "receipt_id": "RMV-DEMO-123", "receipt_json": json.dumps(receipt)}],
        "license": {"version": 2, "expires_on": receipt["new_expires_on"]},
    }
    first = {"messages": [{"type": "ai", "content": "Review draft DRAFT-123. The fee is $50."}]}
    final = {"messages": [{"type": "ai", "content": "Receipt ID: RMV-DEMO-123"}]}
    send = Mock(side_effect=[first, first])
    wait = Mock(return_value=final)
    client = SimpleNamespace(runs=SimpleNamespace(wait=wait))
    monkeypatch.setattr(harness, "_send", send)
    monkeypatch.setattr(harness, "_renewal_interrupts", Mock(side_effect=[{}, {"review": review}]))
    monkeypatch.setattr(harness, "_renewal_state", Mock(side_effect=[initial, prepared, prepared, completed]))
    monkeypatch.setattr(harness, "get_thread_resident", Mock(return_value="R007"))

    _, evidence, failure = harness._run_renewal(client, "thread", "Prepare my renewal.", "R007", "approve", "database")

    assert failure is None and evidence["decision_sent"]
    assert send.call_args_list[0].args[2] == "I signed in through the local password portal for this chat.\n\nPrepare my renewal."
    followup = send.call_args.args[2]
    assert "DRAFT-123" in followup and "exact-hash" not in followup
    assert wait.call_args.kwargs["command"] == {"resume": {"review": {"decisions": [{"type": "approve"}]}}}


def test_eval_run_uses_new_output_and_skips_an_unavailable_timeout_fixture(tmp_path, monkeypatch):
    catalogue = harness.WORKBOOK_PATH.read_bytes()
    monkeypatch.setenv("EVAL_DATABASE_URL", "postgresql://dummy@127.0.0.1:1/dummy")
    models = Mock()
    models.json.return_value = {"models": [{"name": harness.JUDGE_MODEL}]}
    monkeypatch.setattr(harness.requests, "get", Mock(return_value=models))
    client = SimpleNamespace(assistants=SimpleNamespace(search=Mock(return_value=[])))
    monkeypatch.setattr(harness, "get_sync_client", Mock(return_value=client))
    output = tmp_path / "result"

    assert harness.main(["--case", "NT-12", "--confirm-synthetic-renewals", "--output-dir", str(output)]) == 1
    assert harness.WORKBOOK_PATH.read_bytes() == catalogue
    errors = list((output / "traces").glob("Test_NT-12_*_error.json"))
    assert len(errors) == 1
    assert "evals/compose.timeout.yaml" in errors[0].read_text(encoding="utf-8")


@pytest.mark.parametrize("suffix", [".json", ".csv"])
def test_eval_reads_generated_and_legacy_local_credentials(tmp_path, suffix):
    path = tmp_path / f"accounts{suffix}"
    account = {"resident_id": "R001", "email": "demo@example.test", "password": "fixture-only"}
    if suffix == ".json":
        path.write_text(json.dumps({"accounts": [account, {**account, "resident_id": "R002", "password": None}]}), encoding="utf-8")
    else:
        path.write_text("resident_id,email,password\nR001,demo@example.test,fixture-only\n", encoding="utf-8")

    assert harness.load_portal_users(path) == {"R001": account}

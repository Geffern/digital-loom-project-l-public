import hashlib
import json
from datetime import date
from uuid import uuid4

from mass_assistant.auth import resolve_resident

from .database import connect
from .eligibility import renewal_eligibility


def canonical_json(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def digest(value):
    return hashlib.sha256(canonical_json(value).encode()).hexdigest()


class DemoError(Exception):
    def __init__(self, code, message):
        self.code, self.message = code, message


class RMVService:
    def __init__(self, database_url=None, *, session_token=None, thread_id=None):
        self.database_url = database_url
        self.session_token = session_token
        self.thread_id = thread_id
        self.resident_id = None

    def _call(self, event, entity_id, action):
        connection = connect(self.database_url)
        try:
            # Preserve the demo's serialized review/execution semantics across
            # processes. The lock is transaction-scoped and schema-specific.
            connection.execute("SELECT pg_advisory_xact_lock(hashtext(current_schema()), 74101)")
            metadata = {row["key"]: row["value"] for row in connection.execute("SELECT key, value FROM demo_metadata")}
            self._metadata = metadata
            self._today = date.fromisoformat(metadata["demo_date"])
            self._timestamp = metadata["demo_date"] + "T12:00:00Z"
            connection.execute("SAVEPOINT operation")
            try:
                # Revalidate every operation, including after expiry or logout.
                self.resident_id = resolve_resident(
                    connection, session_token=self.session_token, thread_id=self.thread_id
                )
                if self.resident_id is None:
                    raise DemoError("UNAUTHENTICATED", "Sign in through the local password portal. Enter passwords only in that portal, never in chat.")
                data = action(connection)
                result = {"ok": True, "data": data, "error": None, "demo": True}
                outcome = "success"
            except DemoError as error:
                connection.execute("ROLLBACK TO operation")
                result = {"ok": False, "data": None, "error": {"code": error.code, "message": error.message}, "demo": True}
                outcome = error.code
            connection.execute("RELEASE operation")
            details = {"simulation": True}
            if result["ok"]:
                details.update({key: result["data"][key] for key in ("draft_id", "draft_hash", "receipt_id", "approval_id") if key in result["data"]})
            connection.execute(
                "INSERT INTO audit_events (resident_id,event_type,entity_id,outcome,detail_json,created_at) VALUES (%s,%s,%s,%s,%s,%s)",
                (self.resident_id if isinstance(self.resident_id, str) else None, event,
                 entity_id if isinstance(entity_id, str) else None, outcome, canonical_json(details), self._timestamp),
            )
            connection.commit()
            return result
        except BaseException:
            connection.rollback()
            raise
        finally:
            connection.close()

    @staticmethod
    def _identifier(value, name):
        if not isinstance(value, str) or not value.strip() or len(value) > 128:
            raise DemoError("INVALID_INPUT", f"{name} must be a non-empty string of at most 128 characters.")

    def _license(self, connection, license_id):
        self._identifier(license_id, "license_id")
        row = connection.execute(
            "SELECT l.*, r.full_name, r.mailing_address FROM licenses l JOIN residents r USING(resident_id) WHERE license_id = %s",
            (license_id,),
        ).fetchone()
        if not row:
            raise DemoError("NOT_FOUND", "Mock license was not found.")
        if row["resident_id"] != self.resident_id:
            raise DemoError("FORBIDDEN", "This mock license belongs to a different signed-in resident.")
        return dict(row)

    def _eligibility(self, connection, record):
        hold_reasons = [row["reason"] for row in connection.execute(
            "SELECT reason FROM holds WHERE license_id = %s AND resolved = 0 ORDER BY hold_id", (record["license_id"],)
        )]
        return renewal_eligibility(record, self._metadata, hold_reasons)

    def _snapshot(self, record, delivery_method):
        base = max(date.fromisoformat(record["expires_on"]), self._today)
        try:
            renewed = base.replace(year=base.year + int(self._metadata["renewal_years"]))
        except ValueError:  # Leap-day expiry in a non-leap year.
            renewed = base.replace(year=base.year + int(self._metadata["renewal_years"]), day=28)
        return {
            "simulation": True, "action": "renew_license", "as_of": self._today.isoformat(),
            "resident_id": self.resident_id, "full_name": record["full_name"],
            "license_id": record["license_id"], "license_number": record["license_number"],
            "license_version": record["version"], "mailing_address": record["mailing_address"],
            "delivery_method": delivery_method, "old_expires_on": record["expires_on"],
            "new_expires_on": renewed.isoformat(), "fee_cents": int(self._metadata["renewal_fee_cents"]),
            "currency": self._metadata["currency"],
        }

    def _draft(self, connection, draft_id):
        self._identifier(draft_id, "draft_id")
        row = connection.execute("SELECT * FROM renewal_drafts WHERE draft_id = %s", (draft_id,)).fetchone()
        if not row:
            raise DemoError("NOT_FOUND", "Mock renewal draft was not found.")
        if row["resident_id"] != self.resident_id:
            raise DemoError("FORBIDDEN", "This draft belongs to another signed-in resident.")
        self._license(connection, row["license_id"])
        row = dict(row)
        row["draft"] = json.loads(row["draft_json"])
        if digest(row["draft"]) != row["draft_hash"]:
            raise DemoError("DRAFT_CHANGED", "Saved draft content no longer matches its review hash; prepare a new draft.")
        return row

    def _current_draft(self, connection, row):
        record = self._license(connection, row["license_id"])
        if record["version"] != row["license_version"] or digest(self._snapshot(record, row["draft"]["delivery_method"])) != row["draft_hash"]:
            raise DemoError("STALE_DRAFT", "The record or mock policy changed after preparation. Prepare and review a new draft.")
        eligibility = self._eligibility(connection, record)
        if not eligibility["eligible"]:
            raise DemoError("NOT_ELIGIBLE", " ".join(eligibility["reasons"]))
        return record

    def get_status(self, license_id=None):
        def action(connection):
            if license_id is None:
                ids = [row["license_id"] for row in connection.execute("SELECT license_id FROM licenses WHERE resident_id = %s ORDER BY license_id", (self.resident_id,))]
            else:
                ids = [license_id]
            records = []
            for identifier in ids:
                record = self._license(connection, identifier)
                records.append({**record, "renewal": self._eligibility(connection, record)})
            return {"as_of": self._today.isoformat(), "resident_id": self.resident_id, "licenses": records, "policy": "Fictional demo rules; not official RMV guidance."}
        return self._call("get_status", license_id, action)

    def prepare_renewal(self, license_id=None, delivery_method="mail"):
        def action(connection):
            if delivery_method != "mail":
                raise DemoError("INVALID_INPUT", "This demo supports mail delivery only.")
            selected_license_id = license_id
            if selected_license_id is None:
                # Identity was authenticated by _call before this transaction's
                # action runs. Select only that resident's actual stored record.
                licenses = connection.execute(
                    "SELECT license_id FROM licenses WHERE resident_id = %s ORDER BY license_id LIMIT 2",
                    (self.resident_id,),
                ).fetchall()
                if not licenses:
                    raise DemoError("NOT_FOUND", "No mock license is linked to the signed-in resident.")
                if len(licenses) != 1:
                    raise DemoError(
                        "LICENSE_SELECTION_REQUIRED",
                        "Multiple mock licenses belong to this account. A trusted operator must select the intended license before preparing a renewal.",
                    )
                selected_license_id = licenses[0]["license_id"]
            record = self._license(connection, selected_license_id)
            eligibility = self._eligibility(connection, record)
            if not eligibility["eligible"]:
                raise DemoError("NOT_ELIGIBLE", " ".join(eligibility["reasons"]))
            draft = self._snapshot(record, delivery_method)
            draft_hash = digest(draft)
            existing = connection.execute(
                """SELECT d.draft_id FROM renewal_drafts d
                WHERE d.resident_id = %s AND d.license_id = %s AND d.draft_hash = %s
                  AND NOT EXISTS (
                      SELECT 1 FROM audit_events a WHERE a.entity_id = d.draft_id
                        AND a.event_type = 'reject_renewal' AND a.outcome = 'success'
                  )
                ORDER BY d.created_at, d.draft_id LIMIT 1""",
                (self.resident_id, selected_license_id, draft_hash),
            ).fetchone()
            draft_id = existing["draft_id"] if existing else "DRAFT-" + uuid4().hex[:12]
            if not existing:
                connection.execute(
                    "INSERT INTO renewal_drafts VALUES (%s,%s,%s,%s,%s,%s,%s)",
                    (draft_id, self.resident_id, selected_license_id, canonical_json(draft), draft_hash, record["version"], self._timestamp),
                )
            return {"draft_id": draft_id, "draft_hash": draft_hash, "draft": draft, "next_step": "Review this saved draft in the chat and choose Approve or Reject when prompted."}
        return self._call("prepare_renewal", license_id, action)

    def _check_reviewed_hash(self, row, draft_hash):
        self._identifier(draft_hash, "draft_hash")
        if draft_hash != row["draft_hash"]:
            raise DemoError("DRAFT_CHANGED", "The reviewed hash differs from the saved draft.")

    def _draft_cancelled(self, connection, draft_id):
        return connection.execute(
            """SELECT 1 FROM audit_events
            WHERE event_type = 'reject_renewal' AND entity_id = %s AND outcome = 'success'
            LIMIT 1""",
            (draft_id,),
        ).fetchone() is not None

    def _submission_uncertain(self, connection, draft_id):
        return connection.execute(
            """SELECT 1 FROM audit_events
            WHERE event_type = 'renewal_submission_uncertain' AND entity_id = %s AND outcome = 'success'
            LIMIT 1""",
            (draft_id,),
        ).fetchone() is not None

    def get_draft(self, draft_id, *, draft_hash=None, check_current=False):
        def action(connection):
            row = self._draft(connection, draft_id)
            if draft_hash is not None:
                self._check_reviewed_hash(row, draft_hash)
            receipt = connection.execute("SELECT receipt_id FROM receipts WHERE draft_id = %s", (draft_id,)).fetchone()
            approval = connection.execute("SELECT 1 FROM approvals WHERE draft_id = %s AND draft_hash = %s", (draft_id, row["draft_hash"])).fetchone()
            if receipt:
                status = "executed"
            elif self._draft_cancelled(connection, draft_id):
                status = "cancelled"
            elif self._submission_uncertain(connection, draft_id):
                status = "submission_uncertain"
            elif approval:
                status = "approved"
            else:
                status = "awaiting_approval"
            if check_current and status in {"approved", "awaiting_approval"}:
                self._current_draft(connection, row)
            return {"draft_id": draft_id, "draft_hash": row["draft_hash"], "draft": row["draft"], "status": status, "receipt_id": receipt["receipt_id"] if receipt else None}
        return self._call("get_draft", draft_id, action)

    def _record_confirmation(self, connection, row):
        draft_id, draft_hash = row["draft_id"], row["draft_hash"]
        if self._draft_cancelled(connection, draft_id):
            raise DemoError("CANCELLED_DRAFT", "This proposal was rejected. Prepare a new draft for review.")
        existing = connection.execute("SELECT * FROM approvals WHERE draft_id = %s", (draft_id,)).fetchone()
        if existing and (existing["draft_hash"] != draft_hash or existing["resident_id"] != self.resident_id):
            raise DemoError("DRAFT_CHANGED", "A different approval exists for this draft.")
        approval_id = existing["approval_id"] if existing else "APPROVAL-" + uuid4().hex[:12]
        if not existing:
            connection.execute("INSERT INTO approvals VALUES (%s,%s,%s,%s,%s)", (approval_id, draft_id, self.resident_id, draft_hash, self._timestamp))
        return {"approval_id": approval_id, "draft_id": draft_id, "draft_hash": draft_hash, "approved": True}

    def confirm_draft(self, draft_id, draft_hash):
        """Record exact-draft confirmation for the human review CLI."""
        def action(connection):
            row = self._draft(connection, draft_id)
            self._check_reviewed_hash(row, draft_hash)
            receipt = connection.execute("SELECT 1 FROM receipts WHERE draft_id = %s", (draft_id,)).fetchone()
            if not receipt:
                self._current_draft(connection, row)
            return self._record_confirmation(connection, row)
        return self._call("confirm_draft", draft_id, action)

    def _execute_draft(self, connection, row):
        draft_id = row["draft_id"]
        if self._draft_cancelled(connection, draft_id):
            raise DemoError("CANCELLED_DRAFT", "This proposal was rejected. Prepare a new draft for review.")
        approval = connection.execute("SELECT * FROM approvals WHERE draft_id = %s", (draft_id,)).fetchone()
        if not approval or approval["resident_id"] != self.resident_id or approval["draft_hash"] != row["draft_hash"]:
            raise DemoError("APPROVAL_REQUIRED", "The human must confirm this exact saved draft before execution.")
        existing = connection.execute("SELECT receipt_json FROM receipts WHERE draft_id = %s", (draft_id,)).fetchone()
        if existing:
            return json.loads(existing["receipt_json"])  # Exact same receipt on every retry.
        if self._submission_uncertain(connection, draft_id):
            raise DemoError("SUBMISSION_UNCERTAIN", "The prior submission is still unconfirmed. Check this saved draft again or ask the demo operator.")
        self._current_draft(connection, row)
        draft = row["draft"]
        receipt = {
            "receipt_id": "RMV-DEMO-" + uuid4().hex[:12], "draft_id": draft_id,
            "draft_hash": row["draft_hash"], "resident_id": self.resident_id,
            "full_name": draft["full_name"], "license_id": row["license_id"],
            "status": "simulated_renewal_complete", "new_expires_on": draft["new_expires_on"],
            "fee_cents": draft["fee_cents"], "currency": draft["currency"],
            "payment_status": "simulated_no_charge", "delivery_method": draft["delivery_method"],
            "mailing_address": draft["mailing_address"], "completed_at": self._timestamp,
            "simulation": True,
        }
        updated = connection.execute(
            "UPDATE licenses SET expires_on = %s, version = version + 1 WHERE license_id = %s AND resident_id = %s AND version = %s",
            (draft["new_expires_on"], row["license_id"], self.resident_id, row["license_version"]),
        )
        if updated.rowcount != 1:
            raise DemoError("STALE_DRAFT", "The mock license changed. Prepare and review again.")
        connection.execute("INSERT INTO receipts VALUES (%s,%s,%s,%s,%s,%s)", (receipt["receipt_id"], draft_id, self.resident_id, row["license_id"], canonical_json(receipt), self._timestamp))
        return receipt

    def execute_renewal(self, draft_id):
        def action(connection):
            row = self._draft(connection, draft_id)
            return self._execute_draft(connection, row)
        return self._call("execute_renewal", draft_id, action)

    def approve_and_execute_renewal(self, draft_id, draft_hash):
        """Atomically record and apply the exact proposal after a trusted UI approval."""
        def action(connection):
            row = self._draft(connection, draft_id)
            self._check_reviewed_hash(row, draft_hash)
            self._record_confirmation(connection, row)
            return self._execute_draft(connection, row)
        return self._call("approve_and_execute_renewal", draft_id, action)

    def record_submission_uncertainty(self, draft_id, draft_hash):
        """Audit an unconfirmed response without attempting another renewal."""
        def action(connection):
            row = self._draft(connection, draft_id)
            self._check_reviewed_hash(row, draft_hash)
            return {"draft_id": draft_id, "draft_hash": draft_hash}
        return self._call("renewal_submission_uncertain", draft_id, action)

    def reject_renewal(self, draft_id, draft_hash):
        """Keep a durable cancellation in the audit log after a trusted UI rejection."""
        def action(connection):
            row = self._draft(connection, draft_id)
            self._check_reviewed_hash(row, draft_hash)
            if connection.execute("SELECT 1 FROM receipts WHERE draft_id = %s", (draft_id,)).fetchone():
                raise DemoError("ALREADY_EXECUTED", "This draft already has a simulated renewal receipt.")
            return {"draft_id": draft_id, "draft_hash": draft_hash, "status": "cancelled"}
        return self._call("reject_renewal", draft_id, action)

    def get_receipt(self, receipt_id):
        def action(connection):
            self._identifier(receipt_id, "receipt_id")
            row = connection.execute("SELECT * FROM receipts WHERE receipt_id = %s", (receipt_id,)).fetchone()
            if not row:
                raise DemoError("NOT_FOUND", "Mock receipt was not found.")
            if row["resident_id"] != self.resident_id:
                raise DemoError("FORBIDDEN", "This receipt belongs to another signed-in resident.")
            self._license(connection, row["license_id"])
            return json.loads(row["receipt_json"])
        return self._call("get_receipt", receipt_id, action)

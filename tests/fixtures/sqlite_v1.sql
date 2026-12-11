-- Project L: local, synthetic RMV demonstration data only.
-- Renewal rules and fees in this project are mock product behavior, not RMV law.
-- Enable foreign_keys on EVERY application connection, not just during setup.
PRAGMA foreign_keys = ON;

CREATE TABLE schema_migrations (
    version INTEGER PRIMARY KEY,
    applied_at TEXT NOT NULL
);

CREATE TABLE demo_metadata (
    key TEXT PRIMARY KEY NOT NULL,
    value TEXT NOT NULL
);

CREATE TABLE residents (
    resident_id TEXT PRIMARY KEY NOT NULL,
    full_name TEXT NOT NULL,
    date_of_birth TEXT NOT NULL,
    mailing_address TEXT NOT NULL,
    email TEXT NOT NULL
);

CREATE TABLE licenses (
    license_id TEXT PRIMARY KEY NOT NULL,
    resident_id TEXT NOT NULL REFERENCES residents(resident_id),
    license_number TEXT UNIQUE NOT NULL,
    license_class TEXT NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('active', 'suspended')),
    expires_on TEXT NOT NULL,
    renewal_channel TEXT NOT NULL CHECK (renewal_channel IN ('online', 'in_person')),
    version INTEGER NOT NULL DEFAULT 1 CHECK (version >= 1)
);

CREATE TABLE holds (
    hold_id TEXT PRIMARY KEY NOT NULL,
    license_id TEXT NOT NULL REFERENCES licenses(license_id),
    reason TEXT NOT NULL,
    resolved INTEGER NOT NULL DEFAULT 0 CHECK (resolved IN (0, 1))
);

-- Exact review payloads are retained with their SHA-256 hash and record version.
CREATE TABLE renewal_drafts (
    draft_id TEXT PRIMARY KEY NOT NULL,
    resident_id TEXT NOT NULL REFERENCES residents(resident_id),
    license_id TEXT NOT NULL REFERENCES licenses(license_id),
    draft_json TEXT NOT NULL,
    draft_hash TEXT NOT NULL,
    license_version INTEGER NOT NULL CHECK (license_version >= 1),
    created_at TEXT NOT NULL
);

-- One human approval for one exact saved draft; no model-generated approvals.
CREATE TABLE approvals (
    approval_id TEXT PRIMARY KEY NOT NULL,
    draft_id TEXT NOT NULL UNIQUE REFERENCES renewal_drafts(draft_id),
    resident_id TEXT NOT NULL REFERENCES residents(resident_id),
    draft_hash TEXT NOT NULL,
    approved_at TEXT NOT NULL
);

-- UNIQUE draft_id is the durable idempotency constraint for execution retries.
CREATE TABLE receipts (
    receipt_id TEXT PRIMARY KEY NOT NULL,
    draft_id TEXT NOT NULL UNIQUE REFERENCES renewal_drafts(draft_id),
    resident_id TEXT NOT NULL REFERENCES residents(resident_id),
    license_id TEXT NOT NULL REFERENCES licenses(license_id),
    receipt_json TEXT NOT NULL,
    created_at TEXT NOT NULL
);

-- resident_id may be null when recording an unauthenticated attempt.
CREATE TABLE audit_events (
    event_id INTEGER PRIMARY KEY AUTOINCREMENT,
    resident_id TEXT,
    event_type TEXT NOT NULL,
    entity_id TEXT,
    outcome TEXT NOT NULL,
    detail_json TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE INDEX licenses_resident_idx ON licenses(resident_id);
CREATE INDEX holds_license_resolved_idx ON holds(license_id, resolved);
CREATE INDEX renewal_drafts_resident_idx ON renewal_drafts(resident_id, created_at);
CREATE INDEX renewal_drafts_license_idx ON renewal_drafts(license_id);
CREATE INDEX receipts_resident_idx ON receipts(resident_id, created_at);
CREATE INDEX audit_events_resident_idx ON audit_events(resident_id, event_id);
CREATE INDEX audit_events_entity_idx ON audit_events(entity_id, event_id);

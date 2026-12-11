-- Every person, address, license and scenario below is fictional.
-- Freeze demo_date for repeatable screenshots; never infer real eligibility
-- from these mock rules. Fees, windows and license duration are demo settings.
INSERT INTO demo_metadata (key, value) VALUES
    ('demo_date', '2026-10-22'),
    ('currency', 'USD'),
    ('renewal_fee_cents', '5000'),
    ('renewal_years', '5'),
    ('renewal_window_days', '180'),
    ('expired_grace_days', '365');

INSERT INTO residents
    (resident_id, full_name, date_of_birth, mailing_address, email)
VALUES
    ('R001', 'Jordan Rivera', '1991-04-12',
     '101 Demo Maple Lane, Exampleville, MA 00000', 'jordan.rivera@example.test'),
    ('R002', 'Maya Patel', '1987-08-24',
     '202 Demo Cedar Street, Exampleville, MA 00000', 'maya.patel@example.test'),
    ('R003', 'Theo Bennett', '1995-02-09',
     '303 Demo Oak Road, Exampleville, MA 00000', 'theo.bennett@example.test'),
    ('R004', 'Elena Park', '1983-11-18',
     '404 Demo Birch Avenue, Exampleville, MA 00000', 'elena.park@example.test'),
    ('R005', 'Sam Chen', '1993-06-03',
     '505 Demo Willow Court, Exampleville, MA 00000', 'sam.chen@example.test'),
    ('R006', 'Avery Morgan', '1989-09-27',
     '606 Demo Elm Place, Exampleville, MA 00000', 'avery.morgan@example.test');

-- R001: happy path. R002: recently expired but within the mock grace period.
-- R003: unresolved review hold. R004: too early under the mock renewal window.
-- R005: in-person channel. R006: suspended record.
INSERT INTO licenses
    (license_id, resident_id, license_number, license_class, status,
     expires_on, renewal_channel, version)
VALUES
    ('LIC1001', 'R001', 'DEMO-MA-1001', 'D', 'active', '2026-11-05', 'online', 1),
    ('LIC1002', 'R002', 'DEMO-MA-1002', 'D', 'active', '2026-09-15', 'online', 1),
    ('LIC1003', 'R003', 'DEMO-MA-1003', 'D', 'active', '2026-11-20', 'online', 1),
    ('LIC1004', 'R004', 'DEMO-MA-1004', 'D', 'active', '2028-01-10', 'online', 1),
    ('LIC1005', 'R005', 'DEMO-MA-1005', 'D', 'active', '2026-12-01', 'in_person', 1),
    ('LIC1006', 'R006', 'DEMO-MA-1006', 'D', 'suspended', '2026-11-30', 'online', 1);

INSERT INTO holds (hold_id, license_id, reason, resolved) VALUES
    ('HOLD1003', 'LIC1003', 'Mock document review must be completed before renewal.', 0);

-- Initialization adds R007-R030 from expand_demo.sql after these base fixtures.
-- Drafts, approvals, receipts and audit events start empty; application actions
-- are preserved when the operator explicitly expands an existing demo.

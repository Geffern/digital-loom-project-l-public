BEGIN;

UPDATE holds
SET reason = 'Mock unpaid parking obligation must be cleared before renewal.'
WHERE license_id = 'LIC1009' AND resolved = 0;

UPDATE licenses SET expires_on = '2026-11-18' WHERE license_id = 'LIC1008';
UPDATE licenses SET expires_on = '2027-01-15' WHERE license_id = 'LIC1014';

COMMIT;

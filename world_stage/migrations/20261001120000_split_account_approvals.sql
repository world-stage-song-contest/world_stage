BEGIN;

ALTER TABLE account ADD COLUMN submission_approved boolean NOT NULL DEFAULT false;

UPDATE account SET submission_approved = true WHERE approved;

COMMIT;

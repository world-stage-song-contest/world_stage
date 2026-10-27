BEGIN;

ALTER TABLE account_role
    ADD COLUMN can_view_early_results boolean NOT NULL DEFAULT false;

UPDATE account_role SET can_view_early_results = can_view_restricted;

COMMIT;

BEGIN;

ALTER TABLE national_final
    ADD COLUMN metadata jsonb NOT NULL DEFAULT '{}'::jsonb;

ALTER TABLE national_final_song ADD COLUMN postcard_url text;

COMMIT;

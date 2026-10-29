BEGIN;

LOCK TABLE song_data IN SHARE ROW EXCLUSIVE MODE;

WITH RECURSIVE revision_times AS (
    SELECT id, created_at
    FROM song_data
    WHERE previous_revision_id IS NULL

    UNION ALL

    SELECT data.id,
           GREATEST(data.created_at, previous.created_at + INTERVAL '1 microsecond')
    FROM song_data AS data
    JOIN revision_times AS previous ON previous.id = data.previous_revision_id
)
UPDATE song_data AS data
SET created_at = revision_times.created_at
FROM revision_times
WHERE data.id = revision_times.id
  AND data.created_at IS DISTINCT FROM revision_times.created_at;

CREATE OR REPLACE FUNCTION set_song_data_entry_tuple()
RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
    previous_created_at timestamptz;
BEGIN
    IF NEW.song_id IS NOT NULL THEN
        SELECT country_id, year_id, entry_number
        INTO NEW.country_id, NEW.year_id, NEW.entry_number
        FROM song WHERE id = NEW.song_id
        FOR UPDATE;

        IF NEW.previous_revision_id IS NULL THEN
            SELECT id INTO NEW.previous_revision_id
            FROM song_data
            WHERE song_id = NEW.song_id
               OR (
                   song_id IS NULL
                   AND country_id = NEW.country_id
                   AND year_id = NEW.year_id
                   AND entry_number IS NOT DISTINCT FROM NEW.entry_number
               )
            ORDER BY created_at DESC, id DESC
            LIMIT 1;
        END IF;
    ELSIF NEW.previous_revision_id IS NULL THEN
        SELECT id INTO NEW.previous_revision_id
        FROM song_data
        WHERE country_id = NEW.country_id
          AND year_id = NEW.year_id
          AND entry_number IS NOT DISTINCT FROM NEW.entry_number
        ORDER BY created_at DESC, id DESC
        LIMIT 1;
    END IF;

    SELECT created_at INTO previous_created_at
    FROM song_data
    WHERE id = NEW.previous_revision_id;

    -- A transaction can start before the preceding revision is saved.
    IF NEW.created_at <= previous_created_at THEN
        NEW.created_at := previous_created_at + INTERVAL '1 microsecond';
    END IF;
    RETURN NEW;
END;
$$;

COMMIT;

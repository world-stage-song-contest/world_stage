BEGIN;

CREATE TABLE IF NOT EXISTS special_draw_entry (
    song_id bigint PRIMARY KEY REFERENCES song (id) ON UPDATE RESTRICT ON DELETE CASCADE,
    pot smallint CHECK (pot > 0),
    genre smallint[],
    subgenre smallint CHECK (subgenre > 0)
);

-- Specials keep draw fields per entry. Regular years keep them per country.
CREATE OR REPLACE VIEW song_draw_field AS
SELECT song.id AS song_id,
       CASE WHEN song.year_id < 0 THEN special.pot ELSE country.pot END AS pot,
       CASE WHEN song.year_id < 0 THEN special.genre ELSE country.genre END AS genre,
       CASE WHEN song.year_id < 0 THEN special.subgenre ELSE country.subgenre END AS subgenre,
       country.semifinal_constraints
FROM song
JOIN country ON country.id = song.country_id
LEFT JOIN special_draw_entry AS special ON special.song_id = song.id;

COMMIT;

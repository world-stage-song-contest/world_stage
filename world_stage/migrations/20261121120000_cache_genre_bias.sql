BEGIN;

-- Rows are kept per genre set, not per genre name. Subgenre names and set
-- members can change without a cache refresh.
CREATE TABLE genre_bias_show_cache (
    show_id bigint NOT NULL REFERENCES show (id) ON DELETE CASCADE,
    year_id bigint NOT NULL REFERENCES year (id) ON UPDATE CASCADE ON DELETE CASCADE,
    ballot_mode text NOT NULL CHECK (ballot_mode IN ('official', 'effective')),
    voter_id bigint NOT NULL REFERENCES account (id) ON DELETE CASCADE,
    genre_set_id bigint NOT NULL REFERENCES genre_set (id) ON DELETE CASCADE,
    parts bigint NOT NULL,
    votings_nonblank bigint NOT NULL,
    votings_max bigint NOT NULL,
    a_raw bigint NOT NULL,
    e_raw numeric NOT NULL,
    a_w numeric NOT NULL,
    e_w numeric NOT NULL,
    v_w numeric NOT NULL,
    PRIMARY KEY (show_id, ballot_mode, voter_id, genre_set_id)
);

CREATE INDEX genre_bias_cache_voter_idx
    ON genre_bias_show_cache (voter_id, ballot_mode, year_id);
CREATE INDEX genre_bias_cache_genre_set_idx
    ON genre_bias_show_cache (genre_set_id, ballot_mode, year_id);

CREATE OR REPLACE FUNCTION refresh_genre_bias_show_cache(
    p_show_id bigint,
    p_ballot_mode text
)
RETURNS void
LANGUAGE plpgsql AS $$
DECLARE
    v_year_id bigint;
    v_status text;
BEGIN
    DELETE FROM genre_bias_show_cache
    WHERE show_id = p_show_id AND ballot_mode = p_ballot_mode;

    SELECT year_id, status INTO v_year_id, v_status
    FROM show
    WHERE id = p_show_id;

    IF NOT FOUND OR v_status IS DISTINCT FROM 'full' THEN
        RETURN;
    END IF;

    -- Pools and fields include songs without a genre set.
    INSERT INTO genre_bias_show_cache (
        show_id, year_id, ballot_mode, voter_id, genre_set_id,
        parts, votings_nonblank, votings_max,
        a_raw, e_raw, a_w, e_w, v_w
    )
    WITH selected_sets AS MATERIALIZED (
        SELECT id, voter_id
        FROM bias_vote_sets(p_ballot_mode = 'effective')
        WHERE show_id = p_show_id
    ),
    point_max AS (
        SELECT p.max_score
        FROM show sh
        JOIN point_system p ON p.id = sh.point_system_id
        WHERE sh.id = p_show_id
    ),
    sc AS (
        SELECT target.voter_id, s.genre_set_id,
            COALESCE(SUM(v.score) FILTER (WHERE source.voter_id = target.voter_id), 0) AS actual,
            COALESCE(SUM(v.score) FILTER (WHERE source.voter_id <> target.voter_id), 0) AS others_t
        FROM selected_sets target
        CROSS JOIN selected_sets source
        JOIN vote v ON v.vote_set_id = source.id
        JOIN song_show ss ON ss.show_id = p_show_id AND ss.song_id = v.song_id
        JOIN current_song s ON s.id = v.song_id
        WHERE s.submitter_id <> target.voter_id
        GROUP BY target.voter_id, s.genre_set_id
    ),
    pool AS (
        SELECT voter_id, SUM(actual) AS pool_v, SUM(others_t) AS others_all
        FROM sc
        GROUP BY voter_id
    ),
    vfield AS (
        SELECT target.voter_id, COUNT(DISTINCT s.id) AS n
        FROM selected_sets target
        JOIN song_show ss ON ss.show_id = p_show_id
        JOIN current_song s ON s.id = ss.song_id
        WHERE s.submitter_id <> target.voter_id
        GROUP BY target.voter_id
    ),
    agg AS (
        SELECT sc.voter_id, sc.genre_set_id,
            sc.actual AS a_raw,
            sc.others_t::numeric / NULLIF(pool.others_all, 0) * pool.pool_v AS e_raw,
            vfield.n * sc.actual::numeric / NULLIF(pool.pool_v, 0) AS a_w,
            vfield.n * sc.others_t::numeric / NULLIF(pool.others_all, 0) AS e_w,
            vfield.n * vfield.n * sc.others_t::numeric
                / (NULLIF(pool.others_all, 0) * NULLIF(pool.pool_v, 0)) AS v_w
        FROM sc
        JOIN pool USING (voter_id)
        JOIN vfield USING (voter_id)
        WHERE pool.pool_v > 0
          AND sc.genre_set_id IS NOT NULL
    ),
    parts AS (
        SELECT target.voter_id, s.genre_set_id,
            COUNT(*) AS parts,
            COUNT(uv.id) AS votings_nonblank,
            COUNT(*) FILTER (WHERE uv.score = point_max.max_score) AS votings_max
        FROM selected_sets target
        JOIN song_show ss ON ss.show_id = p_show_id
        JOIN current_song s ON s.id = ss.song_id
        CROSS JOIN point_max
        LEFT JOIN vote uv ON uv.vote_set_id = target.id AND uv.song_id = s.id
        WHERE s.submitter_id <> target.voter_id
          AND s.genre_set_id IS NOT NULL
        GROUP BY target.voter_id, s.genre_set_id
    )
    SELECT p_show_id, v_year_id, p_ballot_mode,
        parts.voter_id, parts.genre_set_id,
        parts.parts, parts.votings_nonblank, parts.votings_max,
        COALESCE(agg.a_raw, 0)::bigint,
        COALESCE(agg.e_raw, 0),
        COALESCE(agg.a_w, 0),
        COALESCE(agg.e_w, 0),
        COALESCE(agg.v_w, 0)
    FROM parts
    LEFT JOIN agg USING (voter_id, genre_set_id);
END;
$$;

CREATE OR REPLACE FUNCTION process_analytics_show_refresh_queue()
RETURNS TRIGGER
LANGUAGE plpgsql AS $$
BEGIN
    PERFORM refresh_analytics_show_cache(NEW.show_id, NEW.ballot_mode);
    PERFORM refresh_genre_bias_show_cache(NEW.show_id, NEW.ballot_mode);
    DELETE FROM analytics_show_refresh_queue
    WHERE show_id = NEW.show_id AND ballot_mode = NEW.ballot_mode;
    RETURN NEW;
END;
$$;

CREATE OR REPLACE FUNCTION trigger_queue_analytics_from_show()
RETURNS TRIGGER
LANGUAGE plpgsql AS $$
BEGIN
    IF NEW.status IS DISTINCT FROM 'full' THEN
        DELETE FROM taste_similarity_show_cache WHERE show_id = NEW.id;
        DELETE FROM country_bias_show_cache WHERE show_id = NEW.id;
        DELETE FROM submitter_bias_show_cache WHERE show_id = NEW.id;
        DELETE FROM genre_bias_show_cache WHERE show_id = NEW.id;
    ELSIF TG_OP = 'INSERT'
       OR OLD.status IS DISTINCT FROM NEW.status
       OR OLD.year_id IS DISTINCT FROM NEW.year_id
       OR OLD.point_system_id IS DISTINCT FROM NEW.point_system_id THEN
        PERFORM queue_analytics_show_refresh(NEW.id, 'official');
    END IF;
    RETURN NEW;
END;
$$;

CREATE OR REPLACE FUNCTION user_genre_bias(
    p_user_id bigint,
    p_year_from bigint DEFAULT NULL,
    p_year_to bigint DEFAULT NULL,
    p_include_revotes boolean DEFAULT false
)
RETURNS TABLE (
    genre_name text,
    parts bigint,
    votings_nonblank bigint,
    votings_max bigint,
    given bigint,
    expected numeric,
    bias numeric,
    log_ratio numeric,
    z numeric,
    bias_class text
)
LANGUAGE sql STABLE AS $$
WITH genres AS (
    SELECT LOWER(name) AS genre_key, MIN(name) AS genre_name
    FROM subgenre
    GROUP BY LOWER(name)
),
genre_members AS (
    SELECT DISTINCT member.genre_set_id, LOWER(subgenre.name) AS genre_key
    FROM genre_set_subgenre member
    JOIN subgenre ON subgenre.id = member.subgenre_id
),
agg AS (
    SELECT member.genre_key,
        SUM(cache.parts)::bigint AS parts,
        SUM(cache.votings_nonblank)::bigint AS votings_nonblank,
        SUM(cache.votings_max)::bigint AS votings_max,
        SUM(cache.a_raw) AS a_raw,
        SUM(cache.e_raw) AS e_raw,
        SUM(cache.a_w) AS a_w,
        SUM(cache.e_w) AS e_w,
        SUM(cache.v_w) AS v_w
    FROM genre_bias_show_cache cache
    JOIN show sh ON sh.id = cache.show_id
    JOIN genre_members member ON member.genre_set_id = cache.genre_set_id
    WHERE cache.voter_id = p_user_id
      AND sh.national_final_id IS NULL
      AND sh.show_type <> 'ws250'
      AND cache.ballot_mode = CASE WHEN p_include_revotes THEN 'effective' ELSE 'official' END
      AND cache.year_id > 0
      AND (p_year_from IS NULL OR cache.year_id >= p_year_from)
      AND (p_year_to IS NULL OR cache.year_id <= p_year_to)
    GROUP BY member.genre_key
)
SELECT genres.genre_name,
    agg.parts,
    agg.votings_nonblank,
    agg.votings_max,
    agg.a_raw::bigint,
    round(agg.e_raw, 2),
    round(bias_ratio(agg.a_raw, agg.e_raw), 4),
    round(bias_logratio(agg.a_w, agg.e_w), 4),
    round(bias_zw(agg.a_w, agg.e_w, agg.v_w), 3),
    bias_class(agg.parts, agg.a_w, agg.e_w, agg.e_raw)
FROM agg
JOIN genres USING (genre_key)
ORDER BY bias_logratio(agg.a_w, agg.e_w) DESC, agg.parts DESC
$$;

CREATE OR REPLACE FUNCTION genre_voter_bias(
    p_genre_name text,
    p_year_from bigint DEFAULT NULL,
    p_year_to bigint DEFAULT NULL,
    p_include_revotes boolean DEFAULT false
)
RETURNS TABLE (
    voter_id bigint,
    voter_name text,
    parts bigint,
    votings_nonblank bigint,
    votings_max bigint,
    given bigint,
    expected numeric,
    bias numeric,
    log_ratio numeric,
    z numeric,
    bias_class text
)
LANGUAGE sql STABLE AS $$
WITH genre_members AS (
    SELECT DISTINCT member.genre_set_id
    FROM genre_set_subgenre member
    JOIN subgenre ON subgenre.id = member.subgenre_id
    WHERE LOWER(subgenre.name) = LOWER(p_genre_name)
),
agg AS (
    SELECT cache.voter_id,
        SUM(cache.parts)::bigint AS parts,
        SUM(cache.votings_nonblank)::bigint AS votings_nonblank,
        SUM(cache.votings_max)::bigint AS votings_max,
        SUM(cache.a_raw) AS a_raw,
        SUM(cache.e_raw) AS e_raw,
        SUM(cache.a_w) AS a_w,
        SUM(cache.e_w) AS e_w,
        SUM(cache.v_w) AS v_w
    FROM genre_bias_show_cache cache
    JOIN show sh ON sh.id = cache.show_id
    JOIN genre_members member ON member.genre_set_id = cache.genre_set_id
    WHERE sh.national_final_id IS NULL
      AND sh.show_type <> 'ws250'
      AND cache.ballot_mode = CASE WHEN p_include_revotes THEN 'effective' ELSE 'official' END
      AND cache.year_id > 0
      AND (p_year_from IS NULL OR cache.year_id >= p_year_from)
      AND (p_year_to IS NULL OR cache.year_id <= p_year_to)
    GROUP BY cache.voter_id
)
SELECT agg.voter_id,
    account.username,
    agg.parts,
    agg.votings_nonblank,
    agg.votings_max,
    agg.a_raw::bigint,
    round(agg.e_raw, 2),
    round(bias_ratio(agg.a_raw, agg.e_raw), 4),
    round(bias_logratio(agg.a_w, agg.e_w), 4),
    round(bias_zw(agg.a_w, agg.e_w, agg.v_w), 3),
    bias_class(agg.parts, agg.a_w, agg.e_w, agg.e_raw)
FROM agg
JOIN account ON account.id = agg.voter_id
ORDER BY bias_logratio(agg.a_w, agg.e_w) DESC, agg.parts DESC
$$;

DO $$
DECLARE
    show_row record;
BEGIN
    FOR show_row IN SELECT id FROM show WHERE status = 'full' LOOP
        PERFORM refresh_genre_bias_show_cache(show_row.id, 'official');
        PERFORM refresh_genre_bias_show_cache(show_row.id, 'effective');
    END LOOP;
END;
$$;

ANALYZE genre_bias_show_cache;

COMMIT;

BEGIN;

CREATE OR REPLACE FUNCTION user_country_bias(
    p_user_id bigint,
    p_year_from bigint DEFAULT NULL,
    p_year_to bigint DEFAULT NULL,
    p_include_revotes boolean DEFAULT false
)
RETURNS TABLE (
    country_id text,
    country_name text,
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
WITH agg AS (
    SELECT cache.country_id,
        SUM(cache.parts)::bigint AS parts,
        SUM(cache.votings_nonblank)::bigint AS votings_nonblank,
        SUM(cache.votings_max)::bigint AS votings_max,
        SUM(cache.a_raw) AS a_raw,
        SUM(cache.e_raw) AS e_raw,
        SUM(cache.a_w) AS a_w,
        SUM(cache.e_w) AS e_w,
        SUM(cache.v_w) AS v_w
    FROM country_bias_show_cache cache
    JOIN show sh ON sh.id = cache.show_id
    WHERE cache.voter_id = p_user_id
      AND sh.national_final_id IS NULL
      AND sh.show_type <> 'ws250'
      AND cache.ballot_mode = CASE WHEN p_include_revotes THEN 'effective' ELSE 'official' END
      AND cache.year_id > 0
      AND (p_year_from IS NULL OR cache.year_id >= p_year_from)
      AND (p_year_to IS NULL OR cache.year_id <= p_year_to)
    GROUP BY cache.country_id
)
SELECT agg.country_id,
    country.name,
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
LEFT JOIN country ON country.id = agg.country_id
ORDER BY bias_logratio(agg.a_w, agg.e_w) DESC, agg.parts DESC
$$;

CREATE OR REPLACE FUNCTION country_voter_bias(
    p_country_id text,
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
WITH agg AS (
    SELECT cache.voter_id,
        SUM(cache.parts)::bigint AS parts,
        SUM(cache.votings_nonblank)::bigint AS votings_nonblank,
        SUM(cache.votings_max)::bigint AS votings_max,
        SUM(cache.a_raw) AS a_raw,
        SUM(cache.e_raw) AS e_raw,
        SUM(cache.a_w) AS a_w,
        SUM(cache.e_w) AS e_w,
        SUM(cache.v_w) AS v_w
    FROM country_bias_show_cache cache
    JOIN show sh ON sh.id = cache.show_id
    WHERE cache.country_id = p_country_id
      AND sh.national_final_id IS NULL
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
LEFT JOIN account ON account.id = agg.voter_id
ORDER BY bias_logratio(agg.a_w, agg.e_w) DESC, agg.parts DESC
$$;

CREATE OR REPLACE FUNCTION user_submitter_bias(
    p_user_id bigint,
    p_year_from bigint DEFAULT NULL,
    p_year_to bigint DEFAULT NULL,
    p_include_specials boolean DEFAULT true,
    p_include_revotes boolean DEFAULT false
)
RETURNS TABLE (
    submitter_id bigint,
    submitter_name text,
    parts bigint,
    votings_nonblank bigint,
    votings_max bigint,
    given bigint,
    expected numeric,
    bias numeric,
    log_ratio numeric,
    z numeric,
    bias_class text,
    received bigint,
    deficit bigint,
    received_any bigint,
    received_max bigint,
    reciprocal_bias numeric,
    reciprocal_bias_class text
)
LANGUAGE sql STABLE AS $$
WITH agg AS (
    SELECT cache.submitter_id,
        SUM(cache.parts)::bigint AS parts,
        SUM(cache.votings_nonblank)::bigint AS votings_nonblank,
        SUM(cache.votings_max)::bigint AS votings_max,
        SUM(cache.a_raw) AS a_raw,
        SUM(cache.e_raw) AS e_raw,
        SUM(cache.a_w) AS a_w,
        SUM(cache.e_w) AS e_w,
        SUM(cache.v_w) AS v_w,
        SUM(cache.received) AS received,
        SUM(cache.received_any)::bigint AS received_any,
        SUM(cache.received_max)::bigint AS received_max
    FROM submitter_bias_show_cache cache
    JOIN show sh ON sh.id = cache.show_id
    WHERE cache.voter_id = p_user_id
      AND sh.national_final_id IS NULL
      AND sh.show_type <> 'ws250'
      AND cache.ballot_mode = CASE WHEN p_include_revotes THEN 'effective' ELSE 'official' END
      AND (
          (cache.year_id > 0
           AND (p_year_from IS NULL OR cache.year_id >= p_year_from)
           AND (p_year_to IS NULL OR cache.year_id <= p_year_to))
          OR (p_include_specials AND cache.year_id < 0)
      )
    GROUP BY cache.submitter_id
    HAVING SUM(cache.parts) > 0
)
SELECT agg.submitter_id,
    account.username,
    agg.parts,
    agg.votings_nonblank,
    agg.votings_max,
    agg.a_raw::bigint,
    round(agg.e_raw, 2),
    round(bias_ratio(agg.a_raw, agg.e_raw), 4),
    round(bias_logratio(agg.a_w, agg.e_w), 4),
    round(bias_zw(agg.a_w, agg.e_w, agg.v_w), 3),
    bias_class(agg.parts, agg.a_w, agg.e_w, agg.e_raw),
    agg.received::bigint,
    (agg.a_raw - agg.received)::bigint,
    agg.received_any,
    agg.received_max,
    CASE WHEN agg.received > 0
        THEN round(agg.a_raw / agg.received - 1, 4)
        ELSE 0 END,
    bias_reciprocal_class(agg.parts, agg.received,
        CASE WHEN agg.received > 0 THEN agg.a_raw / agg.received - 1 ELSE 0 END)
FROM agg
LEFT JOIN account ON account.id = agg.submitter_id
ORDER BY bias_logratio(agg.a_w, agg.e_w) DESC, agg.parts DESC
$$;

CREATE OR REPLACE FUNCTION submitter_voter_bias(
    p_submitter_id bigint,
    p_year_from bigint DEFAULT NULL,
    p_year_to bigint DEFAULT NULL,
    p_include_specials boolean DEFAULT true,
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
    bias_class text,
    received bigint,
    deficit bigint,
    received_any bigint,
    received_max bigint,
    reciprocal_bias numeric,
    reciprocal_bias_class text
)
LANGUAGE sql STABLE AS $$
WITH agg AS (
    SELECT cache.voter_id,
        SUM(cache.parts)::bigint AS parts,
        SUM(cache.votings_nonblank)::bigint AS votings_nonblank,
        SUM(cache.votings_max)::bigint AS votings_max,
        SUM(cache.a_raw) AS a_raw,
        SUM(cache.e_raw) AS e_raw,
        SUM(cache.a_w) AS a_w,
        SUM(cache.e_w) AS e_w,
        SUM(cache.v_w) AS v_w,
        SUM(cache.received) AS received,
        SUM(cache.received_any)::bigint AS received_any,
        SUM(cache.received_max)::bigint AS received_max
    FROM submitter_bias_show_cache cache
    JOIN show sh ON sh.id = cache.show_id
    WHERE cache.submitter_id = p_submitter_id
      AND sh.national_final_id IS NULL
      AND sh.show_type <> 'ws250'
      AND cache.ballot_mode = CASE WHEN p_include_revotes THEN 'effective' ELSE 'official' END
      AND (
          (cache.year_id > 0
           AND (p_year_from IS NULL OR cache.year_id >= p_year_from)
           AND (p_year_to IS NULL OR cache.year_id <= p_year_to))
          OR (p_include_specials AND cache.year_id < 0)
      )
    GROUP BY cache.voter_id
    HAVING SUM(cache.parts) > 0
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
    bias_class(agg.parts, agg.a_w, agg.e_w, agg.e_raw),
    agg.received::bigint,
    (agg.a_raw - agg.received)::bigint,
    agg.received_any,
    agg.received_max,
    CASE WHEN agg.received > 0
        THEN round(agg.a_raw / agg.received - 1, 4)
        ELSE 0 END,
    bias_reciprocal_class(agg.parts, agg.received,
        CASE WHEN agg.received > 0 THEN agg.a_raw / agg.received - 1 ELSE 0 END)
FROM agg
LEFT JOIN account ON account.id = agg.voter_id
ORDER BY bias_logratio(agg.a_w, agg.e_w) DESC, agg.parts DESC
$$;

CREATE OR REPLACE FUNCTION user_language_bias(
    p_user_id bigint,
    p_year_from bigint DEFAULT NULL,
    p_year_to bigint DEFAULT NULL,
    p_include_revotes boolean DEFAULT false
)
RETURNS TABLE (
    language_id bigint,
    language_name text,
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
WITH point_max AS (
    SELECT id AS point_system_id, max_score
    FROM point_system
),
user_shows AS (
    SELECT sh.id AS show_id
    FROM bias_vote_sets(p_include_revotes) vote_set
    JOIN show sh ON sh.id = vote_set.show_id
    WHERE vote_set.voter_id = p_user_id
      AND sh.status = 'full'
      AND sh.national_final_id IS NULL
      AND sh.show_type <> 'ws250'
      AND sh.year_id > 0
      AND (p_year_from IS NULL OR sh.year_id >= p_year_from)
      AND (p_year_to IS NULL OR sh.year_id <= p_year_to)
    GROUP BY sh.id
),
scores AS (
    SELECT user_shows.show_id, member.language_id,
        COALESCE(SUM(vote.score) FILTER (WHERE vote_set.voter_id = p_user_id), 0) AS actual,
        COALESCE(SUM(vote.score) FILTER (WHERE vote_set.voter_id <> p_user_id), 0) AS others
    FROM user_shows
    JOIN bias_vote_sets(p_include_revotes) vote_set
      ON vote_set.show_id = user_shows.show_id
    JOIN vote ON vote.vote_set_id = vote_set.id
    JOIN song_show ON song_show.show_id = user_shows.show_id
                  AND song_show.song_id = vote.song_id
    JOIN current_song song ON song.id = vote.song_id
    JOIN language_set_language member
      ON member.language_set_id = song.language_set_id
    WHERE song.submitter_id <> p_user_id
    GROUP BY user_shows.show_id, member.language_id
),
pools AS (
    SELECT user_shows.show_id,
        COALESCE(SUM(vote.score) FILTER (WHERE vote_set.voter_id = p_user_id), 0) AS actual,
        COALESCE(SUM(vote.score) FILTER (WHERE vote_set.voter_id <> p_user_id), 0) AS others
    FROM user_shows
    JOIN bias_vote_sets(p_include_revotes) vote_set
      ON vote_set.show_id = user_shows.show_id
    JOIN vote ON vote.vote_set_id = vote_set.id
    JOIN song_show ON song_show.show_id = user_shows.show_id
                  AND song_show.song_id = vote.song_id
    JOIN current_song song ON song.id = vote.song_id
    WHERE song.submitter_id <> p_user_id
    GROUP BY user_shows.show_id
),
fields AS (
    SELECT user_shows.show_id, COUNT(DISTINCT song.id) AS entries
    FROM user_shows
    JOIN song_show ON song_show.show_id = user_shows.show_id
    JOIN current_song song ON song.id = song_show.song_id
    WHERE song.submitter_id <> p_user_id
    GROUP BY user_shows.show_id
),
aggregates AS (
    SELECT scores.language_id,
        SUM(scores.actual) AS actual,
        SUM(scores.others::numeric / NULLIF(pools.others, 0) * pools.actual) AS expected,
        SUM(fields.entries * scores.actual::numeric / NULLIF(pools.actual, 0)) AS weighted_actual,
        SUM(fields.entries * scores.others::numeric / NULLIF(pools.others, 0)) AS weighted_expected,
        SUM(fields.entries * fields.entries * scores.others::numeric
            / (NULLIF(pools.others, 0) * NULLIF(pools.actual, 0))) AS weighted_variance
    FROM scores
    JOIN pools USING (show_id)
    JOIN fields USING (show_id)
    WHERE pools.actual > 0
    GROUP BY scores.language_id
),
parts AS (
    SELECT member.language_id,
        COUNT(*) AS parts,
        COUNT(user_vote.id) AS votings_nonblank,
        COUNT(*) FILTER (WHERE user_vote.score = point_max.max_score) AS votings_max
    FROM user_shows
    JOIN song_show ON song_show.show_id = user_shows.show_id
    JOIN current_song song ON song.id = song_show.song_id
    JOIN language_set_language member
      ON member.language_set_id = song.language_set_id
    JOIN show sh ON sh.id = user_shows.show_id
    JOIN point_max ON point_max.point_system_id = sh.point_system_id
    LEFT JOIN bias_vote_sets(p_include_revotes) user_set
      ON user_set.show_id = user_shows.show_id
     AND user_set.voter_id = p_user_id
    LEFT JOIN vote user_vote
      ON user_vote.vote_set_id = user_set.id
     AND user_vote.song_id = song.id
    WHERE song.submitter_id <> p_user_id
    GROUP BY member.language_id
)
SELECT parts.language_id,
    language.name,
    parts.parts,
    parts.votings_nonblank,
    parts.votings_max,
    COALESCE(aggregates.actual, 0)::bigint,
    round(COALESCE(aggregates.expected, 0), 2),
    round(bias_ratio(COALESCE(aggregates.actual, 0), COALESCE(aggregates.expected, 0)), 4),
    round(bias_logratio(
        COALESCE(aggregates.weighted_actual, 0),
        COALESCE(aggregates.weighted_expected, 0)
    ), 4),
    round(bias_zw(
        COALESCE(aggregates.weighted_actual, 0),
        COALESCE(aggregates.weighted_expected, 0),
        COALESCE(aggregates.weighted_variance, 0)
    ), 3),
    bias_class(
        parts.parts,
        COALESCE(aggregates.weighted_actual, 0),
        COALESCE(aggregates.weighted_expected, 0),
        COALESCE(aggregates.expected, 0)
    )
FROM parts
LEFT JOIN aggregates USING (language_id)
JOIN language ON language.id = parts.language_id
ORDER BY bias_logratio(
    COALESCE(aggregates.weighted_actual, 0),
    COALESCE(aggregates.weighted_expected, 0)
) DESC, parts.parts DESC
$$;

CREATE OR REPLACE FUNCTION language_voter_bias(
    p_language_id bigint,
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
WITH point_max AS (
    SELECT id AS point_system_id, max_score
    FROM point_system
),
voter_shows AS (
    SELECT vote_set.voter_id, vote_set.show_id
    FROM bias_vote_sets(p_include_revotes) vote_set
    JOIN show sh ON sh.id = vote_set.show_id
    WHERE sh.status = 'full'
      AND sh.national_final_id IS NULL
      AND sh.show_type <> 'ws250'
      AND sh.year_id > 0
      AND (p_year_from IS NULL OR sh.year_id >= p_year_from)
      AND (p_year_to IS NULL OR sh.year_id <= p_year_to)
),
scores AS (
    SELECT voter_shows.voter_id, voter_shows.show_id, member.language_id,
        COALESCE(SUM(vote.score) FILTER (
            WHERE source_set.voter_id = voter_shows.voter_id
        ), 0) AS actual,
        COALESCE(SUM(vote.score) FILTER (
            WHERE source_set.voter_id <> voter_shows.voter_id
        ), 0) AS others
    FROM voter_shows
    JOIN bias_vote_sets(p_include_revotes) source_set
      ON source_set.show_id = voter_shows.show_id
    JOIN vote ON vote.vote_set_id = source_set.id
    JOIN song_show ON song_show.show_id = voter_shows.show_id
                  AND song_show.song_id = vote.song_id
    JOIN current_song song ON song.id = vote.song_id
    JOIN language_set_language member
      ON member.language_set_id = song.language_set_id
    WHERE song.submitter_id <> voter_shows.voter_id
    GROUP BY voter_shows.voter_id, voter_shows.show_id, member.language_id
),
pools AS (
    SELECT voter_shows.voter_id, voter_shows.show_id,
        COALESCE(SUM(vote.score) FILTER (
            WHERE source_set.voter_id = voter_shows.voter_id
        ), 0) AS actual,
        COALESCE(SUM(vote.score) FILTER (
            WHERE source_set.voter_id <> voter_shows.voter_id
        ), 0) AS others
    FROM voter_shows
    JOIN bias_vote_sets(p_include_revotes) source_set
      ON source_set.show_id = voter_shows.show_id
    JOIN vote ON vote.vote_set_id = source_set.id
    JOIN song_show ON song_show.show_id = voter_shows.show_id
                  AND song_show.song_id = vote.song_id
    JOIN current_song song ON song.id = vote.song_id
    WHERE song.submitter_id <> voter_shows.voter_id
    GROUP BY voter_shows.voter_id, voter_shows.show_id
),
fields AS (
    SELECT voter_shows.voter_id, voter_shows.show_id,
        COUNT(DISTINCT song.id) AS entries
    FROM voter_shows
    JOIN song_show ON song_show.show_id = voter_shows.show_id
    JOIN current_song song ON song.id = song_show.song_id
    WHERE song.submitter_id <> voter_shows.voter_id
    GROUP BY voter_shows.voter_id, voter_shows.show_id
),
aggregates AS (
    SELECT scores.voter_id,
        SUM(scores.actual) AS actual,
        SUM(scores.others::numeric / NULLIF(pools.others, 0) * pools.actual) AS expected,
        SUM(fields.entries * scores.actual::numeric / NULLIF(pools.actual, 0)) AS weighted_actual,
        SUM(fields.entries * scores.others::numeric / NULLIF(pools.others, 0)) AS weighted_expected,
        SUM(fields.entries * fields.entries * scores.others::numeric
            / (NULLIF(pools.others, 0) * NULLIF(pools.actual, 0))) AS weighted_variance
    FROM scores
    JOIN pools USING (voter_id, show_id)
    JOIN fields USING (voter_id, show_id)
    WHERE scores.language_id = p_language_id
      AND pools.actual > 0
    GROUP BY scores.voter_id
),
parts AS (
    SELECT voter_shows.voter_id,
        COUNT(*) AS parts,
        COUNT(user_vote.id) AS votings_nonblank,
        COUNT(*) FILTER (WHERE user_vote.score = point_max.max_score) AS votings_max
    FROM voter_shows
    JOIN song_show ON song_show.show_id = voter_shows.show_id
    JOIN current_song song ON song.id = song_show.song_id
    JOIN language_set_language member
      ON member.language_set_id = song.language_set_id
     AND member.language_id = p_language_id
    JOIN show sh ON sh.id = voter_shows.show_id
    JOIN point_max ON point_max.point_system_id = sh.point_system_id
    LEFT JOIN bias_vote_sets(p_include_revotes) user_set
      ON user_set.show_id = voter_shows.show_id
     AND user_set.voter_id = voter_shows.voter_id
    LEFT JOIN vote user_vote
      ON user_vote.vote_set_id = user_set.id
     AND user_vote.song_id = song.id
    WHERE song.submitter_id <> voter_shows.voter_id
    GROUP BY voter_shows.voter_id
)
SELECT parts.voter_id,
    account.username,
    parts.parts,
    parts.votings_nonblank,
    parts.votings_max,
    COALESCE(aggregates.actual, 0)::bigint,
    round(COALESCE(aggregates.expected, 0), 2),
    round(bias_ratio(COALESCE(aggregates.actual, 0), COALESCE(aggregates.expected, 0)), 4),
    round(bias_logratio(
        COALESCE(aggregates.weighted_actual, 0),
        COALESCE(aggregates.weighted_expected, 0)
    ), 4),
    round(bias_zw(
        COALESCE(aggregates.weighted_actual, 0),
        COALESCE(aggregates.weighted_expected, 0),
        COALESCE(aggregates.weighted_variance, 0)
    ), 3),
    bias_class(
        parts.parts,
        COALESCE(aggregates.weighted_actual, 0),
        COALESCE(aggregates.weighted_expected, 0),
        COALESCE(aggregates.expected, 0)
    )
FROM parts
LEFT JOIN aggregates USING (voter_id)
JOIN account ON account.id = parts.voter_id
ORDER BY bias_logratio(
    COALESCE(aggregates.weighted_actual, 0),
    COALESCE(aggregates.weighted_expected, 0)
) DESC, parts.parts DESC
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
point_max AS (
    SELECT id AS point_system_id, max_score
    FROM point_system
),
user_shows AS (
    SELECT sh.id AS show_id
    FROM bias_vote_sets(p_include_revotes) vote_set
    JOIN show sh ON sh.id = vote_set.show_id
    WHERE vote_set.voter_id = p_user_id
      AND sh.status = 'full'
      AND sh.national_final_id IS NULL
      AND sh.show_type <> 'ws250'
      AND sh.year_id > 0
      AND (p_year_from IS NULL OR sh.year_id >= p_year_from)
      AND (p_year_to IS NULL OR sh.year_id <= p_year_to)
    GROUP BY sh.id
),
scores AS (
    SELECT user_shows.show_id, member.genre_key,
        COALESCE(SUM(vote.score) FILTER (WHERE vote_set.voter_id = p_user_id), 0) AS actual,
        COALESCE(SUM(vote.score) FILTER (WHERE vote_set.voter_id <> p_user_id), 0) AS others
    FROM user_shows
    JOIN bias_vote_sets(p_include_revotes) vote_set
      ON vote_set.show_id = user_shows.show_id
    JOIN vote ON vote.vote_set_id = vote_set.id
    JOIN song_show ON song_show.show_id = user_shows.show_id
                  AND song_show.song_id = vote.song_id
    JOIN current_song song ON song.id = vote.song_id
    JOIN genre_members member ON member.genre_set_id = song.genre_set_id
    WHERE song.submitter_id <> p_user_id
    GROUP BY user_shows.show_id, member.genre_key
),
pools AS (
    SELECT user_shows.show_id,
        COALESCE(SUM(vote.score) FILTER (WHERE vote_set.voter_id = p_user_id), 0) AS actual,
        COALESCE(SUM(vote.score) FILTER (WHERE vote_set.voter_id <> p_user_id), 0) AS others
    FROM user_shows
    JOIN bias_vote_sets(p_include_revotes) vote_set
      ON vote_set.show_id = user_shows.show_id
    JOIN vote ON vote.vote_set_id = vote_set.id
    JOIN song_show ON song_show.show_id = user_shows.show_id
                  AND song_show.song_id = vote.song_id
    JOIN current_song song ON song.id = vote.song_id
    WHERE song.submitter_id <> p_user_id
    GROUP BY user_shows.show_id
),
fields AS (
    SELECT user_shows.show_id, COUNT(DISTINCT song.id) AS entries
    FROM user_shows
    JOIN song_show ON song_show.show_id = user_shows.show_id
    JOIN current_song song ON song.id = song_show.song_id
    WHERE song.submitter_id <> p_user_id
    GROUP BY user_shows.show_id
),
aggregates AS (
    SELECT scores.genre_key,
        SUM(scores.actual) AS actual,
        SUM(scores.others::numeric / NULLIF(pools.others, 0) * pools.actual) AS expected,
        SUM(fields.entries * scores.actual::numeric / NULLIF(pools.actual, 0)) AS weighted_actual,
        SUM(fields.entries * scores.others::numeric / NULLIF(pools.others, 0)) AS weighted_expected,
        SUM(fields.entries * fields.entries * scores.others::numeric
            / (NULLIF(pools.others, 0) * NULLIF(pools.actual, 0))) AS weighted_variance
    FROM scores
    JOIN pools USING (show_id)
    JOIN fields USING (show_id)
    WHERE pools.actual > 0
    GROUP BY scores.genre_key
),
parts AS (
    SELECT member.genre_key,
        COUNT(*) AS parts,
        COUNT(user_vote.id) AS votings_nonblank,
        COUNT(*) FILTER (WHERE user_vote.score = point_max.max_score) AS votings_max
    FROM user_shows
    JOIN song_show ON song_show.show_id = user_shows.show_id
    JOIN current_song song ON song.id = song_show.song_id
    JOIN genre_members member ON member.genre_set_id = song.genre_set_id
    JOIN show sh ON sh.id = user_shows.show_id
    JOIN point_max ON point_max.point_system_id = sh.point_system_id
    LEFT JOIN bias_vote_sets(p_include_revotes) user_set
      ON user_set.show_id = user_shows.show_id
     AND user_set.voter_id = p_user_id
    LEFT JOIN vote user_vote
      ON user_vote.vote_set_id = user_set.id
     AND user_vote.song_id = song.id
    WHERE song.submitter_id <> p_user_id
    GROUP BY member.genre_key
)
SELECT genres.genre_name,
    parts.parts,
    parts.votings_nonblank,
    parts.votings_max,
    COALESCE(aggregates.actual, 0)::bigint,
    round(COALESCE(aggregates.expected, 0), 2),
    round(bias_ratio(COALESCE(aggregates.actual, 0), COALESCE(aggregates.expected, 0)), 4),
    round(bias_logratio(
        COALESCE(aggregates.weighted_actual, 0),
        COALESCE(aggregates.weighted_expected, 0)
    ), 4),
    round(bias_zw(
        COALESCE(aggregates.weighted_actual, 0),
        COALESCE(aggregates.weighted_expected, 0),
        COALESCE(aggregates.weighted_variance, 0)
    ), 3),
    bias_class(
        parts.parts,
        COALESCE(aggregates.weighted_actual, 0),
        COALESCE(aggregates.weighted_expected, 0),
        COALESCE(aggregates.expected, 0)
    )
FROM parts
LEFT JOIN aggregates USING (genre_key)
JOIN genres USING (genre_key)
ORDER BY bias_logratio(
    COALESCE(aggregates.weighted_actual, 0),
    COALESCE(aggregates.weighted_expected, 0)
) DESC, parts.parts DESC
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
point_max AS (
    SELECT id AS point_system_id, max_score
    FROM point_system
),
voter_shows AS (
    SELECT vote_set.voter_id, vote_set.show_id
    FROM bias_vote_sets(p_include_revotes) vote_set
    JOIN show sh ON sh.id = vote_set.show_id
    WHERE sh.status = 'full'
      AND sh.national_final_id IS NULL
      AND sh.show_type <> 'ws250'
      AND sh.year_id > 0
      AND (p_year_from IS NULL OR sh.year_id >= p_year_from)
      AND (p_year_to IS NULL OR sh.year_id <= p_year_to)
),
scores AS (
    SELECT voter_shows.voter_id, voter_shows.show_id,
        COALESCE(SUM(vote.score) FILTER (
            WHERE source_set.voter_id = voter_shows.voter_id
        ), 0) AS actual,
        COALESCE(SUM(vote.score) FILTER (
            WHERE source_set.voter_id <> voter_shows.voter_id
        ), 0) AS others
    FROM voter_shows
    JOIN bias_vote_sets(p_include_revotes) source_set
      ON source_set.show_id = voter_shows.show_id
    JOIN vote ON vote.vote_set_id = source_set.id
    JOIN song_show ON song_show.show_id = voter_shows.show_id
                  AND song_show.song_id = vote.song_id
    JOIN current_song song ON song.id = vote.song_id
    JOIN genre_members member ON member.genre_set_id = song.genre_set_id
    WHERE song.submitter_id <> voter_shows.voter_id
    GROUP BY voter_shows.voter_id, voter_shows.show_id
),
pools AS (
    SELECT voter_shows.voter_id, voter_shows.show_id,
        COALESCE(SUM(vote.score) FILTER (
            WHERE source_set.voter_id = voter_shows.voter_id
        ), 0) AS actual,
        COALESCE(SUM(vote.score) FILTER (
            WHERE source_set.voter_id <> voter_shows.voter_id
        ), 0) AS others
    FROM voter_shows
    JOIN bias_vote_sets(p_include_revotes) source_set
      ON source_set.show_id = voter_shows.show_id
    JOIN vote ON vote.vote_set_id = source_set.id
    JOIN song_show ON song_show.show_id = voter_shows.show_id
                  AND song_show.song_id = vote.song_id
    JOIN current_song song ON song.id = vote.song_id
    WHERE song.submitter_id <> voter_shows.voter_id
    GROUP BY voter_shows.voter_id, voter_shows.show_id
),
fields AS (
    SELECT voter_shows.voter_id, voter_shows.show_id,
        COUNT(DISTINCT song.id) AS entries
    FROM voter_shows
    JOIN song_show ON song_show.show_id = voter_shows.show_id
    JOIN current_song song ON song.id = song_show.song_id
    WHERE song.submitter_id <> voter_shows.voter_id
    GROUP BY voter_shows.voter_id, voter_shows.show_id
),
aggregates AS (
    SELECT scores.voter_id,
        SUM(scores.actual) AS actual,
        SUM(scores.others::numeric / NULLIF(pools.others, 0) * pools.actual) AS expected,
        SUM(fields.entries * scores.actual::numeric / NULLIF(pools.actual, 0)) AS weighted_actual,
        SUM(fields.entries * scores.others::numeric / NULLIF(pools.others, 0)) AS weighted_expected,
        SUM(fields.entries * fields.entries * scores.others::numeric
            / (NULLIF(pools.others, 0) * NULLIF(pools.actual, 0))) AS weighted_variance
    FROM scores
    JOIN pools USING (voter_id, show_id)
    JOIN fields USING (voter_id, show_id)
    WHERE pools.actual > 0
    GROUP BY scores.voter_id
),
parts AS (
    SELECT voter_shows.voter_id,
        COUNT(*) AS parts,
        COUNT(user_vote.id) AS votings_nonblank,
        COUNT(*) FILTER (WHERE user_vote.score = point_max.max_score) AS votings_max
    FROM voter_shows
    JOIN song_show ON song_show.show_id = voter_shows.show_id
    JOIN current_song song ON song.id = song_show.song_id
    JOIN genre_members member ON member.genre_set_id = song.genre_set_id
    JOIN show sh ON sh.id = voter_shows.show_id
    JOIN point_max ON point_max.point_system_id = sh.point_system_id
    LEFT JOIN bias_vote_sets(p_include_revotes) user_set
      ON user_set.show_id = voter_shows.show_id
     AND user_set.voter_id = voter_shows.voter_id
    LEFT JOIN vote user_vote
      ON user_vote.vote_set_id = user_set.id
     AND user_vote.song_id = song.id
    WHERE song.submitter_id <> voter_shows.voter_id
    GROUP BY voter_shows.voter_id
)
SELECT parts.voter_id,
    account.username,
    parts.parts,
    parts.votings_nonblank,
    parts.votings_max,
    COALESCE(aggregates.actual, 0)::bigint,
    round(COALESCE(aggregates.expected, 0), 2),
    round(bias_ratio(COALESCE(aggregates.actual, 0), COALESCE(aggregates.expected, 0)), 4),
    round(bias_logratio(
        COALESCE(aggregates.weighted_actual, 0),
        COALESCE(aggregates.weighted_expected, 0)
    ), 4),
    round(bias_zw(
        COALESCE(aggregates.weighted_actual, 0),
        COALESCE(aggregates.weighted_expected, 0),
        COALESCE(aggregates.weighted_variance, 0)
    ), 3),
    bias_class(
        parts.parts,
        COALESCE(aggregates.weighted_actual, 0),
        COALESCE(aggregates.weighted_expected, 0),
        COALESCE(aggregates.expected, 0)
    )
FROM parts
LEFT JOIN aggregates USING (voter_id)
JOIN account ON account.id = parts.voter_id
ORDER BY bias_logratio(
    COALESCE(aggregates.weighted_actual, 0),
    COALESCE(aggregates.weighted_expected, 0)
) DESC, parts.parts DESC
$$;

COMMIT;

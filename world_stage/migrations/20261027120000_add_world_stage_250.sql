BEGIN;

ALTER TABLE show ADD COLUMN hidden boolean NOT NULL DEFAULT false;

INSERT INTO show_types (id, name, sort_order)
VALUES ('ws250', 'World Stage 250', 4);

ALTER TABLE show ALTER COLUMN show_name SET EXPRESSION AS (
    CASE show_type
        WHEN 'f' THEN 'Final'
        WHEN 'sf' THEN 'Semi-Final'
        WHEN 'sc' THEN 'Repechage'
        WHEN 'ws250' THEN COALESCE(metadata->>'name', 'World Stage 250')
    END || COALESCE(' ' || show_number::text, '')
);

ALTER TABLE show ADD CONSTRAINT show_ws250_year_check CHECK (
    show_type <> 'ws250' OR (year_id IS NOT NULL AND year_id > 0
        AND point_system_id IS NOT NULL AND national_final_id IS NULL)
);

CREATE OR REPLACE FUNCTION validate_show_progression()
RETURNS trigger AS $$
DECLARE
    source_year bigint;
    source_nf bigint;
    target_year bigint;
    target_nf bigint;
BEGIN
    IF EXISTS (
        SELECT 1 FROM show
        WHERE id IN (NEW.source_show_id, NEW.target_show_id) AND show_type = 'ws250'
    ) THEN
        RAISE EXCEPTION 'World Stage 250 cannot have show progression';
    END IF;

    SELECT year_id, national_final_id INTO source_year, source_nf
    FROM show WHERE id = NEW.source_show_id;
    SELECT year_id, national_final_id INTO target_year, target_nf
    FROM show WHERE id = NEW.target_show_id;

    IF source_year IS DISTINCT FROM target_year
       OR source_nf IS DISTINCT FROM target_nf THEN
        RAISE EXCEPTION 'Progression shows must belong to the same event';
    END IF;

    IF EXISTS (
        WITH RECURSIVE descendants(id) AS (
            SELECT NEW.target_show_id
            UNION
            SELECT progression.target_show_id
            FROM show_progression AS progression
            JOIN descendants ON progression.source_show_id = descendants.id
        )
        SELECT 1 FROM descendants WHERE id = NEW.source_show_id
    ) THEN
        RAISE EXCEPTION 'Show progression cannot contain a cycle';
    END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

CREATE OR REPLACE FUNCTION mark_revote_eligibility_for_closed_year()
RETURNS TRIGGER AS $$
BEGIN
    IF NEW.status = 'closed' AND OLD.status IS DISTINCT FROM 'closed' THEN
        UPDATE show
        SET revote_eligible_at = COALESCE(revote_eligible_at, CURRENT_TIMESTAMP)
        WHERE year_id = NEW.id AND status = 'full' AND show_type <> 'ws250';
    END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

CREATE OR REPLACE FUNCTION mark_revote_eligibility_for_full_show()
RETURNS TRIGGER AS $$
BEGIN
    IF NEW.show_type <> 'ws250'
       AND NEW.status = 'full' AND NEW.revote_eligible_at IS NULL
       AND EXISTS (
           SELECT 1 FROM year WHERE id = NEW.year_id AND status = 'closed'
       ) THEN
        NEW.revote_eligible_at := CURRENT_TIMESTAMP;
    END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

CREATE OR REPLACE FUNCTION ballot_entry_rule(
    p_show_id bigint,
    p_result_mode text,
    p_voter_id bigint,
    p_country_id text,
    p_song_id bigint
)
RETURNS TABLE (
    rule_kind text,
    rule_reason text,
    required_score integer,
    score_cap integer
) AS $$
DECLARE
    v_ruleset text;
    v_ws250 boolean;
    v_revote_ruleset text;
    v_max_score integer;
    v_min_score integer;
    v_scored_positions integer;
    v_song_submitter_id bigint;
    v_song_country_id text;
    v_entry_count integer;
    v_owned_entry_count integer;
    v_national_final_id bigint;
    v_allow_owned_entries boolean := false;
BEGIN
    IF p_result_mode NOT IN ('official', 'revote') THEN
        RAISE EXCEPTION 'Unknown result mode: %', p_result_mode;
    END IF;

    SELECT
        sh.show_type = 'ws250',
        sh.voting_ruleset_version,
        sh.revote_ruleset_version,
        p.max_score,
        p.required_items,
        CASE WHEN p.kind = 'pool'
             THEN COALESCE((p.metadata->>'min_points_per_item')::integer, 1) ELSE 1 END,
        sh.national_final_id
    INTO v_ws250, v_ruleset, v_revote_ruleset, v_max_score, v_scored_positions,
         v_min_score, v_national_final_id
    FROM show sh
    JOIN point_system p ON p.id = sh.point_system_id
    WHERE sh.id = p_show_id;

    IF NOT FOUND THEN
        RAISE EXCEPTION 'Show % does not exist or has no configured points', p_show_id;
    END IF;

    IF v_ws250 THEN
        IF NOT EXISTS (
            SELECT 1 FROM current_song song
            JOIN year ON year.id = song.year_id
            WHERE song.id = p_song_id AND year.status = 'closed'
              AND song.main_participant AND NOT song.is_placeholder
              AND song.title IS NOT NULL AND song.artist_credit_set_id IS NOT NULL
        ) THEN
            RAISE EXCEPTION 'Song % is not eligible for World Stage 250', p_song_id;
        END IF;
        rule_kind := 'NORMAL';
        rule_reason := NULL;
        required_score := NULL;
        score_cap := v_max_score;
        RETURN NEXT;
        RETURN;
    END IF;

    SELECT s.submitter_id, s.country_id
    INTO v_song_submitter_id, v_song_country_id
    FROM song_show ss
    JOIN current_song s ON s.id = ss.song_id
    WHERE ss.show_id = p_show_id
      AND s.id = p_song_id;

    IF NOT FOUND THEN
        RAISE EXCEPTION 'Song % does not belong to show %', p_song_id, p_show_id;
    END IF;

    IF p_result_mode = 'revote' THEN
        IF v_revote_ruleset <> 'v6' THEN
            RAISE EXCEPTION 'Unsupported revote ruleset: %', v_revote_ruleset;
        END IF;

        SELECT
            COUNT(*),
            COUNT(*) FILTER (WHERE s.submitter_id = p_voter_id)
        INTO v_entry_count, v_owned_entry_count
        FROM song_show ss
        JOIN current_song s ON s.id = ss.song_id
        WHERE ss.show_id = p_show_id;

        v_allow_owned_entries :=
            v_entry_count - v_owned_entry_count < v_scored_positions;

        IF NOT v_allow_owned_entries
           AND v_song_submitter_id = p_voter_id THEN
            rule_kind := 'FORBIDDEN';
            rule_reason := 'owner';
            required_score := NULL;
            score_cap := 0;
        ELSE
            rule_kind := 'NORMAL';
            rule_reason := NULL;
            required_score := NULL;
            score_cap := v_max_score;
        END IF;
        RETURN NEXT;
        RETURN;
    END IF;

    IF v_national_final_id IS NOT NULL THEN
        SELECT
            COUNT(*),
            COUNT(*) FILTER (WHERE s.submitter_id = p_voter_id)
        INTO v_entry_count, v_owned_entry_count
        FROM song_show ss
        JOIN current_song s ON s.id = ss.song_id
        WHERE ss.show_id = p_show_id;

        v_allow_owned_entries :=
            v_entry_count - v_owned_entry_count < v_scored_positions;

        IF NOT v_allow_owned_entries
           AND v_song_submitter_id = p_voter_id THEN
            rule_kind := 'FORBIDDEN';
            rule_reason := 'owner';
            required_score := NULL;
            score_cap := 0;
        ELSE
            rule_kind := 'NORMAL';
            rule_reason := NULL;
            required_score := NULL;
            score_cap := v_max_score;
        END IF;
        RETURN NEXT;
        RETURN;
    END IF;

    CASE v_ruleset
        WHEN 'v1' THEN
            IF p_country_id = v_song_country_id THEN
                IF NOT EXISTS (
                    SELECT 1
                    FROM show sh
                    JOIN point_system ps ON ps.id = sh.point_system_id
                    WHERE sh.id = p_show_id AND (ps.metadata->'points' @> '[1]'::jsonb OR ps.kind = 'pool')
                ) THEN
                    RAISE EXCEPTION
                        'Voting ruleset v1 requires a 1-point position in show %',
                        p_show_id;
                END IF;
                rule_kind := 'FORCED';
                rule_reason := 'flag';
                required_score := v_min_score;
                score_cap := v_min_score;
            ELSE
                rule_kind := 'NORMAL';
                rule_reason := NULL;
                required_score := NULL;
                score_cap := v_max_score;
            END IF;
        WHEN 'v2' THEN
            IF p_country_id = v_song_country_id THEN
                rule_kind := 'FORBIDDEN';
                rule_reason := 'flag';
                required_score := NULL;
                score_cap := 0;
            ELSE
                rule_kind := 'NORMAL';
                rule_reason := NULL;
                required_score := NULL;
                score_cap := v_max_score;
            END IF;
        WHEN 'v3' THEN
            IF p_country_id = v_song_country_id
               OR v_song_submitter_id = p_voter_id THEN
                rule_kind := 'FORBIDDEN';
                rule_reason := CASE
                    WHEN p_country_id = v_song_country_id
                         AND v_song_submitter_id = p_voter_id
                        THEN 'flag_and_owner'
                    WHEN p_country_id = v_song_country_id THEN 'flag'
                    ELSE 'owner'
                END;
                required_score := NULL;
                score_cap := 0;
            ELSE
                rule_kind := 'NORMAL';
                rule_reason := NULL;
                required_score := NULL;
                score_cap := v_max_score;
            END IF;
        WHEN 'v4', 'v5' THEN
            IF v_song_submitter_id = p_voter_id THEN
                rule_kind := 'FORBIDDEN';
                rule_reason := 'owner';
                required_score := NULL;
                score_cap := 0;
            ELSE
                rule_kind := 'NORMAL';
                rule_reason := NULL;
                required_score := NULL;
                score_cap := v_max_score;
            END IF;
        ELSE
            RAISE EXCEPTION 'Unsupported voting ruleset: %', v_ruleset;
    END CASE;

    RETURN NEXT;
END;
$$ LANGUAGE plpgsql STABLE;

CREATE OR REPLACE FUNCTION ballot_entry_rule_matrix(
    p_show_id bigint,
    p_result_mode text
)
RETURNS TABLE (
    vote_set_id bigint,
    voter_id bigint,
    country_id text,
    song_id bigint,
    rule_kind text,
    rule_reason text,
    required_score integer,
    score_cap integer
) AS $$
DECLARE
    v_ruleset text;
    v_ws250 boolean;
    v_revote_ruleset text;
    v_max_score integer;
    v_min_score integer;
    v_scored_positions integer;
    v_national_final_id bigint;
BEGIN
    IF p_result_mode NOT IN ('official', 'revote') THEN
        RAISE EXCEPTION 'Unknown result mode: %', p_result_mode;
    END IF;

    SELECT
        sh.show_type = 'ws250',
        sh.voting_ruleset_version,
        sh.revote_ruleset_version,
        p.max_score,
        p.required_items,
        CASE WHEN p.kind = 'pool'
             THEN COALESCE((p.metadata->>'min_points_per_item')::integer, 1) ELSE 1 END,
        sh.national_final_id
    INTO v_ws250, v_ruleset, v_revote_ruleset, v_max_score, v_scored_positions,
         v_min_score, v_national_final_id
    FROM show sh
    JOIN point_system p ON p.id = sh.point_system_id
    WHERE sh.id = p_show_id;

    IF NOT FOUND THEN
        RAISE EXCEPTION 'Show % does not exist or has no configured points', p_show_id;
    END IF;
    IF NOT v_ws250 AND p_result_mode = 'revote' AND v_revote_ruleset <> 'v6' THEN
        RAISE EXCEPTION 'Unsupported revote ruleset: %', v_revote_ruleset;
    END IF;
    IF NOT v_ws250 AND p_result_mode = 'official'
       AND v_national_final_id IS NULL
       AND v_ruleset NOT IN ('v1', 'v2', 'v3', 'v4', 'v5') THEN
        RAISE EXCEPTION 'Unsupported voting ruleset: %', v_ruleset;
    END IF;

    RETURN QUERY
    WITH entries AS MATERIALIZED (
        SELECT
            song.id AS song_id,
            song.country_id AS entry_country_id,
            data.submitter_id
        FROM song_show ss
        JOIN song ON song.id = ss.song_id
        JOIN LATERAL (
            SELECT revision.submitter_id, revision.title,
                   revision.artist_credit_set_id
            FROM song_data revision
            WHERE revision.song_id = song.id
               OR (
                   revision.song_id IS NULL
                   AND revision.country_id = song.country_id
                   AND revision.year_id = song.year_id
                   AND revision.entry_number IS NOT DISTINCT FROM song.entry_number
               )
            ORDER BY revision.created_at DESC, revision.id DESC
            LIMIT 1
        ) data ON data.title IS NOT NULL
              AND data.artist_credit_set_id IS NOT NULL
        WHERE ss.show_id = p_show_id
    ),
    vote_sets AS MATERIALIZED (
        SELECT vs.id, vs.voter_id, vs.country_id
        FROM effective_show_vote_sets(p_show_id, p_result_mode) vs
    ),
    entry_count AS (
        SELECT COUNT(*)::integer AS value FROM entries
    ),
    ownership AS (
        SELECT
            vs.voter_id,
            COUNT(e.song_id) FILTER (
                WHERE e.submitter_id = vs.voter_id
            )::integer AS owned_entry_count
        FROM (
            SELECT DISTINCT source.voter_id
            FROM vote_sets source
        ) vs
        CROSS JOIN entries e
        GROUP BY vs.voter_id
    )
    SELECT
        vs.id,
        vs.voter_id,
        vs.country_id,
        e.song_id,
        CASE
            WHEN v_ws250 THEN 'NORMAL'
            WHEN (
                p_result_mode = 'revote' OR v_national_final_id IS NOT NULL
            ) AND e.submitter_id = vs.voter_id
              AND ec.value - COALESCE(o.owned_entry_count, 0)
                    >= v_scored_positions
                THEN 'FORBIDDEN'
            WHEN p_result_mode = 'official'
              AND v_national_final_id IS NULL
              AND v_ruleset = 'v1'
              AND vs.country_id = e.entry_country_id
                THEN 'FORCED'
            WHEN p_result_mode = 'official'
              AND v_national_final_id IS NULL
              AND v_ruleset = 'v2'
              AND vs.country_id = e.entry_country_id
                THEN 'FORBIDDEN'
            WHEN p_result_mode = 'official'
              AND v_national_final_id IS NULL
              AND v_ruleset = 'v3'
              AND (
                  vs.country_id = e.entry_country_id
                  OR e.submitter_id = vs.voter_id
              )
                THEN 'FORBIDDEN'
            WHEN p_result_mode = 'official'
              AND v_national_final_id IS NULL
              AND v_ruleset IN ('v4', 'v5')
              AND e.submitter_id = vs.voter_id
                THEN 'FORBIDDEN'
            ELSE 'NORMAL'
        END AS rule_kind,
        CASE
            WHEN v_ws250 THEN NULL::text
            WHEN (
                p_result_mode = 'revote' OR v_national_final_id IS NOT NULL
            ) AND e.submitter_id = vs.voter_id
              AND ec.value - COALESCE(o.owned_entry_count, 0)
                    >= v_scored_positions
                THEN 'owner'
            WHEN p_result_mode = 'official'
              AND v_national_final_id IS NULL
              AND v_ruleset = 'v1'
              AND vs.country_id = e.entry_country_id
                THEN 'flag'
            WHEN p_result_mode = 'official'
              AND v_national_final_id IS NULL
              AND v_ruleset = 'v2'
              AND vs.country_id = e.entry_country_id
                THEN 'flag'
            WHEN p_result_mode = 'official'
              AND v_national_final_id IS NULL
              AND v_ruleset = 'v3'
              AND vs.country_id = e.entry_country_id
              AND e.submitter_id = vs.voter_id
                THEN 'flag_and_owner'
            WHEN p_result_mode = 'official'
              AND v_national_final_id IS NULL
              AND v_ruleset = 'v3'
              AND vs.country_id = e.entry_country_id
                THEN 'flag'
            WHEN p_result_mode = 'official'
              AND v_national_final_id IS NULL
              AND v_ruleset IN ('v3', 'v4', 'v5')
              AND e.submitter_id = vs.voter_id
                THEN 'owner'
            ELSE NULL
        END AS rule_reason,
        CASE
            WHEN v_ws250 THEN NULL::integer
            WHEN p_result_mode = 'official'
              AND v_national_final_id IS NULL
              AND v_ruleset = 'v1'
              AND vs.country_id = e.entry_country_id
                THEN v_min_score
            ELSE NULL
        END AS required_score,
        CASE
            WHEN v_ws250 THEN v_max_score
            WHEN (
                p_result_mode = 'revote' OR v_national_final_id IS NOT NULL
            ) AND e.submitter_id = vs.voter_id
              AND ec.value - COALESCE(o.owned_entry_count, 0)
                    >= v_scored_positions
                THEN 0
            WHEN p_result_mode = 'official'
              AND v_national_final_id IS NULL
              AND v_ruleset = 'v1'
              AND vs.country_id = e.entry_country_id
                THEN v_min_score
            WHEN p_result_mode = 'official'
              AND v_national_final_id IS NULL
              AND (
                  (v_ruleset = 'v2' AND vs.country_id = e.entry_country_id)
                  OR (
                      v_ruleset = 'v3'
                      AND (
                          vs.country_id = e.entry_country_id
                          OR e.submitter_id = vs.voter_id
                      )
                  )
                  OR (
                      v_ruleset IN ('v4', 'v5')
                      AND e.submitter_id = vs.voter_id
                  )
              )
                THEN 0
            ELSE v_max_score
        END AS score_cap
    FROM vote_sets vs
    CROSS JOIN entries e
    CROSS JOIN entry_count ec
    LEFT JOIN ownership o ON o.voter_id = vs.voter_id;

    IF NOT v_ws250 AND p_result_mode = 'official'
       AND v_national_final_id IS NULL
       AND v_ruleset = 'v1'
       AND NOT EXISTS (
           SELECT 1 FROM show sh
           JOIN point_system ps ON ps.id = sh.point_system_id
           WHERE sh.id = p_show_id AND (ps.metadata->'points' @> '[1]'::jsonb OR ps.kind = 'pool')
       )
       AND EXISTS (
           SELECT 1
           FROM effective_show_vote_sets(p_show_id, p_result_mode) vs
           JOIN song_show ss ON ss.show_id = p_show_id
           JOIN song s ON s.id = ss.song_id
           WHERE vs.country_id = s.country_id
       ) THEN
        RAISE EXCEPTION
            'Voting ruleset v1 requires a 1-point position in show %',
            p_show_id;
    END IF;
END;
$$ LANGUAGE plpgsql STABLE;

CREATE OR REPLACE FUNCTION voting_ruleset_penalizes_non_voters(
    p_show_id bigint,
    p_result_mode text
)
RETURNS boolean AS $$
    SELECT CASE WHEN sh.show_type = 'ws250' THEN false ELSE CASE p_result_mode
        WHEN 'official' THEN official_rules.penalizes_non_voters
        WHEN 'revote' THEN revote_rules.penalizes_non_voters
        ELSE NULL
    END END
    FROM show sh
    JOIN voting_ruleset official_rules
      ON official_rules.version = sh.voting_ruleset_version
    JOIN voting_ruleset revote_rules
      ON revote_rules.version = sh.revote_ruleset_version
    WHERE sh.id = p_show_id;
$$ LANGUAGE sql STABLE;

CREATE OR REPLACE FUNCTION refresh_show_results_for_mode(
    p_show_id bigint, p_result_mode text
)
RETURNS void AS $$
DECLARE
    v_max_point integer;
    v_ws250 boolean;
    v_system_sum bigint;
    v_penalizes_non_voters boolean;
    v_inserted integer;
BEGIN
    IF p_result_mode NOT IN ('official', 'revote') THEN
        RAISE EXCEPTION 'Unknown result mode: %', p_result_mode;
    END IF;

    SELECT p.max_score, p.total_points, sh.show_type = 'ws250'
    INTO v_max_point, v_system_sum, v_ws250
    FROM show sh
    JOIN point_system p ON p.id = sh.point_system_id
    WHERE sh.id = p_show_id;

    SELECT voting_ruleset_penalizes_non_voters(p_show_id, p_result_mode)
    INTO v_penalizes_non_voters;

    DELETE FROM country_show_results
    WHERE show_id = p_show_id AND result_mode = p_result_mode;

    WITH si AS MATERIALIZED (
        SELECT
            sh.id, sh.year_id,
            sh.short_name, sh.show_name
        FROM show sh
        WHERE sh.id = p_show_id
    ),
    entries AS MATERIALIZED (
        SELECT
            song.id AS song_id,
            song.year_id AS source_year,
            COALESCE(song.entry_number, 1) AS entry_number,
            song.country_id,
            data.submitter_id,
            c.name AS country_name,
            ss.running_order,
            ss.penalty,
            ss.revote_penalty
        FROM song_show ss
        JOIN song ON song.id = ss.song_id
        JOIN LATERAL (
            SELECT revision.submitter_id, revision.title,
                   revision.artist_credit_set_id
            FROM song_data revision
            WHERE revision.song_id = song.id
               OR (
                   revision.song_id IS NULL
                   AND revision.country_id = song.country_id
                   AND revision.year_id = song.year_id
                   AND revision.entry_number IS NOT DISTINCT FROM song.entry_number
               )
            ORDER BY revision.created_at DESC, revision.id DESC
            LIMIT 1
        ) data ON data.title IS NOT NULL
              AND data.artist_credit_set_id IS NOT NULL
        JOIN country c ON c.id = song.country_id AND (v_ws250 OR c.is_participating)
        WHERE ss.show_id = p_show_id
    ),
    all_vote_sets AS MATERIALIZED (
        SELECT * FROM effective_show_vote_sets(p_show_id, p_result_mode)
    ),
    rule_matrix AS MATERIALIZED (
        SELECT * FROM ballot_entry_rule_matrix(p_show_id, p_result_mode)
    ),
    voters_by_country AS (
        SELECT vs.country_id, COUNT(*) AS cnt
        FROM all_vote_sets vs
        WHERE vs.country_id IS NOT NULL
        GROUP BY vs.country_id
    ),
    totals AS (
        SELECT COUNT(*) AS total_valid FROM all_vote_sets
    ),
    point_counts AS (
        SELECT e.song_id, e.country_id, v.score, COUNT(*) AS cnt
        FROM entries e
        JOIN vote v ON v.song_id = e.song_id
        JOIN rule_matrix rule
          ON rule.vote_set_id = v.vote_set_id
         AND rule.song_id = v.song_id
        WHERE rule.rule_kind <> 'FORBIDDEN'
          AND (
              rule.rule_kind <> 'FORCED'
              OR v.score = rule.required_score
          )
        GROUP BY e.song_id, e.country_id, v.score
    ),
    entry_caps AS (
        SELECT rule.song_id, SUM(rule.score_cap)::integer AS score_cap
        FROM rule_matrix rule
        GROUP BY rule.song_id
    ),
    aggregated AS (
        SELECT
            e.country_id,
            e.country_name,
            si.id AS show_id,
            e.song_id,
            e.source_year,
            e.entry_number,
            e.running_order,
            si.show_name,
            si.short_name,
            si.year_id,
            GREATEST(
                COALESCE(SUM(pc.score * pc.cnt), 0)
                - COALESCE(
                    CASE
                        WHEN NOT v_penalizes_non_voters THEN 0
                        WHEN p_result_mode = 'revote' THEN e.revote_penalty
                        ELSE e.penalty
                    END,
                    0
                ),
                0
            ) AS total_points,
            COALESCE(SUM(pc.cnt), 0) AS total_votes_received,
            COALESCE(
                JSONB_OBJECT_AGG(pc.score::text, pc.cnt ORDER BY pc.score DESC)
                    FILTER (WHERE pc.score IS NOT NULL),
                '{}'::jsonb
            ) AS point_distribution,
            COALESCE(
                STRING_AGG(
                    LPAD(pc.score::text, 10, '0') || ':'
                        || LPAD(pc.cnt::text, 20, '0'),
                    ',' ORDER BY pc.score DESC
                ) FILTER (WHERE pc.score IS NOT NULL),
                ''
            ) AS countback_string,
            (SELECT total_valid FROM totals) AS total_voters,
            COALESCE(ec.score_cap, 0) AS adjusted_max_possible_points_calc,
            CASE
                WHEN v_max_point IS NULL THEN 0
                WHEN v_ws250 THEN v_max_point * (SELECT total_valid FROM totals)
                WHEN si.year_id IS NULL OR si.year_id < 0 OR si.year_id >= 1979
                    THEN v_max_point * (SELECT total_valid FROM totals)
                WHEN (si.year_id BETWEEN 1966 AND 1978)
                     OR (si.year_id = 1965 AND si.short_name = 'f')
                    THEN v_max_point * GREATEST(
                        (SELECT total_valid FROM totals) - COALESCE(vbc.cnt, 0),
                        0
                    )
                WHEN si.year_id = 1960
                    THEN v_max_point * GREATEST(
                        (SELECT total_valid FROM totals) - COALESCE(vbc.cnt, 0),
                        0
                    ) + COALESCE(vbc.cnt, 0)
                ELSE v_max_point * GREATEST(
                    (SELECT total_valid FROM totals) - COALESCE(vbc.cnt, 0),
                    0
                )
            END AS max_possible_points_calc
        FROM si
        CROSS JOIN entries e
        LEFT JOIN point_counts pc ON pc.song_id = e.song_id
        LEFT JOIN voters_by_country vbc ON vbc.country_id = e.country_id
        LEFT JOIN entry_caps ec ON ec.song_id = e.song_id
        GROUP BY
            e.country_id, e.country_name, si.id, e.song_id, e.source_year, e.entry_number,
            e.running_order,
            e.penalty, e.revote_penalty, si.show_name, si.short_name,
            si.year_id, vbc.cnt, ec.score_cap
    ),
    ranked AS (
        SELECT
            a.*,
            ROW_NUMBER() OVER (
                ORDER BY
                    total_points DESC,
                    total_votes_received DESC,
                    countback_string DESC,
                    CASE WHEN v_ws250 THEN source_year >= 0 END,
                    CASE WHEN v_ws250 THEN abs(source_year) END,
                    CASE WHEN v_ws250 THEN country_id END,
                    CASE WHEN v_ws250 THEN entry_number END,
                    running_order ASC NULLS LAST,
                    song_id ASC
            ) AS place,
            COUNT(*) OVER () AS total_countries
        FROM aggregated a
    ),
    normalized AS (
        SELECT
            r.*,
            v_system_sum::numeric * r.total_voters
                / NULLIF(r.total_countries, 0) AS points_midpoint_calc
        FROM ranked r
    )
    INSERT INTO country_show_results (
        country_id, country_name, show_id, show_name, short_name, year_id,
        song_id, running_order, total_points, total_votes_received,
        point_distribution, place, total_countries, placement_percentage,
        max_possible_points, points_percentage, adjusted_points_percentage,
        adjusted_max_possible_points, points_midpoint, entry_status,
        special_qualifier, max_pts, total_voters, result_mode
    )
    SELECT
        n.country_id,
        n.country_name,
        n.show_id,
        n.show_name,
        n.short_name,
        n.year_id,
        n.song_id,
        n.running_order,
        n.total_points,
        n.total_votes_received,
        n.point_distribution,
        n.place,
        n.total_countries,
        ROUND(
            CASE
                WHEN n.place = n.total_countries THEN 0
                WHEN n.total_countries > 1
                    THEN ((n.total_countries - n.place)::numeric
                        / (n.total_countries - 1)) * 100
                ELSE 100
            END,
            2
        ),
        COALESCE(n.max_possible_points_calc, 0),
        ROUND(
            COALESCE(
                n.total_points::numeric
                    / NULLIF(n.max_possible_points_calc::numeric, 0),
                0
            ) * 100,
            2
        ),
        ROUND(
            calculate_adjusted_points_percentage(
                n.total_points::numeric,
                n.points_midpoint_calc,
                n.adjusted_max_possible_points_calc::numeric
            ),
            2
        ),
        n.adjusted_max_possible_points_calc,
        ROUND(COALESCE(n.points_midpoint_calc, 0), 6),
        CASE WHEN EXISTS (
            SELECT 1 FROM show_progression
            WHERE source_show_id = n.show_id
        ) THEN show_result_progression_status(
            n.show_id, n.song_id, n.place, p_result_mode
        ) ELSE NULL END,
        show_result_special_qualifier(n.show_id, n.song_id, p_result_mode),
        v_max_point,
        n.total_voters,
        p_result_mode
    FROM normalized n;

    GET DIAGNOSTICS v_inserted = ROW_COUNT;
    RAISE NOTICE 'Refreshed % results for show %; rows=%',
        p_result_mode, p_show_id, v_inserted;
END;
$$ LANGUAGE plpgsql;

CREATE OR REPLACE FUNCTION refresh_revote_penalties(p_show_id bigint)
RETURNS void AS $$
DECLARE
    max_point integer;
    penalties_enabled boolean;
BEGIN
    SELECT
        point.max_score,
        show.show_type <> 'ws250' AND rules.penalizes_non_voters
    INTO max_point, penalties_enabled
    FROM show
    JOIN point_system point ON point.id = show.point_system_id
    JOIN voting_ruleset rules ON rules.version = show.revote_ruleset_version
    WHERE show.id = p_show_id;

    UPDATE song_show ss
    SET revote_penalty = CASE
        WHEN NOT COALESCE(penalties_enabled, false) THEN 0
        WHEN song.submitter_id IS NULL THEN 0
        WHEN EXISTS (
            SELECT 1
            FROM vote_set
            WHERE show_id = p_show_id
              AND voter_id = song.submitter_id
              AND result_mode = 'official'
        ) THEN 0
        WHEN EXISTS (
            SELECT 1
            FROM vote_set
            WHERE show_id = p_show_id
              AND voter_id = song.submitter_id
              AND result_mode = 'revote'
        ) THEN 0
        ELSE COALESCE(max_point, 0)
    END
    FROM current_song AS song
    WHERE ss.show_id = p_show_id AND song.id = ss.song_id;
END;
$$ LANGUAGE plpgsql;

CREATE OR REPLACE FUNCTION refresh_year_results(p_year_id bigint)
RETURNS void
LANGUAGE plpgsql
AS $$
BEGIN
    DELETE FROM country_year_results WHERE year_id = p_year_id;

    WITH RECURSIVE paths(source_show_id, target_show_id, distance) AS (
        SELECT source_show_id, target_show_id, 1
        FROM show_progression
        UNION ALL
        SELECT paths.source_show_id, progression.target_show_id, paths.distance + 1
        FROM paths
        JOIN show_progression AS progression
          ON progression.source_show_id = paths.target_show_id
    ),
    show_tiers AS (
        SELECT show.id AS show_id,
               COALESCE(show.show_number, 0) AS show_number,
               COALESCE(MAX(paths.distance), 0) + 1 AS tier
        FROM show
        LEFT JOIN paths ON paths.source_show_id = show.id
        WHERE show.year_id = p_year_id AND show.national_final_id IS NULL
          AND NOT show.hidden
        GROUP BY show.id, show.show_number
    ),
    tiered_shows AS (
        SELECT show_tiers.*,
               COUNT(*) OVER (PARTITION BY tier) AS tier_show_count
        FROM show_tiers
    ),
    score_values AS (
        SELECT DISTINCT scores.value::integer AS score
        FROM country_show_results
        CROSS JOIN LATERAL jsonb_object_keys(point_distribution) AS scores(value)
        WHERE year_id = p_year_id AND result_mode = 'official'
    ),
    candidates AS (
        SELECT csr.*, tiered_shows.tier, tiered_shows.show_number,
               tiered_shows.tier_show_count,
               ROW_NUMBER() OVER (
                   PARTITION BY csr.song_id
                   ORDER BY tiered_shows.tier, csr.place, csr.show_id
               ) AS reached_order,
               csr.total_points::numeric
                   / NULLIF(csr.max_possible_points, 0) AS points_share,
               csr.total_votes_received::numeric
                   / NULLIF(csr.total_voters, 0) AS voter_share,
               (
                   SELECT ARRAY_AGG(
                       COALESCE(
                           (csr.point_distribution ->> score_values.score::text)::numeric,
                           0
                       ) / NULLIF(csr.total_voters, 0)
                       ORDER BY score_values.score DESC
                   )
                   FROM score_values
               ) AS countback
        FROM country_show_results AS csr
        JOIN tiered_shows ON tiered_shows.show_id = csr.show_id
        WHERE csr.year_id = p_year_id AND csr.result_mode = 'official'
    ),
    reached AS (
        SELECT * FROM candidates WHERE reached_order = 1
    ),
    all_ranked AS (
        SELECT country_id, country_name, year_id, song_id,
               ROW_NUMBER() OVER (
                   ORDER BY tier,
                            CASE WHEN tier_show_count = 1 THEN place END,
                            CASE WHEN tier_show_count > 1 THEN points_share END
                                DESC NULLS LAST,
                            CASE WHEN tier_show_count > 1 THEN voter_share END
                                DESC NULLS LAST,
                            CASE WHEN tier_show_count > 1 THEN countback END
                                DESC NULLS LAST,
                            running_order NULLS LAST, show_number, song_id
               )::integer AS place
        FROM reached
    ),
    totals AS (
    SELECT COUNT(*) AS total_countries FROM all_ranked
    )
    INSERT INTO country_year_results
    (country_id, country_name, year_id, song_id,
    place, total_countries, placement_percentage)
    SELECT
    ar.country_id,
    ar.country_name,
    ar.year_id,
    ar.song_id,
    ar.place,
    t.total_countries,
    CASE
    WHEN t.total_countries = 1 THEN 100
    ELSE ROUND(
    ((t.total_countries - ar.place)::numeric
    / (t.total_countries - 1)::numeric) * 100,
    3)
    END AS placement_percentage
    FROM all_ranked ar
    CROSS JOIN totals t
    ORDER BY ar.place;
END;
$$;

CREATE OR REPLACE FUNCTION sync_ws250_song(
    p_show_id bigint, p_song_id bigint
)
RETURNS void AS $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM show WHERE id = p_show_id AND show_type = 'ws250'
    ) THEN
        RETURN;
    END IF;
    IF EXISTS (
        SELECT 1 FROM vote
        JOIN vote_set ON vote_set.id = vote.vote_set_id
        WHERE vote_set.show_id = p_show_id AND vote.song_id = p_song_id
    ) THEN
        INSERT INTO song_show (show_id, song_id)
        VALUES (p_show_id, p_song_id)
        ON CONFLICT (song_id, show_id) DO NOTHING;
    ELSE
        DELETE FROM song_show WHERE show_id = p_show_id AND song_id = p_song_id;
    END IF;
END;
$$ LANGUAGE plpgsql;

CREATE OR REPLACE FUNCTION sync_ws250_song_from_vote()
RETURNS trigger AS $$
DECLARE
    v_show_id bigint;
BEGIN
    IF TG_OP <> 'INSERT' THEN
        SELECT show_id INTO v_show_id FROM vote_set WHERE id = OLD.vote_set_id;
        PERFORM sync_ws250_song(v_show_id, OLD.song_id);
    END IF;
    IF TG_OP <> 'DELETE' AND (
        TG_OP <> 'UPDATE' OR NEW.vote_set_id IS DISTINCT FROM OLD.vote_set_id
        OR NEW.song_id IS DISTINCT FROM OLD.song_id
    ) THEN
        SELECT show_id INTO v_show_id FROM vote_set WHERE id = NEW.vote_set_id;
        PERFORM sync_ws250_song(v_show_id, NEW.song_id);
    END IF;
    RETURN COALESCE(NEW, OLD);
END;
$$ LANGUAGE plpgsql;

CREATE OR REPLACE FUNCTION sync_ws250_songs_from_vote_set()
RETURNS trigger AS $$
DECLARE
    v_song_id bigint;
BEGIN
    FOR v_song_id IN SELECT song_id FROM vote WHERE vote_set_id = NEW.id LOOP
        PERFORM sync_ws250_song(OLD.show_id, v_song_id);
        PERFORM sync_ws250_song(NEW.show_id, v_song_id);
    END LOOP;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

DROP TRIGGER IF EXISTS trg_maintain_ws250_song_on_vote ON vote;
CREATE TRIGGER trg_maintain_ws250_song_on_vote
    AFTER INSERT OR UPDATE OF vote_set_id, song_id OR DELETE ON vote
    FOR EACH ROW EXECUTE FUNCTION sync_ws250_song_from_vote();

DROP TRIGGER IF EXISTS trg_maintain_ws250_songs_on_vote_set ON vote_set;
CREATE TRIGGER trg_maintain_ws250_songs_on_vote_set
    AFTER UPDATE OF show_id ON vote_set
    FOR EACH ROW WHEN (OLD.show_id IS DISTINCT FROM NEW.show_id)
    EXECUTE FUNCTION sync_ws250_songs_from_vote_set();

CREATE OR REPLACE FUNCTION trigger_queue_show_result_refresh_from_song()
RETURNS trigger AS $$
DECLARE
    v_show_id bigint;
BEGIN
    FOR v_show_id IN SELECT show_id FROM song_show WHERE song_id = NEW.id LOOP
        PERFORM queue_show_result_refresh(v_show_id, 'official');
    END LOOP;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

CREATE OR REPLACE FUNCTION trigger_queue_show_result_refresh_from_song_data()
RETURNS trigger AS $$
DECLARE
    v_show_id bigint;
BEGIN
    FOR v_show_id IN SELECT show_id FROM song_show WHERE song_id = NEW.song_id LOOP
        PERFORM queue_show_result_refresh(v_show_id, 'official');
    END LOOP;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

CREATE OR REPLACE FUNCTION trigger_queue_show_result_refresh_from_show()
RETURNS trigger AS $$
BEGIN
    IF ROW(OLD.point_system_id, OLD.metadata, OLD.year_id, OLD.voting_ruleset_version,
           OLD.revote_ruleset_version) IS DISTINCT FROM
       ROW(NEW.point_system_id, NEW.metadata, NEW.year_id, NEW.voting_ruleset_version,
           NEW.revote_ruleset_version) THEN
        PERFORM queue_show_result_refresh(NEW.id, 'official');
    END IF;
    IF OLD.hidden IS DISTINCT FROM NEW.hidden OR OLD.year_id IS DISTINCT FROM NEW.year_id THEN
        IF EXISTS (SELECT 1 FROM year WHERE id = OLD.year_id AND status = 'closed') THEN
            PERFORM refresh_year_results(OLD.year_id);
        END IF;
        IF OLD.year_id IS DISTINCT FROM NEW.year_id
           AND EXISTS (SELECT 1 FROM year WHERE id = NEW.year_id AND status = 'closed') THEN
            PERFORM refresh_year_results(NEW.year_id);
        END IF;
    END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

DROP TRIGGER IF EXISTS trg_queue_show_result_refresh_on_song ON song;
CREATE TRIGGER trg_queue_show_result_refresh_on_song
    AFTER UPDATE OF year_id, country_id, entry_number ON song
    FOR EACH ROW
    WHEN (ROW(OLD.year_id, OLD.country_id, OLD.entry_number) IS DISTINCT FROM
          ROW(NEW.year_id, NEW.country_id, NEW.entry_number))
    EXECUTE FUNCTION trigger_queue_show_result_refresh_from_song();

DROP TRIGGER IF EXISTS trg_queue_show_result_refresh_on_song_data ON song_data;
CREATE TRIGGER trg_queue_show_result_refresh_on_song_data
    AFTER INSERT ON song_data
    FOR EACH ROW EXECUTE FUNCTION trigger_queue_show_result_refresh_from_song_data();

DROP TRIGGER IF EXISTS trg_queue_show_result_refresh_on_show ON show;
CREATE TRIGGER trg_queue_show_result_refresh_on_show
    AFTER UPDATE OF point_system_id, metadata, year_id, voting_ruleset_version,
                    revote_ruleset_version, hidden ON show
    FOR EACH ROW EXECUTE FUNCTION trigger_queue_show_result_refresh_from_show();

COMMIT;

from ..db import get_db


def _load_archives(
    cursor, national_final_ids: list[int]
) -> tuple[dict[int, dict], dict[int, dict]]:
    cursor.execute(
        """
        SELECT show.national_final_id, show.show_type, show.short_name, show.show_name,
               result.song_id, result.show_id, result.place, result.total_points,
               result.total_countries, result.placement_percentage,
               result.points_percentage, result.entry_status, result.special_qualifier
        FROM country_show_results AS result
        JOIN show ON show.id = result.show_id
        JOIN song_show ON song_show.show_id = result.show_id
                     AND song_show.song_id = result.song_id
        JOIN national_final_song ON national_final_song.song_id = result.song_id
          AND national_final_song.national_final_id = show.national_final_id
        WHERE show.national_final_id = ANY(%s)
          AND show.status = 'full' AND NOT show.hidden
          AND result.result_mode = 'official'
        ORDER BY show.id, result.place
        """,
        (national_final_ids,),
    )
    stages: dict[int, dict] = {}
    for result in cursor.fetchall():
        stages.setdefault(result["national_final_id"], {}).setdefault(
            result["song_id"], {}
        )[result["show_id"]] = result

    cursor.execute(
        """
        WITH RECURSIVE scoped_progression AS (
            SELECT progression.source_show_id, progression.target_show_id
            FROM show_progression AS progression
            JOIN show AS source ON source.id = progression.source_show_id
            JOIN show AS target ON target.id = progression.target_show_id
            WHERE source.national_final_id = ANY(%s)
              AND target.national_final_id = source.national_final_id
              AND NOT source.hidden AND NOT target.hidden
        ), paths(source_show_id, target_show_id, distance) AS (
            SELECT source_show_id, target_show_id, 1 FROM scoped_progression
            UNION ALL
            SELECT paths.source_show_id, progression.target_show_id, paths.distance + 1
            FROM paths
            JOIN scoped_progression AS progression
              ON progression.source_show_id = paths.target_show_id
        ), show_tiers AS (
            SELECT show.id AS show_id, show.national_final_id,
                   COALESCE(show.show_number, 0) AS show_number,
                   COALESCE(MAX(paths.distance), 0) + 1 AS tier
            FROM show
            JOIN national_final ON national_final.id = show.national_final_id
            LEFT JOIN paths ON paths.source_show_id = show.id
            WHERE show.national_final_id = ANY(%s)
              AND show.status = 'full' AND NOT show.hidden
              AND national_final.status = 'finished'
            GROUP BY show.id, show.show_number
        ), tiered_shows AS (
            SELECT show_tiers.*,
                   COUNT(*) OVER (PARTITION BY national_final_id, tier) AS tier_show_count
            FROM show_tiers
        ), published_results AS (
            SELECT result.*, show.national_final_id
            FROM country_show_results AS result
            JOIN show ON show.id = result.show_id
            JOIN tiered_shows ON tiered_shows.show_id = result.show_id
            JOIN song_show ON song_show.show_id = result.show_id
                         AND song_show.song_id = result.song_id
            JOIN national_final_song ON national_final_song.song_id = result.song_id
              AND national_final_song.national_final_id = show.national_final_id
            WHERE result.result_mode = 'official'
        ), score_values AS (
            SELECT national_final_id,
                   GENERATE_SERIES(COALESCE(MAX(max_pts), 0), 1, -1) AS score
            FROM published_results
            GROUP BY national_final_id
        ), candidates AS (
            SELECT result.national_final_id, result.song_id, result.show_id,
                   result.place AS show_place, result.total_points, result.points_percentage,
                   result.total_votes_received, result.running_order,
                   show.short_name AS reached_show, show.show_name AS reached_show_name,
                   tiered_shows.tier, tiered_shows.show_number, tiered_shows.tier_show_count,
                   result.total_points::numeric
                       / NULLIF(result.max_possible_points, 0) AS points_share,
                   result.total_votes_received::numeric
                       / NULLIF(result.total_voters, 0) AS voter_share,
                   (
                       SELECT ARRAY_AGG(
                           COALESCE(
                               (result.point_distribution ->> score_values.score::text)::numeric,
                               0
                           ) / NULLIF(result.total_voters, 0)
                           ORDER BY score_values.score DESC
                       )
                       FROM score_values
                       WHERE score_values.national_final_id = result.national_final_id
                   ) AS countback,
                   ROW_NUMBER() OVER (
                       PARTITION BY result.national_final_id, result.song_id
                       ORDER BY tiered_shows.tier, result.place, result.show_id
                   ) AS reached_order
            FROM published_results AS result
            JOIN tiered_shows ON tiered_shows.show_id = result.show_id
            JOIN show ON show.id = result.show_id
        ), reached AS (
            SELECT * FROM candidates WHERE reached_order = 1
        )
        SELECT reached.*,
               COUNT(*) OVER (PARTITION BY national_final_id)::integer AS total_countries,
               ROW_NUMBER() OVER (
                   PARTITION BY national_final_id
                   ORDER BY tier,
                            CASE WHEN tier_show_count = 1 THEN show_place END,
                            CASE WHEN tier_show_count > 1 THEN points_share END
                                DESC NULLS LAST,
                            CASE WHEN tier_show_count > 1 THEN voter_share END
                                DESC NULLS LAST,
                            CASE WHEN tier_show_count > 1 THEN countback END
                                DESC NULLS LAST,
                            running_order NULLS LAST, show_number, song_id
               )::integer AS overall_place
        FROM reached
        ORDER BY national_final_id, overall_place
        """,
        (national_final_ids, national_final_ids),
    )
    rankings: dict[int, dict] = {}
    for result in cursor.fetchall():
        rankings.setdefault(result["national_final_id"], {})[result["song_id"]] = result
    return rankings, stages


def get_national_final_archive(cursor, nf: dict) -> tuple[dict[int, dict], dict[int, dict]]:
    rankings, stages = _load_archives(cursor, [nf["id"]])
    return rankings.get(nf["id"], {}), stages.get(nf["id"], {})


def get_national_final_results_for_songs(song_ids: list[int]) -> dict[int, dict[int, dict]]:
    if not song_ids:
        return {}
    cursor = get_db().cursor()
    cursor.execute(
        "SELECT DISTINCT national_final_id FROM national_final_song WHERE song_id = ANY(%s)",
        (song_ids,),
    )
    national_final_ids = [row["national_final_id"] for row in cursor.fetchall()]
    if not national_final_ids:
        return {}
    rankings, stages = _load_archives(cursor, national_final_ids)
    results: dict[int, dict[int, dict]] = {}
    requested = set(song_ids)
    for national_final_id, song_stages in stages.items():
        for song_id, shows in song_stages.items():
            if song_id not in requested:
                continue
            columns = results.setdefault(national_final_id, {}).setdefault(song_id, {})
            for result in shows.values():
                category = result["show_type"]
                if category in {"f", "sc", "sf"} and category not in columns:
                    columns[category] = {
                        "pts": result["total_points"],
                        "place": result["place"],
                        "total_countries": result["total_countries"],
                        "placement_percentage": result["placement_percentage"],
                        "show_name": result["show_name"],
                        "short_name": result["short_name"],
                        "special_qualifier": result["special_qualifier"],
                    }
            ranking = rankings.get(national_final_id, {}).get(song_id)
            if ranking:
                total = ranking["total_countries"]
                place = ranking["overall_place"]
                columns["year"] = {
                    "place": place,
                    "total_countries": total,
                    "placement_percentage": (
                        100 if total == 1 else (total - place) / (total - 1) * 100
                    ),
                }
    return results

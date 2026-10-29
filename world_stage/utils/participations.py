from fractions import Fraction
from typing import TypedDict

from ..db import get_db

DOUBLE_ENTRY_LIMIT_MESSAGE = (
    "Your double-entry percentage is above two thirds. "
    "You can only submit new entries for specials and national finals."
)


class DoubleEntryStats(TypedDict):
    double_entry_years: int
    participation_years: int
    score: float
    percentage: float | None
    regular_submissions_blocked: bool


def get_double_entry_stats(user_id: int) -> DoubleEntryStats:
    cursor = get_db().cursor()
    cursor.execute(
        """
        WITH entry_years AS (
            SELECT song.year_id, COUNT(*) AS entry_count
            FROM current_song AS song
            WHERE song.submitter_id = %(user_id)s
              AND song.year_id >= 1995
              AND song.main_participant
              AND NOT song.is_placeholder
            GROUP BY song.year_id
        ),
        voting_years AS (
            SELECT show.year_id, COUNT(DISTINCT show.id) AS voted_shows
            FROM vote_set
            JOIN show ON show.id = vote_set.show_id
            WHERE vote_set.voter_id = %(user_id)s
              AND vote_set.result_mode = 'official'
              AND show.year_id >= 1995
              AND show.national_final_id IS NULL
              AND NOT show.hidden
            GROUP BY show.year_id
        ),
        show_years AS (
            SELECT show.year_id, COUNT(*) AS total_shows
            FROM show
            WHERE show.year_id >= 1995
              AND show.national_final_id IS NULL
              AND NOT show.hidden
            GROUP BY show.year_id
        ),
        participation_years AS (
            SELECT year_id FROM entry_years
            UNION
            SELECT year_id FROM voting_years
        )
        SELECT COALESCE(entry_years.entry_count, 0) AS entry_count,
               voting_years.voted_shows, show_years.total_shows
        FROM participation_years
        LEFT JOIN entry_years USING (year_id)
        LEFT JOIN voting_years USING (year_id)
        LEFT JOIN show_years USING (year_id)
        """,
        {"user_id": user_id},
    )
    years = cursor.fetchall()
    double_entry_years = sum(year["entry_count"] >= 2 for year in years)
    participation_years = len(years)
    score = Fraction(double_entry_years) - sum(
        Fraction(year["voted_shows"], year["total_shows"])
        for year in years if year["entry_count"] == 0
    )
    return {
        "double_entry_years": double_entry_years,
        "participation_years": participation_years,
        "score": float(score),
        "percentage": (
            float(100 * score / participation_years)
            if participation_years
            else None
        ),
        "regular_submissions_blocked": 3 * score > 2 * participation_years,
    }

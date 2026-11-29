import re

from ..db import fetchone, get_db
from .types import Country, ShowData
from .voting import get_point_system

YEAR_ID_RE = re.compile(r"-?\d{1,18}")
MEDIA_SPECIAL_ID_RE = re.compile(r"0\d{3}")
SHOW_KEY_RE = re.compile(r"(-?\d+|[A-Za-z][A-Za-z0-9]*)-(.+)")


def get_show_id(show: str, year: int | None = None) -> ShowData | None:
    """Find a show by its local key in ``year``, or by its full key without ``year``."""
    if year is None:
        match = SHOW_KEY_RE.fullmatch(show)
        year = resolve_year_key(match[1]) if match else None
        if year is None:
            return None
        show = match[2]

    db = get_db()
    cursor = db.cursor()

    cursor.execute(
        """
        SELECT show.id, show.year_id, show.point_system_id, show.show_name,
               show.short_name AS local_short_name, show.national_final_id,
               national_final.short_name AS national_final_short_name,
               national_final.name AS national_final_name,
               national_final.owner_id AS national_final_owner_id,
               national_final.owner_country_id AS national_final_country_id,
               national_final.status AS national_final_status,
               COALESCE((
                   SELECT jsonb_agg(
                       jsonb_build_object(
                           'target_show_id', progression.target_show_id,
                           'target_short_name', target.short_name,
                           'target_name', target.show_name,
                           'qualifier_count', progression.qualifier_count,
                           'priority', progression.priority
                       ) ORDER BY progression.priority
                   )
                   FROM show_progression AS progression
                   JOIN show AS target ON target.id = progression.target_show_id
                   WHERE progression.source_show_id = show.id
               ), '[]'::jsonb) AS progressions,
               show.voting_opens, show.voting_closes, show.predictions_close, show.date,
               show.status, year.special_short_name,
               show.voting_ruleset_version, show.revote_ruleset_version,
               official_rules.penalizes_non_voters,
               revote_rules.penalizes_non_voters AS revote_penalizes_non_voters
        FROM show
        JOIN year ON year.id = show.year_id
        LEFT JOIN national_final ON national_final.id = show.national_final_id
        JOIN voting_ruleset official_rules
          ON official_rules.version = show.voting_ruleset_version
        JOIN voting_ruleset revote_rules
          ON revote_rules.version = show.revote_ruleset_version
        WHERE show.year_id = %s
          AND COALESCE(national_final.short_name || '-', '') || show.short_name = %s
    """,
        (year, show),
    )

    show_row = cursor.fetchone()
    if show_row:
        show_id = show_row["id"]
        year_id = show_row["year_id"]
        point_system_id = show_row["point_system_id"]
        show_name = show_row["show_name"]
        resolved_short_name = show_row["local_short_name"]
        if show_row["national_final_short_name"]:
            resolved_short_name = (
                f"{show_row['national_final_short_name']}-{resolved_short_name}"
            )
        voting_opens = show_row["voting_opens"]
        voting_closes = show_row["voting_closes"]
        predictions_close = show_row["predictions_close"]
        status = show_row["status"]
    else:
        return None

    points = get_points_for_system(point_system_id)

    ret = ShowData(
        id=show_id,
        points=list(points),
        point_system_id=point_system_id,
        name=show_name,
        short_name=resolved_short_name,
        voting_opens=voting_opens,
        voting_closes=voting_closes,
        predictions_close=predictions_close,
        date=show_row["date"],
        year=year_id,
        special_short_name=show_row["special_short_name"],
        status=status,
        voting_ruleset_version=show_row["voting_ruleset_version"],
        revote_ruleset_version=show_row["revote_ruleset_version"],
        penalizes_non_voters=show_row["penalizes_non_voters"],
        revote_penalizes_non_voters=show_row["revote_penalizes_non_voters"],
        local_short_name=show_row["local_short_name"],
        national_final_id=show_row["national_final_id"],
        national_final_short_name=show_row["national_final_short_name"],
        national_final_name=show_row["national_final_name"],
        national_final_owner_id=show_row["national_final_owner_id"],
        national_final_country_id=show_row["national_final_country_id"],
        national_final_status=show_row["national_final_status"],
        progressions=show_row["progressions"],
        point_system=get_point_system(point_system_id) or {"kind": "ranked"},
    )

    return ret


def get_points_for_system(point_system_id: int) -> list[int]:
    system = get_point_system(point_system_id)
    return system["metadata"]["points"] if system and system["kind"] == "ranked" else []


def get_countries(only_participating: bool = False) -> list[Country]:
    if only_participating:
        query = """
            SELECT id, name, is_participating, cc3 FROM country
            WHERE is_participating AND id <> 'XX' ORDER BY name"""
    else:
        query = "SELECT id, name, is_participating, cc3 FROM country WHERE id <> 'XX' ORDER BY name"
    db = get_db()
    cursor = db.cursor()

    cursor.execute(query)
    countries = [
        Country(
            cc=row["id"],
            name=row["name"],
            is_participating=bool(row["is_participating"]),
            cc3=row["cc3"],
        )
        for row in cursor.fetchall()
    ]
    return countries


def get_year_placements(year: int) -> dict[int, int]:
    """Return {song_id: place} from country_year_results for a closed year."""
    db = get_db()
    cursor = db.cursor()
    cursor.execute(
        """
        SELECT song_id, place FROM country_year_results WHERE year_id = %s
    """,
        (year,),
    )
    return {row["song_id"]: row["place"] for row in cursor.fetchall()}


def get_years() -> list[int]:
    db = get_db()
    cursor = db.cursor()
    cursor.execute("""
        SELECT id FROM year
    """)
    return list(map(lambda x: x["id"], cursor.fetchall()))


def get_closed_years() -> list[int]:
    """Return closed positive year ids in ascending order, for range pickers."""
    db = get_db()
    cursor = db.cursor()
    cursor.execute("""
        SELECT id FROM year
        WHERE id > 0 AND status = 'closed'
        ORDER BY id
    """)
    return [row["id"] for row in cursor]


def resolve_year_key(key: str | int) -> int | None:
    """Return the ID of the year with this numeric ID, media ID or special short name in any case.

    A media ID is a special's ID as four digits without the sign, as in ``0005``.
    """
    key = str(key)
    if MEDIA_SPECIAL_ID_RE.fullmatch(key):
        key = f"-{int(key)}"
    if YEAR_ID_RE.fullmatch(key):
        row = get_db().execute("SELECT id FROM year WHERE id = %s", (int(key),)).fetchone()
    else:
        row = get_db().execute(
            "SELECT id FROM year WHERE LOWER(special_short_name) = LOWER(%s)", (key,)
        ).fetchone()
    return row["id"] if row else None


def get_years_grouped() -> dict:
    """Return years split into groups for display in submission forms:
    - open: submissions_open, ascending
    - closed: not submissions_open, ascending
    - specials: negative IDs with their special_name / special_short_name
    """
    db = get_db()
    cursor = db.cursor()
    cursor.execute("""
        SELECT id, submissions_open, special_name, special_short_name
        FROM year
        ORDER BY id
    """)
    open_years: list[int] = []
    closed_years: list[int] = []
    specials: list[dict] = []
    for row in cursor.fetchall():
        if row["id"] < 0:
            specials.append(
                {
                    "id": row["id"],
                    "special_name": row["special_name"],
                    "special_short_name": row["special_short_name"],
                }
            )
        elif row["submissions_open"]:
            open_years.append(row["id"])
        else:
            closed_years.append(row["id"])
    return {"open": open_years, "closed": closed_years, "specials": specials}


def get_year_countries(
    year: int, *, sort_by_priority: bool = False, host: bool = True
) -> list[dict]:
    db = get_db()
    cursor = db.cursor()

    order_by = "priority" if sort_by_priority else "country.name"

    add = ""
    if not host:
        add = "AND country.id <> year.host_id"

    cursor.execute(
        f"""
        SELECT country.id AS cc, country.name, country.pot,
               song.submitter_id AS submitter
        FROM current_song AS song
        JOIN country ON song.country_id = country.id
        JOIN year ON song.year_id = year.id {add}
        WHERE song.year_id = %s
        ORDER BY {order_by}
    """,
        (year,),
    )
    countries = cursor.fetchall()

    return countries


def get_year_shows(year: int, pattern: str = "") -> list[dict]:
    db = get_db()
    cursor = db.cursor()

    cursor.execute(
        """
        SELECT show.show_name, show.short_name FROM show
        JOIN show_types ON show_types.id = show.show_type
        WHERE year_id = %s AND national_final_id IS NULL AND NOT show.hidden
          AND LOWER(short_name) LIKE LOWER(%s)
        ORDER BY show_types.sort_order, show.show_number NULLS FIRST, show.id
    """,
        (year, pattern + "%"),
    )

    shows = cursor.fetchall()

    return shows


def get_vote_count_for_show(show_id: int) -> int:
    db = get_db()
    cursor = db.cursor()

    cursor.execute(
        """
        SELECT COUNT(*) AS c FROM vote_set
        WHERE show_id = %s AND result_mode = 'official'
    """,
        (show_id,),
    )
    count = fetchone(cursor)["c"]
    return count


def resolve_country_code(code: str) -> str | None:
    """Resolve a country code (cc2 or cc3) to the canonical cc2 id. Returns None if not found."""
    db = get_db()
    cursor = db.cursor()
    cursor.execute(
        """
        SELECT id FROM country
        WHERE id = %(cc)s OR cc3 = %(cc)s
    """,
        {"cc": code},
    )
    row = cursor.fetchone()
    return row["id"] if row else None


def get_country_name(country_id: str) -> str:
    db = get_db()
    cursor = db.cursor()

    cursor.execute(
        """
        SELECT name FROM country
        WHERE id = %(cc)s OR cc3 = %(cc)s
    """,
        {"cc": country_id},
    )
    country_name = cursor.fetchone()
    if country_name:
        return country_name["name"]
    return "Unknown"

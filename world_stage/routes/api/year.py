from flask import Blueprint, request

from world_stage.db import get_db
from world_stage.models import Country, Year
from world_stage.routes.member import get_countries as get_submission_countries
from world_stage.utils import (
    ErrorID,
    UserPermissions,
    err,
    get_api_auth,
    require_api_auth,
    resolve_year_key,
    resp,
    url_bool,
)

from .metadata import metadata_response
from .song import _fetch_year_song_list, _song_list_rows_to_json

bp = Blueprint("year", __name__, url_prefix="/year")


@bp.get("/")
def index():
    kind = request.args.get("type", "")

    match kind:
        case "open" | "closed" | "ongoing":
            status = kind
        case _:
            status = None

    db = get_db()
    cursor = db.cursor()

    if status is not None:
        cursor.execute(
            """
SELECT year.id, year.special_name, year.special_short_name,
       year.status, year.submissions_open,
       year.host_id, country.name, country.cc3
FROM year
LEFT OUTER JOIN country ON year.host_id = country.id
WHERE year.status = %s
ORDER BY year.id
""",
            (status,),
        )
    else:
        cursor.execute("""
SELECT year.id, year.special_name, year.special_short_name,
       year.status, year.submissions_open,
       year.host_id, country.name, country.cc3
FROM year
LEFT OUTER JOIN country ON year.host_id = country.id
ORDER BY year.id
""")

    data = [
        Year(
            year=val["id"],
            special_name=val["special_name"],
            special_short_name=val["special_short_name"],
            status=val["status"],
            submissions_open=val["submissions_open"],
            host=Country(id=val["host_id"], cc3=val["cc3"], name=val["name"])
            if val["host_id"] is not None
            else None,
        ).to_json()
        for val in cursor.fetchall()
    ]
    return resp(data)


@bp.get("/<key>")
def year(key: str):
    id = resolve_year_key(key)
    if id is None:
        return err(ErrorID.NOT_FOUND, f"Year {key} not found")

    cursor = get_db().cursor()
    cursor.execute(
        """
SELECT year.id, year.special_name, year.special_short_name,
       year.status, year.submissions_open,
       year.host_id, country.name, country.cc3,
       COUNT(song.is_placeholder) FILTER(WHERE song.is_placeholder = false) AS entries,
       COUNT(song.is_placeholder) FILTER(WHERE song.is_placeholder = true) AS placeholders
FROM year
LEFT OUTER JOIN country ON year.host_id = country.id
LEFT JOIN current_song AS song ON song.year_id = year.id AND song.main_participant
WHERE year.id = %s
GROUP BY year.id, country.id
ORDER BY year.id
""",
        (id,),
    )

    val = cursor.fetchone()
    data = Year(
        year=val["id"],
        special_name=val["special_name"],
        special_short_name=val["special_short_name"],
        status=val["status"],
        submissions_open=val["submissions_open"],
        entry_count=val["entries"],
        placeholder_count=val["placeholders"],
        host=Country(id=val["host_id"], cc3=val["cc3"], name=val["name"])
        if val["host_id"] is not None
        else None,
    ).to_json()
    return resp(data)


@bp.get("/<key>/songs")
def songs(key: str):
    id = resolve_year_key(key)
    if id is None:
        return err(ErrorID.NOT_FOUND, f"Year {key} not found")
    return resp(_song_list_rows_to_json(_fetch_year_song_list(get_db().cursor(), id)))


@bp.get("/<key>/metadata")
def year_metadata(key: str):
    return metadata_response("year", resolve_year_key(key))


@bp.route("/<key>/metadata", methods=["POST", "PATCH", "PUT"])
@require_api_auth
def set_year_metadata(key: str, auth):
    if not auth[2].can_view_restricted:
        return err(ErrorID.FORBIDDEN, "Admin access required")
    return metadata_response("year", resolve_year_key(key), write=True)


@bp.get("/<key>/submission-countries")
def submission_countries(key: str):
    year = resolve_year_key(key)
    if year is None:
        return err(ErrorID.NOT_FOUND, f"Year {key} not found")
    auth = get_api_auth()
    user_id = auth[0] if auth else None
    permissions = auth[2] if auth else UserPermissions()
    show_all = request.args.get("all", default=permissions.can_edit, type=url_bool)

    countries = get_submission_countries(year, user_id, all=show_all)
    return resp(countries)

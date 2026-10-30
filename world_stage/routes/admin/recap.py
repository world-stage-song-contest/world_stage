import csv
import io
import json
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import PurePosixPath
from typing import Any, Literal, LiteralString
from urllib.parse import urlsplit

from flask import Response, request

from ...db import get_db
from ...utils import (
    render_template,
)
from ...utils.show_metadata import get_show_segments, is_media_url
from .common import bp


@bp.get("/recapdata")
def recap_data():
    return render_template("admin/recap_data.html")


class BadRecapRequestError(ValueError):
    pass


def _require(condition: bool, msg: str) -> None:
    if not condition:
        raise BadRecapRequestError(msg)


def _parse_year(s: str) -> int:
    _require(
        len(s) == 4 and s.isdigit(), f"Year '{s}' is invalid. It needs to have exactly four digits."
    )
    return int(s)


def _parse_show_key(s: str) -> tuple[int, str]:
    try:
        year_s, short_name = s.split("-", 1)
    except ValueError as err:
        raise BadRecapRequestError(f"Invalid number of dashes in the value '{s}'") from err

    year = _parse_year(year_s)
    _require(bool(short_name), f"Invalid show name '{short_name}' in show '{s}'")
    return year, short_name


def _lookup_many(
    cursor,
    sql: LiteralString,
    params_list: Sequence[tuple[Any, ...]],
    *,
    not_found_msg: Callable[[tuple[Any, ...]], str],
) -> list[int]:
    out: list[int] = []
    for params in params_list:
        cursor.execute(sql, params)
        row = cursor.fetchone()
        if not row:
            raise BadRecapRequestError(not_found_msg(params))
        out.append(row["id"])
    return out


@dataclass(frozen=True)
class Spec:
    parse: Callable[[list[str], Any], Any]  # (form_data, cursor) -> param
    sql: LiteralString


def _parse_show_ids(form_data: list[str], cursor) -> list[int]:
    keys = [_parse_show_key(s) for s in form_data]
    params = [(year, short_name, short_name) for year, short_name in keys]
    return _lookup_many(
        cursor,
        """
        SELECT show.id
        FROM show
        LEFT JOIN national_final ON national_final.id = show.national_final_id
        WHERE show.year_id = %s
          AND (
              (show.national_final_id IS NULL AND show.short_name = %s)
              OR
              (show.national_final_id IS NOT NULL
               AND national_final.short_name || '-' || show.short_name = %s)
          )
        """,
        params,
        not_found_msg=lambda p: f"Show '{p[0]}-{p[1]}' not found",
    )


def _parse_years(form_data: list[str], cursor) -> list[int]:
    return [_parse_year(s) for s in form_data]


def _parse_countries(form_data: list[str], cursor) -> list[str]:
    params_list = [(country, country, country) for country in form_data]
    return _lookup_many(
        cursor,
        """
        SELECT id FROM country
        WHERE LOWER(id) = LOWER(%s)
           OR LOWER(cc3) = LOWER(%s)
           OR LOWER(name) = LOWER(%s)
        LIMIT 1
        """,
        params_list,
        not_found_msg=lambda p: f"Country '{p[0]}' is unknown",
    )


def _parse_submitter_ids(form_data: list[str], cursor) -> list[int]:
    params_list = [(u,) for u in form_data]
    return _lookup_many(
        cursor,
        "SELECT id FROM account WHERE LOWER(username) = LOWER(%s)",
        params_list,
        not_found_msg=lambda p: f"User '{p[0]}' is unknown",
    )


_SQL_SHOW = """
WITH song_data AS (
    SELECT DISTINCT ON (song.id, show.id)
           show.id as show_id, show.year_id AS year, account.username AS submitter,
           show.year_id || COALESCE(national_final.short_name || '-', '')
               || show.short_name AS show,
           song.id AS song_id, running_order AS ro,
           LOWER(country.id) AS cc, song.entry_code,
           COALESCE(alternative_name.name, country.name) AS country,
           artist, title, video_link AS media_link, snippet_start, snippet_end,
           snippet2_start, snippet2_end,
           poster_link AS image_link,
           (SELECT STRING_AGG(COALESCE(l.code3, l.tag), ', ' ORDER BY member.priority)
            FROM language_set_language AS member
            JOIN language l ON member.language_id = l.id
            WHERE member.language_set_id = song.language_set_id) AS language,
           song.created_at AS _changed_at,
           CASE WHEN poster_link IS NULL THEN 'video' ELSE 'audio' END AS type
    FROM song_show
    JOIN current_song AS song ON song_show.song_id = song.id
    JOIN show ON song_show.show_id = show.id
    LEFT JOIN national_final ON national_final.id = show.national_final_id
    JOIN country ON song.country_id = country.id
    LEFT JOIN alternative_name ON alternative_name.country_id = country.id
      AND (alternative_name.from_year_id IS NULL OR song.year_id >= alternative_name.from_year_id)
      AND (alternative_name.to_year_id IS NULL OR song.year_id <= alternative_name.to_year_id)
    LEFT JOIN account ON song.submitter_id = account.id
    WHERE show.id = ANY(%s) AND (%s OR (show.year_id < 0) = %s)
    ORDER BY song.id, show.id
)
SELECT song_id, year, submitter, show, ro, cc, entry_code, country,
       artist, title, media_link, snippet_start, snippet_end,
       snippet2_start, snippet2_end, language,
       type, image_link, _changed_at
FROM song_data
ORDER BY show_id, ro
"""

_SQL_YEAR = """
WITH song_data AS (
    SELECT song.year_id as show_id, song.year_id AS year, account.username AS submitter,
           song.year_id AS show, song.id AS song_id, UPPER(country.id) AS ro,
           LOWER(country.id) AS cc, song.entry_code,
           COALESCE(alternative_name.name, country.name) AS country,
           artist, title, video_link AS media_link, snippet_start, snippet_end,
           snippet2_start, snippet2_end,
           poster_link AS image_link,
           (SELECT STRING_AGG(COALESCE(l.code3, l.tag), ', ' ORDER BY member.priority)
            FROM language_set_language AS member
            JOIN language l ON member.language_id = l.id
            WHERE member.language_set_id = song.language_set_id) AS language,
           song.created_at AS _changed_at,
           CASE WHEN poster_link IS NULL THEN 'video' ELSE 'audio' END AS type
    FROM current_song AS song
    JOIN country ON song.country_id = country.id
    LEFT JOIN alternative_name ON alternative_name.country_id = country.id
      AND (alternative_name.from_year_id IS NULL OR song.year_id >= alternative_name.from_year_id)
      AND (alternative_name.to_year_id IS NULL OR song.year_id <= alternative_name.to_year_id)
    LEFT JOIN account ON song.submitter_id = account.id
    WHERE song.year_id = ANY(%s) AND (%s OR (song.year_id < 0) = %s)
      AND song.main_participant
    ORDER BY LOWER(country.id)
)
SELECT song_id, year, submitter, show, ro, cc, entry_code, country,
       artist, title, media_link, snippet_start, snippet_end,
       snippet2_start, snippet2_end, language,
       type, image_link, _changed_at
FROM song_data
ORDER BY country
"""

_SQL_COUNTRY = """
WITH song_data AS (
    SELECT song.year_id AS year, account.username AS submitter,
           LOWER(country.id) as show_id, LOWER(country.id) AS show,
           song.id AS song_id, MOD(song.year_id, 100) AS ro,
           LOWER(country.id) AS cc, song.entry_code,
           COALESCE(alternative_name.name, country.name) AS country,
           artist, title, video_link AS media_link, snippet_start, snippet_end,
           snippet2_start, snippet2_end,
           poster_link AS image_link,
           (SELECT STRING_AGG(COALESCE(l.code3, l.tag), ', ' ORDER BY member.priority)
            FROM language_set_language AS member
            JOIN language l ON member.language_id = l.id
            WHERE member.language_set_id = song.language_set_id) AS language,
           song.created_at AS _changed_at,
           CASE WHEN poster_link IS NULL THEN 'video' ELSE 'audio' END AS type
    FROM current_song AS song
    JOIN country ON song.country_id = country.id
    LEFT JOIN alternative_name ON alternative_name.country_id = country.id
      AND (alternative_name.from_year_id IS NULL OR song.year_id >= alternative_name.from_year_id)
      AND (alternative_name.to_year_id IS NULL OR song.year_id <= alternative_name.to_year_id)
    JOIN year ON song.year_id = year.id
    LEFT JOIN account ON song.submitter_id = account.id
    WHERE country.id = ANY(%s) AND year_id IS NOT NULL AND year.status = 'closed'
      AND (%s OR (song.year_id < 0) = %s)
      AND song.main_participant
    ORDER BY song.year_id
)
SELECT song_id, year, submitter, show, ro, cc, entry_code, country,
       artist, title, media_link, snippet_start, snippet_end,
       snippet2_start, snippet2_end, language,
       type, image_link, _changed_at
FROM song_data
ORDER BY year
"""

_SQL_SUBMITTER = """
WITH song_data AS (
    SELECT account.username as show_id, song.year_id AS year, account.username AS submitter,
           account.username AS show,
           song.id AS song_id, MOD(song.year_id, 100) AS ro,
           LOWER(country.id) AS cc, song.entry_code,
           COALESCE(alternative_name.name, country.name) AS country,
           artist, title, video_link AS media_link, snippet_start, snippet_end,
           snippet2_start, snippet2_end,
           poster_link AS image_link,
           (SELECT STRING_AGG(COALESCE(l.code3, l.tag), ', ' ORDER BY member.priority)
            FROM language_set_language AS member
            JOIN language l ON member.language_id = l.id
            WHERE member.language_set_id = song.language_set_id) AS language,
           song.created_at AS _changed_at,
           CASE WHEN poster_link IS NULL THEN 'video' ELSE 'audio' END AS type
    FROM current_song AS song
    JOIN country ON song.country_id = country.id
    LEFT JOIN alternative_name ON alternative_name.country_id = country.id
      AND (alternative_name.from_year_id IS NULL OR song.year_id >= alternative_name.from_year_id)
      AND (alternative_name.to_year_id IS NULL OR song.year_id <= alternative_name.to_year_id)
    JOIN year ON song.year_id = year.id
    JOIN account ON song.submitter_id = account.id
    WHERE song.submitter_id = ANY(%s) AND year_id IS NOT NULL AND year.status = 'closed'
      AND (%s OR (song.year_id < 0) = %s)
      AND (
          song.main_participant OR EXISTS (
              SELECT 1 FROM national_final_song WHERE song_id = song.id
          )
      )
    ORDER BY song.year_id, country
)
SELECT song_id, year, submitter, show, ro, cc, entry_code, country,
       artist, title, media_link, snippet_start, snippet_end,
       snippet2_start, snippet2_end, language,
       type, image_link, _changed_at
FROM song_data
ORDER BY year, country
"""

_SPECS: dict[str, Spec] = {
    "show": Spec(parse=_parse_show_ids, sql=_SQL_SHOW),
    "year": Spec(parse=_parse_years, sql=_SQL_YEAR),
    "country": Spec(parse=_parse_countries, sql=_SQL_COUNTRY),
    "submitter": Spec(parse=_parse_submitter_ids, sql=_SQL_SUBMITTER),
}

_DEFAULT_SNIPPET_START = 50
_DEFAULT_SNIPPET_END = 70


def get_recap_data(
    mode: str,
    form_data: list[str],
    *,
    specials: Literal["false", "true", "only"] = "false",
    include_change_metadata: bool = False,
) -> list[dict] | None:
    db = get_db()
    cursor = db.cursor()

    spec = _SPECS.get(mode)
    if not spec:
        return None

    try:
        param = spec.parse(form_data, cursor)
        cursor.execute(spec.sql, (param, specials == "true", specials == "only"))
        data = cursor.fetchall()
        for row in data:
            if row["snippet_start"] is None and row["snippet_end"] is None:
                row["snippet_start"] = _DEFAULT_SNIPPET_START
                row["snippet_end"] = _DEFAULT_SNIPPET_END
            if row["snippet2_start"] is None and row["snippet2_end"] is None:
                row["snippet2_start"] = row["snippet_start"]
                if row["snippet2_start"] is not None:
                    row["snippet2_end"] = row["snippet2_start"] + 10
            elif row["snippet2_start"] is not None and row["snippet2_end"] is None:
                row["snippet2_end"] = row["snippet2_start"] + 10
            if not include_change_metadata:
                row.pop("_changed_at", None)
        return data
    except BadRecapRequestError:
        return None


def drop_none(obj):
    if isinstance(obj, dict):
        return {k: drop_none(v) for k, v in obj.items() if v is not None}
    if isinstance(obj, list):
        return [drop_none(v) for v in obj]
    return obj


_MEDIA_URL = "https://media.world-stage.org"


def get_cytube_playlist(form_data: list[str]) -> str | None:
    """Build a CyTube import playlist for one regular or national-final show."""
    if len(form_data) != 1:
        return None

    try:
        year, short_name = _parse_show_key(form_data[0])
    except BadRecapRequestError:
        return None

    cursor = get_db().cursor()
    cursor.execute(
        """
        SELECT show.id
        FROM show
        LEFT JOIN national_final ON national_final.id = show.national_final_id
        WHERE show.year_id = %s
          AND (
              (show.national_final_id IS NULL AND show.short_name = %s)
              OR
              (show.national_final_id IS NOT NULL
               AND national_final.short_name || '-' || show.short_name = %s)
          )
        """,
        (year, short_name, short_name),
    )
    show = cursor.fetchone()
    return get_cytube_playlist_for_show(show["id"]) if show else None


def get_cytube_playlist_for_show(show_id: int) -> str | None:
    cursor = get_db().cursor()
    cursor.execute(
        """SELECT id, year_id, national_final_id, show_type, show_number
           FROM show WHERE id = %s""",
        (show_id,),
    )
    show = cursor.fetchone()
    if not show:
        return None
    year = show["year_id"]

    cursor.execute(
        """
        SELECT LOWER(country.id) AS cc, country.name AS country,
               song.artist, song.title, song.video_link, song.main_participant,
               national_final_song.postcard_url
        FROM song_show
        JOIN current_song AS song ON song_show.song_id = song.id
        JOIN country ON song.country_id = country.id
        LEFT JOIN national_final_song
          ON national_final_song.song_id = song.id
         AND national_final_song.national_final_id = %s
        WHERE song_show.show_id = %s
        ORDER BY song_show.running_order
        """,
        (show["national_final_id"], show["id"]),
    )
    songs = cursor.fetchall()

    if (
        show["national_final_id"] is None
        and show["show_type"] == "sf"
        and (show["show_number"] or 1) % 2 != 0
    ):
        cursor.execute(
            """
            SELECT LOWER(country.id) AS cc, country.name AS country,
                   song.artist, song.title, song.video_link, song.main_participant
            FROM year
            JOIN country ON year.host_id = country.id
            JOIN current_song AS song ON song.year_id = year.id AND song.country_id = year.host_id
            WHERE year.id = %s
              AND song.main_participant AND NOT song.is_placeholder
              AND NOT EXISTS (
                  SELECT 1 FROM song_show
                  WHERE song_show.show_id = %s AND song_show.song_id = song.id
              )
            ORDER BY song.entry_number
            LIMIT 1
            """,
            (year, show["id"]),
        )
        host = cursor.fetchone()
        if host:
            midpoint = (len(songs) + 1) // 2
            songs.insert(midpoint, {**host, "is_host": True})

    output = io.StringIO(newline="")
    writer = csv.writer(output, delimiter=";", lineterminator="\n")
    intro, outro = get_show_segments(cursor, show["id"])
    writer.writerows((entry["title"], entry["url"]) for entry in intro)

    for song in songs:
        cc = song["cc"]
        media_url = song["video_link"]
        if not media_url:
            if not song["main_participant"]:
                raise BadRecapRequestError(f"Media link missing for {song['title']}.")
            media_url = f"{_MEDIA_URL}/ws{year}{cc}.json"
        if is_media_url(media_url):
            parsed = urlsplit(media_url)
            media_url = parsed._replace(
                path=str(PurePosixPath(parsed.path).with_suffix(".json"))
            ).geturl()
        is_host = song.get("is_host", False)
        postcard_name = f"[HOST] {song['country']}" if is_host else ""
        song_name = f"[HOST] {song['artist'] or ''} - {song['title'] or ''}" if is_host else ""
        postcard_url = song.get("postcard_url") or f"{_MEDIA_URL}/postcards/{cc}.mov"
        writer.writerow((postcard_name, postcard_url))
        writer.writerow((song_name, media_url))

    writer.writerows((entry["title"], entry["url"]) for entry in outro)
    return output.getvalue()


@bp.post("/recapdata")
def recap_data_post() -> Response | tuple[Response, int]:
    form_data = request.form.getlist("show")
    type = request.form.get("type", "")
    action = request.form.get("action", "render")
    pretty = request.form.get("pretty", "off") == "on"
    indent = 2 if pretty else None

    if action == "cytube":
        try:
            cytube_data = get_cytube_playlist(form_data)
        except BadRecapRequestError as exc:
            return render_template("error.html", error=str(exc)), 400
        if cytube_data is None:
            return render_template("error.html", error="An error has occured")
        return render_template("admin/recap_data.html", data=cytube_data)

    data = get_recap_data(type, form_data)
    if data is None:
        return render_template("error.html", error="An error has occured")

    json_data = json.dumps(drop_none(data), ensure_ascii=False, indent=indent)

    if action == "render":
        return render_template("admin/recap_data.html", data=json_data)
    elif action == "download":
        response = Response(
            json_data,
            mimetype="application/json; charset=utf-8",
            headers={
                "Content-Disposition": f"attachment; filename={'+'.join(form_data)}.json",
            },
        )
        return response
    else:
        return render_template("error.html", error=f"Unknown action: {action}")

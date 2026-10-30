from typing import Any

from flask import Blueprint, redirect, request, url_for

from ..db import fetchone, get_db
from ..messaging import has_unread_messages
from ..utils import (
    UserPermissions,
    format_seconds,
    get_double_entry_stats,
    get_user_id_from_session,
    get_user_permissions,
    get_years_grouped,
    render_template,
    require_user,
    resolve_country_code,
    with_auth,
    with_permissions,
)
from ..utils.artists import fetch_artist_credits
from ..utils.entry_moves import EntryMoveError, move_entry
from ..utils.participations import DOUBLE_ENTRY_LIMIT_MESSAGE
from ..utils.playlist_options import playlist_options
from ..utils.playlists import format_m3u, song_play_entries
from ..utils.song_revisions import MAX_YEAR_SUBMISSIONS
from .playlist import _bad_links_error, _m3u, _render_player

bp = Blueprint("member", __name__, url_prefix="/member")

MAX_USER_SUBMISSIONS = 2
MAX_PLAYLIST_NAME_LENGTH = 100


def _playlist_name_error(name: str) -> str | None:
    if name and len(name) <= MAX_PLAYLIST_NAME_LENGTH:
        return None
    return (
        "Enter a playlist name between 1 and "
        f"{MAX_PLAYLIST_NAME_LENGTH} characters."
    )


def playlists_for_user(user_id: int) -> list[dict]:
    cursor = get_db().cursor()
    cursor.execute(
        """
        SELECT custom_playlist.id, custom_playlist.name
        FROM custom_playlist
        WHERE custom_playlist.owner_id = %s
        ORDER BY LOWER(custom_playlist.name), custom_playlist.id
        """,
        (user_id,),
    )
    return cursor.fetchall()


def _owned_playlist(playlist_id: int, user_id: int) -> dict | None:
    cursor = get_db().cursor()
    cursor.execute(
        """
        SELECT id, name, created_at, updated_at
        FROM custom_playlist WHERE id = %s AND owner_id = %s
        """,
        (playlist_id, user_id),
    )
    return cursor.fetchone()


def get_public_playlist(playlist_id: int, username: str | None = None) -> dict | None:
    cursor = get_db().cursor()
    cursor.execute(
        """
        SELECT custom_playlist.id, custom_playlist.name, custom_playlist.owner_id,
               account.username AS owner_username
        FROM custom_playlist
        JOIN account ON account.id = custom_playlist.owner_id
        WHERE custom_playlist.id = %s
          AND (%s::text IS NULL OR LOWER(account.username) = LOWER(%s))
        """,
        (playlist_id, username, username),
    )
    return cursor.fetchone()


def render_playlist_player(
    playlist: dict,
    permissions: UserPermissions,
    *,
    back_url: str,
):
    rows = _playlist_rows(playlist["id"])
    if not rows:
        return render_template("error.html", error="This playlist is empty"), 400
    return _render_player(
        rows=rows,
        permissions=permissions,
        title=playlist["name"],
        back_url=back_url,
        download_url=url_for("member.playlist_download", playlist_id=playlist["id"]),
    )


def _playlist_rows(playlist_id: int) -> list[dict]:
    cursor = get_db().cursor()
    cursor.execute(
        """
        SELECT song.id, LOWER(country.id) AS cc, country.name AS country,
               song.title, song.artist, song.duration, song.video_link,
               song.poster_link, song.vtt_link, song.year_id, song.entry_number,
               year.special_name, year.special_short_name,
               custom_playlist_song.position
        FROM custom_playlist_song
        JOIN current_song AS song ON song.id = custom_playlist_song.song_id
        JOIN country ON country.id = song.country_id
        JOIN year ON year.id = song.year_id
        WHERE custom_playlist_song.playlist_id = %s
        ORDER BY custom_playlist_song.position
        """,
        (playlist_id,),
    )
    return cursor.fetchall()


def _playlist_filter_options() -> tuple[list[dict], list[dict]]:
    cursor = get_db().cursor()
    cursor.execute("SELECT id, name FROM country WHERE id <> 'XX' ORDER BY name")
    countries = cursor.fetchall()
    cursor.execute(
        """
        SELECT id, special_name, special_short_name
        FROM year
        WHERE status IN ('closed', 'ongoing')
        ORDER BY CASE WHEN id < 0 THEN 1 ELSE 0 END, id, special_name
        """
    )
    return countries, cursor.fetchall()


def _search_playlist_songs(
    playlist_id: int, country: str, year: str
) -> tuple[list[dict], str | None]:
    if not country and not year:
        return [], None

    year_id: int | None = None
    if year:
        try:
            year_id = int(year)
        except ValueError:
            return [], "Invalid year."

    cursor = get_db().cursor()
    cursor.execute(
        """
        SELECT song.id, song.title, song.artist, song.entry_number,
               song.year_id, country.id AS country_id, country.name AS country,
               year.special_name, year.special_short_name,
               cyr.place AS year_place,
               cyr.total_countries AS year_total_countries,
               EXISTS (
                   SELECT 1 FROM custom_playlist_song
                   WHERE custom_playlist_song.playlist_id = %(playlist_id)s
                     AND custom_playlist_song.song_id = song.id
               ) AS in_playlist
        FROM current_song AS song
        JOIN country ON country.id = song.country_id
        JOIN year ON year.id = song.year_id
        LEFT JOIN country_year_results AS cyr ON cyr.song_id = song.id
        WHERE NOT song.is_placeholder
          AND year.status IN ('closed', 'ongoing')
          AND (%(country)s = '' OR country.id = %(country)s)
          AND (%(year_id)s::integer IS NULL OR song.year_id = %(year_id)s)
        ORDER BY song.year_id, country.name, song.entry_number, song.id
        """,
        {"playlist_id": playlist_id, "country": country, "year_id": year_id},
    )
    return cursor.fetchall(), None


def _render_playlist_edit(playlist: dict, rename_error: str | None = None):
    country = request.args.get("country", "").upper()
    year = request.args.get("year", "")
    search_results, search_error = _search_playlist_songs(
        playlist["id"], country, year
    )
    countries, years = _playlist_filter_options()
    error = rename_error or search_error
    return render_template(
        "playlists/details.html",
        playlist=playlist,
        songs=_playlist_rows(playlist["id"]),
        countries=countries,
        years=years,
        selected_country=country,
        selected_year=year,
        search_results=search_results,
        search_performed=bool(country or year),
        error=search_error,
        rename_error=rename_error,
    ), (400 if error else 200)


@bp.get("/playlist")
@require_user(redirect_to_login=True)
def playlist_index(user: tuple[int, str]):
    return render_template("playlists/index.html", playlists=playlists_for_user(user[0]))


@bp.post("/playlist")
@require_user(redirect_to_login=True)
def playlist_create(user: tuple[int, str]):
    name = request.form.get("name", "").strip()
    if error := _playlist_name_error(name):
        return render_template(
            "playlists/index.html",
            playlists=playlists_for_user(user[0]),
            error=error,
        ), 400

    db = get_db()
    cursor = db.cursor()
    cursor.execute(
        "INSERT INTO custom_playlist (owner_id, name) VALUES (%s, %s) RETURNING id",
        (user[0], name),
    )
    playlist_id = cursor.fetchone()["id"]
    db.commit()
    return redirect(url_for("member.playlist_edit", playlist_id=playlist_id))


@bp.get("/playlist/edit")
@require_user(redirect_to_login=True)
def playlist_edit(user: tuple[int, str]):
    try:
        playlist_id = int(request.args.get("playlist_id", ""))
    except ValueError:
        return render_template("error.html", error="Playlist not found"), 404
    playlist = _owned_playlist(playlist_id, user[0])
    if not playlist:
        return render_template("error.html", error="Playlist not found"), 404

    return _render_playlist_edit(playlist)


@bp.post("/playlist/<int:playlist_id>/rename")
@require_user(redirect_to_login=True)
def playlist_rename(playlist_id: int, user: tuple[int, str]):
    playlist = _owned_playlist(playlist_id, user[0])
    if not playlist:
        return render_template("error.html", error="Playlist not found"), 404

    name = request.form.get("name", "").strip()
    if error := _playlist_name_error(name):
        return _render_playlist_edit(playlist, rename_error=error)

    db = get_db()
    cursor = db.cursor()
    cursor.execute(
        """
        UPDATE custom_playlist
        SET name = %s, updated_at = CURRENT_TIMESTAMP
        WHERE id = %s AND owner_id = %s
        """,
        (name, playlist_id, user[0]),
    )
    db.commit()
    return redirect(url_for("member.playlist_edit", playlist_id=playlist_id))


@bp.post("/playlist/<int:playlist_id>/songs")
@require_user(redirect_to_login=True)
def playlist_add_song(playlist_id: int, user: tuple[int, str]):
    selected_playlist_id = request.form.get("playlist_id")
    if selected_playlist_id is not None:
        try:
            playlist_id = int(selected_playlist_id)
        except ValueError:
            return render_template("error.html", error="Invalid playlist"), 400
    playlist = _owned_playlist(playlist_id, user[0])
    if not playlist:
        return render_template("error.html", error="Playlist not found"), 404
    try:
        song_id = int(request.form.get("song_id", ""))
    except ValueError:
        return render_template("error.html", error="Invalid song"), 400

    db = get_db()
    cursor = db.cursor()
    cursor.execute(
        "SELECT 1 FROM current_song WHERE id = %s AND NOT is_placeholder",
        (song_id,),
    )
    if not cursor.fetchone():
        return render_template("error.html", error="Song not found"), 404
    # Concurrent async additions must allocate positions one at a time.
    cursor.execute("SELECT id FROM custom_playlist WHERE id = %s FOR UPDATE", (playlist_id,))
    cursor.execute(
        """
        INSERT INTO custom_playlist_song (playlist_id, song_id, position)
        SELECT %(playlist_id)s, %(song_id)s, COALESCE(MAX(position), 0) + 1
        FROM custom_playlist_song
        WHERE playlist_id = %(playlist_id)s
        ON CONFLICT (playlist_id, song_id) DO NOTHING
        """,
        {"playlist_id": playlist_id, "song_id": song_id},
    )
    added = cursor.rowcount > 0
    cursor.execute(
        "UPDATE custom_playlist SET updated_at = CURRENT_TIMESTAMP WHERE id = %s",
        (playlist_id,),
    )
    db.commit()
    return_to = request.form.get("return_to", "")
    if return_to.startswith("/") and not return_to.startswith("//"):
        separator = "&" if "?" in return_to else "?"
        return redirect(f"{return_to}{separator}playlist_id={playlist_id}")
    if request.accept_mimetypes.accept_json:
        song = next(row for row in _playlist_rows(playlist_id) if row["id"] == song_id)
        details_url = (
            url_for(
                "country.special_details",
                code=song["cc"],
                special_short_name=song["special_short_name"],
                entry_number=song["entry_number"],
            )
            if song["special_short_name"]
            else url_for(
                "country.details",
                code=song["cc"],
                year=song["year_id"],
                entry_number=song["entry_number"],
            )
        )
        return {
            "result": {
                "playlist_id": playlist_id,
                "song_id": song_id,
                "added": added,
                "song": {
                    "id": song["id"],
                    "cc": song["cc"],
                    "country": song["country"],
                    "title": song["title"],
                    "artist": song["artist"],
                    "year": song["special_name"] or song["year_id"],
                    "details_url": details_url,
                    "remove_url": url_for(
                        "member.playlist_remove_song",
                        playlist_id=playlist_id,
                        song_id=song_id,
                    ),
                },
            }
        }
    return redirect(url_for("member.playlist_edit", playlist_id=playlist_id))


@bp.post("/playlist/<int:playlist_id>/songs/<int:song_id>/remove")
@require_user(redirect_to_login=True)
def playlist_remove_song(playlist_id: int, song_id: int, user: tuple[int, str]):
    if not _owned_playlist(playlist_id, user[0]):
        return render_template("error.html", error="Playlist not found"), 404
    db = get_db()
    cursor = db.cursor()
    cursor.execute(
        "DELETE FROM custom_playlist_song WHERE playlist_id = %s AND song_id = %s",
        (playlist_id, song_id),
    )
    cursor.execute(
        """
        WITH reordered AS (
            SELECT song_id, ROW_NUMBER() OVER (ORDER BY position)::integer AS new_position
            FROM custom_playlist_song WHERE playlist_id = %s
        )
        UPDATE custom_playlist_song AS item
        SET position = reordered.new_position
        FROM reordered
        WHERE item.playlist_id = %s AND item.song_id = reordered.song_id
        """,
        (playlist_id, playlist_id),
    )
    cursor.execute(
        "UPDATE custom_playlist SET updated_at = CURRENT_TIMESTAMP WHERE id = %s",
        (playlist_id,),
    )
    db.commit()
    return redirect(url_for("member.playlist_edit", playlist_id=playlist_id))


@bp.post("/playlist/<int:playlist_id>/order")
@require_user(redirect_to_login=True)
def playlist_reorder(playlist_id: int, user: tuple[int, str]):
    if not _owned_playlist(playlist_id, user[0]):
        return render_template("error.html", error="Playlist not found"), 404

    payload = request.get_json(silent=True)
    raw_song_ids = (
        payload.get("song_ids", [])
        if isinstance(payload, dict)
        else request.form.getlist("song_id")
    )
    try:
        song_ids = [int(song_id) for song_id in raw_song_ids]
    except (TypeError, ValueError):
        return render_template("error.html", error="Invalid playlist order"), 400

    cursor = get_db().cursor()
    cursor.execute(
        "SELECT song_id FROM custom_playlist_song WHERE playlist_id = %s",
        (playlist_id,),
    )
    existing_song_ids = {row["song_id"] for row in cursor.fetchall()}
    if len(song_ids) != len(set(song_ids)) or set(song_ids) != existing_song_ids:
        return render_template("error.html", error="Invalid playlist order"), 400

    cursor.executemany(
        """
        UPDATE custom_playlist_song
        SET position = %s
        WHERE playlist_id = %s AND song_id = %s
        """,
        [(position, playlist_id, song_id) for position, song_id in enumerate(song_ids, 1)],
    )
    cursor.execute(
        "UPDATE custom_playlist SET updated_at = CURRENT_TIMESTAMP WHERE id = %s",
        (playlist_id,),
    )
    get_db().commit()
    if request.is_json:
        return {"result": {"playlist_id": playlist_id, "song_ids": song_ids}}
    return redirect(url_for("member.playlist_edit", playlist_id=playlist_id))


@bp.post("/playlist/<int:playlist_id>/delete")
@require_user(redirect_to_login=True)
def playlist_delete(playlist_id: int, user: tuple[int, str]):
    db = get_db()
    cursor = db.cursor()
    cursor.execute(
        "DELETE FROM custom_playlist WHERE id = %s AND owner_id = %s",
        (playlist_id, user[0]),
    )
    if cursor.rowcount == 0:
        return render_template("error.html", error="Playlist not found"), 404
    db.commit()
    return redirect(url_for("member.playlist_index"))


@bp.get("/playlist/<int:playlist_id>.m3u")
@with_auth
def playlist_download(
    playlist_id: int,
    user: tuple[int, str] | None,
    permissions: UserPermissions,
):
    playlist = get_public_playlist(playlist_id)
    if not playlist:
        return render_template("error.html", error="Playlist not found"), 404
    rows = _playlist_rows(playlist_id)
    if not rows:
        return render_template("error.html", error="This playlist is empty"), 400
    options = playlist_options(f"playlist-{playlist_id}", request.args)
    entries, bad_countries = song_play_entries(rows, options.postcards)
    error = _bad_links_error(bad_countries, permissions)
    if error:
        return error
    return _m3u(format_m3u(entry["url"] for entry in entries), options.filename)


def get_languages() -> list[dict]:
    """Get all available languages"""
    db = get_db()
    cursor = db.cursor()
    cursor.execute("SELECT id, name FROM language ORDER BY name")
    return cursor.fetchall()


def get_genre_options() -> list[dict]:
    """Return all subgenres grouped by parent genre, ordered for the
    submit form's optgroup dropdowns. Within each genre, the auto-mirror
    subgenre (the one whose name matches the genre) sorts first; the
    remaining subgenres follow alphabetically.
    """
    db = get_db()
    cursor = db.cursor()
    cursor.execute(
        """
        SELECT genre.id AS genre_id, genre.name AS genre_name,
               subgenre.id AS subgenre_id, subgenre.name AS subgenre_name
        FROM genre
        JOIN subgenre ON subgenre.genre_id = genre.id
        ORDER BY genre.name,
                 (subgenre.name = genre.name) DESC,
                 subgenre.name
        """
    )
    grouped: dict[int, dict] = {}
    for r in cursor.fetchall():
        gid = r["genre_id"]
        if gid not in grouped:
            grouped[gid] = {
                "id": gid,
                "name": r["genre_name"],
                "subgenres": [],
            }
        grouped[gid]["subgenres"].append({"id": r["subgenre_id"], "name": r["subgenre_name"]})
    return list(grouped.values())


def get_countries(year: int, user_id: int | None, all: bool = False) -> dict[str, Any]:
    """Get countries available for submission"""
    db = get_db()
    cursor = db.cursor()

    cursor.execute("SELECT submissions_open FROM year WHERE id = %s", (year,))
    year_result = cursor.fetchone()
    if not year_result:
        return {
            "own": [],
            "placeholder": [],
            "force_placeholder": False,
            "force_placeholder_reason": None,
        }

    submissions_closed = not year_result["submissions_open"]
    is_special = year < 0
    user_limit = 1 if is_special else MAX_USER_SUBMISSIONS

    cursor.execute(
        """SELECT COUNT(*) AS c FROM current_song AS song
           WHERE year_id = %s AND main_participant AND NOT is_placeholder""",
        (year,),
    )
    year_count = fetchone(cursor)["c"]

    cursor.execute(
        """
        SELECT COUNT(*) AS c FROM current_song AS song
        WHERE submitter_id = %s AND year_id = %s
          AND main_participant AND NOT is_placeholder
    """,
        (user_id, year),
    )
    user_count = fetchone(cursor)["c"]

    force_placeholder = (
        not all
        and not is_special
        and not submissions_closed
        and (user_count >= MAX_USER_SUBMISSIONS or year_count >= MAX_YEAR_SUBMISSIONS)
    )
    force_placeholder_reason = None
    if force_placeholder:
        if user_count >= MAX_USER_SUBMISSIONS:
            force_placeholder_reason = (
                f"You already have {MAX_USER_SUBMISSIONS} entries in this year, "
                "which is the maximum per user. Any additional submissions "
                "must be placeholders."
            )
        else:
            force_placeholder_reason = (
                f"This year has reached its limit of {MAX_YEAR_SUBMISSIONS} entries. "
                "Any additional submissions must be placeholders."
            )
    countries: dict[str, Any] = {
        "own": [],
        "placeholder": [],
        "force_placeholder": force_placeholder,
        "force_placeholder_reason": force_placeholder_reason,
    }

    # Get user's own submissions
    cursor.execute(
        """
        SELECT DISTINCT country.name, country.id AS cc FROM current_song AS song
        JOIN country ON song.country_id = country.id
        WHERE song.year_id = %(year)s
          AND song.main_participant
          AND (
              song.submitter_id = %(user)s
              OR EXISTS (
                  SELECT 1 FROM national_final_song
                  JOIN national_final ON national_final.id = national_final_song.national_final_id
                  WHERE national_final_song.song_id = song.id
                    AND national_final.owner_id = %(user)s
              )
          )
        ORDER BY country.name
    """,
        {"year": year, "user": user_id},
    )
    countries["own"] = cursor.fetchall()

    if (
        not all
        and not is_special
        and user_id is not None
        and get_double_entry_stats(user_id)["regular_submissions_blocked"]
    ):
        countries.update(
            force_placeholder=True,
            force_placeholder_reason=DOUBLE_ENTRY_LIMIT_MESSAGE,
            submission_error=DOUBLE_ENTRY_LIMIT_MESSAGE,
        )
        return countries

    # Availability filter: specials ignore year-range checks since all
    # participating countries are always eligible.
    availability_filter = (
        "is_participating"
        if is_special
        else "available_from <= %(year)s AND available_until >= %(year)s AND is_participating"
    )

    if all:
        parameters = {"year": year, "own": [row["cc"] for row in countries["own"]]}
        if submissions_closed and not is_special:
            cursor.execute(
                """
                SELECT DISTINCT country.name, country.id AS cc FROM current_song AS song
                JOIN country ON song.country_id = country.id
                WHERE song.year_id = %(year)s
                  AND country.id <> ALL(%(own)s)
                  AND song.main_participant
                ORDER BY country.name
            """,
                parameters,
            )
        else:
            cursor.execute(
                f"""
                SELECT name, id AS cc FROM country
                WHERE {availability_filter}
                      AND (
                          NOT EXISTS (
                              SELECT 1 FROM national_final
                              WHERE national_final.year_id = %(year)s
                                AND national_final.owner_country_id = country.id
                                AND national_final.status <> 'cancelled'
                          )
                          OR EXISTS (
                              SELECT 1 FROM current_song
                              WHERE year_id = %(year)s AND country_id = country.id
                                AND main_participant
                          )
                      )
                      AND id <> ALL(%(own)s)
                ORDER BY name
            """,
                parameters,
            )
        countries["placeholder"] = cursor.fetchall()
    elif is_special and user_count < user_limit:
        # Specials: one submission per user. A country can have multiple
        # entries across users, so only exclude countries the current
        # user already claimed.
        cursor.execute(
            f"""
            SELECT c.name, c.id AS cc
            FROM country AS c
            WHERE {availability_filter}
              AND NOT EXISTS (
                  SELECT 1 FROM national_final
                  WHERE national_final.year_id = %(year)s
                    AND national_final.owner_country_id = c.id
                    AND national_final.status <> 'cancelled'
              )
              AND NOT EXISTS (
                SELECT 1 FROM current_song AS s
                WHERE s.year_id = %(year)s AND s.country_id = c.id
                  AND s.submitter_id = %(user)s AND s.main_participant
              )
            ORDER BY c.name
        """,
            {"year": year, "user": user_id},
        )
        countries["placeholder"] = cursor.fetchall()
    elif not is_special and not submissions_closed:
        cursor.execute(
            f"""
            SELECT c.name, c.id AS cc
            FROM country AS c
            WHERE {availability_filter}
              AND NOT EXISTS (
                  SELECT 1 FROM national_final
                  WHERE national_final.year_id = %(year)s
                    AND national_final.owner_country_id = c.id
                    AND national_final.status <> 'cancelled'
              )
              AND NOT EXISTS (
                SELECT 1
                FROM current_song AS s
                WHERE s.year_id = %(year)s
                AND s.country_id = c.id
                AND s.main_participant AND s.is_placeholder = FALSE
                AND s.submitter_id <> %(user)s
            )
            ORDER BY c.name
        """,
            {"year": year, "user": user_id},
        )
        countries["placeholder"] = cursor.fetchall()

    return countries


def get_users() -> list[dict]:
    """Get all users for admin dropdown"""
    db = get_db()
    cursor = db.cursor()
    cursor.execute("SELECT id, username FROM account ORDER BY username")
    return cursor.fetchall()


# Route handlers
@bp.get("/")
@require_user(redirect_to_login=True)
@with_permissions
def index(user: tuple[int, str], permissions: UserPermissions):
    cursor = get_db().cursor()
    cursor.execute("SELECT COUNT(*) AS count FROM national_final WHERE owner_id = %s", (user[0],))
    return render_template(
        "member/index.html",
        username=user[1],
        playlists=playlists_for_user(user[0]),
        has_unread_messages=has_unread_messages(user[0], permissions),
        owns_national_finals=cursor.fetchone()["count"] > 0,
    )


@bp.get("/national-finals")
@require_user(redirect_to_login=True)
def national_finals(user: tuple[int, str]):
    cursor = get_db().cursor()
    cursor.execute(
        """
        SELECT national_final.id, national_final.year_id,
               national_final.short_name, national_final.name,
               national_final.status, national_final.owner_country_id,
               country.name AS owner_country_name,
               year.special_name, year.special_short_name,
               COUNT(DISTINCT show.id) AS show_count,
               COUNT(DISTINCT national_final_song.song_id) AS candidate_count
        FROM national_final
        JOIN year ON year.id = national_final.year_id
        LEFT JOIN country ON country.id = national_final.owner_country_id
        LEFT JOIN show ON show.national_final_id = national_final.id
        LEFT JOIN national_final_song
          ON national_final_song.national_final_id = national_final.id
        WHERE national_final.owner_id = %s
        GROUP BY national_final.id, country.id, year.id
        ORDER BY national_final.year_id DESC, national_final.name
        """,
        (user[0],),
    )
    return render_template(
        "member/national_finals.html",
        national_finals=cursor.fetchall(),
    )


def _move_page(*, error=None):
    cursor = get_db().cursor()
    cursor.execute(
        "SELECT id FROM year WHERE submissions_open AND id >= 0 ORDER BY id"
    )
    years = cursor.fetchall()
    return render_template(
        "member/move.html",
        years=years,
        error=error,
    )


@bp.get("/move")
@require_user(redirect_to_login=True)
def move(user: tuple[int, str]):
    return _move_page()


@bp.get("/move/<int:year>")
@require_user()
def move_entries(year: int, user: tuple[int, str]):
    cursor = get_db().cursor()
    cursor.execute(
        """
        SELECT song.id, song.country_id AS cc, country.name AS country
        FROM current_song AS song
        JOIN country ON country.id = song.country_id
        JOIN year ON year.id = song.year_id
        WHERE song.submitter_id = %s AND song.year_id = %s
          AND song.main_participant
          AND NOT EXISTS (SELECT 1 FROM national_final_song WHERE song_id = song.id)
          AND year.submissions_open AND year.id >= 0
        ORDER BY country.name, song.entry_number
        """,
        (user[0], year),
    )
    return {"entries": cursor.fetchall()}


@bp.get("/move/destinations/<int:year>")
@require_user()
def move_destinations(year: int, user: tuple[int, str]):
    try:
        song_id = int(request.args.get("song_id", ""))
    except ValueError:
        return {"error": "Invalid entry"}, 400

    cursor = get_db().cursor()
    cursor.execute(
        """
        SELECT song.id, song.year_id, song.country_id
        FROM current_song AS song
        JOIN year ON year.id = song.year_id
        WHERE song.id = %s AND song.submitter_id = %s
          AND song.main_participant
          AND NOT EXISTS (SELECT 1 FROM national_final_song WHERE song_id = song.id)
          AND year.submissions_open AND year.id >= 0
        """,
        (song_id, user[0]),
    )
    source = cursor.fetchone()
    if source is None:
        return {"error": "Entry not found"}, 404

    cursor.execute(
        "SELECT submissions_open FROM year WHERE id = %s AND id >= 0", (year,)
    )
    destination_year = cursor.fetchone()
    if destination_year is None or not destination_year["submissions_open"]:
        return {"error": "Destination must be open for submissions"}, 400

    cursor.execute(
        """
        SELECT country.id AS cc, country.name,
               EXISTS (
                   SELECT 1 FROM current_song AS placeholder
                   WHERE placeholder.year_id = %(year)s
                     AND placeholder.country_id = country.id
                     AND placeholder.main_participant AND placeholder.is_placeholder
               ) AS replaces_placeholder
        FROM country
        WHERE country.is_participating
          AND NOT EXISTS (
              SELECT 1 FROM national_final
              WHERE national_final.year_id = %(year)s
                AND national_final.owner_country_id = country.id
                AND national_final.status <> 'cancelled'
          )
          AND NOT (
              %(year)s = %(source_year)s
              AND country.id = %(source_country)s
          )
          AND NOT EXISTS (
              SELECT 1 FROM current_song AS occupied
              WHERE occupied.year_id = %(year)s
                AND occupied.country_id = country.id
                AND occupied.main_participant
                AND NOT occupied.is_placeholder
          )
        ORDER BY country.name
        """,
        {
            "year": year,
            "source_year": source["year_id"],
            "source_country": source["country_id"],
        },
    )
    return {"countries": cursor.fetchall()}


@bp.post("/move")
@require_user(redirect_to_login=True)
def move_post(user: tuple[int, str]):
    payload = request.get_json(silent=True) or request.form
    try:
        song_id = int(payload.get("song_id", ""))
        to_year = int(payload.get("to_year", ""))
    except (TypeError, ValueError):
        if request.accept_mimetypes.accept_json:
            return {"error": {"description": "Invalid entry or year"}}, 400
        return _move_page(error="Invalid entry or year"), 400
    to_country = payload.get("to_country", "")
    if not to_country:
        if request.accept_mimetypes.accept_json:
            return {"error": {"description": "Destination country is required"}}, 400
        return _move_page(error="Destination country is required"), 400

    db = get_db()
    try:
        move_entry(
            db.cursor(),
            song_id,
            to_year=to_year,
            to_country=to_country,
            changed_by=user[0],
            submitter_id=user[0],
        )
    except EntryMoveError as exc:
        db.rollback()
        if request.accept_mimetypes.accept_json:
            return {"error": {"description": str(exc)}}, 400
        return _move_page(error=str(exc)), 400
    db.commit()
    details_url = url_for("country.details", code=to_country.lower(), year=to_year)
    if request.accept_mimetypes.accept_json:
        return {
            "result": {
                "id": song_id,
                "year": to_year,
                "country_id": to_country,
                "details_url": details_url,
            }
        }
    return redirect(details_url)


@bp.get("/submit")
@require_user(redirect_to_login=True)
@with_permissions
def submit(user: tuple[int, str], permissions: UserPermissions):
    year = request.args.get("year")
    country = request.args.get("country")
    if country:
        country = resolve_country_code(country.upper()) or country.upper()
    entry_number = request.args.get("entry_number")
    national_final_id = request.args.get("national_final_id", type=int)
    national_final = None
    countries = {}
    if national_final_id is not None:
        cursor = get_db().cursor()
        cursor.execute(
            """
            SELECT national_final.*, year.special_short_name
            FROM national_final
            JOIN year ON year.id = national_final.year_id
            WHERE national_final.id = %s
            """,
            (national_final_id,),
        )
        national_final = cursor.fetchone()
        if not national_final:
            return render_template("error.html", error="National final not found"), 404
        cursor.execute(
            """
            SELECT current_song.submitter_id
            FROM national_final_song
            JOIN current_song ON current_song.id = national_final_song.song_id
            WHERE national_final_song.national_final_id = %s
              AND current_song.year_id = %s
              AND current_song.country_id = %s
              AND current_song.entry_number = %s
            """,
            (
                national_final_id,
                national_final["year_id"],
                national_final["owner_country_id"] or country,
                entry_number,
            ),
        )
        candidate = cursor.fetchone() if entry_number else None
        can_edit_candidate = bool(
            candidate
            and (
                permissions.can_edit
                or national_final["owner_id"] == user[0]
                or candidate["submitter_id"] == user[0]
            )
        )
        if (
            national_final["status"] not in {"draft", "submissions"}
            and not can_edit_candidate
        ):
            return render_template(
                "error.html", error="National final is not accepting candidates"
            ), 400
        if (
            not can_edit_candidate
            and not permissions.can_edit
            and national_final["owner_id"] != user[0]
        ):
            return render_template("error.html", error="Not authorized"), 403
        year = str(national_final["year_id"])
        country = national_final["owner_country_id"] or country

    return render_template(
        "member/submit.html",
        year=year,
        country=country,
        entry_number=entry_number,
        elevated=permissions.can_edit,
        can_moderate=permissions.can_moderate,
        years=get_years_grouped(),
        languages=get_languages(),
        genre_options=get_genre_options(),
        countries=countries,
        data={},
        onLoad=True,
        users=get_users(),
        national_final=national_final,
        double_entry=get_double_entry_stats(user[0]),
    )


@bp.get("/submit/<int(signed=True):year>")
def get_countries_for_year(year: int):
    session_data = get_user_id_from_session(request.cookies.get("session"))
    user_id = session_data[0] if session_data else None
    permissions = get_user_permissions(user_id)
    national_final_id = request.args.get("national_final_id", type=int)
    entry_number = request.args.get("entry_number", type=int)
    if national_final_id is not None:
        cursor = get_db().cursor()
        cursor.execute(
            "SELECT owner_id, owner_country_id, status FROM national_final "
            "WHERE id = %s AND year_id = %s",
            (national_final_id, year),
        )
        nf = cursor.fetchone()
        if not nf:
            return {"error": "Not authorized"}, 403
        candidate = None
        candidate_country = nf["owner_country_id"] or request.args.get("country", "").upper()
        if entry_number is not None and candidate_country:
            cursor.execute(
                """
                SELECT current_song.submitter_id
                FROM national_final_song
                JOIN current_song ON current_song.id = national_final_song.song_id
                WHERE national_final_song.national_final_id = %s
                  AND current_song.year_id = %s
                  AND current_song.country_id = %s
                  AND current_song.entry_number = %s
                """,
                (national_final_id, year, candidate_country, entry_number),
            )
            candidate = cursor.fetchone()
        can_edit_candidate = bool(
            candidate
            and (
                permissions.can_edit
                or nf["owner_id"] == user_id
                or candidate["submitter_id"] == user_id
            )
        )
        if not can_edit_candidate and not permissions.can_edit and nf["owner_id"] != user_id:
            return {"error": "Not authorized"}, 403
        if nf["status"] not in {"draft", "submissions"} and not can_edit_candidate:
            return {"error": "National final is not accepting candidates"}, 400
        if nf["owner_country_id"]:
            cursor.execute(
                "SELECT id AS cc, name FROM country WHERE id = %s",
                (nf["owner_country_id"],),
            )
        else:
            cursor.execute("SELECT id AS cc, name FROM country WHERE id <> 'XX' ORDER BY name")
        return {
            "countries": {
                "own": [],
                "placeholder": cursor.fetchall(),
                "force_placeholder": False,
                "force_placeholder_reason": None,
            }
        }
    countries = get_countries(year, user_id, all=permissions.can_edit)
    return {"countries": countries}


@bp.get("/submit/<int(signed=True):year>/<country>")
@with_permissions
def get_country_data(year: int, country: str, permissions: UserPermissions):
    entry_raw = request.args.get("entry_number")
    canonical = resolve_country_code(country.upper())
    if canonical and canonical.lower() != country.lower():
        return redirect(
            url_for(
                "member.get_country_data", year=year, country=canonical.lower(),
                entry_number=entry_raw,
            ), 301
        )

    db = get_db()
    cursor = db.cursor()

    # An explicit entry number addresses NF candidates and special entries
    # without relying on the country/year pair being unique.
    if entry_raw is not None:
        try:
            entry_number = int(entry_raw)
        except (ValueError, TypeError):
            return {"error": "entry_number must be an integer"}, 400
        cursor.execute(
            """
            SELECT id, title, native_title, artist, artist_credit_set_id,
                   is_placeholder,
                   title_language_id, native_language_id, video_link, poster_link,
                   vtt_link, snippet_start, snippet_end, snippet2_start, snippet2_end,
                   translated_lyrics,
                   romanized_lyrics, native_lyrics, notes, submitter_id,
                   (SELECT mod_notes FROM song_data WHERE id = song.song_data_id) AS mod_notes,
                   (SELECT original_link FROM song_data
                    WHERE id = song.song_data_id) AS original_link,
                   sources, entry_number, entry_code
            FROM current_song AS song
            WHERE year_id = %s AND country_id = %s AND entry_number = %s
        """,
            (year, country.upper(), entry_number),
        )
    elif year < 0:
        session_data = get_user_id_from_session(request.cookies.get("session"))
        current_user_id = session_data[0] if session_data else None
        cursor.execute(
            """
                SELECT id, title, native_title, artist, artist_credit_set_id,
                       is_placeholder,
                       title_language_id, native_language_id, video_link, poster_link,
                       vtt_link, snippet_start, snippet_end, snippet2_start, snippet2_end,
                       translated_lyrics,
                       romanized_lyrics, native_lyrics, notes, submitter_id,
                       (SELECT mod_notes FROM song_data WHERE id = song.song_data_id) AS mod_notes,
                       (SELECT original_link FROM song_data
                        WHERE id = song.song_data_id) AS original_link,
                       sources, entry_number, entry_code
                FROM current_song AS song
                WHERE year_id = %(year)s AND country_id = %(country)s
                  AND main_participant
                  AND (
                      submitter_id = %(user)s
                      OR EXISTS (
                          SELECT 1 FROM national_final_song
                          JOIN national_final
                            ON national_final.id = national_final_song.national_final_id
                          WHERE national_final_song.song_id = song.id
                            AND national_final.owner_id = %(user)s
                      )
                  )
                ORDER BY entry_number
                LIMIT 1
            """,
            {"year": year, "country": country.upper(), "user": current_user_id},
        )
    else:
        cursor.execute(
            """
            SELECT id, title, native_title, artist, artist_credit_set_id,
                   is_placeholder,
                   title_language_id, native_language_id, video_link, poster_link,
                   vtt_link, snippet_start, snippet_end, snippet2_start, snippet2_end,
                   translated_lyrics,
                   romanized_lyrics, native_lyrics, notes, submitter_id,
                   (SELECT mod_notes FROM song_data WHERE id = song.song_data_id) AS mod_notes,
                   (SELECT original_link FROM song_data
                    WHERE id = song.song_data_id) AS original_link,
                   sources, entry_number, entry_code
            FROM current_song AS song
            WHERE year_id = %s AND country_id = %s AND main_participant
            ORDER BY entry_number
            LIMIT 1
        """,
            (year, country.upper()),
        )
    row = cursor.fetchone()
    if not row:
        return {"error": "Song not found"}, 404

    song_id = row["id"]
    artists = fetch_artist_credits(cursor, row["artist_credit_set_id"])

    cursor.execute(
        """
        SELECT language.id, language.name
        FROM current_song AS song
        JOIN language_set_language AS member
          ON member.language_set_id = song.language_set_id
        JOIN language ON member.language_id = language.id
        WHERE song.id = %s
        ORDER BY member.priority
    """,
        (song_id,),
    )
    languages = [{"id": r["id"], "name": r["name"]} for r in cursor.fetchall()]

    cursor.execute(
        """
        SELECT member.start_seconds, member.tonic, member.mode,
               member.microtonal, member.notes
        FROM current_song AS song
        JOIN key_signature_set_key_signature AS member
          ON member.key_signature_set_id = song.key_signature_set_id
        WHERE song.id = %s
        ORDER BY member.priority
    """,
        (song_id,),
    )
    key_signatures = [
        {
            "start_seconds": r["start_seconds"],
            "tonic": r["tonic"],
            "mode": r["mode"],
            "microtonal": bool(r["microtonal"]),
            "notes": r["notes"],
        }
        for r in cursor.fetchall()
    ]

    cursor.execute(
        """
        SELECT member.start_seconds, member.numerator, member.denominator,
               member.notes
        FROM current_song AS song
        JOIN time_signature_set_time_signature AS member
          ON member.time_signature_set_id = song.time_signature_set_id
        WHERE song.id = %s
        ORDER BY member.priority
    """,
        (song_id,),
    )
    time_signatures = [
        {
            "start_seconds": r["start_seconds"],
            "numerator": r["numerator"],
            "denominator": r["denominator"],
            "notes": r["notes"],
        }
        for r in cursor.fetchall()
    ]

    cursor.execute(
        """
        SELECT subgenre.id, subgenre.name AS subgenre_name,
               genre.id AS genre_id, genre.name AS genre_name
        FROM current_song AS song
        JOIN genre_set_subgenre AS member
          ON member.genre_set_id = song.genre_set_id
        JOIN subgenre ON subgenre.id = member.subgenre_id
        JOIN genre ON genre.id = subgenre.genre_id
        WHERE song.id = %s
        ORDER BY member.priority
    """,
        (song_id,),
    )
    subgenres = [
        {
            "id": r["id"],
            "name": r["subgenre_name"],
            "genre_id": r["genre_id"],
            "genre_name": r["genre_name"],
        }
        for r in cursor.fetchall()
    ]

    return {
        "id": song_id,
        "year": year,
        "country": country,
        "entry_number": row["entry_number"],
        "entry_code": row["entry_code"],
        "title": row["title"],
        "native_title": row["native_title"],
        "artist": row["artist"],
        "artists": artists,
        "is_placeholder": bool(row["is_placeholder"]),
        "title_language_id": row["title_language_id"],
        "native_language_id": row["native_language_id"],
        "video_link": row["video_link"],
        "poster_link": row["poster_link"],
        "vtt_link": row["vtt_link"],
        "snippet_start": (
            format_seconds(row["snippet_start"]) if row["snippet_start"] is not None else None
        ),
        "snippet_end": (
            format_seconds(row["snippet_end"]) if row["snippet_end"] is not None else None
        ),
        "snippet2_start": (
            format_seconds(row["snippet2_start"]) if row["snippet2_start"] is not None else None
        ),
        "snippet2_end": (
            format_seconds(row["snippet2_end"]) if row["snippet2_end"] is not None else None
        ),
        "translated_lyrics": row["translated_lyrics"],
        "romanized_lyrics": row["romanized_lyrics"],
        "native_lyrics": row["native_lyrics"],
        "notes": row["notes"],
        **({
            "mod_notes": row["mod_notes"],
            "original_link": row["original_link"],
        } if permissions.can_moderate else {}),
        "sources": row["sources"],
        "user_id": row["submitter_id"] or 0,
        "languages": languages,
        "key_signatures": key_signatures,
        "time_signatures": time_signatures,
        "subgenres": subgenres,
    }

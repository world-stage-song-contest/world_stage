from dataclasses import dataclass
from typing import LiteralString

from flask import Blueprint, redirect, request, url_for

from ..db import fetchone, get_db
from ..utils import UserPermissions, get_countries, render_template, require_user, with_permissions
from ..utils.voting import parse_ballot_form
from ..utils.world_stage_250 import get_event_results

bp = Blueprint("world_stage_250", __name__, url_prefix="/ws250")

_ELIGIBLE_ENTRIES: LiteralString = """
    FROM song
    JOIN year ON year.id = song.year_id
    JOIN country ON country.id = song.country_id
    JOIN LATERAL (
        SELECT data.title, data.artist_credit_set_id, data.submitter_id
        FROM song_data AS data
        WHERE data.song_id = song.id OR (
            data.song_id IS NULL AND data.country_id = song.country_id
            AND data.year_id = song.year_id
            AND data.entry_number IS NOT DISTINCT FROM song.entry_number
        )
        ORDER BY data.created_at DESC, data.id DESC
        LIMIT 1
    ) AS data ON true
    LEFT JOIN LATERAL (
        SELECT status.is_placeholder
        FROM song_status AS status
        WHERE status.song_id = song.id
        ORDER BY status.created_at DESC, status.id DESC
        LIMIT 1
    ) AS status ON true
    WHERE year.status = 'closed' AND song.main_participant
      AND NOT COALESCE(status.is_placeholder, false)
      AND data.title IS NOT NULL AND data.artist_credit_set_id IS NOT NULL
      AND (%s OR song.year_id >= 0)
      AND data.submitter_id IS DISTINCT FROM %s
"""


@dataclass
class Event:
    id: int
    year: int
    name: str
    voting_open: bool
    allow_specials: bool
    point_system: dict

    @property
    def points(self) -> list[int]:
        return sorted(self.point_system["metadata"].get("points", []), reverse=True)


def _event(cursor, year: int, *, lock: bool = False) -> Event | None:
    query: LiteralString = """
        SELECT event.id, event.year_id, event.show_name AS name,
               COALESCE((event.metadata->>'allow_specials')::boolean, true) AS allow_specials,
               COALESCE(event.voting_opens <= CURRENT_TIMESTAMP AND
                   (event.voting_closes IS NULL OR event.voting_closes >= CURRENT_TIMESTAMP),
                   false) AS voting_open, system.id AS point_system_id,
               system.kind, system.metadata
        FROM show AS event
        JOIN point_system AS system ON system.id = event.point_system_id
        WHERE event.year_id = %s AND event.show_type = 'ws250'
    """
    if lock:
        query += " FOR UPDATE OF event"
    cursor.execute(query, (year,))
    row = cursor.fetchone()
    if row is None:
        return None
    return Event(
        id=row["id"],
        year=row["year_id"],
        name=row["name"],
        voting_open=row["voting_open"],
        allow_specials=row["allow_specials"],
        point_system={
            "id": row["point_system_id"], "kind": row["kind"], "metadata": row["metadata"]
        },
    )


def _songs(
    cursor, event: Event, voter_id: int, *, year=None, country=None, song_ids=None
) -> list[dict]:
    cursor.execute(
        """
        SELECT song.id, data.title, artist_credit_name(data.artist_credit_set_id) AS artist,
               song.year_id AS year, COALESCE(year.special_name, year.id::text) AS year_name,
               song.country_id, country.name AS country_name
        """ + _ELIGIBLE_ENTRIES + """
          AND (%s::bigint IS NULL OR song.year_id = %s)
          AND (%s::text IS NULL OR song.country_id = %s)
          AND (%s::bigint[] IS NULL OR song.id = ANY(%s::bigint[]))
        ORDER BY (song.year_id < 0), song.year_id DESC, country.name, song.entry_number, song.id
        """,
        (event.allow_specials, voter_id, year, year, country, country, song_ids, song_ids),
    )
    return cursor.fetchall()


@bp.get("/")
def index():
    return redirect(url_for("year.index", _anchor="world-stage-250"))


def _results_page(year: int, permissions: UserPermissions, template: str):
    event = _event(get_db().cursor(), year)
    if event is None:
        return render_template("error.html", error="Event not found"), 404
    if event.voting_open and not permissions.can_view_early_results:
        return render_template(
            "error.html", error="Results are not available while voting is open"
        ), 403
    result = get_event_results(
        event.id, include_ballots=template == "world_stage_250/detailed.html"
    )
    if result is None:
        return render_template("error.html", error="Event not found"), 404
    return render_template(template, **result)


@bp.get("/<int:year>/results")
@with_permissions
def results(year: int, permissions: UserPermissions):
    return _results_page(year, permissions, "world_stage_250/summary.html")


@bp.get("/<int:year>/detailed")
@with_permissions
def detailed_results(year: int, permissions: UserPermissions):
    return _results_page(year, permissions, "world_stage_250/detailed.html")


@bp.get("/<int:year>/songs")
@require_user(message="Please log in to vote")
def songs(year: int, user: tuple[int, str]):
    cursor = get_db().cursor()
    event = _event(cursor, year)
    if event is None:
        return {"error": "Event not found"}, 404
    if not event.voting_open:
        return {"error": "Voting is closed"}, 400
    song_year = request.args.get("year")
    try:
        song_year = int(song_year) if song_year else None
        if song_year is not None and not -(2**63) <= song_year < 2**63:
            raise ValueError
    except ValueError:
        return {"error": "Invalid year"}, 400
    country = request.args.get("country") or None
    return {"songs": _songs(cursor, event, user[0], year=song_year, country=country)}


@bp.route("/<int:year>", methods=["GET", "POST"])
@require_user(message="Please log in to vote")
def vote(year: int, user: tuple[int, str]):
    db = get_db()
    cursor = db.cursor()
    event = _event(cursor, year, lock=request.method == "POST")
    if event is None:
        return render_template("error.html", error="Event not found"), 404
    if not event.voting_open:
        return render_template("error.html", error="Voting is closed"), 400

    voter_id, username = user
    countries = get_countries()
    cursor.execute(
        """
        SELECT id, nickname, country_id FROM vote_set
        WHERE show_id = %s AND voter_id = %s AND result_mode = 'official'
        """,
        (event.id, voter_id),
    )
    ballot = cursor.fetchone()
    nickname = ballot["nickname"] if ballot else ""
    country_id = ballot["country_id"] if ballot else ""
    errors = []
    votes = []
    eligible_ids: set[int] = set()

    if request.method == "POST":
        nickname = request.form.get("nickname", "").strip()
        country_id = request.form.get("country", "")
        if len(nickname) > 64:
            errors.append("Display Name must be at most 64 characters.")
        if country_id not in {country.cc for country in countries}:
            errors.append("Select a country to vote under.")
        cursor.execute(
            "SELECT song.id " + _ELIGIBLE_ENTRIES, (event.allow_specials, voter_id)
        )
        eligible_ids = {row["id"] for row in cursor.fetchall()}
        votes, vote_errors = parse_ballot_form(request.form, event, eligible_ids)
        cursor.execute(
            "SELECT id FROM current_song WHERE id = ANY(%s) AND submitter_id = %s",
            ([song_id for _score, song_id in votes], voter_id),
        )
        own_ids = {row["id"] for row in cursor.fetchall()}
        for message in vote_errors:
            if message != "Votes must reference songs in this show.":
                errors.append(message)
                continue
            if own_ids:
                errors.append("You cannot vote for your own song.")
            if any(
                song_id not in eligible_ids and song_id not in own_ids
                for _score, song_id in votes
            ):
                errors.append(
                    "Choose songs from closed years and specials."
                    if event.allow_specials else "Choose songs from closed years."
                )
        if not errors:
            cursor.execute(
                """
                INSERT INTO vote_set
                    (show_id, voter_id, nickname, country_id, ip_address)
                VALUES (%s, %s, %s, %s, %s)
                ON CONFLICT (voter_id, show_id, result_mode) DO UPDATE
                SET nickname = EXCLUDED.nickname, country_id = EXCLUDED.country_id,
                    ip_address = EXCLUDED.ip_address
                RETURNING id
                """,
                (event.id, voter_id, nickname or None, country_id, request.remote_addr),
            )
            ballot_id = fetchone(cursor)["id"]
            cursor.execute(
                "DELETE FROM vote WHERE vote_set_id = %s", (ballot_id,)
            )
            cursor.executemany(
                """
                INSERT INTO vote (vote_set_id, song_id, score)
                VALUES (%s, %s, %s)
                """,
                [(ballot_id, song_id, score) for score, song_id in votes],
            )
            db.commit()
            return render_template(
                "vote/success.html", action="updated" if ballot else "added",
                what="vote", what_act="voting",
            )
        votes = [(score, song_id) for score, song_id in votes if song_id in eligible_ids]
    elif ballot:
        cursor.execute(
            "SELECT score, song_id FROM vote WHERE vote_set_id = %s",
            (ballot["id"],),
        )
        votes = [(row["score"], row["song_id"]) for row in cursor.fetchall()]

    selected_scores: dict[int, int | str] = {
        song_id: score for score, song_id in sorted(votes, reverse=True)
    }
    if errors and event.point_system["kind"] == "pool":
        for key in request.form:
            if not key.startswith("song-"):
                continue
            try:
                song_id = int(key[5:])
            except ValueError:
                continue
            if song_id in eligible_ids:
                selected_scores[song_id] = request.form.get(key, "")
    selected_by_id = {
        song["id"]: song
        for song in _songs(cursor, event, voter_id, song_ids=list(selected_scores))
    }
    selected_songs = [
        {**selected_by_id[song_id], "score": score}
        for song_id, score in selected_scores.items()
        if song_id in selected_by_id
    ]
    cursor.execute(
        """
        SELECT DISTINCT song.year_id AS year,
               COALESCE(year.special_name, year.id::text) AS year_name,
               song.country_id, country.name AS country_name
        """ + _ELIGIBLE_ENTRIES,
        (event.allow_specials, voter_id),
    )
    catalog = cursor.fetchall()
    years = {row["year"]: row["year_name"] for row in catalog}
    song_countries = {row["country_id"]: row["country_name"] for row in catalog}
    country_years: dict[str, list[int]] = {}
    for row in catalog:
        country_years.setdefault(row["country_id"], []).append(row["year"])
    cursor.execute(
        "SELECT COUNT(*) AS count FROM vote_set WHERE show_id = %s AND result_mode = 'official'",
        (event.id,),
    )
    return render_template(
        "world_stage_250/vote.html",
        event=event,
        show_name=f"World Stage 250: {event.name}",
        username=username,
        nickname=nickname,
        selected_country=country_id,
        countries=countries,
        vote_count=fetchone(cursor)["count"],
        points=event.points,
        point_system=event.point_system,
        selected_songs=selected_songs,
        song_years=[
            {"id": song_year, "name": years[song_year]}
            for song_year in sorted(years, key=lambda value: (value < 0, -value))
        ],
        song_countries=[
            {"id": code, "name": name, "years": country_years[code]}
            for code, name in sorted(song_countries.items(), key=lambda pair: pair[1])
        ],
        songs_url=url_for("world_stage_250.songs", year=year),
        errors=errors,
    ), 400 if errors else 200

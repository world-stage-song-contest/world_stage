from flask import Blueprint, request

from ..db import get_db
from ..utils import (
    get_closed_years,
    get_genre_history,
    get_show_results_for_songs,
    render_template,
)
from ..utils.national_final_results import get_national_final_results_for_songs

bp = Blueprint("genre", __name__, url_prefix="/genre")


def _find_genre(name: str) -> dict | None:
    cursor = get_db().cursor()
    cursor.execute(
        """
        SELECT MIN(name) AS name
        FROM subgenre
        WHERE LOWER(name) = LOWER(%s)
        GROUP BY LOWER(name)
        """,
        (name,),
    )
    return cursor.fetchone()


@bp.get("")
def index():
    cursor = get_db().cursor()
    cursor.execute(
        """
        SELECT MIN(subgenre.name) AS name, COUNT(DISTINCT song.id) AS entry_count
        FROM subgenre
        JOIN genre_set_subgenre AS member ON member.subgenre_id = subgenre.id
        JOIN current_song AS song ON song.genre_set_id = member.genre_set_id
        JOIN year ON year.id = song.year_id
                 AND year.status IN ('closed', 'ongoing')
        WHERE song.title IS NOT NULL AND song.artist_credit_set_id IS NOT NULL
          AND (
              song.main_participant OR EXISTS (
                  SELECT 1 FROM national_final_song WHERE song_id = song.id
              )
          )
        GROUP BY LOWER(subgenre.name)
        ORDER BY LOWER(subgenre.name)
        """
    )
    return render_template("genre/index.html", genres=cursor.fetchall())


@bp.get("/<path:name>")
def details(name: str):
    genre = _find_genre(name)
    if not genre:
        return render_template("error.html", error="Genre not found"), 404
    entries = get_genre_history(genre["name"])
    if not entries:
        return render_template("error.html", error="Genre not found"), 404
    results = get_show_results_for_songs([entry.id for entry in entries])
    return render_template(
        "genre/details.html",
        genre=genre,
        entries=[entry for entry in entries if entry.year.id >= 0 and entry.main_participant],
        special_entries=[
            entry for entry in entries if entry.year.id < 0 and entry.main_participant
        ],
        national_final_entries=[entry for entry in entries if entry.national_final_id],
        national_final_results=get_national_final_results_for_songs(
            [entry.id for entry in entries if entry.national_final_id]
        ),
        results=results,
    )


@bp.get("/<path:name>/bias")
def bias(name: str):
    genre = _find_genre(name)
    if not genre:
        return render_template("error.html", error="Genre not found"), 404

    year_from = request.args.get("from", type=int)
    year_to = request.args.get("to", type=int)
    include_revotes = request.args.get("include_revotes") == "true"
    cursor = get_db().cursor()
    cursor.execute(
        "SELECT * FROM genre_voter_bias(%s, %s, %s, %s)",
        (genre["name"], year_from, year_to, include_revotes),
    )
    return render_template(
        "inbound_bias.html",
        subject_type="genre",
        subject_name=genre["name"],
        biases=cursor.fetchall(),
        closed_years=get_closed_years(),
        year_from=year_from,
        year_to=year_to,
        include_specials=True,
        include_revotes=include_revotes,
    )

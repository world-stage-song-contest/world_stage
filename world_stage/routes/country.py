import html
import re
from collections import Counter, defaultdict
from decimal import Decimal

from flask import Blueprint, redirect, request, url_for

from .. import listens, scrobble
from ..db import get_db
from ..media import duration_for_link, is_media_link
from ..utils import (
    UserPermissions,
    get_closed_years,
    get_countries,
    get_country_history,
    get_country_name,
    get_country_national_final_history,
    get_entry_details,
    get_markdown_parser,
    get_show_results_for_songs,
    get_special_country_entries,
    render_lyrics,
    render_template,
    require_permissions,
    require_user,
    resolve_country_code,
    with_auth,
)
from ..utils.national_final_results import get_national_final_results_for_songs
from ..utils.song_revisions import create_song_revision
from .member import playlists_for_user

bp = Blueprint("country", __name__, url_prefix="/country")


def _moderator_context(song_id: int, permissions: UserPermissions) -> dict:
    if not permissions.can_moderate:
        return {}
    row = get_db().execute(
        """SELECT data.mod_notes, data.original_link FROM song_data AS data
           JOIN current_song AS song ON song.song_data_id = data.id
           WHERE song.id = %s""",
        (song_id,),
    ).fetchone()
    notes = row["mod_notes"] if row else None
    return {
        "mod_notes": get_markdown_parser(autolink=True).renderInline(notes or ""),
        "original_link": row["original_link"] if row else None,
    }


def _editable_national_final_id(song_id: int, user_id: int | None) -> int | None:
    if user_id is None:
        return None
    cursor = get_db().cursor()
    cursor.execute(
        """
        SELECT national_final.id
        FROM national_final_song
        JOIN national_final
          ON national_final.id = national_final_song.national_final_id
        WHERE national_final_song.song_id = %s
          AND national_final.owner_id = %s
        """,
        (song_id, user_id),
    )
    row = cursor.fetchone()
    return row["id"] if row else None


def _ordinal(n: int) -> str:
    suffix = "th" if 10 <= n % 100 <= 20 else {1: "st", 2: "nd", 3: "rd"}.get(n % 10, "th")
    return f"{n}{suffix}"


@bp.app_template_global("format_decimal")
def _format_decimal(value: Decimal | float) -> str:
    rounded = Decimal(str(value)).quantize(Decimal("0.1"))
    if rounded == rounded.to_integral():
        return str(rounded.to_integral())
    return str(rounded)


def _result_groups(entries: list[dict]) -> list[dict]:
    groups = defaultdict(list)
    for entry in entries:
        result = entry["result"]
        groups[(result["place"], result["total_countries"])].append(entry["label"])

    return [
        {
            "labels": labels,
            "place": place,
            "ordinal": _ordinal(place),
            "total": total,
        }
        for (place, total), labels in sorted(groups.items(), key=lambda item: item[0])
    ]


def _best_worst_results(entries: list[dict]) -> tuple[list[dict], list[dict]]:
    result_entries = [entry for entry in entries if entry.get("result")]
    if not result_entries:
        return [], []

    best_pct = max(entry["result"]["placement_percentage"] for entry in result_entries)
    worst_pct = min(entry["result"]["placement_percentage"] for entry in result_entries)
    return (
        _result_groups(
            [
                entry
                for entry in result_entries
                if entry["result"]["placement_percentage"] == best_pct
            ]
        ),
        _result_groups(
            [
                entry
                for entry in result_entries
                if entry["result"]["placement_percentage"] == worst_pct
            ]
        ),
    )


def _qualification_stats(entries: list[dict]) -> dict | None:
    attempts = 0
    score = Decimal("0")
    for entry in entries:
        result = entry["results"]
        has_final = bool(result.get("f"))
        has_second_chance = bool(result.get("sc"))
        has_semi = bool(result.get("sf"))

        if not (has_semi or has_second_chance):
            continue

        attempts += 1
        qualified = (has_semi and (has_second_chance or has_final)) or (
            has_second_chance and has_final
        )
        if qualified:
            score += Decimal("1")

    if attempts == 0:
        return None

    return {
        "percentage": (score / Decimal(attempts)) * 100,
        "score": score,
        "attempts": attempts,
    }


def _qualification_periods(entries: list[dict]) -> list[dict]:
    periods_by_id: dict[int, dict] = {}
    for entry in entries:
        period_id = entry["song"].year.id
        period = periods_by_id.setdefault(
            period_id,
            {
                "has_semi": False,
                "has_final_qualifier": False,
                "has_q_qualifier": False,
                "has_nq": False,
                "has_non_final": False,
            },
        )
        result = entry["results"]
        has_semi = bool(result.get("sf"))
        if not has_semi:
            continue

        period["has_semi"] = True
        if result.get("f"):
            period["has_final_qualifier"] = True
            period["has_q_qualifier"] = True
        elif result.get("sc"):
            period["has_q_qualifier"] = True

    for period in periods_by_id.values():
        period["has_nq"] = period["has_semi"] and not period["has_q_qualifier"]
        period["has_non_final"] = period["has_semi"] and not period["has_final_qualifier"]

    return list(periods_by_id.values())


def _current_streak(periods: list[dict], success_key: str) -> int:
    streak = 0
    for period in reversed(periods):
        if not period["has_semi"]:
            continue
        if period[success_key]:
            streak += 1
            continue
        break

    return streak


def _best_streak(periods: list[dict], success_key: str) -> int:
    best = 0
    streak = 0
    for period in periods:
        if not period["has_semi"]:
            continue
        if period[success_key]:
            streak += 1
            best = max(best, streak)
        else:
            streak = 0

    return best


def _most_frequent_submitters(songs: list) -> list[dict]:
    counted_statuses = {"closed", "ongoing"}
    counts = Counter(
        song.submitter for song in songs if song.submitter and song.year.status in counted_statuses
    )
    if not counts:
        return []

    top_count = max(counts.values())
    return [
        {"name": name, "count": count}
        for name, count in sorted(counts.items())
        if count == top_count
    ]


def _eligible_participation_entries(entries: list[dict]) -> list[dict]:
    counted_statuses = {"closed", "ongoing"}
    return [entry for entry in entries if entry["song"].year.status in counted_statuses]


def _country_stats(
    songs: list,
    results: dict[int, dict],
    *,
    special: bool = False,
    ten_year_window: set[int] | None = None,
) -> dict:
    entries = [
        {
            "song": song,
            "label": song.year.special_name if special else str(song.year.id),
            "results": results.get(song.id, {}),
            "result": results.get(song.id, {}).get("year"),
        }
        for song in songs
    ]
    participation_entries = _eligible_participation_entries(entries)
    qualification_periods = _qualification_periods(participation_entries)
    best_results, worst_results = _best_worst_results(entries)

    final_entries = [
        {
            "label": entry["label"],
            "result": entry["results"]["f"],
        }
        for entry in entries
        if entry["results"].get("f")
    ]
    qualified_finals = sum(
        1
        for entry in entries
        if entry["results"].get("f")
        and (entry["results"].get("sf") or entry["results"].get("sc"))
    )
    _, worst_final_results = _best_worst_results(final_entries)

    closed_results = [entry["result"] for entry in entries if entry.get("result")]
    wins = sum(1 for result in closed_results if result["place"] == 1)
    podiums = sum(1 for result in closed_results if result["place"] <= 3)
    top_fives = sum(1 for result in closed_results if result["place"] <= 5)
    top_tens = sum(1 for result in closed_results if result["place"] <= 10)
    avg_result = None
    if closed_results:
        avg_result = sum(
            Decimal(str(result["placement_percentage"])) for result in closed_results
        ) / len(closed_results)
    recent_results = [
        entry["result"]
        for entry in entries
        if entry.get("result")
        and ten_year_window is not None
        and entry["song"].year.id in ten_year_window
    ]
    recent_avg_result = None
    if recent_results:
        recent_avg_result = sum(
            Decimal(str(result["placement_percentage"])) for result in recent_results
        ) / len(recent_results)

    return {
        "participations": len(participation_entries),
        "first": participation_entries[0]["label"] if participation_entries else None,
        "latest": participation_entries[-1]["label"] if participation_entries else None,
        "best_results": best_results,
        "worst_results": worst_results,
        "finals": len(final_entries),
        "qualified_finals": qualified_finals,
        "automatic_finals": len(final_entries) - qualified_finals,
        "qualification": _qualification_stats(entries),
        "current_final_streak": _current_streak(
            qualification_periods,
            "has_final_qualifier",
        ),
        "best_final_streak": _best_streak(
            qualification_periods,
            "has_final_qualifier",
        ),
        "current_q_streak": _current_streak(
            qualification_periods,
            "has_q_qualifier",
        ),
        "best_q_streak": _best_streak(
            qualification_periods,
            "has_q_qualifier",
        ),
        "current_nq_streak": _current_streak(
            qualification_periods,
            "has_nq",
        ),
        "best_nq_streak": _best_streak(
            qualification_periods,
            "has_nq",
        ),
        "current_non_final_streak": _current_streak(
            qualification_periods,
            "has_non_final",
        ),
        "best_non_final_streak": _best_streak(
            qualification_periods,
            "has_non_final",
        ),
        "average_result": avg_result,
        "recent_average_result": recent_avg_result,
        "wins": wins,
        "podiums": podiums,
        "top_fives": top_fives,
        "top_tens": top_tens,
        "worst_final_results": worst_final_results,
        "most_frequent_submitters": _most_frequent_submitters(songs),
    }


@bp.get("/")
def index():
    countries = get_countries(only_participating=True)
    res = defaultdict(list)
    for c in countries:
        first_letter = c.name[0]
        res[first_letter].append(c)

    return render_template("country/index.html", countries=res)


@bp.get("/<code>/bias")
def bias(code: str):
    canonical = resolve_country_code(code.upper())
    if not canonical:
        return render_template("error.html", error=f"Country not found: {code}"), 404
    if canonical.lower() != code.lower():
        return redirect(url_for("country.bias", code=canonical.lower()), 301)

    name = get_country_name(canonical)
    year_from = request.args.get("from", type=int)
    year_to = request.args.get("to", type=int)
    include_revotes = request.args.get("include_revotes") == "true"

    db = get_db()
    cursor = db.cursor()
    cursor.execute(
        "SELECT * FROM country_voter_bias(%s, %s, %s, %s)",
        (canonical, year_from, year_to, include_revotes),
    )
    biases = [dict(r) for r in cursor]

    return render_template(
        "inbound_bias.html",
        subject_type="country",
        subject_code=canonical,
        subject_name=name,
        biases=biases,
        closed_years=get_closed_years(),
        year_from=year_from,
        year_to=year_to,
        include_specials=True,
        include_revotes=include_revotes,
    )


@bp.get("/<code>")
def country(code: str):
    canonical = resolve_country_code(code.upper())
    if canonical and canonical.lower() != code.lower():
        return redirect(url_for("country.country", code=canonical.lower()), 301)
    songs = get_country_history(code.upper())
    national_final_songs = get_country_national_final_history(code.upper())
    if not songs and not national_final_songs:
        return render_template("error.html", error=f"Songs not found for country {code}")
    name = get_country_name(code.upper())
    results = get_show_results_for_songs([s.id for s in songs])
    regular_songs = [s for s in songs if s.year.id >= 0]
    special_songs = [s for s in songs if s.year.id < 0]
    ten_year_window = set(get_closed_years()[-10:])
    return render_template(
        "country/country.html",
        songs=regular_songs,
        special_songs=special_songs,
        national_final_songs=national_final_songs,
        national_final_results=get_national_final_results_for_songs(
            [song.id for song in national_final_songs]
        ),
        country=code,
        country_name=name,
        results=results,
        stats=_country_stats(regular_songs, results, ten_year_window=ten_year_window),
        special_stats=(
            _country_stats(special_songs, results, special=True) if special_songs else None
        ),
    )


mime_types = {
    "mp4": "video/mp4",
    "m4v": "video/mp4",
    "m4a": "audio/mp4",
    "webm": "video/webm",
    "ogg": "video/ogg",
    # .mov files in this app are usually H.264/AAC inside a QuickTime
    # container, which browsers play happily when advertised as
    # video/mp4 — the canonical "video/quicktime" type makes Chrome
    # and Firefox refuse to attempt playback.
    "mov": "video/mp4",
}


def generate_iframe(url: str, img_url: str | None, vtt_url: str | None = None):
    if "youtu.be" in url:
        video_id = url.split("/")[-1].split("?", 1)[0]
        return (
            f'<iframe id="youtube-player" '
            f'src="https://www.youtube.com/embed/{video_id}?enablejsapi=1"'
            ' frameborder="0" allowfullscreen></iframe>'
        )

    elif "youtube.com/watch" in url:
        match = re.search(r"v=([^&]+)", url)
        if match:
            video_id = match.group(1)
            return (
                f'<iframe id="youtube-player" '
                f'src="https://www.youtube.com/embed/{video_id}?enablejsapi=1"'
                ' frameborder="0" allowfullscreen></iframe>'
            )

    elif "drive.google.com/file/d/" in url:
        match = re.search(r"/d/([^/]+)", url)
        if match:
            file_id = match.group(1)
            return f'<iframe src="https://drive.google.com/file/d/{file_id}/preview"></iframe>'

    elif (suffix := url.rsplit(".", 1)[-1].lower()) in mime_types:
        mime_type = mime_types[suffix]
        videojs_options = (
            '{"responsive": true, "playbackRates": '
            "[0.25, 0.5, 0.75, 1, 1.25, 1.5, 1.75, 2]}"
        )
        poster = ""
        if mime_type.startswith("audio"):
            poster = f'poster="{img_url}"'
        subtitles = ""
        if vtt_url:
            escaped_vtt_url = html.escape(vtt_url, quote=True)
            subtitles = (
                f'<track kind="subtitles" src="{escaped_vtt_url}" srclang="en" '
                'label="Subtitles" default>'
            )
        return f'''<video id="video-player"
                    class="video-js vjs-fill"
                    controls
                    crossorigin="anonymous"
                    {poster}
                    preload="metadata"
                    data-setup='{videojs_options}'>
        <source src="{url}" type="{mime_type}">
        {subtitles}
        This media format isn't supported for direct playback by your browser.
        <a href="{url}" target="_blank">Watch the video here</a>.
        </video>'''

    else:
        return f'''This media format isn't supported for direct playback by your browser.
        <a href="{url}" target="_blank">Watch the video here</a>.'''


def _spot_watch_state(user_id: int | None, song) -> tuple[bool, bool]:
    cursor = get_db().cursor()
    cursor.execute(
        """
        SELECT submissions_open,
               EXISTS (
                   SELECT 1
                   FROM year_spot_watch
                   WHERE account_id = %s
                     AND year_id = year.id
                     AND country_id = %s
                     AND entry_number = %s
               ) AS watched
        FROM year
        WHERE id = %s
        """,
        (user_id, song.country.cc, song.entry_number, song.year.id),
    )
    row = cursor.fetchone()
    return (
        bool(row and row["submissions_open"]),
        bool(user_id is not None and row and row["watched"]),
    )


@bp.get("/<code>/<int:year>", defaults={"entry_number": None})
@bp.get("/<code>/<int:year>/<int:entry_number>")
@with_auth
def details(
    code: str,
    year: int,
    entry_number: int | None,
    user: tuple[int, str] | None,
    permissions: UserPermissions,
):
    canonical = resolve_country_code(code.upper())
    if canonical and canonical.lower() != code.lower():
        return redirect(
            url_for(
                "country.details",
                code=canonical.lower(),
                year=year,
                entry_number=entry_number,
            ),
            301,
        )
    song = get_entry_details(year, code.upper(), entry_number=entry_number)
    if not song:
        return render_template(
            "error.html", error=f"Songs not found for country {code} in year {year}"
        )
    url = song.video_link
    embed = ""
    if url and url != "N/A":
        embed = generate_iframe(url, song.poster_link, song.vtt_link)
    name = get_country_name(code.upper())

    user_id = user[0] if user else None
    editable_national_final_id = _editable_national_final_id(song.id, user_id)
    can_edit = (
        permissions.can_edit
        or (user_id is not None and user_id == song.submitter_id)
        or editable_national_final_id is not None
    )
    translated_lyrics = []
    latin_lyrics = []
    native_lyrics = []
    notes = []
    sources = song.sources or ""

    md = get_markdown_parser()

    if song.translated_lyrics:
        translated_lyrics = render_lyrics(song.translated_lyrics)
    if song.latin_lyrics:
        latin_lyrics = render_lyrics(song.latin_lyrics)
    if song.native_lyrics:
        native_lyrics = render_lyrics(song.native_lyrics)
    if song.lyrics_notes:
        notes = md.renderInline(song.lyrics_notes).split("\n")

    rows = max(len(translated_lyrics), len(latin_lyrics), len(native_lyrics))
    columns = (
        (1 if translated_lyrics else 0) + (1 if latin_lyrics else 0) + (1 if native_lyrics else 0)
    )

    song_results = get_show_results_for_songs([song.id]).get(song.id, {})
    revote_results = get_show_results_for_songs(
        [song.id], result_mode="revote", include_year=False
    ).get(song.id, {})
    spot_watch_available, spot_watched = _spot_watch_state(user_id, song)

    return render_template(
        "country/details.html",
        song=song,
        embed=embed,
        name=name,
        year=year,
        rows=rows,
        columns=columns,
        sources=sources,
        native_lyrics=native_lyrics,
        latin_lyrics=latin_lyrics,
        translated_lyrics=translated_lyrics,
        can_edit=can_edit,
        editable_national_final_id=editable_national_final_id,
        can_update_duration=permissions.can_edit,
        **_moderator_context(song.id, permissions),
        notes=notes,
        song_results=song_results,
        revote_results=revote_results,
        scrobble_enabled=bool(user_id) and scrobble.has_enabled_account(user_id),
        current_user=user,
        play_snapshot=listens.song_snapshot_token(song.id),
        spot_watch_available=spot_watch_available,
        spot_watched=spot_watched,
        custom_playlists=playlists_for_user(user_id) if user_id else [],
    )


@bp.post("/duration/<int:song_id>")
@require_permissions(lambda p: p.can_edit)
@require_user()
def update_duration(
    song_id: int,
    permissions: UserPermissions,
    user: tuple[int, str],
):
    db = get_db()
    cursor = db.cursor()
    cursor.execute("SELECT video_link FROM current_song AS song WHERE id = %s", (song_id,))
    row = cursor.fetchone()
    if not row:
        return render_template("error.html", error=f"Song {song_id} not found"), 404

    duration = duration_for_link(row["video_link"])
    if is_media_link(row["video_link"]) and duration is None:
        return render_template(
            "error.html", error="Could not read the duration from the media file"
        ), 502

    create_song_revision(
        cursor,
        song_id,
        {"duration": duration},
        changed_by=user[0],
    )
    db.commit()
    return redirect(request.referrer or url_for("country.index"))


def _resolve_special(short_name: str) -> dict | None:
    db = get_db()
    cursor = db.cursor()
    cursor.execute(
        """
        SELECT id, status, special_name, special_short_name FROM year
        WHERE special_short_name = %s""",
        (short_name,),
    )
    return cursor.fetchone()


def _render_song_details(
    song,
    name,
    special_short_name,
    special_name,
    user: tuple[int, str] | None,
    permissions: UserPermissions,
):
    """Render the song details page for a special song."""
    url = song.video_link
    embed = ""
    if url and url != "N/A":
        embed = generate_iframe(url, song.poster_link, song.vtt_link)

    user_id = user[0] if user else None
    editable_national_final_id = _editable_national_final_id(song.id, user_id)
    can_edit = (
        permissions.can_edit
        or (user_id is not None and user_id == song.submitter_id)
        or editable_national_final_id is not None
    )

    md = get_markdown_parser()
    translated_lyrics = render_lyrics(song.translated_lyrics) if song.translated_lyrics else []
    latin_lyrics = render_lyrics(song.latin_lyrics) if song.latin_lyrics else []
    native_lyrics = render_lyrics(song.native_lyrics) if song.native_lyrics else []
    notes = md.renderInline(song.lyrics_notes).split("\n") if song.lyrics_notes else []
    sources = song.sources or ""

    rows = max(len(translated_lyrics), len(latin_lyrics), len(native_lyrics))
    columns = (
        (1 if translated_lyrics else 0) + (1 if latin_lyrics else 0) + (1 if native_lyrics else 0)
    )

    song_results = get_show_results_for_songs([song.id]).get(song.id, {})
    revote_results = get_show_results_for_songs(
        [song.id], result_mode="revote", include_year=False
    ).get(song.id, {})
    spot_watch_available, spot_watched = _spot_watch_state(user_id, song)

    return render_template(
        "country/details.html",
        song=song,
        embed=embed,
        name=name,
        year=special_name,
        rows=rows,
        columns=columns,
        sources=sources,
        native_lyrics=native_lyrics,
        latin_lyrics=latin_lyrics,
        translated_lyrics=translated_lyrics,
        can_edit=can_edit,
        editable_national_final_id=editable_national_final_id,
        can_update_duration=permissions.can_edit,
        **_moderator_context(song.id, permissions),
        notes=notes,
        song_results=song_results,
        revote_results=revote_results,
        special=special_short_name,
        special_name=special_name,
        scrobble_enabled=bool(user_id) and scrobble.has_enabled_account(user_id),
        current_user=user,
        play_snapshot=listens.song_snapshot_token(song.id),
        spot_watch_available=spot_watch_available,
        spot_watched=spot_watched,
        custom_playlists=playlists_for_user(user_id) if user_id else [],
    )


@bp.get("/<code>/<special_short_name>", defaults={"entry_number": None})
@bp.get("/<code>/<special_short_name>/<int:entry_number>")
@with_auth
def special_details(
    code: str,
    special_short_name: str,
    entry_number: int | None,
    user: tuple[int, str] | None,
    permissions: UserPermissions,
):
    # Don't match numeric year segments — those belong to the existing details() route
    try:
        int(special_short_name)
        return render_template("error.html", error="Not found"), 404
    except ValueError:
        pass

    canonical = resolve_country_code(code.upper())
    if canonical and canonical.lower() != code.lower():
        return redirect(
            url_for(
                "country.special_details",
                code=canonical.lower(),
                special_short_name=special_short_name,
                entry_number=entry_number,
            ),
            301,
        )

    special_year = _resolve_special(special_short_name)
    if not special_year:
        return render_template("error.html", error="Special not found"), 404

    year_id = special_year["id"]
    special_name = special_year["special_name"]
    name = get_country_name(code.upper())

    if entry_number is not None:
        # Direct song lookup by entry number
        song = get_entry_details(year_id, code.upper(), entry_number=entry_number)
        if not song:
            return render_template(
                "error.html",
                error=f"Song not found for {name} in {special_name} (entry {entry_number})",
            ), 404
        return _render_song_details(song, name, special_short_name, special_name, user, permissions)

    # No entry number — find all songs for this country in this special
    songs = get_special_country_entries(year_id, code.upper())
    if not songs:
        return render_template(
            "error.html", error=f"No songs found for {name} in {special_name}"
        ), 404

    if len(songs) == 1:
        # Only one entry — show it directly
        return _render_song_details(
            songs[0], name, special_short_name, special_name, user, permissions
        )

    # Multiple entries — show disambiguation page
    return render_template(
        "country/special_disambig.html",
        songs=songs,
        country=code,
        country_name=name,
        special=special_short_name,
        special_name=special_name,
    )

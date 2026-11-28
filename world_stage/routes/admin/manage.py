import json
import re

import psycopg
from flask import redirect, request, url_for
from psycopg.types.json import Jsonb

from ...db import fetchone, get_db
from ...discord import (
    DiscordNotificationError,
    send_final_results_notification,
    send_final_results_notification_best_effort,
    send_qualification_notification,
    send_qualification_notification_best_effort,
    send_running_order_notification,
    send_running_order_notification_best_effort,
)
from ...messaging import create_spot_watch_notifications, notify_new_message
from ...utils import (
    get_lineup_issues,
    get_unassigned_lineup_issue,
    get_user_id_from_session,
    get_years,
    parse_utc_datetime,
    render_template,
)
from ...utils.booleans import query_bool
from ...utils.show_metadata import validate_metadata
from ...utils.song_revisions import withdraw_song
from ...utils.voting import validate_pool_settings
from .common import _resolve_special, bp

NF_SLUG_RE = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
# Show codes join the special short name to other parts with "-".
SPECIAL_SHORT_NAME_RE = re.compile(r"^[a-z][a-z0-9]*$")


def _show_creation_context(
    year: int, *, selected_national_final_id: int | None = None, **extra
):
    cursor = get_db().cursor()
    cursor.execute(
        "SELECT special_name, special_short_name FROM year WHERE id = %s", (year,)
    )
    year_data = cursor.fetchone() or {}
    cursor.execute(
        """
        SELECT id, kind, metadata FROM point_system ORDER BY id
        """
    )
    point_systems = cursor.fetchall()
    cursor.execute(
        """
        SELECT id, name FROM show_types WHERE id <> 'ws250' ORDER BY sort_order
        """
    )
    show_types = cursor.fetchall()
    cursor.execute(
        """
        SELECT national_final.id, national_final.short_name, national_final.name,
               account.username AS owner, national_final.owner_country_id,
               COALESCE(MAX(show.show_number)
                   FILTER (WHERE show.show_type = 'sf'), 0) + 1
                   AS next_semifinal_number
        FROM national_final
        JOIN account ON account.id = national_final.owner_id
        LEFT JOIN show ON show.national_final_id = national_final.id
        WHERE national_final.year_id = %s
          AND national_final.status <> 'cancelled'
        GROUP BY national_final.id, account.username
        ORDER BY national_final.name
        """,
        (year,),
    )
    national_finals = cursor.fetchall()
    cursor.execute(
        """
        SELECT COALESCE(MAX(show_number), 0) + 1 AS next_semifinal_number
        FROM show
        WHERE year_id = %s AND national_final_id IS NULL AND show_type = 'sf'
        """,
        (year,),
    )
    main_next_semifinal_number = cursor.fetchone()["next_semifinal_number"]
    cursor.execute(
        """
        SELECT show.id, show.national_final_id, show.short_name, show.show_name,
               show.show_type
        FROM show
        JOIN show_types ON show_types.id = show.show_type
        WHERE show.year_id = %s AND show.show_type <> 'ws250'
        ORDER BY show.national_final_id NULLS FIRST, show_types.sort_order,
                 show.show_number NULLS FIRST, show.id
        """,
        (year,),
    )
    progression_targets = cursor.fetchall()
    return render_template(
        "admin/create_show.html",
        years=get_years(),
        year=year,
        year_data=year_data,
        point_systems=point_systems,
        show_types=show_types,
        national_finals=national_finals,
        main_next_semifinal_number=main_next_semifinal_number,
        progression_targets=progression_targets,
        selected_national_final_id=selected_national_final_id,
        **extra,
    )


def _national_final_creation_context(year: int, **extra):
    cursor = get_db().cursor()
    cursor.execute(
        "SELECT special_name, special_short_name FROM year WHERE id = %s", (year,)
    )
    year_data = cursor.fetchone() or {}
    cursor.execute("SELECT id, username FROM account WHERE approved ORDER BY username")
    users = cursor.fetchall()
    cursor.execute(
        """
        SELECT country.id, country.name
        FROM country
        WHERE country.id <> 'XX'
          AND NOT EXISTS (
              SELECT 1 FROM national_final
              WHERE national_final.year_id = %s
                AND national_final.owner_country_id = country.id
                AND national_final.status <> 'cancelled'
          )
        ORDER BY country.name
        """,
        (year,),
    )
    return render_template(
        "admin/create_national_final.html",
        years=get_years(),
        year=year,
        year_data=year_data,
        users=users,
        countries=cursor.fetchall(),
        **extra,
    )


@bp.route("/manage/<int(signed=True):year>/create/show", methods=["GET", "POST"])
def create_show(year: int):
    if request.method == "GET":
        return _show_creation_context(
            year,
            selected_national_final_id=request.args.get("national_final_id", type=int),
        )
    return _create_show_post(year)


@bp.route("/manage/<int(signed=True):year>/create/nf", methods=["GET", "POST"])
def create_national_final(year: int):
    if request.method == "GET":
        return _national_final_creation_context(year)
    return _create_national_final_post(year)


def _create_national_final_post(year: int):
    db = get_db()
    cursor = db.cursor()
    try:
        owner_id = int(request.form.get("owner_id", ""))
        owner_country_id = request.form.get("owner_country_id", "").strip() or None
        short_name = (
            owner_country_id.lower()
            if owner_country_id
            else request.form.get("short_name", "").strip().lower()
        )
        name = request.form.get("name", "").strip()
        if not name or not NF_SLUG_RE.fullmatch(short_name):
            raise ValueError("A national-final name and URL-safe identifier are required")
        cursor.execute(
            """
            INSERT INTO national_final (
                year_id, owner_id, owner_country_id, short_name, name
            ) VALUES (%s, %s, %s, %s, %s)
            RETURNING id
            """,
            (year, owner_id, owner_country_id, short_name, name),
        )
        national_final_id = cursor.fetchone()["id"]
        if owner_country_id:
            cursor.execute(
                """
                INSERT INTO national_final_song (national_final_id, song_id)
                SELECT %s, id
                FROM current_song
                WHERE year_id = %s AND country_id = %s AND main_participant
                """,
                (national_final_id, year, owner_country_id),
            )
            cursor.execute(
                """
                UPDATE song SET main_participant = false
                WHERE year_id = %s AND country_id = %s
                """,
                (year, owner_country_id),
            )
            cursor.execute(
                "SELECT normalize_national_final_entry_numbers(%s, %s)",
                (year, owner_country_id),
            )
        db.commit()
    except (psycopg.Error, ValueError) as exc:
        db.rollback()
        return _national_final_creation_context(
            year, error=str(exc), form=request.form
        ), 400

    return redirect(url_for("admin.create_show", year=year, national_final_id=national_final_id))


def _create_show_post(year: int):
    db = get_db()
    cur = db.cursor()
    try:
        show_type = request.form.get("show_type", "").strip()
        if show_type == "ws250":
            raise ValueError("Use World Stage 250 management to create this show.")
        cur.execute("SELECT 1 FROM show_types WHERE id = %s", (show_type,))
        if not cur.fetchone():
            raise ValueError("Unknown show type")
        show_number_value = request.form.get("show_number", "").strip()
        show_number = int(show_number_value) if show_number_value else None
        if show_number is not None and (show_type != "sf" or show_number <= 0):
            raise ValueError("Only semi-finals can have a positive show number")
        short_name = f"{show_type}{show_number or ''}"

        point_system_value = request.form.get("point_system_id", "1")
        if point_system_value == "pool":
            system = {
                "total_points": int(request.form.get("total_points", "")),
                "min_items": int(request.form.get("min_items", "1")),
                "min_points_per_item": int(request.form.get("min_points_per_item", "1")),
            }
            for key in ("max_items", "max_points_per_item"):
                value = request.form.get(key, "").strip()
                system[key] = int(value) if value else None
            system["require_all_points"] = "require_all_points" in request.form
            message = validate_pool_settings(system)
            if message:
                raise ValueError(message)
            cur.execute(
                """INSERT INTO point_system (kind, metadata)
                   VALUES ('pool', %s) RETURNING id""",
                (Jsonb(system),),
            )
            point_system_id = fetchone(cur)["id"]
        elif point_system_value == "custom":
            raw_scores = request.form.get("custom_points", "")
            try:
                scores = [
                    int(value)
                    for value in re.split(r"[\s,]+", raw_scores.strip())
                    if value
                ]
            except ValueError as exc:
                raise ValueError(
                    "Custom points must be comma- or space-separated integers"
                ) from exc
            if not scores or any(score <= 0 for score in scores):
                raise ValueError("Custom points must contain positive integers")
            if len(set(scores)) != len(scores) or scores != sorted(scores, reverse=True):
                raise ValueError("Custom points must be unique and in descending order")
            metadata = Jsonb({"points": scores})
            cur.execute(
                "SELECT id FROM point_system WHERE kind = 'ranked' AND metadata = %s LIMIT 1",
                (metadata,),
            )
            existing = cur.fetchone()
            if existing:
                point_system_id = existing["id"]
            else:
                cur.execute(
                    "INSERT INTO point_system (kind, metadata) VALUES ('ranked', %s) RETURNING id",
                    (metadata,),
                )
                point_system_id = fetchone(cur)["id"]
        else:
            point_system_id = int(point_system_value)
            cur.execute("SELECT 1 FROM point_system WHERE id = %s", (point_system_id,))
            if not cur.fetchone():
                raise ValueError("Unknown point system")

        selected_event = request.form.get("national_final_id", "main").strip()
        national_final_id = None
        if selected_event != "main":
            national_final_id = selected_event
            national_final_id = int(national_final_id)
            cur.execute(
                "SELECT id FROM national_final WHERE id = %s AND year_id = %s "
                "AND status <> 'cancelled'",
                (national_final_id, year),
            )
            if not cur.fetchone():
                raise ValueError("National final not found in this year")

        composite_short_name = short_name
        if national_final_id is not None:
            cur.execute("SELECT short_name FROM national_final WHERE id = %s", (national_final_id,))
            composite_short_name = f"{cur.fetchone()['short_name']}-{short_name}"
        if national_final_id is not None:
            cur.execute(
                "SELECT 1 FROM show WHERE year_id = %s "
                "AND national_final_id IS NULL AND short_name = %s",
                (year, composite_short_name),
            )
        else:
            cur.execute(
                """
                SELECT 1 FROM show
                JOIN national_final ON national_final.id = show.national_final_id
                WHERE show.year_id = %s
                  AND national_final.short_name || '-' || show.short_name = %s
                """,
                (year, short_name),
            )
        if cur.fetchone():
            raise ValueError(
                f"The public show identifier '{composite_short_name}' is already in use"
            )

        progression_specs: list[tuple[int, int, int]] = []
        target_values = request.form.getlist("progression_target_id")
        count_values = request.form.getlist("progression_count")
        if target_values or count_values:
            if len(target_values) != len(count_values):
                raise ValueError("Invalid progression mapping")
            for target_value, count_value in zip(
                target_values, count_values, strict=True
            ):
                if not target_value and not count_value:
                    continue
                if not target_value or not count_value:
                    raise ValueError(
                        "Each progression needs a destination and qualifier count"
                    )
                count = int(count_value)
                if count <= 0:
                    raise ValueError("Qualifier counts must be positive")
                progression_specs.append(
                    (int(target_value), count, len(progression_specs) + 1)
                )

            for target_id, _count, _priority in progression_specs:
                cur.execute(
                    """
                    SELECT 1 FROM show
                    WHERE id = %s AND year_id = %s
                      AND national_final_id IS NOT DISTINCT FROM %s
                    """,
                    (target_id, year, national_final_id),
                )
                if not cur.fetchone():
                    raise ValueError("Progression destination is not in this event")

        raw_date = request.form.get("date", "").strip()
        date_value = parse_utc_datetime(raw_date) if raw_date else None
        cur.execute(
        """
        INSERT INTO show (
            year_id, point_system_id, show_type, show_number, date,
            status, national_final_id
        ) VALUES (%s, %s, %s, %s, %s, 'none', %s)
        RETURNING id
        """,
            (year, point_system_id, show_type, show_number, date_value, national_final_id),
        )
        source_show_id = cur.fetchone()["id"]
        for target_id, count, priority in progression_specs:
            cur.execute(
                """
                INSERT INTO show_progression (
                    source_show_id, target_show_id, qualifier_count, priority
                ) VALUES (%s, %s, %s, %s)
                """,
                (source_show_id, target_id, count, priority),
            )
        db.commit()
    except (psycopg.Error, ValueError) as e:
        db.rollback()
        return _show_creation_context(year, error=str(e), form=request.form), 400

    cur.execute("SELECT special_short_name FROM year WHERE id = %s", (year,))
    special_short_name = fetchone(cur)["special_short_name"]
    if national_final_id is not None:
        cur.execute("SELECT short_name FROM national_final WHERE id = %s", (national_final_id,))
        nf_short_name = fetchone(cur)["short_name"]
        if special_short_name:
            return redirect(url_for(
                "year.manage_special_nf", short_name=special_short_name, nf_short_name=nf_short_name
            ))
        return redirect(url_for("year.manage_nf", year=year, nf_short_name=nf_short_name))
    if special_short_name:
        return redirect(url_for("admin.manage_special", short_name=special_short_name))
    return redirect(url_for("admin.manage", year=year))

@bp.get("/manage")
def manage_index():
    db = get_db()
    cursor = db.cursor()

    cursor.execute(
        """
        SELECT id, status, special_name, special_short_name
        FROM year ORDER BY id
        """
    )
    rows = cursor.fetchall()
    regular_years = [r for r in rows if r["id"] >= 0]
    specials = [r for r in rows if r["id"] < 0]

    return render_template(
        "admin/manage_index.html", years=regular_years, specials=specials
    )


def _create_year_from_form(cursor) -> str:
    if request.form.get("kind") == "special":
        name = request.form.get("special_name", "").strip()
        short_name = request.form.get("special_short_name", "").strip().lower()
        if not name or len(name) > 128:
            raise ValueError("Enter a name with 1 to 128 characters.")
        if not SPECIAL_SHORT_NAME_RE.fullmatch(short_name) or len(short_name) > 20:
            raise ValueError(
                "Enter a short name with 1 to 20 lowercase letters and digits. "
                "It must start with a letter."
            )
        cursor.execute("SELECT 1 FROM year WHERE special_short_name = %s", (short_name,))
        if cursor.fetchone():
            raise ValueError(f"Special '{short_name}' already exists.")
        cursor.execute(
            """INSERT INTO year (id, status, special_name, special_short_name)
               SELECT LEAST(COALESCE(MIN(id), 0), 0) - 1, 'open', %s, %s FROM year""",
            (name, short_name),
        )
        return url_for("admin.manage_special", short_name=short_name)

    year = request.form.get("year", type=int)
    if year is None or not 1 <= year <= 9999:
        raise ValueError("Enter a year between 1 and 9999.")
    cursor.execute("SELECT 1 FROM year WHERE id = %s", (year,))
    if cursor.fetchone():
        raise ValueError(f"Year {year} already exists.")
    cursor.execute("INSERT INTO year (id, status) VALUES (%s, 'open')", (year,))
    return url_for("admin.manage", year=year)


@bp.route("/manage/create", methods=["GET", "POST"])
def create_year():
    if request.method == "GET":
        return render_template("admin/create_year.html", form={})
    db = get_db()
    cursor = db.cursor()
    try:
        location = _create_year_from_form(cursor)
        db.commit()
    except (ValueError, psycopg.Error) as exc:
        db.rollback()
        return render_template(
            "admin/create_year.html", error=str(exc), form=request.form
        ), 400
    return redirect(location)


def _render_manage(year_id: int, year_data: dict):
    """Render the show-management page for a given year row."""
    cursor = get_db().cursor()
    cursor.execute(
        """
        SELECT show.id, show.show_name, show.short_name, show.show_type,
               show.date, show.status, show.metadata,
               show.voting_opens, show.voting_closes, show.predictions_close,
               EXISTS (
                   SELECT 1 FROM show_progression
                   WHERE source_show_id = show.id
               ) AS has_progression
        FROM show
        JOIN show_types ON show_types.id = show.show_type
        WHERE year_id = %s AND national_final_id IS NULL AND show.show_type <> 'ws250'
        ORDER BY show_types.sort_order, show.show_number NULLS FIRST, show.id
    """,
        (year_id,),
    )
    shows = cursor.fetchall()
    cursor.execute(
        "SELECT short_name, name FROM national_final WHERE year_id = %s ORDER BY name",
        (year_id,),
    )
    national_finals = cursor.fetchall()
    cursor.execute(
        """SELECT id, name FROM country
           WHERE is_participating AND id <> 'XX'
             AND available_from <= %s AND available_until >= %s
           ORDER BY name, id""",
        (year_id, year_id),
    )
    countries = cursor.fetchall()
    return render_template(
        "admin/manage_shows.html",
        year=year_data,
        shows=shows,
        countries=countries,
        national_finals=national_finals,
    )


@bp.get("/manage/<int:year>")
def manage(year: int):
    cursor = get_db().cursor()
    cursor.execute(
        """SELECT id, status, submissions_open, host_id, scoreboard_style, metadata
           FROM year WHERE id = %s AND id >= 0""",
        (year,),
    )
    year_data = cursor.fetchone()
    if not year_data:
        return render_template("error.html", error=f"Year {year} not found"), 404

    return _render_manage(year, year_data)


@bp.get("/manage/special/<short_name>")
def manage_special(short_name: str):
    year_data = _resolve_special(short_name)
    if not year_data:
        return render_template("error.html", error=f"Special '{short_name}' not found"), 404

    return _render_manage(year_data["id"], year_data)


def _is_host_country(cursor, host_id: str, year: int) -> bool:
    cursor.execute(
        """SELECT 1 FROM country WHERE id = %s AND is_participating AND id <> 'XX'
           AND available_from <= %s AND available_until >= %s""", (host_id, year, year),
    )
    return cursor.fetchone() is not None


def _set_year_host(cursor, year: int, raw_host_id):
    if year < 0:
        return render_template(
            "error.html", error="Special years cannot have a host"
        ), 400

    if raw_host_id is not None and not isinstance(raw_host_id, str):
        return render_template(
            "error.html", error="Invalid host country"
        ), 400
    host_id = (raw_host_id or "").strip() or None
    if host_id is not None:
        if not _is_host_country(cursor, host_id, year):
            return render_template(
                "error.html", error=f"Invalid host country '{host_id}'"
            ), 400

        cursor.execute(
            """SELECT id FROM show
               WHERE year_id = %s AND short_name = 'f'
                 AND national_final_id IS NULL""",
            (year,),
        )
        final = cursor.fetchone()
        if not final:
            return render_template(
                "error.html", error=f"Final show for {year} not found"
            ), 400

        cursor.execute(
            """
            SELECT id
            FROM song
            WHERE year_id = %s AND country_id = %s AND main_participant
            ORDER BY entry_number NULLS LAST, id
            LIMIT 1
            """,
            (year, host_id),
        )
        host_entry = cursor.fetchone()
        if not host_entry:
            return render_template(
                "error.html",
                error=f"No {host_id} entry found for {year}",
            ), 400

        cursor.execute(
            """
            INSERT INTO song_show (song_id, show_id, running_order)
            VALUES (%s, %s, 1)
            ON CONFLICT (song_id, show_id) DO UPDATE
            SET running_order = 1
            """,
            (host_entry["id"], final["id"]),
        )

    cursor.execute(
        "UPDATE year SET host_id = %s WHERE id = %s AND id >= 0",
        (host_id, year),
    )
    if cursor.rowcount == 0:
        return render_template("error.html", error=f"Year {year} not found"), 404
    return None


def _save_year_settings(cursor, year: int, body, is_form: bool):
    cursor.execute("SELECT * FROM year WHERE id = %s FOR UPDATE", (year,))
    previous = cursor.fetchone()
    if previous is None:
        return render_template("error.html", error="Year not found"), 404
    status = body.get("year_status")
    if status not in ("open", "closed", "ongoing"):
        return render_template("error.html", error="Invalid year status"), 400
    style = body.get("scoreboard_style") or None
    if style not in (None, "esc-1997"):
        return render_template("error.html", error="Invalid scoreboard style"), 400
    flags = {
        key: query_bool(body, key, False) if is_form else body.get(key, False)
        for key in ("opening", "countdown", "submissions_open")
    }
    if not all(isinstance(value, bool) for value in flags.values()):
        return render_template("error.html", error="Invalid checkbox value"), 400
    metadata = {key: flags[key] for key in ("opening", "countdown")}
    if "poster_url" in body:
        poster = body["poster_url"]
        metadata["poster_url"] = poster.strip() or None if isinstance(poster, str) else poster
    if error := validate_metadata(metadata, year=True):
        return render_template("error.html", error=error), 400
    host = body.get("host_id")
    if host is not None and not isinstance(host, str):
        return render_template("error.html", error="Invalid host country"), 400
    host = (host or "").strip() or None
    if year < 0 and host is not None:
        return render_template("error.html", error="Special years cannot have a host"), 400
    if (host is not None and host == previous["host_id"]
            and not _is_host_country(cursor, host, year)):
        return render_template("error.html", error=f"Invalid host country '{host}'"), 400
    if year >= 0 and host != previous["host_id"] and (
        error := _set_year_host(cursor, year, host)
    ):
        return error
    if status == "ongoing" and previous["status"] != "ongoing":
        issue = get_unassigned_lineup_issue(cursor, year, None)
        if issue:
            return render_template(
                "error.html", error="The contest cannot start: " + issue["message"],
                lineup_issues=[issue],
            ), 400
    submissions_open = flags["submissions_open"]
    cursor.execute(
        """UPDATE year SET status = %s, submissions_open = %s, scoreboard_style = %s,
                  metadata = metadata || %s WHERE id = %s""",
        (status, submissions_open, style, Jsonb(metadata), year),
    )
    return None


@bp.post("/manage/<int(signed=True):year>")
def manage_post(year: int):
    is_form = not request.is_json
    body = request.form if is_form else request.get_json(silent=True)
    if not body:
        return render_template("error.html", error="Empty request body"), 400

    db = get_db()
    cursor = db.cursor()

    action = body.get("action", "save_year" if is_form else None)
    if not action:
        return render_template("error.html", error="No action specified"), 400

    notifications = []
    match action:
        case "save_year":
            if error := _save_year_settings(cursor, year, body, is_form):
                db.rollback()
                return error
        case "set_metadata":
            metadata = body.get("metadata")
            if error := validate_metadata(metadata, year=True):
                return {"error": error}, 400
            cursor.execute(
                "UPDATE year SET metadata = metadata || %s WHERE id = %s",
                (Jsonb(metadata), year),
            )
            if cursor.rowcount == 0:
                return {"error": "Year not found"}, 404
        case "delete_placeholders":
            user = get_user_id_from_session(request.cookies.get("session"))
            if user is None:
                return {"error": "Authentication required"}, 401
            cursor.execute("SELECT id FROM year WHERE id = %s", (year,))
            if not cursor.fetchone():
                return {"error": f"Year {year} not found"}, 404
            cursor.execute(
                "SELECT id FROM current_song WHERE year_id = %s AND is_placeholder",
                (year,),
            )
            for song in cursor.fetchall():
                withdraw_song(cursor, song["id"], changed_by=user[0])
                notifications.extend(
                    create_spot_watch_notifications(cursor, song["id"], "deleted")
                )
        case "change_year_status":
            status = body.get("year_status")
            if status not in ("open", "closed", "ongoing"):
                return render_template("error.html", error="Invalid year status"), 400

            if status == "ongoing":
                issue = get_unassigned_lineup_issue(cursor, year, None)
                if issue:
                    error = "The contest cannot start: " + issue["message"]
                    if is_form:
                        return render_template(
                            "error.html", error=error, lineup_issues=[issue]
                        ), 400
                    return {"error": error, "lineup_issues": [issue]}, 400

            cursor.execute(
                """
                UPDATE year
                SET status = %s
                WHERE id = %s
            """,
                (status, year),
            )
        case "set_submissions_open":
            submissions_open = body.get("submissions_open")
            if not isinstance(submissions_open, bool):
                return render_template(
                    "error.html", error="Invalid submissions status"
                ), 400
            cursor.execute(
                "UPDATE year SET submissions_open = %s WHERE id = %s",
                (submissions_open, year),
            )
            if cursor.rowcount == 0:
                return render_template("error.html", error=f"Year {year} not found"), 404
        case "set_scoreboard_style":
            scoreboard_style = body.get("scoreboard_style")
            if scoreboard_style not in (None, "esc-1997"):
                return render_template(
                    "error.html", error="Invalid scoreboard style"
                ), 400
            cursor.execute(
                "UPDATE year SET scoreboard_style = %s WHERE id = %s",
                (scoreboard_style, year),
            )
            if cursor.rowcount == 0:
                return render_template("error.html", error=f"Year {year} not found"), 404
        case "set_host":
            if error := _set_year_host(cursor, year, body.get("host_id")):
                return error
        case _:
            return render_template("error.html", error=f"Unknown action '{action}'"), 400
    db.commit()
    for notification in notifications:
        notify_new_message(*notification)
    if is_form:
        if year < 0:
            cursor.execute("SELECT special_short_name FROM year WHERE id = %s", (year,))
            special = cursor.fetchone()
            return redirect(url_for(
                "admin.manage_special", short_name=special["special_short_name"]
            ))
        return redirect(url_for("admin.manage", year=year))
    return {"status": "success"}, 200


@bp.post("/manage/special/<short_name>")
def manage_special_post(short_name: str):
    year = _resolve_special(short_name)
    if not year:
        return {"error": f"Special '{short_name}' not found"}, 404
    return manage_post(year["id"])


@bp.post("/manage/special/<short_name>/<show>")
def manage_show_special_post(short_name: str, show: str):
    year = _resolve_special(short_name)
    if not year:
        return {"error": f"Special '{short_name}' not found"}, 404
    return manage_show_post(year["id"], show)


@bp.post("/manage/<int:year>/<show>")
def manage_show_post(year: int, show: str):
    if show == "ws250":
        return {"error": "Use World Stage 250 management to edit this show."}, 400
    body = request.get_json()
    if not body:
        return render_template("error.html", error="Empty request body"), 400

    db = get_db()
    cursor = db.cursor()

    action = body.get("action")
    if not action:
        return render_template("error.html", error="No action specified"), 400

    notification_show_id = None
    notification_kind = None
    manual_notification = False

    match action:
        case "set_metadata":
            metadata = body.get("metadata")
            if error := validate_metadata(metadata):
                return {"error": error}, 400
            cursor.execute(
                """UPDATE show SET metadata = metadata || %s
                   WHERE show.id IN (
                       SELECT s.id FROM show AS s
                       LEFT JOIN national_final AS nf ON nf.id = s.national_final_id
                       WHERE s.year_id = %s
                         AND COALESCE(nf.short_name || '-', '') || s.short_name = %s
                   )""",
                (Jsonb(metadata), year, show),
            )
            if cursor.rowcount == 0:
                return {"error": "Show not found"}, 404
        case "open_voting":
            cursor.execute(
                """
                SELECT id, voting_opens, voting_closes FROM show
                WHERE year_id = %s AND short_name = %s
                  AND national_final_id IS NULL
                """,
                (year, show),
            )
            show_row = cursor.fetchone()
            if not show_row:
                return {"error": "Show not found"}, 404
            issues = get_lineup_issues(cursor, show_row["id"])
            if issues:
                return {
                    "error": "Lineup is not ready: "
                    + ", ".join(issue["message"] for issue in issues),
                    "lineup_issues": issues,
                }, 400
            if show_row["voting_opens"] is None or show_row["voting_closes"] is not None:
                notification_show_id = show_row["id"]
                notification_kind = "running_order"
            cursor.execute(
                """
                UPDATE show
                SET voting_opens = COALESCE(voting_opens, CURRENT_TIMESTAMP)
                  , voting_closes = NULL
                WHERE year_id = %s AND short_name = %s
                  AND national_final_id IS NULL
            """,
                (year, show),
            )
        case "close_voting":
            cursor.execute(
                """
                UPDATE show
                SET voting_closes = CURRENT_TIMESTAMP
                WHERE year_id = %s AND short_name = %s
                  AND national_final_id IS NULL
            """,
                (year, show),
            )
        case "close_predictions":
            cursor.execute(
                """
                UPDATE show
                SET predictions_close = CURRENT_TIMESTAMP
                WHERE year_id = %s AND short_name = %s
                  AND national_final_id IS NULL
            """,
                (year, show),
            )
        case "open_predictions":
            cursor.execute(
                """
                UPDATE show
                SET predictions_close = NULL
                WHERE year_id = %s AND short_name = %s
                  AND national_final_id IS NULL
            """,
                (year, show),
            )
        case "set_status":
            status = body.get("status")
            if status not in ("none", "draw", "partial", "full"):
                return render_template("error.html", error="Invalid show status"), 400

            if status in ("partial", "full"):
                cursor.execute(
                    """
                    SELECT id, status, show_type FROM show
                    WHERE year_id = %s AND short_name = %s
                      AND national_final_id IS NULL
                    """,
                    (year, show),
                )
                show_row = cursor.fetchone()
                if not show_row:
                    return {"error": "Show not found"}, 404
                issues = get_lineup_issues(cursor, show_row["id"])
                if issues:
                    return {
                        "error": "Results cannot be published: "
                        + ", ".join(issue["message"] for issue in issues),
                        "lineup_issues": issues,
                    }, 400
                if status == "partial" and show_row["status"] != "partial":
                    notification_show_id = show_row["id"]
                    notification_kind = "qualifiers"
                elif (
                    status == "full"
                    and show_row["status"] != "full"
                    and show_row["show_type"] == "f"
                ):
                    notification_show_id = show_row["id"]
                    notification_kind = "final_results"

            cursor.execute(
                """
                UPDATE show
                SET status = %s
                WHERE year_id = %s AND short_name = %s
                  AND national_final_id IS NULL
            """,
                (status, year, show),
            )
        case "send_discord_notification":
            cursor.execute(
                """
                SELECT id, status FROM show
                WHERE year_id = %s AND short_name = %s
                  AND national_final_id IS NULL
                """,
                (year, show),
            )
            show_row = cursor.fetchone()
            if not show_row:
                return {"error": "Show not found"}, 404
            if show_row["status"] != "partial":
                return {
                    "error": "Discord notifications can only be sent for partial results"
                }, 400
            notification_show_id = show_row["id"]
            notification_kind = "qualifiers"
            manual_notification = True
        case "send_running_order_notification":
            cursor.execute(
                """
                SELECT id, voting_opens, voting_closes FROM show
                WHERE year_id = %s AND short_name = %s
                  AND national_final_id IS NULL
                """,
                (year, show),
            )
            show_row = cursor.fetchone()
            if not show_row:
                return {"error": "Show not found"}, 404
            if show_row["voting_opens"] is None or show_row["voting_closes"] is not None:
                return {
                    "error": "Running-order notifications can only be sent while voting is open"
                }, 400
            notification_show_id = show_row["id"]
            notification_kind = "running_order"
            manual_notification = True
        case "send_final_results_notification":
            cursor.execute(
                """
                SELECT id, status, show_type FROM show
                WHERE year_id = %s AND short_name = %s
                  AND national_final_id IS NULL
                """,
                (year, show),
            )
            show_row = cursor.fetchone()
            if not show_row:
                return {"error": "Show not found"}, 404
            if show_row["show_type"] != "f" or show_row["status"] != "full":
                return {
                    "error": "Final-results notifications require full final results"
                }, 400
            notification_show_id = show_row["id"]
            notification_kind = "final_results"
            manual_notification = True
        case "change_date":
            date_str = body.get("date")
            if not date_str:
                return render_template("error.html", error="No date provided"), 400
            try:
                date = parse_utc_datetime(date_str)
            except ValueError:
                return render_template("error.html", error="Invalid date format"), 400
            if not date:
                return render_template("error.html", error="Invalid date format"), 400

            cursor.execute(
                """
                UPDATE show
                SET date = %s
                WHERE year_id = %s AND short_name = %s
                  AND national_final_id IS NULL
            """,
                (date, year, show),
            )
        case _:
            return render_template("error.html", error=f"Unknown action '{action}'"), 400

    db.commit()

    if notification_show_id is not None:
        try:
            if notification_kind == "running_order":
                if manual_notification:
                    send_running_order_notification(notification_show_id)
                else:
                    send_running_order_notification_best_effort(notification_show_id)
            elif notification_kind == "final_results":
                if manual_notification:
                    send_final_results_notification(notification_show_id)
                else:
                    send_final_results_notification_best_effort(notification_show_id)
            elif manual_notification:
                send_qualification_notification(notification_show_id)
            else:
                send_qualification_notification_best_effort(notification_show_id)
        except DiscordNotificationError as exc:
            return {"error": str(exc)}, 502

    return {"status": "success"}, 200

@bp.get("/manage/<int:year>/setpots")
def set_pots(year: int):
    db = get_db()
    cursor = db.cursor()

    cursor.execute(
        """
        SELECT country.id, name, pot, genre, subgenre, semifinal_constraints
        FROM current_song AS song
        JOIN country ON song.country_id = country.id
        JOIN year ON song.year_id = year.id
        WHERE year_id = %s AND year.host_id IS DISTINCT FROM country.id
          AND song.main_participant
        ORDER BY pot, name
    """,
        (year,),
    )
    countries = cursor.fetchall()

    return render_template("admin/set_pots.html", countries=countries, year=year)


@bp.post("/manage/<int:year>/setpots")
def set_pots_post(year: int):
    db = get_db()
    cursor = db.cursor()

    updates: dict[str, dict[str, int | list[int] | None]] = {}
    for key, value in request.form.items():
        if key.startswith("pot_"):
            field, country_id = "pot", key[len("pot_"):]
        elif key.startswith("genre_"):
            field, country_id = "genre", key[len("genre_"):]
        elif key.startswith("subgenre_"):
            field, country_id = "subgenre", key[len("subgenre_"):]
        elif key.startswith("semifinals_"):
            field, country_id = "semifinals", key[len("semifinals_"):]
        else:
            continue
        try:
            if field == "genre":
                parsed = _parse_draw_genres(value)
            elif field == "semifinals":
                parsed = _parse_semifinal_constraints(value)
            else:
                parsed = int(value)
                if parsed == 0:
                    parsed = None
        except ValueError:
            return render_template(
                "error.html",
                error=f"Invalid {field} value for country {country_id}",
            ), 400
        updates.setdefault(country_id, {})[field] = parsed

    cursor.execute(
        "UPDATE country SET pot = NULL, genre = NULL, subgenre = NULL, semifinal_constraints = NULL"
    )

    for country_id, fields in updates.items():
        cursor.execute(
            """
            UPDATE country
            SET pot = %s, genre = %s, subgenre = %s, semifinal_constraints = %s
            WHERE id = %s
        """,
            (
                fields.get("pot"),
                fields.get("genre"),
                fields.get("subgenre"),
                fields.get("semifinals"),
                country_id,
            ),
        )

    db.commit()
    return redirect(url_for("admin.set_pots", year=year))


def _special_draw_entries(cursor, year: int) -> list[dict]:
    cursor.execute(
        """
        SELECT song.id, song.title, country.name,
               draw.pot, draw.genre, draw.subgenre
        FROM current_song AS song
        JOIN country ON song.country_id = country.id
        JOIN song_draw_field AS draw ON draw.song_id = song.id
        WHERE song.year_id = %s AND song.main_participant
        ORDER BY draw.pot, country.name, song.entry_number
    """,
        (year,),
    )
    return cursor.fetchall()


@bp.get("/manage/special/<short_name>/setpots")
def set_special_pots(short_name: str):
    special = _resolve_special(short_name)
    if not special:
        return render_template("error.html", error=f"Special '{short_name}' not found"), 404

    entries = _special_draw_entries(get_db().cursor(), special["id"])
    return render_template("admin/set_special_pots.html", entries=entries, special=special)


@bp.post("/manage/special/<short_name>/setpots")
def set_special_pots_post(short_name: str):
    special = _resolve_special(short_name)
    if not special:
        return render_template("error.html", error=f"Special '{short_name}' not found"), 404

    db = get_db()
    cursor = db.cursor()
    rows = []
    for entry in _special_draw_entries(cursor, special["id"]):
        song_id = entry["id"]
        try:
            pot = int(request.form.get(f"pot_{song_id}") or 0) or None
            genre = _parse_draw_genres(request.form.get(f"genre_{song_id}"))
            subgenre = int(request.form.get(f"subgenre_{song_id}") or 0) or None
        except ValueError:
            return render_template(
                "error.html", error=f"Invalid draw fields for song {song_id}"
            ), 400
        if (pot is not None and pot < 0) or (subgenre is not None and subgenre < 0):
            return render_template(
                "error.html", error=f"Invalid draw fields for song {song_id}"
            ), 400
        if pot or genre or subgenre:
            rows.append((song_id, pot, genre, subgenre))

    cursor.execute(
        """
        DELETE FROM special_draw_entry
        USING song
        WHERE song.id = special_draw_entry.song_id AND song.year_id = %s
    """,
        (special["id"],),
    )
    cursor.executemany(
        "INSERT INTO special_draw_entry (song_id, pot, genre, subgenre) VALUES (%s, %s, %s, %s)",
        rows,
    )
    db.commit()
    return redirect(url_for("admin.set_special_pots", short_name=short_name))


def _parse_draw_genres(value) -> list[int] | None:
    if value is None or value == "":
        return None
    values = value if isinstance(value, list) else str(value).split(",")
    try:
        tags = [int(str(item).strip()) for item in values]
    except (ValueError, TypeError) as err:
        raise ValueError("Genres must be whole numbers from 1 to 32767") from err
    if any(tag < 0 or tag > 32767 for tag in tags):
        raise ValueError("Genres must be whole numbers from 1 to 32767")
    return list(dict.fromkeys(tag for tag in tags if tag)) or None


def _parse_semifinal_constraints(value) -> list[int] | None:
    if value is None or value == "":
        return None
    values = value if isinstance(value, list) else str(value).split(",")
    try:
        parsed = [int(str(item).strip()) for item in values if str(item).strip()]
    except ValueError as err:
        raise ValueError("expected comma-delimited non-zero numbers") from err
    if any(number == 0 for number in parsed):
        raise ValueError("semifinal numbers cannot be zero")
    return list(dict.fromkeys(parsed)) or None


@bp.post("/manage/<int:year>/setpots/json")
def set_pots_json(year: int):
    """Set draw fields by country code or name. Clear fields for omitted countries."""
    # The payload may arrive as raw JSON in the request body or as a
    # ``payload`` form field (used by the textarea on the page).
    raw_payload: dict | None = None
    if request.is_json:
        raw_payload = request.get_json(silent=True)
    else:
        text = request.form.get("payload", "").strip()
        if text:
            try:
                raw_payload = json.loads(text)
            except json.JSONDecodeError as e:
                return render_template("error.html", error=f"Invalid JSON: {e}"), 400

    if raw_payload is None:
        return render_template("error.html", error="No JSON payload provided"), 400
    if not isinstance(raw_payload, dict):
        return render_template(
            "error.html", error="Top-level JSON value must be an object"
        ), 400

    def _coerce(label: str, country_id: str, value):
        """Apply the same '0 / null → NULL' convention as the form path."""
        if value is None:
            return None
        try:
            n = int(value)
        except (ValueError, TypeError) as err:
            raise ValueError(f"Invalid {label} for country {country_id}: {value!r}") from err
        return None if n == 0 else n

    db = get_db()
    cursor = db.cursor()

    # Build a case-insensitive lookup so payload keys may be either a
    # country code (the ``id``) or a full country name.
    cursor.execute("SELECT id, name FROM country")
    by_code: dict[str, str] = {}
    by_name: dict[str, str] = {}
    for row in cursor.fetchall():
        by_code[row["id"].casefold()] = row["id"]
        if row["name"]:
            by_name[row["name"].casefold()] = row["id"]

    def _resolve(key: str) -> str | None:
        k = key.strip().casefold()
        return by_code.get(k) or by_name.get(k)

    # Validate everything before touching the database so a bad payload
    # doesn't half-apply.
    parsed: dict[str, tuple[int | None, list[int] | None, int | None, list[int] | None]] = {}
    for key, fields in raw_payload.items():
        # Ignore an empty-string key (e.g. a trailing blank entry).
        if not key.strip():
            continue
        country_id = _resolve(key)
        if country_id is None:
            return render_template(
                "error.html", error=f"Unknown country: {key!r}"
            ), 400
        if not isinstance(fields, dict):
            return render_template(
                "error.html",
                error=f"Expected object for country {key}",
            ), 400
        try:
            pot = _coerce("pot", key, fields.get("pot"))
            genre = _parse_draw_genres(fields.get("genre"))
            subgenre = _coerce("subgenre", key, fields.get("subgenre"))
            semifinal_values = fields.get("semifinals")
            if semifinal_values is not None and (
                not isinstance(semifinal_values, list)
                or any(type(number) is not int for number in semifinal_values)
            ):
                raise ValueError("Semifinals must be an array of non-zero whole numbers")
            semifinals = _parse_semifinal_constraints(semifinal_values)
        except ValueError as e:
            return render_template("error.html", error=str(e)), 400
        parsed[country_id] = (pot, genre, subgenre, semifinals)

    cursor.execute(
        "UPDATE country SET pot = NULL, genre = NULL, subgenre = NULL, semifinal_constraints = NULL"
    )
    for country_id, (pot, genre, subgenre, semifinals) in parsed.items():
        cursor.execute(
            """UPDATE country
               SET pot = %s, genre = %s, subgenre = %s, semifinal_constraints = %s
               WHERE id = %s""",
            (pot, genre, subgenre, semifinals, country_id),
        )

    db.commit()
    return redirect(url_for("admin.set_pots", year=year))

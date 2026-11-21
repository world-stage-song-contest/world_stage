import datetime
import re

from flask import abort, redirect, request, url_for
from psycopg.errors import UniqueViolation
from psycopg.types.json import Jsonb

from ...db import fetchone, get_db
from ...utils import render_template
from ...utils.voting import validate_pool_settings
from .common import bp


def _point_system_from_form(cursor):
    value = request.form.get("point_system_id", "")
    if value == "custom":
        try:
            points = [
                int(point)
                for point in re.split(r"[\s,]+", request.form.get("custom_points", "").strip())
                if point
            ]
        except ValueError as exc:
            raise ValueError("Enter scores as integers separated by commas or spaces.") from exc
        if not points or any(not 1 <= point <= 2147483647 for point in points):
            raise ValueError("Scores must be positive integers no greater than 2147483647.")
        if len(set(points)) != len(points) or points != sorted(points, reverse=True):
            raise ValueError("Scores must be unique and in descending order.")
        kind, metadata = "ranked", {"points": points}
    elif value == "pool":
        metadata = {}
        try:
            for key, default in (
                ("total_points", ""), ("min_items", "1"), ("min_points_per_item", "1")
            ):
                metadata[key] = int(request.form.get(key, default))
            for key in ("max_items", "max_points_per_item"):
                field = request.form.get(key, "").strip()
                metadata[key] = int(field) if field else None
        except ValueError as exc:
            raise ValueError("Point pool settings must use whole numbers.") from exc
        metadata["require_all_points"] = "require_all_points" in request.form
        error = validate_pool_settings(metadata)
        if error:
            raise ValueError(error)
        kind = "pool"
    else:
        try:
            point_system_id = int(value)
        except ValueError as exc:
            raise ValueError("Choose a voting system.") from exc
        if not 0 < point_system_id <= 9223372036854775807:
            raise ValueError("Unknown voting system.")
        cursor.execute(
            "SELECT id, kind, metadata FROM point_system WHERE id = %s", (point_system_id,)
        )
        system = cursor.fetchone()
        if system is None:
            raise ValueError("Unknown voting system.")
        return system

    cursor.execute(
        "SELECT id, kind, metadata FROM point_system WHERE kind = %s AND metadata = %s LIMIT 1",
        (kind, Jsonb(metadata)),
    )
    system = cursor.fetchone()
    if system is None:
        cursor.execute(
            """INSERT INTO point_system (kind, metadata) VALUES (%s, %s)
               RETURNING id, kind, metadata""",
            (kind, Jsonb(metadata)),
        )
        system = fetchone(cursor)
    return system


def _equivalent_point_systems(first, second):
    if first["kind"] != second["kind"]:
        return False
    first_metadata, second_metadata = first["metadata"], second["metadata"]
    if first["kind"] == "ranked":
        return sorted(first_metadata["points"]) == sorted(second_metadata["points"])
    defaults = {
        "total_points": None,
        "min_items": None,
        "max_items": None,
        "min_points_per_item": 1,
        "max_points_per_item": None,
        "require_all_points": None,
    }
    return all(
        first_metadata.get(key, default) == second_metadata.get(key, default)
        for key, default in defaults.items()
    )


def _event_from_db(cursor, year):
    cursor.execute(
        """SELECT event.id, event.show_name AS name, event.year_id, event.date,
                  COALESCE((event.metadata->>'allow_specials')::boolean, true)
                      AS allow_specials,
                  event.point_system_id, point_system.kind, point_system.metadata,
                  COALESCE(event.voting_opens <= CURRENT_TIMESTAMP AND
                      (event.voting_closes IS NULL OR event.voting_closes >= CURRENT_TIMESTAMP),
                      false) AS voting_open,
                  EXISTS (SELECT 1 FROM vote_set votes
                          WHERE votes.show_id = event.id
                            AND votes.result_mode = 'official') AS has_votes
           FROM show event
           JOIN point_system ON point_system.id = event.point_system_id
           WHERE event.year_id = %s AND event.show_type = 'ws250'""",
        (year,),
    )
    event = cursor.fetchone()
    if event is None:
        abort(404)
    return event


def _render_management(event=None, error=None):
    cursor = get_db().cursor()
    cursor.execute("SELECT id, kind, metadata FROM point_system ORDER BY id")
    point_systems = cursor.fetchall()
    cursor.execute(
        """SELECT id, year_id, show_name AS name,
                  COALESCE(voting_opens <= CURRENT_TIMESTAMP AND
                      (voting_closes IS NULL OR voting_closes >= CURRENT_TIMESTAMP),
                      false) AS voting_open
           FROM show WHERE show_type = 'ws250' ORDER BY year_id DESC"""
    )
    return render_template(
        "admin/world_stage_250.html",
        event=event,
        events=cursor.fetchall(),
        point_systems=point_systems,
        form=request.form if request.method == "POST" else None,
        error=error,
    )


def _event_fields(cursor):
    name = request.form.get("name", "").strip()
    if not name or len(name) > 128:
        raise ValueError("Enter an event name with 1 to 128 characters.")
    year = request.form.get("year", type=int)
    if year is None or not 1 <= year <= 9999:
        raise ValueError("Enter a year between 1 and 9999.")
    date_text = request.form.get("date", "").strip()
    try:
        date = datetime.datetime.combine(
            datetime.date.fromisoformat(date_text), datetime.time(), datetime.UTC
        ) if date_text else None
    except ValueError as exc:
        raise ValueError("Enter a valid event date.") from exc
    cursor.execute(
        "INSERT INTO year (id, status) VALUES (%s, 'open') ON CONFLICT (id) DO NOTHING",
        (year,),
    )
    return {"name": name, "allow_specials": "allow_specials" in request.form}, year, date


@bp.route("/ws250", methods=["GET", "POST"])
def world_stage_250_index():
    if request.method == "GET":
        return _render_management()
    db = get_db()
    cursor = db.cursor()
    try:
        metadata, year, date = _event_fields(cursor)
        system = _point_system_from_form(cursor)
        cursor.execute(
            """INSERT INTO show (
                   show_type, year_id, metadata, date, point_system_id, status, hidden
               ) VALUES ('ws250', %s, %s, %s, %s, 'none', true)""",
            (year, Jsonb(metadata), date, system["id"]),
        )
        db.commit()
    except UniqueViolation:
        db.rollback()
        return _render_management(error="This year already has a World Stage 250 show."), 400
    except ValueError as exc:
        db.rollback()
        return _render_management(error=str(exc)), 400
    return redirect(url_for("admin.world_stage_250_edit", year=year))


@bp.route("/ws250/<int:year>", methods=["GET", "POST"])
def world_stage_250_edit(year):
    db = get_db()
    cursor = db.cursor()
    if request.method == "GET":
        return _render_management(_event_from_db(cursor, year))
    cursor.execute(
        "SELECT id FROM show WHERE year_id = %s AND show_type = 'ws250' FOR UPDATE", (year,)
    )
    event = _event_from_db(cursor, year)
    event_id = event["id"]
    target_year = year
    try:
        action = request.form.get("action", "save")
        if action in ("open", "close"):
            cursor.execute(
                """UPDATE show
                   SET voting_opens = CASE WHEN %s THEN CURRENT_TIMESTAMP ELSE voting_opens END,
                       voting_closes = CASE WHEN %s THEN NULL ELSE CURRENT_TIMESTAMP END,
                       status = %s
                   WHERE id = %s""",
                (action == "open", action == "open", "none" if action == "open" else "full",
                 event_id),
            )
        elif action == "save":
            metadata, target_year, date = _event_fields(cursor)
            system = _point_system_from_form(cursor)
            if event["has_votes"] and not _equivalent_point_systems(event, system):
                raise ValueError("The voting system cannot change after votes have been submitted.")
            cursor.execute(
                """UPDATE show SET metadata = metadata || %s, year_id = %s, date = %s,
                                  point_system_id = %s WHERE id = %s""",
                (Jsonb(metadata), target_year, date, system["id"], event_id),
            )
        else:
            raise ValueError("Unknown action.")
        db.commit()
    except UniqueViolation:
        db.rollback()
        return _render_management(
            _event_from_db(cursor, year),
            error="This year already has a World Stage 250 show.",
        ), 400
    except ValueError as exc:
        db.rollback()
        return _render_management(_event_from_db(cursor, year), error=str(exc)), 400
    return redirect(url_for("admin.world_stage_250_edit", year=target_year))

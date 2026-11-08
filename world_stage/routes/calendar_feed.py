from datetime import UTC, datetime

from flask import Blueprint, Response, request, url_for

from ..db import get_db
from ..utils import render_template
from ..utils.calendar_feed import (
    CATEGORIES,
    CATEGORY_LABELS,
    CalendarEvent,
    build_calendar,
    selected_categories,
    show_category,
)

bp = Blueprint("calendar", __name__)


def _request_categories() -> tuple[str, ...]:
    filtering = "filters" in request.args or "category" in request.args
    return selected_categories(request.args.getlist("category") if filtering else None)


def _event_summary(row: dict) -> str:
    if row["national_final_name"]:
        return f"{row['national_final_name']} {row['show_name']}"
    if row["show_type"] == "ws250" or row["year_id"] is None:
        return row["show_name"]
    return f"{row['special_name'] or row['year_id']} {row['show_name']}"


def _event_url(row: dict) -> str:
    if row["show_type"] == "ws250":
        return url_for("world_stage_250.index", _external=True)
    if row["year_id"] is None:
        return url_for("main.home", _external=True)
    special = row["special_short_name"]
    if row["national_final_short_name"]:
        if special:
            return url_for(
                "year.special_nf_details",
                short_name=special,
                nf_short_name=row["national_final_short_name"],
                _external=True,
            )
        return url_for(
            "year.nf_details",
            year=row["year_id"],
            nf_short_name=row["national_final_short_name"],
            _external=True,
        )
    if special:
        return url_for("year.special", short_name=special, _external=True)
    return url_for("year.year", year=row["year_id"], _external=True)


def _events(categories: tuple[str, ...]) -> list[CalendarEvent]:
    cursor = get_db().cursor()
    cursor.execute(
        """
        SELECT show.id, show.year_id, show.show_type, show.show_name, show.date,
               show.national_final_id, year.special_name, year.special_short_name,
               national_final.name AS national_final_name,
               national_final.short_name AS national_final_short_name
        FROM show
        LEFT JOIN year ON year.id = show.year_id
        LEFT JOIN national_final ON national_final.id = show.national_final_id
        WHERE show.date IS NOT NULL
          AND NOT show.hidden
          AND (national_final.id IS NULL OR national_final.status NOT IN ('draft', 'cancelled'))
        ORDER BY show.date, show.id
        """
    )
    return [
        CalendarEvent(
            uid=f"show-{row['id']}@{request.host}",
            summary=_event_summary(row),
            start=row["date"],
            url=_event_url(row),
        )
        for row in cursor.fetchall()
        if show_category(row["year_id"], row["show_type"], row["national_final_id"])
        in categories
    ]


@bp.get("/calendar")
def index():
    categories = _request_categories()
    feed_url = url_for("calendar.feed", filters=1, category=list(categories), _external=True)
    return render_template(
        "calendar.html",
        categories=CATEGORIES,
        category_labels=CATEGORY_LABELS,
        selected_categories=categories,
        feed_url=feed_url,
        subscribe_url="webcal://" + feed_url.split("://", 1)[1],
    )


@bp.get("/calendar.ics")
def feed():
    body = build_calendar("World Stage", _events(_request_categories()), datetime.now(UTC))
    response = Response(body, content_type="text/calendar; charset=utf-8")
    response.headers["Content-Disposition"] = 'inline; filename="world-stage.ics"'
    return response

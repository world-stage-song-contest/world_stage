import re
from datetime import UTC, datetime

from hypothesis import given, settings
from hypothesis import strategies as st
from psycopg.types.json import Jsonb

from world_stage.utils.calendar_feed import (
    CATEGORIES,
    DEFAULT_CATEGORIES,
    CalendarEvent,
    build_calendar,
)

UNESCAPES = {"\\\\": "\\", "\\;": ";", "\\,": ",", "\\n": "\n", "\\N": "\n"}


def _unfolded_lines(body: str) -> list[str]:
    return body.replace("\r\n ", "").split("\r\n")


@given(
    summaries=st.lists(
        st.text(
            alphabet=st.characters(blacklist_categories=("Cs",), blacklist_characters="\r")
        ),
        max_size=5,
    )
)
def test_calendar_lines_are_folded_and_summaries_round_trip(summaries):
    events = [
        CalendarEvent(f"event-{index}", summary, datetime(2026, 1, 1, tzinfo=UTC), "https://x")
        for index, summary in enumerate(summaries)
    ]
    body = build_calendar("World Stage", events, datetime.now(UTC))

    assert all(len(line.encode()) <= 75 for line in body.split("\r\n"))
    parsed = [
        re.sub(r"\\[\\;,nN]", lambda match: UNESCAPES[match.group()], line[len("SUMMARY:") :])
        for line in _unfolded_lines(body)
        if line.startswith("SUMMARY:")
    ]
    assert parsed == summaries


def test_feed_contains_visible_shows_of_the_selected_categories(client, db):
    db.execute(
        """INSERT INTO year (id, status, special_name, special_short_name)
           VALUES (-90, 'open', 'Calendar Special', 'calsp') ON CONFLICT DO NOTHING"""
    )
    db.execute("INSERT INTO year (id, status) VALUES (2090, 'open') ON CONFLICT DO NOTHING")
    national_final_id = db.execute(
        """INSERT INTO national_final (year_id, owner_id, short_name, name, status)
           VALUES (2025, 2, 'calendar-nf', 'Calendar Final', 'voting') RETURNING id"""
    ).fetchone()["id"]
    point_system_id = db.execute(
        "INSERT INTO point_system (kind, metadata) VALUES ('ranked', %s) RETURNING id",
        (Jsonb({"points": [12, 10, 8]}),),
    ).fetchone()["id"]
    db.commit()

    def insert_show(category: str, number: int, hidden: bool) -> int:
        if category == "other":
            return db.execute(
                """INSERT INTO show (year_id, show_type, point_system_id, date, hidden)
                   VALUES (2090, 'ws250', %s, CURRENT_TIMESTAMP, %s) RETURNING id""",
                (point_system_id, hidden),
            ).fetchone()["id"]
        year_id = -90 if category == "special" else 2025
        nf_id = national_final_id if category == "national-final" else None
        return db.execute(
            """INSERT INTO show (year_id, show_type, show_number, national_final_id, date, hidden)
               VALUES (%s, 'sf', %s, %s, CURRENT_TIMESTAMP, %s) RETURNING id""",
            (year_id, 900 + number, nf_id, hidden),
        ).fetchone()["id"]

    @settings(max_examples=25, deadline=None)
    @given(
        shows=st.fixed_dictionaries(
            {
                "main": st.lists(st.booleans(), max_size=3),
                "special": st.lists(st.booleans(), max_size=3),
                "national-final": st.lists(st.booleans(), max_size=3),
                "other": st.lists(st.booleans(), max_size=1),
            }
        ),
        chosen=st.none() | st.sets(st.sampled_from(CATEGORIES)),
    )
    def property_test(shows, chosen):
        inserted = {
            insert_show(category, number, hidden): (category, hidden)
            for category, hidden_flags in shows.items()
            for number, hidden in enumerate(hidden_flags)
        }
        db.commit()
        try:
            if chosen is None:
                response = client.get("/calendar.ics")
            else:
                response = client.get(
                    "/calendar.ics", query_string={"filters": 1, "category": sorted(chosen)}
                )
            listed = {
                int(match)
                for line in _unfolded_lines(response.get_data(as_text=True))
                for match in re.findall(r"^UID:show-(\d+)@", line)
            }
            categories = DEFAULT_CATEGORIES if chosen is None else chosen
            assert listed & inserted.keys() == {
                show_id
                for show_id, (category, hidden) in inserted.items()
                if category in categories and not hidden
            }
        finally:
            db.execute("DELETE FROM show WHERE id = ANY(%s)", (list(inserted),))
            db.commit()

    try:
        property_test()
    finally:
        db.execute("DELETE FROM national_final WHERE id = %s", (national_final_id,))
        db.execute("DELETE FROM point_system WHERE id = %s", (point_system_id,))
        db.execute("DELETE FROM year WHERE id IN (-90, 2090)")
        db.commit()

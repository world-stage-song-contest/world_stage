import json
import string
from datetime import UTC, datetime, timedelta
from email.utils import parsedate_to_datetime

from hypothesis import assume, given, settings
from hypothesis import strategies as st

from world_stage.routes.admin import changes as changes_module
from world_stage.utils.song_revisions import create_song_revision, withdraw_song


def _add_song(
    db,
    *,
    title="Original title",
    artist="Original artist",
    country="ES",
    submitter=2,
):
    db.rollback()
    with db.cursor() as cursor:
        cursor.execute("SELECT set_config('app.current_user_id', '2', false)")
        song_id = cursor.execute(
            """WITH inserted AS (
                   INSERT INTO song (country_id, year_id, entry_number)
                   SELECT %s, 2025, COALESCE(MAX(entry_number), 0) + 1
                   FROM song WHERE country_id = %s AND year_id = 2025
                   RETURNING id
               )
               INSERT INTO song_data (
                   song_id, submitter_id, title, artist_credit_set_id
               )
               SELECT id, %s, %s, test_artist_credit(%s) FROM inserted
               RETURNING song_id""",
            (country, country, submitter, title, artist),
        ).fetchone()["song_id"]
    db.commit()
    return song_id


def _changes(db, song_id):
    return db.execute(
        """SELECT event_type, changed_by, changed_fields
           FROM song_change WHERE song_id = %s ORDER BY id""",
        (song_id,),
    ).fetchall()


def test_revision_events_classify_the_semantic_kind_of_change(db):
    value = st.text(alphabet=string.ascii_letters + " -_", min_size=1, max_size=30)

    @settings(max_examples=12, deadline=None)
    @given(
        operation=st.sampled_from(["metadata", "replacement", "ownership", "delete"]),
        generated=value,
    )
    def property_test(operation, generated):
        assume(operation != "replacement" or generated != "Original title")
        song_id = _add_song(db)
        with db.cursor() as cursor:
            if operation == "metadata":
                create_song_revision(cursor, song_id, {"notes": generated}, changed_by=2)
            elif operation == "replacement":
                create_song_revision(cursor, song_id, {"title": generated}, changed_by=2)
            elif operation == "ownership":
                create_song_revision(cursor, song_id, {"submitter_id": 3}, changed_by=2)
            else:
                withdraw_song(cursor, song_id, changed_by=2)
        db.commit()

        changes = _changes(db, song_id)
        assert [change["event_type"] for change in changes] == [
            "create",
            {
                "metadata": "song_modification",
                "replacement": "song_replacement",
                "ownership": "ownership_change",
                "delete": "delete",
            }[operation],
        ]
        assert all(change["changed_by"] == 2 for change in changes)
        if operation in {"metadata", "replacement"}:
            field = "notes" if operation == "metadata" else "title"
            assert changes[-1]["changed_fields"][field]["new"] == generated

    property_test()


def test_revisions_preserve_entry_identity_at_the_time_they_were_created(db):
    title = st.text(alphabet=string.ascii_letters + " -_", min_size=1, max_size=30)

    @settings(max_examples=12, deadline=None)
    @given(
        destination=st.sampled_from(["US", "FR"]),
        original_title=title,
        replacement_title=title,
    )
    def property_test(destination, original_title, replacement_title):
        assume(original_title != replacement_title)
        song_id = _add_song(db, title=original_title)
        with db.cursor() as cursor:
            cursor.execute(
                """UPDATE song
                   SET country_id = %s,
                       entry_number = (
                           SELECT COALESCE(MAX(entry_number), 0) + 1
                           FROM song
                           WHERE country_id = %s AND year_id = 2025
                       )
                   WHERE id = %s""",
                (destination, destination, song_id),
            )
            create_song_revision(
                cursor,
                song_id,
                {"title": replacement_title},
                changed_by=2,
            )
        db.commit()

        revisions = db.execute(
            """SELECT country_id, title FROM song_data
               WHERE song_id = %s ORDER BY created_at, id""",
            (song_id,),
        ).fetchall()
        assert revisions == [
            {"country_id": "ES", "title": original_title},
            {"country_id": destination, "title": replacement_title},
        ]
        assert db.execute(
            "SELECT country_id, title FROM current_song WHERE id = %s", (song_id,)
        ).fetchone() == {
            "country_id": destination,
            "title": replacement_title,
        }

    property_test()


def test_restoring_required_identity_after_withdrawal_starts_a_new_lifecycle(db):
    @settings(max_examples=12, deadline=None)
    @given(
        title=st.text(alphabet=string.ascii_letters + " -_", min_size=1, max_size=30),
        use_helper=st.booleans(),
    )
    def property_test(title, use_helper):
        song_id = _add_song(db)
        with db.cursor() as cursor:
            if use_helper:
                withdraw_song(cursor, song_id, changed_by=2)
            else:
                cursor.execute(
                    """INSERT INTO song_data (
                           song_id, title, artist_credit_set_id, changed_by
                       ) VALUES (%s, NULL, NULL, 2)""",
                    (song_id,),
                )
            cursor.execute(
                """INSERT INTO song_data (
                       song_id, title, artist_credit_set_id, changed_by
                   ) VALUES (%s, %s, test_artist_credit('Returned artist'), 2)""",
                (song_id, title),
            )
        db.commit()

        assert [change["event_type"] for change in _changes(db, song_id)] == [
            "create",
            "delete",
            "create",
        ]
        assert (
            db.execute("SELECT title FROM current_song WHERE id = %s", (song_id,)).fetchone()[
                "title"
            ]
            == title
        )

    property_test()


def test_audit_pages_preserve_events_and_timestamp_groups(
    client, db, login, monkeypatch, isolated_example
):
    login(1)
    song_id = _add_song(db)
    origin = datetime(2026, 1, 1, tzinfo=UTC)
    initial = db.execute(
        """UPDATE song_data SET created_at = %s WHERE song_id = %s
           RETURNING id, artist_credit_set_id""",
        (origin - timedelta(seconds=2), song_id),
    ).fetchone()
    db.execute(
        """INSERT INTO song_status (song_id, song_data_id, created_at)
           VALUES (%s, %s, %s)""",
        (song_id, initial["id"], origin - timedelta(seconds=1)),
    )
    monkeypatch.setattr(changes_module, "get_db", lambda: db)
    def load_page(parameters):
        response = client.get(
            "/admin/changes", query_string=parameters, headers={"Accept": "application/json"}
        )
        assert response.status_code == 200
        return response.get_json()

    event = st.tuples(
        st.integers(0, 5),
        st.sampled_from(["data", "status"]),
        st.booleans(),
        st.booleans(),
        st.booleans(),
    )

    @settings(max_examples=30, deadline=None)
    @given(
        events=st.one_of(st.lists(event, max_size=20), st.lists(event, min_size=30, max_size=80)),
        lower=st.integers(0, 6),
        upper=st.integers(0, 6),
    )
    def property_test(events, lower, upper):
        with isolated_example():
            expected = []
            data_id = initial["id"]
            previous_status = ("pending", False)
            for index, (second, kind, accepted, placeholder, has_author) in enumerate(
                sorted(events, key=lambda event: event[0])
            ):
                timestamp = origin + timedelta(seconds=second)
                if kind == "data":
                    data = db.execute(
                        """INSERT INTO song_data (
                               song_id, title, artist_credit_set_id, created_at, changed_by
                           ) VALUES (%s, %s, %s, %s, 2) RETURNING id, created_at""",
                        (song_id, f"Title {index}", initial["artist_credit_set_id"], timestamp),
                    ).fetchone()
                    data_id = data["id"]
                    expected.append((data["created_at"], data_id, "d"))
                else:
                    status = ("accepted" if accepted else "pending", placeholder)
                    status_id = db.execute(
                        """INSERT INTO song_status (
                               song_id, song_data_id, approval_status,
                               is_placeholder, changed_by, created_at
                           ) VALUES (%s, %s, %s, %s, %s, %s) RETURNING id""",
                        (song_id, data_id, *status, 2 if has_author else None, timestamp),
                    ).fetchone()["id"]
                    if has_author and status != previous_status:
                        expected.append((timestamp, status_id, "s"))
                    previous_status = status

            start = origin + timedelta(seconds=lower)
            end = origin + timedelta(seconds=upper)
            expected = sorted(
                (event for event in expected if start <= event[0] <= end), reverse=True
            )
            parameters = {"from_time": start.isoformat(), "to_time": end.isoformat()}
            remaining = expected
            while True:
                page = load_page(parameters)
                rows = page["changes"]
                boundary = remaining[min(24, len(remaining) - 1)][0] if remaining else None
                expected_page = [event for event in remaining if event[0] >= boundary]
                assert [
                    (parsedate_to_datetime(row["changed_at"]), row["id"], row["source"])
                    for row in rows
                ] == [
                    (changed_at.replace(microsecond=0), event_id, source)
                    for changed_at, event_id, source in expected_page
                ]
                filtered = load_page({
                    **parameters,
                    "filters": json.dumps([{"field": "year_id", "to": 2025}]),
                })
                assert filtered["changes"] == rows
                assert filtered["next_before"] == page["next_before"]
                remaining = remaining[len(expected_page):]
                if not remaining:
                    assert page["next_before"] is None
                    break
                assert datetime.fromisoformat(page["next_before"]) == boundary
                parameters["before"] = page["next_before"]

    property_test()

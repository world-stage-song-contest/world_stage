from datetime import timedelta

from hypothesis import given, settings
from hypothesis import strategies as st


def test_saved_revisions_remain_current_when_transaction_times_overlap(client, db, alice_headers):
    @settings(max_examples=24, deadline=None)
    @given(
        offsets=st.lists(st.integers(-1_000_000, 1_000_000), min_size=1, max_size=4),
        method=st.sampled_from(["patch", "put"]),
    )
    def property_test(offsets, method):
        payload = {
            "year": 2025,
            "country": "US",
            "title": "Original title",
            "artist": "Revision Artist",
            "sources": "https://example.test/source",
            "languages": [20],
        }
        response = client.post("/api/song", json=payload, headers=alice_headers)
        assert response.status_code == 201
        song_id = response.get_json()["result"]["id"]
        try:
            previous = db.execute(
                "SELECT id, created_at FROM song_data WHERE song_id = %s",
                (song_id,),
            ).fetchone()
            for index, offset in enumerate(offsets):
                title, notes = f"Saved title {index}", f"Saved notes {index}"
                previous = db.execute(
                    """INSERT INTO song_data (
                           song_id, title, notes, artist_credit_set_id,
                           submitter_id, language_set_id, sources, created_at
                       )
                       SELECT song_id, %s, %s, artist_credit_set_id,
                              submitter_id, language_set_id, sources, %s
                       FROM song_data WHERE id = %s
                       RETURNING id, created_at""",
                    (
                        title,
                        notes,
                        previous["created_at"] + timedelta(microseconds=offset),
                        previous["id"],
                    ),
                ).fetchone()
            db.commit()

            current = client.get(f"/api/song/{song_id}").get_json()["result"]
            assert (current["title"], current["notes"]) == (title, notes)

            update = {"title": "Edited title"}
            if method == "put":
                update = {**payload, **update, "notes": notes}
            response = client.open(
                f"/api/song/{song_id}",
                method=method.upper(),
                json=update,
                headers=alice_headers,
            )
            assert response.status_code == 200
            current = client.get(f"/api/song/{song_id}").get_json()["result"]
            assert (current["title"], current["notes"]) == ("Edited title", notes)
        finally:
            db.rollback()
            db.execute("DELETE FROM song_status WHERE song_id = %s", (song_id,))
            db.execute("DELETE FROM song_data WHERE song_id = %s", (song_id,))
            db.execute("DELETE FROM song WHERE id = %s", (song_id,))
            db.commit()

    property_test()

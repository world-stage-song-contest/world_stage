from hypothesis import given, settings
from hypothesis import strategies as st

from world_stage.utils.song_revisions import set_song_status


def test_year_counts_include_only_main_entries_and_placeholders(client, db):
    songs = []
    for country in ("US", "ES", "FR"):
        song_id = db.execute(
            "INSERT INTO song (year_id, country_id) VALUES (2025, %s) RETURNING id",
            (country,),
        ).fetchone()["id"]
        db.execute(
            """INSERT INTO song_data (song_id, title, artist_credit_set_id)
               VALUES (%s, 'Song', test_artist_credit('Artist'))""",
            (song_id,),
        )
        songs.append(song_id)
    db.commit()

    @settings(max_examples=20, deadline=None)
    @given(
        states=st.lists(st.tuples(st.booleans(), st.booleans()), min_size=3, max_size=3),
        year=st.sampled_from([2024, 2025]),
    )
    def check(states, year):
        for song_id, (main, placeholder) in zip(songs, states, strict=True):
            db.execute("UPDATE song SET main_participant = %s WHERE id = %s", (main, song_id))
            set_song_status(db.cursor(), song_id, changed_by=1, is_placeholder=placeholder)
        db.commit()
        entries = states if year == 2025 else []

        response = client.get(f"/api/year/{year}")

        assert response.status_code == 200
        result = response.get_json()["result"]
        assert (result["entry_count"], result["placeholder_count"]) == (
            sum(main and not placeholder for main, placeholder in entries),
            sum(main and placeholder for main, placeholder in entries),
        )

    check()


def test_year_index_matches_the_requested_status_filter(client, db):
    @given(status=st.sampled_from([None, "open", "closed", "ongoing", "unknown"]))
    def property_test(status):
        effective_status = status if status in {"open", "closed", "ongoing"} else None
        rows = db.execute("SELECT id, status FROM year ORDER BY id").fetchall()
        expected = [
            row["id"]
            for row in rows
            if effective_status is None or row["status"] == effective_status
        ]
        query = {} if status is None else {"type": status}

        response = client.get("/api/year", query_string=query)

        assert response.status_code == 200
        assert [year["year"] for year in response.get_json()["result"]] == expected
        assert all(
            effective_status is None or year["status"] == effective_status
            for year in response.get_json()["result"]
        )

    property_test()


def test_year_keys_address_the_same_year(client, db):
    db.execute(
        """INSERT INTO year (id, status, special_name, special_short_name)
           VALUES (-2047, 'closed', 'Key Special', 'keyspecial')
           ON CONFLICT DO NOTHING"""
    )
    for year_id in (2025, -2047):
        db.execute(
            """INSERT INTO show (year_id, show_type) SELECT %(year)s, 'f'
               WHERE NOT EXISTS (
                   SELECT 1 FROM show WHERE year_id = %(year)s AND short_name = 'f'
               )""",
            {"year": year_id},
        )
    db.commit()

    @settings(max_examples=20, deadline=None)
    @given(
        year=st.sampled_from([(2025, None), (-2047, "keyspecial")]),
        upper=st.lists(st.booleans(), min_size=10, max_size=10),
    )
    def check(year, upper):
        year_id, short_name = year
        keys = [str(year_id)]
        if short_name:
            keys.append("".join(c.upper() if u else c for c, u in zip(short_name, upper)))
        for path in (
            "/api/year/{}", "/api/year/{}/songs", "/api/year/{}/metadata",
            "/api/show?year={}", "/api/show/{}-f/metadata",
            "/api/recap?type=year&specials=true&show={}",
        ):
            responses = [client.get(path.format(key)) for key in keys]
            assert all(response.status_code == 200 for response in responses)
            assert len({str(response.get_json()["result"]) for response in responses}) == 1
        result = client.get(f"/api/year/{keys[-1]}").get_json()["result"]
        assert (result["year"], result["special_short_name"]) == year

    check()

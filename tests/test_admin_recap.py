import csv
import io
import json
import uuid

from hypothesis import given, settings
from hypothesis import strategies as st

from world_stage.routes.admin.recap import get_cytube_playlist


def test_cytube_playlist_inserts_and_labels_the_host(client, db):
    session_id = str(uuid.uuid4())
    with db.cursor() as cur:
        cur.execute(
            """
            INSERT INTO session (user_id, session_id, expires_at)
            VALUES (1, %s, CURRENT_TIMESTAMP + '1 day')
            """,
            (session_id,),
        )
        cur.execute(
            """
            INSERT INTO show (year_id, show_type, show_number)
            VALUES (2025, 'sf', 1)
            RETURNING id
            """
        )
        show_id = cur.fetchone()["id"]

        song_ids = {}
        for country, artist, title in (
            ("ES", "Spanish Artist", "Spanish Song"),
            ("FR", "French Artist", "French Song"),
            ("US", "Host Artist", "Host Song"),
        ):
            cur.execute(
                """
                INSERT INTO song (country_id, year_id, entry_number)
                VALUES (%s, 2025, %s)
                RETURNING id
                """,
                (country, 2 if country == "US" else 1),
            )
            song_ids[country] = cur.fetchone()["id"]
            cur.execute(
                """INSERT INTO song_data (
                       song_id, submitter_id, artist_credit_set_id, title
                   ) VALUES (%s, 1, test_artist_credit(%s), %s)""",
                (song_ids[country], artist, title),
            )

        cur.execute(
            """
            INSERT INTO song_show (song_id, show_id, running_order)
            VALUES (%s, %s, 1), (%s, %s, 2)
            """,
            (song_ids["ES"], show_id, song_ids["FR"], show_id),
        )
        retired_id = cur.execute(
            """INSERT INTO song (country_id, year_id, main_participant)
               VALUES ('US', 2025, false) RETURNING id"""
        ).fetchone()["id"]
        cur.execute(
            """INSERT INTO song_data (song_id, title, artist_credit_set_id, video_link)
               VALUES (%s, 'Retired song', test_artist_credit('Retired artist'),
                       'https://media.world-stage.org/retired.mov')""",
            (retired_id,),
        )
    db.commit()
    client.set_cookie("session", session_id)

    @settings(max_examples=16, deadline=None)
    @given(action=st.sampled_from(["cytube", "download"]), host_in_lineup=st.booleans())
    def property_test(action, host_in_lineup):
        db.execute(
            "DELETE FROM song_show WHERE song_id = %s AND show_id = %s",
            (song_ids["US"], show_id),
        )
        if host_in_lineup:
            db.execute(
                "INSERT INTO song_show (song_id, show_id, running_order) VALUES (%s, %s, 3)",
                (song_ids["US"], show_id),
            )
        db.commit()
        response = client.post(
            "/admin/recapdata",
            data={"type": "show", "show": "2025-sf1", "action": action},
            headers={"Accept": "application/json"},
        )

        assert response.status_code == 200
        if action == "cytube":
            playlist = list(csv.reader(io.StringIO(response.get_json()["data"]), delimiter=";"))
            labels_by_url = {url.strip(): label.strip() for label, url in playlist}
            host_song_url = "https://media.world-stage.org/ws2025us.json"
            assert [url for _label, url in playlist].count(host_song_url) == 1
            assert "https://media.world-stage.org/retired.mov" not in labels_by_url
            assert labels_by_url[host_song_url].startswith("[HOST]") is not host_in_lineup
            assert "https://media.world-stage.org/ws2025es.json" in labels_by_url
            assert "https://media.world-stage.org/ws2025fr.json" in labels_by_url
        else:
            recap_data = response.get_json()
            assert recap_data
            assert all(row["year"] == 2025 for row in recap_data)
            assert all(row["submitter"] == "alice" for row in recap_data)
            assert all("short_name" not in row and "show_name" not in row for row in recap_data)

    property_test()


def test_cytube_playlist_adds_opening_act_by_prior_year_placement(app, client, db):
    session_id = str(uuid.uuid4())
    opening_act_shows = (
        ("f", 1, "US"),
        ("sc", 2, "ES"),
        ("sf4", 3, "FR"),
        ("sf3", 4, "DE"),
        ("sf2", 5, "IT"),
        ("sf1", 6, "PL"),
    )

    with db.cursor() as cur:
        cur.execute(
            """
            INSERT INTO session (user_id, session_id, expires_at)
            VALUES (1, %s, CURRENT_TIMESTAMP + '1 day')
            """,
            (session_id,),
        )
        cur.execute(
            """
            INSERT INTO country (id, name, is_participating, cc3)
            VALUES ('DE', 'Germany', true, 'DEU'),
                   ('IT', 'Italy', true, 'ITA'),
                   ('PL', 'Poland', true, 'POL')
            ON CONFLICT DO NOTHING
            """
        )
        cur.execute(
            """
            INSERT INTO year (id, status, host_id)
            VALUES (2026, 'open', 'US')
            ON CONFLICT DO NOTHING
            """
        )

        for short_name, placement, country in opening_act_shows:
            cur.execute(
                """
                INSERT INTO song (country_id, year_id)
                VALUES (%s, 2025)
                RETURNING id
                """,
                (country,),
            )
            song_id = cur.fetchone()["id"]
            cur.execute(
                """INSERT INTO song_data (song_id, artist_credit_set_id, title)
                   VALUES (%s, test_artist_credit('Previous Artist'), 'Previous Song')""",
                (song_id,),
            )
            cur.execute(
                """
                INSERT INTO country_year_results (
                    country_id, country_name, year_id, song_id,
                    place, total_countries, placement_percentage
                )
                SELECT id, name, 2025, %s, %s, 6, 100 - ((%s - 1) * 20)
                FROM country
                WHERE id = %s
                """,
                (song_id, placement, placement, country),
            )
            cur.execute(
                """
                INSERT INTO show (year_id, show_type, show_number)
                VALUES (2026, %s, %s)
                """,
                (
                    "sf" if short_name.startswith("sf") else short_name,
                    int(short_name[2:]) if short_name.startswith("sf") else None,
                ),
            )
    db.commit()
    client.set_cookie("session", session_id)

    @given(show=st.sampled_from(opening_act_shows))
    def property_test(show):
        short_name, _placement, country = show
        with app.app_context():
            playlist = get_cytube_playlist([f"2026-{short_name}"])
        rows = list(csv.reader(io.StringIO(playlist), delimiter=";"))
        assert rows[0][1] == "https://media.world-stage.org/openings/ws_opening.json"
        assert rows[1] == [
            "Opening act", f"https://media.world-stage.org/ws2025{country.lower()}.json"
        ]

    property_test()


def test_cytube_national_final_uses_each_candidates_media(client, db, login):
    login(1)
    nf_id = db.execute(
        """INSERT INTO national_final (year_id, owner_id, owner_country_id, short_name, name)
           VALUES (2025, 2, 'US', 'media', 'Media final') RETURNING id"""
    ).fetchone()["id"]
    show_id = db.execute(
        """INSERT INTO show (year_id, show_type, national_final_id)
           VALUES (2025, 'f', %s) RETURNING id""",
        (nf_id,),
    ).fetchone()["id"]
    songs = []
    for number in range(1, 4):
        song_id = db.execute(
            """INSERT INTO song (year_id, country_id, entry_number, main_participant)
               VALUES (2025, 'US', %s, false) RETURNING id""",
            (number,),
        ).fetchone()["id"]
        db.execute(
            """INSERT INTO song_data (song_id, title, artist_credit_set_id)
               VALUES (%s, 'Candidate', test_artist_credit('Artist'))""",
            (song_id,),
        )
        db.execute(
            "INSERT INTO national_final_song (national_final_id, song_id) VALUES (%s, %s)",
            (nf_id, song_id),
        )
        db.execute(
            "INSERT INTO song_show (song_id, show_id, running_order) VALUES (%s, %s, %s)",
            (song_id, show_id, number),
        )
        songs.append(song_id)
    db.commit()

    @settings(max_examples=20, deadline=None)
    @given(
        extension=st.sampled_from(["mov", "m4a", "json", "MP4"]),
        missing=st.one_of(st.none(), st.integers(0, 2)),
        selected=st.one_of(st.none(), st.integers(0, 2)),
        query=st.one_of(st.just(""), st.integers(1, 20).map(lambda n: f"?v={n}")),
    )
    def check(extension, missing, selected, query):
        expected = []
        for index, song_id in enumerate(songs):
            url = f"https://media.world-stage.org/candidate-{song_id}.{extension}{query}"
            db.execute(
                "UPDATE song_data SET video_link = %s WHERE song_id = %s",
                (None if index == missing else url, song_id),
            )
            db.execute(
                "UPDATE song SET main_participant = %s WHERE id = %s",
                (index == selected, song_id),
            )
            expected.append(
                "https://media.world-stage.org/ws2025us.json" if index == missing
                else f"https://media.world-stage.org/candidate-{song_id}.json{query}"
            )
        db.commit()

        response = client.post(
            "/admin/recapdata",
            data={"type": "show", "show": "2025-media-f", "action": "cytube"},
            headers={"Accept": "application/json"},
        )

        if missing is not None and missing != selected:
            assert response.status_code == 400
        else:
            assert response.status_code == 200
            rows = csv.reader(io.StringIO(response.get_json()["data"]), delimiter=";")
            urls = [url for _label, url in rows]
            assert all(urls.count(url) == 1 for url in expected)

    check()


def test_all_recap_data_variants_include_submitter(client, db):
    session_id = str(uuid.uuid4())
    with db.cursor() as cur:
        cur.execute(
            """
            INSERT INTO session (user_id, session_id, expires_at)
            VALUES (1, %s, CURRENT_TIMESTAMP + '1 day')
            """,
            (session_id,),
        )
        cur.execute(
            """
            INSERT INTO year (id, status, host_id)
            VALUES (2027, 'closed', 'US')
            """
        )
        nf_id = cur.execute(
            """INSERT INTO national_final (year_id, owner_id, short_name, name)
               VALUES (2027, 1, 'recap', 'Recap final') RETURNING id"""
        ).fetchone()["id"]
        cur.execute(
            """
            INSERT INTO show (year_id, show_type, date)
            VALUES (2027, 'f', '2027-05-01')
            RETURNING id
            """
        )
        show_id = cur.fetchone()["id"]
        cur.execute(
            """
            INSERT INTO song (country_id, year_id)
            VALUES ('US', 2027)
            RETURNING id
            """
        )
        song_id = cur.fetchone()["id"]
        cur.execute(
            """INSERT INTO song_data (
                   song_id, submitter_id, artist_credit_set_id, title
               ) VALUES (
                   %s, 1, test_artist_credit('Metadata Artist'), 'Metadata Song'
               )""",
            (song_id,),
        )
        cur.execute(
            "INSERT INTO song_show (song_id, show_id, running_order) VALUES (%s, %s, 1)",
            (song_id, show_id),
        )
    db.commit()
    client.set_cookie("session", session_id)

    @settings(max_examples=24, deadline=None)
    @given(
        main=st.booleans(), national_final=st.booleans(),
        source=st.sampled_from(
            [
                ("show", "2027-f"),
                ("year", "2027"),
                ("country", "US"),
                ("submitter", "alice"),
            ]
        )
    )
    def property_test(source, main, national_final):
        variant, selection = source
        db.execute("UPDATE song SET main_participant = %s WHERE id = %s", (main, song_id))
        db.execute("DELETE FROM national_final_song WHERE song_id = %s", (song_id,))
        if national_final:
            db.execute(
                "INSERT INTO national_final_song (national_final_id, song_id) VALUES (%s, %s)",
                (nf_id, song_id),
            )
        db.commit()
        response = client.post(
            "/admin/recapdata",
            data={"type": variant, "show": selection, "action": "download"},
        )

        assert response.status_code == 200
        rows = json.loads(response.text)
        if not (variant == "show" or main or (variant == "submitter" and national_final)):
            assert rows == []
            return
        row = next(row for row in rows if row["title"] == "Metadata Song")
        assert row["year"] == 2027
        assert row["submitter"] == "alice"
        assert row["snippet_start"] == 50
        assert row["snippet_end"] == 70
        assert row["snippet2_start"] == 50
        assert row["snippet2_end"] == 60
        assert "short_name" not in row
        assert "show_name" not in row

    property_test()


def test_special_year_forms_give_the_same_recap_and_playlist(app, client, db):
    def cleanup():
        db.rollback()
        db.execute("DELETE FROM song_show")
        db.execute("DELETE FROM song_data WHERE song_id IN (SELECT id FROM song WHERE year_id < 0)")
        db.execute("DELETE FROM song WHERE year_id < 0")
        db.execute("DELETE FROM show WHERE year_id < 0")
        db.execute("DELETE FROM year WHERE id < 0")
        db.commit()

    @settings(max_examples=12, deadline=None)
    @given(
        special_id=st.integers(1, 999),
        short_name=st.from_regex(r"[a-z][a-z0-9]{0,6}", fullmatch=True),
        opening=st.booleans(),
    )
    def property_test(special_id, short_name, opening):
        cleanup()
        year_id = -special_id
        db.execute(
            """INSERT INTO year (id, status, special_name, special_short_name, metadata)
               VALUES (%s, 'closed', 'Special', %s, %s)""",
            (year_id, short_name, json.dumps({"opening": opening, "countdown": opening})),
        )
        show_id = db.execute(
            "INSERT INTO show (year_id, show_type, show_number) VALUES (%s, 'sf', 1) RETURNING id",
            (year_id,),
        ).fetchone()["id"]
        song_id = db.execute(
            """INSERT INTO song (year_id, country_id, entry_code)
               VALUES (%s, 'US', 'abc') RETURNING id""",
            (year_id,),
        ).fetchone()["id"]
        db.execute(
            """INSERT INTO song_data (song_id, submitter_id, artist_credit_set_id, title)
               VALUES (%s, 1, test_artist_credit('Artist'), 'Song')""",
            (song_id,),
        )
        db.execute(
            "INSERT INTO song_show (song_id, show_id, running_order) VALUES (%s, %s, 1)",
            (song_id, show_id),
        )
        db.commit()

        results = set()
        for year in (str(year_id), short_name, short_name.upper(), f"{special_id:04d}"):
            with app.app_context():
                playlist = get_cytube_playlist([f"{year}-sf1"])
            shows = [
                row["show"]
                for t, key in (("show", f"{year}-sf1"), ("year", year))
                for row in client.get(
                    "/api/recap", query_string={"type": t, "show": key}
                ).get_json()["result"]
            ]
            results.add((playlist, tuple(shows)))
        assert len(results) == 1
        assert f"{year_id}" not in playlist + "".join(shows) and len(shows) == 2

    try:
        property_test()
    finally:
        cleanup()

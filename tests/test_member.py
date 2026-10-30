"""Properties for the member submission-data endpoint."""

from hypothesis import given, settings
from hypothesis import strategies as st


def test_reaching_either_submission_limit_forces_placeholder_mode(
    client, db, bob_headers, monkeypatch, login
):
    db.execute(
        """WITH entered AS (
               INSERT INTO song (country_id, year_id) VALUES ('US', 2024) RETURNING id
           )
           INSERT INTO song_data (song_id, submitter_id, title, artist_credit_set_id)
           SELECT id, 2, 'Previous entry', test_artist_credit('Previous artist') FROM entered"""
    )
    db.commit()
    for country in ("US", "ES"):
        response = client.post(
            "/api/song",
            json={
                "year": 2025,
                "country": country,
                "title": f"{country} limit entry",
                "artist": "Limit Artist",
                "sources": "https://example.test/source",
                "languages": [20],
            },
            headers=bob_headers,
        )
        assert response.status_code == 201

    @given(limit=st.sampled_from(["user", "year"]))
    def property_test(limit):
        monkeypatch.setattr(
            "world_stage.routes.member.MAX_YEAR_SUBMISSIONS",
            2 if limit == "year" else 100,
        )
        login(2 if limit == "user" else 3)

        response = client.get("/member/submit/2025")

        assert response.status_code == 200
        countries = response.get_json()["countries"]
        assert countries["force_placeholder"] is True
        assert countries["force_placeholder_reason"]
        placeholders = {country["cc"] for country in countries["placeholder"]}
        assert "FR" in placeholders
        if limit == "user":
            assert {"US", "ES"} <= placeholders
        else:
            assert {"US", "ES"}.isdisjoint(placeholders)

    property_test()


def test_only_admins_can_edit_an_unowned_entry_from_a_closed_year(client, db, login):
    with db.cursor() as cursor:
        cursor.execute(
            """INSERT INTO country (id, name, is_participating, cc3)
               VALUES ('HU', 'Hungary', true, 'HUN')"""
        )
        cursor.execute(
            """INSERT INTO year (id, status, host_id)
               VALUES (1970, 'closed', 'HU')"""
        )
        cursor.execute(
            """WITH inserted AS (
                   INSERT INTO song (country_id, year_id)
                   VALUES ('HU', 1970) RETURNING id
               )
               INSERT INTO song_data (song_id, title, artist_credit_set_id)
               SELECT id, 'Unowned entry', test_artist_credit('Unknown') FROM inserted"""
        )
    db.commit()

    @given(user_id=st.sampled_from([1, 2, 3]))
    def property_test(user_id):
        login(user_id)

        response = client.get("/member/submit/1970")

        assert response.status_code == 200
        editable_countries = {
            country["cc"] for country in response.get_json()["countries"]["placeholder"]
        }
        assert ("HU" in editable_countries) is (user_id == 1)

    property_test()


def test_nf_entries_remain_addressable_when_editing(client, db, login):
    db.execute(
        """INSERT INTO account (
               id, username, email, password, salt, approved, submission_approved, role
           ) VALUES (4, 'moderator', 'moderator@test', '\\x00', '\\x00', true, true, 'editor')"""
    )
    national_final_id = db.execute(
        """INSERT INTO national_final (
               year_id, owner_id, owner_country_id, short_name, name, status
           ) VALUES (2025, 2, 'ES', 'member-test', 'Member test', 'finished') RETURNING id"""
    ).fetchone()["id"]
    songs = []
    for number in range(2, 5):
        song_id = db.execute(
            """INSERT INTO song (year_id, country_id, entry_number, main_participant)
               VALUES (2025, 'ES', %s, false) RETURNING id""",
            (number,),
        ).fetchone()["id"]
        db.execute(
            """INSERT INTO song_data (
                   song_id, submitter_id, title, artist_credit_set_id, sources
               ) VALUES (
                   %s, 3, 'Candidate', test_artist_credit('Artist'), 'https://example.test/source'
               )""",
            (song_id,),
        )
        db.execute(
            "INSERT INTO national_final_song (national_final_id, song_id) VALUES (%s, %s)",
            (national_final_id, song_id),
        )
        songs.append(song_id)
    db.commit()

    @settings(max_examples=24, deadline=None)
    @given(
        selected=st.integers(0, 2), candidate=st.integers(0, 2),
        actor=st.sampled_from([1, 2, 3, 4]), country_bound=st.booleans(),
        submissions_open=st.booleans(), country=st.sampled_from(["ES", "ESP"]),
    )
    def check(selected, candidate, actor, country_bound, submissions_open, country):
        db.execute(
            "UPDATE song SET main_participant = (id = %s) WHERE id = ANY(%s)",
            (songs[selected], songs),
        )
        db.execute(
            "UPDATE national_final SET owner_country_id = %s WHERE id = %s",
            ("ES" if country_bound else None, national_final_id),
        )
        db.execute("UPDATE year SET submissions_open = %s WHERE id = 2025", (submissions_open,))
        db.commit()
        login(actor)

        countries = client.get("/member/submit/2025").get_json()["countries"]
        assert "ES" in {row["cc"] for row in countries["own"] + countries["placeholder"]}
        main = client.get(f"/member/submit/2025/{country}", follow_redirects=True)
        assert main.get_json()["id"] == songs[selected]
        candidate_query = {"entry_number": candidate + 2}
        numbered = client.get(
            f"/member/submit/2025/{country}", query_string=candidate_query, follow_redirects=True,
        )
        assert numbered.get_json()["id"] == songs[candidate]
        details = client.get(
            f"/country/es/2025/{candidate + 2}", headers={"Accept": "application/json"},
        )
        assert details.get_json()["can_edit"] is True
        saved = client.patch(f"/api/song/{songs[candidate]}", json={"notes": "Edited candidate"})
        assert saved.status_code == 200
        candidate_countries = client.get(
            "/member/submit/2025",
            query_string={
                **candidate_query, "national_final_id": national_final_id, "country": "ES",
            },
        )
        assert candidate_countries.status_code == 200
        edit_page = client.get(
            "/member/submit",
            query_string={
                **candidate_query, "national_final_id": national_final_id,
                "country": country.lower(),
            },
            headers={"Accept": "application/json"},
        )
        assert edit_page.status_code == 200

    try:
        check()
    finally:
        db.execute("UPDATE year SET submissions_open = true WHERE id = 2025")
        db.commit()

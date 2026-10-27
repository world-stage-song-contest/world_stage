from contextlib import contextmanager
from fractions import Fraction

from hypothesis import given, settings
from hypothesis import strategies as st

from world_stage.utils.song_revisions import set_song_status

REGULAR_YEAR = 2398
SPECIAL_YEAR = -998


def _add_song(db, year, country, submitter, *, placeholder=False, national_final_id=None):
    song = db.execute(
        """INSERT INTO song (year_id, country_id, main_participant)
           VALUES (%s, %s, %s) RETURNING id""",
        (year, country, national_final_id is None),
    ).fetchone()
    song_id = song["id"]
    db.execute(
        """INSERT INTO song_data (song_id, submitter_id, title, artist_credit_set_id)
           VALUES (%s, %s, 'Original title', test_artist_credit('Eligibility Artist'))""",
        (song_id, submitter),
    )
    with db.cursor() as cursor:
        set_song_status(cursor, song_id, changed_by=submitter, is_placeholder=placeholder)
    if national_final_id is not None:
        db.execute(
            "INSERT INTO national_final_song (national_final_id, song_id) VALUES (%s, %s)",
            (national_final_id, song_id),
        )
    return song_id


@contextmanager
def _history(db, doubles, singles, voted_shows, total_shows, *, user_id=2):
    years = list(range(2300, 2300 + doubles + singles + 1))
    all_years = [*years, REGULAR_YEAR, SPECIAL_YEAR]
    try:
        for year in all_years:
            db.execute(
                """INSERT INTO year (
                       id, status, submissions_open, host_id, special_name, special_short_name
                   ) VALUES (%s, 'open', true, 'US', %s, %s)""",
                (
                    year,
                    "Eligibility special" if year < 0 else None,
                    "eligibility-special" if year < 0 else None,
                ),
            )
        for index, year in enumerate(years[:-1]):
            for country in ("US", "ES")[: 2 if index < doubles else 1]:
                _add_song(db, year, country, user_id)
        for number in range(1, total_shows + 1):
            show_id = db.execute(
                """INSERT INTO show (
                       year_id, show_type, show_number,
                       voting_ruleset_version, revote_ruleset_version
                   ) VALUES (%s, 'sf', %s, 'v5', 'v6') RETURNING id""",
                (years[-1], number),
            ).fetchone()["id"]
            if number <= voted_shows:
                db.execute(
                    "INSERT INTO vote_set (show_id, voter_id) VALUES (%s, %s)",
                    (show_id, user_id),
                )
        db.commit()
        yield
    finally:
        db.rollback()
        song_ids = [
            row["id"]
            for row in db.execute("SELECT id FROM song WHERE year_id = ANY(%s)", (all_years,))
        ]
        db.execute("DELETE FROM national_final_song WHERE song_id = ANY(%s)", (song_ids,))
        db.execute("DELETE FROM song_show WHERE song_id = ANY(%s)", (song_ids,))
        db.execute("DELETE FROM song_status WHERE song_id = ANY(%s)", (song_ids,))
        db.execute("DELETE FROM song_data WHERE song_id = ANY(%s)", (song_ids,))
        db.execute("DELETE FROM song WHERE id = ANY(%s)", (song_ids,))
        db.execute(
            "DELETE FROM vote_set WHERE show_id IN (SELECT id FROM show WHERE year_id = ANY(%s))",
            (all_years,),
        )
        db.execute("DELETE FROM show WHERE year_id = ANY(%s)", (all_years,))
        db.execute("DELETE FROM national_final WHERE year_id = ANY(%s)", (all_years,))
        db.execute("DELETE FROM year WHERE id = ANY(%s)", (all_years,))
        db.commit()


def _payload(year, *, placeholder=False):
    return {
        "year": year,
        "country": "US",
        "title": "New title",
        "artist": "Eligibility Artist",
        "sources": "https://example.test/source",
        "languages": [20],
        "is_placeholder": placeholder,
    }


def test_regular_submission_eligibility_uses_the_exact_current_percentage(
    client, db, bob_headers, login
):
    login(2)

    @settings(max_examples=24, deadline=None)
    @given(
        singles=st.integers(0, 2),
        voted_shows=st.integers(1, 3),
        margin=st.integers(-1, 1),
        placeholder=st.booleans(),
    )
    def property_test(singles, voted_shows, margin, placeholder):
        doubles = 2 * singles + 2 + voted_shows + margin
        score = Fraction(doubles) - Fraction(voted_shows, 3)
        blocked = score / (doubles + singles + 1) > Fraction(2, 3)
        with _history(db, doubles, singles, voted_shows, 3):
            _add_song(db, REGULAR_YEAR, "FR", 2, placeholder=True)
            db.commit()
            discovery = [
                client.get(f"/member/submit/{REGULAR_YEAR}").get_json()["countries"],
                client.get(
                    f"/api/year/{REGULAR_YEAR}/submission-countries", headers=bob_headers
                ).get_json()["result"],
            ]
            for countries in discovery:
                assert {country["cc"] for country in countries["own"]} == {"FR"}
                assert ("US" in {country["cc"] for country in countries["placeholder"]}) is (
                    not blocked
                )
                assert bool(countries.get("submission_error")) is blocked

            response = client.post(
                "/api/song",
                headers=bob_headers,
                json=_payload(REGULAR_YEAR, placeholder=placeholder),
            )
            assert response.status_code == (403 if blocked else 201)
            current = db.execute(
                "SELECT is_placeholder FROM current_song WHERE year_id = %s AND country_id = 'US'",
                (REGULAR_YEAR,),
            ).fetchone()
            assert current == (None if blocked else {"is_placeholder": placeholder})

    property_test()


def test_the_limit_blocks_new_regular_entries_but_keeps_edits_and_exemptions(
    client, db, bob_headers, alice_headers, login
):
    @settings(max_examples=48, deadline=None)
    @given(
        doubles=st.integers(7, 9),
        voted_shows=st.integers(1, 2),
        scope=st.sampled_from(["regular", "special", "national-final"]),
        admin=st.booleans(),
        false_value=st.sampled_from([False, 0, None, "", [], {}]),
        action=st.sampled_from(
            [
                "create",
                "create-placeholder",
                "claim",
                "claim-placeholder",
                "promote-put",
                "promote-patch",
                "edit-put",
                "edit-patch",
                "move",
            ]
        ),
    )
    def property_test(doubles, voted_shows, scope, admin, false_value, action):
        user_id = 1 if admin else 2
        headers = alice_headers if admin else bob_headers
        year = SPECIAL_YEAR if scope == "special" else REGULAR_YEAR
        with _history(db, doubles, 0, voted_shows, 3, user_id=user_id):
            national_final_id = None
            if scope == "national-final":
                national_final_id = db.execute(
                    """INSERT INTO national_final (
                           year_id, owner_id, owner_country_id, short_name, name
                       ) VALUES (%s, %s, 'US', 'eligibility', 'Eligibility final')
                       RETURNING id""",
                    (year, user_id),
                ).fetchone()["id"]
            song_id = None
            if not action.startswith("create"):
                song_id = _add_song(
                    db,
                    year,
                    "US",
                    3 if action.startswith("claim") else user_id,
                    placeholder=not action.startswith("edit") and action != "move",
                    national_final_id=national_final_id,
                )
            db.commit()
            if action == "move":
                login(user_id)
                response = client.post(
                    "/member/move",
                    json={
                        "song_id": song_id,
                        "to_year": 2300 + doubles,
                        "to_country": "US",
                    },
                    headers={"Accept": "application/json"},
                )
                assert response.status_code == (200 if scope == "regular" else 400)
                current = db.execute(
                    "SELECT year_id FROM current_song WHERE id = %s", (song_id,)
                ).fetchone()
                assert current == {"year_id": 2300 + doubles if scope == "regular" else year}
                return
            payload = _payload(year, placeholder=action.endswith("placeholder"))
            if not payload["is_placeholder"]:
                payload["is_placeholder"] = false_value
            if national_final_id is not None:
                payload["national_final_id"] = national_final_id
            method = (
                "POST"
                if action.startswith("create")
                else "PATCH"
                if action.endswith("patch")
                else "PUT"
            )
            response = client.open(
                "/api/song" if song_id is None else f"/api/song/{song_id}",
                method=method,
                headers=headers,
                json=payload,
            )
            blocked = scope == "regular" and not admin and not action.startswith("edit")
            assert response.status_code == (403 if blocked else 201 if method == "POST" else 200)
            if blocked and song_id is not None:
                current = db.execute(
                    "SELECT title, submitter_id, is_placeholder FROM current_song WHERE id = %s",
                    (song_id,),
                ).fetchone()
                assert current == {
                    "title": "Original title",
                    "submitter_id": 3 if action.startswith("claim") else user_id,
                    "is_placeholder": True,
                }

    property_test()

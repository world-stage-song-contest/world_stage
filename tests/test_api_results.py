"""Properties for published show-result endpoints."""

from hypothesis import given, settings
from hypothesis import strategies as st


def _seed_results_show(db, year=2024):
    with db.cursor() as cursor:
        if year < 0:
            cursor.execute(
                """INSERT INTO year (id, status, special_name, special_short_name)
                   VALUES (%s, 'closed', 'Results Special', 'results-special')
                   ON CONFLICT (id) DO UPDATE SET status = 'closed'""",
                (year,),
            )
        cursor.execute("UPDATE year SET status = 'closed' WHERE id = %s", (year,))
        cursor.execute(
            """INSERT INTO show_status (name)
               VALUES ('none'), ('full'), ('partial'), ('draw') ON CONFLICT DO NOTHING"""
        )
        cursor.execute(
            """INSERT INTO point_system (id, metadata)
               VALUES (20, '{"points": [12, 10]}') ON CONFLICT DO NOTHING"""
        )
        target_show_id = cursor.execute(
            """INSERT INTO show (year_id, point_system_id, show_type, status)
               VALUES (%s, 20, 'f', 'full')
               ON CONFLICT (year_id, short_name) WHERE national_final_id IS NULL
               DO UPDATE SET point_system_id = EXCLUDED.point_system_id
               RETURNING id""",
            (year,),
        ).fetchone()["id"]
        show_id = cursor.execute(
            """INSERT INTO show (
                   year_id, point_system_id, show_type, show_number,
                   voting_opens, voting_closes, status
               ) VALUES (
                   %s, 20, 'sf', 81,
                   CURRENT_TIMESTAMP - INTERVAL '2 hours',
                   CURRENT_TIMESTAMP - INTERVAL '1 hour', 'full'
               )
               ON CONFLICT (year_id, short_name) WHERE national_final_id IS NULL
               DO UPDATE SET point_system_id = EXCLUDED.point_system_id,
                             voting_opens = EXCLUDED.voting_opens,
                             voting_closes = EXCLUDED.voting_closes,
                             status = EXCLUDED.status
               RETURNING id""",
            (year,),
        ).fetchone()["id"]
        cursor.execute(
            """INSERT INTO show_progression (
                   source_show_id, target_show_id, qualifier_count, priority
               ) VALUES (%s, %s, 1, 1)
               ON CONFLICT (source_show_id, target_show_id)
               DO UPDATE SET qualifier_count = 1""",
            (show_id, target_show_id),
        )
        song_ids = {}
        for country_id, title in (("US", "Winner"), ("ES", "Runner-up")):
            song_id = cursor.execute(
                """INSERT INTO song (country_id, year_id)
                   VALUES (%s, %s) RETURNING id""",
                (country_id, year),
            ).fetchone()["id"]
            song_ids[country_id] = song_id
            cursor.execute(
                """INSERT INTO song_data (song_id, title, artist_credit_set_id)
                   VALUES (%s, %s, test_artist_credit('Artist'))""",
                (song_id, title),
            )
        cursor.executemany(
            "INSERT INTO song_show (song_id, show_id, running_order) VALUES (%s, %s, %s)",
            [
                (song_id, show_id, position)
                for position, song_id in enumerate(song_ids.values(), start=1)
            ],
        )
        vote_set_id = cursor.execute(
            """INSERT INTO vote_set (voter_id, show_id, nickname)
               VALUES (2, %s, 'Bob') RETURNING id""",
            (show_id,),
        ).fetchone()["id"]
        cursor.executemany(
            "INSERT INTO vote (vote_set_id, song_id, score) VALUES (%s, %s, %s)",
            [
                (vote_set_id, song_ids["US"], 12),
                (vote_set_id, song_ids["ES"], 10),
            ],
        )
    db.commit()
    return show_id, target_show_id, song_ids


def test_publication_state_controls_the_visible_result_contract(client, db):
    show_id, _target_show_id, song_ids = _seed_results_show(db)

    @given(
        show_status=st.sampled_from(["draw", "partial", "full"]),
        year_status=st.sampled_from(["open", "closed"]),
    )
    def property_test(show_status, year_status):
        db.execute("UPDATE year SET status = %s WHERE id = 2024", (year_status,))
        db.execute("UPDATE show SET status = %s WHERE id = %s", (show_status, show_id))
        db.commit()

        response = client.get("/api/results/2024-sf81")

        if year_status == "open":
            assert response.status_code == 403
            return
        assert response.status_code == 200
        data = response.get_json()["result"]
        assert data["access"] == show_status
        visible_ids = {entry["song_id"] for entry in data["entries"]}
        qualifier_ids = {entry["song_id"] for entry in data.get("qualifiers", [])}
        assert visible_ids.isdisjoint(qualifier_ids)
        if show_status == "draw":
            assert visible_ids == set(song_ids.values())
            assert all("total_points" not in entry for entry in data["entries"])
        elif show_status == "partial":
            assert visible_ids | qualifier_ids == set(song_ids.values())
            assert len(qualifier_ids) == 1
        else:
            assert visible_ids == set(song_ids.values())
            detailed = client.get("/api/results/2024-sf81/detailed")
            assert detailed.status_code == 200
            assert {
                vote["score"]
                for voter in detailed.get_json()["result"]["voters"]
                for vote in voter["votes"]
            } == {10, 12}

    property_test()


def test_early_results_permission_is_independent_of_other_permissions(client, db, login):
    shows = {
        False: _seed_results_show(db),
        True: _seed_results_show(db, -81),
    }
    db.execute("INSERT INTO account_role (name) VALUES ('results-viewer')")
    db.execute("UPDATE account SET role = 'results-viewer' WHERE id = 3")
    session_id = login(3)

    @settings(max_examples=80, deadline=None)
    @given(
        early=st.booleans(),
        restricted=st.booleans(),
        edit=st.booleans(),
        special=st.booleans(),
        status=st.sampled_from(["none", "draw", "partial", "full"]),
        voting_open=st.booleans(),
        year_open=st.booleans(),
        auth=st.sampled_from(["anonymous", "session", "token"]),
    )
    def property_test(early, restricted, edit, special, status, voting_open, year_open, auth):
        show_id, _target_id, _song_ids = shows[special]
        year = -81 if special else 2024
        db.execute(
            """UPDATE account_role
               SET can_view_early_results = %s, can_view_restricted = %s, can_edit = %s
               WHERE name = 'results-viewer'""",
            (early, restricted, edit),
        )
        db.execute(
            """UPDATE show SET status = %s,
                   voting_closes = CURRENT_TIMESTAMP + %s * INTERVAL '1 hour'
               WHERE id = %s""",
            (status, 1 if voting_open else -1, show_id),
        )
        db.execute(
            "UPDATE year SET status = %s WHERE id = %s",
            ("open" if year_open else "closed", year),
        )
        db.commit()
        client.delete_cookie("session")
        if auth == "session":
            client.set_cookie("session", session_id)
        headers = {"Authorization": "Bearer token-carol"} if auth == "token" else {}
        can_preview = early and auth != "anonymous"
        key = "results-special" if special else "2024"
        api_path = f"/api/results/{key}-sf81"
        expected_access = "full" if can_preview else status
        summary = client.get(api_path, headers=headers)
        expected_status = (
            200 if can_preview else 403 if year_open else 400 if status == "none" else 200
        )
        assert summary.status_code == expected_status
        if expected_status == 200:
            assert summary.get_json()["result"]["access"] == expected_access
        detailed = client.get(f"{api_path}/detailed", headers=headers)
        assert (detailed.status_code == 200) is (
            can_preview or (not year_open and status == "full" and not voting_open)
        )
        identity = client.get("/api/me", headers=headers).get_json()["result"]
        assert identity["permissions"]["can_view_early_results"] is can_preview

        if auth == "token":
            return
        web_path = f"/year/special/{key}/sf81" if special else "/year/2024/sf81"
        json_headers = {"Accept": "application/json"}
        summary = client.get(web_path, headers=json_headers)
        assert (summary.status_code == 200) is (can_preview or status != "none")
        if summary.status_code == 200:
            expected_access = ("partial" if status == "draw" else "full") if can_preview else status
            assert summary.get_json()["access"] == expected_access
        for page in (
            "detailed",
            "scoreboard",
            "scoreboard/votes",
            "predictions",
            "qualifiers",
            "qualifiers/votes",
            "song/us/1",
        ):
            response = client.get(f"{web_path}/{page}", headers={"Accept": "text/html"})
            assert (response.status_code == 200) is (
                can_preview or (status == "full" and not voting_open)
            ), page
        if not restricted or auth == "anonymous":
            response = client.post(f"{web_path}/qualifiers", json={"action": "save"})
            assert response.status_code == 403

    try:
        property_test()
    finally:
        db.execute("UPDATE account SET role = 'user' WHERE id = 3")
        db.execute("DELETE FROM account_role WHERE name = 'results-viewer'")
        db.commit()


def test_special_qualifiers_move_entries_from_results_to_the_qualifier_set(client, db):
    show_id, target_show_id, song_ids = _seed_results_show(db)
    db.execute("UPDATE show SET status = 'partial' WHERE id = %s", (show_id,))
    db.commit()

    @given(include_special=st.booleans())
    def property_test(include_special):
        db.execute(
            """DELETE FROM show_qualifier
               WHERE source_show_id = %s AND song_id = %s""",
            (show_id, song_ids["ES"]),
        )
        db.execute(
            "DELETE FROM song_show WHERE show_id = %s AND song_id = %s",
            (target_show_id, song_ids["ES"]),
        )
        if include_special:
            db.execute(
                "INSERT INTO song_show (song_id, show_id) VALUES (%s, %s)",
                (song_ids["ES"], target_show_id),
            )
            db.execute(
                """INSERT INTO show_qualifier (
                       source_show_id, target_show_id, song_id,
                       qualifier_order, is_special
                   ) VALUES (%s, %s, %s, 2, true)""",
                (show_id, target_show_id, song_ids["ES"]),
            )
        db.execute("SELECT refresh_show_results_for_mode(%s, 'official')", (show_id,))
        db.commit()

        data = client.get("/api/results/2024-sf81").get_json()["result"]
        qualifiers = {entry["song_id"]: entry for entry in data["qualifiers"]}
        entries = {entry["song_id"] for entry in data["entries"]}
        assert (song_ids["ES"] in qualifiers) is include_special
        assert (song_ids["ES"] in entries) is not include_special
        if include_special:
            assert qualifiers[song_ids["ES"]]["special"] is True

    property_test()


def test_saved_qualifier_order_controls_the_public_reveal_order(client, db):
    show_id, target_show_id, song_ids = _seed_results_show(db)
    ordered_ids = tuple(song_ids.values())
    db.execute("UPDATE show SET status = 'partial' WHERE id = %s", (show_id,))
    db.execute(
        """UPDATE show_progression SET qualifier_count = 2
           WHERE source_show_id = %s AND target_show_id = %s""",
        (show_id, target_show_id),
    )

    @given(order=st.permutations(ordered_ids))
    def property_test(order):
        db.execute("DELETE FROM show_qualifier WHERE source_show_id = %s", (show_id,))
        with db.cursor() as cursor:
            cursor.executemany(
                """INSERT INTO song_show (song_id, show_id)
                   VALUES (%s, %s) ON CONFLICT DO NOTHING""",
                [(song_id, target_show_id) for song_id in order],
            )
            cursor.executemany(
                """INSERT INTO show_qualifier (
                       source_show_id, target_show_id, song_id, qualifier_order
                   ) VALUES (%s, %s, %s, %s)""",
                [
                    (show_id, target_show_id, song_id, position)
                    for position, song_id in enumerate(order, 1)
                ],
            )
        db.execute("SELECT refresh_show_results_for_mode(%s, 'official')", (show_id,))
        db.commit()

        response = client.get("/api/results/2024-sf81")

        assert response.status_code == 200
        assert [
            qualifier["song_id"] for qualifier in response.get_json()["result"]["qualifiers"]
        ] == list(order)

    property_test()

import string
from collections import Counter

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st
from psycopg.types.json import Jsonb
from werkzeug.datastructures import MultiDict

from world_stage.utils.world_stage_250 import get_event_results, get_events_results


def _event(db, kind="ranked"):
    metadata = (
        {"points": [12, 10, 8]}
        if kind == "ranked"
        else {
            "total_points": 32,
            "min_items": 0,
            "max_items": 4,
            "min_points_per_item": 1,
            "max_points_per_item": 8,
            "require_all_points": False,
        }
    )
    system_id = db.execute(
        """INSERT INTO point_system (kind, metadata)
           VALUES (%s, %s) RETURNING id""",
        (kind, Jsonb(metadata)),
    ).fetchone()["id"]
    year = db.execute(
        "SELECT COALESCE(MAX(year_id), 2024) + 1 AS year FROM show WHERE show_type = 'ws250'"
    ).fetchone()["year"]
    db.execute(
        "INSERT INTO year (id, status) VALUES (%s, 'open') ON CONFLICT DO NOTHING", (year,)
    )
    event_id = db.execute(
        """INSERT INTO show (
               year_id, show_type, metadata, point_system_id, voting_opens, status, hidden
           ) VALUES (%s, 'ws250', '{"name": "World Stage 250"}', %s,
                     CURRENT_TIMESTAMP, 'none', true) RETURNING id""",
        (year, system_id),
    ).fetchone()["id"]
    db.commit()
    return event_id, system_id


def _year(db, event_id):
    return db.execute("SELECT year_id FROM show WHERE id = %s", (event_id,)).fetchone()["year_id"]


def _set_voting(db, event_id, opened):
    db.execute(
        """UPDATE show
           SET voting_closes = CASE WHEN %s THEN NULL
                                    ELSE CURRENT_TIMESTAMP - INTERVAL '1 second' END,
               status = %s
           WHERE id = %s""",
        (opened, "none" if opened else "full", event_id),
    )


@pytest.fixture()
def catalog(db):
    special = db.execute("SELECT LEAST(COALESCE(MIN(id), 0), 0) - 1 AS id FROM year").fetchone()[
        "id"
    ]
    db.execute(
        """INSERT INTO year (id, status, special_name, special_short_name)
           VALUES (%s, 'closed', 'World Stage Special', %s)""",
        (special, f"ws250-test-{abs(special)}"),
    )
    original_status = db.execute("SELECT status FROM year WHERE id = 2024").fetchone()["status"]
    db.execute("UPDATE year SET status = 'closed' WHERE id = 2024")
    songs = []
    finals = []
    for year in (2024, special, 2025):
        final_id = db.execute(
            """INSERT INTO national_final (year_id, owner_id, short_name, name)
               VALUES (%s, 1, 'ws250-test', 'Test national final') RETURNING id""",
            (year,),
        ).fetchone()["id"]
        finals.append(final_id)
        for country in ("US", "ES", "FR"):
            for entry, (main, placeholder, national_final) in enumerate(
                (
                    (True, False, False),
                    (True, False, True),
                    (False, False, True),
                    (True, True, False),
                ),
                1,
            ):
                song_id = db.execute(
                    """INSERT INTO song (year_id, country_id, entry_number, main_participant)
                       VALUES (%s, %s, %s, %s) RETURNING id""",
                    (year, country, entry, main),
                ).fetchone()["id"]
                data_id = db.execute(
                    """INSERT INTO song_data (
                           song_id, title, artist_credit_set_id, submitter_id
                       ) VALUES (%s, %s, test_artist_credit('Test Artist'), %s) RETURNING id""",
                    (song_id, f"Entry {song_id}", 3 if country == "FR" else 1),
                ).fetchone()["id"]
                db.execute(
                    """INSERT INTO song_status (song_id, song_data_id, is_placeholder)
                       VALUES (%s, %s, %s)""",
                    (song_id, data_id, placeholder),
                )
                if national_final:
                    db.execute(
                        """INSERT INTO national_final_song (national_final_id, song_id)
                           VALUES (%s, %s)""",
                        (final_id, song_id),
                    )
                songs.append(
                    {
                        "id": song_id,
                        "year": year,
                        "country_id": country,
                        "main": main,
                        "placeholder": placeholder,
                        "submitter": 3 if country == "FR" else 1,
                    }
                )
    db.commit()
    try:
        yield songs
    finally:
        db.rollback()
        song_ids = [song["id"] for song in songs]
        db.execute("DELETE FROM vote")
        db.execute("DELETE FROM vote_set")
        db.execute(
            "DELETE FROM country_show_results WHERE show_id IN "
            "(SELECT id FROM show WHERE show_type = 'ws250')"
        )
        db.execute("DELETE FROM show WHERE show_type = 'ws250'")
        db.execute("DELETE FROM national_final_song WHERE song_id = ANY(%s)", (song_ids,))
        db.execute("DELETE FROM song_status WHERE song_id = ANY(%s)", (song_ids,))
        db.execute("DELETE FROM song_data WHERE song_id = ANY(%s)", (song_ids,))
        db.execute("DELETE FROM song WHERE id = ANY(%s)", (song_ids,))
        db.execute("DELETE FROM national_final WHERE id = ANY(%s)", (finals,))
        db.execute("DELETE FROM year WHERE id = %s", (special,))
        db.execute("UPDATE year SET status = %s WHERE id = 2024", (original_status,))
        db.commit()


def _saved_ballots(db):
    ballots = {}
    for row in db.execute(
        """SELECT ballot.show_id, ballot.voter_id, ballot.nickname, ballot.country_id,
                  vote.song_id, vote.score
           FROM vote_set ballot
           JOIN show ON show.id = ballot.show_id AND show.show_type = 'ws250'
           LEFT JOIN vote ON vote.vote_set_id = ballot.id
           WHERE ballot.result_mode = 'official'"""
    ):
        key = row["show_id"], row["voter_id"]
        ballot = ballots.setdefault(
            key,
            {
                "nickname": row["nickname"],
                "country": row["country_id"],
                "votes": {},
            },
        )
        if row["song_id"] is not None:
            ballot["votes"][row["song_id"]] = row["score"]
    return ballots


def test_catalog_filters_only_closed_main_unowned_entries_and_optional_specials(
    client, db, login, catalog
):
    event_id, _ = _event(db)
    year_id = _year(db, event_id)
    special = min(song["year"] for song in catalog)

    @settings(max_examples=40, deadline=None)
    @given(
        regular_status=st.sampled_from(["open", "ongoing", "closed"]),
        special_status=st.sampled_from(["open", "ongoing", "closed"]),
        year=st.sampled_from(["", "2024", "2025", str(special)]),
        country=st.sampled_from(["", "US", "ES", "FR"]),
        allow_specials=st.booleans(),
        voter=st.sampled_from([2, 3]),
    )
    def property_test(regular_status, special_status, year, country, allow_specials, voter):
        login(voter)
        statuses = {2024: regular_status, special: special_status, 2025: "open"}
        for song_year, status in statuses.items():
            db.execute("UPDATE year SET status = %s WHERE id = %s", (status, song_year))
        db.execute(
            "UPDATE show SET metadata = metadata || %s WHERE id = %s",
            (Jsonb({"allow_specials": allow_specials}), event_id),
        )
        db.commit()
        response = client.get(
            f"/ws250/{year_id}/songs", query_string={"year": year, "country": country}
        )
        assert response.status_code == 200
        expected = {
            song["id"]
            for song in catalog
            if statuses[song["year"]] == "closed"
            and song["main"]
            and not song["placeholder"]
            and (allow_specials or song["year"] >= 0)
            and song["submitter"] != voter
            and (not year or song["year"] == int(year))
            and (not country or song["country_id"] == country)
        }
        assert {song["id"] for song in response.get_json()["songs"]} == expected

    property_test()


def test_ballots_replace_ranked_and_pool_votes_without_changing_other_ballots(
    client, db, login, catalog
):
    events = {kind: _event(db, kind) for kind in ("ranked", "pool")}
    songs = [
        song["id"]
        for song in catalog
        if song["year"] != 2025 and song["main"] and not song["placeholder"]
        and song["submitter"] == 1
    ]
    expected = {}

    @settings(max_examples=25, deadline=None)
    @given(
        kind=st.sampled_from(["ranked", "pool"]),
        voter=st.sampled_from([2, 3]),
        order=st.lists(st.sampled_from(songs), min_size=4, max_size=4, unique=True),
        ranked=st.lists(st.integers(1, 30), min_size=3, max_size=3, unique=True),
        pool=st.lists(st.integers(0, 8), min_size=4, max_size=4),
        nickname=st.text(string.ascii_letters + string.digits, max_size=20),
        country=st.sampled_from(["US", "ES", "FR"]),
        system_change=st.sampled_from(["same", "equivalent", "different"]),
        remove_ballot=st.booleans(),
    )
    def property_test(
        kind, voter, order, ranked, pool, nickname, country, system_change, remove_ballot
    ):
        login(voter)
        event_id, system_id = events[kind]
        form = {"nickname": nickname, "country": country}
        if kind == "ranked":
            ranked = sorted(ranked, reverse=True)
            db.execute(
                "UPDATE point_system SET metadata = %s WHERE id = %s",
                (Jsonb({"points": ranked}), system_id),
            )
            db.commit()
            votes = dict(zip(order[:3], ranked, strict=True))
            form.update({f"pts-{score}": song_id for song_id, score in votes.items()})
        else:
            votes = {song_id: score for song_id, score in zip(order, pool, strict=True) if score}
            form.update(
                {f"song-{song_id}": score for song_id, score in zip(order, pool, strict=True)}
            )
        year = _year(db, event_id)
        assert client.post(f"/ws250/{year}", data=form).status_code == 303
        expected[event_id, voter] = {
            "nickname": nickname or None,
            "country": country,
            "votes": votes,
        }
        assert client.get(f"/ws250/{year}").status_code == 200
        replacement_id = system_id
        if system_change != "same":
            metadata = db.execute(
                "SELECT metadata FROM point_system WHERE id = %s", (system_id,)
            ).fetchone()["metadata"]
            if kind == "ranked":
                metadata["points"] = list(reversed(metadata["points"]))
                if system_change == "different":
                    metadata["points"] = [score + 31 for score in metadata["points"]]
            else:
                metadata.pop("min_points_per_item", None)
                if system_change == "different":
                    metadata["total_points"] += 1
            replacement_id = db.execute(
                """INSERT INTO point_system (kind, metadata)
                   VALUES (%s, %s) RETURNING id""",
                (kind, Jsonb(metadata)),
            ).fetchone()["id"]
            db.commit()
        login(1)
        response = client.post(
            f"/admin/ws250/{year}",
            data={
                "name": "Edited event", "year": year, "point_system_id": replacement_id,
                "allow_specials": "on",
            },
        )
        accepted = system_change != "different"
        assert response.status_code == (302 if accepted else 400)
        saved_system_id = db.execute(
            "SELECT point_system_id FROM show WHERE id = %s", (event_id,)
        ).fetchone()["point_system_id"]
        assert saved_system_id == (replacement_id if accepted else system_id)
        events[kind] = event_id, saved_system_id
        assert _saved_ballots(db) == expected
        if remove_ballot:
            db.execute(
                """DELETE FROM vote USING vote_set
                   WHERE vote.vote_set_id = vote_set.id
                     AND vote_set.show_id = %s AND vote_set.voter_id = %s""",
                (event_id, voter),
            )
            db.execute(
                "DELETE FROM vote_set WHERE show_id = %s AND voter_id = %s", (event_id, voter)
            )
            db.commit()
            expected.pop((event_id, voter))
        expected_totals = Counter()
        for (show_id, _voter_id), ballot in expected.items():
            for song_id, score in ballot["votes"].items():
                expected_totals[show_id, song_id] += score
        cached_totals = {
            (row["show_id"], row["song_id"]): row["total_points"]
            for row in db.execute(
                """SELECT result.show_id, result.song_id, result.total_points
                   FROM country_show_results AS result
                   JOIN show ON show.id = result.show_id
                   WHERE show.show_type = 'ws250' AND result.result_mode = 'official'"""
            )
        }
        assert cached_totals == dict(expected_totals)

    property_test()


def test_invalid_and_closed_ballots_preserve_saved_votes(client, db, login, catalog):
    event_id, _ = _event(db)
    login(3)
    eligible = [
        song["id"]
        for song in catalog
        if song["year"] != 2025 and song["main"] and not song["placeholder"]
        and song["submitter"] != 3
    ]
    own = [
        song["id"]
        for song in catalog
        if song["year"] != 2025 and song["main"] and not song["placeholder"]
        and song["submitter"] == 3
    ]
    ineligible = [song["id"] for song in catalog if song["id"] not in eligible]
    baseline = {
        "nickname": "Saved",
        "country": "ES",
        **{f"pts-{score}": song for score, song in zip([12, 10, 8], eligible[:3], strict=True)},
    }
    url = f"/ws250/{_year(db, event_id)}"
    assert client.post(url, data=baseline).status_code == 303
    before = _saved_ballots(db)

    @settings(max_examples=25, deadline=None)
    @given(
        kind=st.sampled_from(
            ["duplicate", "ineligible", "own", "unknown", "missing", "repeated", "closed"]
        ),
        index=st.integers(0, 2),
        rejected_song=st.sampled_from(ineligible),
        own_song=st.sampled_from(own),
        unknown_offset=st.integers(1, 10_000),
    )
    def property_test(kind, index, rejected_song, own_song, unknown_offset):
        _set_voting(db, event_id, kind != "closed")
        db.commit()
        form = MultiDict(baseline)
        form["nickname"] = "Rejected"
        field = f"pts-{[12, 10, 8][index]}"
        if kind == "duplicate":
            form[field] = eligible[(index + 1) % 3]
        elif kind == "ineligible":
            form[field] = rejected_song
        elif kind == "own":
            form[field] = own_song
        elif kind == "unknown":
            form[field] = max(song["id"] for song in catalog) + unknown_offset
        elif kind == "missing":
            del form[field]
        elif kind == "repeated":
            form.add(field, form[field])
        assert client.post(url, data=form).status_code == 400
        assert _saved_ballots(db) == before

    property_test()


def test_history_uses_event_year_and_song_year_without_publishing_open_votes(
    client, db, login, catalog
):
    event_id, _ = _event(db)
    eligible = {
        song["id"]: song
        for song in catalog
        if song["year"] != 2025 and song["main"] and not song["placeholder"]
        and song["submitter"] == 1
    }

    @settings(max_examples=20, deadline=None)
    @given(
        songs=st.lists(st.sampled_from(list(eligible)), min_size=3, max_size=3, unique=True),
        voter=st.sampled_from([2, 3]),
        opened=st.booleans(),
        year=st.sampled_from([2024, 2025]),
        editions=st.sets(st.sampled_from(["normal", "special", "national-final"])),
        rounds=st.sets(st.sampled_from(["sf", "sc", "f"])),
    )
    def property_test(songs, voter, opened, year, editions, rounds):
        _set_voting(db, event_id, True)
        db.commit()
        login(voter)
        scores = dict(zip(songs, [12, 10, 8], strict=True))
        response = client.post(
            f"/ws250/{_year(db, event_id)}",
            data={"country": "ES", **{f"pts-{score}": song for song, score in scores.items()}},
        )
        assert response.status_code == 303
        _set_voting(db, event_id, opened)
        db.commit()
        client.delete_cookie("session")
        username = "bob" if voter == 2 else "carol"
        for selected_editions in (None, editions | {"ws250"}, editions):
            query = MultiDict({"from": year, "to": year})
            if selected_editions is not None:
                query["filters"] = 1
                query.setlist("edition", sorted(selected_editions))
                query.setlist("round", sorted(rounds))
                query.setlist("status", ["full", "partial"])
            response = client.get(
                f"/user/{username}/votes",
                query_string=query,
                headers={"Accept": "application/json"},
            )
            assert response.status_code == 200
            history = response.get_json()
            selected = selected_editions is None or "ws250" in selected_editions
            visible = not opened and year == 2025 and selected
            assert history["total_votes"] == int(visible)
            if visible:
                ballot = history["votes"][0]
                assert ballot["show_id"] == event_id and ballot["year"] == 2025
                assert {
                    entry["id"]: (entry["pts"], entry["year_id"], entry["code"])
                    for entry in ballot["points"]
                } == {
                    song: (score, eligible[song]["year"], eligible[song]["country_id"])
                    for song, score in scores.items()
                }

    property_test()


def test_management_controls_voting_and_requires_admin_access(client, db, login):
    @settings(max_examples=12, deadline=None)
    @given(
        name=st.text(string.ascii_letters + string.digits, min_size=1, max_size=40),
        year=st.integers(1, 9999),
        points=st.lists(st.integers(1, 30), min_size=1, max_size=5, unique=True),
        actions=st.lists(st.tuples(st.booleans(), st.booleans()), min_size=1, max_size=5),
    )
    def property_test(name, year, points, actions):
        login(1)
        response = client.post(
            "/admin/ws250",
            data={
                "name": f" {name} ",
                "year": year,
                "point_system_id": "custom",
                "custom_points": ", ".join(map(str, sorted(points, reverse=True))),
            },
        )
        assert response.status_code == 302
        assert response.location == f"/admin/ws250/{year}"
        event_id = db.execute(
            "SELECT id FROM show WHERE year_id = %s AND show_type = 'ws250'", (year,)
        ).fetchone()["id"]
        opened = False
        for admin, requested_open in actions:
            login(1 if admin else 2)
            response = client.post(
                f"/admin/ws250/{year}",
                data={
                    "action": "open" if requested_open else "close",
                },
            )
            if admin:
                opened = requested_open
            else:
                assert response.location == "/"
            saved = db.execute(
                """SELECT event.show_name AS name,
                          event.voting_opens IS NOT NULL AND event.voting_closes IS NULL
                              AS voting_open,
                          system.metadata
                   FROM show event
                   JOIN point_system system ON system.id = event.point_system_id
                   WHERE event.id = %s""",
                (event_id,),
            ).fetchone()
            assert saved == {
                "name": name,
                "voting_open": opened,
                "metadata": {"points": sorted(points, reverse=True)},
            }
            assert client.get(f"/ws250/{year}").status_code == (
                200 if opened else 400
            )
        client.delete_cookie("session")
        assert client.get(f"/ws250/{year}").status_code == 403
        db.execute("DELETE FROM show WHERE id = %s", (event_id,))
        db.commit()

    property_test()


def test_results_aggregate_only_event_votes_and_apply_all_tiebreaks(app, db, catalog):
    events = {kind: _event(db, kind) for kind in ("ranked", "pool")}
    other_event, _ = _event(db, "pool")
    entries = {
        row["id"]: row
        for row in db.execute(
            """SELECT id, year_id, country_id, entry_number FROM song
               WHERE id = ANY(%s)""",
            ([song["id"] for song in catalog if song["main"] and not song["placeholder"]],),
        )
    }

    @settings(max_examples=40, deadline=None)
    @given(
        kind=st.sampled_from(["ranked", "pool"]),
        order=st.permutations(list(entries)),
        scale=st.integers(1, 20),
        offsets=st.tuples(*(st.integers(0, len(entries) - 2) for _ in range(3))),
    )
    def property_test(kind, order, scale, offsets):
        event_id, system_id = events[kind]
        db.execute("DELETE FROM vote")
        db.execute("DELETE FROM vote_set")
        ranked_points = [12 * scale, 10 * scale, 8 * scale]
        metadata = (
            {"points": ranked_points}
            if kind == "ranked"
            else {
                "total_points": 200 * scale,
                "min_items": 0,
                "max_items": None,
                "min_points_per_item": 1,
                "max_points_per_item": 12 * scale,
                "require_all_points": False,
            }
        )
        db.execute(
            "UPDATE point_system SET metadata = %s WHERE id = %s", (Jsonb(metadata), system_id)
        )
        expected_scores = {}
        if kind == "ranked":
            for voter, offset in enumerate(offsets, 1):
                for index, points in enumerate(ranked_points):
                    expected_scores[voter, order[(offset + index) % (len(order) - 1)]] = points
        else:
            distributions = [[6, 6], [12], [8, 4], [6, 6], [8, 6, 2], [8, 4, 4]]
            distributions.extend([[1]] * (len(order) - len(distributions) - 1))
            for song_id, scores in zip(order, distributions, strict=False):
                for voter, score in enumerate(scores, 1):
                    expected_scores[voter, song_id] = score * scale

        for voter in (1, 2, 3):
            ballot_id = db.execute(
                """INSERT INTO vote_set (show_id, voter_id, country_id)
                   VALUES (%s, %s, %s) RETURNING id""",
                (event_id, voter, None if voter == 1 else "US"),
            ).fetchone()["id"]
            with db.cursor() as cursor:
                cursor.executemany(
                    """INSERT INTO vote (vote_set_id, song_id, score)
                       VALUES (%s, %s, %s)""",
                    [
                        (ballot_id, song_id, score)
                        for (voter_id, song_id), score in expected_scores.items()
                        if voter_id == voter
                    ],
                )
        other_ballot = db.execute(
            """INSERT INTO vote_set (show_id, voter_id)
               VALUES (%s, 2) RETURNING id""",
            (other_event,),
        ).fetchone()["id"]
        db.execute(
            """INSERT INTO vote (vote_set_id, song_id, score)
               VALUES (%s, %s, 8), (%s, %s, 7)""",
            (other_ballot, order[0], other_ballot, order[-1]),
        )
        db.commit()

        received = {}
        for (_voter, song_id), score in expected_scores.items():
            received.setdefault(song_id, []).append(score)
        expected_order = sorted(received, key=lambda song_id: (
            entries[song_id]["year_id"] >= 0,
            abs(entries[song_id]["year_id"]),
            entries[song_id]["country_id"],
            entries[song_id]["entry_number"],
        ))
        expected_order.sort(key=lambda song_id: (
            sum(received[song_id]), len(received[song_id]), sorted(received[song_id], reverse=True)
        ), reverse=True)
        expected_totals = {
            song_id: (sum(scores), len(scores), Counter(scores))
            for song_id, scores in received.items()
        }

        with app.app_context():
            results = [
                get_event_results(event_id),
                get_events_results([other_event, event_id])[event_id],
            ]
        for result in results:
            assert result is not None
            assert result["scores"] == expected_scores
            assert [song.id for song in result["songs"]] == expected_order
            assert {
                song.id: (song.vote_data.sum, song.vote_data.count, song.vote_data.pts)
                for song in result["songs"]
            } == expected_totals
            assert result["voter_count"] == 3
            assert [song.vote_data.pct_value for song in result["songs"]] == pytest.approx(
                [sum(received[song_id]) * 100 / (3 * 12 * scale) for song_id in expected_order]
            )

    property_test()


def test_hidden_shows_stay_out_of_year_navigation(client, db):
    event_id, system_id = _event(db)
    shows = {}
    for kind in ("sf", "sc", "f"):
        shows[kind] = db.execute(
            """INSERT INTO show (year_id, show_type, point_system_id, status)
               VALUES (2025, %s, %s, 'none') RETURNING id""",
            (kind, system_id),
        ).fetchone()["id"]
    db.commit()

    @settings(max_examples=8, deadline=None)
    @given(hidden=st.sets(st.sampled_from(list(shows))))
    def property_test(hidden):
        for kind, show_id in shows.items():
            db.execute("UPDATE show SET hidden = %s WHERE id = %s", (kind in hidden, show_id))
        db.commit()
        headers = {"Accept": "application/json"}
        year = client.get("/year/2025", headers=headers).get_json()
        overview = client.get("/year", headers=headers).get_json()
        assert {show["short_name"] for show in year["shows"]} == set(shows) - hidden
        assert [event["id"] for event in overview["world_stage_250"]] == [event_id]

    property_test()


def test_result_routes_require_closed_voting_or_early_results_permission(client, db, login):
    event_id, _ = _event(db)
    year = _year(db, event_id)
    role = "ws250-results-test"
    db.execute("INSERT INTO account_role (name) VALUES (%s)", (role,))
    db.execute("UPDATE account SET role = %s WHERE id = 2", (role,))
    db.commit()

    @settings(max_examples=30, deadline=None)
    @given(
        voting_open=st.booleans(),
        authenticated=st.booleans(),
        early_results=st.booleans(),
        restricted=st.booleans(),
        editable=st.booleans(),
        missing_offset=st.one_of(st.just(0), st.integers(1, 1000)),
    )
    def property_test(
        voting_open, authenticated, early_results, restricted, editable, missing_offset
    ):
        _set_voting(db, event_id, voting_open)
        db.execute(
            """UPDATE account_role
               SET can_view_early_results = %s, can_view_restricted = %s, can_edit = %s
               WHERE name = %s""",
            (early_results, restricted, editable, role),
        )
        db.commit()
        client.delete_cookie("session")
        if authenticated:
            login(2)
        expected = (
            404 if missing_offset else
            403 if voting_open and not (authenticated and early_results) else 200
        )
        for page in ("results", "detailed"):
            response = client.get(f"/ws250/{year + missing_offset}/{page}")
            assert response.status_code == expected

    try:
        property_test()
    finally:
        db.execute("UPDATE account SET role = 'user' WHERE id = 2")
        db.execute("DELETE FROM account_role WHERE name = %s", (role,))
        db.commit()

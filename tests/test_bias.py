from urllib.parse import quote

from hypothesis import given, settings
from hypothesis import strategies as st
from psycopg.types.json import Jsonb

from world_stage.db import get_db


def _add_ballots(
    cursor, show_id, song_ids, score_orders, result_mode="official", voter_ids=(1, 2, 3)
):
    for voter_id, scores in zip(voter_ids, score_orders, strict=True):
        vote_set_id = cursor.execute(
            """INSERT INTO vote_set (voter_id, show_id, result_mode)
               VALUES (%s, %s, %s) RETURNING id""",
            (voter_id, show_id, result_mode),
        ).fetchone()["id"]
        cursor.executemany(
            "INSERT INTO vote (vote_set_id, song_id, score) VALUES (%s, %s, %s)",
            [
                (vote_set_id, song_id, score)
                for song_id, score in zip(song_ids, scores, strict=True)
                if score
            ],
        )


def _bias_reports(cursor, include_revotes=False):
    queries = (
        (
            "SELECT * FROM user_country_bias(1, 2024, 2024, %s) ORDER BY country_id",
            (include_revotes,),
        ),
        (
            "SELECT * FROM country_voter_bias('ES', 2024, 2024, %s) ORDER BY voter_id",
            (include_revotes,),
        ),
        (
            "SELECT * FROM user_submitter_bias(1, 2024, 2024, false, %s) ORDER BY submitter_id",
            (include_revotes,),
        ),
        (
            "SELECT * FROM submitter_voter_bias(4, 2024, 2024, false, %s) ORDER BY voter_id",
            (include_revotes,),
        ),
        (
            "SELECT * FROM user_language_bias(1, 2024, 2024, %s) ORDER BY language_id",
            (include_revotes,),
        ),
        (
            "SELECT * FROM language_voter_bias(20, 2024, 2024, %s) ORDER BY voter_id",
            (include_revotes,),
        ),
        (
            "SELECT * FROM user_genre_bias(1, 2024, 2024, %s) ORDER BY genre_name",
            (include_revotes,),
        ),
        (
            """SELECT * FROM genre_voter_bias('Final bias genre', 2024, 2024, %s)
            ORDER BY voter_id""",
            (include_revotes,),
        ),
    )
    return tuple(cursor.execute(query, params).fetchall() for query, params in queries)


def test_national_final_and_ws250_ballots_never_change_bias_reports(db):
    with db.cursor() as cursor:
        cursor.execute("INSERT INTO show_status (name) VALUES ('full') ON CONFLICT DO NOTHING")
        cursor.execute(
            """INSERT INTO account (
                   id, username, email, password, salt, approved, role
               ) VALUES
                   (4, 'dave', 'dave@test', '\\x00', '\\x00', true, 'user'),
                   (5, 'eve', 'eve@test', '\\x00', '\\x00', true, 'user'),
                   (6, 'frank', 'frank@test', '\\x00', '\\x00', true, 'user')
               ON CONFLICT DO NOTHING"""
        )
        point_system_id = cursor.execute(
            "SELECT COALESCE(MAX(id), 0) + 2000 AS id FROM point_system"
        ).fetchone()["id"]
        cursor.execute(
            """INSERT INTO point_system (id, metadata)
               VALUES (%s, '{"points": [12, 10, 8]}')""",
            (point_system_id,),
        )
        national_final_id = cursor.execute(
            "SELECT COALESCE(MAX(id), 0) + 2000 AS id FROM national_final"
        ).fetchone()["id"]
        language_set_id = cursor.execute(
            """INSERT INTO language_set (language_ids)
               VALUES (ARRAY[20]::bigint[])
               ON CONFLICT (language_ids) DO UPDATE
               SET language_ids = EXCLUDED.language_ids
               RETURNING id"""
        ).fetchone()["id"]
        cursor.execute(
            """INSERT INTO language_set_language (
                   language_set_id, language_id, priority
               ) VALUES (%s, 20, 0)
               ON CONFLICT DO NOTHING""",
            (language_set_id,),
        )
        genre_id = cursor.execute(
            "INSERT INTO genre (name) VALUES ('Final bias group') RETURNING id"
        ).fetchone()["id"]
        subgenre_id = cursor.execute(
            """INSERT INTO subgenre (genre_id, name)
               VALUES (%s, 'Final bias genre') RETURNING id""",
            (genre_id,),
        ).fetchone()["id"]
        genre_set_id = _add_genre_set(cursor, [subgenre_id])
        excluded_subgenre_id = cursor.execute(
            """INSERT INTO subgenre (genre_id, name)
               VALUES (%s, 'Excluded bias genre') RETURNING id""",
            (genre_id,),
        ).fetchone()["id"]
        excluded_genre_set_id = _add_genre_set(cursor, [excluded_subgenre_id])
        excluded_language_set_id = cursor.execute(
            "INSERT INTO language_set (language_ids) VALUES (ARRAY[30]::bigint[]) RETURNING id"
        ).fetchone()["id"]
        cursor.execute(
            """INSERT INTO language_set_language (language_set_id, language_id, priority)
               VALUES (%s, 30, 1)""",
            (excluded_language_set_id,),
        )
        cursor.execute(
            """INSERT INTO national_final (
                   id, year_id, owner_id, owner_country_id, short_name, name
               ) VALUES (%s, 2024, 4, 'FR', %s, 'Bias Test Final')""",
            (national_final_id, f"bias-{national_final_id}"),
        )
        show_ids = []
        for national_final, show_type in ((None, "f"), (national_final_id, "f"), (None, "sc")):
            show_ids.append(
                cursor.execute(
                    """INSERT INTO show (
                           year_id, point_system_id, show_type, status,
                           national_final_id
                       ) VALUES (2024, %s, %s, 'full', %s)
                       RETURNING id""",
                    (point_system_id, show_type, national_final),
                ).fetchone()["id"]
            )

        show_songs = []
        for show_index, show_id in enumerate(show_ids):
            song_ids = []
            excluded_target = ("US", 6) if show_index == 2 else ("ES", 4)
            for song_index, (country_id, submitter_id) in enumerate(
                (("ES", 4), ("FR", 5), excluded_target), start=1
            ):
                song_id = cursor.execute(
                    """INSERT INTO song (
                           country_id, year_id, entry_number, main_participant
                       ) VALUES (%s, 2024, %s, %s) RETURNING id""",
                    (country_id, show_index * 10 + song_index, show_index != 1),
                ).fetchone()["id"]
                cursor.execute(
                    """INSERT INTO song_data (
                           song_id, submitter_id, title, artist_credit_set_id,
                           language_set_id, genre_set_id
                       ) VALUES (
                           %s, %s, %s, test_artist_credit('Bias Artist'), %s, %s
                       )""",
                    (
                        song_id,
                        submitter_id,
                        f"Bias song {song_id}",
                        excluded_language_set_id if submitter_id == 6 else language_set_id,
                        excluded_genre_set_id if submitter_id == 6 else genre_set_id,
                    ),
                )
                cursor.execute(
                    """INSERT INTO song_show (song_id, show_id, running_order)
                       VALUES (%s, %s, %s)""",
                    (song_id, show_id, song_index),
                )
                if show_index == 1:
                    cursor.execute(
                        """INSERT INTO national_final_song (national_final_id, song_id)
                           VALUES (%s, %s)""",
                        (national_final_id, song_id),
                    )
                song_ids.append(song_id)
            show_songs.append(song_ids)

        _add_ballots(
            cursor,
            show_ids[0],
            show_songs[0],
            ((12, 10, 8), (8, 12, 10), (10, 8, 12)),
        )
    db.commit()

    with db.cursor() as cursor:
        baseline = _bias_reports(cursor)
    assert all(baseline)

    score_orders = st.lists(st.permutations((12, 10, 8)), min_size=3, max_size=3)

    @settings(max_examples=8, deadline=None)
    @given(official=score_orders, revote=score_orders, include_revotes=st.booleans())
    def property_test(official, revote, include_revotes):
        with db.cursor() as cursor:
            cursor.execute("UPDATE show SET show_type = 'sc' WHERE id = %s", (show_ids[2],))
            cursor.execute(
                """DELETE FROM vote
                   WHERE vote_set_id IN (
                       SELECT id FROM vote_set WHERE show_id = ANY(%s)
                   )""",
                (show_ids[1:],),
            )
            cursor.execute("DELETE FROM vote_set WHERE show_id = ANY(%s)", (show_ids[1:],))
            for show_id, songs in zip(show_ids[1:], show_songs[1:], strict=True):
                for mode, scores in (("official", official), ("revote", revote)):
                    _add_ballots(cursor, show_id, songs, scores, mode, voter_ids=(1, 2, 6))
        db.commit()

        with db.cursor() as cursor:
            with_regular_show = _bias_reports(cursor, include_revotes)
            assert all(
                report != original
                for report, original in zip(with_regular_show, baseline, strict=True)
            )
            cursor.execute("UPDATE show SET show_type = 'ws250' WHERE id = %s", (show_ids[2],))
            reports = _bias_reports(cursor, include_revotes)
        assert reports == baseline
        db.commit()

    property_test()


def _add_genre_set(cursor, subgenre_ids):
    genre_set_id = cursor.execute(
        "INSERT INTO genre_set (subgenre_ids) VALUES (%s) RETURNING id",
        (subgenre_ids,),
    ).fetchone()["id"]
    cursor.executemany(
        """INSERT INTO genre_set_subgenre (genre_set_id, subgenre_id, priority)
           VALUES (%s, %s, %s)""",
        [(genre_set_id, subgenre_id, i) for i, subgenre_id in enumerate(subgenre_ids, 1)],
    )
    return genre_set_id


def test_genre_bias_matches_language_bias_for_the_same_current_song_groups(app, client):
    ballots = st.lists(st.lists(st.integers(0, 12), min_size=3, max_size=3), min_size=3, max_size=3)

    @settings(max_examples=16, deadline=None)
    @given(
        official=ballots,
        revote=ballots,
        tagged=st.lists(st.booleans(), min_size=3, max_size=3),
        owners=st.lists(st.integers(1, 3), min_size=3, max_size=3),
        extra_show=st.sampled_from(["regular", "national_final", "special", "unpublished"]),
        year_status=st.sampled_from(["open", "ongoing", "closed"]),
        bounds=st.sampled_from([(None, None), (2025, None), (None, 2024), (2026, None)]),
        include_revotes=st.booleans(),
    )
    def check(official, revote, tagged, owners, extra_show, year_status, bounds, include_revotes):
        with app.app_context():
            db = get_db()
            cursor = db.cursor()
            label_ids = []
            for parent, name in enumerate(["Bias / Pop", "BIAS / POP", "Former bias"]):
                genre_id = cursor.execute(
                    "INSERT INTO genre (name) VALUES (%s) RETURNING id",
                    (f"Bias parent {parent}",),
                ).fetchone()["id"]
                label_ids.append(
                    cursor.execute(
                        "INSERT INTO subgenre (genre_id, name) VALUES (%s, %s) RETURNING id",
                        (genre_id, name),
                    ).fetchone()["id"]
                )
            genre_sets = [
                _add_genre_set(cursor, label_ids[2:]),
                _add_genre_set(cursor, label_ids[:2]),
            ]
            language_sets = []
            for language_id in (30, 20):
                language_set_id = cursor.execute(
                    "INSERT INTO language_set (language_ids) VALUES (%s) RETURNING id",
                    ([language_id],),
                ).fetchone()["id"]
                cursor.execute(
                    """INSERT INTO language_set_language
                       (language_set_id, language_id, priority) VALUES (%s, %s, 1)""",
                    (language_set_id, language_id),
                )
                language_sets.append(language_set_id)
            point_system_id = cursor.execute(
                """INSERT INTO point_system (id, kind, metadata)
                   SELECT COALESCE(MAX(id), 0) + 1, 'pool', %s FROM point_system RETURNING id""",
                (
                    Jsonb(
                        {
                            "total_points": 36,
                            "min_items": 0,
                            "max_items": 3,
                            "max_points_per_item": 12,
                            "require_all_points": False,
                        }
                    ),
                ),
            ).fetchone()["id"]
            cursor.execute("UPDATE year SET status = %s WHERE id = 2025", (year_status,))
            for kind in ("main", extra_show):
                year = 2025 if kind == "main" else -100 if kind == "special" else 2024
                final_id = None
                if kind == "special":
                    cursor.execute(
                        """INSERT INTO year (id, status, host_id, special_name, special_short_name)
                           VALUES (-100, 'closed', 'US', 'Bias special', 'bias-special')"""
                    )
                if kind == "national_final":
                    final_id = cursor.execute(
                        """INSERT INTO national_final (year_id, owner_id, short_name, name)
                           VALUES (2024, 2, 'bias-final', 'Bias final') RETURNING id"""
                    ).fetchone()["id"]
                show_id = cursor.execute(
                    """INSERT INTO show (year_id, point_system_id, show_type, status,
                           national_final_id, voting_ruleset_version, revote_ruleset_version)
                       VALUES (%s, %s, 'f', %s, %s, 'v5', 'v6') RETURNING id""",
                    (year, point_system_id, "draw" if kind == "unpublished" else "full", final_id),
                ).fetchone()["id"]
                songs = []
                for i, (is_tagged, owner) in enumerate(zip(tagged, owners, strict=True), 1):
                    song_id = cursor.execute(
                        """INSERT INTO song (country_id, year_id, entry_number, main_participant)
                           VALUES ('ES', %s, %s, %s) RETURNING id""",
                        (year, i, final_id is None),
                    ).fetchone()["id"]
                    for revision_tagged in (not is_tagged, is_tagged):
                        cursor.execute(
                            """INSERT INTO song_data (song_id, submitter_id, title,
                                   artist_credit_set_id, genre_set_id, language_set_id)
                               VALUES (
                                   %s, %s, 'Bias song', test_artist_credit('Bias artist'), %s, %s
                               )
                            """,
                            (
                                song_id,
                                owner,
                                genre_sets[revision_tagged],
                                language_sets[revision_tagged],
                            ),
                        )
                    cursor.execute(
                        """INSERT INTO song_show (song_id, show_id, running_order)
                           VALUES (%s, %s, %s)""",
                        (song_id, show_id, i),
                    )
                    songs.append(song_id)
                _add_ballots(cursor, show_id, songs, official)
                _add_ballots(cursor, show_id, songs, revote, "revote")

            cursor.execute("SET CONSTRAINTS ALL IMMEDIATE")
            params = (*bounds, include_revotes)
            genre_rows = cursor.execute(
                "SELECT * FROM user_genre_bias(1, %s, %s, %s)",
                params,
            ).fetchall()
            language_rows = cursor.execute(
                "SELECT * FROM user_language_bias(1, %s, %s, %s)",
                params,
            ).fetchall()

            def metrics(row):
                return {
                    key: value
                    for key, value in row.items()
                    if key not in {"genre_name", "language_id", "language_name"}
                }

            labels = {20: "bias / pop", 30: "former bias"}
            assert {row["genre_name"].lower(): metrics(row) for row in genre_rows} == {
                labels[row["language_id"]]: metrics(row) for row in language_rows
            }
            inbound = cursor.execute(
                "SELECT * FROM genre_voter_bias('bIaS / pOp', %s, %s, %s)",
                params,
            ).fetchall()
            language_inbound = cursor.execute(
                "SELECT * FROM language_voter_bias(20, %s, %s, %s)",
                params,
            ).fetchall()
            assert {row["voter_id"]: row for row in inbound} == {
                row["voter_id"]: row for row in language_inbound
            }
            query = {"type": "genre", "include_revotes": str(include_revotes).lower()}
            query.update(
                {
                    key: value
                    for key, value in zip(("from", "to"), bounds, strict=True)
                    if value is not None
                }
            )
            for path, rows, identity in [
                ("/user/alice/bias", genre_rows, "genre_name"),
                (f"/genre/{quote('bIaS / pOp', safe='')}/bias", inbound, "voter_id"),
            ]:
                response = client.get(
                    path, query_string=query, headers={"Accept": "application/json"}
                )
                assert response.status_code == 200
                assert {row[identity]: row for row in response.get_json()["biases"]} == {
                    row[identity]: row for row in app.json.loads(app.json.dumps(rows))
                }

    check()

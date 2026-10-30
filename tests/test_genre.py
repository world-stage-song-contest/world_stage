import string
from urllib.parse import quote

from hypothesis import given, settings
from hypothesis import strategies as st

from world_stage.db import get_db


def _genre_set(db, labels):
    if not labels:
        return None
    genre_set_id = db.execute(
        """
        INSERT INTO genre_set (subgenre_ids) VALUES (%s)
        ON CONFLICT (subgenre_ids) DO UPDATE SET subgenre_ids = EXCLUDED.subgenre_ids
        RETURNING id
        """,
        (sorted(labels),),
    ).fetchone()["id"]
    for priority, label in enumerate(sorted(labels), 1):
        db.execute(
            """
            INSERT INTO genre_set_subgenre (genre_set_id, subgenre_id, priority)
            VALUES (%s, %s, %s) ON CONFLICT DO NOTHING
            """,
            (genre_set_id, label, priority),
        )
    return genre_set_id


def test_genre_pages_group_current_public_songs_by_display_label(app, client):
    @settings(max_examples=20, deadline=None)
    @given(
        names=st.lists(
            st.text(alphabet=string.ascii_lowercase, min_size=4, max_size=4),
            min_size=3,
            max_size=3,
            unique=True,
        ),
        entries=st.lists(
            st.tuples(
                st.sampled_from(["open", "ongoing", "closed"]),
                st.sampled_from(
                    ["entries", "special_entries", "national_final_entries", "unlisted"]
                ),
                st.sets(st.integers(0, 5), max_size=6),
                st.sets(st.integers(0, 5), max_size=6),
                st.booleans(),
            ),
            min_size=1,
            max_size=6,
        ),
        suffix=st.sampled_from(["", " / pop", " & blues", " #1", " %"]),
        uppercase=st.booleans(),
    )
    def check(names, entries, suffix, uppercase):
        names = [name + suffix for name in names]
        with app.app_context():
            db = get_db()
            labels = []
            for parent in range(2):
                genre_id = db.execute(
                    "INSERT INTO genre (name) VALUES (%s) RETURNING id",
                    (f"Internal group {parent}",),
                ).fetchone()["id"]
                for name in names:
                    label = name.upper() if parent else name
                    labels.append(
                        db.execute(
                            "INSERT INTO subgenre (genre_id, name) VALUES (%s, %s) RETURNING id",
                            (genre_id, label),
                        ).fetchone()["id"]
                    )

            expected = {name: {} for name in names}
            for offset, (status, category, old_labels, current_labels, complete) in enumerate(
                entries
            ):
                year = -100 - offset if category == "special_entries" else 2100 + offset
                db.execute(
                    """
                    INSERT INTO year (id, status, host_id, special_name, special_short_name)
                    VALUES (%s, %s, 'US', %s, %s)
                    """,
                    (
                        year,
                        status,
                        f"Genre special {offset}" if year < 0 else None,
                        f"genre-special-{offset}" if year < 0 else None,
                    ),
                )
                song_id = db.execute(
                    """
                    INSERT INTO song (country_id, year_id, main_participant)
                    VALUES ('US', %s, %s) RETURNING id
                    """,
                    (year, category in {"entries", "special_entries"}),
                ).fetchone()["id"]
                for selected, title in [
                    (old_labels, "Previous song"),
                    (current_labels, "Current song" if complete else None),
                ]:
                    db.execute(
                        """
                        INSERT INTO song_data (
                            song_id, country_id, year_id, entry_number, title,
                            artist_credit_set_id, genre_set_id, submitter_id
                        ) VALUES (%s, 'US', %s, 1, %s, test_artist_credit('Genre artist'), %s, 2)
                        """,
                        (song_id, year, title, _genre_set(db, {labels[i] for i in selected})),
                    )
                if category == "national_final_entries":
                    final_id = db.execute(
                        """
                        INSERT INTO national_final (year_id, owner_id, short_name, name)
                        VALUES (%s, 2, 'genre-final', 'Genre final') RETURNING id
                        """,
                        (year,),
                    ).fetchone()["id"]
                    db.execute(
                        """
                        INSERT INTO national_final_song (national_final_id, song_id)
                        VALUES (%s, %s)
                        """,
                        (final_id, song_id),
                    )
                if status != "open" and complete and category != "unlisted":
                    for name in {names[i % len(names)] for i in current_labels}:
                        expected[name].setdefault(category, []).append((year, song_id))

            response = client.get("/genre", headers={"Accept": "application/json"})
            assert response.status_code == 200
            assert [
                (genre["name"].lower(), genre["entry_count"])
                for genre in response.get_json()["genres"]
            ] == sorted(
                (name, sum(len(songs) for songs in categories.values()))
                for name, categories in expected.items()
                if categories
            )

            for name, categories in expected.items():
                response = client.get(
                    f"/genre/{quote(name.upper() if uppercase else name, safe='')}",
                    headers={"Accept": "application/json"},
                )
                assert response.status_code == (200 if categories else 404)
                if categories:
                    page = response.get_json()
                    assert {
                        category: [song["id"] for song in page[category]]
                        for category in ("entries", "special_entries", "national_final_entries")
                    } == {
                        category: [song_id for _, song_id in sorted(categories.get(category, []))]
                        for category in ("entries", "special_entries", "national_final_entries")
                    }

            assert client.get(f"/genre/missing-{quote(names[0], safe='')}").status_code == 404
            assert client.get(f"/genre/missing-{quote(names[0], safe='')}/bias").status_code == 404

    check()

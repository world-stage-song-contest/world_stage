import csv
import io

from hypothesis import given, settings
from hypothesis import strategies as st


def test_nf_playlist_export_checks_owner_and_show_scope(client, db, login):
    db.execute(
        """INSERT INTO year (id, status, special_name, special_short_name)
           VALUES (-2042, 'closed', 'Playlist special', 'playlist-special')
           ON CONFLICT DO NOTHING"""
    )
    nf_id = db.execute(
        """INSERT INTO national_final (year_id, owner_id, short_name, name)
           VALUES (2025, 2, 'playlist', 'Playlist final') RETURNING id"""
    ).fetchone()["id"]
    other_nf = db.execute(
        """INSERT INTO national_final (year_id, owner_id, short_name, name)
           VALUES (2025, 3, 'other-playlist', 'Other final') RETURNING id"""
    ).fetchone()["id"]
    shows = []
    for national_final in (nf_id, other_nf):
        shows.append(db.execute(
            """INSERT INTO show (year_id, show_type, national_final_id)
               VALUES (2025, 'f', %s) RETURNING id""",
            (national_final,),
        ).fetchone()["id"])
    song_id = db.execute(
        """INSERT INTO song (year_id, country_id, main_participant)
           VALUES (2025, 'US', false) RETURNING id"""
    ).fetchone()["id"]
    db.execute(
        """INSERT INTO song_data (song_id, title, artist_credit_set_id, video_link)
           VALUES (%s, 'Song', test_artist_credit('Artist'),
                   'https://media.world-stage.org/candidate-song.m4a')""",
        (song_id,),
    )
    db.execute(
        "INSERT INTO national_final_song (national_final_id, song_id) VALUES (%s, %s)",
        (nf_id, song_id),
    )
    db.execute(
        "INSERT INTO song_show (show_id, song_id, running_order) VALUES (%s, %s, 1)",
        (shows[0], song_id),
    )
    db.commit()

    @settings(max_examples=30, deadline=None)
    @given(
        actor=st.sampled_from(["anonymous", "owner", "admin", "editor", "other"]),
        special=st.booleans(), own_show=st.booleans(),
    )
    def check(actor, special, own_show):
        year = -2042 if special else 2025
        db.execute("UPDATE national_final SET year_id = %s WHERE id = %s", (year, nf_id))
        db.execute("UPDATE show SET year_id = %s WHERE id = %s", (year, shows[0]))
        db.execute("UPDATE song SET year_id = %s WHERE id = %s", (year, song_id))
        db.execute("UPDATE account SET role = %s WHERE id = 3", (
            "editor" if actor == "editor" else "user",
        ))
        db.commit()
        client.delete_cookie("session")
        if actor != "anonymous":
            login({"owner": 2, "admin": 1, "editor": 3, "other": 3}[actor])
        year_path = "special/playlist-special" if special else "2025"
        show_id = shows[0 if own_show else 1]

        response = client.get(f"/year/{year_path}/nfs/playlist/shows/{show_id}/playlist")

        allowed = actor in {"owner", "admin", "editor"}
        assert response.status_code == (403 if not allowed else 200 if own_show else 404)
        if allowed and own_show:
            urls = [url for _label, url in csv.reader(io.StringIO(response.text), delimiter=";")]
            assert urls.count("https://media.world-stage.org/candidate-song.json") == 1

    check()

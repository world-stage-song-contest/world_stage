from hypothesis import given, settings
from hypothesis import strategies as st
from psycopg.types.json import Jsonb

from world_stage.utils.song_revisions import set_song_status

MEDIA = "https://media.world-stage.org"


def test_catalog_playlists_match_their_entry_scope(client, db, login):
    login(2)
    nf_id = db.execute(
        """INSERT INTO national_final (year_id, owner_id, short_name, name)
           VALUES (2024, 2, 'test-playlist', 'Playlist final') RETURNING id"""
    ).fetchone()["id"]
    songs = []
    for country, number in [("US", 1), ("ES", 1), ("FR", 1), ("US", 2)]:
        song_id = db.execute(
            """INSERT INTO song (year_id, country_id, entry_number)
               VALUES (2024, %s, %s) RETURNING id""",
            (country, number),
        ).fetchone()["id"]
        db.execute(
            """INSERT INTO song_data (song_id, artist_credit_set_id, title, submitter_id)
               VALUES (%s, test_artist_credit('Artist'), 'Title', 2)""",
            (song_id,),
        )
        songs.append((song_id, country.lower()))
    db.commit()

    @settings(max_examples=36, deadline=None)
    @given(
        states=st.lists(
            st.tuples(st.booleans(), st.booleans(), st.booleans(), st.booleans()),
            min_size=3, max_size=3,
        ),
        postcards=st.booleans(),
        collection=st.sampled_from(["year/2024", "country/us", "user/bob"]),
    )
    def check(states, postcards, collection):
        expected = []
        db.execute("DELETE FROM national_final_song WHERE national_final_id = %s", (nf_id,))
        for (song_id, country), (main, placeholder, has_media, nf) in zip(
            songs, [(True, False, True, False), *states], strict=True
        ):
            included = (
                not placeholder and (main or (collection == "user/bob" and nf))
                and (collection != "country/us" or country == "us")
            )
            url = f"{MEDIA}/{song_id}.mp4" if main or nf or has_media else None
            db.execute("UPDATE song SET main_participant = %s WHERE id = %s", (main, song_id))
            db.execute("UPDATE song_data SET video_link = %s WHERE song_id = %s", (url, song_id))
            if nf:
                db.execute(
                    "INSERT INTO national_final_song (national_final_id, song_id) VALUES (%s, %s)",
                    (nf_id, song_id),
                )
            set_song_status(db.cursor(), song_id, changed_by=1, is_placeholder=placeholder)
            if included:
                if postcards:
                    expected.append(f"{MEDIA}/postcards/{country}.mov")
                expected.append(url)
        db.commit()

        query = {"postcards": "on"} if postcards else {}
        download = client.get(f"/playlist/{collection}.m3u", query_string=query)
        play = client.get(
            f"/playlist/{collection}/play", query_string=query,
            headers={"Accept": "application/json"},
        )
        assert (download.status_code, play.status_code) == (200, 200)
        urls = [line for line in download.text.splitlines() if line and not line.startswith("#")]
        assert sorted(urls) == sorted(expected)
        assert sorted(entry["url"] for entry in play.get_json()["entries"]) == sorted(expected)

    check()


def test_download_and_playback_share_show_options(client, db, login):
    login(1)
    db.execute(
        "INSERT INTO show_status (name) VALUES ('draw'), ('partial'), ('full') "
        "ON CONFLICT DO NOTHING"
    )
    show_id = db.execute(
        """INSERT INTO show (year_id, show_type, show_number, status, metadata)
           VALUES (2025, 'sf', 1, 'draw', %s) RETURNING id""",
        (Jsonb({"opening": f"{MEDIA}/opening.mov", "intervals": [f"{MEDIA}/interval.mov"]}),),
    ).fetchone()["id"]
    db.execute(
        "UPDATE year SET host_id = 'US', metadata = %s WHERE id = 2025",
        (Jsonb({"opening": True, "countdown": True}),),
    )
    for position, country in enumerate(("US", "ES", "FR")):
        song_id = db.execute(
            """INSERT INTO song (year_id, country_id, entry_number)
               VALUES (2025, %s, %s) RETURNING id""",
            (country, 2 if country == "US" else 1),
        ).fetchone()["id"]
        db.execute(
            """INSERT INTO song_data (song_id, artist_credit_set_id, title, video_link)
               VALUES (%s, test_artist_credit('Artist'), 'Title', %s)""",
            (song_id, f"{MEDIA}/{country}.mp4"),
        )
        if position:
            db.execute(
                "INSERT INTO song_show (show_id, song_id, running_order) VALUES (%s, %s, %s)",
                (show_id, song_id, position),
            )
        else:
            host_id = song_id
    retired_id = db.execute(
        """INSERT INTO song (year_id, country_id, main_participant)
           VALUES (2025, 'US', false) RETURNING id"""
    ).fetchone()["id"]
    db.execute(
        """INSERT INTO song_data (song_id, artist_credit_set_id, title, video_link)
           VALUES (%s, test_artist_credit('Retired Artist'), 'Retired Song', %s)""",
        (retired_id, f"{MEDIA}/retired.mp4"),
    )
    db.commit()

    @settings(max_examples=24, deadline=None)
    @given(
        postcards=st.booleans(), host=st.one_of(st.none(), st.booleans()),
        intervals=st.booleans(), semifinal=st.integers(1, 4),
        status=st.sampled_from(["draw", "partial", "full"]),
        host_in_lineup=st.booleans(),
    )
    def check(postcards, host, intervals, semifinal, status, host_in_lineup):
        db.execute(
            "UPDATE show SET status = %s, show_number = %s WHERE id = %s",
            (status, semifinal, show_id),
        )
        db.execute("DELETE FROM song_show WHERE show_id = %s AND song_id = %s", (show_id, host_id))
        if host_in_lineup:
            db.execute(
                "INSERT INTO song_show (show_id, song_id, running_order) VALUES (%s, %s, 3)",
                (show_id, host_id),
            )
        db.commit()
        key = f"2025sf{semifinal}"
        include_host = status != "full" or host is True
        has_host = host_in_lineup or (include_host and semifinal % 2 != 0)
        query = {
            name: "on" for name, enabled in
            {"postcards": postcards, "intervals": intervals}.items()
            if enabled
        }
        if host is not None:
            query["host"] = "true" if host else "false"
        response = client.get(f"/playlist/show/{key}.m3u", query_string=query)
        assert response.status_code == 200
        urls = [line for line in response.text.splitlines() if line and not line.startswith('#')]
        assert sorted(url for url in urls if url.endswith(".mp4")) == sorted(
            [f"{MEDIA}/ES.mp4", f"{MEDIA}/FR.mp4"] + ([f"{MEDIA}/US.mp4"] if has_host else [])
        )
        play = client.get(
            f"/year/2025/sf{semifinal}/play", query_string=query,
            headers={"Accept": "application/json"},
        )
        assert play.status_code == 200
        assert [entry["url"] for entry in play.get_json()["entries"]] == urls

    try:
        check()
    finally:
        db.execute("UPDATE year SET metadata = '{}' WHERE id = 2025")
        db.commit()

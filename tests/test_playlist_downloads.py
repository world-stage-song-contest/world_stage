from hypothesis import given, settings
from hypothesis import strategies as st
from psycopg.types.json import Jsonb

MEDIA = "https://media.world-stage.org"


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
            "INSERT INTO song (year_id, country_id) VALUES (2025, %s) RETURNING id", (country,)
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
    db.commit()

    @settings(max_examples=24, deadline=None)
    @given(
        postcards=st.booleans(), host=st.one_of(st.none(), st.booleans()),
        intervals=st.booleans(), semifinal=st.integers(1, 4),
        status=st.sampled_from(["draw", "partial", "full"]),
    )
    def check(postcards, host, intervals, semifinal, status):
        db.execute(
            "UPDATE show SET status = %s, show_number = %s WHERE id = %s",
            (status, semifinal, show_id),
        )
        db.commit()
        key = f"2025sf{semifinal}"
        include_host = status != "full" or host is True
        has_host = include_host and semifinal % 2 != 0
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
        assert urls.count(f"{MEDIA}/US.mp4") == int(has_host)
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

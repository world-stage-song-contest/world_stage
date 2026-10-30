import csv
import io
import json
from unittest.mock import patch

from hypothesis import given, settings
from hypothesis import strategies as st
from psycopg.types.json import Jsonb

MEDIA = "https://media.world-stage.org"


def test_nf_media_settings_are_owned_and_shared_by_show_playback(client, db, login):
    nf_id = db.execute(
        """INSERT INTO national_final (year_id, owner_id, short_name, name)
           VALUES (2025, 2, 'media', 'Media final') RETURNING id"""
    ).fetchone()["id"]
    db.execute(
        "INSERT INTO show (year_id, show_type, national_final_id) VALUES (2025, 'f', %s)",
        (nf_id,),
    )
    song_id = db.execute(
        "INSERT INTO song (year_id, country_id, main_participant) "
        "VALUES (2025, 'US', false) RETURNING id"
    ).fetchone()["id"]
    db.execute(
        """INSERT INTO song_data (song_id, title, artist_credit_set_id, video_link)
           VALUES (%s, 'Candidate', test_artist_credit('Artist'), %s)""",
        (song_id, f"{MEDIA}/candidate.mov"),
    )
    db.execute(
        "INSERT INTO national_final_song (national_final_id, song_id) VALUES (%s, %s)",
        (nf_id, song_id),
    )
    db.execute(
        """INSERT INTO song_show (song_id, show_id, running_order)
           SELECT %s, id, 1 FROM show WHERE national_final_id = %s""",
        (song_id, nf_id),
    )
    original = db.execute("SELECT metadata FROM year WHERE id = 2025").fetchone()["metadata"]
    db.execute(
        "UPDATE year SET metadata = %s WHERE id = 2025",
        (Jsonb({"opening": True, "poster_url": f"{MEDIA}/year.svg"}),),
    )
    db.commit()

    @settings(max_examples=32, deadline=None)
    @given(
        actor=st.sampled_from([1, 2, 3]),
        enabled=st.tuples(st.booleans(), st.booleans()),
        valid=st.booleans(),
        stem=st.text(alphabet="abcdefghijklmnopqrstuvwxyz", min_size=1, max_size=12),
    )
    def check(actor, enabled, valid, stem):
        db.execute(
            "UPDATE national_final SET metadata = %s WHERE id = %s",
            (Jsonb({"other": "keep"}), nf_id),
        )
        db.commit()
        login(actor)
        host = MEDIA if valid else "https://other.example"
        keys = ("logo_url", "opening_url")
        values = {
            key: f"{host}/{stem}-{key}.mov" if use else ""
            for key, use in zip(keys, enabled, strict=True)
        }
        response = client.post(
            "/year/2025/nfs/media/manage", data={"action": "set_media", **values}
        )
        accepted = actor != 3 and (valid or not any(enabled))
        assert response.status_code == (403 if actor == 3 else 302 if accepted else 400)
        stored = client.get(
            "/year/2025/nfs/media", headers={"Accept": "application/json"}
        ).get_json()["nf"]["metadata"]
        expected = {key: value or None for key, value in values.items()} if accepted else {}
        assert stored == {"other": "keep", **expected}
        playback = client.get(
            "/year/2025/media-f/play?postcards=on&full_show=on",
            headers={"Accept": "application/json"},
        ).get_json()["entries"]
        assert playback[0]["url"] == (expected.get("opening_url") or f"{MEDIA}/openings/2025.mov")
        assert all(
            entry["poster"] == (expected.get("logo_url") or f"{MEDIA}/year.svg")
            for entry in playback if not entry["shuffleable"]
        )

    try:
        check()
    finally:
        db.execute("UPDATE year SET metadata = %s WHERE id = 2025", (Jsonb(original),))
        db.commit()


def test_postcards_belong_to_each_candidate_in_each_nf(client, db, login):
    finals = {}
    shows = {}
    for name in ("media", "other"):
        finals[name] = db.execute(
            """INSERT INTO national_final (year_id, owner_id, short_name, name)
               VALUES (2025, 2, %s, %s) RETURNING id""",
            (name, name),
        ).fetchone()["id"]
        shows[f"{name}-f"] = db.execute(
            """INSERT INTO show (year_id, show_type, national_final_id)
               VALUES (2025, 'f', %s) RETURNING id""",
            (finals[name],),
        ).fetchone()["id"]
    shows["f"] = db.execute(
        "INSERT INTO show (year_id, show_type) VALUES (2025, 'f') RETURNING id"
    ).fetchone()["id"]
    songs = []
    for index in range(3):
        song_id = db.execute(
            """INSERT INTO song (year_id, country_id, entry_number, main_participant)
               VALUES (2025, 'US', %s, %s) RETURNING id""",
            (index + 1, index == 0),
        ).fetchone()["id"]
        db.execute(
            """INSERT INTO song_data (song_id, title, artist_credit_set_id, video_link)
               VALUES (%s, 'Candidate', test_artist_credit('Artist'), %s)""",
            (song_id, f"{MEDIA}/candidate-{index}.mov"),
        )
        songs.append(song_id)
    lineups = {"media-f": songs[:2], "other-f": [songs[0], songs[2]], "f": songs[:1]}
    baseline = {}
    for name, lineup in lineups.items():
        for number, song_id in enumerate(lineup, 1):
            db.execute(
                "INSERT INTO song_show (song_id, show_id, running_order) VALUES (%s, %s, %s)",
                (song_id, shows[name], number),
            )
            if name != "f":
                nf_name = name.removesuffix("-f")
                url = f"{MEDIA}/postcards/{nf_name}-{song_id}.mov"
                baseline[nf_name, song_id] = url
                db.execute(
                    """INSERT INTO national_final_song (national_final_id, song_id, postcard_url)
                       VALUES (%s, %s, %s)""",
                    (finals[nf_name], song_id, url),
                )
    db.commit()

    @settings(max_examples=32, deadline=None)
    @given(
        actor=st.sampled_from([1, 2, 3]),
        candidate=st.integers(0, 2),
        mode=st.sampled_from(["video", "manifest", "clear", "invalid"]),
        intervals=st.booleans(),
        stem=st.text(alphabet="abcdefghijklmnopqrstuvwxyz", min_size=1, max_size=12),
    )
    def check(actor, candidate, mode, intervals, stem):
        for (name, song_id), url in baseline.items():
            db.execute(
                """UPDATE national_final_song SET postcard_url = %s
                   WHERE national_final_id = %s AND song_id = %s""",
                (url, finals[name], song_id),
            )
        db.commit()
        host = "https://other.example" if mode == "invalid" else MEDIA
        extension = "json" if mode == "manifest" else "mov"
        value = "" if mode == "clear" else f"{host}/postcards/custom-{stem}.{extension}"
        login(actor)
        response = client.post(
            "/year/2025/nfs/media/manage",
            data={"action": "set_postcard", "song_id": songs[candidate], "postcard_url": value},
        )
        status = 403 if actor == 3 else 400 if mode == "invalid" else 404 if candidate == 2 else 302
        assert response.status_code == status
        expected = dict(baseline)
        if status == 302:
            expected["media", songs[candidate]] = value or None
        for name in finals:
            context = client.get(
                f"/year/2025/nfs/{name}", headers={"Accept": "application/json"}
            ).get_json()
            assert {row["id"]: row["postcard_url"] for row in context["candidates"]} == {
                song_id: url for (nf_name, song_id), url in expected.items() if nf_name == name
            }

        def resolved(url):
            return url.removesuffix(".json") + ".mp4" if url.endswith(".json") else url

        def load_manifest(url, timeout):
            return io.BytesIO(json.dumps({"sources": [{"url": resolved(url)}]}).encode())

        login(1)
        for name, lineup in lineups.items():
            postcards = [
                expected.get((name.removesuffix("-f"), song_id)) or f"{MEDIA}/postcards/us.mov"
                for song_id in lineup
            ]
            player = client.get(
                f"/year/2025/{name}/play",
                query_string={"postcards": "on", "intervals": str(intervals).lower()},
                headers={"Accept": "application/json"},
            )
            assert [row["url"] for row in player.get_json()["entries"]
                    if row["kind"] == "postcard"] == postcards
            with patch("world_stage.utils.playlist_media.urlopen", side_effect=load_manifest):
                download = client.get(
                    f"/playlist/show/2025{name}.m3u",
                    query_string={"postcards": "on", "intervals": str(intervals).lower()},
                )
            assert [line for line in download.text.splitlines()
                    if line and not line.startswith("#") and "/postcards/" in line] == [
                resolved(url) for url in postcards
            ]
            cytube = client.post(
                "/admin/recapdata",
                data={"type": "show", "show": f"2025-{name}", "action": "cytube"},
                headers={"Accept": "application/json"},
            )
            rows = csv.reader(io.StringIO(cytube.get_json()["data"]), delimiter=";")
            assert [url for _label, url in rows if "/postcards/" in url] == postcards

    check()


def test_nf_directory_includes_each_lifecycle_and_year(client, db):
    db.execute(
        """INSERT INTO year (id, special_name, special_short_name)
           VALUES (-2070, 'Directory special', 'directory-special')"""
    )
    db.commit()

    @settings(max_examples=12, deadline=None)
    @given(events=st.lists(st.tuples(
        st.sampled_from([2024, 2025, -2070]),
        st.sampled_from(["draft", "submissions", "voting", "finished", "cancelled"]),
        st.integers(0, 3),
    ), min_size=1, max_size=6))
    def check(events):
        expected = {}
        for index, (year, status, count) in enumerate(events):
            nf_id = db.execute(
                """INSERT INTO national_final (year_id, owner_id, short_name, name, status)
                   VALUES (%s, 2, %s, 'Directory final', %s) RETURNING id""",
                (year, f"directory-{index}", status),
            ).fetchone()["id"]
            db.execute(
                """INSERT INTO show (year_id, show_type, show_number, national_final_id)
                   SELECT %s, 'sf', number, %s FROM generate_series(1, %s) AS number""",
                (year, nf_id, count),
            )
            expected[nf_id] = (year, status, count)
        db.commit()
        try:
            for path, year in (
                ("/year/nfs", None), ("/year/2025/nfs", 2025),
                ("/year/special/directory-special/nfs", -2070),
            ):
                response = client.get(path, headers={"Accept": "application/json"})
                rows = response.get_json()["national_finals"]
                assert {row["id"]: (row["year_id"], row["status"], row["show_count"])
                        for row in rows} == {
                    nf_id: event for nf_id, event in expected.items()
                    if year is None or event[0] == year
                }
        finally:
            db.execute("DELETE FROM show WHERE national_final_id = ANY(%s)", (list(expected),))
            db.execute("DELETE FROM national_final WHERE id = ANY(%s)", (list(expected),))
            db.commit()

    check()

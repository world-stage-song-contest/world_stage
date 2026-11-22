from hypothesis import given, settings
from hypothesis import strategies as st

short_names = st.from_regex(r"[a-z][a-z0-9]{0,19}", fullmatch=True)


def test_created_years_are_new_and_unique(client, db, login):
    login(1)
    existing = {row["id"] for row in db.execute("SELECT id FROM year").fetchall()}

    @settings(max_examples=30, deadline=None)
    @given(special=st.booleans(), year=st.integers(1, 9999), short_name=short_names)
    def check(special, year, short_name):
        if special:
            form = {"kind": "special", "special_name": f"Special {short_name}",
                    "special_short_name": short_name}
        else:
            form = {"kind": "year", "year": str(year)}
        before = db.execute("SELECT min(id) AS low, count(*) FROM year").fetchone()
        taken = db.execute(
            "SELECT 1 FROM year WHERE id = %s OR special_short_name = %s",
            (None if special else year, short_name if special else None),
        ).fetchone()
        response = client.post("/admin/manage/create", data=form)
        after = db.execute("SELECT count(*) FROM year").fetchone()["count"]
        if taken:
            assert response.status_code == 400 and after == before["count"]
            return
        assert response.status_code == 302 and after == before["count"] + 1
        row = db.execute(
            "SELECT id FROM year WHERE " + ("special_short_name = %s" if special else "id = %s"),
            (short_name if special else year,),
        ).fetchone()
        assert row["id"] == (min(before["low"], 0) - 1 if special else year)
        assert client.get(response.location, headers={"Accept": "text/html"}).status_code == 200

    try:
        check()
    finally:
        db.rollback()
        db.execute("DELETE FROM year WHERE NOT (id = ANY(%s))", (list(existing),))
        db.commit()

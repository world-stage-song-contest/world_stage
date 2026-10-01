from pathlib import Path

from hypothesis import given, settings
from hypothesis import strategies as st
from test_api_song import _create_song, _put_song, _result


def test_submission_requires_both_approvals_for_every_auth_method(
    client, db, login, alice_headers
):
    @settings(max_examples=32, deadline=None)
    @given(
        approved=st.booleans(),
        submission_approved=st.booleans(),
        use_token=st.booleans(),
        role=st.sampled_from(["user", "editor", "admin"]),
    )
    def property_test(approved, submission_approved, use_token, role):
        login(2)
        db.execute(
            """UPDATE account
               SET approved = %s, submission_approved = %s, role = %s WHERE id = 2""",
            (approved, submission_approved, role),
        )
        db.commit()
        headers = {"Authorization": "Bearer token-bob"} if use_token else {}
        response = _create_song(client, headers)
        expected = 401 if not approved else (201 if submission_approved else 403)
        assert response.status_code == expected
        if expected == 201:
            client.delete(f"/api/song/{_result(response)['id']}", headers=alice_headers)

    property_test()


def test_admin_approval_changes_revoke_submissions_with_access(client, db, login):
    login(1)

    @given(
        approved=st.booleans(),
        submission_approved=st.booleans(),
        action=st.sampled_from(
            ["approve", "unapprove", "approve_submissions", "unapprove_submissions"]
        ),
    )
    def property_test(approved, submission_approved, action):
        db.execute(
            "UPDATE account SET approved = %s, submission_approved = %s WHERE id = 2",
            (approved, submission_approved),
        )
        db.commit()
        response = client.post("/admin/users", json={"user_id": 2, "action": action})
        assert response.status_code == 200
        actual = db.execute(
            "SELECT approved, submission_approved FROM account WHERE id = 2"
        ).fetchone()
        expected = {"approved": approved, "submission_approved": submission_approved}
        field = "submission_approved" if action.endswith("_submissions") else "approved"
        expected[field] = action.startswith("approve")
        if action == "unapprove":
            expected["submission_approved"] = False
        assert actual == expected

    property_test()


def test_placeholder_claims_and_conversions_require_submission_approval(
    client, db, bob_headers, alice_headers
):
    @settings(deadline=None)
    @given(
        submission_approved=st.booleans(),
        action=st.sampled_from(["claim", "replace", "patch"]),
        false_value=st.sampled_from([False, None, 0, ""]),
    )
    def property_test(submission_approved, action, false_value):
        created = _create_song(
            client, alice_headers, is_placeholder=True,
            submitter_id=3 if action == "claim" else 2,
        )
        assert created.status_code == 201
        song_id = _result(created)["id"]
        db.execute(
            "UPDATE account SET submission_approved = %s WHERE id = 2",
            (submission_approved,),
        )
        db.commit()
        try:
            response = (
                client.patch(
                    f"/api/song/{song_id}", headers=bob_headers,
                    json={"is_placeholder": false_value},
                )
                if action == "patch"
                else _put_song(client, bob_headers, song_id, is_placeholder=false_value)
            )
            assert response.status_code == (200 if submission_approved else 403)
            actual = _result(client.get(f"/api/song/{song_id}"))
            assert actual["is_placeholder"] is (not submission_approved)
            assert actual["submitter_id"] == (
                3 if action == "claim" and not submission_approved else 2
            )
        finally:
            client.delete(f"/api/song/{song_id}", headers=alice_headers)

    property_test()


def test_migration_preserves_existing_access_and_new_accounts_start_unapproved(db):
    migration = (
        Path(__file__).parents[1] / "world_stage" / "migrations"
        / "20261001120000_split_account_approvals.sql"
    ).read_text()

    @settings(max_examples=12, deadline=None)
    @given(approvals=st.lists(st.one_of(st.booleans(), st.none()), min_size=1, max_size=30))
    def property_test(approvals):
        db.execute("CREATE TEMP TABLE account (id integer, approved boolean DEFAULT false)")
        with db.cursor() as cursor:
            cursor.executemany(
                "INSERT INTO account (id, approved) VALUES (%s, %s)", enumerate(approvals)
            )
        db.commit()
        try:
            db.execute(migration)
            rows = db.execute(
                "SELECT approved, submission_approved FROM account ORDER BY id"
            ).fetchall()
            assert rows == [
                {"approved": approved, "submission_approved": approved is True}
                for approved in approvals
            ]
            new_account = db.execute(
                "INSERT INTO account DEFAULT VALUES RETURNING approved, submission_approved"
            ).fetchone()
            assert new_account == {"approved": False, "submission_approved": False}
        finally:
            db.rollback()
            db.execute("DROP TABLE pg_temp.account")
            db.commit()

    property_test()

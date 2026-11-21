from flask import request

from ...db import get_db
from ...messaging import has_unread_admin_messages
from ...utils import (
    UserPermissions,
    render_template,
    with_auth,
)
from .common import bp


@bp.get("/")
@with_auth
def index(user: tuple[int, str] | None, permissions: UserPermissions):
    assert user is not None and permissions.can_view_restricted
    return render_template(
        "admin/index.html",
        has_unread_admin_messages=has_unread_admin_messages(user[0]),
    )

@bp.get("/fuckupdb")
def fuckup_db():
    return render_template("admin/fuckupdb.html")


@bp.get("/users")
def users():
    db = get_db()
    cursor = db.cursor()

    cursor.execute("""
        SELECT id, username, approved, submission_approved, role
        FROM account
        ORDER BY id
    """)
    users = cursor.fetchall()

    return render_template("admin/users.html", users=users)


@bp.post("/users")
def users_post():
    body = request.get_json()
    if not body:
        return render_template("error.html", error="Empty request body"), 400

    db = get_db()
    cursor = db.cursor()

    user_id = body.get("user_id")
    action = body.get("action")

    if not user_id or not action:
        return render_template("error.html", error="User ID and action must be provided"), 400

    if action == "approve":
        cursor.execute(
            """
            UPDATE account
            SET approved = true
            WHERE id = %s
        """,
            (user_id,),
        )
    elif action == "unapprove":
        cursor.execute(
            """
            UPDATE account
            SET approved = false, submission_approved = false
            WHERE id = %s
        """,
            (user_id,),
        )
    elif action in {"approve_submissions", "unapprove_submissions"}:
        cursor.execute(
            "UPDATE account SET submission_approved = %s WHERE id = %s",
            (action == "approve_submissions", user_id),
        )
    elif action == "annul_password":
        cursor.execute(
            """
            UPDATE account
            SET password = NULL, salt = NULL
            WHERE id = %s
        """,
            (user_id,),
        )
    else:
        return render_template("error.html", error=f"Unknown action '{action}'"), 400

    db.commit()

    return {"status": "success"}, 200

@bp.get("/predictions")
def predictions_index():
    db = get_db()
    cursor = db.cursor()

    cursor.execute("""
        SELECT show.id, show.show_name, show.short_name, show.year_id AS year,
               year.special_name, year.special_short_name,
               COUNT(prediction_set.id) AS prediction_count
        FROM show
        JOIN show_types ON show_types.id = show.show_type
        LEFT JOIN year ON year.id = show.year_id
        LEFT JOIN prediction_set ON prediction_set.show_id = show.id
        WHERE show.show_type <> 'ws250'
        GROUP BY show.id, show.show_name, show.short_name, show.year_id,
                 year.special_name, year.special_short_name, show_types.sort_order
        ORDER BY show.year_id DESC, show_types.sort_order,
                 show.show_number NULLS FIRST, show.id
    """)
    shows = cursor.fetchall()

    return render_template("admin/predictions_index.html", shows=shows)

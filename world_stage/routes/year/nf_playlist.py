from flask import Response

from ...db import get_db
from ...utils import UserPermissions, render_template, with_auth
from .common import bp, resolve_special
from .nfs import _can_manage, _national_final


def _export_playlist(
    year_id: int, nf_short_name: str, show_id: int, user, permissions: UserPermissions
):
    from ..admin.recap import BadRecapRequestError, get_cytube_playlist_for_show

    nf = _national_final(year_id, nf_short_name)
    if not nf:
        return render_template("error.html", error="National final not found"), 404
    if not (_can_manage(nf, user, permissions) or permissions.can_edit):
        return render_template("error.html", error="Not authorized"), 403
    show = get_db().execute(
        "SELECT id FROM show WHERE id = %s AND national_final_id = %s",
        (show_id, nf["id"]),
    ).fetchone()
    if not show:
        return render_template("error.html", error="Show not found"), 404
    try:
        playlist = get_cytube_playlist_for_show(show["id"])
    except BadRecapRequestError as exc:
        return render_template("error.html", error=str(exc)), 400
    return Response(playlist, mimetype="text/plain")


@bp.get("/<int:year>/nfs/<nf_short_name>/shows/<int:show_id>/playlist")
@with_auth
def nf_playlist(
    year: int, nf_short_name: str, show_id: int, user, permissions: UserPermissions
):
    return _export_playlist(year, nf_short_name, show_id, user, permissions)


@bp.get("/special/<short_name>/nfs/<nf_short_name>/shows/<int:show_id>/playlist")
@with_auth
def special_nf_playlist(
    short_name: str, nf_short_name: str, show_id: int, user, permissions: UserPermissions
):
    special = resolve_special(short_name)
    if not special:
        return render_template("error.html", error="Special not found"), 404
    return _export_playlist(special["id"], nf_short_name, show_id, user, permissions)

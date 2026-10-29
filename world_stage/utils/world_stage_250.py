from ..db import get_db
from .songs import get_cached_show_results


def get_events_results(
    event_ids: list[int], *, include_ballots: bool = True
) -> dict[int, dict]:
    if not event_ids:
        return {}
    cursor = get_db().cursor()
    cursor.execute(
        """
        SELECT event.id, event.show_name AS name, event.year_id, event.date,
               COALESCE(event.voting_opens <= CURRENT_TIMESTAMP AND
                   (event.voting_closes IS NULL OR event.voting_closes >= CURRENT_TIMESTAMP),
                   false) AS voting_open,
               system.id AS point_system_id, system.kind, system.metadata, system.max_score,
               (SELECT COUNT(*) FROM vote_set
                WHERE show_id = event.id AND result_mode = 'official') AS voter_count
        FROM show AS event
        JOIN point_system AS system ON system.id = event.point_system_id
        WHERE event.id = ANY(%s) AND event.show_type = 'ws250'
        """,
        (event_ids,),
    )
    results = {
        row["id"]: {
            "event": {key: row[key] for key in ("id", "name", "year_id", "date", "voting_open")},
            "point_system": {
                "id": row["point_system_id"],
                "kind": row["kind"],
                "metadata": row["metadata"],
                "max_score": row["max_score"],
            },
            "songs": [],
            "voter_count": row["voter_count"],
            "voters": [],
            "scores": {},
        }
        for row in cursor.fetchall()
    }
    if not results:
        return {}

    cached_results = get_cached_show_results(list(results))
    for event_id, result in results.items():
        result["songs"] = cached_results[event_id]
        points = set(result["point_system"]["metadata"].get("points", []))
        for song in result["songs"]:
            if song.vote_data:
                points.update(song.vote_data.pts)
        result["points"] = sorted(points, reverse=True)
    if not include_ballots:
        return results

    cursor.execute(
        """
        SELECT ballot.show_id AS event_id, ballot.voter_id, account.username,
               ballot.country_id AS code, country.name AS country,
               vote.song_id, vote.score
        FROM vote_set AS ballot
        JOIN account ON account.id = ballot.voter_id
        LEFT JOIN country ON country.id = ballot.country_id
        LEFT JOIN vote AS vote ON vote.vote_set_id = ballot.id
        WHERE ballot.show_id = ANY(%s) AND ballot.result_mode = 'official'
        ORDER BY ballot.show_id, ballot.created_at, ballot.id, vote.song_id
        """,
        (list(results),),
    )
    voter_ids: dict[int, set[int]] = {event_id: set() for event_id in results}
    for row in cursor.fetchall():
        event_id = row["event_id"]
        result = results[event_id]
        voter_id = row["voter_id"]
        if voter_id not in voter_ids[event_id]:
            voter_ids[event_id].add(voter_id)
            result["voters"].append({
                "id": voter_id,
                "username": row["username"],
                "code": row["code"],
                "country": row["country"],
            })
        if row["song_id"] is not None:
            song_id, score = row["song_id"], row["score"]
            result["scores"][(voter_id, song_id)] = score

    return results


def get_event_results(event_id: int, *, include_ballots: bool = True) -> dict | None:
    return get_events_results([event_id], include_ballots=include_ballots).get(event_id)

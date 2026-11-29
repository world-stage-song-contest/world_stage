from urllib.parse import urlsplit


def _http_url(value: object):
    if not isinstance(value, str) or any(c.isspace() for c in value):
        return None
    try:
        url = urlsplit(value)
    except ValueError:
        return None
    return url if url.scheme in ("http", "https") and url.hostname else None


def is_media_url(value: object) -> bool:
    url = _http_url(value)
    return url is not None and url.netloc.lower() == "media.world-stage.org"


def validate_metadata(metadata: object, *, year: bool = False) -> str | None:
    if not isinstance(metadata, dict):
        return "Metadata must be a JSON object."
    if year:
        for key in ("opening", "countdown"):
            if key in metadata and not isinstance(metadata[key], bool):
                return f"{key} must be a boolean."
        poster = metadata.get("poster_url")
        if poster is not None and poster != "" and _http_url(poster) is None:
            return "Video cover URL must be an HTTP or HTTPS URL or null."
    else:
        if metadata.get("opening") is not None and not is_media_url(metadata["opening"]):
            return "Opening must be a media.world-stage.org URL or null."
        if "intervals" in metadata:
            intervals = metadata["intervals"]
            if not isinstance(intervals, list) or not all(map(is_media_url, intervals)):
                return "Intervals must be an array of media.world-stage.org URLs."
    return None


def interval_chunks(intervals: list[str]) -> list[list[str]]:
    size, extra = divmod(len(intervals), 3)
    chunks = []
    start = 0
    for index in range(3):
        end = start + size + (index < extra)
        chunks.append(intervals[start:end])
        start = end
    return chunks


def validate_national_final_media(metadata: dict) -> str | None:
    for key, label in (
        ("logo_url", "Logo"), ("opening_url", "Opening"),
    ):
        value = metadata.get(key)
        if value is not None and value != "" and not is_media_url(value):
            return f"{label} must be a media.world-stage.org URL or empty."
    return None


def get_show_poster(cursor, show_id: int) -> str:
    cursor.execute(
        """SELECT COALESCE(NULLIF(nf.metadata ->> 'logo_url', ''),
                           year.metadata ->> 'poster_url', '') AS poster_url
           FROM show
           JOIN year ON year.id = show.year_id
           LEFT JOIN national_final AS nf ON nf.id = show.national_final_id
           WHERE show.id = %s""",
        (show_id,),
    )
    return cursor.fetchone()["poster_url"]


def _get_opening_act_country(cursor, year: int, short_name: str) -> str | None:
    cursor.execute(
        """SELECT short_name FROM show
           WHERE year_id = %s AND national_final_id IS NULL
           ORDER BY show_number DESC NULLS LAST""",
        (year,),
    )
    names = [row["short_name"] for row in cursor.fetchall()]
    semifinals = [name for name in names if name.startswith("sf")]
    if short_name == "f":
        placement = 1
    elif short_name == "sc":
        placement = 2
    elif short_name in semifinals:
        placement = semifinals.index(short_name) + 2 + ("sc" in names)
    else:
        return None

    cursor.execute(
        """
        SELECT LOWER(country_id) AS cc
        FROM country_year_results
        WHERE year_id = %s AND place = %s
        """,
        (year - 1, placement),
    )
    row = cursor.fetchone()
    return row["cc"] if row else None


def get_show_segments(cursor, show_id: int) -> tuple[list[dict], list[dict]]:
    cursor.execute(
        """SELECT show.year_id, year.special_name, show.metadata, year.metadata AS year_metadata,
                  COALESCE(nf.metadata, '{}'::jsonb) AS national_final_metadata,
                  COALESCE(nf.short_name || '-', '') || show.short_name AS short_name
           FROM show
           JOIN year ON year.id = show.year_id
           LEFT JOIN national_final AS nf ON nf.id = show.national_final_id
           WHERE show.id = %s""",
        (show_id,),
    )
    show = cursor.fetchone()
    if not show:
        return [], []
    year = show["year_id"]
    short_name = show["short_name"]
    metadata = show["metadata"]
    year_metadata = show["year_metadata"]
    national_final_metadata = show["national_final_metadata"]
    media = "https://media.world-stage.org"
    poster = national_final_metadata.get("logo_url") or year_metadata.get("poster_url") or ""

    def entry(kind: str, title: str, url: str) -> dict:
        return {
            "kind": kind, "title": title, "url": url, "shuffleable": False,
            "cc": "", "country": "", "artist": "", "poster": poster, "vtt": None,
        }

    opening_url = national_final_metadata.get("opening_url") or (
        f"{media}/openings/{abs(year):04d}.mov" if year_metadata.get("opening") is True
        else f"{media}/openings/ws_opening.json"
    )
    event_name = show["special_name"] or f"WS {year}"
    intro = [entry("opening", f"{event_name} Opening", opening_url)]
    opening_act = metadata.get("opening")
    if not opening_act and year >= 0:
        country = _get_opening_act_country(cursor, year, short_name)
        if country:
            opening_act = f"{media}/ws{year - 1}{country}.json"
    if opening_act:
        intro.append(entry("opening", "Opening act", opening_act))

    countdown = (
        f"{media}/countdown/{abs(year):04d}.mov" if year_metadata.get("countdown") is True
        else f"{media}/countdown/countdown_with_sound.json"
    )
    outro = [entry("announcement", "Voting announcement", f"{media}/silence/silence.mov")]
    breaks = [
        entry("recap", "Recap 1", f"{media}/recaps/{abs(year):04d}{short_name}.mov"),
        entry("recap", "Recap 2", f"{media}/recaps/{abs(year):04d}{short_name}s.mov"),
        entry("countdown", "Countdown", countdown),
    ]
    interval_number = 0
    for segment, chunk in zip(breaks, interval_chunks(metadata.get("intervals", [])), strict=True):
        outro.append(segment)
        for url in chunk:
            interval_number += 1
            outro.append(entry("interval", f"Interval act {interval_number}", url))
    return intro, outro

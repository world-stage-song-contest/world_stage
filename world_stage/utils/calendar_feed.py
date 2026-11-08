from collections.abc import Iterable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

CATEGORIES = ("main", "special", "national-final", "other")
DEFAULT_CATEGORIES = ("main", "special", "other")
CATEGORY_LABELS = {
    "main": "Main shows",
    "special": "Specials",
    "national-final": "National finals",
    "other": "Other",
}
SHOW_DURATION = timedelta(hours=2)
MAX_LINE_OCTETS = 75


@dataclass(frozen=True)
class CalendarEvent:
    uid: str
    summary: str
    start: datetime
    url: str


def show_category(year_id: int | None, show_type: str, national_final_id: int | None) -> str:
    if national_final_id is not None:
        return "national-final"
    if show_type == "ws250" or year_id is None:
        return "other"
    return "special" if year_id < 0 else "main"


def selected_categories(chosen: Iterable[str] | None) -> tuple[str, ...]:
    """Return the chosen categories in canonical order, or the defaults for ``None``."""
    if chosen is None:
        return DEFAULT_CATEGORIES
    chosen = set(chosen)
    return tuple(category for category in CATEGORIES if category in chosen)


def _escape(value: str) -> str:
    return (
        value.replace("\\", "\\\\")
        .replace(";", "\\;")
        .replace(",", "\\,")
        .replace("\r\n", "\\n")
        .replace("\r", "\\n")
        .replace("\n", "\\n")
    )


def _fold(line: str) -> str:
    """Split a content line so no physical line exceeds 75 octets (RFC 5545, 3.1)."""
    parts = []
    current = ""
    limit = MAX_LINE_OCTETS
    for char in line:
        if len((current + char).encode()) > limit:
            parts.append(current)
            current = char
            limit = MAX_LINE_OCTETS - 1
        else:
            current += char
    parts.append(current)
    return "\r\n ".join(parts)


def _timestamp(value: datetime) -> str:
    return value.astimezone(UTC).strftime("%Y%m%dT%H%M%SZ")


def build_calendar(name: str, events: Iterable[CalendarEvent], now: datetime) -> str:
    lines = [
        "BEGIN:VCALENDAR",
        "VERSION:2.0",
        "PRODID:-//World Stage//Calendar//EN",
        "CALSCALE:GREGORIAN",
        "METHOD:PUBLISH",
        f"X-WR-CALNAME:{_escape(name)}",
    ]
    for event in events:
        lines += [
            "BEGIN:VEVENT",
            f"UID:{_escape(event.uid)}",
            f"DTSTAMP:{_timestamp(now)}",
            f"DTSTART:{_timestamp(event.start)}",
            f"DTEND:{_timestamp(event.start + SHOW_DURATION)}",
            f"SUMMARY:{_escape(event.summary)}",
            f"URL:{event.url}",
            "END:VEVENT",
        ]
    lines.append("END:VCALENDAR")
    return "".join(f"{_fold(line)}\r\n" for line in lines)

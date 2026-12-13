"""Parsing and checking what Claude sends, with messages it can act on."""

import re
from datetime import date

from workout_planner.errors import PlannerError

WEEKDAYS = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")
_TIME = re.compile(r"^(\d{1,2}):(\d{2})$")


def parse_date(value: str | None, today: date, field: str = "date") -> date:
    if value is None or value == "":
        return today
    try:
        return date.fromisoformat(value.strip())
    except ValueError:
        raise PlannerError(f"{field} must be a date like 2026-12-14, not {value!r}.") from None


def parse_time(value: str, field: str = "time") -> int:
    """Minutes after midnight from 24-hour HH:MM."""
    match = _TIME.match(value.strip()) if isinstance(value, str) else None
    if not match or int(match[1]) > 23 or int(match[2]) > 59:
        raise PlannerError(f"{field} must be a 24-hour time like 07:30 or 18:45, not {value!r}.")
    return int(match[1]) * 60 + int(match[2])


def format_time(minutes: int) -> str:
    return f"{minutes // 60:02d}:{minutes % 60:02d}"


def parse_weekdays(values: list[str]) -> list[int]:
    """Weekday numbers (Monday = 0) from names, short names, 'weekdays', 'weekend' or 'daily'."""
    days: set[int] = set()
    for value in values:
        word = value.strip().lower()
        if word in ("weekdays", "workdays"):
            days.update(range(5))
        elif word in ("weekend", "weekends"):
            days.update((5, 6))
        elif word in ("daily", "every day", "everyday", "all"):
            days.update(range(7))
        else:
            matches = [i for i, name in enumerate(WEEKDAYS) if len(word) >= 3 and name.startswith(word)]
            if len(matches) != 1:
                raise PlannerError(
                    f"Unknown weekday {value!r}. Use names like 'mon' or 'monday', 'weekdays', 'weekend' or 'daily'."
                )
            days.add(matches[0])
    if not days:
        raise PlannerError("Name at least one weekday.")
    return sorted(days)


def clean_text(value: str | None, field: str, max_length: int = 500, required: bool = False) -> str | None:
    text = value.strip() if isinstance(value, str) else None
    if not text:
        if required:
            raise PlannerError(f"{field} can't be empty.")
        return None
    if len(text) > max_length:
        raise PlannerError(f"{field} is too long ({len(text)} characters, the limit is {max_length}).")
    return text


def check_range(value: int | None, field: str, low: int, high: int) -> int | None:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= high:
        raise PlannerError(f"{field} must be a whole number from {low} to {high}.")
    return value


def check_url(value: str | None) -> str | None:
    url = clean_text(value, "video_url", 1000)
    if url and not url.startswith("https://"):
        raise PlannerError("video_url must be an https:// link.")
    return url


def slugify(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", name.lower()).strip("_")

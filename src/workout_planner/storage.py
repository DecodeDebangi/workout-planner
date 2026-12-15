"""Everything that reads or writes the database, and the rules plans must follow."""

import json
import sqlite3
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import date, datetime, timedelta
from typing import Any

from workout_planner.calendar import Calendar
from workout_planner.config import Settings
from workout_planner.db import connect, migrate, transaction
from workout_planner.errors import PlannerError
from workout_planner.library import KINDS, TAGS, load_library
from workout_planner.nudges import STYLES, pick_line
from workout_planner.recovery import PREP_TIME, RecoveryMixin
from workout_planner.validation import (
    WEEKDAYS,
    check_range,
    check_url,
    clean_text,
    format_time,
    parse_date,
    parse_time,
    parse_weekdays,
    slugify,
)

REHAB_STATUSES = ("proposed", "approved", "paused", "stopped")
SESSION_STATUSES = ("planned", "done", "partial", "skipped")
SWELLING = ("none", "mild", "moderate", "severe")
SETTING_KEYS = ("day_start", "day_end", "min_slot_minutes", "planning_notes")
CALENDAR_FRESH = timedelta(minutes=15)
STATUS_MARK = {"planned": "", "done": "✓ ", "partial": "◐ ", "skipped": "✗ "}


def _json_list(text: str) -> list:
    return json.loads(text) if text else []


def _dose(exercise: dict[str, Any]) -> str:
    sets, reps, load = exercise.get("sets"), exercise.get("reps"), exercise.get("load")
    text = f"{sets}×{reps}" if sets and reps else reps or (f"{sets} sets" if sets else "")
    if load:
        text = f"{text} @ {load}".strip()
    return f" — {text}" if text else ""


def _weekday_name(day: date) -> str:
    return WEEKDAYS[day.weekday()].capitalize()


class Storage(RecoveryMixin):
    def __init__(
        self, settings: Settings, now: Callable[[], datetime] = datetime.now, calendar: Calendar | None = None
    ) -> None:
        self.settings = settings
        self._now = now
        self.calendar = calendar
        migrate(settings.db_path, settings.local_backup_dir)
        self._load_library()

    # -- plumbing ---------------------------------------------------------------------------

    @contextmanager
    def _db(self) -> Iterator[sqlite3.Connection]:
        conn = connect(self.settings.db_path)
        try:
            yield conn
        finally:
            conn.close()

    def today(self) -> date:
        return self._now().date()

    def _load_library(self) -> None:
        """Add library exercises that aren't there yet. Never overwrites the user's edits."""
        with self._db() as conn:
            if conn.execute("SELECT 1 FROM exercises WHERE source = 'library' LIMIT 1").fetchone():
                return
            with transaction(conn):
                conn.executemany(
                    "INSERT OR IGNORE INTO exercises (id, name, kind, source, muscles, equipment, level,"
                    " instructions, images, tags) VALUES (:id, :name, :kind, 'library', :muscles,"
                    " :equipment, :level, :instructions, :images, :tags)",
                    load_library(),
                )

    def _settings(self, conn: sqlite3.Connection) -> dict[str, str]:
        return {row["key"]: row["value"] for row in conn.execute("SELECT key, value FROM settings")}

    # -- availability -----------------------------------------------------------------------

    def get_availability(self) -> dict[str, Any]:
        today = self.today()
        with self._db() as conn:
            settings = self._settings(conn)
            weekly: dict[str, list] = {name.capitalize(): [] for name in WEEKDAYS}
            for row in conn.execute(
                "SELECT * FROM busy_blocks WHERE weekday IS NOT NULL ORDER BY weekday, start_time"
            ):
                weekly[WEEKDAYS[row["weekday"]].capitalize()].append(self._block(row))
            one_off = [
                {**self._block(row), "date": row["on_date"]}
                for row in conn.execute(
                    "SELECT * FROM busy_blocks WHERE on_date >= ? ORDER BY on_date, start_time",
                    (today.isoformat(),),
                )
            ]
            skips = [
                dict(row)
                for row in conn.execute(
                    "SELECT s.block_id, s.on_date AS date, b.label, s.note FROM block_skips s"
                    " JOIN busy_blocks b ON b.id = s.block_id WHERE s.on_date >= ? ORDER BY s.on_date",
                    (today.isoformat(),),
                )
            ]
        return {
            "day_start": settings["day_start"],
            "day_end": settings["day_end"],
            "min_slot_minutes": int(settings["min_slot_minutes"]),
            "planning_notes": settings["planning_notes"] or None,
            "weekly_busy": weekly,
            "upcoming_one_off_busy": one_off,
            "upcoming_skipped_blocks": skips,
            "set_up": any(weekly.values()),
        }

    @staticmethod
    def _block(row: sqlite3.Row) -> dict[str, Any]:
        block = {"id": row["id"], "label": row["label"], "start": row["start_time"], "end": row["end_time"]}
        if row["buffer_minutes"]:
            block["buffer_minutes"] = row["buffer_minutes"]
        return block

    def set_availability(
        self,
        day_start: str | None = None,
        day_end: str | None = None,
        min_slot_minutes: int | None = None,
        planning_notes: str | None = None,
    ) -> dict[str, Any]:
        with self._db() as conn:
            current = self._settings(conn)
            start = format_time(parse_time(day_start, "day_start")) if day_start else current["day_start"]
            end = format_time(parse_time(day_end, "day_end")) if day_end else current["day_end"]
            if parse_time(start) >= parse_time(end):
                raise PlannerError(f"day_start ({start}) must be before day_end ({end}).")
            updates = {"day_start": start, "day_end": end}
            if min_slot_minutes is not None:
                updates["min_slot_minutes"] = str(check_range(min_slot_minutes, "min_slot_minutes", 5, 240))
            if planning_notes is not None:
                updates["planning_notes"] = clean_text(planning_notes, "planning_notes", 2000) or ""
            with transaction(conn):
                conn.executemany(
                    "UPDATE settings SET value = ? WHERE key = ?", [(v, k) for k, v in updates.items()]
                )
        return self.get_availability()

    def add_busy_block(
        self,
        label: str,
        start_time: str,
        end_time: str,
        weekdays: list[str] | None = None,
        on_date: str | None = None,
        buffer_minutes: int = 0,
    ) -> dict[str, Any]:
        label = clean_text(label, "label", 80, required=True)
        start, end = parse_time(start_time, "start_time"), parse_time(end_time, "end_time")
        if start >= end:
            raise PlannerError("start_time must be before end_time. Blocks can't cross midnight.")
        check_range(buffer_minutes, "buffer_minutes", 0, 240)
        if bool(weekdays) == bool(on_date):
            raise PlannerError("Give either weekdays (repeats every week) or on_date (one day), not both.")
        rows: list[tuple] = []
        if weekdays:
            rows = [(label, day, None) for day in parse_weekdays(weekdays)]
        else:
            rows = [(label, None, parse_date(on_date, self.today(), "on_date").isoformat())]
        with self._db() as conn, transaction(conn):
            ids = [
                conn.execute(
                    "INSERT INTO busy_blocks (label, weekday, on_date, start_time, end_time, buffer_minutes)"
                    " VALUES (?, ?, ?, ?, ?, ?)",
                    (*row, format_time(start), format_time(end), buffer_minutes),
                ).lastrowid
                for row in rows
            ]
        return {"added_block_ids": ids, "availability": self.get_availability()}

    def remove_busy_block(self, block_id: int, on_date: str | None = None, note: str | None = None) -> dict:
        with self._db() as conn:
            block = conn.execute("SELECT * FROM busy_blocks WHERE id = ?", (block_id,)).fetchone()
            if not block:
                raise PlannerError(f"No busy block {block_id}. See get_availability for ids.")
            with transaction(conn):
                if on_date and block["weekday"] is not None:
                    day = parse_date(on_date, self.today(), "on_date")
                    if day.weekday() != block["weekday"]:
                        raise PlannerError(
                            f"Block {block_id} ({block['label']}) is on {WEEKDAYS[block['weekday']]}s, "
                            f"but {day} is a {_weekday_name(day)}."
                        )
                    conn.execute(
                        "INSERT OR REPLACE INTO block_skips (block_id, on_date, note) VALUES (?, ?, ?)",
                        (block_id, day.isoformat(), clean_text(note, "note", 200)),
                    )
                    result = f"{block['label']} won't apply on {day}."
                else:
                    conn.execute("DELETE FROM busy_blocks WHERE id = ?", (block_id,))
                    result = f"Removed {block['label']}."
        return {"result": result, "availability": self.get_availability()}

    def _busy_on(self, conn: sqlite3.Connection, day: date) -> list[dict[str, Any]]:
        rows = conn.execute(
            "SELECT * FROM busy_blocks b WHERE (b.weekday = ? OR b.on_date = ?)"
            " AND NOT EXISTS (SELECT 1 FROM block_skips s WHERE s.block_id = b.id AND s.on_date = ?)"
            " ORDER BY start_time",
            (day.weekday(), day.isoformat(), day.isoformat()),
        )
        busy = [
            {
                "label": row["label"],
                "start": parse_time(row["start_time"]) - row["buffer_minutes"],
                "end": parse_time(row["end_time"]) + row["buffer_minutes"],
            }
            for row in rows
        ]
        busy += [
            {
                "label": f"{row['title']} ({row['calendar']} calendar)",
                "start": parse_time(row["start_time"]),
                "end": parse_time(row["end_time"]),
            }
            for row in conn.execute(
                "SELECT * FROM calendar_busy WHERE on_date = ? ORDER BY start_time", (day.isoformat(),)
            )
        ]
        return sorted(busy, key=lambda block: block["start"])

    def _sessions_on(self, conn: sqlite3.Connection, day: date, exclude_id: int | None = None) -> list[dict]:
        rows = conn.execute(
            "SELECT id, title, start_time, duration_minutes FROM sessions"
            " WHERE on_date = ? AND status != 'skipped' AND id IS NOT ?",
            (day.isoformat(), exclude_id),
        )
        return [
            {
                "label": f"session {row['id']}: {row['title']}",
                "start": parse_time(row["start_time"]),
                "end": parse_time(row["start_time"]) + row["duration_minutes"],
            }
            for row in rows
        ]

    def free_slots(self, start_date: str | None = None, days: int = 7, min_minutes: int | None = None) -> dict:
        first = parse_date(start_date, self.today(), "start_date")
        check_range(days, "days", 1, 31)
        now = self._now()
        warning = self._refresh_busy(max(first, now.date()), first + timedelta(days=days - 1))
        result = []
        with self._db() as conn:
            settings = self._settings(conn)
            minimum = check_range(min_minutes, "min_minutes", 5, 300) or int(settings["min_slot_minutes"])
            day_start, day_end = parse_time(settings["day_start"]), parse_time(settings["day_end"])
            for offset in range(days):
                day = first + timedelta(days=offset)
                if day < now.date():
                    continue
                opens = day_start
                if day == now.date():
                    # Nothing in the past; round up to the next quarter hour.
                    opens = max(opens, -(-(now.hour * 60 + now.minute) // 15) * 15)
                taken = sorted(self._busy_on(conn, day) + self._sessions_on(conn, day), key=lambda b: b["start"])
                slots, cursor = [], opens
                for block in taken:
                    if block["start"] - cursor >= minimum:
                        slots.append((cursor, block["start"]))
                    cursor = max(cursor, block["end"])
                if day_end - cursor >= minimum:
                    slots.append((cursor, day_end))
                result.append({
                    "date": day.isoformat(),
                    "weekday": _weekday_name(day),
                    "free": [
                        {"start": format_time(a), "end": format_time(min(b, day_end)), "minutes": min(b, day_end) - a}
                        for a, b in slots
                        if min(b, day_end) - a >= minimum
                    ],
                })
        return self._with_warnings(
            {"min_minutes": minimum, "days": result, "note": "Busy blocks include their buffers."}, warning
        )

    @staticmethod
    def _with_warnings(result: dict[str, Any], *warnings: str | None) -> dict[str, Any]:
        found = [warning for warning in warnings if warning]
        if found:
            result["calendar_warnings"] = found
        return result

    # -- Mac Calendar -----------------------------------------------------------------------

    def _calendar_config(self, conn: sqlite3.Connection) -> dict[str, Any]:
        settings = self._settings(conn)
        return {
            "read": json.loads(settings["calendar_read"]),
            "write": settings["calendar_write"] == "1",
            "alert_minutes": int(settings["calendar_alert_minutes"]),
            "reminder_style": settings["reminder_style"],
            "reminder_lines": json.loads(settings["reminder_lines"]),
            "workout_calendar_id": settings["workout_calendar_id"] or None,
        }

    def _refresh_busy(self, first: date, last: date, force: bool = False) -> str | None:
        """Re-read busy times for days not read in the last 15 minutes. Returns a warning rather than failing."""
        if self.calendar is None or last < first:
            return None
        with self._db() as conn:
            config = self._calendar_config(conn)
            if not config["read"]:
                return None
            days = [first + timedelta(days=n) for n in range((last - first).days + 1)]
            if not force:
                fresh = {
                    row[0] for row in conn.execute(
                        "SELECT on_date FROM calendar_synced_days WHERE on_date BETWEEN ? AND ? AND synced_at >= ?",
                        (first.isoformat(), last.isoformat(), (self._now() - CALENDAR_FRESH).isoformat()),
                    )
                }
                days = [day for day in days if day.isoformat() not in fresh]
                if not days:
                    return None
        first, last = days[0], days[-1]
        try:
            events = self.calendar.events(
                [entry["id"] for entry in config["read"]],
                f"{first.isoformat()}T00:00",
                f"{(last + timedelta(days=1)).isoformat()}T00:00",
            )
        except PlannerError as error:
            return f"Couldn't read the calendar, so recent meetings may be missing: {error}"
        rows = []
        for event in events:
            if event.get("all_day") or event.get("free") or event.get("declined"):
                continue
            start, end = datetime.fromisoformat(event["start"]), datetime.fromisoformat(event["end"])
            day = max(start.date(), first)
            while day <= min(end.date(), last):
                opens = start.hour * 60 + start.minute if start.date() == day else 0
                closes = end.hour * 60 + end.minute if end.date() == day else 24 * 60 - 1
                if closes > opens:
                    rows.append((day.isoformat(), format_time(opens), format_time(closes),
                                 (event.get("title") or "Busy")[:120], event.get("calendar") or "Calendar"))
                day += timedelta(days=1)
        stamp = self._now().isoformat()
        with self._db() as conn, transaction(conn):
            conn.execute(
                "DELETE FROM calendar_busy WHERE on_date BETWEEN ? AND ?", (first.isoformat(), last.isoformat())
            )
            conn.executemany(
                "INSERT INTO calendar_busy (on_date, start_time, end_time, title, calendar) VALUES (?, ?, ?, ?, ?)",
                rows,
            )
            conn.executemany(
                "INSERT OR REPLACE INTO calendar_synced_days (on_date, synced_at) VALUES (?, ?)",
                [((first + timedelta(days=n)).isoformat(), stamp) for n in range((last - first).days + 1)],
            )
        return None

    def _push_calendar(self) -> str | None:
        """Write pending sessions to the Workouts calendar. Returns a warning rather than failing."""
        if self.calendar is None:
            return None
        with self._db() as conn:
            config = self._calendar_config(conn)
            if not config["write"]:
                return None
            deletes = [row[0] for row in conn.execute("SELECT event_id FROM calendar_deletions")]
            now = self._now()
            upserts = []
            for row in conn.execute("SELECT * FROM sessions WHERE calendar_pending = 1"):
                session = self._session(conn, row)
                start = datetime.fromisoformat(f"{row['on_date']}T{row['start_time']}")
                lines = [f"• {e['name']}{_dose(e)}" for e in session["exercises"]]
                if row["log_note"]:
                    lines += ["", row["log_note"]]
                lines += ["", f"Planned with workout-planner (session {row['id']})."]
                upserts.append({
                    "key": str(row["id"]),
                    "event_id": row["calendar_event_id"],
                    "title": self._event_title(conn, row, config),
                    "start": f"{row['on_date']}T{row['start_time']}",
                    "end": f"{row['on_date']}T{session['end']}",
                    "notes": "\n".join(lines),
                    "alert_minutes": config["alert_minutes"] if row["status"] == "planned" and start > now else None,
                })
            for row in conn.execute("SELECT * FROM appointments WHERE calendar_pending = 1"):
                day = date.fromisoformat(row["on_date"])
                if row["status"] == "upcoming" and day > now.date():
                    eve = (day - timedelta(days=1)).isoformat()
                    when = f" at {row['start_time']}" if row["start_time"] else ""
                    upserts.append({
                        "key": f"a{row['id']}",
                        "event_id": row["calendar_event_id"],
                        "title": "Prepare for tomorrow's visit: ask Claude for your visit report",
                        "start": f"{eve}T{PREP_TIME}",
                        "end": f"{eve}T{format_time(parse_time(PREP_TIME) + 15)}",
                        "notes": f"{row['with_whom']}{when}" + (f": {row['purpose']}" if row["purpose"] else "")
                                 + "\n\nSay: \"Prepare my visit report\". Added by workout-planner.",
                        "alert_minutes": 0,
                    })
                elif row["calendar_event_id"]:
                    deletes.append(row["calendar_event_id"])
            appointment_done = [
                row[0] for row in conn.execute(
                    "SELECT id FROM appointments WHERE calendar_pending = 1"
                    " AND NOT (status = 'upcoming' AND on_date > ?)", (now.date().isoformat(),))
            ]
        if not upserts and not deletes and not appointment_done:
            return None
        try:
            result = self.calendar.apply(config["workout_calendar_id"], upserts, deletes)
        except PlannerError as error:
            return f"Saved here, but the Workouts calendar wasn't updated ({error}). It retries on the next change or sync_calendar."
        with self._db() as conn, transaction(conn):
            for key, event_id in result.get("events", {}).items():
                table = "appointments" if key.startswith("a") else "sessions"
                conn.execute(
                    f"UPDATE {table} SET calendar_event_id = ?, calendar_pending = 0 WHERE id = ?",
                    (event_id, int(key.lstrip("a"))),
                )
            conn.executemany(
                "UPDATE appointments SET calendar_event_id = NULL, calendar_pending = 0 WHERE id = ?",
                [(i,) for i in appointment_done],
            )
            conn.executemany("DELETE FROM calendar_deletions WHERE event_id = ?", [(e,) for e in deletes])
            conn.execute(
                "UPDATE settings SET value = ? WHERE key = 'workout_calendar_id'", (result.get("calendar_id") or "",)
            )
        return None

    def _event_title(self, conn: sqlite3.Connection, row: sqlite3.Row, config: dict[str, Any]) -> str:
        """The session's name, with a motivating line first while it's still to be done."""
        if row["status"] != "planned":
            return STATUS_MARK[row["status"]] + row["title"]
        has_rehab = conn.execute(
            "SELECT 1 FROM session_items i JOIN exercises e ON e.id = i.exercise_id WHERE i.session_id = ?"
            " AND (e.kind = 'rehab' OR e.id IN (SELECT exercise_id FROM rehab_items)) LIMIT 1",
            (row["id"],),
        ).fetchone()
        day = date.fromisoformat(row["on_date"])
        latest = conn.execute(
            "SELECT pain, swelling FROM symptom_logs WHERE on_date BETWEEN ? AND ? ORDER BY on_date DESC, id DESC LIMIT 1",
            ((day - timedelta(days=2)).isoformat(), day.isoformat()),
        ).fetchone()
        sore = bool(latest) and (latest["pain"] >= 5 or latest["swelling"] in ("moderate", "severe"))
        line = pick_line(config["reminder_style"], config["reminder_lines"], row["id"], bool(has_rehab),
                         parse_time(row["start_time"]), sore)
        return f"{line} · {row['title']}" if line else row["title"]

    def _mark_for_calendar(self, conn: sqlite3.Connection, session_id: int) -> None:
        if self._calendar_config(conn)["write"]:
            conn.execute("UPDATE sessions SET calendar_pending = 1 WHERE id = ?", (session_id,))

    def _require_calendar(self) -> None:
        if self.calendar is None:
            raise PlannerError("Calendar sync isn't available in this setup (it needs macOS).")

    def calendar_status(self) -> dict[str, Any]:
        if self.calendar is None:
            return {"available": False, "note": "Calendar sync needs macOS."}
        with self._db() as conn:
            config = self._calendar_config(conn)
            pending = conn.execute("SELECT count(*) FROM sessions WHERE calendar_pending = 1").fetchone()[0]
            last = conn.execute("SELECT max(synced_at) FROM calendar_synced_days").fetchone()[0]
            next_titles = [self._event_title(conn, row, config) for row in conn.execute(
                "SELECT * FROM sessions WHERE status = 'planned' AND on_date >= ? ORDER BY on_date, start_time LIMIT 5",
                (self.today().isoformat(),))]
        result: dict[str, Any] = {
            "reading_busy_times_from": [entry["title"] for entry in config["read"]],
            "writing_sessions_to_workouts_calendar": config["write"],
            "alert_minutes_before": config["alert_minutes"],
            "reminder_style": config["reminder_style"],
            "own_reminder_lines": config["reminder_lines"],
            "next_reminder_titles": next_titles,
            "sessions_waiting_to_be_written": pending,
            "last_read": last,
        }
        try:
            result["access"] = self.calendar.status()
            if result["access"] == "full":
                result["available_calendars"] = [
                    {"title": c["title"], "account": c["account"]} for c in self.calendar.calendars()
                ]
        except PlannerError as error:
            result["access"] = "unavailable"
            result["problem"] = str(error)
        return result

    def set_calendar_sync(
        self,
        read_calendars: list[str] | None = None,
        write_sessions: bool | None = None,
        alert_minutes: int | None = None,
        reminder_style: str | None = None,
        reminder_lines: list[str] | None = None,
    ) -> dict[str, Any]:
        self._require_calendar()
        access = self.calendar.status()
        if access == "not_determined":
            access = self.calendar.request_access()
        if access != "full":
            raise PlannerError(
                "No access to Calendar. Turn on Workout Planner in System Settings > Privacy & Security > "
                "Calendars (full access), then try again."
            )
        updates: dict[str, str] = {}
        with self._db() as conn:
            config = self._calendar_config(conn)
            if read_calendars is not None:
                available = self.calendar.calendars()
                chosen = []
                for wanted in read_calendars:
                    matches = [c for c in available if wanted in (c["id"], c["title"])] or [
                        c for c in available if c["title"].lower() == wanted.strip().lower()
                    ]
                    if not matches:
                        names = ", ".join(sorted({c["title"] for c in available}))
                        raise PlannerError(f"No calendar called {wanted!r}. Calendars on this Mac: {names}.")
                    if len(matches) > 1:
                        accounts = ", ".join(c["account"] for c in matches)
                        raise PlannerError(f"More than one calendar is called {wanted!r} (accounts: {accounts}).")
                    if matches[0]["id"] == config["workout_calendar_id"]:
                        raise PlannerError("That's the Workouts calendar sessions are written to; it can't also be read as busy time.")
                    chosen.append({k: matches[0][k] for k in ("id", "title", "account")})
                updates["calendar_read"] = json.dumps(chosen)
            if write_sessions is not None:
                updates["calendar_write"] = "1" if write_sessions else "0"
            if alert_minutes is not None:
                updates["calendar_alert_minutes"] = str(check_range(alert_minutes, "alert_minutes", 0, 240))
            if reminder_style is not None:
                if reminder_style not in STYLES:
                    raise PlannerError(f"reminder_style must be one of {', '.join(STYLES)}.")
                updates["reminder_style"] = reminder_style
            if reminder_lines is not None:
                if len(reminder_lines) > 50:
                    raise PlannerError("Keep it to 50 reminder lines.")
                updates["reminder_lines"] = json.dumps(
                    [clean_text(line, "reminder line", 80, required=True) for line in reminder_lines],
                    ensure_ascii=False,
                )
            if not updates:
                raise PlannerError("Nothing to change.")
            with transaction(conn):
                conn.executemany("UPDATE settings SET value = ? WHERE key = ?", [(v, k) for k, v in updates.items()])
                if "calendar_read" in updates:
                    conn.execute("DELETE FROM calendar_busy")
                    conn.execute("DELETE FROM calendar_synced_days")
                if self._calendar_config(conn)["write"] and (set(updates) - {"calendar_read"}):
                    conn.execute(
                        "UPDATE sessions SET calendar_pending = 1 WHERE on_date >= ? AND status = 'planned'",
                        (self.today().isoformat(),),
                    )
                    conn.execute(
                        "UPDATE appointments SET calendar_pending = 1 WHERE on_date > ? AND status = 'upcoming'",
                        (self.today().isoformat(),),
                    )
        warnings = (
            self._refresh_busy(self.today(), self.today() + timedelta(days=13), force=True),
            self._push_calendar(),
        )
        return self._with_warnings(self.calendar_status(), *warnings)

    def sync_calendar(self, start_date: str | None = None, days: int = 14) -> dict[str, Any]:
        self._require_calendar()
        first = max(parse_date(start_date, self.today(), "start_date"), self.today())
        check_range(days, "days", 1, 62)
        last = first + timedelta(days=days - 1)
        read_warning = self._refresh_busy(first, last, force=True)
        write_warning = self._push_calendar()
        with self._db() as conn:
            imported = conn.execute(
                "SELECT count(*) FROM calendar_busy WHERE on_date BETWEEN ? AND ?", (first.isoformat(), last.isoformat())
            ).fetchone()[0]
            clashes = self._clashes(conn, first, last)
        return self._with_warnings(
            {"range": f"{first.isoformat()} to {last.isoformat()}", "busy_events": imported, "clashes": clashes},
            read_warning, write_warning,
        )

    def _clashes(self, conn: sqlite3.Connection, first: date, last: date) -> list[dict[str, Any]]:
        """Planned sessions that now overlap busy time, such as a meeting added after planning."""
        found = []
        for row in conn.execute(
            "SELECT id, on_date, start_time, duration_minutes, title FROM sessions"
            " WHERE status = 'planned' AND on_date BETWEEN ? AND ? ORDER BY on_date, start_time",
            (first.isoformat(), last.isoformat()),
        ):
            start = parse_time(row["start_time"])
            end = start + row["duration_minutes"]
            hits = [b["label"] for b in self._busy_on(conn, date.fromisoformat(row["on_date"]))
                    if start < b["end"] and b["start"] < end]
            if hits:
                found.append({"session_id": row["id"], "date": row["on_date"], "start": row["start_time"],
                              "title": row["title"], "clashes_with": hits})
        return found

    # -- exercises --------------------------------------------------------------------------

    @staticmethod
    def _exercise(row: sqlite3.Row, full: bool = False) -> dict[str, Any]:
        item = {
            "id": row["id"],
            "name": row["name"],
            "kind": row["kind"],
            "source": row["source"],
            "muscles": _json_list(row["muscles"]),
            "equipment": row["equipment"],
            "tags": _json_list(row["tags"]),
        }
        if full:
            item.update(
                level=row["level"],
                instructions=_json_list(row["instructions"]),
                images=_json_list(row["images"]),
                video_url=row["video_url"],
                notes=row["notes"],
            )
        elif row["video_url"] or row["images"] != "[]":
            item["has_demo"] = True
        return item

    def _get_exercise_row(self, conn: sqlite3.Connection, exercise_id: str) -> sqlite3.Row:
        row = conn.execute("SELECT * FROM exercises WHERE id = ?", (exercise_id,)).fetchone()
        if not row:
            raise PlannerError(f"No exercise {exercise_id!r}. Find ids with search_exercises.")
        return row

    def search_exercises(
        self,
        query: str | None = None,
        kind: str | None = None,
        muscle: str | None = None,
        equipment: str | None = None,
        hide_restricted: bool = True,
        limit: int = 20,
    ) -> dict[str, Any]:
        check_range(limit, "limit", 1, 50)
        clauses, params = [], []
        for word in (query or "").split():
            clauses.append("name LIKE ?")
            params.append(f"%{word}%")
        if kind:
            if kind not in KINDS:
                raise PlannerError(f"kind must be one of {', '.join(KINDS)}.")
            clauses.append("kind = ?")
            params.append(kind)
        if muscle:
            clauses.append("muscles LIKE ?")
            params.append(f'%"{muscle.strip().lower()}%')
        if equipment:
            clauses.append("equipment LIKE ?")
            params.append(f"%{equipment.strip()}%")
        where = " AND ".join(clauses) or "1"
        with self._db() as conn:
            active = self._active_restrictions(conn, self.today())
            rows = conn.execute(
                f"SELECT * FROM exercises WHERE {where}"
                " ORDER BY source = 'library', name LIKE ? DESC, length(name), name",
                (*params, f"{(query or '').strip()}%"),
            ).fetchall()
        results, hidden = [], 0
        for row in rows:
            item = self._exercise(row)
            blocked = sorted(set(item["tags"]) & set(active))
            if blocked and hide_restricted:
                hidden += 1
                continue
            if blocked:
                item["restricted_by"] = blocked
            if len(results) < limit:
                results.append(item)
        return {
            "exercises": results,
            "matches": len(results),
            "more_available": len(rows) - hidden > len(results),
            "hidden_because_restricted": hidden,
        }

    def get_exercise(self, exercise_id: str) -> dict[str, Any]:
        with self._db() as conn:
            item = self._exercise(self._get_exercise_row(conn, exercise_id), full=True)
            rehab = conn.execute("SELECT * FROM rehab_items WHERE exercise_id = ?", (exercise_id,)).fetchone()
            active = self._active_restrictions(conn, self.today())
        if rehab:
            item["rehab_item"] = self._rehab(rehab)
        blocked = sorted(set(item["tags"]) & set(active))
        if blocked:
            item["restricted_by"] = blocked
        if item["source"] == "library":
            item["credit"] = "Exercise text: free-exercise-db (public domain). Images: hosted by that project."
        return item

    def _check_tags(self, tags: list[str] | None) -> list[str] | None:
        if tags is None:
            return None
        unknown = sorted(set(tags) - set(TAGS))
        if unknown:
            raise PlannerError(f"Unknown tags {unknown}. Known tags: {', '.join(TAGS)}.")
        result = set(tags)
        if result & {"jumping", "running"}:
            result.add("impact")
        return sorted(result)

    def add_exercise(
        self,
        name: str,
        kind: str,
        instructions: list[str] | None = None,
        video_url: str | None = None,
        tags: list[str] | None = None,
        muscles: list[str] | None = None,
        equipment: str | None = None,
        notes: str | None = None,
    ) -> dict[str, Any]:
        name = clean_text(name, "name", 120, required=True)
        if kind not in KINDS:
            raise PlannerError(f"kind must be one of {', '.join(KINDS)}.")
        exercise_id = f"mine_{slugify(name)}"
        steps = [clean_text(step, "instruction", 500, required=True) for step in instructions or []]
        with self._db() as conn:
            if conn.execute("SELECT 1 FROM exercises WHERE id = ?", (exercise_id,)).fetchone():
                raise PlannerError(f"You already have {name!r} ({exercise_id}). Change it with update_exercise.")
            with transaction(conn):
                conn.execute(
                    "INSERT INTO exercises (id, name, kind, source, muscles, equipment, instructions,"
                    " video_url, tags, notes) VALUES (?, ?, ?, 'mine', ?, ?, ?, ?, ?, ?)",
                    (
                        exercise_id, name, kind,
                        json.dumps([m.strip().lower() for m in muscles or []]),
                        clean_text(equipment, "equipment", 60),
                        json.dumps(steps), check_url(video_url),
                        json.dumps(self._check_tags(tags or [])), clean_text(notes, "notes", 1000),
                    ),
                )
        return self.get_exercise(exercise_id)

    def update_exercise(
        self,
        exercise_id: str,
        name: str | None = None,
        kind: str | None = None,
        instructions: list[str] | None = None,
        video_url: str | None = None,
        tags: list[str] | None = None,
        muscles: list[str] | None = None,
        equipment: str | None = None,
        notes: str | None = None,
    ) -> dict[str, Any]:
        updates: dict[str, Any] = {}
        if name is not None:
            updates["name"] = clean_text(name, "name", 120, required=True)
        if kind is not None:
            if kind not in KINDS:
                raise PlannerError(f"kind must be one of {', '.join(KINDS)}.")
            updates["kind"] = kind
        if instructions is not None:
            updates["instructions"] = json.dumps(
                [clean_text(step, "instruction", 500, required=True) for step in instructions]
            )
        if video_url is not None:
            updates["video_url"] = check_url(video_url)
        if tags is not None:
            updates["tags"] = json.dumps(self._check_tags(tags))
        if muscles is not None:
            updates["muscles"] = json.dumps([m.strip().lower() for m in muscles])
        if equipment is not None:
            updates["equipment"] = clean_text(equipment, "equipment", 60)
        if notes is not None:
            updates["notes"] = clean_text(notes, "notes", 1000)
        if not updates:
            raise PlannerError("Nothing to change.")
        with self._db() as conn:
            self._get_exercise_row(conn, exercise_id)
            with transaction(conn):
                conn.execute(
                    f"UPDATE exercises SET {', '.join(f'{key} = ?' for key in updates)} WHERE id = ?",
                    (*updates.values(), exercise_id),
                )
        return self.get_exercise(exercise_id)

    # -- rehab ------------------------------------------------------------------------------

    @staticmethod
    def _rehab(row: sqlite3.Row) -> dict[str, Any]:
        return {
            "id": row["id"],
            "exercise_id": row["exercise_id"],
            "sets": row["sets"],
            "reps": row["reps"],
            "times_per_week": row["times_per_week"],
            "notes": row["notes"],
            "status": row["status"],
            "status_note": row["status_note"],
            "status_since": row["status_on"],
        }

    def set_rehab_item(
        self,
        exercise_id: str,
        sets: int | None = None,
        reps: str | None = None,
        times_per_week: int | None = None,
        notes: str | None = None,
        status: str | None = None,
        status_note: str | None = None,
    ) -> dict[str, Any]:
        check_range(sets, "sets", 1, 20)
        check_range(times_per_week, "times_per_week", 1, 14)
        if status is not None and status not in REHAB_STATUSES:
            raise PlannerError(f"status must be one of {', '.join(REHAB_STATUSES)}.")
        today = self.today().isoformat()
        with self._db() as conn:
            exercise = self._get_exercise_row(conn, exercise_id)
            existing = conn.execute("SELECT * FROM rehab_items WHERE exercise_id = ?", (exercise_id,)).fetchone()
            fields = {
                "sets": sets,
                "reps": clean_text(reps, "reps", 60),
                "times_per_week": times_per_week,
                "notes": clean_text(notes, "notes", 1000),
            }
            changes = {key: value for key, value in fields.items() if value is not None}
            with transaction(conn):
                if existing is None:
                    if times_per_week is None:
                        raise PlannerError("A new rehab item needs times_per_week (7 = daily).")
                    new_status = status or "proposed"
                    item_id = conn.execute(
                        "INSERT INTO rehab_items (exercise_id, sets, reps, times_per_week, notes, status,"
                        " status_note, status_on, created_on) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                        (exercise_id, fields["sets"], fields["reps"], times_per_week, fields["notes"],
                         new_status, clean_text(status_note, "status_note", 500), today, today),
                    ).lastrowid
                    event = {"created": changes, "status": new_status}
                else:
                    item_id = existing["id"]
                    if status is not None and status != existing["status"]:
                        conn.execute(
                            "UPDATE rehab_items SET status = ?, status_note = ?, status_on = ? WHERE id = ?",
                            (status, clean_text(status_note, "status_note", 500), today, item_id),
                        )
                        changes["status"] = f"{existing['status']} -> {status}"
                    elif status_note is not None:
                        conn.execute(
                            "UPDATE rehab_items SET status_note = ? WHERE id = ?",
                            (clean_text(status_note, "status_note", 500), item_id),
                        )
                    dose = {k: v for k, v in changes.items() if k in fields}
                    if dose:
                        conn.execute(
                            f"UPDATE rehab_items SET {', '.join(f'{k} = ?' for k in dose)} WHERE id = ?",
                            (*dose.values(), item_id),
                        )
                    if not changes and status_note is None:
                        raise PlannerError("Nothing to change.")
                    event = changes
                    # Changing the dose of an approved item needs the doctor again.
                    if dose and existing["status"] == "approved" and status is None:
                        conn.execute(
                            "UPDATE rehab_items SET status = 'proposed', status_note = ?, status_on = ?"
                            " WHERE id = ?",
                            ("Dose changed; needs the doctor's approval again.", today, item_id),
                        )
                        event = {**changes, "status": "approved -> proposed (dose changed)"}
                conn.execute(
                    "INSERT INTO rehab_events (rehab_item_id, on_date, change) VALUES (?, ?, ?)",
                    (item_id, today, json.dumps(event)),
                )
            row = conn.execute("SELECT * FROM rehab_items WHERE id = ?", (item_id,)).fetchone()
        return {**self._rehab(row), "exercise_name": exercise["name"]}

    def list_rehab(self, include_stopped: bool = False, with_history: bool = False) -> dict[str, Any]:
        with self._db() as conn:
            rows = conn.execute(
                "SELECT r.*, e.name FROM rehab_items r JOIN exercises e ON e.id = r.exercise_id"
                " WHERE ? OR r.status != 'stopped' ORDER BY r.status != 'approved', e.name",
                (include_stopped,),
            ).fetchall()
            items = []
            for row in rows:
                item = {**self._rehab(row), "exercise_name": row["name"]}
                if with_history:
                    item["history"] = [
                        {"date": event["on_date"], "change": json.loads(event["change"])}
                        for event in conn.execute(
                            "SELECT on_date, change FROM rehab_events WHERE rehab_item_id = ? ORDER BY id",
                            (row["id"],),
                        )
                    ]
                items.append(item)
        return {"items": items, "note": "Only approved items can be scheduled."}

    # -- restrictions -----------------------------------------------------------------------

    def _active_restrictions(self, conn: sqlite3.Connection, day: date) -> dict[str, sqlite3.Row]:
        rows = conn.execute(
            "SELECT * FROM restrictions WHERE (lifted_on IS NULL OR ? < lifted_on)"
            " AND (until_date IS NULL OR ? <= until_date)",
            (day.isoformat(), day.isoformat()),
        )
        return {row["tag"]: row for row in rows}

    def set_restriction(self, tag: str, note: str | None = None, until_date: str | None = None) -> dict:
        if tag not in TAGS:
            raise PlannerError(f"Unknown tag {tag!r}. Known tags: {', '.join(TAGS)}.")
        until = parse_date(until_date, self.today(), "until_date").isoformat() if until_date else None
        with self._db() as conn, transaction(conn):
            conn.execute(
                "INSERT INTO restrictions (tag, note, until_date, since) VALUES (?, ?, ?, ?)"
                " ON CONFLICT (tag) DO UPDATE SET note = excluded.note, until_date = excluded.until_date,"
                " since = excluded.since, lifted_on = NULL, lift_note = NULL",
                (tag, clean_text(note, "note", 500), until, self.today().isoformat()),
            )
        return self.list_restrictions()

    def lift_restriction(self, tag: str, note: str | None = None) -> dict:
        with self._db() as conn:
            if tag not in self._active_restrictions(conn, self.today()):
                raise PlannerError(f"{tag!r} isn't restricted right now.")
            with transaction(conn):
                conn.execute(
                    "UPDATE restrictions SET lifted_on = ?, lift_note = ? WHERE tag = ?",
                    (self.today().isoformat(), clean_text(note, "note", 500), tag),
                )
        return self.list_restrictions()

    def list_restrictions(self, include_lifted: bool = False) -> dict:
        today = self.today()
        with self._db() as conn:
            active = self._active_restrictions(conn, today)
            rows = conn.execute("SELECT * FROM restrictions ORDER BY tag").fetchall()
        result = []
        for row in rows:
            is_active = row["tag"] in active
            if is_active or include_lifted:
                item = {"tag": row["tag"], "meaning": TAGS[row["tag"]], "active": is_active,
                        "note": row["note"], "since": row["since"]}
                if row["until_date"]:
                    item["until"] = row["until_date"]
                if row["lifted_on"]:
                    item.update(lifted_on=row["lifted_on"], lift_note=row["lift_note"])
                result.append(item)
        return {"restrictions": result, "all_tags": TAGS}

    # -- sessions ---------------------------------------------------------------------------

    def _validate_session(
        self,
        conn: sqlite3.Connection,
        day: date,
        start: int,
        duration: int,
        exercises: list[dict],
        exclude_id: int | None = None,
        record: bool = False,
    ) -> tuple[list[tuple], list[str]]:
        """Return the rows for session_items and any warnings, or raise with every problem found.

        In record mode the workout already happened, so problems become warnings instead.
        """
        settings = self._settings(conn)
        end = start + duration
        problems, warnings = [], []
        day_start, day_end = parse_time(settings["day_start"]), parse_time(settings["day_end"])
        if start < day_start or end > day_end:
            problems.append(
                f"{format_time(start)}–{format_time(end)} is outside your day ({settings['day_start']}–"
                f"{settings['day_end']}). Change it with set_availability if that's wrong."
            )
        for block in self._busy_on(conn, day) + self._sessions_on(conn, day, exclude_id):
            if start < block["end"] and block["start"] < end:
                problems.append(
                    f"Clashes with {block['label']} ({format_time(max(block['start'], 0))}–"
                    f"{format_time(min(block['end'], 24 * 60 - 1))}, buffers included)."
                )
        restrictions = self._active_restrictions(conn, day)
        rows = []
        for position, entry in enumerate(exercises):
            if not isinstance(entry, dict) or not entry.get("exercise_id"):
                raise PlannerError("Each exercise needs an exercise_id; see search_exercises.")
            exercise = self._get_exercise_row(conn, entry["exercise_id"])
            rehab = conn.execute(
                "SELECT status FROM rehab_items WHERE exercise_id = ?", (exercise["id"],)
            ).fetchone()
            if rehab and rehab["status"] != "approved":
                problems.append(
                    f"{exercise['name']} is a {rehab['status']} rehab item. Only approved ones are scheduled; "
                    "if the doctor approved it, mark it approved with set_rehab_item."
                )
            elif not rehab and exercise["kind"] == "rehab":
                problems.append(f"{exercise['name']} is a rehab exercise without a prescription; add it with set_rehab_item.")
            blocked = sorted(set(_json_list(exercise["tags"])) & set(restrictions))
            if blocked and rehab and rehab["status"] == "approved":
                warnings.append(f"{exercise['name']} has restricted tags {blocked} but is an approved rehab item, so it's allowed.")
            elif blocked:
                reasons = "; ".join(f"{tag}: {restrictions[tag]['note'] or 'restricted'}" for tag in blocked)
                problems.append(f"{exercise['name']} is restricted ({reasons}).")
            rows.append((
                position,
                exercise["id"],
                check_range(entry.get("sets"), "sets", 1, 20),
                clean_text(entry.get("reps"), "reps", 60),
                clean_text(entry.get("load"), "load", 60),
            ))
        if problems and record:
            warnings += [f"Recorded, but note: {problem}" for problem in problems]
        elif problems:
            raise PlannerError("Not scheduled:\n- " + "\n- ".join(problems))
        recent = conn.execute(
            "SELECT on_date, area, pain, swelling FROM symptom_logs WHERE on_date BETWEEN ? AND ?"
            " AND (pain >= 5 OR swelling IN ('moderate', 'severe')) ORDER BY on_date DESC LIMIT 1",
            ((day - timedelta(days=3)).isoformat(), day.isoformat()),
        ).fetchone()
        if recent:
            warnings.append(
                f"Recent symptoms: {recent['area']} pain {recent['pain']}/10, swelling {recent['swelling']} "
                f"on {recent['on_date']}. Check with the user before loading that area."
            )
        return rows, warnings

    def _session(self, conn: sqlite3.Connection, row: sqlite3.Row) -> dict[str, Any]:
        start = parse_time(row["start_time"])
        items = conn.execute(
            "SELECT i.*, e.name, e.kind FROM session_items i JOIN exercises e ON e.id = i.exercise_id"
            " WHERE i.session_id = ? ORDER BY i.position",
            (row["id"],),
        )
        session = {
            "id": row["id"],
            "date": row["on_date"],
            "start": row["start_time"],
            "end": format_time(start + row["duration_minutes"]),
            "duration_minutes": row["duration_minutes"],
            "title": row["title"],
            "status": row["status"],
            "exercises": [
                {key: item[key] for key in ("exercise_id", "name", "kind", "sets", "reps", "load", "done")
                 if item[key] is not None}
                for item in items
            ],
        }
        if row["log_note"]:
            session["log_note"] = row["log_note"]
        return session

    def _get_session_row(self, conn: sqlite3.Connection, session_id: int) -> sqlite3.Row:
        row = conn.execute("SELECT * FROM sessions WHERE id = ?", (session_id,)).fetchone()
        if not row:
            raise PlannerError(f"No session {session_id}. See get_week for ids.")
        return row

    def schedule_session(
        self, on_date: str, start_time: str, duration_minutes: int, title: str, exercises: list[dict]
    ) -> dict[str, Any]:
        day = parse_date(on_date, self.today(), "on_date")
        start = parse_time(start_time, "start_time")
        check_range(duration_minutes, "duration_minutes", 5, 300)
        title = clean_text(title, "title", 100, required=True)
        if not exercises:
            raise PlannerError("A session needs at least one exercise.")
        read_warning = self._refresh_busy(day, day)
        with self._db() as conn:
            with transaction(conn):
                items, warnings = self._validate_session(conn, day, start, duration_minutes, exercises)
                session_id = conn.execute(
                    "INSERT INTO sessions (on_date, start_time, duration_minutes, title, created_at)"
                    " VALUES (?, ?, ?, ?, ?)",
                    (day.isoformat(), format_time(start), duration_minutes, title, self._now().isoformat()),
                ).lastrowid
                conn.executemany(
                    "INSERT INTO session_items (session_id, position, exercise_id, sets, reps, load)"
                    " VALUES (?, ?, ?, ?, ?, ?)",
                    [(session_id, *item) for item in items],
                )
                self._mark_for_calendar(conn, session_id)
            session = self._session(conn, self._get_session_row(conn, session_id))
        return self._with_warnings({"session": session, "warnings": warnings}, read_warning, self._push_calendar())

    def record_workout(
        self,
        title: str,
        exercises: list[dict],
        on_date: str | None = None,
        start_time: str | None = None,
        duration_minutes: int = 30,
        status: str = "done",
        note: str | None = None,
        completed_exercises: list[str] | None = None,
        pain: int | None = None,
        swelling: str | None = None,
        area: str = "knee",
    ) -> dict[str, Any]:
        """Save a workout that wasn't planned, after it happened."""
        day = parse_date(on_date, self.today(), "on_date")
        if day > self.today():
            raise PlannerError("record_workout is for workouts that already happened; use schedule_session to plan.")
        if status not in ("done", "partial"):
            raise PlannerError("status must be done or partial.")
        check_range(duration_minutes, "duration_minutes", 5, 300)
        title = clean_text(title, "title", 100, required=True)
        if not exercises:
            raise PlannerError("A workout needs at least one exercise.")
        if start_time:
            start = parse_time(start_time, "start_time")
        elif day == self.today():
            now = self._now()
            start = max(now.hour * 60 + now.minute - duration_minutes, 0)
        else:
            raise PlannerError("For an earlier day, give start_time (roughly is fine).")
        start = min(start, 24 * 60 - 1 - duration_minutes)
        if day == self.today() and start > self._now().hour * 60 + self._now().minute:
            raise PlannerError("That start time hasn't happened yet today.")
        with self._db() as conn:
            with transaction(conn):
                items, warnings = self._validate_session(conn, day, start, duration_minutes, exercises, record=True)
                session_id = conn.execute(
                    "INSERT INTO sessions (on_date, start_time, duration_minutes, title, created_at)"
                    " VALUES (?, ?, ?, ?, ?)",
                    (day.isoformat(), format_time(start), duration_minutes, title, self._now().isoformat()),
                ).lastrowid
                conn.executemany(
                    "INSERT INTO session_items (session_id, position, exercise_id, sets, reps, load)"
                    " VALUES (?, ?, ?, ?, ?, ?)",
                    [(session_id, *item) for item in items],
                )
        logged = self.log_session(session_id, status, note, completed_exercises, pain, swelling, area)
        logged["warnings"] = warnings
        return logged

    def update_session(
        self,
        session_id: int,
        on_date: str | None = None,
        start_time: str | None = None,
        duration_minutes: int | None = None,
        title: str | None = None,
        exercises: list[dict] | None = None,
    ) -> dict[str, Any]:
        with self._db() as conn:
            row = self._get_session_row(conn, session_id)
            if row["status"] != "planned":
                raise PlannerError(f"Session {session_id} is already logged as {row['status']}; it can't be changed.")
            day = parse_date(on_date, self.today(), "on_date") if on_date else date.fromisoformat(row["on_date"])
            start = parse_time(start_time or row["start_time"], "start_time")
            duration = check_range(duration_minutes, "duration_minutes", 5, 300) or row["duration_minutes"]
            new_title = clean_text(title, "title", 100) or row["title"]
            if exercises is None:
                exercises = [
                    {k: item[k] for k in ("exercise_id", "sets", "reps", "load")}
                    for item in conn.execute(
                        "SELECT * FROM session_items WHERE session_id = ? ORDER BY position", (session_id,)
                    )
                ]
            if not exercises:
                raise PlannerError("A session needs at least one exercise. Use delete_session to remove it.")
            read_warning = self._refresh_busy(day, day)
            with transaction(conn):
                items, warnings = self._validate_session(conn, day, start, duration, exercises, session_id)
                conn.execute(
                    "UPDATE sessions SET on_date = ?, start_time = ?, duration_minutes = ?, title = ? WHERE id = ?",
                    (day.isoformat(), format_time(start), duration, new_title, session_id),
                )
                conn.execute("DELETE FROM session_items WHERE session_id = ?", (session_id,))
                conn.executemany(
                    "INSERT INTO session_items (session_id, position, exercise_id, sets, reps, load)"
                    " VALUES (?, ?, ?, ?, ?, ?)",
                    [(session_id, *item) for item in items],
                )
                self._mark_for_calendar(conn, session_id)
            session = self._session(conn, self._get_session_row(conn, session_id))
        return self._with_warnings({"session": session, "warnings": warnings}, read_warning, self._push_calendar())

    def delete_session(self, session_id: int) -> dict[str, Any]:
        with self._db() as conn:
            row = self._get_session_row(conn, session_id)
            with transaction(conn):
                conn.execute("DELETE FROM sessions WHERE id = ?", (session_id,))
                if row["calendar_event_id"]:
                    conn.execute(
                        "INSERT OR IGNORE INTO calendar_deletions (event_id) VALUES (?)", (row["calendar_event_id"],)
                    )
        return self._with_warnings(
            {"deleted": session_id, "title": row["title"], "date": row["on_date"]}, self._push_calendar()
        )

    def log_session(
        self,
        session_id: int,
        status: str,
        note: str | None = None,
        completed_exercises: list[str] | None = None,
        pain: int | None = None,
        swelling: str | None = None,
        area: str = "knee",
    ) -> dict[str, Any]:
        if status not in SESSION_STATUSES:
            raise PlannerError(f"status must be one of {', '.join(SESSION_STATUSES)}.")
        with self._db() as conn:
            row = self._get_session_row(conn, session_id)
            day = date.fromisoformat(row["on_date"])
            if status != "planned" and day > self.today():
                raise PlannerError(f"Session {session_id} is on {day}, which hasn't happened yet.")
            ids = [r["exercise_id"] for r in conn.execute(
                "SELECT exercise_id FROM session_items WHERE session_id = ?", (session_id,))]
            if status == "partial":
                if not completed_exercises:
                    raise PlannerError("For a partial session, list completed_exercises (exercise ids).")
                unknown = set(completed_exercises) - set(ids)
                if unknown:
                    raise PlannerError(f"Not in this session: {sorted(unknown)}. Its exercises: {ids}.")
            with transaction(conn):
                conn.execute(
                    "UPDATE sessions SET status = ?, log_note = ?, logged_at = ? WHERE id = ?",
                    (status, clean_text(note, "note", 1000),
                     None if status == "planned" else self._now().isoformat(), session_id),
                )
                for exercise_id in ids:
                    done = {"done": 1, "skipped": 0, "planned": None}.get(
                        status, int(exercise_id in (completed_exercises or []))
                    )
                    conn.execute(
                        "UPDATE session_items SET done = ? WHERE session_id = ? AND exercise_id = ?",
                        (done, session_id, exercise_id),
                    )
                if pain is not None:
                    self._insert_symptoms(conn, day, area, pain, swelling or "none", note, session_id)
                self._mark_for_calendar(conn, session_id)
            session = self._session(conn, self._get_session_row(conn, session_id))
        return self._with_warnings({"session": session}, self._push_calendar())

    def _insert_symptoms(
        self, conn: sqlite3.Connection, day: date, area: str, pain: int, swelling: str,
        note: str | None, session_id: int | None,
    ) -> None:
        check_range(pain, "pain", 0, 10)
        if swelling not in SWELLING:
            raise PlannerError(f"swelling must be one of {', '.join(SWELLING)}.")
        conn.execute(
            "INSERT INTO symptom_logs (on_date, area, pain, swelling, note, session_id, created_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?)",
            (day.isoformat(), clean_text(area, "area", 40, required=True).lower(), pain, swelling,
             clean_text(note, "note", 1000), session_id, self._now().isoformat()),
        )
        config = self._calendar_config(conn)
        if config["write"] and config["reminder_style"] != "plain":
            # A sore knee softens the titles of the next two days; a good report brings them back.
            conn.execute(
                "UPDATE sessions SET calendar_pending = 1 WHERE status = 'planned' AND on_date BETWEEN ? AND ?",
                (max(day, self.today()).isoformat(), (day + timedelta(days=2)).isoformat()),
            )

    def log_symptoms(
        self, pain: int, swelling: str = "none", area: str = "knee",
        on_date: str | None = None, note: str | None = None,
    ) -> dict[str, Any]:
        day = parse_date(on_date, self.today(), "on_date")
        if day > self.today():
            raise PlannerError("Symptoms can't be logged for a future date.")
        with self._db() as conn, transaction(conn):
            self._insert_symptoms(conn, day, area, pain, swelling, note, None)
        return self._with_warnings(
            {"logged": {"date": day.isoformat(), "area": area.lower(), "pain": pain, "swelling": swelling}},
            self._push_calendar(),
        )

    # -- overviews --------------------------------------------------------------------------

    def get_week(self, any_date: str | None = None) -> dict[str, Any]:
        monday = parse_date(any_date, self.today(), "date")
        monday -= timedelta(days=monday.weekday())
        sunday = monday + timedelta(days=6)
        warning = self._refresh_busy(max(monday, self.today()), sunday)
        with self._db() as conn:
            settings = self._settings(conn)
            days = []
            for offset in range(7):
                day = monday + timedelta(days=offset)
                sessions = [
                    self._session(conn, row)
                    for row in conn.execute(
                        "SELECT * FROM sessions WHERE on_date = ? ORDER BY start_time", (day.isoformat(),)
                    )
                ]
                days.append({
                    "date": day.isoformat(),
                    "weekday": _weekday_name(day),
                    "busy": [
                        {"label": b["label"], "start": format_time(max(b["start"], 0)),
                         "end": format_time(min(b["end"], 24 * 60 - 1))}
                        for b in self._busy_on(conn, day)
                    ],
                    "sessions": sessions,
                    "symptoms": [
                        dict(row) for row in conn.execute(
                            "SELECT area, pain, swelling, note FROM symptom_logs WHERE on_date = ? ORDER BY id",
                            (day.isoformat(),),
                        )
                    ],
                })
            coverage = [
                {
                    "rehab_item_id": row["id"],
                    "exercise_id": row["exercise_id"],
                    "name": row["name"],
                    "target_per_week": row["times_per_week"],
                    "scheduled": row["scheduled"],
                    "done": row["done"],
                }
                for row in conn.execute(
                    "SELECT r.id, r.exercise_id, r.times_per_week, e.name,"
                    " (SELECT count(*) FROM session_items i JOIN sessions s ON s.id = i.session_id"
                    "   WHERE i.exercise_id = r.exercise_id AND s.on_date BETWEEN ? AND ?"
                    "   AND s.status != 'skipped') AS scheduled,"
                    " (SELECT count(*) FROM session_items i JOIN sessions s ON s.id = i.session_id"
                    "   WHERE i.exercise_id = r.exercise_id AND s.on_date BETWEEN ? AND ? AND i.done = 1) AS done"
                    " FROM rehab_items r JOIN exercises e ON e.id = r.exercise_id"
                    " WHERE r.status = 'approved' ORDER BY e.name",
                    (monday.isoformat(), sunday.isoformat()) * 2,
                )
            ]
            restrictions = sorted(self._active_restrictions(conn, self.today()))
            clashes = self._clashes(conn, max(monday, self.today()), sunday)
            appointments = [
                self._appointment(row) for row in conn.execute(
                    "SELECT * FROM appointments WHERE status = 'upcoming' AND on_date BETWEEN ? AND ?"
                    " ORDER BY on_date", (self.today().isoformat(), (self.today() + timedelta(days=7)).isoformat()))
            ]
            open_notes = conn.execute("SELECT count(*) FROM visit_notes WHERE resolved_on IS NULL").fetchone()[0]
        return self._with_warnings({
            "week": f"{monday.isoformat()} to {sunday.isoformat()}",
            "today": self.today().isoformat(),
            "day_window": f"{settings['day_start']}–{settings['day_end']}",
            "days": days,
            "rehab_coverage": coverage,
            "active_restrictions": restrictions,
            "clashes": clashes,
            "appointments_next_7_days": appointments,
            "open_points_for_doctor": open_notes,
        }, warning)

    def progress(self, start_date: str | None = None, end_date: str | None = None) -> dict[str, Any]:
        today = self.today()
        end = parse_date(end_date, today, "end_date")
        start = parse_date(start_date, end - timedelta(days=27), "start_date")
        if start > end:
            raise PlannerError("start_date must be on or before end_date.")
        last_past = min(end, today)
        span = (end - start).days + 1
        with self._db() as conn:
            counts = {status: 0 for status in SESSION_STATUSES}
            for row in conn.execute(
                "SELECT status, count(*) AS n FROM sessions WHERE on_date BETWEEN ? AND ? GROUP BY status",
                (start.isoformat(), last_past.isoformat()),
            ):
                counts[row["status"]] = row["n"]
            upcoming = conn.execute(
                "SELECT count(*) FROM sessions WHERE on_date BETWEEN ? AND ? AND on_date > ?",
                (start.isoformat(), end.isoformat(), today.isoformat()),
            ).fetchone()[0]
            past_total = sum(counts.values())
            rehab = [
                {
                    "name": row["name"],
                    "target": round(row["times_per_week"] * span / 7),
                    "done": row["done"],
                }
                for row in conn.execute(
                    "SELECT e.name, r.times_per_week, (SELECT count(*) FROM session_items i"
                    " JOIN sessions s ON s.id = i.session_id WHERE i.exercise_id = r.exercise_id"
                    " AND i.done = 1 AND s.on_date BETWEEN ? AND ?) AS done"
                    " FROM rehab_items r JOIN exercises e ON e.id = r.exercise_id"
                    " WHERE r.status = 'approved' ORDER BY e.name",
                    (start.isoformat(), end.isoformat()),
                )
            ]
            symptoms: dict[tuple[str, str], list] = {}
            for row in conn.execute(
                "SELECT on_date, area, pain, swelling FROM symptom_logs WHERE on_date BETWEEN ? AND ?"
                " ORDER BY on_date",
                (start.isoformat(), end.isoformat()),
            ):
                day = date.fromisoformat(row["on_date"])
                week = (day - timedelta(days=day.weekday())).isoformat()
                symptoms.setdefault((row["area"], week), []).append(row)
        weekly_symptoms = [
            {
                "area": area,
                "week_of": week,
                "logs": len(rows),
                "average_pain": round(sum(r["pain"] for r in rows) / len(rows), 1),
                "max_pain": max(r["pain"] for r in rows),
                "worst_swelling": max((r["swelling"] for r in rows), key=SWELLING.index),
            }
            for (area, week), rows in sorted(symptoms.items())
        ]
        finished = counts["done"] + counts["partial"]
        return {
            "range": f"{start.isoformat()} to {end.isoformat()}",
            "sessions": {
                "done": counts["done"],
                "partial": counts["partial"],
                "skipped": counts["skipped"],
                "not_logged": counts["planned"],
                "upcoming": upcoming,
                "completion_percent": round(100 * finished / past_total) if past_total else None,
            },
            "rehab": rehab,
            "symptoms_by_week": weekly_symptoms,
            "note": "Figures are counted by the server; quote them rather than recalculating.",
        }

    # -- daily check-in ---------------------------------------------------------------------

    def check_in(self) -> dict[str, Any]:
        """Everything worth raising at the start of a chat, with each item already worded as a flag."""
        now = self._now()
        today = now.date()
        minute = now.hour * 60 + now.minute
        read_warning = self._refresh_busy(today, today + timedelta(days=1))
        flags: list[str] = []
        with self._db() as conn:
            sessions = [self._session(conn, row) for row in conn.execute(
                "SELECT * FROM sessions WHERE on_date = ? ORDER BY start_time", (today.isoformat(),))]
            for session in sessions:
                if session["status"] == "planned":
                    starts = parse_time(session["start"])
                    session["timing"] = (
                        "finished, not logged yet" if parse_time(session["end"]) <= minute
                        else "in progress" if starts <= minute else f"starts in {starts - minute} minutes"
                    )

            unlogged = [
                {"session_id": row["id"], "date": row["on_date"], "start": row["start_time"], "title": row["title"]}
                for row in conn.execute(
                    "SELECT * FROM sessions WHERE status = 'planned' AND on_date BETWEEN ? AND ? ORDER BY on_date, start_time",
                    ((today - timedelta(days=7)).isoformat(), today.isoformat()),
                )
                if row["on_date"] < today.isoformat()
                or parse_time(row["start_time"]) + row["duration_minutes"] <= minute
            ]
            if unlogged:
                flags.append(f"{len(unlogged)} past session(s) not logged yet: ask how they went or whether they were skipped.")

            latest = conn.execute(
                "SELECT on_date, area, pain, swelling, note FROM symptom_logs ORDER BY on_date DESC, id DESC LIMIT 1"
            ).fetchone()
            recent_bad = conn.execute(
                "SELECT on_date, area, pain, swelling, note FROM symptom_logs WHERE on_date >= ?"
                " AND (pain >= 5 OR swelling IN ('moderate', 'severe')) ORDER BY on_date DESC, id DESC LIMIT 1",
                ((today - timedelta(days=2)).isoformat(),),
            ).fetchone()
            symptoms: dict[str, Any] = {"latest": dict(latest) if latest else None}
            if latest:
                symptoms["days_since_last_log"] = (today - date.fromisoformat(latest["on_date"])).days
            if recent_bad:
                flags.append(
                    f"{recent_bad['area'].capitalize()} was bad on {recent_bad['on_date']} (pain {recent_bad['pain']}/10, "
                    f"swelling {recent_bad['swelling']}). Ask how it is today before any loading."
                )
            if not latest or symptoms["days_since_last_log"] >= 3:
                flags.append("No pain or swelling logged for 3+ days: ask how the knee feels.")

            daily_rehab = conn.execute(
                "SELECT r.exercise_id, e.name FROM rehab_items r JOIN exercises e ON e.id = r.exercise_id"
                " WHERE r.status = 'approved' AND r.times_per_week >= 7 ORDER BY e.name"
            ).fetchall()
            planned_today = {e["exercise_id"] for s in sessions if s["status"] != "skipped" for e in s["exercises"]}
            missing = [row["name"] for row in daily_rehab if row["exercise_id"] not in planned_today]
            if len(missing) > 4:
                flags.append(f"{len(missing)} daily rehab exercises aren't in any session today "
                             f"(such as {', '.join(missing[:3])}): ask whether they were done, or plan them.")
            elif missing:
                flags.append("Daily rehab not in any session today: " + ", ".join(missing) + ".")

            appointments = [
                self._appointment(row) for row in conn.execute(
                    "SELECT * FROM appointments WHERE status = 'upcoming' AND on_date BETWEEN ? AND ? ORDER BY on_date",
                    (today.isoformat(), (today + timedelta(days=3)).isoformat()))
            ]
            for appointment in appointments:
                when = "today" if appointment["days_away"] == 0 else (
                    "tomorrow" if appointment["days_away"] == 1 else f"in {appointment['days_away']} days")
                flags.append(f"Appointment with {appointment['with']} {when}: offer to prepare the visit report.")
            past_appointments = [
                self._appointment(row) for row in conn.execute(
                    "SELECT * FROM appointments WHERE status = 'upcoming' AND on_date < ? ORDER BY on_date",
                    (today.isoformat(),))
            ]
            for appointment in past_appointments:
                flags.append(f"The appointment with {appointment['with']} on {appointment['date']} isn't recorded: "
                             "ask what the doctor said and update the plan.")
            open_notes = conn.execute("SELECT count(*) FROM visit_notes WHERE resolved_on IS NULL").fetchone()[0]

            ending = [
                {"tag": row["tag"], "until": row["until_date"]}
                for row in self._active_restrictions(conn, today).values()
                if row["until_date"] and row["until_date"] <= (today + timedelta(days=7)).isoformat()
            ]
            for restriction in ending:
                flags.append(f"The {restriction['tag'].replace('_', ' ')} restriction is set to end on "
                             f"{restriction['until']}: check it's really cleared before planning it.")

            clashes = self._clashes(conn, today, today + timedelta(days=1))
            for clash in clashes:
                flags.append(f"{clash['title']} on {clash['date']} at {clash['start']} now clashes with "
                             f"{', '.join(clash['clashes_with'])}: offer to move it.")
        profile = self.recovery_profile()
        free_today = self.free_slots(today.isoformat(), days=1)["days"]
        result = {
            "now": now.strftime("%Y-%m-%d %H:%M"),
            "weekday": _weekday_name(today),
            "week_after_surgery": profile.get("week_after_surgery"),
            "flags": flags,
            "today_sessions": sessions,
            "unlogged_sessions": unlogged,
            "symptoms": symptoms,
            "appointments_soon": appointments,
            "open_points_for_doctor": open_notes,
            "free_time_left_today": free_today[0]["free"] if free_today else [],
        }
        if not sessions and not flags:
            result["flags"] = ["Nothing planned today and nothing pending."]
        return self._with_warnings(result, read_warning)

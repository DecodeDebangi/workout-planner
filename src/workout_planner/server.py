"""The MCP tools. They contain no SQL and no rules; storage.py has both."""

import sqlite3
import sys
from collections.abc import Callable
from functools import wraps
from typing import Any, Literal

from mcp.server import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import ToolAnnotations

from workout_planner.backup import backup_health, run_backup
from workout_planner.calendar import APP_NAME, MacCalendar
from workout_planner.config import Settings, load_settings
from workout_planner.errors import PlannerError
from workout_planner.storage import Storage
from workout_planner.ui import add_ui

INSTRUCTIONS = """Plans the user's workouts and rehab around their working hours. You do the \
planning; these tools store the plan and enforce the rules.

At the start of any conversation about workouts, rehab or the knee, call today_check_in first and \
bring up its flags briefly, most important first (a bad knee day before anything else). Don't \
repeat it later in the same conversation unless the user asks what's on.

Start planning by calling get_availability and get_week. If availability isn't set up, ask about \
office hours, commute and gym days first. Use free_slots to find times rather than guessing, and \
save lasting preferences (morning person, gym days, equipment at home) with set_availability's \
planning_notes so later chats know them. Times are local and 24-hour; dates are YYYY-MM-DD.

Safety, always:
- Rehab: you may suggest exercises with set_rehab_item, but leave them as 'proposed'. Mark an \
item 'approved' only when the user says their doctor or physio approved it, and put who and when \
in status_note. Only approved items can be scheduled. Changing an approved item's dose sends it \
back to 'proposed'.
- Restrictions: record what the user isn't cleared for with set_restriction. Scheduling refuses \
exercises whose tags are restricted, but library tags are automatic guesses: also use your own \
judgement and the user's notes, and retag an exercise with update_exercise when a tag is wrong.
- When scheduling or logging warns about pain or swelling, mention it and ask before adding load. \
You aren't a doctor: suggest checking with their doctor or physio when symptoms get worse.

Mac Calendar: if the user wants it, set_calendar_sync chooses calendars to read busy times from \
(meetings then block workouts automatically) and can write sessions to a Workouts calendar with \
an alert. Its reminder_style and reminder_lines make the event titles motivating; offer to write \
fresh lines when the user is bored of them. free_slots, get_week and scheduling refresh busy times on their own. When results \
include clashes (a meeting added after planning), offer to move those sessions. Mention any \
calendar_warnings.

Recovery and doctor visits:
- After a workout the user tells you how it went. Log it with log_session if it was planned, or \
record_workout if not, including pain and swelling when mentioned; log measurements (knee bend, \
straightening, thigh size) with log_measurement.
- Whenever the user mentions something their doctor should hear, such as a new or worse symptom, \
clicking, locking, the knee giving way, a question, or something they're unsure is allowed, save it \
with add_visit_note and tell them you did. Don't wait to be asked.
- When an appointment is within 3 days (get_week lists them), offer to prepare for it. To prepare, \
call visit_report, then give the user a checklist: every talking point from the report, plus your \
own pointers from the data, grouped by topic. Mention the report file they can show the doctor.
- After the visit, update_appointment with status done and the outcome, then apply what the doctor \
said: approve or change rehab items, lift or add restrictions, answer notes with resolve_visit_note.

To show how an exercise is done, call show_exercise; to show the week, call show_week. Take counts \
and percentages from the tools and don't recalculate them."""

READ_ONLY = ToolAnnotations(readOnlyHint=True)
DESTRUCTIVE = ToolAnnotations(destructiveHint=True)


def _readable_errors[**P, R](function: Callable[P, R]) -> Callable[P, R]:
    """Show validation messages to Claude; the SDK hides other exceptions' details."""

    @wraps(function)
    def wrapper(*args: P.args, **kwargs: P.kwargs) -> R:
        try:
            return function(*args, **kwargs)
        except PlannerError as error:
            raise ToolError(str(error)) from error

    return wrapper


def create_server(storage: Storage) -> MCPServer:
    apps = add_ui(storage, _readable_errors)
    server = MCPServer("workout-planner", instructions=INSTRUCTIONS, extensions=[apps])

    @server.tool(annotations=READ_ONLY)
    @_readable_errors
    def today_check_in() -> dict[str, Any]:
        """Call at the start of a conversation: today's sessions and timing, past sessions not logged, the latest
        knee report and any recent bad day, daily rehab missing from today, appointments in the next 3 days or
        not yet recorded, restrictions about to end, calendar clashes, and free time left today. flags lists
        what to bring up."""
        return storage.check_in()

    # -- availability --

    @server.tool(annotations=READ_ONLY)
    @_readable_errors
    def get_availability() -> dict[str, Any]:
        """The user's day window, weekly busy blocks (office, commute), one-off busy times and planning notes."""
        return storage.get_availability()

    @server.tool()
    @_readable_errors
    def set_availability(
        day_start: str | None = None,
        day_end: str | None = None,
        min_slot_minutes: int | None = None,
        planning_notes: str | None = None,
    ) -> dict[str, Any]:
        """Change the earliest and latest workout times, the shortest useful slot, or the planning notes.

        Args:
            day_start: Earliest time a workout can start, like 06:00.
            day_end: Latest time a workout can end, like 22:00.
            min_slot_minutes: Shortest gap worth planning into.
            planning_notes: Lasting preferences in plain words (gym days, morning or evening, equipment at
                home). Replaces the previous notes, so include anything worth keeping.
        """
        return storage.set_availability(day_start, day_end, min_slot_minutes, planning_notes)

    @server.tool()
    @_readable_errors
    def add_busy_block(
        label: str,
        start_time: str,
        end_time: str,
        weekdays: list[str] | None = None,
        on_date: str | None = None,
        buffer_minutes: int = 0,
    ) -> dict[str, Any]:
        """Mark time that isn't free: every week on given weekdays, or on one date.

        Args:
            label: What it is, like Office or Team dinner.
            start_time: 24-hour HH:MM.
            end_time: 24-hour HH:MM, after start_time.
            weekdays: For repeating blocks: names like mon or monday, or weekdays, weekend, daily.
            on_date: For a one-off block: YYYY-MM-DD.
            buffer_minutes: Extra time kept free before and after, such as the commute.
        """
        return storage.add_busy_block(label, start_time, end_time, weekdays, on_date, buffer_minutes)

    @server.tool()
    @_readable_errors
    def remove_busy_block(block_id: int, on_date: str | None = None, note: str | None = None) -> dict[str, Any]:
        """Remove a busy block, or with on_date, free a weekly block for that one date (a holiday or work-from-home day)."""
        return storage.remove_busy_block(block_id, on_date, note)

    @server.tool(annotations=READ_ONLY)
    @_readable_errors
    def free_slots(start_date: str | None = None, days: int = 7, min_minutes: int | None = None) -> dict[str, Any]:
        """Free time each day, around busy blocks and sessions already planned. Past times are left out.

        Args:
            start_date: YYYY-MM-DD; leave out for today.
            days: How many days, 1 to 31.
            min_minutes: Shortest gap to list; leave out for the saved setting.
        """
        return storage.free_slots(start_date, days, min_minutes)

    # -- exercises --

    @server.tool(annotations=READ_ONLY)
    @_readable_errors
    def search_exercises(
        query: str | None = None,
        kind: Literal["rehab", "strength", "cardio", "mobility", "plyometrics"] | None = None,
        muscle: str | None = None,
        equipment: str | None = None,
        hide_restricted: bool = True,
        limit: int = 20,
    ) -> dict[str, Any]:
        """Search the exercise library (about 870 exercises) and the user's own exercises.

        Args:
            query: Words in the name, like goblet squat.
            kind: Filter by kind.
            muscle: A muscle such as quadriceps, hamstrings, glutes, calves, chest, lats, shoulders, abdominals.
            equipment: Such as body only, dumbbell, barbell, kettlebells, machine, cable, bands.
            hide_restricted: Leave out exercises the user's active restrictions rule out.
            limit: Up to 50.
        """
        return storage.search_exercises(query, kind, muscle, equipment, hide_restricted, limit)

    @server.tool(annotations=READ_ONLY)
    @_readable_errors
    def get_exercise(exercise_id: str) -> dict[str, Any]:
        """Full details: step-by-step instructions, demo image links, video link, tags and any rehab prescription."""
        return storage.get_exercise(exercise_id)

    @server.tool()
    @_readable_errors
    def add_exercise(
        name: str,
        kind: Literal["rehab", "strength", "cardio", "mobility", "plyometrics"],
        instructions: list[str] | None = None,
        video_url: str | None = None,
        tags: list[str] | None = None,
        muscles: list[str] | None = None,
        equipment: str | None = None,
        notes: str | None = None,
    ) -> dict[str, Any]:
        """Add the user's own exercise, such as a rehab move from their physio.

        Args:
            name: The exercise name.
            kind: rehab for prescribed rehab moves.
            instructions: Steps the user gave or their physio's steps. Don't invent medical technique.
            video_url: An https link to a demo video the user trusts.
            tags: Movement tags from list_restrictions' all_tags, so restrictions apply.
            muscles: Main muscles, lower case.
            equipment: Such as body only or bands.
            notes: Anything else.
        """
        return storage.add_exercise(name, kind, instructions, video_url, tags, muscles, equipment, notes)

    @server.tool()
    @_readable_errors
    def update_exercise(
        exercise_id: str,
        name: str | None = None,
        kind: Literal["rehab", "strength", "cardio", "mobility", "plyometrics"] | None = None,
        instructions: list[str] | None = None,
        video_url: str | None = None,
        tags: list[str] | None = None,
        muscles: list[str] | None = None,
        equipment: str | None = None,
        notes: str | None = None,
    ) -> dict[str, Any]:
        """Change any exercise, including library ones: fix wrong tags, add a video link or notes. Lists replace the old list."""
        return storage.update_exercise(exercise_id, name, kind, instructions, video_url, tags, muscles, equipment, notes)

    # -- rehab and restrictions --

    @server.tool()
    @_readable_errors
    def set_rehab_item(
        exercise_id: str,
        sets: int | None = None,
        reps: str | None = None,
        times_per_week: int | None = None,
        notes: str | None = None,
        status: Literal["proposed", "approved", "paused", "stopped"] | None = None,
        status_note: str | None = None,
    ) -> dict[str, Any]:
        """Add a rehab prescription item or change one. Every change is kept in its history.

        Args:
            exercise_id: The exercise; add the user's own with add_exercise first if needed.
            sets: Number of sets.
            reps: Reps or hold, like 10, 3x30s hold or 2 minutes.
            times_per_week: 7 means daily, 14 twice a day.
            notes: Cues or limits, like pain-free range only.
            status: New items start as proposed. Use approved only when the user says their doctor or
                physio approved it.
            status_note: Who approved, paused or stopped it, and when.
        """
        return storage.set_rehab_item(exercise_id, sets, reps, times_per_week, notes, status, status_note)

    @server.tool(annotations=READ_ONLY)
    @_readable_errors
    def list_rehab(include_stopped: bool = False, with_history: bool = False) -> dict[str, Any]:
        """The rehab prescription, approved items first, optionally with each item's change history."""
        return storage.list_rehab(include_stopped, with_history)

    @server.tool()
    @_readable_errors
    def set_restriction(tag: str, note: str | None = None, until_date: str | None = None) -> dict[str, Any]:
        """Rule out a kind of movement until it's lifted or until_date passes.

        Args:
            tag: One of jumping, running, impact, pivoting, deep_knee_flexion, knee_dominant, single_leg, kneeling.
            note: Why, like 'no jumping until the 6-month review'.
            until_date: YYYY-MM-DD it ends, if known.
        """
        return storage.set_restriction(tag, note, until_date)

    @server.tool()
    @_readable_errors
    def lift_restriction(tag: str, note: str | None = None) -> dict[str, Any]:
        """End a restriction from today, for example when the user says their doctor cleared it."""
        return storage.lift_restriction(tag, note)

    @server.tool(annotations=READ_ONLY)
    @_readable_errors
    def list_restrictions(include_lifted: bool = False) -> dict[str, Any]:
        """Active restrictions and the meaning of every movement tag."""
        return storage.list_restrictions(include_lifted)

    # -- sessions --

    @server.tool()
    @_readable_errors
    def schedule_session(
        on_date: str, start_time: str, duration_minutes: int, title: str, exercises: list[dict[str, Any]]
    ) -> dict[str, Any]:
        """Plan a workout or rehab session. It's refused if it clashes with busy time or another session,
        includes a restricted exercise, or includes rehab that isn't approved.

        Args:
            on_date: YYYY-MM-DD.
            start_time: 24-hour HH:MM.
            duration_minutes: 5 to 300.
            title: Short name, like Rehab + upper body.
            exercises: In order, each {"exercise_id": ..., "sets": 3, "reps": "10", "load": "8 kg"}; only
                exercise_id is required.
        """
        return storage.schedule_session(on_date, start_time, duration_minutes, title, exercises)

    @server.tool()
    @_readable_errors
    def update_session(
        session_id: int,
        on_date: str | None = None,
        start_time: str | None = None,
        duration_minutes: int | None = None,
        title: str | None = None,
        exercises: list[dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        """Move or change a planned session. Exercises, if given, replace the whole list. Same checks as schedule_session."""
        return storage.update_session(session_id, on_date, start_time, duration_minutes, title, exercises)

    @server.tool(annotations=DESTRUCTIVE)
    @_readable_errors
    def delete_session(session_id: int) -> dict[str, Any]:
        """Delete a session and its log. To record a missed session, use log_session with skipped instead."""
        return storage.delete_session(session_id)

    @server.tool()
    @_readable_errors
    def log_session(
        session_id: int,
        status: Literal["done", "partial", "skipped", "planned"],
        note: str | None = None,
        completed_exercises: list[str] | None = None,
        pain: int | None = None,
        swelling: Literal["none", "mild", "moderate", "severe"] | None = None,
        area: str = "knee",
    ) -> dict[str, Any]:
        """Record how a session went. planned undoes a log.

        Args:
            session_id: From get_week.
            status: done, partial (list completed_exercises), skipped, or planned to undo.
            note: How it felt, why it was skipped.
            completed_exercises: For partial: exercise ids that were done.
            pain: 0 to 10 afterwards, if the user said.
            swelling: Afterwards, if the user said.
            area: Body area for pain and swelling.
        """
        return storage.log_session(session_id, status, note, completed_exercises, pain, swelling, area)

    @server.tool()
    @_readable_errors
    def log_symptoms(
        pain: int,
        swelling: Literal["none", "mild", "moderate", "severe"] = "none",
        area: str = "knee",
        on_date: str | None = None,
        note: str | None = None,
    ) -> dict[str, Any]:
        """Record pain (0 to 10) and swelling on any day, with or without a session. Leave on_date out for today."""
        return storage.log_symptoms(pain, swelling, area, on_date, note)

    @server.tool(annotations=READ_ONLY)
    @_readable_errors
    def get_week(date: str | None = None) -> dict[str, Any]:
        """The Monday-to-Sunday week containing date: busy time, sessions with ids and exercises, symptoms,
        how many times each approved rehab item is scheduled against its weekly target, and active restrictions."""
        return storage.get_week(date)

    @server.tool(annotations=READ_ONLY)
    @_readable_errors
    def progress(start_date: str | None = None, end_date: str | None = None) -> dict[str, Any]:
        """Exact counts for a period (default: the last 4 weeks): sessions done, partial, skipped and not logged,
        rehab done against target, and weekly pain and swelling."""
        return storage.progress(start_date, end_date)

    # -- recovery --

    @server.tool()
    @_readable_errors
    def set_recovery_profile(
        surgery_date: str | None = None, procedure: str | None = None,
        operated_side: Literal["left", "right"] | None = None,
    ) -> dict[str, Any]:
        """Save or show the surgery date, the procedure and which knee, used for "week N after surgery" in reports.
        Call with nothing to just read it."""
        return storage.set_recovery_profile(surgery_date, procedure, operated_side)

    @server.tool()
    @_readable_errors
    def log_measurement(
        metric: str,
        value: float,
        side: Literal["operated", "other"] | None = "operated",
        unit: str | None = None,
        on_date: str | None = None,
        note: str | None = None,
    ) -> dict[str, Any]:
        """Record a recovery measurement and get its trend.

        Args:
            metric: knee_flexion (degrees bent), extension_deficit (degrees short of straight; 0 = straight),
                thigh_circumference (cm), knee_circumference (cm, swelling), single_leg_balance (seconds),
                body_weight (kg), or another name with a unit.
            value: The number.
            side: operated or other leg; leave out (null) for whole-body measures like weight.
            unit: Only for metrics not listed above.
            on_date: YYYY-MM-DD; leave out for today.
            note: Who measured it or how, like "physio, goniometer".
        """
        return storage.log_measurement(metric, value, side, unit, on_date, note)

    @server.tool(annotations=READ_ONLY)
    @_readable_errors
    def measurement_history(
        metric: str | None = None, start_date: str | None = None, end_date: str | None = None
    ) -> dict[str, Any]:
        """Measurements over time per metric and leg: every entry, first, latest, change and whether it's better or worse."""
        return storage.measurement_history(metric, start_date, end_date)

    @server.tool()
    @_readable_errors
    def record_workout(
        title: str,
        exercises: list[dict[str, Any]],
        on_date: str | None = None,
        start_time: str | None = None,
        duration_minutes: int = 30,
        status: Literal["done", "partial"] = "done",
        note: str | None = None,
        completed_exercises: list[str] | None = None,
        pain: int | None = None,
        swelling: Literal["none", "mild", "moderate", "severe"] | None = None,
        area: str = "knee",
    ) -> dict[str, Any]:
        """Save a workout that already happened but wasn't planned. It's always saved; anything a planned
        session would have refused (a restricted or unapproved exercise) comes back as a warning to raise.

        Args:
            title: Short name, like Evening rehab.
            exercises: Each {"exercise_id": ..., "sets": 3, "reps": "15", "load": "..."}.
            on_date: YYYY-MM-DD; leave out for today.
            start_time: 24-hour HH:MM; can be left out for today (it ended just now).
            duration_minutes: How long it took.
            status: done, or partial with completed_exercises.
            note: How it went.
            completed_exercises: For partial: exercise ids that were done.
            pain: 0 to 10 afterwards, if the user said.
            swelling: Afterwards, if the user said.
            area: Body area for pain and swelling.
        """
        return storage.record_workout(title, exercises, on_date, start_time, duration_minutes, status, note,
                                      completed_exercises, pain, swelling, area)

    @server.tool()
    @_readable_errors
    def add_appointment(
        on_date: str, with_whom: str, start_time: str | None = None, purpose: str | None = None
    ) -> dict[str, Any]:
        """Save a doctor or physio appointment. With calendar writing on, a reminder to prepare goes in the
        Workouts calendar at 20:00 the evening before."""
        return storage.add_appointment(on_date, with_whom, start_time, purpose)

    @server.tool()
    @_readable_errors
    def update_appointment(
        appointment_id: int,
        on_date: str | None = None,
        start_time: str | None = None,
        with_whom: str | None = None,
        purpose: str | None = None,
        status: Literal["upcoming", "done", "cancelled"] | None = None,
        outcome: str | None = None,
    ) -> dict[str, Any]:
        """Move or cancel an appointment, or after it, mark it done with what the doctor said in outcome."""
        return storage.update_appointment(appointment_id, on_date, start_time, with_whom, purpose, status, outcome)

    @server.tool(annotations=READ_ONLY)
    @_readable_errors
    def list_appointments(include_past: bool = False) -> dict[str, Any]:
        """Upcoming appointments, or all of them with outcomes."""
        return storage.list_appointments(include_past)

    @server.tool()
    @_readable_errors
    def add_visit_note(
        text: str, kind: Literal["question", "concern", "update"] = "question", appointment_id: int | None = None
    ) -> dict[str, Any]:
        """Save something to raise with the doctor: a question, a concern (symptom, clicking, giving way) or an
        update. Use it whenever the user mentions one, unprompted. Written in the user's words, with dates."""
        return storage.add_visit_note(text, kind, appointment_id)

    @server.tool(annotations=READ_ONLY)
    @_readable_errors
    def list_visit_notes(include_resolved: bool = False) -> dict[str, Any]:
        """Points saved for the doctor that haven't been answered yet."""
        return storage.list_visit_notes(include_resolved)

    @server.tool()
    @_readable_errors
    def resolve_visit_note(note_id: int, answer: str | None = None) -> dict[str, Any]:
        """Mark a point as dealt with, with the doctor's answer."""
        return storage.resolve_visit_note(note_id, answer)

    @server.tool()
    @_readable_errors
    def visit_report(appointment_id: int | None = None, open_file: bool = False) -> dict[str, Any]:
        """Prepare for a doctor visit (default: the next one). Covers the time since the last visit: talking points
        generated from the data, the user's saved notes, rehab done against prescription, pain and swelling,
        measurements, rehab items waiting for approval and current restrictions. Also saves a printable page to
        show the doctor; open_file opens it in the browser."""
        return storage.visit_report(appointment_id, open_file)

    # -- Mac Calendar --

    @server.tool(annotations=READ_ONLY)
    @_readable_errors
    def calendar_status() -> dict[str, Any]:
        """Whether Calendar access is granted, which calendars are read for busy times, whether sessions are
        written to the Workouts calendar, and the calendars on this Mac."""
        return storage.calendar_status()

    @server.tool()
    @_readable_errors
    def set_calendar_sync(
        read_calendars: list[str] | None = None,
        write_sessions: bool | None = None,
        alert_minutes: int | None = None,
        reminder_style: Literal["plain", "cheer", "savage"] | None = None,
        reminder_lines: list[str] | None = None,
    ) -> dict[str, Any]:
        """Turn on or change Mac Calendar sync. The first time, macOS asks the user to allow access.

        Args:
            read_calendars: Calendar names whose events count as busy time, such as Work. Replaces the list;
                [] stops reading. All-day events, events marked free and declined invitations are ignored.
            write_sessions: Add planned sessions to a Workouts calendar (created if needed) and keep them
                updated when sessions change or are logged.
            alert_minutes: Reminder before each planned session; 0 for an alert at the start time.
            reminder_style: How planned sessions are titled: plain (just the name), cheer (encouraging) or savage
                (funny and harsh). After a bad knee report, the titles switch to "go easy" by themselves.
            reminder_lines: The user's own lines, up to 80 characters each, mixed in with the built-in ones.
                Replaces their previous lines; [] removes them. Never write one that urges training through pain.
        """
        return storage.set_calendar_sync(read_calendars, write_sessions, alert_minutes, reminder_style, reminder_lines)

    @server.tool()
    @_readable_errors
    def sync_calendar(start_date: str | None = None, days: int = 14) -> dict[str, Any]:
        """Re-read busy times now, write any sessions waiting to go to the calendar, and list planned sessions
        that now clash with something."""
        return storage.sync_calendar(start_date, days)

    @server.tool(annotations=READ_ONLY)
    @_readable_errors
    def backup_status() -> dict[str, Any]:
        """Report whether the automatic backup is working."""
        return backup_health(storage.settings)

    return server


def backup_if_due(settings: Settings) -> None:
    """Back up on startup when the last backup is old. A failure never stops the server starting."""
    try:
        run_backup(settings)
    except (PlannerError, sqlite3.Error, OSError) as error:
        print(f"Backup failed: {error}", file=sys.stderr)


def main() -> None:
    settings = load_settings()
    calendar = MacCalendar(settings.data_dir / APP_NAME) if sys.platform == "darwin" else None
    storage = Storage(settings, calendar=calendar)
    backup_if_due(settings)
    create_server(storage).run()


if __name__ == "__main__":
    main()

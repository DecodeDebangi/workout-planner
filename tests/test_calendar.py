"""Calendar sync against a fake calendar; the real one is never touched by tests."""

from datetime import datetime, timedelta

import pytest

from tests.conftest import NOW
from workout_planner.calendar import _source_hash
from workout_planner.errors import PlannerError
from workout_planner.storage import Storage


class FakeCalendar:
    def __init__(self) -> None:
        self.access = "not_determined"
        self.grant = "full"
        self.list = [
            {"id": "work", "title": "Work", "account": "Exchange", "writable": True},
            {"id": "home", "title": "Home", "account": "iCloud", "writable": True},
        ]
        self.busy: list[dict] = []
        self.written: dict[str, dict] = {}
        self.calendar_id: str | None = None
        self.reads = 0
        self.fail = False

    def status(self) -> str:
        return self.access

    def request_access(self) -> str:
        self.access = self.grant
        return self.access

    def calendars(self) -> list[dict]:
        return self.list + ([{"id": "wk", "title": "Workouts", "account": "iCloud", "writable": True}]
                            if self.calendar_id else [])

    def events(self, calendar_ids, start, end) -> list[dict]:
        if self.fail:
            raise PlannerError("helper broke")
        self.reads += 1
        return [e for e in self.busy if e["calendar_id"] in calendar_ids and e["start"] < end and e["end"] > start]

    def apply(self, calendar_id, upserts, deletes) -> dict:
        if self.fail:
            raise PlannerError("helper broke")
        self.calendar_id = "wk"
        ids = {}
        for item in upserts:
            event_id = item["event_id"] or f"ev{len(self.written) + 1}"
            self.written[event_id] = item
            ids[item["key"]] = event_id
        for event_id in deletes:
            self.written.pop(event_id, None)
        return {"calendar_id": "wk", "events": ids}


def meeting(title, start, end, calendar_id="work", **extra) -> dict:
    return {"calendar_id": calendar_id, "calendar": "Work", "title": title, "start": start, "end": end,
            "all_day": False, "free": False, "declined": False, **extra}


class Clock:
    def __init__(self) -> None:
        self.now = NOW

    def __call__(self) -> datetime:
        return self.now


@pytest.fixture
def fake() -> FakeCalendar:
    return FakeCalendar()


@pytest.fixture
def clock() -> Clock:
    return Clock()


@pytest.fixture
def cal(settings, fake, clock) -> Storage:
    return Storage(settings, now=clock, calendar=fake)


def free(storage: Storage, date: str) -> list[tuple[str, str]]:
    return [(s["start"], s["end"]) for s in storage.free_slots(date, days=1)["days"][0]["free"]]


def test_first_use_asks_for_access(cal: Storage, fake: FakeCalendar) -> None:
    status = cal.set_calendar_sync(read_calendars=["work"])
    assert status["access"] == "full"
    assert status["reading_busy_times_from"] == ["Work"]


def test_denied_access_is_explained(cal: Storage, fake: FakeCalendar) -> None:
    fake.grant = "denied"
    with pytest.raises(PlannerError, match="System Settings"):
        cal.set_calendar_sync(read_calendars=["Work"])


def test_unknown_calendar_lists_the_real_ones(cal: Storage) -> None:
    with pytest.raises(PlannerError, match="Home, Work"):
        cal.set_calendar_sync(read_calendars=["Office"])


def test_meetings_become_busy_time(cal: Storage, fake: FakeCalendar) -> None:
    fake.busy = [
        meeting("Sprint review", "2026-12-15T07:00", "2026-12-15T08:00"),
        meeting("Offsite", "2026-12-15T00:00", "2026-12-16T00:00", all_day=True),
        meeting("Focus time", "2026-12-15T12:00", "2026-12-15T13:00", free=True),
        meeting("Declined", "2026-12-15T19:00", "2026-12-15T20:00", declined=True),
        meeting("Late call", "2026-12-15T21:00", "2026-12-15T23:30"),
    ]
    cal.set_calendar_sync(read_calendars=["Work"])
    assert free(cal, "2026-12-15") == [("06:00", "07:00"), ("08:00", "21:00")]
    with pytest.raises(PlannerError, match="Sprint review"):
        cal.schedule_session("2026-12-15", "07:30", 30, "Rehab", [{"exercise_id": "Pushups"}])


def test_busy_times_are_cached_then_refreshed(cal: Storage, fake: FakeCalendar, clock: Clock) -> None:
    cal.set_calendar_sync(read_calendars=["Work"])
    reads = fake.reads
    free(cal, "2026-12-16")
    assert fake.reads == reads
    fake.busy = [meeting("New meeting", "2026-12-16T19:00", "2026-12-16T20:00")]
    clock.now = NOW + timedelta(minutes=20)
    assert ("18:00", "22:00") not in free(cal, "2026-12-16")
    assert fake.reads == reads + 1


def test_new_meetings_show_up_as_clashes(cal: Storage, fake: FakeCalendar, clock: Clock) -> None:
    cal.set_calendar_sync(read_calendars=["Work"])
    session = cal.schedule_session("2026-12-16", "19:00", 45, "Gym", [{"exercise_id": "Pushups"}])["session"]
    fake.busy = [meeting("Team dinner", "2026-12-16T19:30", "2026-12-16T22:00")]
    report = cal.sync_calendar()
    assert report["clashes"][0]["session_id"] == session["id"]
    assert "Team dinner" in report["clashes"][0]["clashes_with"][0]
    assert cal.get_week("2026-12-16")["clashes"][0]["title"] == "Gym"


def test_sessions_are_written_updated_and_removed(cal: Storage, fake: FakeCalendar) -> None:
    cal.set_calendar_sync(write_sessions=True, alert_minutes=10)
    first = cal.schedule_session(
        "2026-12-16", "19:00", 45, "Gym", [{"exercise_id": "Pushups", "sets": 3, "reps": "12"}]
    )["session"]
    (event_id, event), = fake.written.items()
    assert event["title"] == "Gym" and event["start"] == "2026-12-16T19:00" and event["end"] == "2026-12-16T19:45"
    assert event["alert_minutes"] == 10 and "Pushups — 3×12" in event["notes"]

    cal.update_session(first["id"], start_time="20:00")
    assert fake.written[event_id]["start"] == "2026-12-16T20:00"

    today = cal.schedule_session("2026-12-14", "07:20", 20, "Rehab", [{"exercise_id": "Pushups"}])["session"]
    cal.log_session(today["id"], "done")
    logged = next(e for e in fake.written.values() if e["key"] == str(today["id"]))
    assert logged["title"] == "✓ Rehab" and logged["alert_minutes"] is None

    cal.delete_session(first["id"])
    assert event_id not in fake.written


def test_turning_writing_on_adds_existing_future_sessions(cal: Storage, fake: FakeCalendar) -> None:
    cal.schedule_session("2026-12-16", "19:00", 45, "Gym", [{"exercise_id": "Pushups"}])
    assert fake.written == {}
    cal.set_calendar_sync(write_sessions=True)
    assert [e["title"] for e in fake.written.values()] == ["Gym"]


def test_calendar_failures_never_lose_a_session(cal: Storage, fake: FakeCalendar) -> None:
    cal.set_calendar_sync(read_calendars=["Work"], write_sessions=True)
    fake.fail = True
    result = cal.schedule_session("2026-12-16", "19:00", 45, "Gym", [{"exercise_id": "Pushups"}])
    assert result["session"]["id"] and "wasn't updated" in result["calendar_warnings"][-1]
    assert cal.calendar_status()["sessions_waiting_to_be_written"] == 1
    fake.fail = False
    cal.sync_calendar()
    assert cal.calendar_status()["sessions_waiting_to_be_written"] == 0
    assert len(fake.written) == 1


def test_the_workouts_calendar_cannot_be_read_as_busy(cal: Storage, fake: FakeCalendar) -> None:
    cal.set_calendar_sync(write_sessions=True)
    cal.schedule_session("2026-12-16", "19:00", 45, "Gym", [{"exercise_id": "Pushups"}])
    with pytest.raises(PlannerError, match="Workouts calendar"):
        cal.set_calendar_sync(read_calendars=["Workouts"])


def test_without_a_calendar_planning_still_works(storage: Storage) -> None:
    assert storage.calendar_status()["available"] is False
    with pytest.raises(PlannerError, match="macOS"):
        storage.sync_calendar()


def test_helper_source_is_packaged() -> None:
    assert len(_source_hash()) == 64

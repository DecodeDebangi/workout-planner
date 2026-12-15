from datetime import datetime

import pytest

from tests.conftest import NOW
from tests.test_calendar import FakeCalendar, meeting
from workout_planner.storage import Storage


class Clock:
    def __init__(self) -> None:
        self.now = NOW

    def __call__(self) -> datetime:
        return self.now


@pytest.fixture
def clock() -> Clock:
    return Clock()


@pytest.fixture
def st(settings, clock) -> Storage:
    return Storage(settings, now=clock)


def flags(storage: Storage) -> str:
    return "\n".join(storage.check_in()["flags"])


def test_quiet_day(st: Storage) -> None:
    st.log_symptoms(1)
    result = st.check_in()
    assert result["flags"] == ["Nothing planned today and nothing pending."]
    assert result["weekday"] == "Monday" and result["free_time_left_today"][0]["start"] == "07:15"


def test_session_timing_and_unlogged(st: Storage, clock: Clock) -> None:
    clock.now = datetime(2026, 12, 12, 9, 0)
    st.schedule_session("2026-12-12", "10:00", 30, "Saturday rehab", [{"exercise_id": "Pushups"}])
    clock.now = datetime(2026, 12, 14, 7, 10)
    st.schedule_session("2026-12-14", "07:30", 20, "Morning", [{"exercise_id": "Pushups"}])
    st.log_symptoms(2)
    result = st.check_in()
    assert result["today_sessions"][0]["timing"] == "starts in 20 minutes"
    assert [s["title"] for s in result["unlogged_sessions"]] == ["Saturday rehab"]
    assert "1 past session(s) not logged" in "\n".join(result["flags"])
    clock.now = datetime(2026, 12, 14, 8, 0)
    result = st.check_in()
    assert result["today_sessions"][0]["timing"] == "finished, not logged yet"
    assert len(result["unlogged_sessions"]) == 2


def test_knee_flags(st: Storage, clock: Clock) -> None:
    assert "No pain or swelling logged" in flags(st)
    clock.now = datetime(2026, 12, 13, 21, 0)
    st.log_symptoms(6, "moderate", note="after stairs")
    clock.now = NOW
    assert "Knee was bad on 2026-12-13 (pain 6/10, swelling moderate)" in flags(st)


def test_daily_rehab_missing_today(st: Storage) -> None:
    heel = st.add_exercise("Heel slides", "rehab")["id"]
    st.set_rehab_item(heel, times_per_week=7, status="approved", status_note="Physio")
    st.log_symptoms(1)
    assert "Daily rehab not in any session today: Heel slides." in flags(st)
    st.schedule_session("2026-12-14", "07:30", 20, "Rehab", [{"exercise_id": heel}])
    assert "Daily rehab" not in flags(st)


def test_many_missing_rehab_items_are_summarised(st: Storage) -> None:
    for name in ("Quad sets", "Heel slides", "Calf raises", "Bridges", "Clams"):
        item = st.add_exercise(name, "rehab")["id"]
        st.set_rehab_item(item, times_per_week=7, status="approved", status_note="Physio")
    assert "5 daily rehab exercises aren't in any session today (such as Bridges, Calf raises, Clams)" in flags(st)


def test_appointments_restrictions_and_clashes(settings, clock: Clock) -> None:
    fake = FakeCalendar()
    st = Storage(settings, now=clock, calendar=fake)
    st.log_symptoms(1)
    st.add_appointment("2026-12-15", "Dr Rao")
    st.set_restriction("running", until_date="2026-12-18")
    st.set_calendar_sync(read_calendars=["Work"])
    st.schedule_session("2026-12-14", "19:00", 45, "Gym", [{"exercise_id": "Pushups"}])
    fake.busy = [meeting("Late call", "2026-12-14T19:00", "2026-12-14T20:00")]
    st.sync_calendar()
    text = flags(st)
    assert "Appointment with Dr Rao tomorrow: offer to prepare the visit report." in text
    assert "running restriction is set to end on 2026-12-18" in text
    assert "Gym on 2026-12-14 at 19:00 now clashes with Late call" in text
    clock.now = datetime(2026, 12, 16, 9, 0)
    assert "on 2026-12-15 isn't recorded: ask what the doctor said" in flags(st)

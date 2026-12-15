import pytest

from tests.conftest import NOW
from tests.test_calendar import FakeCalendar
from workout_planner.errors import PlannerError
from workout_planner.nudges import GYM_MORNING_SAVAGE, LINES, SORE, pick_line
from workout_planner.storage import Storage


@pytest.fixture
def fake() -> FakeCalendar:
    return FakeCalendar()


@pytest.fixture
def st(settings, fake) -> Storage:
    storage = Storage(settings, now=lambda: NOW, calendar=fake)
    storage.set_calendar_sync(write_sessions=True)
    return storage


def rehab(st: Storage, day: str, time: str = "19:00") -> dict:
    if not st.list_rehab()["items"]:
        heel = st.add_exercise("Heel slides", "rehab")["id"]
        st.set_rehab_item(heel, times_per_week=7, status="approved", status_note="Physio")
    return st.schedule_session(day, time, 20, "Rehab", [{"exercise_id": "mine_heel_slides"}])["session"]


def title(fake: FakeCalendar, session: dict) -> str:
    return next(e["title"] for e in fake.written.values() if e["key"] == str(session["id"]))


def test_plain_is_the_default(st: Storage, fake: FakeCalendar) -> None:
    assert title(fake, rehab(st, "2026-12-16")) == "Rehab"


def test_turning_it_on_retitles_existing_events(st: Storage, fake: FakeCalendar) -> None:
    session = rehab(st, "2026-12-16")
    status = st.set_calendar_sync(reminder_style="savage")
    line, name = title(fake, session).split(" · ")
    assert line in LINES["savage"]["knee"] and name == "Rehab"
    assert status["next_reminder_titles"] == [title(fake, session)]
    assert len(fake.written) == 1
    st.update_session(session["id"], start_time="20:00")
    assert title(fake, session).startswith(line)
    st.set_calendar_sync(reminder_style="plain")
    assert title(fake, session) == "Rehab"


def test_gym_sessions_get_no_knee_jokes(st: Storage, fake: FakeCalendar) -> None:
    st.set_calendar_sync(reminder_style="savage")
    for day in ("2026-12-16", "2026-12-17", "2026-12-18"):
        gym = st.schedule_session(day, "19:00", 30, "Gym", [{"exercise_id": "Pushups"}])["session"]
        assert title(fake, gym).split(" · ")[0] in LINES["savage"]["gym"]
    mornings = {pick_line("savage", [], n, False, 7 * 60, False) for n in range(50)}
    assert set(GYM_MORNING_SAVAGE) <= mornings and not mornings & set(LINES["savage"]["morning"])


def test_wake_up_lines_only_in_the_morning() -> None:
    morning = {pick_line("savage", [], n, True, 7 * 60, False) for n in range(50)}
    evening = {pick_line("savage", [], n, True, 19 * 60, False) for n in range(50)}
    assert set(LINES["savage"]["morning"]) <= morning
    assert not set(LINES["savage"]["morning"]) & evening


def test_a_sore_knee_softens_the_next_two_days(st: Storage, fake: FakeCalendar) -> None:
    st.set_calendar_sync(reminder_style="savage")
    soon, later = rehab(st, "2026-12-15"), rehab(st, "2026-12-18")
    st.log_symptoms(6, "moderate")
    assert title(fake, soon) == f"{SORE} · Rehab"
    assert title(fake, later).split(" · ")[0] in LINES["savage"]["knee"]
    st.log_symptoms(1)
    assert title(fake, soon).split(" · ")[0] in LINES["savage"]["knee"]


def test_own_lines_are_mixed_in(st: Storage) -> None:
    status = st.set_calendar_sync(reminder_style="savage", reminder_lines=["Uth ja, ghutna theek kar"])
    assert status["own_reminder_lines"] == ["Uth ja, ghutna theek kar"]
    assert "Uth ja, ghutna theek kar" in {
        pick_line("savage", status["own_reminder_lines"], n, True, 19 * 60, False) for n in range(50)}
    with pytest.raises(PlannerError, match="too long"):
        st.set_calendar_sync(reminder_lines=["x" * 81])
    with pytest.raises(PlannerError, match="plain, cheer, savage"):
        st.set_calendar_sync(reminder_style="evil")


def test_logged_sessions_drop_the_joke(st: Storage, fake: FakeCalendar) -> None:
    st.set_calendar_sync(reminder_style="savage")
    session = rehab(st, "2026-12-14", "07:20")
    st.log_session(session["id"], "done")
    assert title(fake, session) == "✓ Rehab"


def test_every_line_fits_a_notification() -> None:
    for style in LINES.values():
        for lines in style.values():
            assert all(len(line) <= 50 for line in lines)

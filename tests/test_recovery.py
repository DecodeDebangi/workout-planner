from datetime import datetime

import pytest

from tests.conftest import NOW
from tests.test_calendar import FakeCalendar
from workout_planner.errors import PlannerError
from workout_planner.storage import Storage


def at(day: str, time: str = "21:00") -> datetime:
    return datetime.fromisoformat(f"{day}T{time}")


class Clock:
    def __init__(self) -> None:
        self.now = NOW

    def __call__(self) -> datetime:
        return self.now


@pytest.fixture
def clock() -> Clock:
    return Clock()


@pytest.fixture
def rec(settings, clock) -> Storage:
    return Storage(settings, now=clock)


def test_profile_counts_weeks_since_surgery(rec: Storage) -> None:
    profile = rec.set_recovery_profile("2026-09-14", "ACL reconstruction", "right")
    assert profile["days_since_surgery"] == 91 and profile["week_after_surgery"] == 14
    assert rec.set_recovery_profile()["procedure"] == "ACL reconstruction"
    with pytest.raises(PlannerError, match="future"):
        rec.set_recovery_profile("2027-01-01")


def test_measurements_and_trends(rec: Storage, clock: Clock) -> None:
    clock.now = at("2026-12-01")
    rec.log_measurement("knee_flexion", 110, note="physio")
    rec.log_measurement("Knee flexion", 135, side="other")
    clock.now = at("2026-12-13")
    history = rec.log_measurement("knee_flexion", 122)["measurements"]
    operated = next(m for m in history if m["side"] == "operated")
    assert (operated["first"]["value"], operated["latest"]["value"], operated["change"]) == (110, 122, 12)
    assert operated["direction"] == "better"
    rec.log_measurement("extension_deficit", 3)
    assert rec.log_measurement("extension_deficit", 5)["measurements"][0]["direction"] == "worse"
    rec.log_measurement("step_down_reps", 12, unit="reps")
    with pytest.raises(PlannerError, match="unit"):
        rec.log_measurement("hop_distance", 80)
    with pytest.raises(PlannerError, match="between 0 and 170"):
        rec.log_measurement("knee_flexion", 400)
    with pytest.raises(PlannerError, match="degrees"):
        rec.log_measurement("knee_flexion", 100, unit="cm")


def test_unplanned_workouts_are_recorded_with_warnings(rec: Storage, clock: Clock) -> None:
    rec.set_restriction("jumping", "Not before 6 months")
    clock.now = at("2026-12-14", "19:40")
    result = rec.record_workout(
        "Evening rehab", [{"exercise_id": "Pushups", "sets": 3, "reps": "12"},
                          {"exercise_id": "Box_Jump_Multiple_Response"}],
        duration_minutes=40, pain=4, swelling="mild", note="knee clicked on the stairs after",
    )
    assert result["session"]["status"] == "done" and result["session"]["start"] == "19:00"
    assert "restricted" in result["warnings"][0]
    week = rec.get_week()
    assert week["days"][0]["symptoms"][0]["pain"] == 4
    with pytest.raises(PlannerError, match="already happened"):
        rec.record_workout("Later", [{"exercise_id": "Pushups"}], on_date="2026-12-20")
    with pytest.raises(PlannerError, match="start_time"):
        rec.record_workout("Yesterday", [{"exercise_id": "Pushups"}], on_date="2026-12-13")


def test_notes_and_appointments(rec: Storage) -> None:
    appointment = rec.add_appointment("2026-12-15", "Dr Rao (orthopaedic)", "11:30", "3-month review")["appointment"]
    assert appointment["days_away"] == 1
    assert rec.get_week()["appointments_next_7_days"][0]["with"] == "Dr Rao (orthopaedic)"
    rec.add_visit_note("Can I start the stationary bike with resistance?")
    rec.add_visit_note("Knee clicks going downstairs since Dec 10", kind="concern", appointment_id=appointment["id"])
    assert rec.get_week()["open_points_for_doctor"] == 2

    done = rec.update_appointment(appointment["id"], status="done", outcome="Bike OK at low resistance.")
    assert "set_rehab_item" in done["next_steps"]
    remaining = rec.list_visit_notes()["notes"]
    assert [n["text"] for n in remaining] == ["Can I start the stationary bike with resistance?"]
    rec.resolve_visit_note(remaining[0]["id"], "Yes, low resistance")
    assert rec.list_visit_notes()["notes"] == []
    assert rec.list_appointments()["appointments"] == []
    assert rec.list_appointments(include_past=True)["appointments"][0]["outcome"] == "Bike OK at low resistance."


def test_visit_report_covers_what_to_raise(rec: Storage, clock: Clock, settings) -> None:
    rec.set_recovery_profile("2026-09-14", "ACL reconstruction", "right")
    heel = rec.add_exercise("Heel slides", "rehab", tags=["knee_dominant"])["id"]
    rec.set_rehab_item(heel, sets=3, reps="15", times_per_week=7, status="approved", status_note="Physio, Nov")
    rec.set_rehab_item("Goblet_Squat", sets=3, reps="10", times_per_week=2)
    rec.set_restriction("running", "Until the 3-month review")

    for day, pain, swelling in [("2026-11-24", 2, "none"), ("2026-11-26", 2, "none"),
                                ("2026-12-08", 5, "moderate"), ("2026-12-10", 4, "mild")]:
        clock.now = at(day)
        rec.record_workout("Rehab", [{"exercise_id": heel}], start_time="20:00", duration_minutes=20,
                           pain=pain, swelling=swelling, note="stairs hurt" if pain >= 5 else None)
    clock.now = at("2026-12-11")
    skipped = rec.schedule_session("2026-12-12", "09:00", 20, "Rehab", [{"exercise_id": heel}])["session"]
    clock.now = at("2026-12-12")
    rec.log_session(skipped["id"], "skipped", note="Travelling")
    rec.log_measurement("knee_flexion", 118)
    clock.now = at("2026-12-13")
    rec.add_appointment("2026-12-15", "Dr Rao", "11:30", "3-month review")
    rec.add_visit_note("Knee clicks going downstairs", kind="concern")

    report = rec.visit_report()
    points = "\n".join(f"{p['topic']}: {p['point']}" for p in report["talking_points"])
    assert "Concern: Knee clicks going downstairs" in points
    assert "Ask whether to start Goblet Squat" in points
    assert "running, jogging and sprinting" in points
    assert "Pain has gone up" in points and "2026-12-08 (5/10, stairs hurt)" in points
    assert "Moderate or severe swelling on 2026-12-08" in points
    assert "Heel slides: done 4 of about" in points
    assert "2026-12-12 Rehab (Travelling)" in points
    assert "straightening (extension)" in points and "knee bend" not in points.split("Ask to have")[1].split(" measured")[0]
    assert report["profile"]["week_after_surgery"] == 13
    page = (settings.data_dir / "reports" / "visit-2026-12-15.html").read_text()
    assert "Visit on 2026-12-15 with Dr Rao" in page and "Knee clicks going downstairs" in page
    assert report["report_file"].endswith("visit-2026-12-15.html")


def test_report_without_any_appointment(rec: Storage) -> None:
    report = rec.visit_report()
    assert report["appointment"] is None
    assert report["talking_points"][-1]["topic"] == "Next steps"


def test_prep_reminder_goes_in_the_calendar(settings, clock) -> None:
    fake = FakeCalendar()
    rec = Storage(settings, now=clock, calendar=fake)
    rec.set_calendar_sync(write_sessions=True)
    appointment = rec.add_appointment("2026-12-15", "Dr Rao", "11:30", "3-month review")["appointment"]
    (event_id, event), = fake.written.items()
    assert event["start"] == "2026-12-14T20:00" and "visit report" in event["title"]
    assert event["alert_minutes"] == 0 and "Dr Rao at 11:30" in event["notes"]
    rec.update_appointment(appointment["id"], status="cancelled")
    assert fake.written == {}

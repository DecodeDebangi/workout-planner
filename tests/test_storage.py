import pytest

from workout_planner.errors import PlannerError
from workout_planner.storage import Storage

PUSHUP = "Pushups"
SQUAT = "Goblet_Squat"


def slots(storage: Storage, date: str) -> list[tuple[str, str]]:
    day = storage.free_slots(date, days=1)["days"][0]
    return [(slot["start"], slot["end"]) for slot in day["free"]]


def test_library_exercises_exist(storage: Storage) -> None:
    assert storage.get_exercise(PUSHUP)["name"] == "Pushups"
    assert storage.get_exercise(SQUAT)["images"]


def test_free_slots_skip_office_commute_and_the_past(office: Storage) -> None:
    # Monday 07:10 now: the morning gap runs from 07:15 to the commute at 08:15.
    assert slots(office, "2026-12-14") == [("07:15", "08:15"), ("18:45", "22:00")]
    assert slots(office, "2026-12-15") == [("06:00", "08:15"), ("18:45", "22:00")]
    assert slots(office, "2026-12-19") == [("06:00", "22:00")]
    assert office.free_slots("2026-12-01")["days"] == []


def test_skipping_a_weekly_block_for_one_day(office: Storage) -> None:
    block_id = office.get_availability()["weekly_busy"]["Tuesday"][0]["id"]
    office.remove_busy_block(block_id, on_date="2026-12-15", note="Holiday")
    assert slots(office, "2026-12-15") == [("06:00", "22:00")]
    assert slots(office, "2026-12-22") == [("06:00", "08:15"), ("18:45", "22:00")]
    with pytest.raises(PlannerError, match="Wednesday"):
        office.remove_busy_block(block_id, on_date="2026-12-16")


def test_schedule_refuses_clashes(office: Storage) -> None:
    with pytest.raises(PlannerError, match="Office"):
        office.schedule_session("2026-12-15", "08:00", 45, "Too late", [{"exercise_id": PUSHUP}])
    first = office.schedule_session("2026-12-15", "19:00", 45, "Evening", [{"exercise_id": PUSHUP}])
    with pytest.raises(PlannerError, match="session"):
        office.schedule_session("2026-12-15", "19:30", 30, "Overlap", [{"exercise_id": PUSHUP}])
    with pytest.raises(PlannerError, match="outside your day"):
        office.schedule_session("2026-12-19", "05:00", 30, "Too early", [{"exercise_id": PUSHUP}])
    assert slots(office, "2026-12-15") == [("06:00", "08:15"), ("19:45", "22:00")]
    office.update_session(first["session"]["id"], start_time="20:00")
    assert slots(office, "2026-12-15") == [("06:00", "08:15"), ("18:45", "20:00"), ("20:45", "22:00")]


def test_restrictions_block_scheduling_and_search(storage: Storage) -> None:
    storage.set_restriction("deep_knee_flexion", "Not until the 4-month review")
    with pytest.raises(PlannerError, match="Not until the 4-month review"):
        storage.schedule_session("2026-12-19", "10:00", 30, "Legs", [{"exercise_id": SQUAT}])
    found = storage.search_exercises("goblet squat")
    assert SQUAT not in [e["id"] for e in found["exercises"]]
    assert found["hidden_because_restricted"] >= 1
    shown = storage.search_exercises("goblet squat", hide_restricted=False)["exercises"]
    assert next(e for e in shown if e["id"] == SQUAT)["restricted_by"] == ["deep_knee_flexion"]
    storage.lift_restriction("deep_knee_flexion", "Cleared at review")
    storage.schedule_session("2026-12-19", "10:00", 30, "Legs", [{"exercise_id": SQUAT}])


def test_restriction_with_end_date(storage: Storage) -> None:
    storage.set_restriction("jumping", until_date="2026-12-20")
    with pytest.raises(PlannerError, match="restricted"):
        storage.schedule_session("2026-12-20", "10:00", 20, "Jumps", [{"exercise_id": "Box_Jump_Multiple_Response"}])
    storage.schedule_session("2026-12-21", "10:00", 20, "Jumps", [{"exercise_id": "Box_Jump_Multiple_Response"}])


def test_only_approved_rehab_is_scheduled(storage: Storage) -> None:
    move = storage.add_exercise("Heel slides", "rehab", ["Lie on your back", "Slide the heel in"],
                                video_url="https://example.com/heel", tags=["knee_dominant"])
    with pytest.raises(PlannerError, match="without a prescription"):
        storage.schedule_session("2026-12-19", "09:00", 15, "Rehab", [{"exercise_id": move["id"]}])
    item = storage.set_rehab_item(move["id"], sets=3, reps="15", times_per_week=7)
    assert item["status"] == "proposed"
    with pytest.raises(PlannerError, match="proposed rehab item"):
        storage.schedule_session("2026-12-19", "09:00", 15, "Rehab", [{"exercise_id": move["id"]}])
    storage.set_rehab_item(move["id"], status="approved", status_note="Physio, 13 Dec")
    storage.schedule_session("2026-12-19", "09:00", 15, "Rehab", [{"exercise_id": move["id"]}])


def test_changing_an_approved_dose_needs_approval_again(storage: Storage) -> None:
    storage.set_rehab_item("Pushups", times_per_week=3, status="approved", status_note="Doctor")
    changed = storage.set_rehab_item("Pushups", sets=5)
    assert changed["status"] == "proposed"
    history = storage.list_rehab(with_history=True)["items"][0]["history"]
    assert "dose changed" in history[-1]["change"]["status"]


def test_approved_rehab_overrides_a_restriction(storage: Storage) -> None:
    storage.set_restriction("deep_knee_flexion")
    storage.set_rehab_item(SQUAT, times_per_week=3, status="approved", status_note="Physio said mini squats are fine")
    result = storage.schedule_session("2026-12-19", "10:00", 20, "Rehab", [{"exercise_id": SQUAT}])
    assert "approved rehab item" in result["warnings"][0]


def test_week_and_rehab_coverage(storage: Storage) -> None:
    storage.set_rehab_item(PUSHUP, times_per_week=3, status="approved", status_note="ok")
    session = storage.schedule_session("2026-12-14", "07:30", 20, "AM", [{"exercise_id": PUSHUP}])["session"]
    storage.schedule_session("2026-12-16", "07:30", 20, "AM", [{"exercise_id": PUSHUP}])
    storage.log_session(session["id"], "done", pain=2, swelling="mild")
    week = storage.get_week("2026-12-17")
    assert week["week"] == "2026-12-14 to 2026-12-20"
    coverage = week["rehab_coverage"][0]
    assert (coverage["target_per_week"], coverage["scheduled"], coverage["done"]) == (3, 2, 1)
    assert week["days"][0]["symptoms"][0]["pain"] == 2


def test_logging(storage: Storage) -> None:
    future = storage.schedule_session("2026-12-20", "10:00", 30, "Later", [{"exercise_id": PUSHUP}])["session"]
    with pytest.raises(PlannerError, match="hasn't happened"):
        storage.log_session(future["id"], "done")
    today = storage.schedule_session(
        "2026-12-14", "07:30", 30, "Now", [{"exercise_id": PUSHUP}, {"exercise_id": SQUAT}]
    )["session"]
    with pytest.raises(PlannerError, match="completed_exercises"):
        storage.log_session(today["id"], "partial")
    logged = storage.log_session(today["id"], "partial", completed_exercises=[PUSHUP])["session"]
    assert [e.get("done") for e in logged["exercises"]] == [1, 0]
    with pytest.raises(PlannerError, match="already logged"):
        storage.update_session(today["id"], start_time="08:00")


def test_recent_pain_warns_when_scheduling(storage: Storage) -> None:
    storage.log_symptoms(6, "moderate", note="After stairs")
    result = storage.schedule_session("2026-12-15", "07:00", 20, "AM", [{"exercise_id": PUSHUP}])
    assert "pain 6/10" in result["warnings"][0]


def test_progress_counts(storage: Storage) -> None:
    storage.set_rehab_item(PUSHUP, times_per_week=7, status="approved", status_note="ok")
    done = storage.schedule_session("2026-12-14", "07:20", 20, "AM", [{"exercise_id": PUSHUP}])["session"]
    storage.schedule_session("2026-12-14", "20:00", 20, "PM", [{"exercise_id": PUSHUP}])
    storage.schedule_session("2026-12-16", "07:20", 20, "AM", [{"exercise_id": PUSHUP}])
    storage.log_session(done["id"], "done")
    report = storage.progress("2026-12-14", "2026-12-20")
    assert report["sessions"] == {
        "done": 1, "partial": 0, "skipped": 0, "not_logged": 1, "upcoming": 1, "completion_percent": 50,
    }
    assert report["rehab"] == [{"name": "Pushups", "target": 7, "done": 1}]


def test_input_errors_are_readable(storage: Storage) -> None:
    with pytest.raises(PlannerError, match="24-hour"):
        storage.add_busy_block("Office", "9am", "18:00", weekdays=["mon"])
    with pytest.raises(PlannerError, match="Unknown weekday"):
        storage.add_busy_block("Office", "09:00", "18:00", weekdays=["funday"])
    with pytest.raises(PlannerError, match="Unknown tag"):
        storage.set_restriction("knees")
    with pytest.raises(PlannerError, match="No exercise"):
        storage.get_exercise("nope")
    with pytest.raises(PlannerError, match="https"):
        storage.add_exercise("Quad sets", "rehab", video_url="http://x")


def test_user_edits_survive_restart(settings, storage: Storage) -> None:
    storage.update_exercise(SQUAT, tags=["deep_knee_flexion"], video_url="https://example.com/v")
    again = Storage(settings)
    assert again.get_exercise(SQUAT)["video_url"] == "https://example.com/v"

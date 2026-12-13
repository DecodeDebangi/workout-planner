from workout_planner.library import IMAGE_BASE, guess_tags, load_library


def test_library_loads_with_pinned_image_links() -> None:
    rows = load_library()
    assert len(rows) > 800
    with_images = [row for row in rows if row["images"] != "[]"]
    assert with_images and all(IMAGE_BASE in row["images"] for row in with_images)


def test_tags_catch_knee_risks() -> None:
    assert "jumping" in guess_tags("Box Jump (Multiple Response)", "plyometrics", ["hamstrings"])
    assert "impact" in guess_tags("Box Jump (Multiple Response)", "plyometrics", ["hamstrings"])
    assert "deep_knee_flexion" in guess_tags("Goblet Squat", "strength", ["quadriceps"])
    assert "pivoting" in guess_tags("Side to Side Box Shuffle", "plyometrics", ["quadriceps"])
    assert "running" in guess_tags("Running, Treadmill", "cardio", ["quadriceps"])


def test_tags_skip_upper_body_lookalikes() -> None:
    assert guess_tags("Side Lateral Raise", "strength", ["shoulders"]) == []
    assert "jumping" not in guess_tags("Medicine Ball Chest Pass", "plyometrics", ["chest"])
    assert "deep_knee_flexion" not in guess_tags("Calf Press On The Leg Press Machine", "strength", ["calves"])
    assert "running" not in guess_tags("Runner's Stretch", "stretching", ["hamstrings"])

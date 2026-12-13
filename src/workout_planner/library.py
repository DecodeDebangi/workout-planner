"""The bundled exercise library and the movement tags used for restrictions.

Exercise text comes from free-exercise-db (public domain, see data/free-exercise-db-LICENSE.md).
Its images are NOT public domain, so they are never copied here: exercises only link to them
where the project hosts them, pinned to one commit so the links don't change.
"""

import json
import re
from importlib import resources

IMAGE_BASE = (
    "https://raw.githubusercontent.com/yuhonas/free-exercise-db/"
    "583f22e9361376e76762d4bb95129254717a6cb5/exercises/"
)
IMAGE_DOMAIN = "https://raw.githubusercontent.com"

TAGS = {
    "jumping": "Jumps, hops, bounds and landings",
    "running": "Running, jogging and sprinting",
    "impact": "Anything with impact: jumping or running",
    "pivoting": "Cutting, side-to-side shuffles and quick changes of direction",
    "deep_knee_flexion": "Squats, lunges, leg press, step-ups and similar deep knee bends",
    "knee_dominant": "Exercises where the quadriceps are a main muscle",
    "single_leg": "Exercises standing or pushing on one leg",
    "kneeling": "Exercises done kneeling on the floor",
}

KINDS = ("rehab", "strength", "cardio", "mobility", "plyometrics")

_LOWER_BODY = {"quadriceps", "hamstrings", "glutes", "calves", "adductors", "abductors"}
_KIND_BY_CATEGORY = {
    "stretching": "mobility",
    "cardio": "cardio",
    "plyometrics": "plyometrics",
}
_JUMP = re.compile(r"jump|\bhops?\b|hop progression|bound|leap|skip|burpee|tuck", re.I)
_RUN = re.compile(r"\brun|sprint|jog", re.I)
_PIVOT = re.compile(r"carioca|shuffle|cutting|agility|crossover|lateral (bound|hop|box|cone)|skater", re.I)
_DEEP = re.compile(r"squat|lunge|pistol|hack|leg press|sissy|split|step[- ]?ups?\b|wall sit", re.I)
_SINGLE = re.compile(r"single[- ]leg|one[- ]leg|pistol|lunge|split squat|step[- ]?ups?\b|bulgarian", re.I)
_KNEEL = re.compile(r"kneeling", re.I)


def guess_tags(name: str, category: str, primary_muscles: list[str]) -> list[str]:
    """Best-effort tags from the name and muscles. They can be wrong; users can retag."""
    lower_body = bool(set(primary_muscles) & _LOWER_BODY)
    tags = set()
    if _JUMP.search(name) or (category == "plyometrics" and lower_body):
        tags.add("jumping")
    if _RUN.search(name) and "stretch" not in name.lower():
        tags.add("running")
    if lower_body and _PIVOT.search(name) and "lying" not in name.lower():
        tags.add("pivoting")
    if lower_body and _DEEP.search(name) and "calf" not in name.lower():
        tags.add("deep_knee_flexion")
    if "quadriceps" in primary_muscles:
        tags.add("knee_dominant")
    if lower_body and _SINGLE.search(name):
        tags.add("single_leg")
    if _KNEEL.search(name):
        tags.add("kneeling")
    if tags & {"jumping", "running"}:
        tags.add("impact")
    return sorted(tags)


def load_library() -> list[dict]:
    """Library rows ready to insert into the exercises table."""
    raw = (resources.files("workout_planner") / "data" / "free-exercise-db.json").read_text()
    rows = []
    for item in json.loads(raw):
        muscles = item["primaryMuscles"] + [m for m in item["secondaryMuscles"] if m not in item["primaryMuscles"]]
        rows.append({
            "id": item["id"],
            "name": item["name"],
            "kind": _KIND_BY_CATEGORY.get(item["category"], "strength"),
            "muscles": json.dumps(muscles),
            "equipment": item.get("equipment"),
            "level": item.get("level"),
            "instructions": json.dumps(item["instructions"]),
            "images": json.dumps([IMAGE_BASE + path for path in item["images"]]),
            "tags": json.dumps(guess_tags(item["name"], item["category"], item["primaryMuscles"])),
        })
    return rows

"""Calendar titles that are harder to swipe away than "Rehab"."""

STYLES = ("plain", "cheer", "savage")
MORNING_ENDS = 10 * 60

# knee: sessions with rehab in them. gym: everything else. morning: added to either before 10:00.
LINES: dict[str, dict[str, tuple[str, ...]]] = {
    "cheer": {
        "knee": (
            "Your knee is counting on you",
            "Every rep is a step closer to running",
            "Future you says thanks for this one",
            "Small session, big comeback",
            "Stronger knee, one set at a time",
            "You've done harder things than this",
            "Show up today, walk easier tomorrow",
        ),
        "gym": (
            "You never regret a workout",
            "Just start, the rest follows",
            "Twenty minutes in, you'll be glad you came",
            "Stronger than last week",
            "This hour is yours",
        ),
        "morning": ("Up you get, today starts strong", "Win the morning"),
    },
    "savage": {
        "knee": (
            "Fix your knee today, arthritis is coming",
            "Skip this and limp for the rest of your life",
            "The stairs are laughing at you",
            "Your surgeon did their part. Your turn",
            "That new ligament wasn't free. Use it",
            "Grandma takes the stairs faster than you",
            "Your good leg is tired of carrying the team",
            "Your quad is shrinking while you read this",
            "Do it now or explain it to your physio",
            "Your knee called. It's filing a complaint",
            "Planning to run again, or just to talk about it?",
        ),
        "gym": (
            "The couch is winning",
            "Your chair knows you too well",
            "You paid for the gym, not for the guilt",
            "Eight hours of sitting. Go lift something",
            "Your code compiles. Does your back?",
            "Those weights won't lift themselves",
            "Tomorrow is where workouts go to die",
        ),
        "morning": (
            "Get out of bed or limp all your life",
            "Wake up. Your knee won't fix itself",
            "Snooze now, limp later",
        ),
    },
}

# Morning savage lines are about the knee, so gym mornings get their own.
GYM_MORNING_SAVAGE = ("Wake up. The couch doesn't count as cardio", "Snooze is not an exercise")
SORE = "Sore knee: go easy today, and stop if it hurts"


def pick_line(
    style: str, own_lines: list[str], session_id: int, has_rehab: bool, start_minute: int, sore: bool
) -> str | None:
    """The line for a session, or None for a plain title. The same session keeps the same line."""
    if style == "plain":
        return None
    if sore:
        return SORE
    lines = LINES[style]
    pool = [*own_lines, *lines["knee" if has_rehab else "gym"]]
    if start_minute < MORNING_ENDS:
        pool += GYM_MORNING_SAVAGE if style == "savage" and not has_rehab else lines["morning"]
    return pool[session_id % len(pool)]

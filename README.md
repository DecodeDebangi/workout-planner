# Workout Planner

Plan workouts and rehab around a 9-to-5 by talking to Claude. Tell it your office hours, gym days and what your doctor has cleared, and it fits sessions into the free time. It shows how each exercise is done, and keeps track of what you did and how your knee felt.

It's an [MCP server](https://modelcontextprotocol.io): it adds tools to Claude Desktop and Claude Code rather than being another app. Claude does the planning, so there is no API key and no LLM bill. The server stores the plan on your Mac and enforces the rules:

- Sessions can't clash with office hours (plus commute buffers) or with each other.
- Exercises with a movement you aren't cleared for (jumping, deep knee bends, pivoting…) are refused.
- Rehab is only scheduled once you've told Claude your doctor or physio approved it. Changing the dose of an approved item sends it back for approval.

It also keeps a recovery record for doctor visits: what you did after each workout, pain and swelling, measurements such as knee bend, and anything you mention that your doctor should hear. Before an appointment it builds a list of points to raise and a printable report to show the doctor.

It can also sync with the Mac's Calendar app: meetings in the calendars you choose block workout time, and planned sessions go into a **Workouts** calendar with a reminder, so they reach your phone through iCloud.

Everything stays in a SQLite file on your Mac. Nothing is sent anywhere, apart from demo images, which load from GitHub when you open an exercise.

**This is a planning aid, not medical advice.** Follow your doctor or physio.

## Set up

Needs [uv](https://docs.astral.sh/uv/) and Python 3.14.

```bash
uv sync
uv run workout-planner-admin setup
```

`setup` creates the database and connects the server to Claude Desktop and Claude Code if they're installed. It saves a copy of Claude Desktop's settings file before changing it, and only adds its own entry. Use `--skip-desktop` or `--skip-code` to leave one alone. Restart Claude afterwards.

Then try:

- "What's on today?" (Claude also checks this by itself at the start of a workout chat.)
- "I work 9 to 6 on weekdays with a 45-minute commute. When can I work out this week?"
- "My physio gave me heel slides, 3×15 daily. Here's the video: …" then "the doctor approved it today"
- "No jumping or running until my 6-month review in February."
- "Plan this week: rehab every day, gym Tuesday, Thursday and Saturday, upper body only."
- "Show me how to do a goblet squat." / "Show me my week."
- "Skipped today, late meeting. Knee pain 3, a bit swollen. Reshuffle the rest of the week."
- "How did the last four weeks go?"
- "Just did 3×15 heel slides and 10 minutes on the bike. Pain 3, a bit swollen. The knee clicked on the stairs again."
- "Physio measured my knee bend at 118° today."
- "I have a review with Dr Rao on 15 December at 11:30." … then the day before: "Prepare my visit report."
- "The doctor said I can start the bike with resistance and running in January."
- "Make my workout reminders savage, and add this line: …"
- "Read busy times from my Work calendar and put my sessions in my calendar with a 15-minute reminder."

## Tools

| Tool | What it does |
|---|---|
| `today_check_in` | Called at the start of a chat: today's sessions, unlogged sessions, a recent bad knee day, daily rehab missing from today, appointments soon or not yet recorded, restrictions about to end, calendar clashes |
| `get_availability`, `set_availability`, `add_busy_block`, `remove_busy_block` | Office hours, commute buffers, one-off busy times, holidays, lasting preferences |
| `free_slots` | Free time each day around busy blocks and planned sessions |
| `search_exercises`, `get_exercise`, `add_exercise`, `update_exercise` | About 870 library exercises plus your own (with video links), movement tags |
| `set_rehab_item`, `list_rehab` | The rehab prescription: proposed → approved → paused/stopped, with a history of every change |
| `set_restriction`, `lift_restriction`, `list_restrictions` | Movements you aren't cleared for yet |
| `schedule_session`, `update_session`, `delete_session` | Plan sessions, checked against all of the above |
| `log_session`, `log_symptoms` | Done, partial or skipped; pain 0–10 and swelling |
| `record_workout` | Save a workout that wasn't planned, after the fact |
| `set_recovery_profile`, `log_measurement`, `measurement_history` | Surgery date and side; knee bend, straightening, thigh size, balance and custom measures with trends |
| `add_appointment`, `update_appointment`, `list_appointments` | Doctor and physio visits, and what was said |
| `add_visit_note`, `list_visit_notes`, `resolve_visit_note` | Questions and concerns saved for the next visit |
| `visit_report` | Talking points and a printable report covering the time since the last visit |
| `get_week`, `progress` | The week with rehab coverage; exact counts over a period |
| `show_exercise`, `show_week` | In-chat panels: a looping start-to-end demo with steps and video, and the week as a timeline |
| `calendar_status`, `set_calendar_sync`, `sync_calendar` | Mac Calendar: which calendars count as busy, writing sessions to the Workouts calendar, clashes with new meetings |
| `backup_status` | Whether automatic backups are working |

The panels use MCP Apps. Clients without it still get the same information as text.

## Doctor visits

While you log workouts, Claude saves anything worth raising (a new symptom, clicking, the knee giving way, a question) as a visit note. Before an appointment, `visit_report` covers the time since the last visit and lists, by fixed rules, so nothing depends on Claude remembering:

- your saved questions and concerns;
- rehab items waiting for approval, and restrictions to ask about;
- pain going up or down, days with pain of 5 or more, moderate or severe swelling;
- rehab done well short of the prescription, and missed sessions with the reasons you gave;
- measurement changes, and core measurements missing or older than two weeks.

Claude adds its own pointers on top. The report is also saved as a printable page in the data folder's `reports` folder (`visit-<date>.html`). With calendar writing on, a reminder to prepare appears in the Workouts calendar at 20:00 the evening before. After the visit, tell Claude what was said and it updates the plan.

## Calendar sync

`setup` builds a small helper app (`Workout Planner Calendar.app`, in the data folder) from `calendar_helper/main.swift` with Apple's Command Line Tools. It runs as its own app, so macOS asks for Calendar access for it alone, not for Claude. To grant access from the terminal:

```bash
uv run workout-planner-admin calendar-access
```

Or just ask Claude to turn calendar sync on, and macOS shows the same prompt.

- **Reading:** events in the chosen calendars block time, except all-day events, events marked free and invitations you declined. Busy times are re-read when they're more than 15 minutes old. If a meeting lands on a planned session, `get_week` and `sync_calendar` list it as a clash.
- **Writing:** sessions go to a Workouts calendar in iCloud (created on first use), with an alert before planned ones. Logging marks them ✓, ◐ or ✗, and moving or deleting a session updates the event. If Calendar can't be reached, the session is still saved and the event is written on the next change or `sync_calendar`.
- **Motivating titles:** ask for `cheer` or `savage` reminders and a planned session shows up as "Fix your knee today, arthritis is coming · Rehab". You can add your own lines. After a bad knee report (pain of 5 or more, or moderate or severe swelling), the next two days say "go easy" instead. The default is `plain`.
- Access is tied to the exact helper build, so when an update changes the helper, macOS asks again.
- Only calendars in the Calendar app can be read. If your work calendar is only in Outlook or Google on the web, add that account in System Settings > Internet Accounts first.

To stop: ask Claude to stop reading or writing, delete the Workouts calendar in Calendar if you like, and remove Workout Planner in System Settings > Privacy & Security > Calendars.

## Movement tags

Library exercises get tags automatically from their names and muscles: `jumping`, `running`, `impact`, `pivoting`, `deep_knee_flexion`, `knee_dominant`, `single_leg`, `kneeling`. These are guesses. If one is wrong, tell Claude and it will retag the exercise. An approved rehab item can be scheduled even when one of its tags is restricted, because the approval was for that exercise specifically.

## Your data

Data is stored in `~/Library/Application Support/workout-planner/` (`planner.db` plus a `backups` folder). The server backs up when Claude starts it, if the last backup is more than 20 hours old, and keeps the newest 30 plus one a month for two years.

```bash
uv run workout-planner-admin backup --force      # back up now
uv run workout-planner-admin status              # is it working?
uv run workout-planner-admin restore <file>.db --force
```

Set `WORKOUT_DB_PATH` or `WORKOUT_BACKUP_DIR` to use other locations.

**To delete everything:** delete that folder (it also holds the calendar helper), then remove the `workout-planner` entry from Claude Desktop's settings or run `claude mcp remove workout-planner`.

## Development

```bash
uv run pytest
```

Code: `storage.py` holds every rule and all SQL; `server.py` is the tools; `ui.py` and `panels/` are the in-chat panels; `library.py` loads the exercise library and guesses tags; `calendar.py` and `calendar_helper/` are the Mac Calendar bridge. Tests use a fake calendar and never touch the real one.

## Licence

MIT, see [LICENSE](LICENSE). The bundled exercise data keeps its own public-domain licence.

## Credits

Exercise names and instructions come from [free-exercise-db](https://github.com/yuhonas/free-exercise-db), released into the public domain (licence copy in `src/workout_planner/data/`). That project says its **images are not** covered by the licence, so they aren't included here. The panels link to the copies the project hosts on GitHub.

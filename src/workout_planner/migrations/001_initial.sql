-- Dates are YYYY-MM-DD and times HH:MM, both local. Weekdays: Monday = 0.

CREATE TABLE settings (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
) STRICT;

INSERT INTO settings (key, value) VALUES
    ('day_start', '06:00'),
    ('day_end', '22:00'),
    ('min_slot_minutes', '20'),
    ('planning_notes', '');

-- Time that isn't free: office, commute, meetings. Either every given weekday or one date.
CREATE TABLE busy_blocks (
    id INTEGER PRIMARY KEY,
    label TEXT NOT NULL,
    weekday INTEGER CHECK (weekday BETWEEN 0 AND 6),
    on_date TEXT,
    start_time TEXT NOT NULL,
    end_time TEXT NOT NULL,
    buffer_minutes INTEGER NOT NULL DEFAULT 0 CHECK (buffer_minutes BETWEEN 0 AND 240),
    CHECK ((weekday IS NULL) <> (on_date IS NULL)),
    CHECK (start_time < end_time)
) STRICT;

-- A weekly block that doesn't apply on one date (a holiday, a day working from home).
CREATE TABLE block_skips (
    block_id INTEGER NOT NULL REFERENCES busy_blocks (id) ON DELETE CASCADE,
    on_date TEXT NOT NULL,
    note TEXT,
    PRIMARY KEY (block_id, on_date)
) STRICT;

-- JSON arrays in muscles, instructions, images and tags.
CREATE TABLE exercises (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    kind TEXT NOT NULL CHECK (kind IN ('rehab', 'strength', 'cardio', 'mobility', 'plyometrics')),
    source TEXT NOT NULL CHECK (source IN ('library', 'mine')),
    muscles TEXT NOT NULL DEFAULT '[]',
    equipment TEXT,
    level TEXT,
    instructions TEXT NOT NULL DEFAULT '[]',
    images TEXT NOT NULL DEFAULT '[]',
    video_url TEXT,
    tags TEXT NOT NULL DEFAULT '[]',
    notes TEXT
) STRICT;

CREATE INDEX exercises_name ON exercises (name COLLATE NOCASE);

-- The rehab prescription. Only approved items can be scheduled.
CREATE TABLE rehab_items (
    id INTEGER PRIMARY KEY,
    exercise_id TEXT NOT NULL UNIQUE REFERENCES exercises (id),
    sets INTEGER CHECK (sets BETWEEN 1 AND 20),
    reps TEXT,
    times_per_week INTEGER NOT NULL CHECK (times_per_week BETWEEN 1 AND 14),
    notes TEXT,
    status TEXT NOT NULL CHECK (status IN ('proposed', 'approved', 'paused', 'stopped')),
    status_note TEXT,
    status_on TEXT NOT NULL,
    created_on TEXT NOT NULL
) STRICT;

CREATE TABLE rehab_events (
    id INTEGER PRIMARY KEY,
    rehab_item_id INTEGER NOT NULL REFERENCES rehab_items (id),
    on_date TEXT NOT NULL,
    change TEXT NOT NULL
) STRICT;

-- Movements not allowed yet. Active until lifted or until until_date has passed.
CREATE TABLE restrictions (
    tag TEXT PRIMARY KEY,
    note TEXT,
    until_date TEXT,
    since TEXT NOT NULL,
    lifted_on TEXT,
    lift_note TEXT
) STRICT;

CREATE TABLE sessions (
    id INTEGER PRIMARY KEY,
    on_date TEXT NOT NULL,
    start_time TEXT NOT NULL,
    duration_minutes INTEGER NOT NULL CHECK (duration_minutes BETWEEN 5 AND 300),
    title TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'planned' CHECK (status IN ('planned', 'done', 'partial', 'skipped')),
    log_note TEXT,
    logged_at TEXT,
    created_at TEXT NOT NULL
) STRICT;

CREATE INDEX sessions_date ON sessions (on_date, start_time);

CREATE TABLE session_items (
    session_id INTEGER NOT NULL REFERENCES sessions (id) ON DELETE CASCADE,
    position INTEGER NOT NULL,
    exercise_id TEXT NOT NULL REFERENCES exercises (id),
    sets INTEGER CHECK (sets BETWEEN 1 AND 20),
    reps TEXT,
    load TEXT,
    done INTEGER CHECK (done IN (0, 1)),
    PRIMARY KEY (session_id, position)
) STRICT;

-- Pain and swelling, with or without a session.
CREATE TABLE symptom_logs (
    id INTEGER PRIMARY KEY,
    on_date TEXT NOT NULL,
    area TEXT NOT NULL,
    pain INTEGER NOT NULL CHECK (pain BETWEEN 0 AND 10),
    swelling TEXT NOT NULL CHECK (swelling IN ('none', 'mild', 'moderate', 'severe')),
    note TEXT,
    session_id INTEGER REFERENCES sessions (id) ON DELETE SET NULL,
    created_at TEXT NOT NULL
) STRICT;

CREATE INDEX symptom_logs_date ON symptom_logs (on_date);

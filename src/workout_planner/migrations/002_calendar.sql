-- Mac Calendar sync: busy times read from chosen calendars, and sessions written as events.

INSERT INTO settings (key, value) VALUES
    ('calendar_read', '[]'),
    ('calendar_write', '0'),
    ('calendar_alert_minutes', '15'),
    ('workout_calendar_id', '');

ALTER TABLE sessions ADD COLUMN calendar_event_id TEXT;
ALTER TABLE sessions ADD COLUMN calendar_pending INTEGER NOT NULL DEFAULT 0 CHECK (calendar_pending IN (0, 1));

-- Events of deleted sessions, still to be removed from the calendar.
CREATE TABLE calendar_deletions (
    event_id TEXT PRIMARY KEY
) STRICT;

-- A copy of busy events, so planning works offline and stays fast.
CREATE TABLE calendar_busy (
    id INTEGER PRIMARY KEY,
    on_date TEXT NOT NULL,
    start_time TEXT NOT NULL,
    end_time TEXT NOT NULL,
    title TEXT NOT NULL,
    calendar TEXT NOT NULL
) STRICT;

CREATE INDEX calendar_busy_date ON calendar_busy (on_date);

CREATE TABLE calendar_synced_days (
    on_date TEXT PRIMARY KEY,
    synced_at TEXT NOT NULL
) STRICT;

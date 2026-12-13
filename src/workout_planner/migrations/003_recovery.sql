-- Recovery tracking: measurements, doctor appointments and points to raise at them.

INSERT INTO settings (key, value) VALUES
    ('surgery_date', ''),
    ('procedure', ''),
    ('operated_side', '');

CREATE TABLE measurements (
    id INTEGER PRIMARY KEY,
    on_date TEXT NOT NULL,
    metric TEXT NOT NULL,
    value REAL NOT NULL,
    unit TEXT NOT NULL,
    side TEXT CHECK (side IN ('operated', 'other')),
    note TEXT,
    created_at TEXT NOT NULL
) STRICT;

CREATE INDEX measurements_metric ON measurements (metric, on_date);

CREATE TABLE appointments (
    id INTEGER PRIMARY KEY,
    on_date TEXT NOT NULL,
    start_time TEXT,
    with_whom TEXT NOT NULL,
    purpose TEXT,
    status TEXT NOT NULL DEFAULT 'upcoming' CHECK (status IN ('upcoming', 'done', 'cancelled')),
    outcome TEXT,
    calendar_event_id TEXT,
    calendar_pending INTEGER NOT NULL DEFAULT 0 CHECK (calendar_pending IN (0, 1)),
    created_at TEXT NOT NULL
) STRICT;

CREATE INDEX appointments_date ON appointments (on_date);

-- Things to raise with the doctor, collected between visits.
CREATE TABLE visit_notes (
    id INTEGER PRIMARY KEY,
    created_on TEXT NOT NULL,
    kind TEXT NOT NULL CHECK (kind IN ('question', 'concern', 'update')),
    text TEXT NOT NULL,
    appointment_id INTEGER REFERENCES appointments (id) ON DELETE SET NULL,
    resolved_on TEXT,
    answer TEXT
) STRICT;

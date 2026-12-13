from datetime import datetime
from pathlib import Path

import pytest

from workout_planner.config import Settings
from workout_planner.storage import Storage

# A Monday morning, so weeks and "today" are predictable.
NOW = datetime(2026, 12, 14, 7, 10)


@pytest.fixture(autouse=True)
def isolated_home(tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch) -> Path:
    """No test may read or write the real data folder or Claude's settings."""
    home = tmp_path_factory.mktemp("home")
    for name in ("HOME", "USERPROFILE"):
        monkeypatch.setenv(name, str(home))
    monkeypatch.setenv("APPDATA", str(home / "AppData" / "Roaming"))
    monkeypatch.setenv("XDG_DATA_HOME", str(home / ".local" / "share"))
    for name in ("WORKOUT_DB_PATH", "WORKOUT_BACKUP_DIR"):
        monkeypatch.delenv(name, raising=False)
    return home


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    return Settings(db_path=tmp_path / "data" / "planner.db", backup_dir=tmp_path / "backups")


@pytest.fixture
def storage(settings: Settings) -> Storage:
    return Storage(settings, now=lambda: NOW)


@pytest.fixture
def office(storage: Storage) -> Storage:
    """Office 09:00-18:00 on weekdays with a 45-minute commute either side."""
    storage.add_busy_block("Office", "09:00", "18:00", weekdays=["weekdays"], buffer_minutes=45)
    return storage

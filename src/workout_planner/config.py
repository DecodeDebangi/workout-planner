"""Where things live. Nothing is ever stored inside the code folder."""

import os
import sys
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

APP_NAME = "workout-planner"


@dataclass(frozen=True)
class Settings:
    db_path: Path
    backup_dir: Path | None = None

    @property
    def data_dir(self) -> Path:
        return self.db_path.parent

    @property
    def local_backup_dir(self) -> Path:
        return self.backup_dir or self.data_dir / "backups"

    @property
    def backup_status_path(self) -> Path:
        return self.data_dir / "backup-status.json"


def default_data_dir(
    environ: Mapping[str, str], platform: str = sys.platform, home: Path | None = None
) -> Path:
    home = home or Path.home()
    if platform == "darwin":
        return home / "Library" / "Application Support" / APP_NAME
    if platform == "win32":
        return Path(environ.get("APPDATA") or home / "AppData" / "Roaming") / APP_NAME
    return Path(environ.get("XDG_DATA_HOME") or home / ".local" / "share") / APP_NAME


def load_settings(environ: Mapping[str, str] | None = None) -> Settings:
    env = os.environ if environ is None else environ
    if env.get("WORKOUT_DB_PATH"):
        db_path = Path(env["WORKOUT_DB_PATH"]).expanduser()
    else:
        db_path = default_data_dir(env) / "planner.db"
    backup_dir = env.get("WORKOUT_BACKUP_DIR")
    return Settings(db_path=db_path, backup_dir=Path(backup_dir).expanduser() if backup_dir else None)

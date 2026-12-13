"""Commands that run without Claude: setup, backups and restoring."""

import argparse
import os
import sys
from pathlib import Path

from workout_planner import backup, setup
from workout_planner.calendar import APP_NAME, MacCalendar, build_helper
from workout_planner.config import load_settings
from workout_planner.errors import PlannerError
from workout_planner.storage import Storage

SETUP_MESSAGES = {
    "added": "connected",
    "updated": "updated to this copy of the server",
    "unchanged": "already connected",
    "already_set_up": "already has a workout-planner server, so it was left alone",
    "not_installed": "not found, so skipped",
    "skipped": "skipped",
}


def run_setup(args: argparse.Namespace) -> None:
    settings = load_settings()
    Storage(settings)
    print(f"Database ready at {settings.db_path}.")
    if sys.platform == "darwin":
        try:
            status = build_helper(settings.data_dir / APP_NAME)
            print(f"Calendar helper: {'built' if status == 'built' else 'up to date'}.")
        except PlannerError as error:
            print(f"Calendar helper not built ({error}). Calendar sync won't work until it is.")
    command = setup.server_command()
    desktop = "skipped" if args.skip_desktop else setup.add_to_claude_desktop(
        setup.claude_desktop_config_path(os.environ), command
    )
    code = "skipped" if args.skip_code else setup.add_to_claude_code(command)
    print(f"Claude Desktop: {SETUP_MESSAGES[desktop]}.")
    print(f"Claude Code: {SETUP_MESSAGES[code]}.")
    if "added" in (desktop, code) or desktop == "updated":
        print('Restart Claude, then try: "I work 9 to 6 on weekdays. When can I work out this week?"')


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="workout-planner-admin", description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    first_run = commands.add_parser("setup", help="create the database and connect the server to Claude")
    first_run.add_argument("--skip-desktop", action="store_true", help="don't change Claude Desktop")
    first_run.add_argument("--skip-code", action="store_true", help="don't change Claude Code")
    run = commands.add_parser("backup", help="back up now, unless one ran recently")
    run.add_argument("--force", action="store_true", help="back up even if one ran recently")
    commands.add_parser("status", help="show whether backups are working")
    commands.add_parser("calendar-access", help="build the calendar helper and ask macOS for Calendar access")
    restore = commands.add_parser("restore", help="restore the database from a backup file")
    restore.add_argument("file", type=Path)
    restore.add_argument("--force", action="store_true", help="replace the existing database")
    args = parser.parse_args(argv)

    try:
        settings = load_settings()
        if args.command == "setup":
            run_setup(args)
        elif args.command == "backup":
            outcome = backup.run_backup(settings, force=args.force)
            print({"backed_up": f"Backed up to {outcome.path}", "skipped": "Backed up recently; skipped.",
                   "no_database": "No database yet; nothing to back up."}[outcome.status])
        elif args.command == "calendar-access":
            app = settings.data_dir / APP_NAME
            build_helper(app)
            print("macOS may now ask whether Workout Planner can access your calendars. Choose Allow.")
            access = MacCalendar(app).request_access()
            print({"full": "Calendar access granted.", "denied": "Access was denied. Change it in System Settings >"
                   " Privacy & Security > Calendars."}.get(access, f"Calendar access: {access}."))
        elif args.command == "status":
            for key, value in backup.backup_health(settings).items():
                print(f"{key}: {value}")
        elif args.command == "restore":
            safety = backup.restore_backup(args.file, settings.db_path, settings.local_backup_dir, args.force)
            print(f"Restored to {settings.db_path}.")
            if safety:
                print(f"The replaced database was saved to {safety}.")
    except PlannerError as error:
        print(f"Error: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())

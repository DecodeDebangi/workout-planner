"""Recovery tracking: the recovery profile, measurements, appointments, points for the doctor and the
visit report. Mixed into Storage, so it shares its database helpers."""

import html
import sqlite3
import subprocess
from datetime import date, timedelta
from pathlib import Path
from typing import Any

from workout_planner.db import transaction
from workout_planner.errors import PlannerError
from workout_planner.library import TAGS
from workout_planner.validation import clean_text, format_time, parse_date, parse_time, slugify

# name: (unit, what it is, which direction is better)
METRICS: dict[str, tuple[str, str, str | None]] = {
    "knee_flexion": ("degrees", "How far the knee bends", "higher"),
    "extension_deficit": ("degrees", "How far short of fully straight: 0 is straight, negative hyperextends", "lower"),
    "thigh_circumference": ("cm", "Thigh girth at a fixed distance above the kneecap", "higher"),
    "knee_circumference": ("cm", "Girth around the kneecap, a swelling measure", "lower"),
    "single_leg_balance": ("seconds", "Time standing on one leg", "higher"),
    "body_weight": ("kg", "Body weight", None),
}
CORE_METRICS = ("knee_flexion", "extension_deficit")
NOTE_KINDS = ("question", "concern", "update")
APPOINTMENT_STATUSES = ("upcoming", "done", "cancelled")
PREP_TIME = "20:00"


def _number(value: float) -> str:
    return f"{value:g}"


class RecoveryMixin:
    # -- profile ----------------------------------------------------------------------------

    def set_recovery_profile(
        self, surgery_date: str | None = None, procedure: str | None = None, operated_side: str | None = None
    ) -> dict[str, Any]:
        updates = {}
        if surgery_date is not None:
            day = parse_date(surgery_date, self.today(), "surgery_date")
            if day > self.today():
                raise PlannerError("surgery_date can't be in the future.")
            updates["surgery_date"] = day.isoformat()
        if procedure is not None:
            updates["procedure"] = clean_text(procedure, "procedure", 200) or ""
        if operated_side is not None:
            if operated_side not in ("left", "right"):
                raise PlannerError("operated_side must be left or right.")
            updates["operated_side"] = operated_side
        if updates:
            with self._db() as conn, transaction(conn):
                conn.executemany("UPDATE settings SET value = ? WHERE key = ?", [(v, k) for k, v in updates.items()])
        return self.recovery_profile()

    def recovery_profile(self) -> dict[str, Any]:
        with self._db() as conn:
            settings = self._settings(conn)
        profile: dict[str, Any] = {
            "surgery_date": settings["surgery_date"] or None,
            "procedure": settings["procedure"] or None,
            "operated_side": settings["operated_side"] or None,
        }
        if profile["surgery_date"]:
            days = (self.today() - date.fromisoformat(profile["surgery_date"])).days
            profile["days_since_surgery"] = days
            profile["week_after_surgery"] = days // 7 + 1
        return profile

    # -- measurements -----------------------------------------------------------------------

    def log_measurement(
        self,
        metric: str,
        value: float,
        side: str | None = "operated",
        unit: str | None = None,
        on_date: str | None = None,
        note: str | None = None,
    ) -> dict[str, Any]:
        name = slugify(metric)
        if name in METRICS:
            expected = METRICS[name][0]
            if unit and unit.strip().lower() not in (expected, expected.rstrip("s")):
                raise PlannerError(f"{name} is measured in {expected}, not {unit}.")
            unit = expected
        elif not unit:
            known = ", ".join(METRICS)
            raise PlannerError(f"{metric!r} isn't a standard measurement ({known}). Give a unit to record it anyway.")
        if isinstance(value, bool) or not isinstance(value, int | float) or not -1000 <= value <= 10000:
            raise PlannerError("value must be a number.")
        if side is not None and side not in ("operated", "other"):
            raise PlannerError("side must be operated, other, or left out for whole-body measures like weight.")
        if name == "knee_flexion" and not 0 <= value <= 170:
            raise PlannerError("Knee flexion is usually between 0 and 170 degrees; check the number.")
        if name == "extension_deficit" and not -20 <= value <= 60:
            raise PlannerError("Extension deficit is usually between -20 and 60 degrees; check the number.")
        day = parse_date(on_date, self.today(), "on_date")
        if day > self.today():
            raise PlannerError("Measurements can't be logged for a future date.")
        with self._db() as conn, transaction(conn):
            conn.execute(
                "INSERT INTO measurements (on_date, metric, value, unit, side, note, created_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?)",
                (day.isoformat(), name, float(value), clean_text(unit, "unit", 20, required=True), side,
                 clean_text(note, "note", 500), self._now().isoformat()),
            )
        return self.measurement_history(name)

    def measurement_history(
        self, metric: str | None = None, start_date: str | None = None, end_date: str | None = None
    ) -> dict[str, Any]:
        end = parse_date(end_date, self.today(), "end_date")
        start = parse_date(start_date, date(1970, 1, 1), "start_date")
        with self._db() as conn:
            return {"measurements": self._measurement_trends(conn, start, end, slugify(metric) if metric else None),
                    "standard_metrics": {k: {"unit": u, "meaning": m} for k, (u, m, _) in METRICS.items()}}

    def _measurement_trends(
        self, conn: sqlite3.Connection, start: date, end: date, metric: str | None = None
    ) -> list[dict[str, Any]]:
        rows = conn.execute(
            "SELECT * FROM measurements WHERE on_date BETWEEN ? AND ? AND (? IS NULL OR metric = ?)"
            " ORDER BY metric, side, on_date, id",
            (start.isoformat(), end.isoformat(), metric, metric),
        ).fetchall()
        groups: dict[tuple[str, str | None], list[sqlite3.Row]] = {}
        for row in rows:
            groups.setdefault((row["metric"], row["side"]), []).append(row)
        trends = []
        for (name, side), entries in groups.items():
            first, latest = entries[0], entries[-1]
            change = round(latest["value"] - first["value"], 2)
            better = METRICS.get(name, (None, None, None))[2]
            trend = {
                "metric": name,
                "side": side,
                "unit": latest["unit"],
                "first": {"date": first["on_date"], "value": first["value"]},
                "latest": {"date": latest["on_date"], "value": latest["value"]},
                "change": change,
                "entries": [{"date": e["on_date"], "value": e["value"], **({"note": e["note"]} if e["note"] else {})}
                            for e in entries],
            }
            if better and change:
                trend["direction"] = "better" if (change > 0) == (better == "higher") else "worse"
            trends.append(trend)
        return trends

    # -- appointments and points for the doctor ---------------------------------------------

    def _appointment(self, row: sqlite3.Row) -> dict[str, Any]:
        item = {"id": row["id"], "date": row["on_date"], "time": row["start_time"], "with": row["with_whom"],
                "purpose": row["purpose"], "status": row["status"]}
        if row["outcome"]:
            item["outcome"] = row["outcome"]
        days = (date.fromisoformat(row["on_date"]) - self.today()).days
        if row["status"] == "upcoming":
            item["days_away"] = days
        return item

    def add_appointment(
        self, on_date: str, with_whom: str, start_time: str | None = None, purpose: str | None = None
    ) -> dict[str, Any]:
        day = parse_date(on_date, self.today(), "on_date")
        time = format_time(parse_time(start_time, "start_time")) if start_time else None
        with self._db() as conn:
            with transaction(conn):
                appointment_id = conn.execute(
                    "INSERT INTO appointments (on_date, start_time, with_whom, purpose, calendar_pending, created_at)"
                    " VALUES (?, ?, ?, ?, ?, ?)",
                    (day.isoformat(), time, clean_text(with_whom, "with_whom", 100, required=True),
                     clean_text(purpose, "purpose", 300), int(self._calendar_config(conn)["write"]),
                     self._now().isoformat()),
                ).lastrowid
            row = conn.execute("SELECT * FROM appointments WHERE id = ?", (appointment_id,)).fetchone()
            result = {"appointment": self._appointment(row)}
        return self._with_warnings(result, self._push_calendar())

    def update_appointment(
        self,
        appointment_id: int,
        on_date: str | None = None,
        start_time: str | None = None,
        with_whom: str | None = None,
        purpose: str | None = None,
        status: str | None = None,
        outcome: str | None = None,
    ) -> dict[str, Any]:
        if status is not None and status not in APPOINTMENT_STATUSES:
            raise PlannerError(f"status must be one of {', '.join(APPOINTMENT_STATUSES)}.")
        updates: dict[str, Any] = {}
        if on_date is not None:
            updates["on_date"] = parse_date(on_date, self.today(), "on_date").isoformat()
        if start_time is not None:
            updates["start_time"] = format_time(parse_time(start_time, "start_time")) if start_time else None
        if with_whom is not None:
            updates["with_whom"] = clean_text(with_whom, "with_whom", 100, required=True)
        if purpose is not None:
            updates["purpose"] = clean_text(purpose, "purpose", 300)
        if status is not None:
            updates["status"] = status
        if outcome is not None:
            updates["outcome"] = clean_text(outcome, "outcome", 4000)
        if not updates:
            raise PlannerError("Nothing to change.")
        with self._db() as conn:
            row = self._get_appointment_row(conn, appointment_id)
            with transaction(conn):
                updates["calendar_pending"] = int(self._calendar_config(conn)["write"] or bool(row["calendar_event_id"]))
                conn.execute(
                    f"UPDATE appointments SET {', '.join(f'{k} = ?' for k in updates)} WHERE id = ?",
                    (*updates.values(), appointment_id),
                )
                if status == "done":
                    # Open points raised for this visit are answered by its outcome.
                    conn.execute(
                        "UPDATE visit_notes SET resolved_on = ?, answer = coalesce(answer, 'Discussed at the visit.')"
                        " WHERE resolved_on IS NULL AND appointment_id = ?",
                        (self.today().isoformat(), appointment_id),
                    )
            result = {"appointment": self._appointment(self._get_appointment_row(conn, appointment_id))}
        if status == "done":
            result["next_steps"] = (
                "Record what the doctor said: approve or change rehab items with set_rehab_item, lift or add "
                "restrictions, and answer open notes with resolve_visit_note."
            )
        return self._with_warnings(result, self._push_calendar())

    def _get_appointment_row(self, conn: sqlite3.Connection, appointment_id: int) -> sqlite3.Row:
        row = conn.execute("SELECT * FROM appointments WHERE id = ?", (appointment_id,)).fetchone()
        if not row:
            raise PlannerError(f"No appointment {appointment_id}. See list_appointments.")
        return row

    def list_appointments(self, include_past: bool = False) -> dict[str, Any]:
        with self._db() as conn:
            rows = conn.execute(
                "SELECT * FROM appointments WHERE ? OR (status = 'upcoming' AND on_date >= ?)"
                " ORDER BY on_date, start_time",
                (include_past, self.today().isoformat()),
            ).fetchall()
        return {"appointments": [self._appointment(row) for row in rows]}

    def _next_appointment(self, conn: sqlite3.Connection) -> sqlite3.Row | None:
        return conn.execute(
            "SELECT * FROM appointments WHERE status = 'upcoming' AND on_date >= ? ORDER BY on_date, start_time LIMIT 1",
            (self.today().isoformat(),),
        ).fetchone()

    def add_visit_note(self, text: str, kind: str = "question", appointment_id: int | None = None) -> dict[str, Any]:
        if kind not in NOTE_KINDS:
            raise PlannerError(f"kind must be one of {', '.join(NOTE_KINDS)}.")
        with self._db() as conn:
            if appointment_id is not None:
                self._get_appointment_row(conn, appointment_id)
            with transaction(conn):
                note_id = conn.execute(
                    "INSERT INTO visit_notes (created_on, kind, text, appointment_id) VALUES (?, ?, ?, ?)",
                    (self.today().isoformat(), kind, clean_text(text, "text", 1000, required=True), appointment_id),
                ).lastrowid
        return {"saved_note_id": note_id, **self.list_visit_notes()}

    def list_visit_notes(self, include_resolved: bool = False) -> dict[str, Any]:
        with self._db() as conn:
            rows = conn.execute(
                "SELECT * FROM visit_notes WHERE ? OR resolved_on IS NULL ORDER BY id", (include_resolved,)
            ).fetchall()
        return {"notes": [self._note(row) for row in rows]}

    @staticmethod
    def _note(row: sqlite3.Row) -> dict[str, Any]:
        note = {"id": row["id"], "kind": row["kind"], "text": row["text"], "added": row["created_on"]}
        if row["resolved_on"]:
            note.update(resolved_on=row["resolved_on"], answer=row["answer"])
        return note

    def resolve_visit_note(self, note_id: int, answer: str | None = None) -> dict[str, Any]:
        with self._db() as conn:
            if not conn.execute("SELECT 1 FROM visit_notes WHERE id = ?", (note_id,)).fetchone():
                raise PlannerError(f"No note {note_id}. See list_visit_notes.")
            with transaction(conn):
                conn.execute(
                    "UPDATE visit_notes SET resolved_on = ?, answer = ? WHERE id = ?",
                    (self.today().isoformat(), clean_text(answer, "answer", 2000), note_id),
                )
        return self.list_visit_notes()

    # -- the visit report -------------------------------------------------------------------

    def visit_report(self, appointment_id: int | None = None, open_file: bool = False) -> dict[str, Any]:
        today = self.today()
        with self._db() as conn:
            if appointment_id is not None:
                appointment = self._get_appointment_row(conn, appointment_id)
            else:
                appointment = self._next_appointment(conn)
            visit_day = date.fromisoformat(appointment["on_date"]) if appointment else today
            previous = conn.execute(
                "SELECT on_date FROM appointments WHERE status = 'done' AND on_date < ? ORDER BY on_date DESC LIMIT 1",
                (visit_day.isoformat(),),
            ).fetchone()
            first_activity = conn.execute(
                "SELECT min(d) FROM (SELECT min(on_date) AS d FROM sessions UNION ALL"
                " SELECT min(on_date) FROM symptom_logs UNION ALL SELECT min(on_date) FROM measurements)"
            ).fetchone()[0]
            if previous:
                start = date.fromisoformat(previous["on_date"])
            elif first_activity:
                start = date.fromisoformat(first_activity)
            else:
                start = today - timedelta(days=27)
            end = min(today, visit_day)
            start = min(start, end)
            measurements = self._measurement_trends(conn, date(1970, 1, 1), end)
            symptom_days = [dict(row) for row in conn.execute(
                "SELECT on_date, area, pain, swelling, note FROM symptom_logs WHERE on_date BETWEEN ? AND ?"
                " AND (pain >= 5 OR swelling IN ('moderate', 'severe') OR note IS NOT NULL) ORDER BY on_date",
                (start.isoformat(), end.isoformat()),
            )]
            session_notes = [dict(row) for row in conn.execute(
                "SELECT on_date, title, status, log_note FROM sessions WHERE on_date BETWEEN ? AND ?"
                " AND log_note IS NOT NULL ORDER BY on_date",
                (start.isoformat(), end.isoformat()),
            )]
            notes = [self._note(row) for row in conn.execute(
                "SELECT * FROM visit_notes WHERE resolved_on IS NULL ORDER BY id")]
        progress = self.progress(start.isoformat(), end.isoformat())
        rehab = self.list_rehab()["items"]
        restrictions = self.list_restrictions()["restrictions"]
        profile = self.recovery_profile()

        points = self._talking_points(notes, rehab, restrictions, progress, symptom_days, session_notes,
                                      measurements, end, visit_day)
        report = {
            "appointment": self._appointment(appointment) if appointment else None,
            "period": f"{start.isoformat()} to {end.isoformat()}",
            "profile": profile,
            "talking_points": points,
            "sessions": progress["sessions"],
            "rehab_adherence": progress["rehab"],
            "symptoms_by_week": progress["symptoms_by_week"],
            "notable_symptom_days": symptom_days,
            "session_notes": session_notes,
            "measurements": [{k: v for k, v in m.items() if k != "entries"} for m in measurements],
            "rehab_items": rehab,
            "active_restrictions": restrictions,
            "open_notes": notes,
        }
        path = self._write_report(report, visit_day)
        report["report_file"] = str(path)
        if open_file:
            subprocess.run(["open", str(path)], check=False, capture_output=True)
        report["note"] = (
            "talking_points are generated from the data by fixed rules. Read the whole report and add your "
            "own pointers; don't drop any of these."
        )
        return report

    def _talking_points(
        self, notes, rehab, restrictions, progress, symptom_days, session_notes, measurements, end, visit_day
    ) -> list[dict[str, str]]:
        points: list[dict[str, str]] = []

        def add(topic: str, text: str) -> None:
            points.append({"topic": topic, "point": text})

        for note in notes:
            add("Your notes", f"{note['kind'].capitalize()}: {note['text']} (noted {note['added']})")
        for item in rehab:
            dose = " · ".join(str(x) for x in (
                item["sets"] and f"{item['sets']} sets", item["reps"], f"{item['times_per_week']}×/week") if x)
            if item["status"] == "proposed":
                add("Approvals", f"Ask whether to start {item['exercise_name']} ({dose}). Proposed {item['status_since']}.")
            elif item["status"] == "paused":
                add("Approvals", f"Ask whether to restart {item['exercise_name']} (paused: {item['status_note'] or 'no reason noted'}).")
        for restriction in restrictions:
            due = f", planned until {restriction['until']}" if restriction.get("until") else ""
            add("Clearances", f"Ask whether you're cleared for {restriction['meaning'].lower()} "
                              f"(restricted since {restriction['since']}{due}"
                              f"{': ' + restriction['note'] if restriction.get('note') else ''}).")

        weeks = [w for w in progress["symptoms_by_week"] if w["area"] == "knee"] or progress["symptoms_by_week"]
        if len(weeks) >= 2:
            first, last = weeks[0], weeks[-1]
            if last["average_pain"] >= first["average_pain"] + 1:
                add("Pain", f"Pain has gone up: average {first['average_pain']}/10 in the week of {first['week_of']} "
                            f"to {last['average_pain']}/10 in the week of {last['week_of']}.")
            elif last["average_pain"] <= first["average_pain"] - 1:
                add("Progress", f"Pain has come down: average {first['average_pain']}/10 to {last['average_pain']}/10.")
        high = [d for d in symptom_days if d["pain"] >= 5]
        if high:
            add("Pain", "Pain of 5 or more on " + "; ".join(
                f"{d['on_date']} ({d['pain']}/10{', ' + d['note'] if d['note'] else ''})" for d in high) + ".")
        swollen = [d for d in symptom_days if d["swelling"] in ("moderate", "severe")]
        if swollen:
            add("Swelling", "Moderate or severe swelling on " + ", ".join(
                f"{d['on_date']} ({d['swelling']})" for d in swollen) + ".")

        for item in progress["rehab"]:
            if item["target"] and item["done"] / item["target"] < 0.7:
                add("Rehab", f"{item['name']}: done {item['done']} of about {item['target']} prescribed times. "
                             "Mention why, so the plan can be adjusted if it's unrealistic.")
        if progress["rehab"] and all(i["target"] and i["done"] / i["target"] >= 0.9 for i in progress["rehab"]):
            add("Progress", "Rehab done as prescribed (90% or more of every exercise).")
        skipped = [n for n in session_notes if n["status"] in ("skipped", "partial")]
        if skipped:
            add("Rehab", "Sessions missed or cut short: " + "; ".join(
                f"{n['on_date']} {n['title']} ({n['log_note']})" for n in skipped) + ".")

        for trend in measurements:
            if trend["first"]["date"] != trend["latest"]["date"]:
                side = f" ({trend['side']} leg)" if trend["side"] else ""
                add("Measurements", f"{trend['metric'].replace('_', ' ').capitalize()}{side}: "
                                    f"{_number(trend['first']['value'])} → {_number(trend['latest']['value'])} "
                                    f"{trend['unit']} ({trend['first']['date']} to {trend['latest']['date']}).")
        measured = {t["metric"]: t["latest"]["date"] for t in measurements if t["side"] in ("operated", None)}
        stale = [m for m in CORE_METRICS if m not in measured or (end - date.fromisoformat(measured[m])).days > 14]
        if stale:
            add("Measurements", "Ask to have " + " and ".join(
                {"knee_flexion": "knee bend (flexion)", "extension_deficit": "straightening (extension)"}[m]
                for m in stale) + " measured, and note the numbers.")
        add("Next steps", "Ask what to work on until the next visit, what would be a warning sign, "
                          "and when the next review should be.")
        return points

    def _write_report(self, report: dict[str, Any], visit_day: date) -> Path:
        folder = self.settings.data_dir / "reports"
        folder.mkdir(mode=0o700, parents=True, exist_ok=True)
        path = folder / f"visit-{visit_day.isoformat()}.html"
        path.write_text(_render_html(report), encoding="utf-8")
        return path


def _render_html(report: dict[str, Any]) -> str:
    e = html.escape
    appointment = report["appointment"]
    profile = report["profile"]
    title = (f"Visit on {appointment['date']}" + (f" with {appointment['with']}" if appointment else "")
             if appointment else "Recovery summary")
    subtitle = [f"Covers {report['period']}"]
    if profile.get("procedure"):
        subtitle.append(e(profile["procedure"]) + (f", {profile['operated_side']} knee" if profile.get("operated_side") else ""))
    if profile.get("surgery_date"):
        subtitle.append(f"surgery {profile['surgery_date']} (week {profile['week_after_surgery']})")

    def table(headers: list[str], rows: list[list[Any]]) -> str:
        if not rows:
            return "<p class='empty'>Nothing recorded.</p>"
        head = "".join(f"<th>{e(h)}</th>" for h in headers)
        body = "".join("<tr>" + "".join(f"<td>{e(str(c))}</td>" for c in row) + "</tr>" for row in rows)
        return f"<table><tr>{head}</tr>{body}</table>"

    grouped: dict[str, list[str]] = {}
    for point in report["talking_points"]:
        grouped.setdefault(point["topic"], []).append(point["point"])
    points = "".join(
        f"<h3>{e(topic)}</h3><ul class='points'>" + "".join(f"<li>{e(p)}</li>" for p in items) + "</ul>"
        for topic, items in grouped.items()
    )
    s = report["sessions"]
    sessions = (f"{s['done']} done, {s['partial']} partly done, {s['skipped']} skipped, {s['not_logged']} not logged"
                + (f" ({s['completion_percent']}% completed)" if s["completion_percent"] is not None else ""))
    return f"""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8"><title>{e(title)}</title>
<style>
 body {{ font: 14px/1.5 -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif; color: #1c1f24;
        max-width: 760px; margin: 32px auto; padding: 0 20px; }}
 h1 {{ font-size: 22px; margin: 0; }} h2 {{ font-size: 16px; margin: 28px 0 8px; border-bottom: 1px solid #e3e6ea; padding-bottom: 4px; }}
 h3 {{ font-size: 13px; margin: 14px 0 4px; color: #5d6570; text-transform: uppercase; letter-spacing: .04em; }}
 .sub {{ color: #5d6570; margin: 4px 0 0; }} .empty {{ color: #5d6570; }}
 ul.points {{ list-style: none; padding: 0; margin: 0; }}
 ul.points li {{ padding: 4px 0 4px 26px; position: relative; }}
 ul.points li::before {{ content: ""; position: absolute; left: 2px; top: 8px; width: 12px; height: 12px;
                         border: 1.5px solid #5d6570; border-radius: 3px; }}
 table {{ border-collapse: collapse; width: 100%; font-size: 13px; }}
 th, td {{ text-align: left; padding: 5px 8px; border-bottom: 1px solid #e3e6ea; vertical-align: top; }}
 th {{ color: #5d6570; font-weight: 500; }}
 .foot {{ color: #5d6570; font-size: 11px; margin-top: 32px; }}
 @media print {{ body {{ margin: 0 auto; }} h2 {{ break-after: avoid; }} }}
</style></head><body>
<h1>{e(title)}</h1>
<p class="sub">{" · ".join(subtitle)}</p>
<h2>To discuss</h2>{points}
<h2>Sessions</h2><p>{e(sessions)}</p>
<h2>Rehab done against prescription</h2>
{table(["Exercise", "Prescribed (period)", "Done"], [[r["name"], r["target"], r["done"]] for r in report["rehab_adherence"]])}
<h2>Pain and swelling by week</h2>
{table(["Week of", "Area", "Logs", "Average pain", "Worst pain", "Worst swelling"],
       [[w["week_of"], w["area"], w["logs"], w["average_pain"], w["max_pain"], w["worst_swelling"]] for w in report["symptoms_by_week"]])}
<h2>Notable days</h2>
{table(["Date", "Pain", "Swelling", "Note"], [[d["on_date"], f"{d['pain']}/10", d["swelling"], d["note"] or ""] for d in report["notable_symptom_days"]])}
<h2>Measurements</h2>
{table(["Measure", "Leg", "First", "Latest", "Change"],
       [[m["metric"].replace("_", " "), m["side"] or "", f"{_number(m['first']['value'])} {m['unit']} ({m['first']['date']})",
         f"{_number(m['latest']['value'])} {m['unit']} ({m['latest']['date']})", f"{m['change']:+g}"] for m in report["measurements"]])}
<h2>Current rehab plan</h2>
{table(["Exercise", "Dose", "Status", "Note"],
       [[i["exercise_name"], " · ".join(str(x) for x in (i["sets"] and f"{i['sets']} sets", i["reps"], f"{i['times_per_week']}×/week") if x),
         i["status"], i["status_note"] or ""] for i in report["rehab_items"]])}
<h2>Current restrictions</h2>
{table(["Movement", "Since", "Until", "Note"],
       [[TAGS[r["tag"]], r["since"], r.get("until") or "", r.get("note") or ""] for r in report["active_restrictions"]])}
<p class="foot">Made by workout-planner from the patient's own logs. Not a clinical record.</p>
</body></html>
"""

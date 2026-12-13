// Reads and writes the Mac's calendars for workout-planner, through EventKit.
// Runs as its own small app so macOS asks for Calendar access for it alone.
// Usage: CalendarHelper <request.json> <response.json>
import EventKit
import Foundation

let store = EKEventStore()
let arguments = CommandLine.arguments

let localTime: DateFormatter = {
    let formatter = DateFormatter()
    formatter.locale = Locale(identifier: "en_US_POSIX")
    formatter.timeZone = .current
    formatter.dateFormat = "yyyy-MM-dd'T'HH:mm"
    return formatter
}()

func respond(_ body: [String: Any]) -> Never {
    guard arguments.count > 2,
          let data = try? JSONSerialization.data(withJSONObject: body, options: [.sortedKeys]) else { exit(2) }
    try? data.write(to: URL(fileURLWithPath: arguments[2]), options: .atomic)
    exit(0)
}

func fail(_ message: String) -> Never {
    respond(["ok": false, "error": message, "access": accessName()])
}

func accessName() -> String {
    switch EKEventStore.authorizationStatus(for: .event) {
    case .fullAccess: return "full"
    case .writeOnly: return "write_only"
    case .denied: return "denied"
    case .restricted: return "restricted"
    case .notDetermined: return "not_determined"
    @unknown default: return "unknown"
    }
}

func requestAccess() -> Bool {
    if EKEventStore.authorizationStatus(for: .event) == .fullAccess { return true }
    guard EKEventStore.authorizationStatus(for: .event) == .notDetermined else { return false }
    let done = DispatchSemaphore(value: 0)
    var granted = false
    store.requestFullAccessToEvents { ok, _ in
        granted = ok
        done.signal()
    }
    done.wait()
    return granted
}

func requireAccess() {
    if EKEventStore.authorizationStatus(for: .event) != .fullAccess {
        fail("No access to Calendar. Allow it in System Settings > Privacy & Security > Calendars.")
    }
}

func parseDate(_ value: Any?) -> Date {
    guard let text = value as? String, let date = localTime.date(from: text) else { fail("Bad date \(String(describing: value)).") }
    return date
}

func calendarInfo(_ calendar: EKCalendar) -> [String: Any] {
    ["id": calendar.calendarIdentifier, "title": calendar.title, "account": calendar.source.title,
     "writable": calendar.allowsContentModifications]
}

guard arguments.count > 2,
      let requestData = try? Data(contentsOf: URL(fileURLWithPath: arguments[1])),
      let request = try? JSONSerialization.jsonObject(with: requestData) as? [String: Any],
      let command = request["command"] as? String else { exit(2) }

switch command {
case "status":
    respond(["ok": true, "access": accessName()])

case "request_access":
    respond(["ok": requestAccess(), "access": accessName()])

case "calendars":
    requireAccess()
    respond(["ok": true, "access": accessName(),
             "calendars": store.calendars(for: .event).map(calendarInfo)])

case "events":
    requireAccess()
    let ids = Set(request["calendar_ids"] as? [String] ?? [])
    let calendars = store.calendars(for: .event).filter { ids.contains($0.calendarIdentifier) }
    if calendars.isEmpty { respond(["ok": true, "events": [], "missing_calendars": Array(ids)]) }
    let found = Set(calendars.map(\.calendarIdentifier))
    let predicate = store.predicateForEvents(withStart: parseDate(request["from"]), end: parseDate(request["to"]),
                                             calendars: calendars)
    let events = store.events(matching: predicate).map { event -> [String: Any] in
        ["calendar": event.calendar.title, "title": event.title ?? "Busy",
         "start": localTime.string(from: event.startDate), "end": localTime.string(from: event.endDate),
         "all_day": event.isAllDay, "free": event.availability == .free,
         "declined": event.attendees?.contains { $0.isCurrentUser && $0.participantStatus == .declined } ?? false]
    }
    respond(["ok": true, "events": events, "missing_calendars": Array(ids.subtracting(found))])

case "apply":
    requireAccess()
    let name = request["calendar_name"] as? String ?? "Workouts"
    var calendar = (request["calendar_id"] as? String).flatMap { store.calendar(withIdentifier: $0) }
    if calendar == nil {
        calendar = store.calendars(for: .event).first { $0.title == name && $0.allowsContentModifications }
    }
    if calendar == nil {
        let created = EKCalendar(for: .event, eventStore: store)
        created.title = name
        // Prefer iCloud: it syncs to the phone, and Google accounts don't allow new calendars.
        guard let source = store.sources.first(where: { $0.sourceType == .calDAV && $0.title == "iCloud" })
            ?? store.sources.first(where: { $0.sourceType == .local })
            ?? store.defaultCalendarForNewEvents?.source else { fail("No calendar account to create \(name) in.") }
        created.source = source
        do { try store.saveCalendar(created, commit: true) } catch { fail("Couldn't create the \(name) calendar: \(error.localizedDescription)") }
        calendar = created
    }
    guard let target = calendar else { fail("No calendar.") }

    var saved: [(String, EKEvent)] = []
    do {
        for item in request["upserts"] as? [[String: Any]] ?? [] {
            guard let key = item["key"] as? String else { continue }
            let event = (item["event_id"] as? String).flatMap { store.event(withIdentifier: $0) }
                ?? EKEvent(eventStore: store)
            event.calendar = target
            event.title = item["title"] as? String ?? "Workout"
            event.startDate = parseDate(item["start"])
            event.endDate = parseDate(item["end"])
            event.notes = item["notes"] as? String
            event.alarms = (item["alert_minutes"] as? Int).map { [EKAlarm(relativeOffset: TimeInterval(-60 * $0))] }
            try store.save(event, span: .thisEvent, commit: false)
            saved.append((key, event))
        }
        for id in request["deletes"] as? [String] ?? [] {
            if let event = store.event(withIdentifier: id) { try store.remove(event, span: .thisEvent, commit: false) }
        }
        try store.commit()
    } catch {
        store.reset()
        fail("Couldn't update the calendar: \(error.localizedDescription)")
    }
    var ids: [String: String] = [:]
    for (key, event) in saved { ids[key] = event.eventIdentifier }
    respond(["ok": true, "calendar_id": target.calendarIdentifier, "calendar": target.title, "events": ids])

default:
    fail("Unknown command \(command).")
}

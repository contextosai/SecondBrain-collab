// Swift EventKit bridge for fast calendar and reminder queries.
// Usage: swift brain/apple/eventkit_bridge.swift <command> [args...]
//
// Commands:
//   list_events <start_iso> <end_iso> [calendar1,calendar2,...] [limit]
//   get_event <identifier>
//   get_event_attendees <identifier>
//   list_reminders [list1,list2,...] [include_completed] [due_before_iso] [limit]
//   get_reminder <identifier>

import EventKit
import Foundation

let store = EKEventStore()
let args = CommandLine.arguments

func requestAccess(for entityType: EKEntityType) -> Bool {
    let semaphore = DispatchSemaphore(value: 0)
    var granted = false

    switch entityType {
    case .event:
        store.requestFullAccessToEvents { ok, _ in
            granted = ok
            semaphore.signal()
        }
    case .reminder:
        store.requestFullAccessToReminders { ok, _ in
            granted = ok
            semaphore.signal()
        }
    default:
        return false
    }

    return semaphore.wait(timeout: .now() + 10) == .success && granted
}

func isoDate(_ s: String) -> Date? {
    let f = ISO8601DateFormatter()
    f.formatOptions = [.withInternetDateTime, .withFractionalSeconds]
    if let d = f.date(from: s) { return d }
    f.formatOptions = [.withInternetDateTime]
    return f.date(from: s)
}

func isoString(_ d: Date) -> String {
    return ISO8601DateFormatter().string(from: d)
}

func statusString(_ s: EKParticipantStatus) -> String {
    switch s {
    case .accepted: return "accepted"
    case .declined: return "declined"
    case .tentative: return "tentative"
    case .pending: return "pending"
    default: return "unknown"
    }
}

func eventDict(_ ev: EKEvent) -> [String: Any] {
    var attendees: [[String: Any]] = []
    for a in ev.attendees ?? [] {
        attendees.append([
            "email": a.url.absoluteString.replacingOccurrences(of: "mailto:", with: ""),
            "display_name": a.name ?? "",
            "status": statusString(a.participantStatus),
            "organizer": a.participantRole == .chair,
            "optional": a.participantRole == .optional,
        ])
    }
    return [
        "event_id": ev.eventIdentifier ?? "",
        "stable_ref": (ev.calendar.title) + "/" + (ev.eventIdentifier ?? ""),
        "calendar_id": ev.calendar.calendarIdentifier,
        "calendar_name": ev.calendar.title,
        "title": ev.title ?? "",
        "start_at": isoString(ev.startDate),
        "end_at": ev.endDate != nil ? isoString(ev.endDate!) : NSNull(),
        "location": ev.location ?? "",
        "notes": ev.notes ?? "",
        "attendees": attendees,
    ]
}

func reminderDict(_ item: EKReminder) -> [String: Any] {
    let reminderId = item.calendarItemIdentifier
    let dueDate = item.dueDateComponents?.date
    let completedDate = item.completionDate
    return [
        "reminder_id": reminderId,
        "stable_ref": (item.calendar.title) + "/" + reminderId,
        "list_name": item.calendar.title,
        "title": item.title ?? "",
        "notes": item.notes ?? "",
        "due_at": dueDate != nil ? isoString(dueDate!) : NSNull(),
        "completed": item.isCompleted,
        "completed_at": completedDate != nil ? isoString(completedDate!) : NSNull(),
    ]
}

func output(_ obj: Any) {
    if let data = try? JSONSerialization.data(withJSONObject: obj, options: []),
       let str = String(data: data, encoding: .utf8) {
        print(str)
    }
}

func errorExit(_ msg: String) -> Never {
    let payload: [String: Any] = ["error": msg]
    output(payload)
    exit(1)
}

guard args.count >= 2 else {
    errorExit("Usage: eventkit_bridge <command> [args...]")
}

let command = args[1]
let wantsReminderAccess = command == "list_reminders" || command == "get_reminder"
let accessGranted = requestAccess(for: wantsReminderAccess ? .reminder : .event)

guard accessGranted else {
    if wantsReminderAccess {
        errorExit("Reminder access not granted. Approve in System Settings > Privacy & Security > Reminders.")
    }
    errorExit("Calendar access not granted. Approve in System Settings > Privacy & Security > Calendars.")
}

switch command {
case "list_events":
    let startStr = args.count > 2 ? args[2] : ""
    let endStr = args.count > 3 ? args[3] : ""
    let calFilter = args.count > 4 ? args[4].split(separator: ",").map(String.init).filter { !$0.isEmpty } : [String]()
    let limit = args.count > 5 ? Int(args[5]) ?? 20 : 20

    let start = isoDate(startStr) ?? Date()
    let end = isoDate(endStr) ?? Calendar.current.date(byAdding: .day, value: 14, to: Date())!

    var calendars: [EKCalendar]? = nil
    if !calFilter.isEmpty {
        calendars = store.calendars(for: .event).filter { calFilter.contains($0.title) }
    }

    let predicate = store.predicateForEvents(withStart: start, end: end, calendars: calendars)
    let events = store.events(matching: predicate)
    let results = Array(events.prefix(limit)).map { eventDict($0) }
    output(["events": results])

case "get_event":
    guard args.count > 2 else { errorExit("Missing identifier") }
    let ident = args[2]
    if let ev = store.event(withIdentifier: ident) {
        output(["event": eventDict(ev)])
    } else {
        let parts = ident.split(separator: "/", maxSplits: 1)
        if parts.count == 2, let ev = store.event(withIdentifier: String(parts[1])) {
            output(["event": eventDict(ev)])
        } else {
            output(["event": NSNull()])
        }
    }

case "get_event_attendees":
    guard args.count > 2 else { errorExit("Missing identifier") }
    let ident = args[2]
    let ev = store.event(withIdentifier: ident)
    if let ev = ev {
        let emails = (ev.attendees ?? []).map {
            $0.url.absoluteString.replacingOccurrences(of: "mailto:", with: "")
        }
        output(["attendees": emails.map { ["email": $0] }])
    } else {
        output(["attendees": []])
    }

case "list_reminders":
    let listFilter = args.count > 2 ? args[2].split(separator: ",").map(String.init).filter { !$0.isEmpty } : [String]()
    let includeCompleted = args.count > 3 ? (args[3] as NSString).boolValue : false
    let dueBefore = args.count > 4 ? isoDate(args[4]) : nil
    let limit = args.count > 5 ? Int(args[5]) ?? 20 : 20

    var calendars: [EKCalendar]? = nil
    if !listFilter.isEmpty {
        calendars = store.calendars(for: .reminder).filter { listFilter.contains($0.title) }
    }

    let fetchSemaphore = DispatchSemaphore(value: 0)
    var collected: [EKReminder] = []
    let predicate: NSPredicate
    if includeCompleted {
        let start = Calendar.current.date(byAdding: .day, value: -30, to: Date())!
        let end = Date()
        predicate = store.predicateForCompletedReminders(
            withCompletionDateStarting: start,
            ending: end,
            calendars: calendars
        )
    } else {
        predicate = store.predicateForIncompleteReminders(
            withDueDateStarting: nil,
            ending: dueBefore,
            calendars: calendars
        )
    }

    store.fetchReminders(matching: predicate) { reminders in
        collected = reminders ?? []
        fetchSemaphore.signal()
    }

    if fetchSemaphore.wait(timeout: .now() + 10) != .success {
        errorExit("Reminder query timed out.")
    }

    let results = Array(collected.prefix(limit)).map { reminderDict($0) }
    output(["reminders": results])

case "get_reminder":
    guard args.count > 2 else { errorExit("Missing identifier") }
    let ident = args[2]
    if let item = store.calendarItem(withIdentifier: ident) as? EKReminder {
        output(["reminder": reminderDict(item)])
    } else {
        let parts = ident.split(separator: "/", maxSplits: 1)
        if parts.count == 2,
           let item = store.calendarItem(withIdentifier: String(parts[1])) as? EKReminder {
            output(["reminder": reminderDict(item)])
        } else {
            output(["reminder": NSNull()])
        }
    }

default:
    errorExit("Unknown command: \(command)")
}

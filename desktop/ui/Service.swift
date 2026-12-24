// 控制台的資料：讀寫這台電腦上的背景服務（只聽 127.0.0.1）。
import AppKit
import SwiftUI

struct Feature: Decodable, Identifiable {
    let key, name, what: String
    let on: Bool
    let last_run: Double?
    let tab: String
    let parent: String
    let locked: String
    /// 跟著這個開關出現、消失的 skill。
    let skills: [String]
    var id: String { key }
}

struct Voice: Decodable, Identifiable, Hashable {
    let id, name, note, group: String
    /// 加入時要先下載多少，例如「約 160 MB」；不用下載的沒有這個欄位或是空的。
    let download: String?
}

struct Speech: Decodable {
    let speaking: Bool
    let text, heard, problem, voice, rate: String
    let voices: [Voice]
    let time: Double?
    let pause: Int
    let sessions: [String]?
    /// 背景服務能不能新增、刪除聲音；舊版沒有這個欄位。
    let can_manage: Bool?
    /// 使用者自己寫的試聽內容，空的代表用預設範例；舊版沒有這個欄位。
    let sample: String?
}

/// 選單上的聲音，和還可以加進來的。
struct VoiceChoices: Decodable {
    struct Job: Decodable {
        let running: Bool
        let name, error: String
    }
    var voices, offered: [Voice]
    let note: String
    /// 正在下載的聲音；舊版的背景服務沒有這個欄位。
    let job: Job?
}

struct Backup: Decodable {
    struct Project: Decodable, Identifiable {
        let name: String
        let time, changed: Double?
        var id: String { name }
    }
    struct Job: Decodable {
        let running: Bool
        let what, result: String
        let finished: Double?
    }
    let last: String
    let ok, scheduled: Bool
    let skipped: [String]
    let projects: [Project]
    let job: Job
}

/// 各專案跟上次備份比，有沒有改過。
struct BackupCheck: Decodable {
    struct Item: Decodable { let name, state: String; let files: [String] }
    let projects: [Item]
    let seconds: Double
}

struct TodoGroup: Decodable, Identifiable {
    let folder, project: String
    let items: [String]
    var id: String { folder }
}

struct Today: Decodable, Identifiable {
    let project, summary: String
    let time: Double
    var id: String { "\(project)\(time)" }
}

struct ServerState: Decodable {
    let features: [Feature]
    let speech: Speech
    let backup: Backup
    let todos: [TodoGroup]
    let today: [Today]
    let errors: [String]
    /// 比現在新的版本；沒有，或背景服務是舊版，就是 `nil`。
    let update: Newer?
    /// 專案放在哪個資料夾；背景服務是舊版就是 `nil`。
    let codebase: Folder?

    struct Folder: Decodable { let path: String; let exists: Bool }
    struct Newer: Decodable { let version, url: String }
}

struct Part: Decodable, Identifiable {
    let name: String
    let tokens: Int?
    let cost: Double
    let part: Double
    var id: String { name }
}

struct Usage: Decodable {
    struct Share: Decodable { let five, week: Double? }
    struct Session: Decodable, Identifiable {
        struct Detail: Decodable { let sources, kinds, models, days: [Part] }
        let id, project, title: String
        let tokens, calls: Int
        let cost, last: Double
        let share: Share
        let peak: Double?
        let detail: Detail
    }
    struct Official: Decodable {
        struct Reading: Decodable { let percent, time: Double; let expired: Bool }
        let five, week: Reading?
    }
    struct Total: Decodable { let tokens: Int; let share: Share; let peak, peak_at: Double? }
    struct Promotion: Decodable { let name: String; let factor, end: Double }
    /// 每週額度什麼時候重設。weekday 0 是星期一；source 是 official、own 或 unknown。
    struct Reset: Decodable, Equatable { let weekday: Int; let time, source: String }
    struct Week: Decodable, Identifiable {
        struct Item: Decodable { let project, title: String; let tokens: Int; let share_max: Double? }
        let start, end: String
        let tokens: Int
        let share_max, peak_max, official: Double?
        let folders: [Part]
        let sessions: [Item]
        var id: String { start }
    }
    let since: Double
    let sessions: [Session]
    let official: Official
    let total: Total
    let promotion: Promotion?
    let unlisted: [String]
    let weeks: [Week]
    let weekly_on: Bool
    let reset: Reset
}

struct Skill: Decodable, Identifiable {
    let name, short, description: String
    let group, sub: String?
    let files, size: Int
    let updated: Double
    var id: String { name }
}

struct Skills: Decodable {
    struct Category: Decodable { let name: String; let subs: [String] }
    let skills: [Skill]
    let categories: [Category]
    /// 編輯分類用，連同每個分類裡有哪些 skill。
    let editable: [SkillGroup]
    let sync: Sync

    /// 分類在使用者的幾台電腦之間同步。
    struct Sync: Decodable {
        struct News: Decodable { let changes: [String]; let time: Double }
        /// 兩台放得不一樣，要使用者選。
        struct Apart: Decodable, Identifiable { let skill, here, there: String; var id: String { skill } }
        let on, running: Bool
        let time: Double?
        let problem: String
        /// 從另一台拿到的修改，按「知道了」才不見。
        let news: News?
        let apart: [Apart]
    }
}

struct SkillGroup: Decodable {
    struct Sub: Decodable { let name: String; let skills: [String] }
    let name: String
    let subs: [Sub]
}

struct ServiceError: LocalizedError {
    let errorDescription: String?
}

@MainActor @Observable final class Service {
    static let shared = Service()
    /// 測試時可以換成另外開的服務。
    private static let base = URL(string: "http://127.0.0.1:\(ProcessInfo.processInfo.environment["ASSISTANT_ARTHUR_DASHBOARD_PORT"] ?? "47321")")!

    var state: ServerState?
    var offline: String?
    var toast = ""
    var check: BackupCheck?
    /// 正在編輯的試聽內容；`nil` 代表沒動過，跟著背景服務記住的。
    var sample: String?
    @ObservationIgnored private var clearing: Task<Void, Never>?

    /// 這個功能有沒有開。關著的功能，頁面和區塊都不出現；還沒讀到資料時先當作開著。
    func on(_ key: String) -> Bool { state?.features.first { $0.key == key }?.on ?? true }

    func get<T: Decodable>(_ path: String, _ type: T.Type) async throws -> T {
        try await JSONDecoder().decode(type, from: load(URLRequest(url: URL(string: path, relativeTo: Self.base)!, timeoutInterval: 90)))
    }

    @discardableResult func post(_ path: String, _ body: [String: Any]) async throws -> Data {
        var request = URLRequest(url: URL(string: path, relativeTo: Self.base)!, timeoutInterval: 90)
        request.httpMethod = "POST"
        request.setValue("application/json", forHTTPHeaderField: "Content-Type")
        request.setValue("1", forHTTPHeaderField: "X-Arthur")
        request.httpBody = try JSONSerialization.data(withJSONObject: body)
        return try await load(request)
    }

    private func load(_ request: URLRequest) async throws -> Data {
        let (data, response) = try await URLSession.shared.data(for: request)
        let code = (response as? HTTPURLResponse)?.statusCode ?? 0
        guard code == 200 else {
            let reply = try? JSONSerialization.jsonObject(with: data) as? [String: Any]
            throw ServiceError(errorDescription: (reply?["error"] ?? reply?["message"]) as? String ?? "背景服務回應 \(code)")
        }
        return data
    }

    func refresh() async {
        do {
            state = try await get("/api/state", ServerState.self)
            offline = nil
        } catch is CancellationError {
        } catch let error as DecodingError {
            offline = "背景服務是舊版，請重新啟動它。（\(error.localizedDescription)）"
        } catch {
            offline = "背景服務沒有回應。（\(error.localizedDescription)）"
        }
    }

    /// 看哪些專案改過、還沒備份。只在打開控制台和備份完的時候做。
    func checkProjects() async {
        guard on("backup") else { return check = nil }
        check = try? await get("/api/backup/check", BackupCheck.self)
    }

    /// 做一件事，成功或失敗都讓使用者看到，然後更新畫面。
    func act(_ path: String, _ body: [String: Any], done: String = "") async {
        do {
            try await post(path, body)
            if !done.isEmpty { say(done) }
        } catch {
            say(error.localizedDescription)
        }
        await refresh()
    }

    /// 試聽。編輯過的內容會一起送出，由背景服務記住。
    func preview(_ voice: String) async throws {
        var body: [String: Any] = ["voice": voice]
        if state?.speech.sample != nil, let sample { body["text"] = sample }
        defer { Task { await refresh() } }
        try await post("/api/speak/preview", body)
    }

    func say(_ message: String) {
        toast = message
        clearing?.cancel()
        clearing = Task {
            try? await Task.sleep(for: .seconds(3))
            if !Task.isCancelled { toast = "" }
        }
    }

    /// 重新啟動背景服務，更新程式之後用。
    func restart() async {
        let result = await Task.detached { () -> Int32 in
            let process = Process()
            process.executableURL = URL(fileURLWithPath: "/bin/launchctl")
            process.arguments = ["kickstart", "-k", "gui/\(getuid())/com.assistant-arthur.dashboard"]
            guard (try? process.run()) != nil else { return -1 }
            process.waitUntilExit()
            return process.terminationStatus
        }.value
        guard result == 0 else { return say("背景服務啟動不了，可能還沒安裝。") }
        for _ in 0..<20 {
            try? await Task.sleep(for: .milliseconds(400))
            await refresh()
            if offline == nil { return say("背景服務已重新啟動") }
        }
    }
}

// MARK: - 文字格式

enum Show {
    static let weekdays = ["星期一", "星期二", "星期三", "星期四", "星期五", "星期六", "星期日"]

    static func ago(_ time: Double?) -> String {
        guard let time, time > 0 else { return "還沒跑過" }
        let seconds = max(0, Int(Date().timeIntervalSince1970 - time))
        return switch seconds {
        case ..<60: "剛剛"
        case ..<3600: "\(seconds / 60) 分鐘前"
        case ..<86400: "\(seconds / 3600) 小時前"
        default: "\(seconds / 86400) 天前"
        }
    }

    static func moment(_ time: Double) -> String {
        Date(timeIntervalSince1970: time).formatted(.dateTime.month().day().hour().minute().locale(Locale(identifier: "zh_TW")))
    }

    static func day(_ time: Double) -> String {
        // 要指定時區：這個格式預設是格林威治時間，早上八點以前會變成前一天
        Date(timeIntervalSince1970: time).formatted(Date.ISO8601FormatStyle(timeZone: .current).year().month().day())
    }

    static func tokens(_ count: Int) -> String {
        let value = Double(count)
        if value >= 1e8 { return String(format: "%.0fM", value / 1e6) }
        if value >= 1e6 { return String(format: "%.1fM", value / 1e6) }
        return value >= 1e3 ? String(format: "%.0fK", value / 1e3) : "\(count)"
    }

    /// 占比一律寫成小數，例如 0.56。
    static func ratio(_ value: Double?) -> String {
        guard let value else { return "資料不足" }
        if value > 0, value < 0.001 { return "不到 0.001" }
        return String(format: value >= 0.1 || value == 0 ? "%.2f" : "%.3f", value)
    }

    static func size(_ bytes: Int) -> String {
        bytes < 1024 ? "\(bytes) B" : bytes < 1_048_576 ? String(format: "%.1f KB", Double(bytes) / 1024) : String(format: "%.1f MB", Double(bytes) / 1_048_576)
    }
}

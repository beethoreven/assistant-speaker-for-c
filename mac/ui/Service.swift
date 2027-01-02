// 控制台的資料：讀寫這台電腦上的背景服務（只聽 127.0.0.1）。
import AppKit
import CryptoKit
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
    /// 金鑰檔防護暫時開放到什麼時候，沒有開放是 0。
    let open_until: Double?
    var id: String { key }
    var isGuard: Bool { key == "auto_block_credential" }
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
    /// 正在下載的聲音，跟 `VoiceChoices.job` 一樣；背景服務是舊版就是 `nil`。
    let voice_job: VoiceChoices.Job?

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
        /// 哪一台電腦的，空的就是這台。
        let machine: String
        let tokens, calls: Int
        let cost, last: Double
        let share: Share
        let peak: Double?
        let detail: Detail
    }
    /// 跟使用者的別台電腦同步。machines 是拿得到資料的別台，last 是它最後一次用量的時間；here 是這台的名稱。
    struct Sync: Decodable {
        struct Machine: Decodable, Identifiable { let name: String; let last: Double; var id: String { "\(name) \(last)" } }
        let on: Bool
        let problem, here: String
        let machines: [Machine]
    }
    struct Total: Decodable { let tokens: Int; let share: Share; let peak: Double? }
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
    let total: Total
    /// 官方算進去、但這幾台電腦的紀錄說明不了的，占一週上限多少。
    let elsewhere: Double
    let sync: Sync
    let promotion: Promotion?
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

/// 連得到，但不能確認是自己的背景服務。
struct StrangerError: LocalizedError {
    let errorDescription: String?
}

/// 同一份資料可能同時問了好幾次。比較早問的晚到了就不用，不然會把新的蓋回舊的樣子。問之前拿號碼，回來時看能不能用。
struct Latest {
    private var asked = 0, shown = 0

    mutating func ask() -> Int {
        asked += 1
        return asked
    }

    mutating func take(_ mine: Int) -> Bool {
        guard mine >= shown else { return false }
        shown = mine
        return true
    }
}

@MainActor @Observable final class Service {
    static let shared = Service()
    /// 測試時可以換成另外開的服務。
    private static let base = URL(string: "http://127.0.0.1:\(ProcessInfo.processInfo.environment["ASSISTANT_SPEAKER_FOR_C_DASHBOARD_PORT"] ?? "47331")")!

    var state: ServerState?
    var offline: String?
    var toast = ""
    var check: BackupCheck?
    /// 正在編輯的試聽內容；`nil` 代表沒動過，跟著背景服務記住的。
    var sample: String?
    /// 使用者看過、按掉的聲音下載失敗。
    private var dismissed = ""
    @ObservationIgnored private var clearing: Task<Void, Never>?
    @ObservationIgnored private var latest = Latest()
    /// 確認過是自己的服務：權杖，和記到什麼時候。一直記著的話，服務停掉之後換成別人占著這個埠，會不知道。
    @ObservationIgnored private var met: (token: String, until: Date)?

    /// 這個功能有沒有開。關著的功能，頁面和區塊都不出現；還沒讀到資料時先當作開著。
    func on(_ key: String) -> Bool { state?.features.first { $0.key == key }?.on ?? true }

    /// 聲音沒有下載成功、使用者還沒看過的原因；沒有就是空的。「管理聲音」關掉之後才失敗的，在那裡看不到。
    var voiceFailure: String {
        guard let job = state?.voice_job, job.error != dismissed else { return "" }
        return job.error
    }

    func dismissVoiceFailure() { dismissed = voiceFailure }

    func get<T: Decodable>(_ path: String, _ type: T.Type) async throws -> T {
        try await JSONDecoder().decode(type, from: load(URLRequest(url: URL(string: path, relativeTo: Self.base)!, timeoutInterval: 90)))
    }

    @discardableResult func post(_ path: String, _ body: [String: Any]) async throws -> Data {
        var request = URLRequest(url: URL(string: path, relativeTo: Self.base)!, timeoutInterval: 90)
        request.httpMethod = "POST"
        request.setValue("application/json", forHTTPHeaderField: "Content-Type")
        request.setValue("1", forHTTPHeaderField: "X-Assistant-Speaker-For-C")
        request.httpBody = try JSONSerialization.data(withJSONObject: body)
        return try await load(request)
    }

    /// 送任何東西之前，先確認占著這個埠的是自己的背景服務：這台電腦的其他帳號也用得到同一個埠。送一串亂數過去，
    /// 對方要拿只有本人讀得到的權杖算出一樣的結果，對了才帶著權杖送。算法跟 assistant_speaker_for_c/dashboard.py 的 proof 一樣。
    private func token(fresh: Bool) async throws -> String {
        if !fresh, let met, met.until > Date.now { return met.token }
        let challenge = UUID().uuidString + UUID().uuidString
        var request = URLRequest(url: URL(string: "/hello", relativeTo: Self.base)!, timeoutInterval: 90)
        request.setValue(challenge, forHTTPHeaderField: "X-Assistant-Speaker-For-C-Challenge")
        let (data, response) = try await URLSession.shared.data(for: request)
        let port = Self.base.port ?? 0
        guard (response as? HTTPURLResponse)?.statusCode == 200 else {
            throw StrangerError(errorDescription: "背景服務是舊版，請重新啟動它。重新啟動之後還是這樣，就是 \(port) 這個埠被另一個帳號或別的程式用了。")
        }
        let stranger = StrangerError(errorDescription: "\(port) 這個埠被這台電腦上另一個帳號的語音助教用了，連不到你自己的背景服務。登出那個帳號，半分鐘內就會接上。")
        // 沒有權杖：自己的服務第一次回答之前就會產生，所以在回答的一定是別人
        guard let saved = try? String(contentsOf: Setup.stateFolder.appending(path: "service_token"), encoding: .utf8) else { throw stranger }
        let token = saved.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !token.isEmpty else { throw stranger }
        let code = HMAC<SHA256>.authenticationCode(for: Data(challenge.utf8), using: SymmetricKey(data: Data(token.utf8)))
        let proof = code.map { String(format: "%02x", $0) }.joined()
        guard String(decoding: data, as: UTF8.self).contains("\"\(proof)\"") else { throw stranger }
        met = (token: token, until: Date.now + 60)
        return token
    }

    private func load(_ request: URLRequest) async throws -> Data {
        // 要對方做事的，內容可能是使用者剛貼上的金鑰：每次都重新確認，不用記著的
        var (data, code) = try await send(request, fresh: request.httpMethod == "POST")
        if code == 403 { (data, code) = try await send(request, fresh: true) } // 服務重新啟動過，權杖換了。被拒絕的什麼都還沒做，可以再送
        guard code == 200 else {
            let reply = try? JSONSerialization.jsonObject(with: data) as? [String: Any]
            throw ServiceError(errorDescription: (reply?["error"] ?? reply?["message"]) as? String ?? "背景服務回應 \(code)")
        }
        return data
    }

    /// 自己取消的（換頁、關掉視窗、又問了一次）一律是 `CancellationError`：那不是出錯，不用告訴使用者。
    private func send(_ request: URLRequest, fresh: Bool) async throws -> (Data, Int) {
        var request = request
        do {
            let mine = try await token(fresh: fresh)
            request.setValue(mine, forHTTPHeaderField: "X-Assistant-Speaker-For-C-Token")
            let (data, response) = try await URLSession.shared.data(for: request)
            return (data, (response as? HTTPURLResponse)?.statusCode ?? 0)
        } catch let error as URLError where error.code == .cancelled {
            throw CancellationError()
        } catch {
            met = nil
            throw error
        }
    }

    func refresh() async {
        let mine = latest.ask()
        do {
            let now = try await get("/api/state", ServerState.self)
            guard latest.take(mine) else { return }
            state = now
            if now.voice_job?.error.isEmpty ?? true { dismissed = "" } // 又下載了一次，再失敗要重新說
            offline = nil
        } catch is CancellationError {
        } catch {
            guard latest.take(mine) else { return }
            if error is StrangerError {
                offline = error.localizedDescription
            } else {
                offline = error is DecodingError ? "背景服務是舊版，請重新啟動它。（\(error.localizedDescription)）" : "背景服務沒有回應。（\(error.localizedDescription)）"
            }
        }
    }

    /// 看哪些專案改過、還沒備份。打開控制台、備份完，以及視窗開著時每分鐘做一次。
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

    /// 從對話框打開一個開關。剛更新完，背景服務要一下子才會好：連不上就等它，好了自動完成，不用使用者再按一次。
    /// 只用在「設成開」這種重送也沒關係的。
    func turnOn(_ path: String, _ body: [String: Any]) async {
        let talk = App.shared.stage?.talk
        let starting = "背景服務啟動中，好了會自動打開。"
        var problem = ""
        let until = Date.now + 60
        while true {
            do {
                try await post(path, body)
                break
            } catch let error as URLError where [.cannotConnectToHost, .networkConnectionLost].contains(error.code) {
                guard Date.now < until else {
                    problem = "背景服務一直沒有啟動。到控制台的「設定」按「重新啟動」，再回來打開。"
                    break
                }
                talk?.note = starting
                try? await Task.sleep(for: .milliseconds(500))
            } catch {
                problem = error.localizedDescription
                break
            }
        }
        await refresh()
        if !problem.isEmpty { App.shared.stage?.note(problem) } else if talk?.note == starting { talk?.note = "" }
    }

    /// 金鑰檔防護的關掉和開放。由 App 直接執行後端的程式，背景服務不接受：那個服務 Claude 也連得到。
    func credential(_ arguments: String...) async {
        do { say(try await Setup.shared.credential(arguments)) } catch { say(error.localizedDescription) }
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
            process.arguments = ["kickstart", "-k", "gui/\(getuid())/com.assistant-speaker-for-c.dashboard"]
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

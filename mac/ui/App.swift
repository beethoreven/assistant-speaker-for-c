// 跟 Rust 主程式的接點，以及介面共用的狀態。兩邊都在主執行緒，用 JSON 交換。
import AppKit
import SwiftUI

struct AvatarItem: Decodable, Identifiable, Hashable {
    let id: String
    let name: String
    let faces: [String]?
}

struct SessionItem: Decodable, Identifiable, Hashable {
    let id: String
    let title: String
    let cwd: String
    let folder: String
    let status: String

    var name: String { title.isEmpty ? "（還沒有標題）" : title }
}

/// 使用者說的一句話，確定送到之前都在這裡。
struct QueueItem: Decodable, Identifiable, Equatable {
    let id: Int
    let session, text, state, problem: String
}

struct AskItem: Decodable, Identifiable, Equatable {
    struct Question: Decodable, Equatable, Hashable {
        struct Option: Decodable, Equatable, Hashable {
            let label: String
            let description: String?
        }
        let question: String
        let header: String?
        let options: [Option]?
        let multiSelect: Bool?
    }
    let id: Int
    let kind: String
    let tool: String
    let detail: String
    /// 指令旁邊的說明，不會執行。
    let note: String
    let questions: [Question]?
    let title: String
    let folder: String
}

struct AppState: Decodable {
    var avatars: [AvatarItem] = []
    var avatar = ""
    var visible = true
    var on_top = true
    var login = false
    var version = ""
    var error: String?
    var sessions: [SessionItem] = []
    var asks: [AskItem] = []
    var queue: [QueueItem] = []
    /// 「跟人物對話」打開了沒。
    var connected = false
}

private struct Update: Decodable {
    struct Saying: Decodable {
        let text: String
        let seconds: Double
    }
    struct Moved: Decodable {
        let from: String
        let to: String
    }
    struct Started: Decodable {
        let id: String
        let text: String
    }
    let state: AppState?
    let saying: Saying?
    let caption: String?
    let quiet: Bool?
    let note: String?
    /// 沒送出去的話，還給使用者。
    let unsent: String?
    /// 剛從這裡開始的對話，和從這裡說的第一句。
    let started: Started?
    /// 同一個視窗換了對話。
    let moved: Moved?
    let library: [Conversation]?
    let open: String?
    /// 風格的設定檔換過了，重新讀。
    let look: Bool?
}

typealias Act = @Sendable @convention(c) (UnsafePointer<CChar>) -> Void

@MainActor @Observable final class App {
    static let shared = App()

    var state = AppState()
    @ObservationIgnored var act: Act?
    @ObservationIgnored var stage: Stage?

    func send(_ action: String, _ fields: [String: Any] = [:]) {
        let data = fields.merging(["do": action]) { _, new in new }
        guard let json = try? JSONSerialization.data(withJSONObject: data), let text = String(data: json, encoding: .utf8) else { return }
        text.withCString { act?($0) }
    }

    fileprivate func apply(_ update: Update) {
        if let state = update.state {
            self.state = state
            stage?.stateChanged()
        }
        if let saying = update.saying { stage?.caption.say(saying.text, seconds: saying.seconds) }
        if let text = update.caption { stage?.caption.read(text) }
        if update.quiet == true { stage?.caption.quiet() }
        if let library = update.library { stage?.talk.library = library }
        if let started = update.started { stage?.talk.began(started.id, words: started.text) }
        if let moved = update.moved { stage?.talk.moved(from: moved.from, to: moved.to) }
        if let unsent = update.unsent { stage?.talk.giveBack(unsent) }
        if update.look == true { Look.shared.reload() }
        if let note = update.note { stage?.note(note) }
        switch update.open {
        case nil: break
        case "chat": stage?.note("")
        case let name: Dashboard.shared.open(name.flatMap(Page.init(name:)))
        }
    }
}

@_cdecl("assistant_speaker_for_c_ui_start")
public func assistantSpeakerForCStart(_ stage: UnsafeRawPointer, _ act: @escaping @Sendable @convention(c) (UnsafePointer<CChar>) -> Void) {
    let address = Int(bitPattern: stage)
    MainActor.assumeIsolated {
        guard let pointer = UnsafeRawPointer(bitPattern: address) else { return }
        App.shared.act = act
        App.shared.stage = Stage(on: Unmanaged<NSView>.fromOpaque(pointer).takeUnretainedValue())
        NSApp.mainMenu = editingMenu()
        NSApp.delegate = OpenedFiles.shared
        Setup.shared.check()
    }
}

@_cdecl("assistant_speaker_for_c_ui_update")
public func assistantSpeakerForCUpdate(_ json: UnsafePointer<CChar>) {
    let data = Data(String(cString: json).utf8)
    MainActor.assumeIsolated {
        do {
            App.shared.apply(try JSONDecoder().decode(Update.self, from: data))
        } catch {
            App.shared.send("log", ["text": "介面讀不懂的更新：\(error)"])
        }
    }
}

/// 在 Finder 點兩下 .asfcm 檔案，就打開「建模」頁並匯入。
@MainActor final class OpenedFiles: NSObject, NSApplicationDelegate {
    static let shared = OpenedFiles()

    func application(_ application: NSApplication, open urls: [URL]) {
        guard !Setup.shared.refuse() else { return } // Claude Code 還不能用，先處理那個
        let files = urls.filter(\.isFileURL).map(\.path)
        Dashboard.shared.open(.modeling)
        Task { await Modeling.shared.bringIn(files) }
    }
}

/// 只有選單列圖示的 App 沒有選單，複製、貼上、復原這些快速鍵要有選單才會作用。
@MainActor private func editingMenu() -> NSMenu {
    let menu = NSMenu()
    let edit = NSMenu(title: "編輯")
    for (title, action, key) in [
        ("復原", Selector(("undo:")), "z"), ("重做", Selector(("redo:")), "Z"), ("剪下", #selector(NSText.cut(_:)), "x"),
        ("拷貝", #selector(NSText.copy(_:)), "c"), ("貼上", #selector(NSText.paste(_:)), "v"), ("全選", #selector(NSText.selectAll(_:)), "a"),
    ] {
        edit.addItem(withTitle: title, action: action, keyEquivalent: key)
    }
    let window = NSMenu(title: "視窗")
    window.addItem(withTitle: "關閉", action: #selector(NSWindow.performClose(_:)), keyEquivalent: "w")
    for submenu in [NSMenu(title: "語音助教"), edit, window] {
        let item = NSMenuItem()
        item.submenu = submenu
        menu.addItem(item)
    }
    return menu
}

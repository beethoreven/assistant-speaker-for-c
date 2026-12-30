// 對話框標題右邊的警示：說不出話時，告訴使用者是哪一個開關沒開。只顯示最上層的那一個。
import AppKit
import SwiftUI

/// 還沒打開的開關，由上往下：朗讀 → 念步驟名稱 → 這個對話的 speak。
enum Missing: Equatable {
    case feature(key: String, name: String)
    case speak(session: String)

    private static let order = ["speak", "step_announce"]

    static func first(features: [Feature], speaking: [String], session: String?) -> Missing? {
        for key in order {
            if let feature = features.first(where: { $0.key == key }), !feature.on { return .feature(key: key, name: feature.name) }
        }
        guard let session, !speaking.contains(session) else { return nil }
        return .speak(session: session)
    }

    var text: String {
        switch self {
        case .feature(_, let name): "\(name)：off"
        case .speak: "speak：off"
        }
    }

    @MainActor func turnOn() async {
        switch self {
        case .feature(let key, _): await Service.shared.turnOn("/api/feature", ["key": key, "on": true])
        case .speak(let session): await Service.shared.turnOn("/api/speak/session", ["session": session, "on": true])
        }
    }

    /// `session` 是對話框裡選的對話；還沒開始的新對話是 `nil`。
    @MainActor static func now(for session: String?) -> Missing? {
        guard let state = Service.shared.state else { return nil }
        return first(features: state.features, speaking: state.speech.sessions ?? [], session: session)
    }
}

/// 放在對話框標題的右邊：紅字只說明哪個沒開，旁邊的「on」才是按鈕。
struct WarningView: View {
    let session: String?
    @State private var working = false

    var body: some View {
        if let missing = Missing.now(for: session) {
            HStack(spacing: 6) {
                Text(missing.text).font(.caption.bold()).foregroundStyle(.red)
                Button("on") {
                    working = true
                    Task { await missing.turnOn(); working = false }
                }
                .buttonStyle(Pill(kind: .main, small: true)).disabled(working).help("打開").accessibilityLabel("\(missing.text)，打開")
            }
            .fixedSize()
        }
    }
}

/// 開關可能在別的地方改（控制台、在對話裡輸入 /speak on），檔案一變就重新讀。由系統通知，不用一直查。
@MainActor final class SwitchWatch {
    private var sources: [any DispatchSourceFileSystemObject] = []
    private var seen: [Date?] = []
    private var pending: Task<Void, Never>?
    private let folder: URL

    init() {
        let base = ProcessInfo.processInfo.environment["XDG_STATE_HOME"].flatMap { $0.isEmpty ? nil : $0 } ?? NSHomeDirectory() + "/.local/state"
        folder = URL(fileURLWithPath: base).appendingPathComponent("assistant-speaker-for-c")
        try? FileManager.default.createDirectory(at: folder.appendingPathComponent("speak"), withIntermediateDirectories: true)
        for path in [folder.path, folder.appendingPathComponent("speak").path] {
            let file = Darwin.open(path, O_EVTONLY)
            guard file >= 0 else { continue }
            let source = DispatchSource.makeFileSystemObjectSource(fileDescriptor: file, eventMask: .write, queue: .main)
            source.setEventHandler { [weak self] in MainActor.assumeIsolated { self?.changed() } }
            source.setCancelHandler { close(file) }
            source.resume()
            sources.append(source)
        }
        Task { [weak self] in // 剛登入時背景服務可能比較慢才好
            while Service.shared.state == nil {
                await Service.shared.refresh()
                if Service.shared.state == nil { try? await Task.sleep(for: .seconds(10)) }
            }
            self?.seen = self?.times() ?? []
        }
    }

    private func times() -> [Date?] {
        ["features.json", "speak"].map { try? FileManager.default.attributesOfItem(atPath: folder.appendingPathComponent($0).path)[.modificationDate] as? Date }
    }

    /// 說話時這個資料夾會一直有暫存檔進出，只有開關真的變了才重讀。
    private func changed() {
        let now = times()
        guard now != seen else { return }
        seen = now
        pending?.cancel()
        pending = Task {
            try? await Task.sleep(for: .milliseconds(200))
            if !Task.isCancelled { await Service.shared.refresh() }
        }
    }
}

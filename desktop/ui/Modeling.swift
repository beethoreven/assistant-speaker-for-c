// 控制台的「建模」頁：給參考圖 → 複製提示詞去 ChatGPT → 把生好的圖拖回來，其他自動做完。下面是做好的角色。
import AppKit
import SwiftUI
import UniformTypeIdentifiers

struct ModelingState: Decodable {
    struct Project: Decodable, Identifiable, Equatable {
        let id, name, step, message, prompt, fix, picture: String
        let custom, recovered: Bool
        /// 檢查說有問題，還能不能硬用這張。
        let insist: Bool
        let second: Second
        let problems: [String]
        let retry_at, expires: Double?
        /// 做完留下的訊息，使用者按「知道了」才會不見。
        let finished: Finished?

        var working: Bool { ["writing", "checking", "cutting", "repairing", "rigging"].contains(step) }
        /// 五個階段裡走到第幾個。
        var stage: Int {
            switch step {
            case "writing": 0
            case "ready", "checking", "rejected": 1
            case "cutting", "waiting": 2
            case "repairing", "rigging": 3
            case "done": 4
            default: 1
            }
        }
    }
    /// 第二張圖：同一張、閉著眼睛和嘴巴。可以不給。
    struct Second: Decodable, Equatable {
        let prompt, note: String
        let added: Bool
    }
    struct Finished: Decodable, Equatable {
        let title: String
        let changes: [String]
        let time: Double
    }
    /// 使用者自己的畫風規格，所有角色共用。
    struct Drawing: Decodable, Equatable {
        let name, title: String
        let pictures: [String]
    }
    /// 做好的角色和畫風 DNA 在 GitHub 上的備份。
    struct Backup: Decodable, Equatable {
        /// 這台和備份都改過，要使用者選。
        struct Apart: Decodable, Equatable, Identifiable { let id, name: String }
        let running, ok: Bool
        let result: String
        let pending, missing: [String]
        /// 備份裡比這台新的，通常是在另一台電腦改的。
        let newer: [String]
        let apart: [Apart]
        let time: Double?
    }
    let supported, installed, installing, key, token: Bool
    let install_error, page: String
    let style: Drawing
    let projects: [Project]
    let characters: [Persona]
    let backup: Backup
}

struct Persona: Decodable, Identifiable, Equatable {
    struct Style: Decodable, Equatable {
        var smile = 1.0, energy = 1.0, eyes = 1.0, mouth = 0.0
        var fields: [String: Double] { ["smile": smile, "energy": energy, "eyes": eyes, "mouth": mouth] }
    }
    let id: String
    var name, description: String
    var style: Style
    var replace: [String: String]
    var voice: String
    let portrait: String
    /// 可以補第二張圖的才有；別人給的角色沒有。
    var second: ModelingState.Second?
}

@MainActor @Observable final class Modeling {
    static let shared = Modeling()
    var state: ModelingState?
    var problem = ""
    /// 讀不到是因為背景服務太舊，少了欄位。
    private(set) var outdated = false
    @ObservationIgnored private var latest = Latest()
    /// 有幾個畫面在看，和替它們更新的那一個迴圈。
    @ObservationIgnored private var watchers = 0
    @ObservationIgnored private var watching: Task<Void, Never>?

    func refresh() async {
        let mine = latest.ask()
        do {
            let now = try await Service.shared.get("/api/modeling", ModelingState.self)
            guard latest.take(mine) else { return }
            state = now
            problem = ""
        } catch is CancellationError {
        } catch {
            guard latest.take(mine) else { return }
            problem = error.localizedDescription
            outdated = error is DecodingError
        }
    }

    /// 多久更新一次（秒）。有事情在做就看得更勤，沒在看就放慢。
    static func pace(busy: Bool, seen: Bool) -> Int { !seen ? 60 : busy ? 2 : 8 }

    /// 畫面開著時定期更新。頁面和疊在它上面的面板會同時在看，所以迴圈只有一個，最後一個離開才停。
    func watch() async {
        watchers += 1
        if watchers == 1 {
            watching = Task {
                while !Task.isCancelled {
                    await refresh()
                    let busy = state.map { $0.installing || $0.backup.running || $0.projects.contains(where: \.working) } ?? false
                    await Dashboard.shared.rest(Modeling.pace(busy: busy, seen: Dashboard.shared.seen))
                }
            }
        }
        while !Task.isCancelled { try? await Task.sleep(for: .seconds(3600)) } // 畫面關掉時會被取消，馬上往下走
        watchers -= 1
        if watchers == 0 { watching?.cancel() }
    }

    /// 做一件事，然後更新畫面。回傳有沒有做成，沒做成的原因會跳出來。
    @discardableResult func act(_ path: String, _ body: [String: Any]) async -> Bool {
        var done = true
        do { try await Service.shared.post(path, body) } catch {
            done = false
            Service.shared.say(error.localizedDescription)
        }
        await refresh()
        return done
    }

    // MARK: 請 Claude 照描述調個性

    /// 還在等，還是調好了、沒調成。
    struct Tuning {
        struct Answer: Decodable, Equatable { let style: Persona.Style; let replace: [String: String]; let summary: String }
        var running = false, ok = true, note = ""
        /// 調好的結果，開著的面板拿去用。
        var answer: Answer?
    }

    /// 用角色的編號找。關掉面板之後事情還在做，所以記在這裡；結果看過了就拿掉。
    private(set) var tunings: [String: Tuning] = [:]
    /// 面板最後一次存檔，結果是有沒有存成。
    @ObservationIgnored var saving: Task<Bool, Never>?
    /// 開著的面板是哪個角色。
    @ObservationIgnored var open: String?

    func tune(_ id: String, _ description: String, _ faces: [String]) async {
        guard tunings[id]?.running != true else { return }
        tunings[id] = Tuning(running: true)
        do {
            let answer = try JSONDecoder().decode(Tuning.Answer.self, from: await Service.shared.post("/api/characters/tune", ["description": description, "faces": faces]))
            if open != id { // 面板關掉了：只存調好的這兩樣，名字、描述和聲音後來可能又改過
                _ = await saving?.value
                try await Service.shared.post("/api/characters/save", ["id": id, "style": answer.style.fields, "replace": answer.replace])
                await refresh()
            }
            tunings[id] = Tuning(note: answer.summary, answer: answer) // 開著的面板拿去用，由它存，才不會跟正在拉的拉桿互相蓋掉
        } catch { tunings[id] = Tuning(ok: false, note: error.localizedDescription) }
    }

    /// 角色的面板關掉了。
    func closed(_ id: String) async {
        open = nil
        if tunings[id]?.running == false { tunings[id] = nil }
        _ = await saving?.value // 剛改的存好再重讀，不然再打開會是舊的
        await refresh()
    }

    // MARK: 傳給別人、從別人那裡拿來

    /// 角色存成的檔案。
    static let kind = UTType(filenameExtension: "asfcm", conformingTo: .data) ?? .data
    /// 匯入的結果，跳出來給使用者看，留到關掉為止：重名、少了聲音這些事不能一閃就不見。
    private(set) var brought: [String] = []
    /// 剛匯入的最後一個角色，可以馬上換過去；都沒有成功就是空的。
    private(set) var newcomer = ""
    private(set) var bringing = false
    @ObservationIgnored private var coming: [String] = []

    /// 匯入一個或多個檔案。正在匯入時又送來的，接在後面一起做。點兩下檔案打開 App 時，背景服務可能還沒起來，所以會等一下。
    func bringIn(_ files: [String]) async {
        struct Answer: Decodable { let id, name, note: String }
        coming += files
        guard !coming.isEmpty, !bringing else { return }
        bringing = true
        defer { bringing = false }
        for _ in 0..<20 {
            await refresh()
            if problem.isEmpty { break }
            try? await Task.sleep(for: .milliseconds(500))
        }
        repeat {
            var results: [String] = [], last = ""
            while !coming.isEmpty {
                let file = coming.removeFirst()
                do {
                    let answer = try JSONDecoder().decode(Answer.self, from: await Service.shared.post("/api/characters/import", ["file": file]))
                    results.append("已經匯入「\(answer.name)」。\(answer.note)")
                    last = answer.id
                } catch { results.append("\((file as NSString).lastPathComponent)：\(error.localizedDescription)") }
            }
            await refresh()
            brought += results // 上一次的還開著就接在後面
            if !last.isEmpty { newcomer = last }
        } while !coming.isEmpty // 更新畫面的時候又送來的
    }

    /// 匯入的結果看過了。
    func seen() {
        brought = []
        newcomer = ""
    }

    /// 選要存在哪裡，取消就是 `nil`。只能在按鈕的動作裡直接叫：放進 Task 的話，視窗開著的時候主佇列會停住，人物不動、Claude 的提問也跳不出來。
    func place(for character: Persona) -> URL? {
        let panel = NSSavePanel()
        panel.nameFieldStringValue = character.name.replacingOccurrences(of: "/", with: "-") + ".asfcm"
        panel.allowedContentTypes = [Self.kind]
        return panel.runModal() == .OK ? panel.url : nil
    }

    /// 存成一個檔案，回傳要告訴使用者的話。
    func export(_ character: Persona, to url: URL) async -> String {
        do {
            try await Service.shared.post("/api/characters/export", ["id": character.id]).write(to: url)
            return "已經存成 \(url.lastPathComponent)"
        } catch { return "匯出失敗：\(error.localizedDescription)" }
    }
}

struct ModelingPage: View {
    @State private var modeling = Modeling.shared
    @State private var name = ""
    @State private var details = ""
    @State private var removing: ModelingState.Project?

    var body: some View {
        Board(title: "建模", subtitle: "你只要做兩件事：給參考圖，再把 ChatGPT 生好的圖拖回來") {
            if let state = modeling.state {
                if !state.supported {
                    Card { Label("這台電腦不能建模，只能選用做好的角色。", systemImage: "exclamationmark.triangle.fill").foregroundStyle(.orange) }
                    ImportCard()
                } else {
                    if !state.installed { InstallCard(state: state) }
                    if !state.key { KeyCard(saved: false) }
                    if state.style.name.isEmpty { StyleCard(style: state.style) }
                    newCharacter
                    ImportCard()
                    ForEach(state.projects) { project in
                        if project.step != "done" {
                            ProjectCard(project: project, page: state.page) { removing = project }
                        } else if let finished = project.finished { // 進度原本就在這裡，做完也在同一個地方交代
                            Card {
                                HStack(alignment: .top, spacing: 14) {
                                    Portrait(path: project.picture, size: 60)
                                    VStack(alignment: .leading, spacing: 7) {
                                        Text(state.characters.first { $0.id == project.id }?.name ?? project.name).font(.headline)
                                        FinishedNote(id: project.id, finished: finished)
                                    }
                                }
                            }
                        }
                    }
                }
                Card("我的角色", note: "要傳給別人，按「管理」再按「匯出模型」。") { CharacterRows() }
                if Service.shared.on("backup") { BackupCard(backup: state.backup) }
                if state.supported {
                    if !state.style.name.isEmpty { StyleCard(style: state.style) }
                    if state.key { KeyCard(saved: true) }
                    TokenCard(saved: state.token)
                }
            } else if modeling.problem.isEmpty {
                ProgressView().frame(maxWidth: .infinity)
            } else {
                Card {
                    Label("讀不到建模的資料" + (modeling.outdated ? "，背景服務可能還是舊版" : "") + "。（\(modeling.problem)）", systemImage: "exclamationmark.triangle.fill").foregroundStyle(.orange)
                    Button("重新啟動背景服務") { Task { await Service.shared.restart(); await modeling.refresh() } }
                }
            }
        }
        .confirmationDialog("刪掉這次的製作？", isPresented: Binding(get: { removing != nil }, set: { if !$0 { removing = nil } }), presenting: removing) { project in
            Button("刪除", role: .destructive) { Task { await modeling.act("/api/modeling/remove", ["id": project.id]) } }
        } message: { _ in Text("參考圖、提示詞和做到一半的檔案會刪掉，不能復原。已經做好的角色不受影響。") }
        .sheet(isPresented: Binding(get: { !modeling.brought.isEmpty }, set: { if !$0 { modeling.seen() } })) { ImportResult() }
        .task { await modeling.watch() }
    }

    private var newCharacter: some View {
        Card("做一個新角色") {
            PictureWell(title: "把角色的參考圖拖進來", types: [.image]) { file in begin(file) }
            DisclosureGroup("名字和角色資料（可以不填，要填請先填再拖圖）") {
                TextField("名字，不填就由 Claude 取一個", text: $name).field()
                TextField("這個角色自己的資料，例如身高、個性、服裝細節（畫風不用寫，會照你的畫風 DNA）", text: $details, axis: .vertical).lineLimit(3...10).field()
            }
        }
    }

    /// 送出新角色。送成了才清空，沒送成不用重打。
    private func begin(_ file: String) {
        let (sentName, sentDetails) = (name, details)
        Task {
            guard await modeling.act("/api/modeling/new", ["picture": file, "name": sentName, "details": sentDetails]) else { return }
            if name == sentName { name = "" } // 不一樣就是已經在打下一個了
            if details == sentDetails { details = "" }
        }
    }
}

/// 匯入的結果。開著的時候又匯入別的會接在後面，系統的提示視窗打開之後內容不一定會跟著變，所以用面板。
private struct ImportResult: View {
    @State private var modeling = Modeling.shared

    var body: some View {
        VStack(alignment: .leading, spacing: 14) {
            Text("匯入模型").font(.headline)
            if modeling.brought.count > 6 { ScrollView { results }.frame(height: 300) } else { results } // 很多的時候捲動，按鈕才不會被擠出去
            HStack {
                Spacer()
                if !modeling.newcomer.isEmpty {
                    Button("換成這個角色") {
                        App.shared.send("avatar", ["id": modeling.newcomer])
                        modeling.seen()
                    }
                }
                Button("好") { modeling.seen() }.buttonStyle(.main).keyboardShortcut(.defaultAction)
            }
        }
        .padding(20).frame(width: 400)
        .themed()
    }

    private var results: some View {
        VStack(alignment: .leading, spacing: 8) { ForEach(Array(modeling.brought.enumerated()), id: \.offset) { Text($0.element) } }
            .frame(maxWidth: .infinity, alignment: .leading).fixedSize(horizontal: false, vertical: true)
    }
}

/// 別人給的模型。跟「做一個新角色」一樣是多一個角色的方法，所以放在它旁邊，不跟已經有的放在一起。
private struct ImportCard: View {
    @State private var modeling = Modeling.shared

    var body: some View {
        Card(title: "匯入模型", note: "別人用「匯出模型」給你的 .asfcm 檔案，拖進來就能用，不用建模。") {
            if modeling.bringing { ProgressView().controlSize(.small) }
        } content: {
            PictureWell(title: "把 .asfcm 檔案拖進來", types: [Modeling.kind], icon: "tray.and.arrow.down", several: { files in Task { await modeling.bringIn(files) } })
                .disabled(modeling.bringing)
        }
    }
}

/// 縮圖存在這台電腦上，直接讀檔案。
struct Portrait: View {
    let path: String
    let size: CGFloat

    var body: some View {
        Group {
            if let image = path.isEmpty ? nil : NSImage(contentsOfFile: path) {
                Image(nsImage: image).resizable().aspectRatio(contentMode: .fill)
            } else {
                Image(systemName: "person.fill").foregroundStyle(Look.shared.theme.muted).frame(maxWidth: .infinity, maxHeight: .infinity).background(.quaternary)
            }
        }
        .frame(width: size, height: size, alignment: .top)
        .clipShape(RoundedRectangle(cornerRadius: size * 0.2, style: .continuous))
    }
}

/// 可以拖檔案、從瀏覽器直接拖圖、選檔案或貼上。最後都變成一個檔案路徑。
struct PictureWell: View {
    let title: String
    let types: [UTType]
    var icon = "photo.badge.arrow.down"
    /// 要排在 several 前面：呼叫時直接接在後面的 { }，會對到第一個收函式的參數。
    var take: (String) -> Void = { _ in }
    /// 一次可以給好幾個檔案的才設，設了就不會呼叫 take。
    var several: (([String]) -> Void)?
    @State private var over = false

    var body: some View {
        VStack(spacing: 8) {
            Image(systemName: icon).font(.title).foregroundStyle(over ? AnyShapeStyle(.tint) : AnyShapeStyle(.secondary))
            Text(title).fontWeight(.medium)
            HStack {
                Button("選檔案…") { pick() }
                if types.contains(.image) { Button("貼上圖片") { paste() } }
            }
        }
        .frame(maxWidth: .infinity).padding(.vertical, 16)
        .background(.tint.opacity(over ? 0.12 : 0), in: RoundedRectangle(cornerRadius: 12, style: .continuous))
        .overlay(RoundedRectangle(cornerRadius: 12, style: .continuous).strokeBorder(style: StrokeStyle(lineWidth: 1.4, dash: [6, 5])).foregroundStyle(over ? AnyShapeStyle(.tint) : AnyShapeStyle(.tertiary)))
        .contentShape(Rectangle())
        .onDrop(of: [.fileURL] + types, isTargeted: $over) { drop($0) }
    }

    private func pick() {
        let panel = NSOpenPanel()
        panel.allowedContentTypes = types
        panel.allowsMultipleSelection = several != nil
        guard panel.runModal() == .OK, let url = panel.url else { return }
        if let several { several(panel.urls.map(\.path)) } else { take(url.path) }
    }

    private func paste() {
        let board = NSPasteboard.general
        if let url = (board.readObjects(forClasses: [NSURL.self], options: [.urlReadingFileURLsOnly: true]) as? [URL])?.first { return take(url.path) }
        guard let data = board.data(forType: .png) ?? board.data(forType: .tiff), let file = Self.keep(data, "png") else {
            return Service.shared.say("剪貼簿裡沒有圖片。")
        }
        take(file)
    }

    private func drop(_ providers: [NSItemProvider]) -> Bool {
        guard let provider = providers.first else { return false }
        if let several {
            Task { @MainActor in
                var files: [String] = []
                for provider in providers {
                    let path = await withCheckedContinuation { (done: CheckedContinuation<String?, Never>) in
                        _ = provider.loadObject(ofClass: URL.self) { url, _ in done.resume(returning: url?.path) }
                    }
                    if let path { files.append(path) }
                }
                if files.isEmpty { Service.shared.say("這個東西讀不出來，請先存成檔案再拖進來。") } else { several(files) }
            }
            return true
        }
        let take = { @MainActor @Sendable (file: String?) in
            if let file { self.take(file) } else { Service.shared.say("這個東西讀不出來，請先存成檔案再拖進來。") }
        }
        if provider.hasItemConformingToTypeIdentifier(UTType.fileURL.identifier) {
            _ = provider.loadObject(ofClass: URL.self) { url, _ in
                let path = url?.path
                Task { @MainActor in take(path) }
            }
            return true
        }
        // 沒有檔案的只收圖片和 PSD：文字沒有檔名，分不出是什麼
        guard let type = types.first(where: { $0 != .plainText && provider.hasItemConformingToTypeIdentifier($0.identifier) }) else { return false }
        provider.loadDataRepresentation(forTypeIdentifier: type.identifier) { data, _ in
            Task { @MainActor in take(data.flatMap { Self.keep($0, "png") }) }
        }
        return true
    }

    /// 沒有檔案的圖（從網頁拖、剪貼簿）先存起來；背景服務會再確認它是不是圖片。
    private static func keep(_ data: Data, _ kind: String) -> String? {
        let file = FileManager.default.temporaryDirectory.appendingPathComponent("picture-\(UUID().uuidString).\(kind)")
        return (try? data.write(to: file)) == nil ? nil : file.path
    }
}

/// 做完了、改了什麼。一直留著，按「知道了」才不見。
struct FinishedNote: View {
    let id: String
    let finished: ModelingState.Finished

    var body: some View {
        HStack(alignment: .top) {
            VStack(alignment: .leading, spacing: 4) {
                Label(finished.title, systemImage: "checkmark.circle.fill").foregroundStyle(.green)
                ForEach(finished.changes, id: \.self) { Text("• \($0)") }
                Text(Show.moment(finished.time)).font(.caption).foregroundStyle(Look.shared.theme.muted)
            }
            Spacer()
            Button("知道了") { Task { await Modeling.shared.act("/api/modeling/seen", ["id": id]) } }
        }
    }
}

/// 第二張圖。跟第一張一樣，只有眼睛和嘴巴閉著；做到哪一步、做好之後都能放。
struct SecondPicture: View {
    let id: String
    let second: ModelingState.Second

    var body: some View {
        LabeledContent("第二張：閉眼、閉嘴（建議有，可以不放）") { CopySecond(prompt: second.prompt) }
        if !second.note.isEmpty { Label(second.note, systemImage: "exclamationmark.triangle.fill").foregroundStyle(.orange) }
        if second.added { Label("第二張放好了", systemImage: "checkmark.circle.fill").foregroundStyle(.green) }
        PictureWell(title: second.added ? "要換的話，拖新的第二張進來" : "把第二張拖進來，不會用到切圖額度", types: [.image]) { file in
            Task { await Modeling.shared.act("/api/modeling/second", ["id": id, "picture": file]) }
        }
    }
}

private struct CopySecond: View {
    let prompt: String

    var body: some View {
        Button("複製第二張的提示詞") {
            NSPasteboard.general.clearContents()
            NSPasteboard.general.setString(prompt, forType: .string)
            Service.shared.say("已複製，貼到畫第一張的那個 ChatGPT 對話。")
        }
    }
}

private struct ProjectCard: View {
    let project: ModelingState.Project
    let page: String
    let remove: () -> Void
    @State private var modeling = Modeling.shared
    @State private var wish = ""
    /// 送出去了，畫面還沒更新。這時不能再按：會再切一次圖、再問一次 Claude。
    @State private var sending = false

    private static let stages = ["提示詞", "生圖", "切圖", "綁定", "完成"]

    var body: some View {
        Card {
            HStack(spacing: 14) {
                Portrait(path: project.picture, size: 60)
                VStack(alignment: .leading, spacing: 7) {
                    HStack {
                        Text(project.name.isEmpty ? "新角色" : project.name).font(.headline)
                        Spacer()
                        Button("刪除", action: remove).buttonStyle(.link).foregroundStyle(Look.shared.theme.muted)
                    }
                    HStack(spacing: 5) {
                        ForEach(Array(Self.stages.enumerated()), id: \.offset) { index, name in
                            if index > 0 { Rectangle().fill(index <= project.stage ? AnyShapeStyle(.tint) : AnyShapeStyle(.quaternary)).frame(height: 2) }
                            Text(name).font(.caption).fixedSize().fontWeight(index == project.stage ? .bold : .regular)
                                .foregroundStyle(index <= project.stage ? AnyShapeStyle(.tint) : AnyShapeStyle(.tertiary))
                        }
                    }
                }
            }
            if project.working { HStack { ProgressView().controlSize(.small); Text(project.message) } }
            switch project.step {
            case "ready": ready
            case "rejected": rejected
            case "waiting": waiting
            case "failed":
                Label(project.message, systemImage: "exclamationmark.triangle.fill").foregroundStyle(.orange)
                Button("再試一次") { act("retry") }.disabled(sending)
                redraw("或換一張圖，拖進來重做，會再用一次切圖額度")
            default: EmptyView()
            }
            if !["writing", "ready"].contains(project.step) {
                Divider()
                SecondPicture(id: project.id, second: project.second)
            }
            if let expires = project.expires {
                Text("一直沒動的話，\(Show.day(expires)) 會自動刪掉").font(.caption).foregroundStyle(Look.shared.theme.muted)
            }
        }
    }

    @ViewBuilder private var ready: some View {
        if !project.message.isEmpty { Text(project.message).font(.callout).foregroundStyle(Look.shared.theme.muted) }
        LabeledContent("第一步：到 ChatGPT 生圖") {
            Button("準備好圖和 DNA，打開 ChatGPT") { pack() }.buttonStyle(.main)
        }
        Text("提示詞會先複製好，參考圖和 DNA 會在 Finder 裡選好：一起拖進 ChatGPT，再按 ⌘V 貼上提示詞，送出。").font(.callout).foregroundStyle(Look.shared.theme.muted)
        DisclosureGroup(project.custom ? "看提示詞（Claude 依這張圖寫的）" : "看提示詞（固定的版本）") {
            Text(project.prompt).font(.callout).textSelection(.enabled).frame(maxWidth: .infinity, alignment: .leading)
            HStack {
                TextField("想改什麼，例如：不要披風、換成短髮", text: $wish).field()
                Button("請 Claude 重寫") { act("rewrite", ["wish": wish]) }.disabled(sending)
            }
        }
        LabeledContent("第二步：在同一個對話再要一張閉眼、閉嘴的") { CopySecond(prompt: project.second.prompt) }
        Text("第一張畫好之後，貼上這段提示詞再送出一次。有這一張，眨眼和閉嘴就是角色自己的樣子；沒有也能做，由程式推算。").font(.callout).foregroundStyle(Look.shared.theme.muted)
        redraw("第三步：先把第一張（睜眼、張嘴）拖回來，接著會出現放第二張的地方")
    }

    @ViewBuilder private var rejected: some View {
        VStack(alignment: .leading, spacing: 4) {
            Label(project.message, systemImage: "exclamationmark.triangle.fill").foregroundStyle(.orange)
            ForEach(project.problems, id: \.self) { Text("• \($0)") }
        }
        HStack {
            Button("複製修正指示") { copy(project.fix); Service.shared.say("修正指示已複製，貼給 ChatGPT 請它改。") }.buttonStyle(.main).disabled(project.fix.isEmpty)
            if project.insist { Button("還是用這張") { act("draw", ["anyway": true]) }.disabled(sending) }
        }
        redraw("把改好的圖拖進來")
    }

    @ViewBuilder private var waiting: some View {
        if project.recovered {
            Label("切圖額度已經恢復，可以切了", systemImage: "checkmark.circle.fill").foregroundStyle(.green)
            Button("開始切圖") { act("retry") }.buttonStyle(.main).disabled(sending)
        } else {
            Label(project.message + (project.retry_at.map { "，\(Show.moment($0)) 恢復" } ?? ""), systemImage: "clock.fill").foregroundStyle(.orange)
            Text("先停在這裡，不會自己切。恢復後這裡會變成「可以切了」，由你按開始。").font(.callout).foregroundStyle(Look.shared.theme.muted)
        }
        LabeledContent("也可以自己在網站上切，用的是同一份額度") { Button("打開切圖網站") { browse(page) } }
        PictureWell(title: "把下載的 PSD 拖進來", types: [UTType("com.adobe.photoshop-image") ?? .data]) { file in act("psd", ["picture": file]) }
        if !project.recovered { Button("現在再試一次") { act("retry") }.disabled(sending) }
    }

    private func redraw(_ title: String) -> some View {
        PictureWell(title: title, types: [.image]) { file in act("draw", ["picture": file]) }
    }

    private func act(_ action: String, _ more: [String: Any] = [:]) {
        sending = true
        Task {
            await modeling.act("/api/modeling/\(action)", more.merging(["id": project.id]) { _, new in new })
            sending = false
        }
    }

    private func pack() {
        struct Pack: Decodable { let prompt: String; let files: [String] }
        Task {
            do {
                let pack = try JSONDecoder().decode(Pack.self, from: await Service.shared.post("/api/modeling/pack", ["id": project.id]))
                copy(pack.prompt)
                // 等瀏覽器先出來，Finder 才會在上面，直接拖得到
                _ = try await NSWorkspace.shared.open(URL(string: "https://chatgpt.com/")!, configuration: NSWorkspace.OpenConfiguration())
                NSWorkspace.shared.activateFileViewerSelecting(pack.files.map { URL(fileURLWithPath: $0) })
            } catch { Service.shared.say(error.localizedDescription) }
        }
    }

    private func copy(_ text: String) {
        NSPasteboard.general.clearContents()
        NSPasteboard.general.setString(text, forType: .string)
    }
}

private struct InstallCard: View {
    let state: ModelingState

    var body: some View {
        Card {
            LabeledContent("要先安裝綁定工具 PSD2Live（79 MB，從 GitHub 下載）") {
                if state.installing { ProgressView().controlSize(.small) } else {
                    Button("安裝") { Task { await Modeling.shared.act("/api/modeling/install", [:]) } }.buttonStyle(.main)
                }
            }
            if !state.install_error.isEmpty { Text(state.install_error).foregroundStyle(.orange) }
        }
    }
}

private struct BackupCard: View {
    let backup: ModelingState.Backup

    var body: some View {
        Card("人物備份", note: "做好的角色（連同個性和配的聲音）、做到一半的角色、畫風 DNA 和助教阿蛇的設定，備份到你 GitHub 上單獨的私人 repo，跟程式分開。"
            + (Service.shared.on("global_backup") ? "設定每天中午也會自動備份。" : "設定要每天中午自動備份的話，到「總覽」打開「全域備份」。")) {
            if !backup.pending.isEmpty {
                Label("還沒備份：\(backup.pending.joined(separator: "、"))", systemImage: "exclamationmark.circle.fill").foregroundStyle(.orange)
            } else if let time = backup.time, backup.newer.isEmpty, backup.apart.isEmpty {
                Label("都備份好了，上次備份是\(Show.ago(time))", systemImage: "checkmark.circle.fill").foregroundStyle(.green)
            } else if backup.time == nil {
                Text("這台還沒有做好的角色。").foregroundStyle(Look.shared.theme.muted)
            }
            if !backup.newer.isEmpty {
                Label("備份裡比這台新：\(backup.newer.joined(separator: "、"))。按「從備份拿回來」換成新的，原本的會另外留一份。", systemImage: "arrow.down.circle.fill").foregroundStyle(.orange)
            }
            ForEach(backup.apart) { item in
                HStack {
                    Label("「\(item.name)」這台和另一台都改過，要用哪一個？", systemImage: "questionmark.circle.fill").foregroundStyle(.orange)
                    Spacer()
                    Button("用這台的") { choose(item, "here") }
                    Button("用備份的") { choose(item, "backup") }
                }
                .disabled(backup.running)
            }
            if !backup.missing.isEmpty { Text("備份裡有、這台沒有：\(backup.missing.joined(separator: "、"))") }
            HStack {
                Button("備份到 GitHub") { act("backup") }.buttonStyle(.main).disabled(backup.pending.isEmpty)
                Button("從備份拿回來") { act("restore") }
                if backup.running { ProgressView().controlSize(.small) }
                Text(backup.result).font(.callout).foregroundStyle(backup.ok ? AnyShapeStyle(Look.shared.theme.muted) : AnyShapeStyle(.orange))
            }
            .disabled(backup.running)
        }
    }

    private func act(_ action: String) { Task { await Modeling.shared.act("/api/modeling/\(action)", [:]) } }

    private func choose(_ item: ModelingState.Backup.Apart, _ use: String) {
        Task { await Modeling.shared.act("/api/modeling/choose", ["id": item.id, "use": use]) }
    }
}

private struct StyleCard: View {
    let style: ModelingState.Drawing
    @State private var modeling = Modeling.shared

    private static let kinds: [UTType] = [.image, .plainText] + [UTType(filenameExtension: "md")].compactMap { $0 }

    var body: some View {
        Card("畫風 DNA", note: "每個角色都照這份畫，原封不動附給 ChatGPT，Claude 不會改寫。它只管畫法，角色的長相看參考圖。") {
            if style.name.isEmpty {
                well("把你的 DNA 文件拖進來（.md 或 .txt）")
            } else {
                LabeledContent(style.title) { Text(style.name).foregroundStyle(Look.shared.theme.muted) }
                if !style.pictures.isEmpty {
                    HStack(spacing: 12) {
                        ForEach(style.pictures, id: \.self) { picture in
                            VStack(spacing: 4) {
                                Portrait(path: picture, size: 72)
                                Button("拿掉") { act("style/remove", ["name": (picture as NSString).lastPathComponent]) }.buttonStyle(.link).font(.caption)
                            }
                        }
                    }
                }
                well("要換新版就拖新的文件進來；拖圖片會加成畫風示範（\(style.pictures.count)／4），之後一起附給 ChatGPT")
            }
        }
    }

    private func well(_ title: String) -> some View {
        PictureWell(title: title, types: Self.kinds) { file in act("style", ["file": file]) }
    }

    private func act(_ action: String, _ body: [String: Any]) {
        Task { await modeling.act("/api/modeling/\(action)", body) }
    }
}

private struct KeyCard: View {
    let saved: Bool
    @State private var key = ""
    @State private var trying = false
    @State private var problem = ""

    var body: some View {
        Card("Claude 的 API key", note: "看參考圖寫提示詞、檢查生好的圖、照描述調個性時用，扣的是 Console 的 API 額度。沒設定也能建模，只是改用固定的提示詞、不檢查圖。key 只存在這台電腦。") {
            if saved {
                LabeledContent("已經設定，可以用") { Button("移除") { save("") } }
            } else {
                HStack {
                    SecureField("貼上 API key", text: $key).field().onSubmit { save(key) }
                    if trying { ProgressView().controlSize(.small) }
                    Button(trying ? "正在試" : "試用並儲存") { save(key) }.buttonStyle(.main).disabled(key.isEmpty || trying)
                }
                if !problem.isEmpty { Text(problem).foregroundStyle(.orange) }
                HStack(spacing: 16) {
                    Link("建立 API key", destination: URL(string: "https://platform.claude.com/keys/api-keys")!)
                    Link("確認每月附的額度領到哪個組織", destination: URL(string: "https://claude.ai/settings/billing")!)
                }
                .font(.callout)
            }
        }
    }

    private func save(_ value: String) {
        trying = true
        Task {
            do {
                try await Service.shared.post("/api/modeling/key", ["key": value])
                problem = ""
            } catch { problem = error.localizedDescription }
            key = ""
            trying = false
            await Modeling.shared.refresh()
        }
    }
}

private struct TokenCard: View {
    let saved: Bool
    @State private var token = ""

    var body: some View {
        Card("切圖的每日次數", note: "切圖用的是 Hugging Face 上免費的 See-through，圖會傳到那個網站處理。沒設定 token 大約切一次，設定免費帳號的 token 後大約兩次，從第一次切算起 24 小時恢復；自己在那個網站上切的也算在內。用完會先停著，恢復後由你按開始。token 只存在這台電腦。") {
            if saved {
                LabeledContent("已經設定 Hugging Face 的 token") { Button("移除") { save("") } }
            } else {
                HStack {
                    SecureField("Hugging Face token，hf_ 開頭", text: $token).field().onSubmit { save(token) }
                    Button("儲存") { save(token) }.buttonStyle(.main).disabled(token.isEmpty)
                }
                Link("到 Hugging Face 建立 token（權限選 Read）", destination: URL(string: "https://huggingface.co/settings/tokens/new?tokenType=read")!).font(.callout)
            }
        }
    }

    private func save(_ value: String) {
        token = ""
        Task { await Modeling.shared.act("/api/modeling/token", ["token": value]) }
    }
}

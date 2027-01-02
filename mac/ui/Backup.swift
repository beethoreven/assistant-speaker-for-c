// 備份放在哪個 GitHub，以及拿回來之前的清單。
import AppKit
import SwiftUI

/// 打開背景服務給的網址。只打開網頁：其他的交給系統，可能會變成打開程式。
@MainActor func browse(_ address: String) {
    if let page = URL(string: address), page.scheme == "https" { NSWorkspace.shared.open(page) } else { Service.shared.say("這個網址不對，沒有打開。") }
}

@MainActor @Observable final class BackupPlace {
    static let shared = BackupPlace()

    struct State: Decodable, Equatable {
        struct Job: Decodable, Equatable { let running: Bool; let code, error, page: String }
        struct Place: Decodable, Equatable { let owner, repo: String }
        let git: Bool
        /// repo 是放備份的那一個；create：還沒有，按下去會新建。
        let login, problem, repo: String
        let create: Bool
        var job: Job
        let place: Place?
    }

    private(set) var state: State?
    private(set) var problem = ""
    @ObservationIgnored private var latest = Latest()
    @ObservationIgnored private var watching = false

    func refresh() async {
        let mine = latest.ask()
        do {
            let now = try await Service.shared.get("/api/github", State.self)
            guard latest.take(mine) else { return }
            state = now
            problem = ""
            if now.job.running { Task { await watch() } } // 另外開，畫面關掉才不會跟著被取消
        } catch is CancellationError {
        } catch {
            guard latest.take(mine) else { return }
            problem = error.localizedDescription
        }
    }

    /// 開始登入，等使用者在瀏覽器輸入代碼。
    func logIn() async {
        do { try await Service.shared.post("/api/github/login", [:]) } catch {
            problem = error.localizedDescription
            return
        }
        await refresh()
        if let job = state?.job, !job.running, !job.error.isEmpty { problem = job.error } // 一開始就失敗了，輪不到 watch 說
    }

    /// 登入進行中就一直看到它做完。背景服務連續問不到就不等了。
    private func watch() async {
        guard !watching else { return }
        watching = true
        var failed = "", lost = 0
        while state?.job.running == true, lost < 30 {
            try? await Task.sleep(for: .seconds(1))
            do {
                let job = try await Service.shared.get("/api/github/job", State.Job.self)
                state?.job = job
                failed = job.error
                lost = 0
            } catch { lost += 1 }
        }
        watching = false
        if lost > 0 { state = nil } // 不知道做到哪裡了，代碼不能一直留在畫面上
        await refresh()
        if !failed.isEmpty { problem = failed }
    }

    func installGit() async {
        do { try await Service.shared.post("/api/github/git", [:]) } catch { problem = error.localizedDescription }
    }
}

/// 從備份拿回來時會多出、會改到的東西。
struct Restorable: Decodable, Equatable {
    struct Item: Decodable, Equatable, Identifiable {
        let key, name, group: String
        let newer: Bool
        let files: [String]
        /// 要放在哪裡。
        let place: String
        /// 放回來之後會自動執行、改變連線或放行權限，而這台原本沒有的。
        let runs: [String]
        /// 能決定之後執行什麼的那幾項，會改到哪幾行。
        let diff: [String]
        var id: String { key }
    }
    struct Computer: Decodable, Equatable, Identifiable {
        let key, name: String
        var id: String { key }
    }
    /// 備份裡沒有內容、這台還缺的。`how` 是怎麼重做。
    struct Redo: Decodable, Equatable, Identifiable {
        let title, how: String
        let items: [String]
        var id: String { title }
    }
    let new, changed: [Item]
    /// 背景服務是舊版就是 `nil`。
    let redo: [Redo]?
    /// 這台的 settings.json 改不了的原因；沒問題是空的。
    let settings_problem: String
    /// 同一種系統、備份過的每一台，和現在列的是哪一台。
    let computers: [Computer]
    let from: String
    /// 人物和語音助教的設定放在哪裡。
    let place: String
    let characters: [String]
    let settings, empty: Bool

    /// 清單上沒有任何會補上或換掉的。
    var same: Bool { new.isEmpty && changed.isEmpty && characters.isEmpty && !settings }
    var nothing: Bool { new.isEmpty && changed.isEmpty && characters.isEmpty && !settings && empty }
}

struct PlaceView: View {
    @State private var place = BackupPlace.shared
    @State private var look = Look.shared

    var body: some View {
        VStack(alignment: .leading, spacing: 14) {
            Text("備份要放在哪裡？").font(.headline)
            Text("人物、設定、自己寫的 skill 和 Claude 的記憶，會備份到你自己 GitHub 的私人 repo，換電腦時一次拿回來。你填的金鑰不會備份，換電腦要重新填；skill、記憶裡看起來有金鑰的檔案會跳過。")
                .foregroundStyle(look.theme.muted).fixedSize(horizontal: false, vertical: true)
            if let state = place.state { choices(state) } else if place.problem.isEmpty { ProgressView().controlSize(.small) } else {
                Button("再檢查一次") { Task { await place.refresh() } }.buttonStyle(Pill())
            }
            if !place.problem.isEmpty { Text(place.problem).foregroundStyle(.orange).fixedSize(horizontal: false, vertical: true) }
        }
        .task { await place.refresh() }
    }

    @ViewBuilder private func choices(_ state: BackupPlace.State) -> some View {
        if state.job.running {
            if state.job.code.isEmpty {
                HStack(spacing: 10) { ProgressView().controlSize(.small); Text("正在跟 GitHub 要代碼…") }
            } else {
                Text("到瀏覽器打開 GitHub，輸入這組代碼：")
                HStack(spacing: 14) {
                    Text(state.job.code).font(.system(size: 26, weight: .bold, design: .monospaced)).textSelection(.enabled)
                    Button("複製代碼並打開 GitHub") {
                        NSPasteboard.general.clearContents()
                        NSPasteboard.general.setString(state.job.code, forType: .string)
                        browse(state.job.page)
                    }
                    .buttonStyle(.main)
                }
                HStack(spacing: 10) { ProgressView().controlSize(.small); Text("在瀏覽器按完同意，這裡會自己接著做。").font(.callout).foregroundStyle(look.theme.muted) }
            }
        } else if !state.git {
            Text("備份要用到 Apple 的 Command Line Tools，這台還沒有裝。").fixedSize(horizontal: false, vertical: true)
            HStack {
                Button("安裝…") { Task { await place.installGit() } }.buttonStyle(.main)
                Button("裝好了，再檢查一次") { Task { await place.refresh() } }.buttonStyle(Pill())
            }
        } else if !state.problem.isEmpty {
            Text(state.problem).foregroundStyle(.orange).fixedSize(horizontal: false, vertical: true)
            HStack {
                Button("再檢查一次") { Task { await place.refresh() } }.buttonStyle(Pill())
                Button("換一個帳號") { Task { await place.logIn() } }.buttonStyle(Pill())
            }
        } else if state.login.isEmpty {
            Button("用 GitHub 登入") { Task { await place.logIn() } }.buttonStyle(.main)
            Text("這個登入可以讀寫你帳號裡所有的 repo，語音助教只用來放備份。").font(.callout).foregroundStyle(look.theme.muted).fixedSize(horizontal: false, vertical: true)
            Link("還沒有帳號的話，先免費註冊一個", destination: URL(string: "https://github.com/signup")!).font(.callout)
        } else {
            let name = "\(state.login)/\(state.repo)"
            Label(state.create ? "會建立私人的 \(name)" : "找到你原本的備份：\(name)", systemImage: state.create ? "plus.circle.fill" : "checkmark.circle.fill")
                .fixedSize(horizontal: false, vertical: true)
            Button("換一個帳號") { Task { await place.logIn() } }.buttonStyle(Pill())
        }
    }
}

struct RestoreList: View {
    let found: Restorable
    @Binding var settings: Bool
    @Binding var replace: Set<String>
    /// 換成看另一台的備份。
    let pick: (String) -> Void
    @State private var look = Look.shared

    var body: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: 12) {
                if found.computers.count > 1 {
                    Picker("用哪一台的備份", selection: Binding(get: { found.from }, set: { pick($0) })) {
                        ForEach(found.computers) { Text(verbatim: $0.name).tag($0.key) }
                    }
                } else if let only = found.computers.first {
                    Text(verbatim: "用的是\(only.name)").font(.callout).foregroundStyle(look.theme.muted)
                }
                if !found.settings_problem.isEmpty {
                    Label { Text(verbatim: found.settings_problem) } icon: { Image(systemName: "exclamationmark.triangle.fill") }
                        .font(.callout).foregroundStyle(.orange).fixedSize(horizontal: false, vertical: true)
                }
                if found.nothing { Text("備份裡沒有這種電腦可以拿回來的東西。") } else if found.same { Text("這份備份跟這台一樣，沒有要換掉或補上的。") }
                // 要使用者決定的放最上面，不用捲動就看得到
                if found.settings || !found.changed.isEmpty {
                    Text("這台已經有、跟備份不一樣的").font(.headline)
                    Text("勾起來的會換成備份的，原本的另外留一份。沒勾的不動。").font(.callout).foregroundStyle(look.theme.muted)
                    if found.settings {
                        VStack(alignment: .leading, spacing: 4) {
                            Toggle("語音助教的開關、聲音、外觀", isOn: $settings)
                            small(found.place)
                        }
                    }
                    ForEach(found.changed) { item in
                        VStack(alignment: .leading, spacing: 4) {
                            Toggle(isOn: Binding(get: { replace.contains(item.key) }, set: { if $0 { replace.insert(item.key) } else { replace.remove(item.key) } })) {
                                Text(item.group == "設定" ? item.name : "\(item.group)：\(item.name)") + Text(item.newer ? "（這台的比較新）" : "").foregroundStyle(.orange)
                            }
                            small(item.place)
                            details(item)
                        }
                    }
                }
                if !found.characters.isEmpty || !found.new.isEmpty {
                    Text("會補上這台沒有的").font(.headline).padding(.top, 4)
                    if !found.characters.isEmpty {
                        VStack(alignment: .leading, spacing: 4) {
                            Text("人物（\(found.characters.count)）：\(found.characters.joined(separator: "、"))").font(.callout).fixedSize(horizontal: false, vertical: true)
                            small(found.place)
                        }
                    }
                    ForEach(groups, id: \.self) { group in list(group, found.new.filter { $0.group == group }) }
                }
                if let redo = found.redo, !redo.isEmpty {
                    Text("備份裡沒有、要自己重做的").font(.headline).padding(.top, 4)
                    ForEach(redo) { group in
                        DisclosureGroup("\(group.title)（\(group.items.count)）") {
                            VStack(alignment: .leading, spacing: 4) {
                                Text(verbatim: group.how).font(.caption).fixedSize(horizontal: false, vertical: true)
                                ForEach(group.items, id: \.self) { item in small(item).textSelection(.enabled) }
                            }
                            .frame(maxWidth: .infinity, alignment: .leading)
                        }
                        .font(.callout)
                    }
                }
                if !found.nothing {
                    Text("做到一半的角色、交接和用量紀錄，備份裡有的也會補上，放在 \(found.place)。").font(.callout).foregroundStyle(look.theme.muted).fixedSize(horizontal: false, vertical: true)
                }
            }
            .toggleStyle(.checkbox)
            .frame(maxWidth: .infinity, alignment: .leading)
        }
    }

    private var groups: [String] { ["設定", "skill", "記憶", "專案", "專案檔案"].filter { group in found.new.contains { $0.group == group } } }

    private func list(_ group: String, _ items: [Restorable.Item]) -> some View {
        VStack(alignment: .leading, spacing: 4) {
            Text("\(group)（\(items.count)）").font(.callout)
            ForEach(items) { item in
                small("\(item.name)：\(item.place)")
                details(item)
            }
        }
    }

    private func small(_ text: String) -> some View {
        Text(verbatim: text).font(.caption).foregroundStyle(look.theme.muted).fixedSize(horizontal: false, vertical: true)
    }

    @ViewBuilder private func details(_ item: Restorable.Item) -> some View {
        if !item.diff.isEmpty {
            DisclosureGroup("看會改到哪幾行") {
                Text(item.diff.map(coloured).reduce(AttributedString()) { $0 + $1 }).font(.system(.caption, design: .monospaced))
                    .textSelection(.enabled).fixedSize(horizontal: false, vertical: true).frame(maxWidth: .infinity, alignment: .leading)
            }
            .font(.caption)
        }
        if !item.runs.isEmpty {
            VStack(alignment: .leading, spacing: 4) {
                Text("還原後會自動執行、改變連線或放行權限的：").font(.caption).foregroundStyle(.orange)
                ForEach(item.runs, id: \.self) { line in
                    Text(verbatim: line).font(.system(.caption, design: .monospaced)).textSelection(.enabled).fixedSize(horizontal: false, vertical: true)
                }
            }
        }
    }

    /// 多的是綠色，少的是紅色。
    private func coloured(_ line: String) -> AttributedString {
        var text = AttributedString(line + "\n")
        if line.hasPrefix("+") { text.foregroundColor = .green } else if line.hasPrefix("-") { text.foregroundColor = .red }
        return text
    }
}

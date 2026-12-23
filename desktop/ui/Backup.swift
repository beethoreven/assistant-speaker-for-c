// 備份放在哪個 GitHub，以及拿回來之前的清單。
import AppKit
import SwiftUI

@MainActor @Observable final class BackupPlace {
    static let shared = BackupPlace()

    struct State: Decodable, Equatable {
        struct Job: Decodable, Equatable { let running: Bool; let code, error, page: String }
        struct Place: Decodable, Equatable { let owner: String; let repos: [String] }
        let git: Bool
        let login, problem: String
        let found: [String]
        /// 還沒有備份用的 repo，按下去會新建一個。
        let create: Bool
        var job: Job
        let place: Place?
    }

    private(set) var state: State?
    private(set) var problem = ""

    func refresh() async {
        do {
            state = try await Service.shared.get("/api/github", State.self)
            problem = ""
        } catch is CancellationError {
        } catch { problem = error.localizedDescription }
    }

    /// 開始登入，等使用者在瀏覽器輸入代碼。
    func logIn() async {
        do { try await Service.shared.post("/api/github/login", [:]) } catch {
            problem = error.localizedDescription
            return
        }
        await refresh()
        while state?.job.running == true {
            try? await Task.sleep(for: .seconds(1))
            guard let job = try? await Service.shared.get("/api/github/job", State.Job.self) else { continue }
            state?.job = job
        }
        let error = state?.job.error ?? ""
        await refresh()
        problem = error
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
        var id: String { key }
    }
    let new, changed: [Item]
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
            Text("人物、設定、自己寫的 skill 和 Claude 的記憶，會備份到你自己 GitHub 的私人 repo，換電腦時一次拿回來。金鑰不會備份。")
                .foregroundStyle(look.theme.muted).fixedSize(horizontal: false, vertical: true)
            if let state = place.state { choices(state) } else if place.problem.isEmpty { ProgressView().controlSize(.small) }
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
                        if let page = URL(string: state.job.page) { NSWorkspace.shared.open(page) }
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
            Link("還沒有帳號的話，先免費註冊一個", destination: URL(string: "https://github.com/signup")!).font(.callout)
        } else {
            let names = state.found.map { "\(state.login)/\($0)" }.joined(separator: "、")
            Label(state.create ? "會建立私人的 \(names)" : "找到你原本的備份：\(names)", systemImage: state.create ? "plus.circle.fill" : "checkmark.circle.fill")
                .fixedSize(horizontal: false, vertical: true)
            Button("換一個帳號") { Task { await place.logIn() } }.buttonStyle(Pill())
        }
    }
}

struct RestoreList: View {
    let found: Restorable
    @Binding var settings: Bool
    @Binding var replace: Set<String>
    @State private var look = Look.shared

    var body: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: 12) {
                if found.nothing { Text("備份裡沒有這種電腦可以拿回來的東西。") } else if found.same { Text("這台跟備份一樣，沒有要換掉或補上的。") }
                // 要使用者決定的放最上面，不用捲動就看得到
                if found.settings || !found.changed.isEmpty {
                    Text("這台已經有、跟備份不一樣的").font(.headline)
                    Text("勾起來的會換成備份的，原本的另外留一份。沒勾的不動。").font(.callout).foregroundStyle(look.theme.muted)
                    if found.settings { Toggle("助教阿蛇的開關、聲音、外觀", isOn: $settings) }
                    ForEach(found.changed) { item in
                        Toggle(isOn: Binding(get: { replace.contains(item.key) }, set: { if $0 { replace.insert(item.key) } else { replace.remove(item.key) } })) {
                            Text(item.group == "設定" ? item.name : "\(item.group)：\(item.name)") + Text(item.newer ? "（這台的比較新）" : "").foregroundStyle(.orange)
                        }
                    }
                }
                if !found.characters.isEmpty || !found.new.isEmpty {
                    Text("會補上這台沒有的").font(.headline).padding(.top, 4)
                    if !found.characters.isEmpty { line("人物", found.characters) }
                    ForEach(groups, id: \.self) { group in line(group, found.new.filter { $0.group == group }.map(\.name)) }
                }
                if !found.nothing { Text("做到一半的角色、交接和用量紀錄，備份裡有的也會補上。").font(.callout).foregroundStyle(look.theme.muted) }
            }
            .toggleStyle(.checkbox)
            .frame(maxWidth: .infinity, alignment: .leading)
        }
    }

    private var groups: [String] { ["設定", "skill", "記憶"].filter { group in found.new.contains { $0.group == group } } }

    private func line(_ title: String, _ names: [String]) -> some View {
        Text("\(title)（\(names.count)）：\(names.joined(separator: "、"))").font(.callout).fixedSize(horizontal: false, vertical: true)
    }
}

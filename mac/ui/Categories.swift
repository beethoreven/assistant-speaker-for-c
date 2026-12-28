// 整理 skill 的分類：兩層，由使用者自己決定。改的只是分類，skill 本身不動。
import SwiftUI

/// 把一個 skill 放進還不存在的分類。
struct NewCategory: View {
    let skill: Skill
    let groups: [String]
    let done: (String, String) -> Void
    @Environment(\.dismiss) private var dismiss
    @State private var group = ""
    @State private var sub = ""

    var body: some View {
        VStack(alignment: .leading, spacing: 14) {
            Text("把「\(skill.name)」放進新的分類").font(.headline)
            HStack {
                TextField("大分類", text: $group).field()
                Menu("現有的") { ForEach(groups, id: \.self) { name in Button(name) { group = name } } }.fixedSize().disabled(groups.isEmpty)
            }
            TextField("細分", text: $sub).field()
            HStack {
                Spacer()
                Button("取消") { dismiss() }.keyboardShortcut(.cancelAction)
                Button("放進去") { done(group, sub); dismiss() }.buttonStyle(.main).keyboardShortcut(.defaultAction)
                    .disabled([group, sub].contains { $0.trimmingCharacters(in: .whitespaces).isEmpty })
            }
        }
        .padding(20).frame(width: 380)
        .themed()
    }
}

/// 改名、刪除、換順序。按「儲存」才算數。
struct CategoryEditor: View {
    private struct Sub: Identifiable { let id = UUID(); var name: String; var skills: [String] }
    private struct Group: Identifiable { let id = UUID(); var name: String; var subs: [Sub] }

    let saved: () -> Void
    @Environment(\.dismiss) private var dismiss
    @State private var groups: [Group]
    @State private var problem = ""
    @State private var working = false
    /// 打開時的樣子。整理到一半，另一台的修改剛好進來的話，背景服務靠它把兩邊合在一起。
    @State private var before: [SkillGroup]

    init(groups: [SkillGroup], saved: @escaping () -> Void) {
        self.saved = saved
        _before = State(initialValue: groups) // 後面的資料換了，畫面會重建這個面板，一般的常數會跟著變
        _groups = State(initialValue: groups.map { group in Group(name: group.name, subs: group.subs.map { Sub(name: $0.name, skills: $0.skills) }) })
    }

    var body: some View {
        let muted = Look.shared.theme.muted
        VStack(spacing: 0) {
            HStack {
                Text("整理分類").font(.headline)
                Spacer()
                Button("加一個大分類") { groups.append(Group(name: "", subs: [Sub(name: "", skills: [])])) }
            }
            .padding(14)
            Divider()
            ScrollView {
                VStack(alignment: .leading, spacing: 14) {
                    if groups.isEmpty { Text("還沒有分類。").foregroundStyle(muted) }
                    ForEach($groups) { $group in
                        Card {
                            HStack {
                                TextField("大分類的名稱", text: $group.name).field().fontWeight(.semibold)
                                buttons(position: groups.firstIndex { $0.id == group.id } ?? 0, count: groups.count, name: group.name,
                                        move: { groups.swapAt($0, $1) }, remove: { groups.removeAll { $0.id == group.id } })
                            }
                            ForEach($group.subs) { $sub in
                                HStack {
                                    TextField("細分的名稱", text: $sub.name).field()
                                    Text("\(sub.skills.count) 個").font(.caption).foregroundStyle(muted).frame(width: 40, alignment: .trailing)
                                    buttons(position: group.subs.firstIndex { $0.id == sub.id } ?? 0, count: group.subs.count, name: sub.name,
                                            move: { group.subs.swapAt($0, $1) }, remove: { group.subs.removeAll { $0.id == sub.id } })
                                }
                                .padding(.leading, 18)
                            }
                            Button("加一個細分") { group.subs.append(Sub(name: "", skills: [])) }.buttonStyle(.link).padding(.leading, 18)
                        }
                    }
                }
                .padding(14)
            }
            Divider()
            HStack(alignment: .firstTextBaseline) {
                Text(problem.isEmpty ? "刪掉分類，裡面的 skill 會變成未分類，不會被刪除。" : problem).font(.callout)
                    .foregroundStyle(problem.isEmpty ? AnyShapeStyle(muted) : AnyShapeStyle(.orange)).fixedSize(horizontal: false, vertical: true)
                Spacer()
                Button("取消") { dismiss() }.keyboardShortcut(.cancelAction)
                Button("儲存") { save() }.buttonStyle(.main).keyboardShortcut(.defaultAction).disabled(working)
            }
            .padding(14)
        }
        .frame(width: 560, height: 560)
        .themed()
    }

    private func buttons(position: Int, count: Int, name: String, move: @escaping (Int, Int) -> Void, remove: @escaping () -> Void) -> some View {
        HStack(spacing: 4) {
            Button { move(position, position - 1) } label: { Image(systemName: "chevron.up") }.disabled(position == 0).accessibilityLabel("\(name) 往上移")
            Button { move(position, position + 1) } label: { Image(systemName: "chevron.down") }.disabled(position >= count - 1).accessibilityLabel("\(name) 往下移")
            Button(role: .destructive) { remove() } label: { Image(systemName: "trash") }.accessibilityLabel("刪除 \(name)")
        }
        .buttonStyle(.borderless)
    }

    private func save() {
        problem = ""
        working = true
        let tree = groups.map { group in ["name": group.name, "subs": group.subs.map { ["name": $0.name, "skills": $0.skills] as [String: Any] }] as [String: Any] }
        let opened = before.map { group in ["name": group.name, "subs": group.subs.map { ["name": $0.name, "skills": $0.skills] as [String: Any] }] as [String: Any] }
        Task {
            do {
                try await Service.shared.post("/api/skills/categories", ["categories": tree, "before": opened])
                saved()
                dismiss()
            } catch { problem = error.localizedDescription }
            working = false
        }
    }
}

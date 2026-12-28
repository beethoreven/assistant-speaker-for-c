// 人物旁邊的對話框：輸入要對 Claude 說的話，或回答 Claude 的問題。
// Claude 說的話不放在這裡，走字幕和聲音。
import SwiftUI

struct Bubble: View {
    let talk: Talk

    var body: some View {
        VStack(alignment: .leading, spacing: 12) {
            if let ask = talk.ask {
                AskView(ask: ask).id(ask.id)
            }
            if talk.open {
                if talk.ask != nil { Divider() }
                ChatView(talk: talk)
            }
        }
        .padding(14)
        .frame(width: 330)
        .background(.regularMaterial, in: RoundedRectangle(cornerRadius: 18, style: .continuous))
        .overlay(RoundedRectangle(cornerRadius: 18, style: .continuous).strokeBorder(.primary.opacity(0.12)))
        .fixedSize(horizontal: false, vertical: true)
    }
}

struct Header: View {
    let icon: String
    let title: String
    let detail: String
    let close: () -> Void

    var body: some View {
        HStack(alignment: .firstTextBaseline, spacing: 8) {
            Image(systemName: icon).foregroundStyle(.tint)
            VStack(alignment: .leading, spacing: 1) {
                Text(title).font(.headline)
                if !detail.isEmpty { Text(detail).font(.caption).foregroundStyle(.secondary).lineLimit(1) }
            }
            Spacer(minLength: 4)
            Button(action: close) { Image(systemName: "xmark").font(.caption.bold()).frame(width: 20, height: 20).contentShape(Rectangle()) }
                .buttonStyle(.plain).foregroundStyle(.secondary).help("收起來").accessibilityLabel("收起來")
        }
    }
}

struct StatusDot: View {
    let status: String

    var body: some View {
        let (color, text) = Self.look(status)
        Circle().fill(color).frame(width: 8, height: 8).help(text).accessibilityLabel(text)
    }

    static func look(_ status: String) -> (Color, String) {
        switch status {
        case "busy": (.orange, "正在忙")
        case "waiting": (.red, "在等你")
        case "asleep": (Color.secondary.opacity(0.45), "休息中")
        case "elsewhere": (.yellow, "在 Claude 裡開著，還沒接上")
        case "gone": (Color.secondary.opacity(0.45), "已經不在清單上")
        default: (.green, "已接上")
        }
    }
}

// MARK: - 回答 Claude

private struct AskView: View {
    let ask: AskItem
    @State private var picked: [Int: Set<String>] = [:]
    @State private var typed: [Int: String] = [:]
    @State private var message = ""
    /// 剛跳出來的瞬間不能按：免得使用者正要點別的地方，剛好按到「允許」。
    @State private var ready = false
    /// 內容看到最底了。沒看完就不能允許：還沒看到的也會一起執行。
    @State private var seen = false

    var body: some View {
        VStack(alignment: .leading, spacing: 10) {
            Header(icon: icon, title: title, detail: [ask.title, ask.folder].filter { !$0.isEmpty }.joined(separator: "　")) {
                App.shared.send("dismiss", ["ask": ask.id])
            }
            if ask.kind == "question" {
                ScrollView {
                    VStack(alignment: .leading, spacing: 14) {
                        ForEach(Array((ask.questions ?? []).enumerated()), id: \.offset) { index, question in
                            QuestionView(question: question,
                                         picked: Binding(get: { picked[index] ?? [] }, set: { picked[index] = $0 }),
                                         typed: Binding(get: { typed[index] ?? "" }, set: { typed[index] = $0 }))
                        }
                    }
                    .frame(maxWidth: .infinity, alignment: .leading)
                }
                .scrollBounceBehavior(.basedOnSize)
                .frame(maxHeight: 420)
                HStack {
                    Spacer()
                    Button("送出") { answer(true) }.buttonStyle(.borderedProminent).disabled(!ready || !complete)
                }
            } else {
                Whole(seen: $seen) {
                    Text(ask.detail).font(ask.kind == "plan" ? .callout : .system(.caption, design: .monospaced)).textSelection(.enabled)
                }
                if !ask.note.isEmpty { // 說明不會執行，跟指令分開放。寫得再長也不能把指令擠到看不見的地方
                    Text(verbatim: "說明：\(ask.note)").font(.caption).foregroundStyle(.secondary).lineLimit(3).help(ask.note)
                }
                TextField("拒絕時想告訴 Claude 的話（可以不填）", text: $message).textFieldStyle(.roundedBorder).font(.callout)
                HStack {
                    Button("拒絕") { answer(false) }.disabled(!ready)
                    Spacer()
                    Button(ask.kind == "plan" ? "同意這個計畫" : "允許這一次") { answer(true) }.buttonStyle(.borderedProminent).disabled(!ready || !seen)
                }
            }
        }
        .task {
            try? await Task.sleep(for: .milliseconds(700))
            ready = true
        }
    }

    private var icon: String {
        switch ask.kind {
        case "question": "questionmark.bubble.fill"
        case "plan": "list.clipboard.fill"
        default: "lock.fill"
        }
    }

    private var title: String {
        switch ask.kind {
        case "question": "Claude 想問你"
        case "plan": "Claude 的計畫"
        default: "Claude 想用 \(ask.tool)"
        }
    }

    private func reply(_ index: Int) -> String {
        let own = (typed[index] ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
        let options = ask.questions?[index].options?.map(\.label) ?? []
        return (options.filter { picked[index]?.contains($0) == true } + (own.isEmpty ? [] : [own])).joined(separator: ", ")
    }

    private var complete: Bool { (ask.questions ?? []).indices.allSatisfy { !reply($0).isEmpty } }

    private func answer(_ allow: Bool) {
        var answers: [String: String] = [:]
        for (index, question) in (ask.questions ?? []).enumerated() { answers[question.question] = reply(index) }
        App.shared.send("answer", ["ask": ask.id, "answer": ["allow": allow, "answers": answers, "message": message] as [String: Any]])
    }
}

/// 要使用者允許的內容。放不下的要捲到最底才算看過（`seen`），在那之前下緣一直寫著還有多少：
/// 用觸控板的時候平常沒有捲軸，看起來會像已經是全部。
private struct Whole<Content: View>: View {
    @Binding var seen: Bool
    @ViewBuilder let content: Content
    /// 看得到的高度，和內容的最底離上緣多遠。
    @State private var room: CGFloat = 0
    @State private var bottom: CGFloat = 0

    private static var line: CGFloat { 14 }

    var body: some View {
        ScrollView {
            content.frame(maxWidth: .infinity, alignment: .leading).padding(9)
                .onGeometryChange(for: CGFloat.self) { $0.frame(in: .named("whole")).maxY } action: { bottom = $0; look() }
        }
        .coordinateSpace(.named("whole"))
        .scrollBounceBehavior(.basedOnSize)
        .frame(maxHeight: 260)
        .onGeometryChange(for: CGFloat.self) { $0.size.height } action: { room = $0; look() }
        .background(.background.opacity(0.7), in: RoundedRectangle(cornerRadius: 10, style: .continuous))
        .overlay(alignment: .bottom) {
            if !seen, bottom > room {
                Label("下面大約還有 \(Int(((bottom - room) / Self.line).rounded(.up))) 行，捲到最底才能允許", systemImage: "arrow.down")
                    .font(.caption.weight(.medium)).foregroundStyle(.white).padding(.vertical, 5).frame(maxWidth: .infinity)
                    .background(Color(red: 0.66, green: 0.33, blue: 0), in: UnevenRoundedRectangle(bottomLeadingRadius: 10, bottomTrailingRadius: 10, style: .continuous))
                    .allowsHitTesting(false)
            }
        }
    }

    private func look() {
        if room > 0, bottom > 0, bottom - room < 4 { seen = true }
    }
}

private struct QuestionView: View {
    let question: AskItem.Question
    @Binding var picked: Set<String>
    @Binding var typed: String

    private var several: Bool { question.multiSelect == true }

    var body: some View {
        VStack(alignment: .leading, spacing: 7) {
            Text(question.question).font(.callout.weight(.semibold)).fixedSize(horizontal: false, vertical: true)
            ForEach(question.options ?? [], id: \.self) { option in
                let on = picked.contains(option.label)
                Button {
                    if several { picked.formSymmetricDifference([option.label]) } else { picked = [option.label]; typed = "" }
                } label: {
                    HStack(alignment: .firstTextBaseline, spacing: 8) {
                        Image(systemName: several ? (on ? "checkmark.square.fill" : "square") : (on ? "largecircle.fill.circle" : "circle"))
                            .foregroundStyle(on ? AnyShapeStyle(.tint) : AnyShapeStyle(.secondary))
                        VStack(alignment: .leading, spacing: 2) {
                            Text(option.label).font(.callout)
                            if let detail = option.description, !detail.isEmpty { Text(detail).font(.caption).foregroundStyle(.secondary) }
                        }
                        Spacer(minLength: 0)
                    }
                    .padding(8)
                    .background(on ? AnyShapeStyle(.tint.opacity(0.13)) : AnyShapeStyle(.background.opacity(0.6)), in: RoundedRectangle(cornerRadius: 9, style: .continuous))
                    .contentShape(Rectangle())
                }
                .buttonStyle(.plain)
                .accessibilityAddTraits(on ? .isSelected : [])
            }
            TextField("或自己打", text: $typed).textFieldStyle(.roundedBorder).font(.callout)
                .onChange(of: typed) { if !typed.isEmpty, !several { picked = [] } }
        }
    }
}

// 控制台的「設定」頁。第一項是風格：四個範本，再加上五個可以自己調的顏色。
import AppKit
import SwiftUI

struct SettingsPage: View {
    @State private var app = App.shared
    @State private var service = Service.shared
    @State private var look = Look.shared
    @State private var working = false

    var body: some View {
        Board(title: "設定", subtitle: "外觀與 App 本身的選項") {
            Card("風格", note: "挑一個範本，或直接改下面的顏色。改過的會存成「自訂」，範本不會被蓋掉。") {
                LazyVGrid(columns: [GridItem(.adaptive(minimum: 118), spacing: 14)], spacing: 14) {
                    ForEach(Theme.all + (look.own.map { [$0] } ?? [])) { ThemeCard(theme: $0) }
                }
                Rectangle().fill(look.theme.track).frame(height: 1)
                LazyVGrid(columns: [GridItem(.adaptive(minimum: 104), spacing: 12)], spacing: 12) {
                    ForEach(Palette.parts, id: \.name) { part in
                        ColorChoice(name: part.name, use: part.use, path: part.path)
                    }
                }
                HStack {
                    if !look.theme.palette.readable {
                        Label("文字和卡片或背景的顏色太接近，會看不清楚", systemImage: "exclamationmark.triangle.fill").font(.callout).foregroundStyle(.orange)
                    }
                    Spacer()
                    if look.theme.id == Theme.custom { Button("回到範本的顏色") { withAnimation(.smooth(duration: 0.3)) { look.reset() } } }
                }
            }
            Card("App") {
                Toggle("登入時自動打開", isOn: Binding(get: { app.state.login }, set: { app.send("login", ["on": $0]) }))
                LabeledContent("版本") { Text(app.state.version).foregroundStyle(look.theme.muted) }
                if let newer = service.state?.update, let page = URL(string: newer.url) {
                    LabeledContent("有新版 \(newer.version)") { Link("到下載頁", destination: page) }
                }
                if let licenses = Bundle.main.url(forResource: "licenses", withExtension: "txt") {
                    LabeledContent("授權聲明") { Button("打開") { NSWorkspace.shared.open(licenses) } }
                }
            }
            Card("專案資料夾", note: "你的專案都放在哪裡。備份專案、把記憶放回對的專案時會用到。") { CodebasePicker() }
            Card("背景服務", note: "控制台的資料和朗讀都靠它。更新過程式，或畫面讀不到資料時，重新啟動一次就好。") {
                LabeledContent(service.offline ?? "正常執行中") {
                    if working { ProgressView().controlSize(.small) }
                    Button("重新啟動") {
                        working = true
                        Task { await service.restart(); working = false }
                    }
                    .disabled(working)
                }
            }
            RestoreCard()
            if Setup.shared.canRemove { RemoveCard() }
        }
    }
}

/// 範本的縮小圖，直接用那個風格的顏色畫。
private struct ThemeCard: View {
    let theme: Theme
    @State private var look = Look.shared

    var body: some View {
        let on = look.theme.id == theme.id
        Button { withAnimation(.smooth(duration: 0.3)) { look.choose(theme) } } label: {
            VStack(spacing: 8) {
                HStack(spacing: 0) {
                    VStack(alignment: .leading, spacing: 4) {
                        Capsule().fill(theme.gradient).frame(width: 22, height: 6)
                        Capsule().fill(theme.track).frame(width: 18, height: 4)
                        Capsule().fill(theme.track).frame(width: 20, height: 4)
                        Spacer()
                    }
                    .padding(7).frame(width: 36).frame(maxHeight: .infinity).background(theme.sidebar)
                    VStack(alignment: .leading, spacing: 5) {
                        Capsule().fill(theme.text).frame(width: 26, height: 5)
                        ForEach(0..<2, id: \.self) { row in
                            HStack(spacing: 5) {
                                RoundedRectangle(cornerRadius: 3).fill(theme.gradient).frame(width: 11, height: 11)
                                VStack(alignment: .leading, spacing: 3) {
                                    Capsule().fill(theme.text.opacity(0.85)).frame(width: 22, height: 3)
                                    Capsule().fill(theme.muted).frame(width: row == 0 ? 30 : 26, height: 3)
                                }
                                Spacer(minLength: 0)
                            }
                            .padding(5).background(theme.card, in: RoundedRectangle(cornerRadius: theme.radius * 0.3, style: .continuous))
                            .overlay(RoundedRectangle(cornerRadius: theme.radius * 0.3, style: .continuous).strokeBorder(theme.border))
                        }
                    }
                    .padding(7)
                }
                .frame(height: 82)
                .background(theme.background[0])
                .clipShape(RoundedRectangle(cornerRadius: 11, style: .continuous))
                .overlay(RoundedRectangle(cornerRadius: 11, style: .continuous).strokeBorder(on ? AnyShapeStyle(look.theme.gradient) : AnyShapeStyle(look.theme.track), lineWidth: on ? 3 : 1))
                Text(theme.name).font(.callout.weight(on ? .semibold : .regular)).foregroundStyle(on ? look.theme.text : look.theme.muted)
            }
            .contentShape(Rectangle())
        }
        .buttonStyle(.plain).accessibilityLabel("風格：\(theme.name)").accessibilityAddTraits(on ? .isSelected : [])
    }
}

private struct ColorChoice: View {
    let name, use: String
    let path: WritableKeyPath<Palette, UInt32>
    @State private var look = Look.shared

    var body: some View {
        HStack(spacing: 9) {
            ColorPicker(name, selection: Binding(get: { Tone.color(look.theme.palette[keyPath: path]) }, set: { look.change(path, to: $0) }), supportsOpacity: false).labelsHidden()
            VStack(alignment: .leading, spacing: 0) {
                Text(name).font(.callout.weight(.medium))
                Text(use).font(.caption2).foregroundStyle(look.theme.muted)
            }
            Spacer(minLength: 0)
        }
    }
}

/// 選專案放在哪個資料夾；設定頁和第一次設定共用。
struct CodebasePicker: View {
    @State private var service = Service.shared

    var body: some View {
        if let folder = service.state?.codebase {
            LabeledContent {
                Button("選擇…") { choose(from: folder.path) }
            } label: {
                Text((folder.path as NSString).abbreviatingWithTildeInPath).textSelection(.enabled)
                if !folder.exists { Text("這個資料夾還不存在，請選一個。").font(.callout).foregroundStyle(.orange) }
            }
        }
    }

    private func choose(from path: String) {
        let panel = NSOpenPanel()
        panel.canChooseDirectories = true
        panel.canChooseFiles = false
        panel.canCreateDirectories = true
        panel.directoryURL = URL(fileURLWithPath: path)
        panel.level = .modalPanel // 設定視窗浮在最上層，選擇的視窗要比它更上面
        NSApp.activate()
        guard panel.runModal() == .OK, let url = panel.url else { return }
        Task { await service.act("/api/codebase", ["path": url.path]) }
    }
}

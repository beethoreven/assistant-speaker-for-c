// 人物旁邊的東西：右上角的光球（控制台）、左上角的對話鈕、下面的字幕、旁邊的對話框。
import AppKit
import SwiftUI

/// 按一下就有反應，不用先點一次讓視窗變成使用中。
final class ClickView<Content: View>: NSHostingView<Content> {
    override func acceptsFirstMouse(for event: NSEvent?) -> Bool { true }
    override var mouseDownCanMoveWindow: Bool { false }
}

/// 可以打字，但不會把整個 App 變成前景。
final class BubblePanel: NSPanel {
    override var canBecomeKey: Bool { true }
    override func cancelOperation(_ sender: Any?) { App.shared.stage?.closeChat() }
}

@MainActor final class Stage {
    private static let button: CGFloat = 34

    let caption = CaptionPanel()
    let talk = Talk()
    private let view: NSView
    private let bubble: BubblePanel
    private var asking: Int?
    private let watch = SwitchWatch()

    private var window: NSWindow? { view.window }

    init(on view: NSView) {
        self.view = view
        bubble = BubblePanel(contentRect: NSRect(x: 0, y: 0, width: 330, height: 120), styleMask: [.borderless, .nonactivatingPanel],
                             backing: .buffered, defer: true)
        bubble.isOpaque = false
        bubble.backgroundColor = .clear
        bubble.hasShadow = true
        bubble.hidesOnDeactivate = false
        bubble.isReleasedWhenClosed = false
        bubble.becomesKeyOnlyIfNeeded = true
        bubble.animationBehavior = .none

        let size = view.bounds.size
        let orb = ClickView(rootView: CornerButton(help: "打開控制台") { Dashboard.shared.open() } label: { Orb() })
        orb.frame = NSRect(x: size.width - Self.button - 4, y: size.height - Self.button - 4, width: Self.button, height: Self.button)
        let chat = ClickView(rootView: CornerButton(help: "跟 Claude 說話") { [weak self] in self?.toggleChat() } label: { ChatMark() })
        chat.frame = NSRect(x: 4, y: size.height - Self.button - 4, width: Self.button, height: Self.button)
        view.addSubview(orb)
        view.addSubview(chat)

        let content = NSHostingController(rootView: Bubble(talk: talk))
        content.sizingOptions = [.preferredContentSize]
        bubble.contentViewController = content
        NotificationCenter.default.addObserver(forName: NSWindow.didResizeNotification, object: bubble, queue: .main) { [weak self] _ in
            MainActor.assumeIsolated { self?.place() }
        }
        NotificationCenter.default.addObserver(forName: NSWindow.didMoveNotification, object: window, queue: .main) { [weak self] _ in
            MainActor.assumeIsolated { self?.place() }
        }
    }

    func stateChanged() {
        guard let window else { return }
        let state = App.shared.state
        caption.attach(to: window, visible: state.visible)
        let ask = state.asks.first?.id
        if ask != asking {
            asking = ask
            talk.ask = state.asks.first
        }
        showBubble(state.visible && (ask != nil || talk.open), typing: false)
        place()
    }

    func toggleChat() {
        talk.open ? closeChat() : openChat()
    }

    private func openChat() {
        if Setup.shared.refuse() { return }
        talk.open = true
        talk.prepare()
        showBubble(true, typing: true)
    }

    func closeChat() {
        talk.open = false
        showBubble(talk.ask != nil, typing: false)
    }

    func note(_ text: String) {
        talk.open = true
        talk.prepare()
        talk.note = text
        showBubble(App.shared.state.visible, typing: false)
    }

    /// `typing`：使用者自己點開的才接手鍵盤；自己跳出來的（Claude 在問問題）不能搶走正在打的字。
    private func showBubble(_ show: Bool, typing: Bool) {
        guard let window else { return }
        guard show else {
            if bubble.isVisible {
                window.removeChildWindow(bubble)
                bubble.orderOut(nil)
            }
            return
        }
        bubble.level = window.level
        bubble.collectionBehavior = window.collectionBehavior
        if bubble.parent == nil { window.addChildWindow(bubble, ordered: .above) }
        place()
        if typing {
            bubble.makeKeyAndOrderFront(nil)
            talk.focus += 1
        } else if !bubble.isVisible {
            bubble.orderFrontRegardless()
        }
    }

    /// 對話框放在左上方；左邊放不下就換到右邊。字幕放在正下方。
    private func place() {
        guard let window, let screen = (window.screen ?? NSScreen.main)?.visibleFrame else { return }
        let person = window.frame
        caption.place(under: person, in: screen)
        let size = bubble.frame.size
        var x = person.minX - size.width + 2 // 不蓋住角落的按鈕
        if x < screen.minX + 6 { x = min(person.maxX - 2, screen.maxX - size.width - 6) }
        let y = min(max(person.maxY - size.height, screen.minY + 6), screen.maxY - size.height - 6)
        let origin = NSPoint(x: x.rounded(), y: y.rounded())
        if bubble.frame.origin != origin { bubble.setFrameOrigin(origin) }
    }
}

// MARK: - 角落的小圓鈕

private struct CornerButton<Label: View>: View {
    let help: String
    let action: () -> Void
    @ViewBuilder let label: () -> Label
    @State private var hovering = false

    var body: some View {
        Button(action: action) {
            label()
                .frame(width: 26, height: 26)
                .shadow(color: .black.opacity(0.35), radius: 2, y: 1)
                .scaleEffect(hovering ? 1.14 : 1)
                .frame(width: 34, height: 34)
                .contentShape(Circle())
        }
        .buttonStyle(.plain)
        .onHover { hovering = $0 }
        .animation(.spring(duration: 0.25), value: hovering)
        .help(help)
        .accessibilityLabel(help)
    }
}

/// 藍色的能量球：發亮的球心，外面一圈斷開的刻度環，滑鼠移上去會轉動。
struct Orb: View {
    @State private var hovering = false

    private static let glow = Color(red: 0.36, green: 0.86, blue: 1)

    var body: some View {
        ZStack {
            Circle().fill(Color(red: 0.02, green: 0.07, blue: 0.20))
            Circle().fill(RadialGradient(colors: [.white, Self.glow, Color(red: 0.10, green: 0.42, blue: 0.96), Color(red: 0.03, green: 0.14, blue: 0.46)],
                                         center: UnitPoint(x: 0.42, y: 0.36), startRadius: 0, endRadius: 9.5))
                .padding(4.5)
            Ellipse().stroke(.white.opacity(0.45), lineWidth: 0.7).frame(width: 17, height: 5.5).rotationEffect(.degrees(-18))
            ZStack {
                ForEach([0.03, 0.37, 0.70], id: \.self) { start in
                    Circle().trim(from: start, to: start + 0.24).stroke(Self.glow, style: StrokeStyle(lineWidth: 1.5, lineCap: .round))
                }
            }
            .padding(1.8)
            .rotationEffect(.degrees(hovering ? 120 : 0))
            .animation(.easeInOut(duration: 0.7), value: hovering)
        }
        .shadow(color: Self.glow.opacity(0.75), radius: 3)
        .onHover { hovering = $0 }
    }
}

private struct ChatMark: View {
    @State private var app = App.shared

    var body: some View {
        ZStack {
            Circle().fill(LinearGradient(colors: [Color(white: 0.30), Color(white: 0.12)], startPoint: .top, endPoint: .bottom))
            Circle().strokeBorder(.white.opacity(0.35), lineWidth: 0.8)
            Image(systemName: "bubble.left.fill").font(.system(size: 11.5, weight: .semibold)).foregroundStyle(.white)
        }
        .overlay(alignment: .topTrailing) {
            let waiting = app.state.queue.filter { $0.state != "delivered" }.count
            if !app.state.asks.isEmpty {
                Circle().fill(.red).frame(width: 9, height: 9).overlay(Circle().stroke(.white, lineWidth: 1.2))
            } else if waiting > 0 { // 還有幾句在排隊
                Text("\(waiting)").font(.system(size: 9, weight: .bold)).foregroundStyle(.white).padding(.horizontal, 4).frame(minWidth: 14, minHeight: 14)
                    .background(.orange, in: Capsule()).offset(x: 4, y: -3)
            }
        }
    }
}

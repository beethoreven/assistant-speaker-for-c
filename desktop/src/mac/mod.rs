//! Mac 版的視窗、選單列與啟動流程。這個檔案裡的東西都在主執行緒上。

mod audio;
mod claude;
mod login;
mod render;
mod ui;

use crate::chat::{Answer, Chat};
use crate::control::{self, Command};
use crate::face::Faces;
use crate::library::{self, Conversation, Own};
use crate::protocol::{AvatarInfo, Status};
use crate::store::{self, Avatar, Settings};
use block2::RcBlock;
use objc2::rc::Retained;
use objc2::runtime::{AnyObject, NSObject, NSObjectProtocol, ProtocolObject};
use objc2::{AllocAnyThread, DefinedClass, MainThreadMarker, MainThreadOnly, define_class, msg_send, sel};
use objc2_app_kit::{
    NSApplication, NSApplicationActivationPolicy, NSBackingStoreType, NSColor, NSControlStateValueOff, NSControlStateValueOn, NSImage, NSMenu,
    NSMenuDelegate, NSMenuItem, NSNormalWindowLevel, NSPanel, NSScreen, NSStatusBar, NSStatusItem, NSStatusWindowLevel, NSView, NSWindow,
    NSWindowCollectionBehavior, NSWindowDidChangeOcclusionStateNotification, NSWindowDidMoveNotification, NSWindowOcclusionState,
    NSWindowStyleMask,
};
use objc2_foundation::{NSData, NSNotification, NSNotificationCenter, NSPoint, NSRect, NSSize, NSString};
use objc2_metal::MTLPixelFormat;
use objc2_quartz_core::CAMetalLayer;
use render::{Message, Notice, Surface};
use serde::Deserialize;
use serde_json::json;
use std::cell::RefCell;
use std::collections::HashMap;
use std::path::PathBuf;
use std::sync::mpsc::{Sender, channel};
use std::thread;
use std::time::{Duration, Instant, SystemTime, UNIX_EPOCH};

const PIXELS_PER_POINT: f64 = 2.0;
const HEIGHT_RATIO: f64 = 1.32;
const EDGE: f64 = 20.0;
const CAPTION: f64 = 40.0;
/// 背景裡的對話閒置這麼久就放掉，下次說話再叫醒。
const HOLD: Duration = Duration::from_secs(600);
const ICON: &[u8] = include_bytes!("../../assets/menubar.png");

struct State {
    folder: PathBuf,
    settings: Settings,
    avatars: Vec<Avatar>,
    render: Sender<Message>,
    /// 螢幕鎖定、被完全擋住時系統會通知，這時不用畫。
    on_screen: bool,
    error: Option<String>,
    chat: Chat,
    library: Vec<Conversation>,
    /// 由這個 App 在背景開著的對話，以及從什麼時候開始沒事做。
    held: HashMap<String, Option<Instant>>,
}

/// 使用者在介面上做的事。
#[derive(Debug, Deserialize)]
#[serde(tag = "do", rename_all = "snake_case")]
enum Action {
    Say { session: String, text: String },
    /// 還在排隊的不送了。
    Cancel { id: u64 },
    /// 送不進去的再試一次。
    Retry { session: String },
    /// 開一個新對話。
    Start { folder: PathBuf, text: String },
    /// 重新讀一次有哪些對話。
    Browse,
    /// 在 Claude 裡打開。
    Reveal { session: String },
    Answer { ask: u64, answer: Answer },
    Dismiss { ask: u64 },
    Avatar { id: String },
    Visible { on: bool },
    OnTop { on: bool },
    Login { on: bool },
    /// 讓人物當場試做一種表情。
    Face { name: String },
    /// 角色資料夾變了，重新讀。
    Reload,
    Quit,
}

struct Ivars {
    panel: Retained<NSPanel>,
    status: Retained<NSStatusItem>,
    state: RefCell<State>,
}

define_class!(
    #[unsafe(super(NSObject))]
    #[thread_kind = MainThreadOnly]
    #[name = "AssistantArthurDesktopController"]
    #[ivars = Ivars]
    struct Controller;

    unsafe impl NSObjectProtocol for Controller {}

    unsafe impl NSMenuDelegate for Controller {
        /// 每次打開選單才照目前的狀態重建，不用到處同步勾選。
        #[unsafe(method(menuNeedsUpdate:))]
        fn menu_needs_update(&self, menu: &NSMenu) {
            self.fill_menu(menu);
        }
    }

    impl Controller {
        #[unsafe(method(toggleOnTop:))]
        fn toggle_on_top(&self, _sender: Option<&AnyObject>) {
            let on_top = !self.ivars().state.borrow().settings.on_top;
            self.set_on_top(on_top);
        }

        #[unsafe(method(toggleVisible:))]
        fn toggle_visible(&self, _sender: Option<&AnyObject>) {
            let visible = !self.ivars().state.borrow().settings.visible;
            self.set_visible(visible);
        }

        #[unsafe(method(chooseAvatar:))]
        fn choose_avatar(&self, sender: Option<&NSMenuItem>) {
            let Some(index) = sender.and_then(|item| usize::try_from(item.tag()).ok()) else { return };
            let id = self.ivars().state.borrow().avatars.get(index).map(|avatar| avatar.id.clone());
            if let Some(id) = id {
                self.set_avatar(&id);
            }
        }

        #[unsafe(method(toggleLogin:))]
        fn toggle_login(&self, _sender: Option<&AnyObject>) {
            self.set_login(!login::enabled());
        }

        #[unsafe(method(openDashboard:))]
        fn open_dashboard(&self, _sender: Option<&AnyObject>) {
            ui::update(&json!({"open": "dashboard"}));
        }

        #[unsafe(method(quit:))]
        fn quit(&self, _sender: Option<&AnyObject>) {
            NSApplication::sharedApplication(self.mtm()).terminate(None);
        }
    }
);

thread_local! {
    /// 只有主執行緒會設定和使用；其他執行緒透過主佇列把工作送過來。
    static CONTROLLER: RefCell<Option<Retained<Controller>>> = const { RefCell::new(None) };
}

fn on_main(work: impl FnOnce(&Controller) + Send + 'static) {
    dispatch2::DispatchQueue::main().exec_async(move || {
        let controller = CONTROLLER.with(|slot| slot.borrow().clone());
        if let Some(controller) = controller {
            work(&controller);
        }
    });
}

impl Controller {
    fn new(mtm: MainThreadMarker, ivars: Ivars) -> Retained<Self> {
        let this = Self::alloc(mtm).set_ivars(ivars);
        unsafe { msg_send![super(this), init] }
    }

    fn send(&self, message: Message) {
        let _ = self.ivars().state.borrow().render.send(message);
    }

    fn change(&self, change: impl FnOnce(&mut Settings)) {
        {
            let mut state = self.ivars().state.borrow_mut();
            change(&mut state.settings);
            if let Err(error) = state.settings.save(&state.folder) {
                eprintln!("設定存不起來：{error}");
            }
        }
        self.show_state();
    }

    /// 把目前的狀態交給介面。
    fn show_state(&self) {
        let data = {
            let state = self.ivars().state.borrow();
            let (sessions, asks) = state.chat.view();
            let avatars: Vec<_> = state
                .avatars
                .iter()
                .map(|avatar| json!({"id": avatar.id, "name": avatar.name, "faces": Faces::new(&avatar.profile).all_names()}))
                .collect();
            json!({"state": {
                "avatars": avatars, "avatar": state.settings.avatar, "visible": state.settings.visible, "on_top": state.settings.on_top,
                "login": login::enabled(), "version": env!("CARGO_PKG_VERSION"), "error": state.error, "sessions": sessions, "asks": asks,
                "connected": plugin_installed(), "queue": state.chat.queue(),
            }})
        };
        ui::update(&data);
    }

    fn fail(&self, error: String) {
        eprintln!("{error}");
        self.ivars().state.borrow_mut().error = Some(error);
        self.show_state();
    }

    fn set_login(&self, on: bool) {
        match login::set(on) {
            Ok(()) => self.show_state(),
            Err(error) => self.fail(format!("登入時自動打開設定失敗：{error}")),
        }
    }

    /// 對話的事都經過這裡：做完就把能送的送出去、把還沒送到的存起來、更新介面。
    fn chat<T>(&self, work: impl FnOnce(&mut Chat) -> T) -> T {
        let (result, busy) = {
            let mut state = self.ivars().state.borrow_mut();
            let before = state.chat.unsent();
            let result = work(&mut state.chat);
            state.chat.pump();
            let now = state.chat.unsent();
            if now != before
                && let Err(error) = store::save_queue(&state.folder, &now)
            {
                eprintln!("排隊的話存不起來：{error}");
            }
            (result, state.chat.busy())
        };
        self.send(Message::Busy(busy));
        self.show_state();
        result
    }

    /// 有話要送、對話卻沒在執行：叫醒它。正在 Claude 裡開著的不能叫，等它接上。
    fn flush(&self) {
        let running = library::running(&library::home());
        for session in self.ivars().state.borrow().chat.unreachable() {
            let Some(conversation) = self.conversation(&session) else { continue };
            if running.iter().any(|(id, _)| *id == session) {
                continue;
            }
            on_main(move |controller| controller.wake(conversation));
        }
    }

    fn wake(&self, conversation: Conversation) {
        let Some(text) = self.chat(|chat| {
            let text = chat.take(&conversation.id)?;
            chat.starting(&text, &conversation.title, &conversation.cwd);
            Some(text)
        }) else {
            return;
        };
        thread::spawn(move || {
            if let Err(error) = claude::wake(&conversation, &text) {
                on_main(move |controller| {
                    controller.chat(|chat| {
                        chat.could_not_start(&text);
                        chat.put_back(&conversation.id, &error);
                    });
                });
            }
        });
    }

    fn act(&self, action: Action) {
        match action {
            Action::Say { session, text } => {
                self.chat(|chat| chat.say(&session, &text));
                self.flush();
            }
            Action::Cancel { id } => self.chat(|chat| chat.cancel(id)),
            Action::Retry { session } => {
                self.chat(|chat| chat.retry(&session));
                self.flush();
            }
            Action::Start { folder, text } => {
                self.chat(|chat| chat.starting(&text, &claude::name(&text), &folder));
                self.begin(text, move |text| claude::start(&folder, text));
            }
            Action::Browse => {
                self.show_state();
                browse();
            }
            Action::Reveal { session } => self.reveal(&session),
            Action::Answer { ask, answer } => self.chat(|chat| chat.answer(ask, &answer)),
            Action::Dismiss { ask } => self.chat(|chat| chat.dismiss(ask)),
            Action::Avatar { id } => self.set_avatar(&id),
            Action::Visible { on } => self.set_visible(on),
            Action::OnTop { on } => self.set_on_top(on),
            Action::Login { on } => self.set_login(on),
            Action::Face { name } => self.send(Message::TryFace(name)),
            Action::Reload => self.reload(),
            Action::Quit => NSApplication::sharedApplication(self.mtm()).terminate(None),
        }
    }

    fn conversation(&self, id: &str) -> Option<Conversation> {
        self.ivars().state.borrow().library.iter().find(|conversation| conversation.id == id).cloned()
    }

    /// 在背景送出第一句話；送不出去就告訴使用者，並把那句話還給他。
    fn begin(&self, text: String, work: impl FnOnce(&str) -> Result<(), String> + Send + 'static) {
        thread::spawn(move || {
            if let Err(error) = work(&text) {
                on_main(move |controller| {
                    controller.chat(|chat| chat.could_not_start(&text));
                    ui::update(&json!({"note": error, "unsent": text}));
                });
            }
        });
    }

    /// 從 App 開始的對話真的動起來了。
    fn began(&self) {
        let Some(started) = self.chat(Chat::take_started) else { return };
        {
            let mut state = self.ivars().state.borrow_mut();
            state.held.insert(started.id.clone(), None);
            if !state.library.iter().any(|conversation| conversation.id == started.id) {
                let used = SystemTime::now().duration_since(UNIX_EPOCH).map_or(0, |time| time.as_millis() as u64);
                let own = Own { id: started.id.clone(), title: started.title, folder: started.folder, used };
                if let Err(error) = library::remember(&state.folder, own) {
                    eprintln!("記不下這個對話：{error}");
                }
            }
        }
        ui::update(&json!({"started": started.id}));
        browse();
    }

    /// 放掉不需要再佔著的背景對話：閒置太久，或使用者已經在 Claude 裡打開同一個。
    fn tidy(&self) {
        if self.ivars().state.borrow_mut().chat.forget_delivered() {
            self.show_state();
        }
        self.flush();
        let mut state = self.ivars().state.borrow_mut();
        if state.held.is_empty() {
            return;
        }
        let running = library::running(&library::home());
        let State { held, chat, .. } = &mut *state;
        held.retain(|id, idle| {
            if !running.iter().any(|(other, _)| other == id) {
                return false; // 已經自己結束了
            }
            if chat.status(id).is_some_and(|status| status != "idle") {
                *idle = None;
                return true;
            }
            let since = *idle.get_or_insert_with(Instant::now);
            let elsewhere = running.iter().any(|(other, desktop)| other == id && *desktop);
            if elsewhere || since.elapsed() > HOLD {
                let id = id.clone();
                thread::spawn(move || {
                    claude::release(&id);
                    browse();
                });
                return false;
            }
            true
        });
    }

    fn reveal(&self, id: &str) {
        let Some(conversation) = self.conversation(id) else { return };
        let held = {
            let mut state = self.ivars().state.borrow_mut();
            if state.held.contains_key(id) && state.chat.status(id).is_some_and(|status| status != "idle") {
                drop(state);
                return ui::update(&json!({"note": "Claude 還在忙，等它說完再打開。"}));
            }
            state.held.remove(id).is_some()
        };
        thread::spawn(move || {
            if held {
                claude::release(&conversation.id); // 先放手，再交給 Claude
            }
            if let Err(error) = claude::reveal(&conversation) {
                on_main(move |_| ui::update(&json!({"note": error})));
            }
        });
    }

    fn set_on_top(&self, on_top: bool) {
        self.change(|settings| settings.on_top = on_top);
        self.ivars().panel.setLevel(if on_top { NSStatusWindowLevel } else { NSNormalWindowLevel });
        if self.ivars().state.borrow().settings.visible {
            self.ivars().panel.orderFrontRegardless();
        }
    }

    fn set_visible(&self, visible: bool) {
        self.change(|settings| settings.visible = visible);
        if visible {
            self.ivars().panel.orderFrontRegardless();
        } else {
            self.ivars().panel.orderOut(None);
        }
        self.update_drawing();
    }

    fn update_drawing(&self) {
        let draw = {
            let state = self.ivars().state.borrow();
            state.settings.visible && state.on_screen
        };
        self.send(Message::Visible(draw));
    }

    fn set_avatar(&self, id: &str) {
        let avatar = self.ivars().state.borrow().avatars.iter().find(|avatar| avatar.id == id).cloned();
        if let Some(avatar) = avatar {
            self.ivars().state.borrow_mut().error = None;
            self.change(|settings| settings.avatar = avatar.id.clone());
            self.send(Message::Load(Box::new(avatar)));
        }
    }

    /// 重新讀角色資料夾；目前的角色不見了就換成第一個。
    fn reload(&self) {
        let (current, same) = {
            let mut state = self.ivars().state.borrow_mut();
            let fresh = store::avatars(&state.folder);
            let before = std::mem::replace(&mut state.avatars, fresh);
            let wanted = state.settings.avatar.clone();
            let chosen = state.avatars.iter().find(|avatar| avatar.id == wanted).or_else(|| state.avatars.first()).cloned();
            let same = chosen.as_ref().is_some_and(|new| before.iter().any(|old| old.id == new.id && old.stamp == new.stamp && old.id == wanted));
            (chosen, same)
        };
        let library = self.ivars().state.borrow().avatars.iter().map(describe).collect();
        self.send(Message::Library(library));
        match current {
            Some(avatar) if same => {
                self.send(Message::Restyle(Box::new(avatar)));
                self.show_state();
            }
            Some(avatar) => self.set_avatar(&avatar.id),
            None => self.show_state(),
        }
    }

    /// 設定檔被換成備份裡的：照著擺好，跟重新打開 App 一樣。
    fn restored(&self, login: bool) {
        let folder = self.ivars().state.borrow().folder.clone();
        let settings = Settings::load(&folder);
        self.ivars().state.borrow_mut().settings = settings.clone();
        self.ivars().panel.setFrameOrigin(placement(&settings, self.mtm()).origin);
        self.reload();
        self.set_avatar(&settings.avatar); // 角色本來就在、只是沒在畫面上時，重新讀不會換過去
        self.set_on_top(settings.on_top);
        self.set_visible(settings.visible);
        self.set_login(login);
        ui::update(&json!({"look": true}));
    }

    fn fill_menu(&self, menu: &NSMenu) {
        let mtm = self.mtm();
        let state = self.ivars().state.borrow();
        menu.removeAllItems();
        let add = |menu: &NSMenu, title: &str, action, checked: bool, tag: isize| {
            let item = unsafe {
                NSMenuItem::initWithTitle_action_keyEquivalent(NSMenuItem::alloc(mtm), &NSString::from_str(title), action, &NSString::new())
            };
            unsafe { item.setTarget(Some(self)) };
            item.setState(if checked { NSControlStateValueOn } else { NSControlStateValueOff });
            item.setTag(tag);
            menu.addItem(&item);
            item
        };
        if let Some(error) = &state.error {
            add(menu, error, None, false, 0);
            menu.addItem(&NSMenuItem::separatorItem(mtm));
        }
        add(menu, "永遠在最上面", Some(sel!(toggleOnTop:)), state.settings.on_top, 0);
        add(menu, "顯示人物", Some(sel!(toggleVisible:)), state.settings.visible, 0);
        menu.addItem(&NSMenuItem::separatorItem(mtm));
        if state.avatars.is_empty() {
            add(menu, "還沒有角色", None, false, 0);
        } else {
            let submenu = NSMenu::new(mtm);
            for (index, avatar) in state.avatars.iter().enumerate() {
                add(&submenu, &avatar.name, Some(sel!(chooseAvatar:)), avatar.id == state.settings.avatar, index as isize);
            }
            add(menu, "角色", None, false, 0).setSubmenu(Some(&submenu));
        }
        menu.addItem(&NSMenuItem::separatorItem(mtm));
        add(menu, "打開控制台", Some(sel!(openDashboard:)), false, 0);
        add(menu, "登入時自動打開", Some(sel!(toggleLogin:)), login::enabled(), 0);
        menu.addItem(&NSMenuItem::separatorItem(mtm));
        add(menu, "結束", Some(sel!(quit:)), false, 0);
    }

    fn handle(&self, command: Command) {
        match command {
            Command::Play { path, face, text, done } => self.send(Message::Play { path, face, text, done }),
            Command::Caption(text) => ui::update(&json!({"caption": text})),
            Command::Stop => self.send(Message::Stop),
            Command::Work { session, state, prompt, from_app } => {
                let _ = from_app.send(self.chat(|chat| chat.work(&session, state, prompt.as_deref())));
                self.began();
                self.send(Message::Work { session, state });
            }
            Command::Open(connection, info, send) => self.chat(|chat| chat.open(connection, info, send)),
            Command::Event(connection, event) => {
                self.chat(|chat| chat.event(connection, event));
            }
            Command::Close(connection) => {
                self.chat(|chat| chat.close(connection));
                browse(); // 有沒有在執行跟著變了
            }
            Command::Ask { info, answer, asked } => {
                let _ = asked.send(self.chat(|chat| chat.ask(info, answer)));
            }
            Command::Withdraw(id) => self.chat(|chat| chat.dismiss(id)),
            Command::Avatar(id) => self.set_avatar(&id),
            Command::Show(visible) => self.set_visible(visible),
            Command::OnTop(on_top) => self.set_on_top(on_top),
            Command::Reload => self.reload(),
            Command::Restored(login) => self.restored(login),
            Command::Window(window) => ui::update(&json!({"open": window})),
            Command::Quit => NSApplication::sharedApplication(self.mtm()).terminate(None),
            Command::Status(reply) => {
                let (visible, on_top, (sessions, asks)) = {
                    let state = self.ivars().state.borrow();
                    (state.settings.visible, state.settings.on_top, state.chat.counts())
                };
                self.send(Message::Report(Box::new(move |report| {
                    let _ = reply.send(Status {
                        version: env!("CARGO_PKG_VERSION").into(),
                        avatar: report.avatar,
                        avatars: report.avatars,
                        visible,
                        on_top,
                        speaking: report.speaking,
                        face: report.face,
                        frames_per_second: report.frames_per_second,
                        sessions,
                        asks,
                    });
                })));
            }
        }
    }
}

/// 讀對話清單要開很多檔案，不放在主執行緒。
fn browse() {
    thread::spawn(|| {
        let all = library::read(&library::home(), &store::state_dir());
        on_main(move |controller| {
            ui::update(&json!({"library": all}));
            controller.ivars().state.borrow_mut().library = all;
            controller.flush();
        });
    });
}

/// 「跟人物對話」打開了沒：Claude Code 靠這個連結載入外掛。
fn plugin_installed() -> bool {
    library::home().join(".claude/skills/assistant-arthur-desktop").exists()
}

fn describe(avatar: &Avatar) -> AvatarInfo {
    let faces = Faces::new(&avatar.profile).names().into_iter().map(String::from).collect();
    AvatarInfo { id: avatar.id.clone(), name: avatar.name.clone(), faces }
}

/// 上次的位置還在某個螢幕上就用它，不然放在主螢幕右下角（例如拔掉外接螢幕之後）。
fn placement(settings: &Settings, mtm: MainThreadMarker) -> NSRect {
    let size = NSSize::new(settings.width, settings.width * HEIGHT_RATIO);
    let inside = |point: NSPoint| {
        let center = NSPoint::new(point.x + size.width / 2.0, point.y + size.height / 2.0);
        NSScreen::screens(mtm).iter().any(|screen| {
            let frame = screen.frame();
            (frame.origin.x..frame.origin.x + frame.size.width).contains(&center.x)
                && (frame.origin.y..frame.origin.y + frame.size.height).contains(&center.y)
        })
    };
    if let Some(point) = settings.position.map(|[x, y]| NSPoint::new(x, y)).filter(|point| inside(*point)) {
        return NSRect::new(point, size);
    }
    // 下面留一行字幕的位置
    let area = NSScreen::mainScreen(mtm).map_or(NSRect::new(NSPoint::new(0.0, 0.0), size), |screen| screen.visibleFrame());
    NSRect::new(NSPoint::new(area.origin.x + area.size.width - size.width - EDGE, area.origin.y + EDGE + CAPTION), size)
}

fn make_panel(settings: &Settings, mtm: MainThreadMarker) -> Retained<NSPanel> {
    // 沒有邊框的視窗不會成為輸入焦點；nonactivating 讓點擊和拖曳也不會把這個 App 變成前景
    let style = NSWindowStyleMask::Borderless | NSWindowStyleMask::NonactivatingPanel;
    let panel = NSPanel::initWithContentRect_styleMask_backing_defer(
        NSPanel::alloc(mtm), placement(settings, mtm), style, NSBackingStoreType::Buffered, false,
    );
    unsafe { panel.setReleasedWhenClosed(false) };
    panel.setOpaque(false);
    panel.setBackgroundColor(Some(&NSColor::clearColor()));
    panel.setHasShadow(false);
    panel.setHidesOnDeactivate(false);
    panel.setMovableByWindowBackground(true);
    panel.setLevel(if settings.on_top { NSStatusWindowLevel } else { NSNormalWindowLevel });
    panel.setCollectionBehavior(
        NSWindowCollectionBehavior::CanJoinAllSpaces | NSWindowCollectionBehavior::FullScreenAuxiliary | NSWindowCollectionBehavior::Stationary,
    );
    panel
}

fn watch_window(panel: &NSPanel) {
    let center = NSNotificationCenter::defaultCenter();
    let window: &NSWindow = panel;
    let moved = RcBlock::new(|_: std::ptr::NonNull<NSNotification>| {
        on_main(|controller| {
            let origin = controller.ivars().panel.frame().origin;
            controller.change(|settings| settings.position = Some([origin.x, origin.y]));
        });
    });
    let occlusion = RcBlock::new(|_: std::ptr::NonNull<NSNotification>| {
        on_main(|controller| {
            let seen = controller.ivars().panel.occlusionState().contains(NSWindowOcclusionState::Visible);
            controller.ivars().state.borrow_mut().on_screen = seen;
            controller.update_drawing();
        });
    });
    unsafe {
        center.addObserverForName_object_queue_usingBlock(Some(NSWindowDidMoveNotification), Some(window), None, &moved);
        center.addObserverForName_object_queue_usingBlock(Some(NSWindowDidChangeOcclusionStateNotification), Some(window), None, &occlusion);
    }
}

pub fn run() {
    let mtm = MainThreadMarker::new().expect("要從主執行緒啟動");
    let folder = store::state_dir();
    let app = NSApplication::sharedApplication(mtm);
    // 啟動時不能成為前景：直接用 Accessory 啟動會搶走正在打字的視窗，所以等啟動完成再換過去
    app.setActivationPolicy(NSApplicationActivationPolicy::Prohibited);

    if let Err(error) = control::listen(&folder, |command| on_main(move |controller| controller.handle(command))) {
        if error.kind() == std::io::ErrorKind::AddrInUse {
            eprintln!("已經在執行了。");
            std::process::exit(0);
        }
        eprintln!("其他程式連不進來，不會說話：{error}");
    }

    let settings = Settings::load(&folder);
    let Some(metal) = render::device() else {
        eprintln!("這台電腦沒有可用的 Metal 顯示晶片。");
        std::process::exit(1);
    };
    let panel = make_panel(&settings, mtm);
    let size = panel.frame().size;
    let (width, height) = ((size.width * PIXELS_PER_POINT) as u32, (size.height * PIXELS_PER_POINT) as u32);
    let layer = CAMetalLayer::new();
    layer.setDevice(Some(&metal));
    layer.setPixelFormat(MTLPixelFormat::BGRA8Unorm);
    layer.setOpaque(false);
    layer.setFramebufferOnly(false);
    layer.setContentsScale(PIXELS_PER_POINT);
    layer.setDrawableSize(NSSize::new(f64::from(width), f64::from(height)));
    let view = NSView::initWithFrame(NSView::alloc(mtm), NSRect::new(NSPoint::new(0.0, 0.0), size));
    view.setLayer(Some(&layer));
    view.setWantsLayer(true);
    // 人物直接由顯示晶片畫在自己的圖層上，按鈕另外疊在上面
    let stage = NSView::initWithFrame(NSView::alloc(mtm), NSRect::new(NSPoint::new(0.0, 0.0), size));
    stage.addSubview(&view);
    panel.setContentView(Some(&stage));

    let (render, messages) = channel();
    let surface = Surface { layer, width, height };
    let metal = SendDevice(metal);
    thread::Builder::new()
        .name("render".into())
        .spawn(move || {
            let metal = metal; // 整個搬進來，不要只搬裡面的欄位
            render::run(surface, metal.0, &messages, |notice| {
                on_main(move |controller| match notice {
                    Notice::Failed(error) => controller.fail(error),
                    Notice::Saying(text, seconds) => ui::update(&json!({"saying": {"text": text, "seconds": seconds}})),
                    Notice::Quiet => ui::update(&json!({"quiet": true})),
                });
            });
        })
        .expect("無法建立畫圖執行緒");

    let visible = settings.visible;
    let status = NSStatusBar::systemStatusBar().statusItemWithLength(-2.0); // 跟選單列一樣高的正方形
    let mut chat = Chat::default();
    chat.restore(store::load_queue(&folder));
    let state = State { folder, settings, avatars: Vec::new(), render, on_screen: true, error: None, chat, library: Vec::new(), held: HashMap::new() };
    let controller = Controller::new(mtm, Ivars { panel: panel.clone(), status, state: RefCell::new(state) });
    let menu = NSMenu::new(mtm);
    menu.setAutoenablesItems(true);
    menu.setDelegate(Some(ProtocolObject::from_ref(&*controller)));
    controller.ivars().status.setMenu(Some(&menu));
    if let Some(button) = controller.ivars().status.button(mtm) {
        let icon = NSImage::initWithData(NSImage::alloc(), &NSData::with_bytes(ICON));
        if let Some(icon) = &icon {
            icon.setSize(NSSize::new(20.0, 20.0));
        }
        button.setImage(icon.as_deref());
        button.setToolTip(Some(&NSString::from_str("助教阿蛇")));
    }
    CONTROLLER.with(|slot| *slot.borrow_mut() = Some(controller.clone()));
    ui::start(&stage);
    watch_window(&panel);
    controller.reload();
    controller.show_state();
    browse();
    thread::spawn(|| {
        loop {
            thread::sleep(Duration::from_secs(10));
            on_main(|controller| controller.tidy());
        }
    });
    if visible {
        panel.orderFrontRegardless();
    }
    controller.update_drawing();
    on_main(|controller| {
        let app = NSApplication::sharedApplication(controller.mtm());
        app.setActivationPolicy(NSApplicationActivationPolicy::Accessory);
    });
    app.run();
}

struct SendDevice(Retained<ProtocolObject<dyn objc2_metal::MTLDevice>>);
// Metal 的裝置物件可以跨執行緒使用
unsafe impl Send for SendDevice {}

//! Mac 版的視窗、選單列與啟動流程。這個檔案裡的東西都在主執行緒上。

mod audio;
mod claude;
mod log;
mod login;
mod render;
mod ui;

use crate::chat::{Answer, Chat, NEW};
use crate::control::{self, Command};
use crate::face::Faces;
use crate::library::{self, Conversation, Held, Own};
use crate::protocol::{AvatarInfo, Status};
use crate::store::{self, Avatar, Loading, Settings};
use block2::RcBlock;
use log::log;
use objc2::rc::Retained;
use objc2::runtime::{AnyObject, NSObject, NSObjectProtocol, ProtocolObject};
use objc2::{AllocAnyThread, DefinedClass, MainThreadMarker, MainThreadOnly, define_class, msg_send, sel};
use objc2_app_kit::{
    NSApplication, NSApplicationActivationPolicy, NSApplicationDidChangeScreenParametersNotification, NSApplicationWillTerminateNotification,
    NSBackingStoreType, NSColor, NSControlStateValueOff, NSControlStateValueOn, NSImage, NSMenu, NSMenuDelegate, NSMenuItem,
    NSNormalWindowLevel, NSPanel, NSScreen, NSStatusBar, NSStatusItem,
    NSStatusWindowLevel, NSView, NSWindow, NSWindowCollectionBehavior, NSWindowDidChangeOcclusionStateNotification, NSWindowDidMoveNotification,
    NSWindowOcclusionState, NSWindowStyleMask,
};
use objc2_foundation::{NSData, NSNotification, NSNotificationCenter, NSPoint, NSRect, NSSize, NSString};
use objc2_metal::MTLPixelFormat;
use objc2_quartz_core::CAMetalLayer;
use render::{Message, Notice, Surface};
use serde::Deserialize;
use serde_json::json;
use std::cell::RefCell;
use std::collections::HashSet;
use std::path::PathBuf;
use std::sync::atomic::{AtomicUsize, Ordering};
use std::sync::mpsc::{Sender, channel};
use std::thread;
use std::time::{Duration, Instant, SystemTime, UNIX_EPOCH};

const PIXELS_PER_POINT: f64 = 2.0;
const HEIGHT_RATIO: f64 = 1.32;
const EDGE: f64 = 20.0;
const CAPTION: f64 = 40.0;
const ICON: &[u8] = include_bytes!("../../assets/menubar.png");
/// 拖動人物時，停下來這麼久才存位置。
const SETTLED: Duration = Duration::from_millis(500);
/// 螢幕的配置變了之後，這段時間裡的移動當成系統搬的，不是使用者擺的。
const REARRANGING: Duration = Duration::from_secs(2);

struct State {
    folder: PathBuf,
    settings: Settings,
    /// 人物最後一次移動的時間；位置還沒存的時候才有。
    moved: Option<Instant>,
    /// 每個螢幕的位置和大小，還有上次改變的時間。
    screens: Vec<NSRect>,
    rearranged: Option<Instant>,
    avatars: Vec<Avatar>,
    render: Sender<Message>,
    /// 螢幕鎖定、被完全擋住時系統會通知，這時不用畫。
    on_screen: bool,
    error: Option<String>,
    chat: Chat,
    library: Vec<Conversation>,
    held: Held,
    loading: Loading,
}

impl State {
    /// 使用中的角色。沒有載入的不算，才有得選。
    fn current(&self) -> &str {
        if self.loading.stuck() == Some(self.settings.avatar.as_str()) { "" } else { &self.settings.avatar }
    }
}

/// 使用者在介面上做的事。
#[derive(Debug, Deserialize)]
#[serde(tag = "do", rename_all = "snake_case")]
enum Action {
    Say { session: String, text: String },
    /// 還在排隊的、不確定有沒有送到的，不送了。
    Cancel { id: u64 },
    /// 不確定有沒有送到的，再送一次。
    Again { id: u64 },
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
    /// 介面遇到的問題，寫進紀錄檔。
    Log { text: String },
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
            self.end();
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
        change(&mut self.ivars().state.borrow_mut().settings);
        self.save();
        self.show_state();
    }

    fn save(&self) {
        let origin = self.ivars().panel.frame().origin;
        let mut state = self.ivars().state.borrow_mut();
        if state.moved.take().is_some() {
            state.settings.position = Some([origin.x, origin.y]);
        }
        if let Err(error) = state.settings.save(&state.folder) {
            log(format!("設定存不起來：{error}"));
        }
    }

    /// 人物移動了。拖動時會一直來，所以先記著，停下來才存。
    fn moved(&self) {
        let waiting = {
            let mut state = self.ivars().state.borrow_mut();
            if state.rearranged.is_some_and(|at| at.elapsed() < REARRANGING) {
                return;
            }
            state.moved.replace(Instant::now()).is_some()
        };
        if !waiting {
            save_when_settled();
        }
    }

    /// 螢幕的配置變了：人物到了看不見的地方就移回來。存著的位置不改，螢幕接回去時才回得到原來的地方。
    fn screens_changed(&self) {
        let mtm = self.mtm();
        let now = screens(mtm);
        let settings = {
            let mut state = self.ivars().state.borrow_mut();
            if state.screens == now {
                return; // 亮度、Dock 變了也會通知
            }
            state.screens = now;
            state.moved = None; // 系統搬視窗在通知之前，還沒存的就是它搬的
            state.rearranged = Some(Instant::now());
            state.settings.clone()
        };
        // 螢幕正在切換，暫時沒有螢幕或大小還是 0；好了會再通知一次
        if NSScreen::mainScreen(mtm).is_none_or(|screen| screen.visibleFrame().size.width < settings.width) {
            return;
        }
        let panel = &self.ivars().panel;
        panel.setFrameOrigin(placement(&settings, Some(panel.frame().origin), mtm).origin);
    }

    /// 結束。念到一半和剛念完的，都要等「播完了」送出去：對方沒收到的話，會用系統的聲音把同一段從頭再念一次。正忙著載入角色時不會一直等。
    fn end(&self) {
        if self.ivars().state.borrow().moved.is_some() {
            self.save();
        }
        let (told, stopped) = channel();
        self.send(Message::End(told));
        thread::spawn(move || {
            if stopped.recv_timeout(Duration::from_secs(1)).is_ok() {
                thread::sleep(Duration::from_millis(200)); // 通道把回覆寫出去的時間
            }
            on_main(|controller| NSApplication::sharedApplication(controller.mtm()).terminate(None));
        });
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
                "avatars": avatars, "avatar": state.current(), "visible": state.settings.visible, "on_top": state.settings.on_top,
                "login": login::enabled(), "version": env!("CARGO_PKG_VERSION"), "error": state.error, "sessions": sessions, "asks": asks,
                "connected": plugin_installed(), "queue": state.chat.queue(),
            }})
        };
        ui::update(&data);
    }

    fn fail(&self, error: String) {
        log(&error);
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
                log(format!("排隊的話存不起來：{error}"));
            }
            (result, state.chat.busy())
        };
        self.send(Message::Busy(busy));
        self.show_state();
        result
    }

    /// 有話要送、對話卻沒在執行：叫醒它。正在 Claude 裡開著的不能叫，等它接上。
    fn flush(&self) {
        let waiting = self.ivars().state.borrow().chat.unreachable();
        if waiting.is_empty() {
            return;
        }
        let running = running();
        for session in waiting {
            let Some(conversation) = self.conversation(&session) else { continue };
            if running.contains(&session) {
                continue;
            }
            let known = self.known(running.clone());
            on_main(move |controller| controller.wake(conversation, known));
        }
    }

    /// 現在已經有的對話：清單上的，加上正在執行、不一定在清單上的。
    fn known(&self, mut running: HashSet<String>) -> HashSet<String> {
        running.extend(self.ivars().state.borrow().library.iter().map(|conversation| conversation.id.clone()));
        running
    }

    fn wake(&self, conversation: Conversation, known: HashSet<String>) {
        let Some(text) = self.chat(|chat| {
            let text = chat.take(&conversation.id)?;
            chat.starting(&conversation.id, &text, &conversation.title, &conversation.cwd, known);
            Some(text)
        }) else {
            return;
        };
        thread::spawn(move || {
            let result = claude::wake(&conversation, &text);
            on_main(move |controller| {
                controller.chat(|chat| match result {
                    Ok(()) => chat.launched(&conversation.id),
                    Err(error) => chat.could_not_start(&conversation.id, &error),
                });
            });
        });
    }

    fn act(&self, action: Action) {
        match action {
            Action::Say { session, text } => {
                self.chat(|chat| chat.say(&session, &text));
                self.flush();
            }
            Action::Cancel { id } => self.chat(|chat| chat.cancel(id)),
            Action::Again { id } => {
                self.chat(|chat| chat.again(id));
                self.flush();
            }
            Action::Retry { session } => {
                self.chat(|chat| chat.retry(&session));
                self.flush();
            }
            Action::Start { folder, text } => self.start(folder, text),
            Action::Browse => {
                self.show_state();
                browse();
            }
            Action::Reveal { session } => self.reveal(&session),
            Action::Answer { ask, answer } => self.chat(|chat| chat.answer(ask, &answer)),
            Action::Dismiss { ask } => {
                let ours = self.ivars().state.borrow().held.ids();
                if self.chat(|chat| chat.put_away(ask, &ours)) {
                    ui::update(&json!({"note": "這個對話只能在這裡回答，已經告訴 Claude 你先不回答。"}));
                }
            }
            Action::Avatar { id } => self.set_avatar(&id),
            Action::Visible { on } => self.set_visible(on),
            Action::OnTop { on } => self.set_on_top(on),
            Action::Login { on } => self.set_login(on),
            Action::Face { name } => self.send(Message::TryFace(name)),
            Action::Reload => self.reload(),
            Action::Log { text } => log(text),
            Action::Quit => self.end(),
        }
    }

    fn conversation(&self, id: &str) -> Option<Conversation> {
        self.ivars().state.borrow().library.iter().find(|conversation| conversation.id == id).cloned()
    }

    /// 開一個新對話；送不出去就告訴使用者，並把那句話還給他。
    fn start(&self, folder: PathBuf, text: String) {
        let known = self.known(running());
        let session = self.chat(|chat| chat.start(&text, &claude::name(&text), &folder, known));
        thread::spawn(move || {
            let result = claude::start(&folder, &text);
            on_main(move |controller| match result {
                Ok(()) => controller.chat(|chat| chat.launched(&session)),
                Err(error) => {
                    controller.chat(|chat| chat.could_not_start(&session, &error));
                    controller.give_back(&session, &error);
                }
            });
        });
    }

    /// 新對話沒有開成。輸入框放不回去的，那句話就留在排隊裡，在選分類的那一頁看得到。
    fn give_back(&self, session: &str, reason: &str) {
        ui::update(&json!({"note": reason}));
        let first = self.ivars().state.borrow().chat.queue().iter().find(|item| item.session == session).map(|item| item.text.clone());
        if let Some(text) = first {
            ui::update(&json!({"unsent": text}));
        }
    }

    /// 從 App 開始的對話真的動起來了。
    fn began(&self) {
        let Some(started) = self.chat(Chat::take_started) else { return };
        self.hold(|held, _| held.add(&started.id));
        {
            let state = self.ivars().state.borrow();
            if !state.library.iter().any(|conversation| conversation.id == started.id) {
                let used = SystemTime::now().duration_since(UNIX_EPOCH).map_or(0, |time| time.as_millis() as u64);
                let own = Own { id: started.id.clone(), title: started.title, folder: started.folder, used };
                if let Err(error) = library::remember(&state.folder, own) {
                    log(format!("記不下這個對話：{error}"));
                }
            }
        }
        if started.first.is_some() {
            ui::update(&json!({"started": started.id}));
        }
        browse();
    }

    /// 名單有變就存起來，重開之後才記得要放手。
    fn hold<T>(&self, work: impl FnOnce(&mut Held, &Chat) -> T) -> T {
        let mut state = self.ivars().state.borrow_mut();
        let State { folder, chat, held, .. } = &mut *state;
        let before = held.ids();
        let result = work(held, chat);
        let now = held.ids();
        if now != before
            && let Err(error) = store::save_held(folder, &now)
        {
            log(format!("背景的對話記不下來：{error}"));
        }
        result
    }

    /// 整理：送到一陣子的不再顯示，太久沒回報的讓使用者決定，不需要再佔著的背景對話就放手。
    fn tidy(&self) {
        if self.ivars().state.borrow_mut().chat.forget_delivered() {
            self.show_state();
        }
        let late = self.ivars().state.borrow().chat.late();
        for session in late {
            self.chat(|chat| chat.give_up(&session));
            if session.starts_with(NEW) {
                self.give_back(&session, "新對話等了一陣子還沒有開始，不確定剛才那句話有沒有送到。要不要再送一次，由你決定。");
            } else {
                self.hold(|held, _| held.add(&session)); // 沒認出來，但背景那一個可能真的開了，一樣要記得放手
            }
        }
        self.flush();
        let holding = !self.ivars().state.borrow().held.ids().is_empty();
        if !holding {
            return;
        }
        let running = library::running(&library::home());
        for id in self.hold(|held, chat| held.done(&running, |id| chat.working(id), Instant::now())) {
            thread::spawn(move || {
                claude::release(&id);
                browse();
            });
        }
    }

    fn reveal(&self, id: &str) {
        let Some(conversation) = self.conversation(id) else { return };
        let busy = {
            let state = self.ivars().state.borrow();
            state.held.has(id) && state.chat.working(id)
        };
        if busy {
            return ui::update(&json!({"note": "Claude 還在忙，等它說完再打開。"}));
        }
        let running = library::running(&library::home());
        let held = self.hold(|held, _| held.remove(id, &running));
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
            let ours = self.ivars().state.borrow().held.ids();
            self.chat(|chat| chat.conceal(&ours));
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
            let id = avatar.id.clone();
            self.mark(|loading| loading.begin(&id));
            self.change(|settings| settings.avatar = avatar.id.clone());
            self.send(Message::Load(Box::new(avatar)));
            // 照順序做的：輪到它，前面的就載入完了，成功或失敗都算
            self.send(Message::Report(Box::new(move |_| on_main(move |controller| controller.mark(|loading| loading.done(&id))))));
        }
    }

    /// 不是使用者選的，是 App 自己要載入：上次載入到一半就不見了的先不載入。
    fn wear(&self, id: &str) {
        let told = {
            let state = self.ivars().state.borrow();
            let stuck = state.avatars.iter().find(|avatar| avatar.id == id && state.loading.stuck() == Some(id));
            stuck.map(|avatar| Loading::told(&avatar.name))
        };
        match told {
            Some(told) => self.fail(told),
            None => self.set_avatar(id),
        }
    }

    /// 正在載入哪一個有變就存起來，載入到一半 App 不見了，下次打開才知道。
    fn mark(&self, work: impl FnOnce(&mut Loading)) {
        let mut state = self.ivars().state.borrow_mut();
        let before = state.loading.id().map(String::from);
        work(&mut state.loading);
        let now = state.loading.id();
        if now != before.as_deref()
            && let Err(error) = store::save_loading(&state.folder, now)
        {
            log(format!("正在載入的角色記不下來：{error}"));
        }
    }

    /// 重新讀角色資料夾；目前的角色不見了就換成第一個。
    fn reload(&self) {
        let (current, same) = {
            let mut state = self.ivars().state.borrow_mut();
            let fresh = store::avatars(&state.folder);
            let before = std::mem::replace(&mut state.avatars, fresh);
            for problem in store::problems(&state.avatars, &before) {
                log(problem);
            }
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
            Some(avatar) => self.wear(&avatar.id),
            None => self.show_state(),
        }
    }

    /// 設定檔被換成備份裡的：照著擺好，跟重新打開 App 一樣。
    fn restored(&self, login: bool) {
        let folder = self.ivars().state.borrow().folder.clone();
        let settings = Settings::load(&folder);
        self.ivars().state.borrow_mut().settings = settings.clone();
        self.ivars().panel.setFrameOrigin(placement(&settings, None, self.mtm()).origin);
        self.reload();
        self.wear(&settings.avatar); // 角色本來就在、只是沒在畫面上時，重新讀不會換過去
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
                add(&submenu, &avatar.name, Some(sel!(chooseAvatar:)), avatar.id == state.current(), index as isize);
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
                let (visible, ours) = {
                    let state = self.ivars().state.borrow();
                    (state.settings.visible, state.held.ids())
                };
                if !visible && ours.contains(&info.session) {
                    self.set_visible(true); // 在背景的對話沒有打開的畫面，把人物叫出來問
                }
                let _ = asked.send(self.chat(|chat| {
                    let id = chat.ask(info, answer, &ours);
                    if !visible {
                        chat.conceal(&ours);
                    }
                    id
                }));
            }
            Command::Withdraw(id) => self.chat(|chat| chat.dismiss(id)),
            Command::Avatar(id) => self.set_avatar(&id),
            Command::Show(visible) => self.set_visible(visible),
            Command::OnTop(on_top) => self.set_on_top(on_top),
            Command::Reload => self.reload(),
            Command::Restored(login) => self.restored(login),
            Command::Window(window) => ui::update(&json!({"open": window})),
            Command::Quit => self.end(),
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

/// 對話清單被要求重讀了幾次，還沒讀完的。
static BROWSING: AtomicUsize = AtomicUsize::new(0);

/// 讀對話清單要開很多檔案，不放在主執行緒。哪一條執行緒都能叫。同時只有一個在讀，不然舊的可能比新的晚讀完，蓋回去。
fn browse() {
    if BROWSING.fetch_add(1, Ordering::SeqCst) > 0 {
        return; // 正在讀的那一個讀完會再讀一次
    }
    thread::spawn(|| {
        catch_up(&BROWSING, || {
            let (all, archived) = library::read(&library::home(), &store::state_dir());
            on_main(move |controller| {
                ui::update(&json!({"library": all}));
                controller.ivars().state.borrow_mut().library = all;
                controller.chat(|chat| chat.shelve(&archived));
                controller.flush();
            });
        });
    });
}

/// 做到沒有人再要求為止。做的途中又來的不管幾次，再做一次就夠。
fn catch_up(asked: &AtomicUsize, mut work: impl FnMut()) {
    loop {
        let answering = asked.load(Ordering::SeqCst);
        work();
        if asked.fetch_sub(answering, Ordering::SeqCst) == answering {
            return;
        }
    }
}

/// 等人物停下來，再存它的位置。
fn save_when_settled() {
    thread::spawn(|| {
        thread::sleep(SETTLED);
        on_main(|controller| {
            let last = controller.ivars().state.borrow().moved;
            match last {
                Some(last) if last.elapsed() < SETTLED => save_when_settled(), // 還在動
                Some(_) => controller.save(),
                None => {} // 換了別的設定，一起存過了
            }
        });
    });
}

/// 正在執行的對話，不管是誰開的。
fn running() -> HashSet<String> {
    library::running(&library::home()).into_iter().map(|(id, _)| id).collect()
}

/// 「跟人物對話」打開了沒：Claude Code 靠這個連結載入外掛。
fn plugin_installed() -> bool {
    library::home().join(".claude/skills/assistant-arthur-desktop").exists()
}

fn describe(avatar: &Avatar) -> AvatarInfo {
    let faces = Faces::new(&avatar.profile).names().into_iter().map(String::from).collect();
    AvatarInfo { id: avatar.id.clone(), name: avatar.name.clone(), faces }
}

fn screens(mtm: MainThreadMarker) -> Vec<NSRect> {
    NSScreen::screens(mtm).iter().map(|screen| screen.frame()).collect()
}

/// 第一個看得見的位置：人物的中心點在某個螢幕上。
fn in_sight(places: [Option<NSPoint>; 2], size: NSSize, screens: &[NSRect]) -> Option<NSPoint> {
    places.into_iter().flatten().find(|place| {
        let (x, y) = (place.x + size.width / 2.0, place.y + size.height / 2.0);
        screens.iter().any(|screen| {
            (screen.origin.x..screen.origin.x + screen.size.width).contains(&x) && (screen.origin.y..screen.origin.y + screen.size.height).contains(&y)
        })
    })
}

/// 上次的位置還在某個螢幕上就用它，不然留在現在的地方（`now`）；都看不見才放在主螢幕右下角（例如拔掉外接螢幕之後）。
fn placement(settings: &Settings, now: Option<NSPoint>, mtm: MainThreadMarker) -> NSRect {
    let size = NSSize::new(settings.width, settings.width * HEIGHT_RATIO);
    let saved = settings.position.map(|[x, y]| NSPoint::new(x, y));
    if let Some(point) = in_sight([saved, now], size, &screens(mtm)) {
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
        NSPanel::alloc(mtm), placement(settings, None, mtm), style, NSBackingStoreType::Buffered, false,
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
        on_main(|controller| controller.moved());
    });
    let screens = RcBlock::new(|_: std::ptr::NonNull<NSNotification>| {
        on_main(Controller::screens_changed);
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
        center.addObserverForName_object_queue_usingBlock(Some(NSApplicationDidChangeScreenParametersNotification), None, None, &screens);
        center.addObserverForName_object_queue_usingBlock(Some(NSWindowDidChangeOcclusionStateNotification), Some(window), None, &occlusion);
    }
}

/// 正常結束，包括登出：載入到一半的不算出錯。馬上就要結束了，不能用 `on_main` 排到後面。
fn watch_ending() {
    let ending = RcBlock::new(|_: std::ptr::NonNull<NSNotification>| {
        let controller = CONTROLLER.with(|slot| slot.borrow().clone());
        if let Some(controller) = controller {
            controller.mark(Loading::end);
        }
    });
    let center = NSNotificationCenter::defaultCenter();
    unsafe {
        center.addObserverForName_object_queue_usingBlock(Some(NSApplicationWillTerminateNotification), None, None, &ending);
    }
}

pub fn run() {
    let usual = std::panic::take_hook();
    std::panic::set_hook(Box::new(move |panic| {
        usual(panic);
        if let Some(place) = panic.location() {
            log(format!("程式出錯：{place}")); // 不寫錯誤的內容，裡面可能有使用者說的話
        }
    }));
    let mtm = MainThreadMarker::new().expect("要從主執行緒啟動");
    let folder = store::state_dir();
    let app = NSApplication::sharedApplication(mtm);
    // 啟動時不能成為前景：直接用 Accessory 啟動會搶走正在打字的視窗，所以等啟動完成再換過去
    app.setActivationPolicy(NSApplicationActivationPolicy::Prohibited);

    let unheard = control::listen(&folder, |command| on_main(move |controller| controller.handle(command))).err();
    if unheard.as_ref().is_some_and(|error| error.kind() == std::io::ErrorKind::AddrInUse) {
        eprintln!("已經在執行了。");
        std::process::exit(0);
    }

    let settings = Settings::load(&folder);
    let Some(metal) = render::device() else {
        log("這台電腦沒有可用的 Metal 顯示晶片。");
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
    let held = Held::restore(store::load_held(&folder), Instant::now());
    let loading = Loading::new(store::load_loading(&folder));
    let state = State {
        folder, settings, moved: None, screens: screens(mtm), rearranged: None, avatars: Vec::new(), render, on_screen: true, error: None, chat,
        library: Vec::new(), held, loading,
    };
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
    watch_ending();
    controller.reload();
    controller.show_state();
    let left = controller.ivars().state.borrow().chat.queue().len();
    if left > 0 {
        ui::update(&json!({"note": format!("上次有 {left} 句話還沒送出去，停在原本的對話裡，要不要送由你決定。")}));
    }
    if let Some(error) = unheard {
        controller.fail(format!("其他程式連不進來，不會說話：{error}")); // 等角色載入之後才放，載入時會清掉之前的錯誤
    }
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

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn being_asked_again_while_working_means_doing_it_once_more() {
        let asked = AtomicUsize::new(1);
        let mut rounds = 0;
        catch_up(&asked, || {
            rounds += 1;
            if rounds == 1 {
                asked.fetch_add(3, Ordering::SeqCst); // 第一次還沒做完，又來了三次
            }
        });
        assert_eq!((rounds, asked.load(Ordering::SeqCst)), (2, 0));
    }

    #[test]
    fn the_character_stays_where_it_can_be_seen_and_goes_back_when_the_screen_returns() {
        let screen = |x, y, width, height| NSRect::new(NSPoint::new(x, y), NSSize::new(width, height));
        let (main, external) = (screen(0.0, 0.0, 1440.0, 900.0), screen(1440.0, 0.0, 1920.0, 1080.0));
        let (size, saved, moved) = (NSSize::new(250.0, 330.0), NSPoint::new(3000.0, 60.0), NSPoint::new(1170.0, 60.0));
        let place = |saved, now, screens: &[NSRect]| in_sight([saved, now], size, screens);
        assert_eq!(place(Some(saved), Some(saved), &[main, external]), Some(saved));
        assert_eq!(place(Some(saved), Some(saved), &[main]), None); // 外接螢幕拔掉了，留在原地就看不見
        assert_eq!(place(Some(saved), Some(moved), &[main]), Some(moved)); // 系統搬過了，不再動它
        assert_eq!(place(Some(saved), Some(moved), &[main, external]), Some(saved)); // 接回去了
        assert_eq!(place(None, Some(moved), &[main]), Some(moved)); // 沒有拖過的，看得見就不動
        assert_eq!(place(None, None, &[main]), None);
        assert_eq!(place(Some(moved), Some(moved), &[]), None);
    }
}

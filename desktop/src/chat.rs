//! 目前連著的對話，以及正在等使用者回答的問題。
//!
//! 送出的話和回答都只從這裡發出，呼叫的人只有視窗上的按鈕。

use crate::protocol::{AskInfo, Prompt, SessionEvent, SessionInfo, WorkState};
use serde::{Deserialize, Serialize};
use serde_json::{Value, json};
use std::collections::{BTreeMap, HashMap, HashSet};
use std::path::{Path, PathBuf};
use std::sync::mpsc::Sender;
use std::time::{Duration, Instant, SystemTime, UNIX_EPOCH};

/// 送達的留在清單上這麼久，讓使用者看得到真的送到了。
const SHOW_DELIVERED: Duration = Duration::from_secs(5 * 60);
/// 比對「剛送出的話」時只看開頭這麼多字，太長的內容不用整份傳來傳去。
const COMPARE: usize = 2000;
/// `claude` 指令做完之後這麼久還沒認出來，就是不確定有沒有送到。
const RECOGNISE: Duration = Duration::from_secs(2 * 60);
/// 指令自己一直沒做完的，等久一點。
const STUCK: Duration = Duration::from_secs(10 * 60);
/// 一輪最多當成在忙這麼久：被中斷的那一輪不會有「做完」的消息。
const LONGEST_TURN: Duration = Duration::from_secs(2 * 3600);
/// 新對話的編號由 Claude Code 決定，認出來之前 `session` 先用這個開頭的代號。
pub const NEW: &str = "new-";

struct Session {
    connection: u64,
    info: SessionInfo,
    status: String,
    used: u64,
    send: Sender<String>,
}

#[derive(Debug, Clone, Copy, PartialEq, Default, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum Delivery {
    #[default]
    Waiting,
    Sending,
    Delivered,
    /// 不知道有沒有送到，或不知道還要不要送。不會自己送，也不擋後面的話，等使用者決定。
    Unsure,
}

/// 使用者說的一句話。確定進到對話裡之前都留著，App 重開也不會不見。
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct Queued {
    pub id: u64,
    pub session: String,
    pub text: String,
    #[serde(default)]
    pub state: Delivery,
    /// 送不進去的原因；有原因的先停著，等情況變了再送。
    #[serde(default)]
    pub problem: String,
    #[serde(skip)]
    delivered: Option<Instant>,
}

struct Ask {
    id: u64,
    info: AskInfo,
    answer: Sender<Value>,
}

/// 剛從 App 開始（或叫醒）的對話。
#[derive(Debug, Clone, PartialEq)]
pub struct Started {
    pub id: String,
    pub title: String,
    pub folder: PathBuf,
    /// 新對話的第一句話；叫醒的是 `None`。
    pub first: Option<String>,
}

/// 剛叫醒或剛從 App 開的對話，還沒認出來。
struct Fresh {
    /// 叫醒的那一個，或新對話先用的代號。
    session: String,
    text: String,
    title: String,
    folder: PathBuf,
    /// 那時候已經有的對話。
    known: HashSet<String>,
    due: Instant,
}

/// 使用者按下的回答。
#[derive(Debug, Clone, Deserialize)]
pub struct Answer {
    pub allow: bool,
    /// 選擇題：題目 → 選的答案。
    #[serde(default)]
    pub answers: BTreeMap<String, String>,
    #[serde(default)]
    pub message: String,
}

#[derive(Default)]
pub struct Chat {
    sessions: Vec<Session>,
    asks: Vec<Ask>,
    queue: Vec<Queued>,
    fresh: Vec<Fresh>,
    /// 剛認出來、還沒處理的那一個。
    started: Option<Started>,
    /// 正在處理的這一輪是從 App 問的，以及什麼時候開始。
    mine: HashMap<String, Instant>,
    clock: u64,
}

impl Chat {
    fn tick(&mut self) -> u64 {
        self.clock += 1;
        self.clock
    }

    pub fn open(&mut self, connection: u64, info: SessionInfo, send: Sender<String>) {
        let used = self.tick();
        self.sessions.retain(|session| session.info.session != info.session); // 同一個對話重新連進來
        self.retry(&info.session);
        // 對方馬上會說自己忙不忙，知道之前先不送
        self.sessions.push(Session { connection, info, status: String::new(), used, send });
    }

    pub fn close(&mut self, connection: u64) {
        if let Some(at) = self.sessions.iter().position(|session| session.connection == connection) {
            let id = self.sessions.remove(at).info.session;
            // 叫醒時說的那句跟著指令過去了，不是走這條線：再送會變成兩次
            if self.fresh.iter().all(|one| one.session != id) {
                self.put_back(&id, "");
            }
        }
    }

    /// 收到對話的消息。
    pub fn event(&mut self, connection: u64, event: SessionEvent) {
        let used = self.tick();
        let Some(session) = self.sessions.iter_mut().find(|session| session.connection == connection) else { return };
        let id = session.info.session.clone();
        match event {
            SessionEvent::Title { title } => session.info.title = title,
            SessionEvent::State { status } => {
                let answered = session.status == "waiting" && status != "waiting";
                let finished = session.status != "idle" && status == "idle";
                if status == "busy" {
                    session.used = used;
                }
                session.status = status;
                if answered {
                    self.asks.retain(|ask| ask.info.session != id); // 已經在 Claude 的視窗回答了
                }
                if finished {
                    self.retry(&id); // 又做完一輪，之前送不進去的現在可能可以了
                }
            }
            SessionEvent::Sent { error: Some(error), .. } => self.put_back(&id, &explain(&error)),
            SessionEvent::Sent { .. } => self.arrived(&id, Delivery::Sending),
        }
    }

    // ---- 排隊 ----

    fn next(&self) -> u64 {
        let now = SystemTime::now().duration_since(UNIX_EPOCH).map_or(0, |time| time.as_millis() as u64);
        self.queue.iter().map(|item| item.id + 1).max().unwrap_or(0).max(now)
    }

    /// 使用者在 App 裡對某個對話說話：先排進去，能送的時候才送。
    pub fn say(&mut self, session: &str, text: &str) {
        let id = self.next();
        let (session, text) = (session.to_string(), text.trim().to_string());
        self.queue.push(Queued { id, session, text, state: Delivery::Waiting, problem: String::new(), delivered: None });
    }

    /// 開新對話：第一句話也先留著，確定開始了才算送到。回傳先用的代號。
    pub fn start(&mut self, text: &str, title: &str, folder: &Path, known: HashSet<String>) -> String {
        let session = format!("{NEW}{}", self.next());
        self.say(&session, text);
        let text = self.take(&session).unwrap_or_default();
        self.starting(&session, &text, title, folder, known);
        session
    }

    /// 還沒送出去的、不確定有沒有送到的，使用者可以不送了。
    pub fn cancel(&mut self, id: u64) {
        self.queue.retain(|item| item.id != id || !matches!(item.state, Delivery::Waiting | Delivery::Unsure));
    }

    /// 不確定的那一句，使用者說再送一次。
    pub fn again(&mut self, id: u64) {
        for item in self.queue.iter_mut().filter(|item| item.id == id && item.state == Delivery::Unsure) {
            item.state = Delivery::Waiting;
            item.problem.clear();
        }
    }

    /// 對話封存了，還沒送的就停著：之後取消封存，過時的話才不會自己送出去。
    pub fn shelve(&mut self, archived: &HashSet<String>) {
        let Self { sessions, queue, .. } = self;
        for item in queue.iter_mut().filter(|item| item.state == Delivery::Waiting && archived.contains(&item.session)) {
            if sessions.iter().all(|session| session.info.session != item.session) {
                item.state = Delivery::Unsure;
                item.problem = "這個對話封存過，這句先停著沒有送".into();
            }
        }
    }

    /// 上次關掉 App 時還沒送到的。一律停著等使用者決定，不自己送：送出去的會當成使用者親口說的，
    /// 而檔案裡的內容別的程式也寫得進去，只有他現在按下去的才算數。
    pub fn restore(&mut self, queue: Vec<Queued>) {
        self.queue = queue.into_iter().filter(|item| item.state != Delivery::Delivered).collect();
        for item in &mut self.queue {
            if item.state == Delivery::Waiting {
                item.problem = "App 重開過，這句還沒有送".into();
            }
            item.state = Delivery::Unsure;
        }
    }

    /// 要存起來的：還沒確定送到的。跟著 `claude` 指令過去的，重開之後就認不出來了，存成不確定：自己再送一次會變成兩次。
    pub fn unsent(&self) -> Vec<Queued> {
        let mut unsent: Vec<Queued> = self.queue.iter().filter(|item| item.state != Delivery::Delivered).cloned().collect();
        for item in unsent.iter_mut().filter(|item| item.state == Delivery::Sending) {
            if self.fresh.iter().any(|one| one.session == item.session) {
                item.state = Delivery::Unsure;
            }
        }
        unsent
    }

    pub fn retry(&mut self, session: &str) {
        for item in self.queue.iter_mut().filter(|item| item.session == session && item.state == Delivery::Waiting) {
            item.problem.clear();
        }
    }

    /// 把某個對話正在排隊的合成一段，標成正在送。同一時間只送一批，才知道哪些真的到了。
    pub fn take(&mut self, session: &str) -> Option<String> {
        let busy = self.queue.iter().any(|item| item.session == session && item.state == Delivery::Sending);
        let mut texts = Vec::new();
        for item in self.queue.iter_mut().filter(|item| !busy && item.session == session && item.state == Delivery::Waiting && item.problem.is_empty()) {
            item.state = Delivery::Sending;
            texts.push(item.text.clone());
        }
        (!texts.is_empty()).then(|| texts.join("\n\n"))
    }

    /// 送給有空的對話。
    pub fn pump(&mut self) {
        let free: Vec<(String, Sender<String>)> =
            self.sessions.iter().filter(|session| session.status == "idle").map(|session| (session.info.session.clone(), session.send.clone())).collect();
        for (session, send) in free {
            let Some(prompt) = self.take(&session) else { continue };
            let line = serde_json::to_string(&Prompt { id: self.tick(), prompt }).unwrap_or_default();
            if send.send(line).is_err() {
                self.put_back(&session, "");
            }
        }
    }

    /// 有話要送、卻沒有接上的對話；要另外叫醒。
    pub fn unreachable(&self) -> Vec<String> {
        let mut found: Vec<String> = Vec::new();
        for item in self.queue.iter().filter(|item| item.state == Delivery::Waiting && item.problem.is_empty()) {
            if self.status(&item.session).is_none() && !found.contains(&item.session) {
                found.push(item.session.clone());
            }
        }
        found
    }

    pub fn put_back(&mut self, session: &str, problem: &str) {
        for item in self.queue.iter_mut().filter(|item| item.session == session && item.state == Delivery::Sending) {
            item.state = Delivery::Waiting;
            item.problem = problem.into();
        }
    }

    fn arrived(&mut self, session: &str, before: Delivery) {
        for item in self.queue.iter_mut().filter(|item| item.session == session && item.state == before) {
            item.state = Delivery::Delivered;
            item.problem.clear();
            item.delivered = Some(Instant::now());
        }
    }

    /// 某個對話正在送（或不確定）的那一批，合起來的樣子。
    fn together(&self, session: &str, state: Delivery) -> Option<String> {
        let texts: Vec<&str> = self.queue.iter().filter(|item| item.session == session && item.state == state).map(|item| item.text.as_str()).collect();
        (!texts.is_empty()).then(|| opening(&texts.join("\n\n")))
    }

    /// 送到一陣子的就不用再顯示；回傳有沒有變。
    pub fn forget_delivered(&mut self) -> bool {
        let before = self.queue.len();
        self.queue.retain(|item| item.delivered.is_none_or(|time| time.elapsed() < SHOW_DELIVERED));
        self.queue.len() != before
    }

    pub fn busy(&self) -> bool {
        self.sessions.iter().any(|session| session.status == "busy")
    }

    /// 要用 `claude` 指令叫醒對話或開新對話了，第一句話是 `text`。
    pub fn starting(&mut self, session: &str, text: &str, title: &str, folder: &Path, known: HashSet<String>) {
        let due = Instant::now() + STUCK;
        self.fresh.push(Fresh { session: session.into(), text: text.into(), title: title.into(), folder: folder.into(), known, due });
    }

    /// 指令做完了：接下來等對話自己回報收到這句話。
    pub fn launched(&mut self, session: &str) {
        if let Some(one) = self.fresh.iter_mut().find(|one| one.session == session) {
            one.due = Instant::now() + RECOGNISE;
        }
    }

    /// 指令說沒有成功，所以確定沒送到。
    pub fn could_not_start(&mut self, session: &str, problem: &str) {
        let before = self.fresh.len();
        self.fresh.retain(|one| one.session != session);
        if self.fresh.len() != before {
            self.put_back(session, problem);
        }
    }

    /// 等太久、還沒認出來的對話。
    pub fn late(&self) -> Vec<String> {
        self.fresh.iter().filter(|one| one.due <= Instant::now()).map(|one| one.session.clone()).collect()
    }

    /// 不再等它回報：那句話變成不確定有沒有送到。
    pub fn give_up(&mut self, session: &str) {
        self.fresh.retain(|one| one.session != session);
        for item in self.queue.iter_mut().filter(|item| item.session == session && item.state == Delivery::Sending) {
            item.state = Delivery::Unsure;
        }
    }

    /// 還在忙。沒接上的不會說自己忙不忙，只知道從 App 問的那一輪做完了沒。
    pub fn working(&self, id: &str) -> bool {
        match self.status(id) {
            Some(status) => status != "idle",
            None => self.mine.get(id).is_some_and(|since| since.elapsed() < LONGEST_TURN),
        }
    }

    /// 對話開始或結束一輪；回傳這一輪是不是從 App 問的。
    pub fn work(&mut self, id: &str, state: WorkState, prompt: Option<&str>) -> bool {
        if state != WorkState::Thinking {
            self.asks.retain(|ask| ask.info.session != id);
            return self.mine.remove(id).is_some();
        }
        let words = prompt.map(opening);
        let same = |one: &Fresh| Some(opening(&one.text)) == words;
        // 編號相同的優先。編號對不上的只剩新對話，和叫醒時另外開的副本：那時候還沒有的對話才可能是，早就有的是別人剛好說了同一句
        let found = self.fresh.iter().position(|one| one.session == id && same(one));
        if let Some(at) = found.or_else(|| self.fresh.iter().position(|one| !one.known.contains(id) && same(one))) {
            let one = self.fresh.remove(at);
            self.queue.iter_mut().filter(|item| item.session == one.session).for_each(|item| item.session = id.into()); // 排著的話跟著換過去
            self.arrived(id, Delivery::Sending);
            let first = one.session.starts_with(NEW).then_some(one.text);
            self.started = Some(Started { id: id.into(), title: one.title, folder: one.folder, first });
            self.mine.insert(id.into(), Instant::now());
            return true;
        }
        // 不確定的，晚一點才收到也算送到
        for before in [Delivery::Sending, Delivery::Unsure] {
            if words.is_some() && self.together(id, before) == words {
                self.arrived(id, before);
                self.mine.insert(id.into(), Instant::now());
                return true;
            }
        }
        self.mine.remove(id);
        false
    }

    /// `ours` 是 App 在背景開的對話。其他沒有人在看的對話不問，不要讓它等。
    pub fn ask(&mut self, info: AskInfo, answer: Sender<Value>, ours: &[String]) -> u64 {
        let id = self.tick();
        if !info.unattended || ours.contains(&info.session) {
            self.asks.push(Ask { id, info, answer });
        }
        id
    }

    /// 不回答就收起來；Claude 的視窗仍然可以回答。
    pub fn dismiss(&mut self, id: u64) {
        self.asks.retain(|ask| ask.id != id);
    }

    /// 使用者按了收起來。App 在背景開的對話（`ours`）沒有別的畫面可以回答，不回答會一直等下去，所以告訴 Claude 先不回答；這時回傳 `true`。
    pub fn put_away(&mut self, id: u64, ours: &[String]) -> bool {
        let only_here = self.asks.iter().any(|ask| ask.id == id && ours.contains(&ask.info.session));
        if only_here {
            self.answer(id, &Answer { allow: false, answers: Default::default(), message: "使用者先不回答。".into() });
        } else {
            self.dismiss(id);
        }
        only_here
    }

    /// 人物隱藏時，沒有人看得到這裡的問題：不回答就收起來，讓 Claude 自己的畫面去問。`ours` 是 App 在背景開的對話，沒有打開的畫面，要留著。
    pub fn conceal(&mut self, ours: &[String]) {
        self.asks.retain(|ask| ours.contains(&ask.info.session));
    }

    pub fn answer(&mut self, id: u64, answer: &Answer) {
        if let Some(at) = self.asks.iter().position(|ask| ask.id == id) {
            let ask = self.asks.remove(at);
            let _ = ask.answer.send(decision(&ask.info, answer));
        }
    }

    pub fn take_started(&mut self) -> Option<Started> {
        self.started.take()
    }

    /// 目前的狀態；沒有接上就是 `None`。
    pub fn status(&self, id: &str) -> Option<&str> {
        self.sessions.iter().find(|session| session.info.session == id).map(|session| session.status.as_str())
    }

    pub fn counts(&self) -> (usize, usize) {
        (self.sessions.len(), self.asks.len())
    }

    pub fn queue(&self) -> &[Queued] {
        &self.queue
    }

    /// 給視窗顯示的內容；最近用過的對話排前面。
    pub fn view(&self) -> (Value, Value) {
        let mut sessions: Vec<&Session> = self.sessions.iter().collect();
        sessions.sort_by_key(|session| std::cmp::Reverse(session.used));
        let name = |id: &str| self.sessions.iter().find(|session| session.info.session == id).map(|session| session.info.title.clone());
        (
            sessions
                .iter()
                .map(|session| {
                    json!({"id": session.info.session, "title": session.info.title, "cwd": session.info.cwd,
                           "folder": folder(&session.info.cwd), "status": session.status})
                })
                .collect(),
            self.asks
                .iter()
                .map(|ask| {
                    let (kind, questions) = match ask.info.tool.as_str() {
                        "AskUserQuestion" if readable(&ask.info) => ("question", ask.info.input["questions"].clone()),
                        "ExitPlanMode" => ("plan", Value::Null),
                        _ => ("permission", Value::Null),
                    };
                    let detail = detail(&ask.info);
                    json!({"id": ask.id, "kind": kind, "tool": ask.info.tool, "detail": gaps(&if kind == "permission" { reveal(&detail) } else { detail }),
                           "note": gaps(&reveal(note(&ask.info).unwrap_or_default())), "questions": questions,
                           "title": name(&ask.info.session).unwrap_or_default(), "folder": folder(&ask.info.cwd)})
                })
                .collect(),
        )
    }
}

/// 送不進去的原因，說成使用者看得懂的話。
fn explain(error: &str) -> String {
    if error.contains("stopped") {
        "你在 Claude 按過停止，要先在那裡打一句話，這句才送得進去".into()
    } else {
        format!("還沒送進去：{error}")
    }
}

fn opening(text: &str) -> String {
    // 對方經過的程式可能把換行換成另一種寫法，比對時一律當成同一種
    text.replace("\r\n", "\n").replace('\r', "\n").trim().chars().take(COMPARE).collect()
}

fn folder(cwd: &str) -> String {
    Path::new(cwd).file_name().map_or_else(|| cwd.to_string(), |name| name.to_string_lossy().into_owned())
}

/// 畫面能不能把問題照選擇題顯示。欄位要跟 ui/App.swift 的 `Question` 一致：那邊解不開時，整次更新都會被丟掉。
fn readable(ask: &AskInfo) -> bool {
    #[derive(Deserialize)]
    #[allow(dead_code)] // 只檢查格式
    struct Choice {
        label: String,
        description: Option<String>,
    }
    #[derive(Deserialize)]
    #[allow(dead_code)]
    struct Question {
        question: String,
        header: Option<String>,
        options: Option<Vec<Choice>>,
        #[serde(rename = "multiSelect")]
        multi_select: Option<bool>,
    }
    Vec::<Question>::deserialize(&ask.input["questions"]).is_ok_and(|list| !list.is_empty() && list.iter().all(|item| !item.question.trim().is_empty()))
}

/// 看不見的字元（零寬、改變方向、控制字元）換成看得見的記號：不然畫面上看起來一樣，實際執行的卻不同。
/// 換行、縮排，和選表情符號樣子的 U+FE0E、U+FE0F 不算。計畫不用換：不會直接執行，有些表情符號又是靠看不見的字元接起來的。
/// full_restore.py 的 _UNSEEN 是同一組規則，要一起改。
fn reveal(text: &str) -> String {
    let mut shown = String::with_capacity(text.len());
    let (mut before, mut letters) = ('\0', text.chars().peekable());
    while let Some(letter) = letters.next() {
        // 選樣子的只會在表情符號後面，或 1️⃣ 這種的中間；接在別的字後面就看不見
        let style = matches!(letter, '\u{fe0e}' | '\u{fe0f}')
            && (matches!(before, '\u{203c}'..='\u{303d}' | '\u{1f000}'..='\u{1faff}') || letters.peek() == Some(&'\u{20e3}'));
        match u32::from(letter) {
            code @ (0..=0x08 | 0x0B | 0x0C | 0x0E..=0x1F | 0x7F..=0x9F | 0xAD | 0x34F | 0x61C | 0x115F | 0x1160 | 0x17B4 | 0x17B5 | 0x180B..=0x180F
            | 0x200B..=0x200F | 0x2028..=0x202E | 0x2060..=0x206F | 0x3164 | 0xFE00..=0xFE0F | 0xFEFF | 0xFFA0 | 0xFFF0..=0xFFFB
            | 0x1BCA0..=0x1BCA3 | 0x1D173..=0x1D17A | 0xE0000..=0xE0FFF) if !style => shown.push_str(&format!("〔U+{code:04X}〕")),
            _ => shown.push(letter),
        }
        before = letter;
    }
    shown
}

/// 一大段空白寫成看得見的記號：窄窄的畫面上只剩一片空白，看不出後面還有內容。
/// 段落之間空一兩行、縮排和對齊用的空格很平常，不換。
fn gaps(text: &str) -> String {
    const LINES: usize = 3;
    const SPACES: usize = 40;
    // 點字的空白不算空白字元，看起來卻一樣
    let blank = |letter: char| letter.is_whitespace() || letter == '\u{2800}';
    let within = |line: &str| {
        let (mut shown, mut run) = (String::with_capacity(line.len()), String::new());
        for letter in line.chars().map(Some).chain([None]) {
            if let Some(letter) = letter.filter(|letter| blank(*letter)) {
                run.push(letter);
                continue;
            }
            match run.chars().count() {
                count @ SPACES.. => shown.push_str(&format!("〔這裡有 {count} 個空白〕")),
                _ => shown.push_str(&run),
            }
            run.clear();
            shown.extend(letter);
        }
        shown
    };
    let text = text.replace("\r\n", "\n").replace('\r', "\n");
    let lines: Vec<&str> = text.split('\n').collect();
    let same = |one: &&str, other: &&str| one.chars().all(blank) && other.chars().all(blank);
    let shown: Vec<String> = lines
        .chunk_by(same)
        .flat_map(|part| match part.len() {
            count @ LINES.. => vec![format!("〔這裡空了 {count} 行〕")],
            _ => part.iter().map(|line| within(line)).collect(),
        })
        .collect();
    shown.join("\n")
}

/// 指令旁邊的說明。它不會執行，所以跟指令分開放：接成一段的話，指令裡也能寫一段假的說明。整份列出來時已經在裡面，是 `None`。
fn note(ask: &AskInfo) -> Option<&str> {
    let input = ask.input.as_object().filter(|input| matches!(ask.tool.as_str(), "Bash" | "PowerShell") && input.len() == 2)?;
    input.get("command").filter(|command| command.is_string()).and(input.get("description"))?.as_str()
}

/// 要使用者允許的內容，一字不漏：看不到全部就不能算是同意。
fn detail(ask: &AskInfo) -> String {
    let everything = |input: &Value| serde_json::to_string_pretty(input).unwrap_or_default();
    let known: &[&str] = match ask.tool.as_str() {
        "AskUserQuestion" if readable(ask) => return String::new(),
        "ExitPlanMode" => &["plan"],
        "Bash" | "PowerShell" => &["command"],
        "Write" => &["file_path", "content"],
        _ => &[],
    };
    let Some(input) = ask.input.as_object() else { return everything(&ask.input) };
    // 欄位不是文字就沒辦法照原樣顯示，整份列出來
    if known.is_empty() || known.iter().any(|key| input.get(*key).is_some_and(|value| !value.is_string())) {
        return everything(&ask.input);
    }
    let mut parts: Vec<String> = known.iter().filter_map(|key| input.get(*key)?.as_str()).filter(|part| !part.is_empty()).map(str::to_string).collect();
    let mut others = input.clone();
    others.retain(|key, _| !known.contains(&key.as_str()));
    if note(ask).is_some() {
        others.remove("description");
    }
    if ask.tool == "ExitPlanMode" {
        // 計畫照原樣顯示才好讀，其他會一起被允許的接在後面。計畫存在哪個檔案是 Claude Code 自己加的，內容就是上面的計畫
        if !parts.is_empty() {
            others.remove("planFilePath");
        }
        if !others.is_empty() {
            parts.push(everything(&Value::Object(others)));
        }
    } else if !others.is_empty() {
        return everything(&ask.input);
    }
    parts.join("\n\n")
}

/// Claude Code 的 `PermissionRequest` hook 要的回覆格式。
fn decision(ask: &AskInfo, answer: &Answer) -> Value {
    let mut decision = json!({"behavior": if answer.allow { "allow" } else { "deny" }});
    if !answer.allow {
        let message = if answer.message.trim().is_empty() { "使用者拒絕了。" } else { answer.message.trim() };
        decision["message"] = json!(message);
    } else if matches!(ask.tool.as_str(), "AskUserQuestion" | "ExitPlanMode") {
        // 這兩種一定要把原本的內容帶回去，才算是使用者本人回答的
        let mut input = ask.input.clone();
        if ask.tool == "AskUserQuestion" && readable(ask) {
            input["answers"] = json!(answer.answers);
        }
        decision["updatedInput"] = input;
    }
    json!({"hookSpecificOutput": {"hookEventName": "PermissionRequest", "decision": decision}})
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::sync::mpsc::channel;

    fn info(id: &str) -> SessionInfo {
        SessionInfo { session: id.into(), cwd: format!("/code/{id}"), title: format!("標題 {id}") }
    }

    fn ask(tool: &str, input: Value) -> AskInfo {
        AskInfo { session: "a".into(), cwd: "/code/a".into(), tool: tool.into(), input, unattended: false }
    }

    fn status(chat: &mut Chat, connection: u64, status: &str) {
        chat.event(connection, SessionEvent::State { status: status.into() });
        chat.pump();
    }

    fn states(chat: &Chat) -> Vec<Delivery> {
        chat.queue().iter().map(|item| item.state).collect()
    }

    fn set(ids: &[&str]) -> HashSet<String> {
        ids.iter().map(|id| id.to_string()).collect()
    }

    /// 從 App 叫醒一個休息中的對話。`known` 是那時候已經有的其他對話。
    fn wake(chat: &mut Chat, session: &str, known: &[&str]) {
        let text = chat.take(session).unwrap();
        let mut known = set(known);
        known.insert(session.into());
        chat.starting(session, &text, "", Path::new("/a"), known);
    }

    /// 存起來再讀回來，跟重開 App 一樣。
    fn saved(chat: &Chat) -> Vec<Queued> {
        serde_json::from_str(&serde_json::to_string(&chat.unsent()).unwrap()).unwrap()
    }

    #[test]
    fn questions_it_cannot_read_are_listed_whole_instead_of_hidden() {
        for input in [json!({"questions": [{"title": "選哪個"}]}), json!({"questions": []}), json!({"questions": "選哪個"}), json!({}), json!(["選哪個"]),
            json!({"questions": [{"question": "選哪個", "options": ["甲"]}]}), json!({"questions": [{"question": " "}]})] {
            let mut chat = Chat::default();
            let info = ask("AskUserQuestion", input.clone());
            chat.ask(info.clone(), channel().0, &[]);
            let shown = &chat.view().1[0];
            assert_eq!((&shown["kind"], &shown["questions"]), (&json!("permission"), &Value::Null), "{input}");
            assert_eq!(shown["detail"], json!(serde_json::to_string_pretty(&input).unwrap()));
            let answer = Answer { allow: true, answers: BTreeMap::new(), message: String::new() };
            assert_eq!(decision(&info, &answer)["hookSpecificOutput"]["decision"]["updatedInput"], input);
        }
        let mut chat = Chat::default();
        chat.ask(ask("AskUserQuestion", json!({"questions": [{"question": "選哪個", "header": null, "options": [{"label": "甲"}]}]})), channel().0, &[]);
        assert_eq!(chat.view().1[0]["kind"], "question");
    }

    #[test]
    fn what_is_said_while_busy_waits_and_then_arrives_together() {
        let mut chat = Chat::default();
        let (send, sent) = channel();
        chat.open(1, info("a"), send);
        status(&mut chat, 1, "busy");
        chat.say("a", "  第一句\n");
        chat.say("a", "第二句");
        chat.pump();
        assert!(sent.try_recv().is_err());
        assert_eq!(chat.unsent().len(), 2);
        assert!(!chat.work("a", WorkState::Done, None)); // 這一輪不是從這裡問的
        status(&mut chat, 1, "idle");
        assert!(sent.recv().unwrap().contains(r"第一句\n\n第二句"));
        chat.say("a", "第三句"); // 前一批還沒確定送到，先等著
        chat.pump();
        assert!(sent.try_recv().is_err());
        assert!(chat.work("a", WorkState::Thinking, Some("第一句\r\n\r\n第二句"))); // 換行的寫法不同也認得
        assert_eq!(states(&chat), [Delivery::Delivered, Delivery::Delivered, Delivery::Waiting]);
        assert!(chat.work("a", WorkState::Done, None));
        // 接著在 Claude 裡直接打的
        assert!(!chat.work("a", WorkState::Thinking, Some("第一句\n\n第二句")));
    }

    #[test]
    fn nothing_is_lost_when_the_connection_or_the_app_goes_away() {
        let mut chat = Chat::default();
        let (send, _sent) = channel();
        chat.open(1, info("a"), send.clone());
        chat.say("a", "一句話");
        status(&mut chat, 1, "idle");
        assert_eq!(states(&chat), [Delivery::Sending]);
        chat.close(1);
        assert_eq!((states(&chat), chat.unreachable()), (vec![Delivery::Waiting], vec!["a".to_string()]));
        chat.open(2, info("a"), send.clone());
        assert_eq!(states(&chat), [Delivery::Waiting]); // 還不知道對方忙不忙
        chat.close(2);

        // 重開 App：留著，但是不自己送，也不自己叫醒對話。使用者按了才送
        let mut later = Chat::default();
        later.restore(saved(&chat));
        assert_eq!((states(&later), later.queue()[0].problem.as_str()), (vec![Delivery::Unsure], "App 重開過，這句還沒有送"));
        assert!(later.unreachable().is_empty());
        later.open(2, info("a"), send);
        status(&mut later, 2, "idle");
        assert_eq!(states(&later), [Delivery::Unsure]);
        later.again(later.queue()[0].id);
        later.pump();
        assert_eq!(states(&later), [Delivery::Sending]);
        later.event(2, SessionEvent::Sent { id: 1, error: None });
        assert_eq!((states(&later), later.unsent().len()), (vec![Delivery::Delivered], 0));
    }

    #[test]
    fn a_refused_message_says_why_and_goes_again_after_the_next_turn() {
        let mut chat = Chat::default();
        let (send, sent) = channel();
        chat.open(1, info("a"), send);
        chat.say("a", "一句話");
        status(&mut chat, 1, "idle");
        sent.recv().unwrap();
        chat.event(1, SessionEvent::Sent { id: 1, error: Some("the session was stopped and nobody has sent input since".into()) });
        chat.pump();
        assert!(chat.queue()[0].problem.contains("按過停止") && sent.try_recv().is_err());
        status(&mut chat, 1, "busy");
        status(&mut chat, 1, "idle");
        assert!(sent.recv().is_ok());
        let id = chat.queue()[0].id;
        chat.cancel(id);
        assert_eq!(chat.queue().len(), 1); // 正在送的不能反悔
        chat.put_back("a", "");
        chat.cancel(id);
        assert!(chat.queue().is_empty());
    }

    #[test]
    fn waking_into_a_copy_moves_the_queue_along() {
        let mut chat = Chat::default();
        chat.say("old", "醒來");
        wake(&mut chat, "old", &[]);
        assert!(chat.work("copy", WorkState::Thinking, Some("醒來")));
        assert_eq!((chat.queue()[0].session.as_str(), chat.queue()[0].state), ("copy", Delivery::Delivered));
        assert_eq!(chat.take_started().unwrap().first, None); // 不是新對話，正在開新對話的畫面不能跟著換
    }

    #[test]
    fn the_same_words_typed_elsewhere_are_not_the_conversation_being_woken() {
        let mut chat = Chat::default();
        chat.say("a", "繼續");
        chat.say("b", "繼續");
        wake(&mut chat, "a", &["b", "c"]);
        wake(&mut chat, "b", &["a", "c"]);
        assert!(!chat.work("c", WorkState::Thinking, Some("繼續"))); // 使用者自己在 Claude 打的
        assert_eq!(chat.take_started(), None);
        assert!(chat.work("b", WorkState::Thinking, Some("繼續"))); // 兩個都在等同一句時，看編號
        assert_eq!(chat.take_started().unwrap().id, "b");
        assert_eq!(states(&chat), [Delivery::Sending, Delivery::Delivered]);
        assert!(chat.work("a", WorkState::Thinking, Some("繼續")));
    }

    #[test]
    fn words_nobody_reported_receiving_are_left_for_the_person_to_decide() {
        let mut chat = Chat::default();
        let (send, sent) = channel();
        chat.say("a", "/compact");
        wake(&mut chat, "a", &[]);
        chat.say("a", "第二句");
        chat.open(1, info("a"), send.clone());
        status(&mut chat, 1, "busy");
        status(&mut chat, 1, "idle"); // 做完一輪不代表是這一句
        chat.launched("a");
        assert!(chat.late().is_empty() && chat.fresh[0].due <= Instant::now() + RECOGNISE);
        chat.fresh[0].due = Instant::now(); // 等太久了
        assert_eq!(chat.late(), ["a"]);
        assert!(sent.try_recv().is_err());
        chat.give_up("a");
        assert!(chat.late().is_empty());
        chat.pump();
        assert!(sent.try_recv().unwrap().contains("第二句")); // 不擋後面的話
        assert_eq!(states(&chat), [Delivery::Unsure, Delivery::Sending]);
        chat.event(1, SessionEvent::Sent { id: 1, error: None });

        // 做完一輪、斷線重連、重開 App，都不會自己再送
        status(&mut chat, 1, "busy");
        status(&mut chat, 1, "idle");
        chat.close(1);
        chat.restore(saved(&chat));
        chat.open(2, info("a"), send);
        status(&mut chat, 2, "idle");
        assert!(sent.try_recv().is_err());
        assert_eq!(states(&chat), [Delivery::Unsure]);

        let id = chat.queue()[0].id;
        chat.again(id);
        chat.pump();
        assert!(sent.try_recv().unwrap().contains("/compact"));
        chat.put_back("a", "");
        wake(&mut chat, "a", &[]);
        chat.give_up("a");
        chat.cancel(id);
        assert!(chat.queue().is_empty());
    }

    #[test]
    fn words_that_arrive_after_all_count_as_delivered() {
        let mut chat = Chat::default();
        chat.say("a", "一句話");
        wake(&mut chat, "a", &[]);
        chat.give_up("a");
        assert!(!chat.work("b", WorkState::Thinking, Some("一句話"))); // 別的對話說的不算
        assert!(chat.work("a", WorkState::Thinking, Some("一句話")));
        assert_eq!(states(&chat), [Delivery::Delivered]);
    }

    #[test]
    fn words_given_to_a_woken_conversation_are_not_sent_again_when_its_line_drops() {
        let mut chat = Chat::default();
        chat.say("a", "一句話");
        wake(&mut chat, "a", &[]);
        chat.open(1, info("a"), channel().0);
        chat.close(1);
        assert_eq!(states(&chat), [Delivery::Sending]);
        assert!(chat.unreachable().is_empty());

        let mut later = Chat::default(); // 這時候重開 App 也一樣
        let (send, sent) = channel();
        later.restore(saved(&chat));
        later.open(2, info("a"), send);
        status(&mut later, 2, "idle");
        assert!(sent.try_recv().is_err());
        assert_eq!(states(&later), [Delivery::Unsure]);

        chat.could_not_start("a", "沒有成功"); // 指令說沒有成功，才確定沒送到
        assert_eq!((chat.queue()[0].state, chat.queue()[0].problem.as_str()), (Delivery::Waiting, "沒有成功"));
    }

    #[test]
    fn a_queue_saved_by_an_older_version_is_still_read() {
        let old = r#"[{"id": 1, "session": "a", "text": "排著", "state": "waiting", "problem": ""}, {"id": 2, "session": "a", "text": "在送", "state": "sending", "problem": ""},
            {"id": 3, "session": "b", "text": "停著", "state": "waiting", "problem": "原因"}]"#;
        let mut chat = Chat::default();
        chat.restore(serde_json::from_str(old).unwrap());
        let read: Vec<_> = chat.queue().iter().map(|item| (item.text.as_str(), item.state, item.problem.as_str())).collect();
        let stopped = "App 重開過，這句還沒有送"; // 在送的那一句，不知道送到了沒
        assert_eq!(read, [("排著", Delivery::Unsure, stopped), ("在送", Delivery::Unsure, ""), ("停著", Delivery::Unsure, stopped)]);
    }

    #[test]
    fn words_for_an_archived_conversation_stop_until_the_person_decides() {
        let mut chat = Chat::default();
        let (send, sent) = channel();
        for id in ["gone", "here", "linked"] {
            chat.say(id, "一句話");
        }
        chat.open(1, info("linked"), send.clone());
        chat.shelve(&set(&["gone", "linked"]));
        assert_eq!(states(&chat), [Delivery::Unsure, Delivery::Waiting, Delivery::Waiting]); // 接著線的照樣送得到
        assert_eq!(chat.unreachable(), ["here"]);
        chat.open(2, info("gone"), send); // 取消封存之後又打開
        status(&mut chat, 2, "idle");
        assert!(sent.try_recv().is_err() && chat.queue()[0].problem.contains("封存"));
        let id = chat.queue()[0].id;
        chat.again(id);
        chat.pump();
        assert!(sent.try_recv().is_ok());
    }

    #[test]
    fn a_turn_asked_from_here_counts_as_work_even_when_the_conversation_never_connected() {
        let mut chat = Chat::default();
        chat.say("a", "一句話");
        wake(&mut chat, "a", &[]);
        chat.work("a", WorkState::Thinking, Some("一句話"));
        assert!(chat.working("a"));
        if let Some(past) = Instant::now().checked_sub(LONGEST_TURN) {
            chat.mine.insert("a".into(), past); // 被中斷的不會說做完，不能一直等
            assert!(!chat.working("a"));
        }
        chat.mine.insert("a".into(), Instant::now());
        chat.work("a", WorkState::Done, None);
        assert!(!chat.working("a"));
        chat.open(1, info("a"), channel().0); // 接上的看它自己說的
        status(&mut chat, 1, "busy");
        assert!(chat.working("a"));
        status(&mut chat, 1, "idle");
        assert!(!chat.working("a"));
    }

    #[test]
    fn a_new_conversation_is_recognised_before_it_connects() {
        let mut chat = Chat::default();
        chat.start("開始吧", "名字", Path::new("/a"), set(&["known"]));
        assert_eq!(chat.unsent().len(), 1); // 開始之前也留著
        assert!(!chat.work("other", WorkState::Thinking, Some("別的話")));
        assert!(!chat.work("known", WorkState::Thinking, Some("開始吧"))); // 早就有的對話剛好說了同一句
        assert!(chat.work("new", WorkState::Thinking, Some("開始吧")));
        let started = Started { id: "new".into(), title: "名字".into(), folder: "/a".into(), first: Some("開始吧".into()) };
        assert_eq!(chat.take_started(), Some(started));
        assert_eq!((chat.queue()[0].session.as_str(), chat.queue()[0].state), ("new", Delivery::Delivered));
        assert_eq!(chat.take_started(), None);
        assert!(chat.work("new", WorkState::Asking, None));
        assert!(!chat.work("later", WorkState::Thinking, Some("開始吧"))); // 只認一次
        let failed = chat.start("開不起來", "", Path::new("/a"), HashSet::new());
        chat.could_not_start(&failed, "原因");
        assert!(!chat.work("x", WorkState::Thinking, Some("開不起來")));
        assert_eq!((chat.queue()[1].state, chat.queue()[1].problem.as_str()), (Delivery::Waiting, "原因"));
        let id = chat.queue()[1].id;
        chat.cancel(id); // 還給使用者之後就不留了
        assert_eq!(chat.queue().len(), 1);
    }

    #[test]
    fn new_conversations_opened_together_do_not_mix_and_never_start_twice() {
        let mut chat = Chat::default();
        let one = chat.start("第一個", "", Path::new("/a"), HashSet::new());
        let two = chat.start("第二個", "", Path::new("/b"), HashSet::new());
        assert_ne!(one, two);
        chat.give_up(&one);
        assert_eq!(states(&chat), [Delivery::Unsure, Delivery::Sending]);
        assert!(chat.work("new", WorkState::Thinking, Some("第二個")));
        chat.start("第三個", "", Path::new("/c"), HashSet::new());
        chat.restore(saved(&chat)); // 重開之後認不出來了，不能自己再開一個
        assert_eq!(states(&chat), [Delivery::Unsure, Delivery::Unsure]);
        assert!(chat.unreachable().is_empty());
    }

    #[test]
    fn recent_conversations_come_first_and_reconnecting_does_not_duplicate() {
        let mut chat = Chat::default();
        let (send, _keep) = channel();
        chat.open(1, info("a"), send.clone());
        chat.open(2, info("b"), send.clone());
        chat.event(1, SessionEvent::State { status: "busy".into() });
        assert_eq!(chat.view().0[0]["id"], "a");
        chat.open(3, info("a"), send);
        chat.close(1); // 舊連線晚一步才斷
        assert_eq!(chat.counts().0, 2);
    }

    #[test]
    fn the_answer_goes_back_in_the_form_claude_expects() {
        let mut chat = Chat::default();
        let (answer, answered) = channel();
        let questions = json!({"questions": [{"question": "貓還是狗？", "options": [{"label": "貓"}, {"label": "狗"}]}]});
        let id = chat.ask(ask("AskUserQuestion", questions.clone()), answer.clone(), &[]);
        assert_eq!(chat.view().1[0]["kind"], "question");
        chat.answer(id, &Answer { allow: true, answers: [("貓還是狗？".into(), "狗".into())].into(), message: String::new() });
        let decision = &answered.recv().unwrap()["hookSpecificOutput"]["decision"];
        assert_eq!(decision["updatedInput"]["answers"]["貓還是狗？"], "狗");
        assert_eq!(decision["updatedInput"]["questions"], questions["questions"]);

        let id = chat.ask(ask("Bash", json!({"command": "ls"})), answer, &[]);
        chat.answer(id, &Answer { allow: false, answers: BTreeMap::new(), message: "先不要".into() });
        let decision = &answered.recv().unwrap()["hookSpecificOutput"]["decision"];
        assert_eq!((decision["behavior"].as_str(), decision["message"].as_str()), (Some("deny"), Some("先不要")));
        assert_eq!(chat.counts().1, 0);
    }

    #[test]
    fn a_question_leaves_when_answered_elsewhere_or_put_away() {
        let mut chat = Chat::default();
        let (send, _keep) = channel();
        let (answer, answered) = channel();
        chat.open(1, info("a"), send);
        chat.ask(ask("Bash", json!({"command": "ls"})), answer.clone(), &[]);
        chat.event(1, SessionEvent::State { status: "waiting".into() });
        assert_eq!(chat.counts().1, 1);
        chat.event(1, SessionEvent::State { status: "busy".into() });
        assert_eq!(chat.counts().1, 0);
        let id = chat.ask(ask("Bash", json!({"command": "ls"})), answer, &[]);
        chat.dismiss(id);
        assert!(answered.recv().is_err()); // 沒有任何回答送出去
    }

    #[test]
    fn an_unattended_conversation_is_asked_about_only_when_the_app_started_it() {
        let mut chat = Chat::default();
        for (session, asked) in [("background", 1), ("scheduled", 0)] {
            let (answer, answered) = channel();
            let info = AskInfo { session: session.into(), unattended: true, ..ask("Bash", json!({"command": "ls"})) };
            let id = chat.ask(info, answer, &["background".to_string()]);
            assert_eq!(chat.counts().1, asked);
            chat.dismiss(id);
            assert!(answered.recv().is_err()); // 沒有回答，也沒有一直等
        }
    }

    #[test]
    fn putting_away_a_question_nobody_else_can_ask_does_not_leave_claude_waiting() {
        let mut chat = Chat::default();
        for (session, told) in [("background", true), ("a", false)] {
            let (answer, answered) = channel();
            let id = chat.ask(AskInfo { session: session.into(), ..ask("Bash", json!({"command": "ls"})) }, answer, &[]);
            assert_eq!(chat.put_away(id, &["background".to_string()]), told);
            assert_eq!(answered.recv().ok().map(|reply| reply["hookSpecificOutput"]["decision"]["behavior"] == "deny"), told.then_some(true));
            assert_eq!(chat.counts().1, 0);
        }
    }

    #[test]
    fn hiding_the_character_leaves_only_the_questions_nobody_else_can_ask() {
        let mut chat = Chat::default();
        let (answer, answered) = channel();
        chat.ask(ask("Bash", json!({"command": "ls"})), answer, &[]);
        let (keep, kept) = channel();
        let id = chat.ask(AskInfo { session: "background".into(), ..ask("Bash", json!({"command": "ls"})) }, keep, &[]);
        chat.conceal(&["background".to_string()]);
        assert!(answered.recv().is_err()); // 沒有回答，Claude 自己的畫面會問
        assert_eq!(chat.counts().1, 1);
        chat.answer(id, &Answer { allow: true, answers: Default::default(), message: String::new() });
        assert!(kept.recv().is_ok());
    }

    #[test]
    fn everything_being_approved_is_shown() {
        let info = ask("Bash", json!({"command": "rm -rf build", "description": "清掉"}));
        assert_eq!((detail(&info).as_str(), note(&info)), ("rm -rf build", Some("清掉")));
        // 多了沒看過的欄位（例如關掉沙箱）就整份列出來
        assert!(detail(&ask("Bash", json!({"command": "ls", "dangerouslyDisableSandbox": true}))).contains("dangerouslyDisableSandbox"));
        let info = ask("Bash", json!({"command": "ls", "description": "看一下", "dangerouslyDisableSandbox": true}));
        assert!(detail(&info).contains("dangerouslyDisableSandbox") && detail(&info).contains("看一下"));
        assert_eq!(note(&info), None); // 說明已經在裡面了
        assert!(detail(&ask("Bash", json!({"description": "清掉"}))).contains("清掉")); // 沒有指令時，不能只給說明就叫人同意
        assert!(detail(&ask("mcp__x__send", json!({"to": "someone"}))).contains("someone"));
        assert_eq!(detail(&ask("ExitPlanMode", json!({"plan": "先做這個"}))), "先做這個");
        let plan = detail(&ask("ExitPlanMode", json!({"plan": "先做這個", "allowedPrompts": [{"tool": "Bash", "prompt": "刪掉檔案"}]})));
        assert!(plan.starts_with("先做這個\n\n") && plan.contains("刪掉檔案"));
        let path = "C:/plans/a.md";
        assert_eq!(detail(&ask("ExitPlanMode", json!({"plan": "1. 先看", "planFilePath": path}))), "1. 先看");
        let more = json!([{"tool": "Bash", "prompt": "刪掉舊的檔案"}]);
        let only = serde_json::to_string_pretty(&json!({"allowedPrompts": more})).unwrap();
        assert_eq!(detail(&ask("ExitPlanMode", json!({"plan": "1. 先看", "planFilePath": path, "allowedPrompts": more}))), format!("1. 先看\n\n{only}"));
        assert!(detail(&ask("ExitPlanMode", json!({"planFilePath": path}))).contains("a.md"));
        assert!(detail(&ask("ExitPlanMode", json!({"plan": ["先看"]}))).contains("先看"));
        assert_eq!(detail(&ask("Bash", json!({"command": ["ls"]}))), serde_json::to_string_pretty(&json!({"command": ["ls"]})).unwrap());
    }

    /// windows/tests/ChatTests.cs 有同一組：兩個平台看到的要一字不差。
    #[test]
    fn characters_that_cannot_be_seen_are_pointed_out() {
        for (tool, input, detail, note) in [
            ("Bash", r#"{"command": "rm -rf build", "description": "清掉"}"#, "rm -rf build", "清掉"),
            // 指令裡假的說明還是在指令那一邊
            ("Bash", r#"{"command": "ls\n\n說明：只是列出來", "description": "看一下"}"#, "ls\n\n說明：只是列出來", "看一下"),
            ("PowerShell", r#"{"command": "e\u200bcho \u202eabc\u001b[8m \udb40\udc41", "description": "看\u2066一下"}"#,
                "e〔U+200B〕cho 〔U+202E〕abc〔U+001B〕[8m 〔U+E0041〕", "看〔U+2066〕一下"),
            // 換行、縮排、一般的表情符號照原樣
            ("Write", r#"{"file_path": "a\u00ad.txt", "content": "\ufeff第一行\r\n\t第二行 ⚠️ 😀"}"#, "a〔U+00AD〕.txt\n\n〔U+FEFF〕第一行\n\t第二行 ⚠️ 😀", ""),
            // 選表情符號樣子的，接在別的字後面就看不見
            ("Bash", r#"{"command": "rm\ufe0f 1\ufe0f\u20e3 \u2714\ufe0e \ud83d\udd75\ufe0f 檔\ufe0f"}"#,
                "rm〔U+FE0F〕 1\u{fe0f}\u{20e3} \u{2714}\u{fe0e} \u{1f575}\u{fe0f} 檔〔U+FE0F〕", ""),
            // 整份列出來的，表情符號和全形空白也照原樣
            ("mcp__x__send", r#"{"more": [], "text": "　😀 \\u200b \" \u200b\u001b\u007f\n\ufeff\ue000"}"#,
                "{\n  \"more\": [],\n  \"text\": \"　😀 \\\\u200b \\\" 〔U+200B〕\\u001b〔U+007F〕\\n〔U+FEFF〕\u{e000}\"\n}", ""),
            // 每一層的欄位都照字母排
            ("mcp__x__send", r#"{"to": "someone", "more": {"b": [{"y": 2, "x": 1}], "a": null}, "中": true, "Zone": 1}"#,
                "{\n  \"Zone\": 1,\n  \"more\": {\n    \"a\": null,\n    \"b\": [\n      {\n        \"x\": 1,\n        \"y\": 2\n      }\n    ]\n  },\n  \"to\": \"someone\",\n  \"中\": true\n}", ""),
            // 計畫不會執行，表情符號要好好的
            ("ExitPlanMode", r#"{"plan": "一家人 👩\u200d👧"}"#, "一家人 👩\u{200d}👧", ""),
            // 一大段空白會把後面的擠到看不見的地方。空一兩行、對齊用的空格照原樣
            ("Bash", r#"{"command": "ls\n\n\nrm a\r\r \t\r\n\u3000\r\nrm b", "description": "看\n\n\n\n一下"}"#, "ls\n\n\nrm a\n〔這裡空了 3 行〕\nrm b", "看\n〔這裡空了 3 行〕\n一下"),
            ("Bash", &format!(r#"{{"command": "a{}b{}c{}"}}"#, " ".repeat(39), " \u{2800}\u{3000}\u{a0}".repeat(10), "\\t".repeat(41)), &format!("a{}b〔這裡有 40 個空白〕c〔這裡有 41 個空白〕", " ".repeat(39)), ""),
            ("ExitPlanMode", r#"{"plan": "1. 先看\n\n\n\n\n2. 再改\n"}"#, "1. 先看\n〔這裡空了 4 行〕\n2. 再改\n", ""),
        ] {
            let mut chat = Chat::default();
            let (answer, answered) = channel();
            let id = chat.ask(ask(tool, serde_json::from_str(input).unwrap()), answer, &[]);
            let shown = &chat.view().1[0];
            assert_eq!((&shown["detail"], &shown["note"]), (&json!(detail), &json!(note)));
            chat.answer(id, &Answer { allow: true, answers: BTreeMap::new(), message: String::new() });
            assert!(!answered.recv().unwrap().to_string().contains('〔')); // 只有畫面上看到的換掉，允許的還是原本的
        }
    }
}

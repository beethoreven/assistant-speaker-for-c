//! 目前連著的對話，以及正在等使用者回答的問題。
//!
//! 送出的話和回答都只從這裡發出，呼叫的人只有視窗上的按鈕。

use crate::protocol::{AskInfo, Prompt, SessionEvent, SessionInfo, WorkState};
use serde::{Deserialize, Serialize};
use serde_json::{Value, json};
use std::collections::{BTreeMap, HashMap, HashSet};
use std::path::Path;
use std::sync::mpsc::Sender;
use std::time::{Duration, Instant, SystemTime, UNIX_EPOCH};

/// 送達的留在清單上這麼久，讓使用者看得到真的送到了。
const SHOW_DELIVERED: Duration = Duration::from_secs(5 * 60);
/// 比對「剛送出的話」時只看開頭這麼多字，太長的內容不用整份傳來傳去。
const COMPARE: usize = 2000;
/// 對話一直沒有接上，排著的話最多等這麼久。放久的話不能哪天突然自己送出去。
const PATIENCE: Duration = Duration::from_secs(10 * 60);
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
    /// 送不進去的原因；有原因的先停著，等情況變了再送。新對話的第一句則是說明要在 Claude 做什麼。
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

/// 從 App 開的新對話，使用者還沒在 Claude 送出第一句。
struct Fresh {
    /// 先用的代號。
    session: String,
    text: String,
    /// 那時候已經有的對話。
    known: HashSet<String>,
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
    started: Option<String>,
    /// 正在處理的這一輪是從 App 問的。
    mine: HashSet<String>,
    /// 有話要送、還沒接上的對話，從什麼時候開始等。照時鐘算，電腦睡著的時間也算在裡面。
    since: HashMap<String, SystemTime>,
    clock: u64,
}

impl Chat {
    fn tick(&mut self) -> u64 {
        self.clock += 1;
        self.clock
    }

    pub fn open(&mut self, connection: u64, info: SessionInfo, send: Sender<String>) {
        let used = self.tick();
        for session in self.late(SystemTime::now()) {
            self.give_up(&session); // 電腦剛睡醒時，對話可能比定時的整理先接上
        }
        if !info.from.is_empty() {
            self.follow(&info.from, &info.session);
        }
        self.sessions.retain(|session| session.info.session != info.session); // 同一個對話重新連進來
        self.retry(&info.session);
        // 對方馬上會說自己忙不忙，知道之前先不送
        self.sessions.push(Session { connection, info, status: String::new(), used, send });
    }

    pub fn close(&mut self, connection: u64) {
        if let Some(at) = self.sessions.iter().position(|session| session.connection == connection) {
            let id = self.sessions.remove(at).info.session;
            self.put_back(&id, "");
            self.wait(&id);
        }
    }

    /// 同一個視窗換了對話（例如 `/clear`）：還沒送到的跟過去，但是先停著。那是對著換掉之前的內容說的，要不要再送由使用者決定。
    fn follow(&mut self, old: &str, new: &str) {
        for item in self.queue.iter_mut().filter(|item| item.session == old && item.state != Delivery::Delivered) {
            item.session = new.into();
            if item.state == Delivery::Sending && item.text.starts_with('/') {
                item.state = Delivery::Delivered; // 換對話的就是這個指令
                item.delivered = Some(Instant::now());
                continue;
            }
            if item.state == Delivery::Waiting {
                item.problem = "這句是換對話之前說的，先停著沒有送".into();
            }
            item.state = Delivery::Unsure;
        }
        for one in &mut self.fresh {
            one.known.insert(new.into()); // 編號雖然是新的，不是從這裡開的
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

    /// 從現在開始等這個對話接上。
    fn wait(&mut self, session: &str) {
        self.since.insert(session.into(), SystemTime::now());
    }

    /// 使用者在 App 裡對某個對話說話：先排進去，能送的時候才送。
    pub fn say(&mut self, session: &str, text: &str) {
        let id = self.next();
        self.wait(session); // 使用者剛說了話，重新等
        let (session, text) = (session.to_string(), text.trim().to_string());
        self.queue.push(Queued { id, session, text, state: Delivery::Waiting, problem: String::new(), delivered: None });
    }

    /// 開新對話：第一句話放進 Claude 的輸入框，由使用者在那裡送出。回傳先用的代號。
    pub fn start(&mut self, text: &str, mut known: HashSet<String>) -> String {
        known.extend(self.sessions.iter().map(|session| session.info.session.clone()));
        let session = format!("{NEW}{}", self.next());
        self.say(&session, text);
        let text = self.take(&session).unwrap_or_default();
        self.fresh.push(Fresh { session: session.clone(), text, known });
        session
    }

    /// Claude 打開了；`how` 說明接下來要在那裡做什麼。
    pub fn placed(&mut self, session: &str, how: &str) {
        for item in self.queue.iter_mut().filter(|item| item.session == session && item.state == Delivery::Sending) {
            item.problem = how.into();
        }
    }

    /// 打不開 Claude，所以確定沒送到。
    pub fn could_not_open(&mut self, session: &str, problem: &str) {
        self.fresh.retain(|one| one.session != session);
        // 已經接上的對話正在送的不能動，會變成送兩次
        let unsent = |item: &&mut Queued| item.state == Delivery::Waiting || (item.state == Delivery::Sending && item.session.starts_with(NEW));
        for item in self.queue.iter_mut().filter(|item| item.session == session).filter(unsent) {
            item.state = Delivery::Waiting;
            item.problem = problem.into();
        }
    }

    /// 還沒送出去的、不確定有沒有送到的，使用者可以不送了。新對話的第一句還在 Claude 的輸入框裡，也可以。
    pub fn cancel(&mut self, id: u64) {
        let Self { queue, fresh, .. } = self;
        queue.retain(|item| {
            let keep = item.id != id || item.state == Delivery::Delivered || (item.state == Delivery::Sending && !item.session.starts_with(NEW));
            if !keep {
                fresh.retain(|one| one.session != item.session);
            }
            keep
        });
    }

    /// 不確定的那一句，使用者說再送一次。
    pub fn again(&mut self, id: u64) {
        for item in self.queue.iter_mut().filter(|item| item.id == id && item.state == Delivery::Unsure) {
            item.state = Delivery::Waiting;
            item.problem.clear();
            self.since.insert(item.session.clone(), SystemTime::now());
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
            } else if item.session.starts_with(NEW) {
                item.problem = "App 重開過，認不出這個新對話開始了沒有".into();
            }
            item.state = Delivery::Unsure;
        }
    }

    /// 要存起來的：還沒確定送到的。
    pub fn unsent(&self) -> Vec<Queued> {
        self.queue.iter().filter(|item| item.state != Delivery::Delivered).cloned().collect()
    }

    pub fn retry(&mut self, session: &str) {
        self.wait(session);
        for item in self.queue.iter_mut().filter(|item| item.session == session && item.state == Delivery::Waiting) {
            item.problem.clear();
        }
    }

    /// 把某個對話正在排隊的合成一段，標成正在送。同一時間只送一批，才知道哪些真的到了。
    /// 斜線指令自己送一次：跟別的話合在一起就不會執行。
    fn take(&mut self, session: &str) -> Option<String> {
        let busy = self.queue.iter().any(|item| item.session == session && item.state == Delivery::Sending);
        let mut texts = Vec::new();
        for item in self.queue.iter_mut().filter(|item| !busy && item.session == session && item.state == Delivery::Waiting && item.problem.is_empty()) {
            let alone = item.text.starts_with('/');
            if alone && !texts.is_empty() {
                break;
            }
            item.state = Delivery::Sending;
            texts.push(item.text.clone());
            if alone {
                break;
            }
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

    /// 有話要送，對話卻沒有接上。
    pub fn asleep(&self, session: &str) -> bool {
        self.status(session).is_none() && self.queue.iter().any(|item| item.session == session && item.state == Delivery::Waiting && item.problem.is_empty())
    }

    /// 等太久、還沒接上的對話。有原因停著的也算：不然哪天對話接上了，還是會自己送出去。
    pub fn late(&mut self, now: SystemTime) -> Vec<String> {
        let stuck = |item: &&Queued| item.state == Delivery::Waiting && !item.session.starts_with(NEW) && self.status(&item.session).is_none();
        let waiting: HashSet<String> = self.queue.iter().filter(stuck).map(|item| item.session.clone()).collect();
        self.since.retain(|session, _| waiting.contains(session));
        let mut waited = |session: &String| {
            let since = self.since.entry(session.clone()).or_insert(now);
            *since = now.min(*since); // 時鐘往回調過，就從現在重新算
            now.duration_since(*since).unwrap_or_default()
        };
        waiting.into_iter().filter(|session| waited(session) >= PATIENCE).collect()
    }

    /// 不再等它接上：排著的話停下來，由使用者決定要不要再送。
    pub fn give_up(&mut self, session: &str) {
        self.since.remove(session);
        for item in self.queue.iter_mut().filter(|item| item.session == session && item.state == Delivery::Waiting) {
            item.state = Delivery::Unsure;
            item.problem = "等了 10 分鐘，對話都沒有接上，這句先停著沒有送".into();
        }
    }

    fn put_back(&mut self, session: &str, problem: &str) {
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

    /// 某個對話在這個狀態的那一批，合起來的樣子。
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

    /// 對話開始或結束一輪；回傳這一輪是不是從 App 問的。
    pub fn work(&mut self, id: &str, state: WorkState, prompt: Option<&str>) -> bool {
        if state != WorkState::Thinking {
            self.asks.retain(|ask| ask.info.session != id);
            return self.mine.remove(id);
        }
        let Some(words) = prompt.map(opening) else {
            self.mine.remove(id);
            return false;
        };
        // 那時候已經有的對話，是使用者自己剛好說了同一句。送出之前在後面多打幾個字的也算
        let find = |same: fn(&str, &str) -> bool| self.fresh.iter().position(|one| !one.known.contains(id) && same(&words, &opening(&one.text)));
        if let Some(at) = find(|said, first| said == first).or_else(|| find(|said, first| said.starts_with(first))) {
            let one = self.fresh.remove(at);
            self.queue.iter_mut().filter(|item| item.session == one.session).for_each(|item| item.session = id.into());
            self.arrived(id, Delivery::Sending);
            self.started = Some(id.into());
            self.mine.insert(id.into());
            return true;
        }
        // 不確定的，晚一點才收到也算送到。還在排隊的，使用者自己在 Claude 說了同一句，就不用再送一次
        for before in [Delivery::Sending, Delivery::Unsure, Delivery::Waiting] {
            if self.together(id, before).as_ref() == Some(&words) {
                self.arrived(id, before);
                self.mine.insert(id.into());
                return true;
            }
        }
        self.mine.remove(id);
        false
    }

    /// 沒有人在看的對話不問，不要讓它等。
    pub fn ask(&mut self, info: AskInfo, answer: Sender<Value>) -> u64 {
        let id = self.tick();
        if !info.unattended {
            self.asks.push(Ask { id, info, answer });
        }
        id
    }

    /// 不回答就收起來；Claude 的視窗仍然可以回答。
    pub fn dismiss(&mut self, id: u64) {
        self.asks.retain(|ask| ask.id != id);
    }

    /// 人物隱藏時，沒有人看得到這裡的問題：不回答就收起來，讓 Claude 自己的畫面去問。
    pub fn conceal(&mut self) {
        self.asks.clear();
    }

    pub fn answer(&mut self, id: u64, answer: &Answer) {
        if let Some(at) = self.asks.iter().position(|ask| ask.id == id) {
            let ask = self.asks.remove(at);
            let _ = ask.answer.send(decision(&ask.info, answer));
        }
    }

    pub fn take_started(&mut self) -> Option<String> {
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
        SessionInfo { session: id.into(), cwd: format!("/code/{id}"), title: format!("標題 {id}"), from: String::new() }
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
            chat.ask(info.clone(), channel().0);
            let shown = &chat.view().1[0];
            assert_eq!((&shown["kind"], &shown["questions"]), (&json!("permission"), &Value::Null), "{input}");
            assert_eq!(shown["detail"], json!(serde_json::to_string_pretty(&input).unwrap()));
            let answer = Answer { allow: true, answers: BTreeMap::new(), message: String::new() };
            assert_eq!(decision(&info, &answer)["hookSpecificOutput"]["decision"]["updatedInput"], input);
        }
        let mut chat = Chat::default();
        chat.ask(ask("AskUserQuestion", json!({"questions": [{"question": "選哪個", "header": null, "options": [{"label": "甲"}]}]})), channel().0);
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
    fn a_command_goes_out_on_its_own() {
        let mut chat = Chat::default();
        let (send, sent) = channel();
        chat.open(1, info("a"), send.clone());
        for text in ["第一句", "看 /Users/a", "/speak on", "第二句", "/clear"] {
            chat.say("a", text);
        }
        status(&mut chat, 1, "idle");
        for expected in [r"第一句\n\n看 /Users/a", "/speak on", "第二句", "/clear"] {
            assert!(sent.try_recv().unwrap().contains(&format!("\"{expected}\"")), "{expected}");
            assert!(sent.try_recv().is_err());
            if expected != "/clear" {
                chat.event(1, SessionEvent::Sent { id: 1, error: None });
                chat.pump();
            }
        }
        chat.open(2, SessionInfo { from: "a".into(), ..info("b") }, send); // 對話換掉了，就是 /clear 執行了
        assert_eq!(states(&chat), [Delivery::Delivered; 5]);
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
        assert!(states(&chat) == [Delivery::Waiting] && chat.asleep("a"));
        chat.open(2, info("a"), send.clone());
        assert_eq!(states(&chat), [Delivery::Waiting]); // 還不知道對方忙不忙
        chat.close(2);

        // 重開 App：留著，但是不自己送，也不自己叫醒對話。使用者按了才送
        let mut later = Chat::default();
        later.restore(saved(&chat));
        assert_eq!((states(&later), later.queue()[0].problem.as_str()), (vec![Delivery::Unsure], "App 重開過，這句還沒有送"));
        assert!(!later.asleep("a"));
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
    fn words_for_a_resting_conversation_go_out_once_it_wakes_up() {
        let mut chat = Chat::default();
        let (send, sent) = channel();
        chat.say("a", "一句話");
        assert!(chat.asleep("a") && !chat.asleep("b"));
        chat.could_not_open("a", "打不開"); // 有原因的停著，使用者按了再試一次才再開
        assert!(!chat.asleep("a") && chat.queue()[0].problem == "打不開");
        chat.retry("a");
        assert!(chat.asleep("a"));
        chat.open(1, info("a"), send);
        assert!(!chat.asleep("a"));
        status(&mut chat, 1, "idle");
        assert!(sent.try_recv().unwrap().contains("一句話"));
        assert_eq!(states(&chat), [Delivery::Sending]);
    }

    #[test]
    fn old_words_do_not_suddenly_go_out_when_the_conversation_wakes_much_later() {
        let mut chat = Chat::default();
        let (send, sent) = channel();
        let start = SystemTime::now();
        chat.say("a", "一句話");
        assert!(chat.late(start).is_empty());
        chat.since.insert("a".into(), start - PATIENCE);
        chat.say("a", "第二句"); // 又說了一句，重新等
        assert!(chat.late(start).is_empty());
        assert_eq!(chat.late(start + PATIENCE * 2), ["a"]);
        chat.give_up("a");
        assert!(states(&chat) == [Delivery::Unsure, Delivery::Unsure] && chat.queue()[0].problem.contains("沒有接上"));
        chat.open(1, info("a"), send);
        status(&mut chat, 1, "idle");
        assert!(sent.try_recv().is_err());
        let id = chat.queue()[0].id;
        chat.again(id);
        chat.pump();
        assert!(sent.try_recv().unwrap().contains("一句話"));

        status(&mut chat, 1, "busy"); // 接上了只是在忙的，等多久都可以
        chat.say("a", "忙完再說");
        assert!(chat.late(start).is_empty() && chat.late(start + PATIENCE * 9).is_empty());
    }

    /// 睡著的時候沒有人整理，醒來之後對話可能先接上。
    #[test]
    fn words_from_before_the_computer_slept_do_not_go_out_when_it_wakes() {
        let mut chat = Chat::default();
        let (send, sent) = channel();
        let sleep = |chat: &mut Chat| chat.since.values_mut().for_each(|since| *since -= PATIENCE);
        chat.say("a", "睡著之前說的");
        sleep(&mut chat);
        chat.open(1, info("a"), send.clone());
        status(&mut chat, 1, "idle");
        assert!(sent.try_recv().is_err() && states(&chat) == [Delivery::Unsure]);

        let mut chat = Chat::default();
        chat.open(1, info("a"), send.clone());
        chat.say("a", "忙完再說"); // 接著線的時候排的，斷線之後才開始算
        sleep(&mut chat);
        chat.close(1);
        chat.open(2, info("a"), send);
        status(&mut chat, 2, "idle");
        assert!(sent.try_recv().unwrap().contains("忙完再說"));
    }

    #[test]
    fn words_stopped_for_a_reason_wait_no_longer_than_the_others() {
        let mut chat = Chat::default();
        let (send, sent) = channel();
        chat.open(1, info("a"), send.clone());
        chat.say("a", "按過停止");
        status(&mut chat, 1, "idle");
        sent.recv().unwrap();
        chat.event(1, SessionEvent::Sent { id: 1, error: Some("the session was stopped".into()) });
        chat.close(1);
        chat.say("b", "打不開");
        chat.could_not_open("b", "打不開");
        let first = chat.start("開新對話", HashSet::new());
        chat.could_not_open(&first, "打不開");
        let now = SystemTime::now();
        assert!(chat.late(now).is_empty());
        assert!(chat.late(now - PATIENCE).is_empty()); // 時鐘往回調過，從那時候重新算
        let mut late = chat.late(now);
        late.sort();
        assert_eq!(late, ["a", "b"]);
        late.iter().for_each(|session| chat.give_up(session));
        assert_eq!(states(&chat), [Delivery::Unsure, Delivery::Unsure, Delivery::Waiting]); // 新對話的第一句沒有地方可以自己送
        chat.open(2, info("a"), send);
        status(&mut chat, 2, "idle");
        assert!(sent.try_recv().is_err());
    }

    #[test]
    fn clearing_a_conversation_takes_the_words_along_but_does_not_send_them() {
        let mut chat = Chat::default();
        let (send, sent) = channel();
        let first = chat.start("開始吧", HashSet::new());
        chat.open(1, info("old"), send.clone());
        for text in ["正在送", "排著"] {
            chat.say("old", text);
            status(&mut chat, 1, "idle");
        }
        sent.recv().unwrap();
        chat.open(2, SessionInfo { from: "old".into(), ..info("new") }, send);
        chat.close(1);
        status(&mut chat, 2, "idle");
        assert!(sent.try_recv().is_err());
        let now: Vec<_> = chat.queue().iter().map(|item| (item.session.as_str(), item.state, item.problem.as_str())).collect();
        assert_eq!(now, [(first.as_str(), Delivery::Sending, ""), ("new", Delivery::Unsure, ""), ("new", Delivery::Unsure, "這句是換對話之前說的，先停著沒有送")]);
        assert!(!chat.work("new", WorkState::Thinking, Some("開始吧"))); // 換過去的不是從這裡開的新對話
        let id = chat.queue()[2].id;
        chat.again(id);
        chat.pump();
        assert!(sent.try_recv().unwrap().contains("排著"));
    }

    #[test]
    fn words_the_person_already_said_in_claude_are_not_sent_again() {
        let mut chat = Chat::default();
        let (send, sent) = channel();
        chat.say("a", "一句話");
        assert!(!chat.work("b", WorkState::Thinking, Some("一句話"))); // 別的對話說的不算
        assert!(chat.work("a", WorkState::Thinking, Some("一句話")));
        chat.open(1, info("a"), send);
        status(&mut chat, 1, "idle");
        assert!(sent.try_recv().is_err());
        assert_eq!(states(&chat), [Delivery::Delivered]);

        // 不知道有沒有送到的，晚一點才收到也算
        chat.say("a", "第二句");
        chat.pump();
        chat.restore(saved(&chat));
        assert_eq!(states(&chat), [Delivery::Unsure]);
        assert!(chat.work("a", WorkState::Thinking, Some("第二句")));
        assert_eq!(states(&chat), [Delivery::Delivered]);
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
        assert!(!chat.asleep("gone") && chat.asleep("here") && !chat.asleep("linked"));
        chat.open(2, info("gone"), send); // 取消封存之後又打開
        status(&mut chat, 2, "idle");
        assert!(sent.try_recv().is_err() && chat.queue()[0].problem.contains("封存"));
        let id = chat.queue()[0].id;
        chat.again(id);
        chat.pump();
        assert!(sent.try_recv().is_ok());
    }

    #[test]
    fn a_new_conversation_is_recognised_when_the_person_sends_it_in_claude() {
        let mut chat = Chat::default();
        chat.open(1, info("linked"), channel().0); // 接著線，但是不在清單上
        let session = chat.start("開始吧", set(&["known"]));
        chat.placed(&session, "按 Enter");
        assert_eq!((states(&chat), chat.queue()[0].problem.as_str()), (vec![Delivery::Sending], "按 Enter"));
        assert!(!chat.work("other", WorkState::Thinking, Some("別的話")));
        for id in ["known", "linked"] {
            assert!(!chat.work(id, WorkState::Thinking, Some("開始吧"))); // 早就有的對話剛好說了同一句
        }
        assert!(chat.work("new", WorkState::Thinking, Some("開始吧")));
        assert_eq!(chat.take_started().as_deref(), Some("new"));
        let item = &chat.queue()[0];
        assert_eq!((item.session.as_str(), item.state, item.problem.as_str()), ("new", Delivery::Delivered, ""));
        assert_eq!(chat.take_started(), None);
        assert!(chat.work("new", WorkState::Asking, None));
        assert!(!chat.work("later", WorkState::Thinking, Some("開始吧"))); // 只認一次

        let failed = chat.start("開不起來", HashSet::new());
        chat.could_not_open(&failed, "原因");
        assert!(!chat.work("x", WorkState::Thinking, Some("開不起來")));
        assert_eq!((chat.queue()[1].state, chat.queue()[1].problem.as_str()), (Delivery::Waiting, "原因"));
        let id = chat.queue()[1].id;
        chat.cancel(id); // 還給使用者之後就不留了
        assert_eq!(chat.queue().len(), 1);
    }

    #[test]
    fn new_conversations_opened_together_do_not_mix_and_can_be_given_up() {
        let mut chat = Chat::default();
        for text in ["看一下", "看一下這個", "不要了"] {
            chat.start(text, HashSet::new());
        }
        assert!(chat.work("second", WorkState::Thinking, Some("看一下這個"))); // 一模一樣的優先
        assert_eq!(states(&chat), [Delivery::Sending, Delivery::Delivered, Delivery::Sending]);
        assert!(chat.work("first", WorkState::Thinking, Some("看一下 a.rs"))); // 送出之前多打了幾個字
        let id = chat.queue()[2].id;
        chat.cancel(id); // 只在 Claude 的輸入框裡，還可以反悔
        assert!(!chat.work("third", WorkState::Thinking, Some("不要了")));
        assert_eq!(chat.queue().len(), 2);

        let session = chat.start("還沒按 Enter", HashSet::new());
        chat.placed(&session, "按 Enter");
        chat.restore(saved(&chat)); // 重開之後認不出來了，留著讓使用者決定
        assert_eq!((states(&chat), chat.queue()[0].problem.as_str()), (vec![Delivery::Unsure], "App 重開過，認不出這個新對話開始了沒有"));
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
        let id = chat.ask(ask("AskUserQuestion", questions.clone()), answer.clone());
        assert_eq!(chat.view().1[0]["kind"], "question");
        chat.answer(id, &Answer { allow: true, answers: [("貓還是狗？".into(), "狗".into())].into(), message: String::new() });
        let decision = &answered.recv().unwrap()["hookSpecificOutput"]["decision"];
        assert_eq!(decision["updatedInput"]["answers"]["貓還是狗？"], "狗");
        assert_eq!(decision["updatedInput"]["questions"], questions["questions"]);

        let id = chat.ask(ask("Bash", json!({"command": "ls"})), answer);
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
        chat.ask(ask("Bash", json!({"command": "ls"})), answer.clone());
        chat.event(1, SessionEvent::State { status: "waiting".into() });
        assert_eq!(chat.counts().1, 1);
        chat.event(1, SessionEvent::State { status: "busy".into() });
        assert_eq!(chat.counts().1, 0);
        let id = chat.ask(ask("Bash", json!({"command": "ls"})), answer);
        chat.dismiss(id);
        assert!(answered.recv().is_err()); // 沒有任何回答送出去
    }

    #[test]
    fn questions_nobody_can_see_here_are_left_to_claude() {
        let mut chat = Chat::default();
        let (answer, answered) = channel();
        chat.ask(AskInfo { unattended: true, ..ask("Bash", json!({"command": "ls"})) }, answer);
        assert_eq!(chat.counts().1, 0); // 沒有人在看的對話不問，也不讓它等
        assert!(answered.recv().is_err());
        let (answer, answered) = channel();
        chat.ask(ask("Bash", json!({"command": "ls"})), answer);
        chat.conceal();
        assert!(answered.recv().is_err() && chat.counts().1 == 0); // 沒有回答，Claude 自己的畫面會問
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
            let id = chat.ask(ask(tool, serde_json::from_str(input).unwrap()), answer);
            let shown = &chat.view().1[0];
            assert_eq!((&shown["detail"], &shown["note"]), (&json!(detail), &json!(note)));
            chat.answer(id, &Answer { allow: true, answers: BTreeMap::new(), message: String::new() });
            assert!(!answered.recv().unwrap().to_string().contains('〔')); // 只有畫面上看到的換掉，允許的還是原本的
        }
    }
}

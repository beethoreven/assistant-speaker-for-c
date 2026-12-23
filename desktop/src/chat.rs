//! 目前連著的對話，以及正在等使用者回答的問題。
//!
//! 送出的話和回答都只從這裡發出，呼叫的人只有視窗上的按鈕。

use crate::protocol::{AskInfo, Prompt, SessionEvent, SessionInfo, WorkState};
use serde::{Deserialize, Serialize};
use serde_json::{Value, json};
use std::collections::{BTreeMap, HashSet};
use std::path::{Path, PathBuf};
use std::sync::mpsc::Sender;
use std::time::{Duration, Instant, SystemTime, UNIX_EPOCH};

/// 送達的留在清單上這麼久，讓使用者看得到真的送到了。
const SHOW_DELIVERED: Duration = Duration::from_secs(5 * 60);
/// 比對「剛送出的話」時只看開頭這麼多字，太長的內容不用整份傳來傳去。
const COMPARE: usize = 2000;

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
    /// 剛從 App 開的新對話的第一句話。對話的編號由 Claude Code 決定，只能靠這句話認出來。
    fresh: Vec<(String, String, PathBuf)>,
    /// 剛認出來、還沒處理的那一個。
    started: Option<Started>,
    /// 正在處理的這一輪是從 App 問的。
    mine: HashSet<String>,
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
        for item in self.queue.iter_mut().filter(|item| item.session == info.session) {
            item.problem.clear();
        }
        // 對方馬上會說自己忙不忙，知道之前先不送
        self.sessions.push(Session { connection, info, status: String::new(), used, send });
    }

    pub fn close(&mut self, connection: u64) {
        if let Some(at) = self.sessions.iter().position(|session| session.connection == connection) {
            let session = self.sessions.remove(at);
            self.put_back(&session.info.session, "");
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
            SessionEvent::Sent { .. } => self.arrived(&id),
        }
    }

    // ---- 排隊 ----

    /// 使用者在 App 裡對某個對話說話：先排進去，能送的時候才送。
    pub fn say(&mut self, session: &str, text: &str) {
        let now = SystemTime::now().duration_since(UNIX_EPOCH).map_or(0, |time| time.as_millis() as u64);
        let id = self.queue.iter().map(|item| item.id + 1).max().unwrap_or(0).max(now);
        let (session, text) = (session.to_string(), text.trim().to_string());
        self.queue.push(Queued { id, session, text, state: Delivery::Waiting, problem: String::new(), delivered: None });
    }

    /// 還在排隊的可以反悔。
    pub fn cancel(&mut self, id: u64) {
        self.queue.retain(|item| item.id != id || item.state != Delivery::Waiting);
    }

    /// 上次關掉 App 時還沒送到的。
    pub fn restore(&mut self, queue: Vec<Queued>) {
        self.queue = queue.into_iter().filter(|item| item.state != Delivery::Delivered).map(|item| Queued { state: Delivery::Waiting, ..item }).collect();
    }

    /// 要存起來的：還沒確定送到的。
    pub fn unsent(&self) -> Vec<Queued> {
        self.queue.iter().filter(|item| item.state != Delivery::Delivered).cloned().collect()
    }

    pub fn retry(&mut self, session: &str) {
        for item in self.queue.iter_mut().filter(|item| item.session == session) {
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

    fn arrived(&mut self, session: &str) {
        for item in self.queue.iter_mut().filter(|item| item.session == session && item.state == Delivery::Sending) {
            item.state = Delivery::Delivered;
            item.delivered = Some(Instant::now());
        }
    }

    /// 正在送的那一批，合起來的樣子。
    fn sending(&self, session: &str) -> Option<String> {
        let texts: Vec<&str> =
            self.queue.iter().filter(|item| item.session == session && item.state == Delivery::Sending).map(|item| item.text.as_str()).collect();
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

    /// 從 App 開了新對話或叫醒了一個，第一句話是 `text`。
    pub fn starting(&mut self, text: &str, title: &str, folder: &Path) {
        self.fresh.push((opening(text), title.into(), folder.into()));
    }

    pub fn could_not_start(&mut self, text: &str) {
        self.fresh.retain(|(first, ..)| *first != opening(text));
    }

    /// 對話開始或結束一輪；回傳這一輪是不是從 App 問的。
    pub fn work(&mut self, id: &str, state: WorkState, prompt: Option<&str>) -> bool {
        if state == WorkState::Thinking {
            if let Some(at) = self.fresh.iter().position(|(text, ..)| Some(text) == prompt.map(opening).as_ref()) {
                let (text, title, folder) = self.fresh.remove(at);
                // 叫醒時可能另外開了一份副本：排著的話跟著換過去
                let old: Vec<String> = self.queue.iter().filter(|item| item.state == Delivery::Sending).map(|item| item.session.clone()).collect();
                if let Some(old) = old.into_iter().find(|old| self.sending(old).as_ref() == Some(&text)) {
                    self.queue.iter_mut().filter(|item| item.session == old).for_each(|item| item.session = id.into());
                    self.arrived(id);
                }
                self.started = Some(Started { id: id.into(), title, folder });
                self.mine.insert(id.into());
                return true;
            }
            if self.sending(id).is_some() && self.sending(id) == prompt.map(opening) {
                self.arrived(id);
                self.mine.insert(id.into());
                return true;
            }
            self.mine.remove(id);
            return false;
        }
        self.asks.retain(|ask| ask.info.session != id);
        self.mine.remove(id)
    }

    pub fn ask(&mut self, info: AskInfo, answer: Sender<Value>) -> u64 {
        let id = self.tick();
        self.asks.push(Ask { id, info, answer });
        id
    }

    /// 不回答就收起來；Claude 的視窗仍然可以回答。
    pub fn dismiss(&mut self, id: u64) {
        self.asks.retain(|ask| ask.id != id);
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
                    json!({"id": ask.id, "kind": kind, "tool": ask.info.tool, "detail": detail(&ask.info), "questions": questions,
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
    text.trim().chars().take(COMPARE).collect()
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

/// 要使用者允許的內容，一字不漏：看不到全部就不能算是同意。
fn detail(ask: &AskInfo) -> String {
    let everything = |input: &Value| serde_json::to_string_pretty(input).unwrap_or_default();
    let known: &[&str] = match ask.tool.as_str() {
        "AskUserQuestion" if readable(ask) => return String::new(),
        "ExitPlanMode" => &["plan"],
        "Bash" => &["command", "description"],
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
        AskInfo { session: "a".into(), cwd: "/code/a".into(), tool: tool.into(), input }
    }

    fn status(chat: &mut Chat, connection: u64, status: &str) {
        chat.event(connection, SessionEvent::State { status: status.into() });
        chat.pump();
    }

    fn states(chat: &Chat) -> Vec<Delivery> {
        chat.queue().iter().map(|item| item.state).collect()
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
        assert!(chat.work("a", WorkState::Thinking, Some("第一句\n\n第二句")));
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
        let mut later = Chat::default();
        later.restore(serde_json::from_str(&serde_json::to_string(&chat.unsent()).unwrap()).unwrap());
        assert_eq!(later.unreachable(), ["a"]);
        later.open(2, info("a"), send);
        assert_eq!(states(&later), [Delivery::Waiting]); // 還不知道對方忙不忙
        status(&mut later, 2, "idle");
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
        let text = chat.take("old").unwrap();
        chat.starting(&text, "", Path::new("/a"));
        assert!(chat.work("copy", WorkState::Thinking, Some("醒來")));
        assert_eq!((chat.queue()[0].session.as_str(), chat.queue()[0].state), ("copy", Delivery::Delivered));
    }

    #[test]
    fn a_new_conversation_is_recognised_before_it_connects() {
        let mut chat = Chat::default();
        chat.starting("開始吧", "名字", Path::new("/a"));
        assert!(!chat.work("other", WorkState::Thinking, Some("別的話")));
        assert!(chat.work("new", WorkState::Thinking, Some("開始吧")));
        assert_eq!(chat.take_started(), Some(Started { id: "new".into(), title: "名字".into(), folder: "/a".into() }));
        assert_eq!(chat.take_started(), None);
        assert!(chat.work("new", WorkState::Asking, None));
        assert!(!chat.work("later", WorkState::Thinking, Some("開始吧"))); // 只認一次
        chat.starting("開不起來", "", Path::new("/a"));
        chat.could_not_start("開不起來");
        assert!(!chat.work("x", WorkState::Thinking, Some("開不起來")));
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
    fn everything_being_approved_is_shown() {
        assert_eq!(detail(&ask("Bash", json!({"command": "rm -rf build", "description": "清掉"}))), "rm -rf build\n\n清掉");
        // 多了沒看過的欄位（例如關掉沙箱）就整份列出來
        assert!(detail(&ask("Bash", json!({"command": "ls", "dangerouslyDisableSandbox": true}))).contains("dangerouslyDisableSandbox"));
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
}

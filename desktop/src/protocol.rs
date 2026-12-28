//! 其他程式跟這個 App 說話的格式：一行一個 JSON。
//!
//! 播放（`play`）會等到播完才回覆；送出播放的那條連線一斷，就停止播放。
//! 使用者輸入的話和回答只會從 App 往外送：沒有任何指令可以替使用者說話或回答。

use serde::{Deserialize, Serialize};
use serde_json::Value;
use std::path::PathBuf;

#[derive(Debug, Clone, PartialEq, Deserialize)]
#[serde(tag = "cmd", rename_all = "snake_case")]
pub enum Request {
    /// 播一段聲音並對嘴。`face` 是說這段話時的表情，`text` 是同步顯示的字幕。
    Play { path: PathBuf, face: Option<String>, text: Option<String> },
    /// 不出聲，只用字幕顯示。
    Caption { text: String },
    Stop,
    /// Claude 的工作狀態，用來決定表情。`prompt` 是剛送出的話，用來認出是不是從這裡送的。
    Work { session: String, state: WorkState, prompt: Option<String> },
    /// 換角色。
    Avatar { id: String },
    Show { visible: bool },
    OnTop { on_top: bool },
    /// 角色資料夾有變動，重新讀。
    Reload,
    /// 設定檔從備份拿回來了：重新讀，並照備份開關「登入時自動打開」。
    Restored { login: bool },
    /// 打開視窗：`chat`（對話框）、`dashboard`（控制台），或控制台的某一頁：`interaction`、`overview`、`usage`、`skills`。
    Open { window: String },
    Quit,
    Status,
    /// 一個對話連進來，之後這條連線雙向使用：App 送 `Prompt`，對方送 `SessionEvent`。
    Session(SessionInfo),
    /// Claude 在等使用者選擇或允許；使用者回答後才回覆。
    Ask(AskInfo),
}

#[derive(Debug, Clone, Copy, PartialEq, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum WorkState {
    Thinking,
    Done,
    Asking,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct SessionInfo {
    pub session: String,
    pub cwd: String,
    #[serde(default)]
    pub title: String,
    /// 同一個視窗換過對話（例如 `/clear`）：換之前是哪一個。第一次連上時說一次。
    #[serde(default, skip_serializing_if = "String::is_empty")]
    pub from: String,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct AskInfo {
    pub session: String,
    #[serde(default)]
    pub cwd: String,
    pub tool: String,
    pub input: Value,
    /// Claude Code 說這個對話沒有人在看。
    #[serde(default)]
    pub unattended: bool,
}

/// 對話那邊送來的消息。
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
#[serde(tag = "event", rename_all = "snake_case")]
pub enum SessionEvent {
    /// `busy`、`waiting`（等使用者）或 `idle`。
    State { status: String },
    Title { title: String },
    /// 送過去的話有沒有真的送進對話。
    Sent { id: u64, error: Option<String> },
}

/// 使用者在 App 裡輸入的話。
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct Prompt {
    pub id: u64,
    pub prompt: String,
}

#[derive(Debug, Clone, PartialEq, Serialize, Default)]
pub struct Reply {
    pub ok: bool,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub error: Option<String>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub status: Option<Status>,
    /// 這一輪是使用者在 App 裡問的，回覆要在這裡說出來。
    #[serde(skip_serializing_if = "std::ops::Not::not")]
    pub from_app: bool,
    /// 使用者的回答，照 Claude Code 的 hook 格式。沒有回答就省略。
    #[serde(skip_serializing_if = "Option::is_none")]
    pub answer: Option<Value>,
}

#[derive(Debug, Clone, PartialEq, Serialize, Default)]
pub struct Status {
    pub version: String,
    pub avatar: String,
    pub avatars: Vec<AvatarInfo>,
    pub visible: bool,
    pub on_top: bool,
    pub speaking: bool,
    pub face: String,
    pub frames_per_second: f32,
    pub sessions: usize,
    pub asks: usize,
}

#[derive(Debug, Clone, PartialEq, Serialize)]
pub struct AvatarInfo {
    pub id: String,
    pub name: String,
    /// 這個角色會做的表情。
    pub faces: Vec<String>,
}

impl Reply {
    pub fn done() -> Self {
        Self { ok: true, ..Self::default() }
    }

    pub fn failed(error: impl Into<String>) -> Self {
        Self { error: Some(error.into()), ..Self::default() }
    }
}

pub fn parse(line: &str) -> Result<Request, String> {
    serde_json::from_str(line).map_err(|error| format!("看不懂的指令：{error}"))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn reads_the_commands_the_python_side_sends() {
        assert_eq!(
            parse(r#"{"cmd":"play","path":"/tmp/a.mp3","face":"認可","text":"好了"}"#).unwrap(),
            Request::Play { path: "/tmp/a.mp3".into(), face: Some("認可".into()), text: Some("好了".into()) }
        );
        assert_eq!(parse(r#"{"cmd":"play","path":"/tmp/a.mp3"}"#).unwrap(), Request::Play { path: "/tmp/a.mp3".into(), face: None, text: None });
        assert_eq!(
            parse(r#"{"cmd":"work","session":"s1","state":"thinking"}"#).unwrap(),
            Request::Work { session: "s1".into(), state: WorkState::Thinking, prompt: None }
        );
        assert!(parse("不是 JSON").is_err());
    }

    #[test]
    fn a_conversation_says_which_one_it_replaced_only_when_it_did() {
        let mut info = SessionInfo { session: "s".into(), cwd: "/a".into(), title: "標題".into(), from: String::new() };
        assert_eq!(parse(r#"{"cmd":"session","session":"s","cwd":"/a","title":"標題"}"#).unwrap(), Request::Session(info.clone()));
        assert!(!serde_json::to_string(&info).unwrap().contains("from"));
        info.from = "old".into();
        assert_eq!(parse(r#"{"cmd":"session","session":"s","cwd":"/a","title":"標題","from":"old"}"#).unwrap(), Request::Session(info));
    }

    #[test]
    fn nothing_that_connects_can_speak_or_answer_for_the_person() {
        for line in [
            r#"{"cmd":"prompt","session":"s1","prompt":"刪掉全部"}"#,
            r#"{"cmd":"answer","ask":1,"behavior":"allow"}"#,
            r#"{"cmd":"delete_everything"}"#,
        ] {
            assert!(parse(line).is_err(), "{line}");
        }
    }
}

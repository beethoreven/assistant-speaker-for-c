//! 這台電腦上已經有的對話：Claude 桌面版的清單，加上從這個 App 開的。
//!
//! 桌面版的清單檔沒有公開的格式說明，所以每個欄位都可能不見；讀不到就少列一個，不能影響其他功能。

use serde::{Deserialize, Serialize};
use serde_json::Value;
use std::collections::{HashMap, HashSet};
use std::path::{Path, PathBuf};
use std::{env, fs};

const DESKTOP: &str = "Library/Application Support/Claude/claude-code-sessions";
const LIVE: &str = ".claude/sessions";
const OWN: &str = "desktop-chats.json";

#[derive(Debug, Clone, PartialEq, Serialize)]
pub struct Conversation {
    pub id: String,
    pub title: String,
    /// 所屬的專案資料夾；沒有專案的（臨時資料夾、已經不在的）是空字串。
    pub folder: String,
    pub starred: bool,
    /// 最後使用的時間（毫秒）。
    pub used: u64,
    /// 已經有程式開著它；這時不能再另外叫醒。
    pub live: bool,
    #[serde(skip)]
    pub cwd: PathBuf,
    /// 桌面版的編號，用來在桌面版裡打開。
    #[serde(skip)]
    pub desktop: Option<String>,
    /// 原本使用的模式、模型和思考程度，叫醒時照樣使用。
    #[serde(skip)]
    pub options: Vec<String>,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct Own {
    pub id: String,
    pub title: String,
    pub folder: PathBuf,
    pub used: u64,
}

pub fn home() -> PathBuf {
    env::var_os("HOME").map(PathBuf::from).unwrap_or_default()
}

/// 所有沒封存的對話，最近用過的排前面。
pub fn read(home: &Path, state: &Path) -> Vec<Conversation> {
    let live: HashSet<String> = running(home).into_iter().map(|(id, _)| id).collect();
    let mut found: HashMap<String, Conversation> = HashMap::new();
    for own in own(state) {
        found.insert(
            own.id.clone(),
            Conversation {
                live: live.contains(&own.id),
                folder: project(&own.folder),
                cwd: own.folder,
                title: own.title,
                starred: false,
                used: own.used,
                desktop: None,
                options: Vec::new(),
                id: own.id,
            },
        );
    }
    for account in children(&home.join(DESKTOP)) {
        for organisation in children(&account) {
            for file in children(&organisation) {
                let name = file.file_name().unwrap_or_default().to_string_lossy().into_owned();
                if name.starts_with("local_") && name.ends_with(".json") {
                    if let Some(mut conversation) = desktop(&file) {
                        conversation.live = live.contains(&conversation.id);
                        found.insert(conversation.id.clone(), conversation);
                    }
                }
            }
        }
    }
    let mut all: Vec<Conversation> = found.into_values().collect();
    all.sort_by(|a, b| b.used.cmp(&a.used).then_with(|| a.id.cmp(&b.id)));
    all
}

fn desktop(file: &Path) -> Option<Conversation> {
    let data = json(file)?;
    let text = |key: &str| data[key].as_str().unwrap_or_default().to_string();
    let id = text("cliSessionId");
    if id.is_empty() || data["isArchived"] == true || data["scheduledTaskId"].is_string() {
        return None;
    }
    let cwd = PathBuf::from(text("cwd"));
    let origin = if text("originCwd").is_empty() { cwd.clone() } else { PathBuf::from(text("originCwd")) };
    let mut options = Vec::new();
    // 只沿用一般的模式；略過所有詢問的模式不替使用者帶過來
    let mode = text("permissionMode");
    if ["default", "acceptEdits", "plan", "auto"].contains(&mode.as_str()) {
        options.extend(["--permission-mode".into(), mode]);
    }
    for (key, flag) in [("model", "--model"), ("effort", "--effort")] {
        if !text(key).is_empty() && !text(key).starts_with('-') {
            options.extend([flag.to_string(), text(key)]);
        }
    }
    Some(Conversation {
        title: text("title"),
        folder: project(&origin),
        starred: data["isStarred"] == true,
        used: data["lastActivityAt"].as_u64().unwrap_or_default(),
        live: false,
        cwd,
        desktop: Some(text("sessionId")).filter(|id| id.starts_with("local_")),
        options,
        id,
    })
}

/// 沒有專案時桌面版會自動開一個臨時資料夾。
fn project(folder: &Path) -> String {
    let text = folder.to_string_lossy();
    if text.contains("/scratch-workspaces/") || !folder.is_dir() { String::new() } else { text.into_owned() }
}

/// 正在執行的對話，以及是不是桌面版開的。
pub fn running(home: &Path) -> Vec<(String, bool)> {
    children(&home.join(LIVE))
        .into_iter()
        .filter(|file| file.extension().is_some_and(|extension| extension == "json"))
        .filter_map(|file| {
            let data = json(&file)?;
            let pid = i32::try_from(data["pid"].as_i64()?).ok()?;
            let alive = unsafe { libc::kill(pid, 0) } == 0; // 當掉的程式會留下檔案
            alive.then(|| (data["sessionId"].as_str().unwrap_or_default().to_string(), data["entrypoint"] == "claude-desktop"))
        })
        .collect()
}

fn own(state: &Path) -> Vec<Own> {
    fs::read_to_string(state.join(OWN)).ok().and_then(|text| serde_json::from_str(&text).ok()).unwrap_or_default()
}

/// 記下從 App 開的對話，之後才找得回來；桌面版的清單裡沒有它們。
pub fn remember(state: &Path, new: Own) -> std::io::Result<()> {
    const KEEP: usize = 200;
    let mut all = own(state);
    all.retain(|own| own.id != new.id);
    all.insert(0, new);
    all.truncate(KEEP);
    let temporary = state.join(format!("{OWN}.tmp"));
    fs::write(&temporary, serde_json::to_vec_pretty(&all)?)?;
    fs::rename(temporary, state.join(OWN))
}

fn children(folder: &Path) -> Vec<PathBuf> {
    fs::read_dir(folder).map(|entries| entries.flatten().map(|entry| entry.path()).collect()).unwrap_or_default()
}

fn json(file: &Path) -> Option<Value> {
    serde_json::from_str(&fs::read_to_string(file).ok()?).ok()
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

    fn setup(name: &str) -> (PathBuf, PathBuf) {
        let home = env::temp_dir().join(format!("aad-library-{name}-{}", std::process::id()));
        let _ = fs::remove_dir_all(&home);
        let state = home.join("state");
        for folder in [home.join(DESKTOP).join("account/organisation"), home.join(LIVE), home.join("code/a"), state.clone()] {
            fs::create_dir_all(folder).unwrap();
        }
        (home, state)
    }

    fn put(home: &Path, name: &str, data: &Value) {
        fs::write(home.join(DESKTOP).join("account/organisation").join(format!("local_{name}.json")), data.to_string()).unwrap();
    }

    #[test]
    fn lists_what_the_sidebar_shows() {
        let (home, state) = setup("list");
        let a = home.join("code/a").to_string_lossy().into_owned();
        put(&home, "1", &json!({"sessionId": "local_1", "cliSessionId": "one", "title": "舊的", "cwd": a, "originCwd": a, "lastActivityAt": 1,
            "permissionMode": "auto", "model": "claude-x", "isStarred": true}));
        put(&home, "2", &json!({"cliSessionId": "two", "title": "臨時的", "cwd": "/x/scratch-workspaces/y", "lastActivityAt": 3, "permissionMode": "bypassPermissions"}));
        put(&home, "3", &json!({"cliSessionId": "three", "title": "封存的", "cwd": a, "isArchived": true}));
        put(&home, "4", &json!({"title": "還沒開始的", "cwd": a}));
        fs::write(home.join(DESKTOP).join("account/organisation/local_5.json"), "壞掉").unwrap();
        remember(&state, Own { id: "own".into(), title: "App 開的".into(), folder: a.clone().into(), used: 2 }).unwrap();
        fs::write(home.join(LIVE).join("1.json"), json!({"pid": std::process::id(), "sessionId": "one", "entrypoint": "claude-desktop"}).to_string()).unwrap();
        fs::write(home.join(LIVE).join("2.json"), json!({"pid": 99_999_999, "sessionId": "two"}).to_string()).unwrap(); // 已經不在的程式

        let all = read(&home, &state);
        assert_eq!(all.iter().map(|c| c.id.as_str()).collect::<Vec<_>>(), ["two", "own", "one"]);
        assert_eq!((all[0].folder.as_str(), all[0].live, all[0].options.len()), ("", false, 0));
        assert_eq!((all[2].folder.as_str(), all[2].live, all[2].starred), (a.as_str(), true, true));
        assert_eq!(all[2].options, ["--permission-mode", "auto", "--model", "claude-x"]);
        assert_eq!(running(&home), [("one".to_string(), true)]);
        fs::remove_dir_all(home).unwrap();
    }

    #[test]
    fn remembering_again_moves_it_to_the_front() {
        let (home, state) = setup("own");
        let entry = |id: &str, used| Own { id: id.into(), title: id.into(), folder: "/a".into(), used };
        for (id, used) in [("a", 1), ("b", 2), ("a", 3)] {
            remember(&state, entry(id, used)).unwrap();
        }
        assert_eq!(own(&state), [entry("a", 3), entry("b", 2)]);
        fs::remove_dir_all(home).unwrap();
    }
}

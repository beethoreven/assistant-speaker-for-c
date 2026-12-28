//! 這台電腦上已經有的對話：Claude 桌面版的清單，加上這個 App 以前在背景開的。
//!
//! 桌面版的清單檔沒有公開的格式說明，所以每個欄位都可能不見；讀不到就少列一個，不能影響其他功能。

use serde::{Deserialize, Serialize};
use serde_json::Value;
use std::collections::{HashMap, HashSet};
use std::path::{Path, PathBuf};
use std::time::{Duration, UNIX_EPOCH};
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
    /// 已經有程式開著它。
    pub live: bool,
    /// 桌面版的編號，用來在桌面版裡打開。
    #[serde(skip)]
    pub desktop: Option<String>,
    #[serde(skip)]
    pub archived: bool,
}

/// 以前的版本在背景開的對話，桌面版的清單裡沒有。在 Claude 裡打開過一次，就會進那個清單。
#[derive(Deserialize)]
struct Own {
    id: String,
    title: String,
    folder: PathBuf,
    used: u64,
}

/// 看起來是不是對話的編號。編號會放進打開 Claude 的連結，而它是從檔案讀來的。
fn proper(id: &str) -> bool {
    id.len() <= 64 && id.starts_with(|letter: char| letter.is_ascii_alphanumeric()) && id.chars().all(|letter| letter.is_ascii_alphanumeric() || "-_".contains(letter))
}

pub fn home() -> PathBuf {
    env::var_os("HOME").map(PathBuf::from).unwrap_or_default()
}

/// 所有沒封存的對話，最近用過的排前面；以及已經封存、不在清單上的。
pub fn read(home: &Path, state: &Path) -> (Vec<Conversation>, HashSet<String>) {
    let live = running(home);
    let mut found: HashMap<String, Conversation> = HashMap::new();
    let mut archived: HashSet<String> = HashSet::new();
    for account in children(&home.join(DESKTOP)) {
        for organisation in children(&account) {
            for file in children(&organisation) {
                let name = file.file_name().unwrap_or_default().to_string_lossy().into_owned();
                if name.starts_with("local_") && name.ends_with(".json") {
                    let Some(mut conversation) = desktop(&file) else { continue };
                    if conversation.archived {
                        archived.insert(conversation.id);
                        continue;
                    }
                    conversation.live = live.contains(&conversation.id);
                    found.insert(conversation.id.clone(), conversation);
                }
            }
        }
    }
    archived.retain(|id| !found.contains_key(id));
    for own in own(state) {
        if archived.contains(&own.id) || found.contains_key(&own.id) {
            continue; // 在 Claude 裡打開過，以那邊的為準
        }
        found.insert(
            own.id.clone(),
            Conversation {
                live: live.contains(&own.id),
                folder: project(&own.folder),
                title: own.title,
                starred: false,
                used: own.used,
                desktop: None,
                archived: false,
                id: own.id,
            },
        );
    }
    let mut all: Vec<Conversation> = found.into_values().collect();
    all.sort_by(|a, b| b.used.cmp(&a.used).then_with(|| a.id.cmp(&b.id)));
    (all, archived)
}

fn desktop(file: &Path) -> Option<Conversation> {
    let data = json(file)?;
    let text = |key: &str| data[key].as_str().unwrap_or_default().to_string();
    let id = text("cliSessionId");
    if !proper(&id) || data["scheduledTaskId"].is_string() {
        return None;
    }
    let cwd = PathBuf::from(text("cwd"));
    let origin = if text("originCwd").is_empty() { cwd } else { PathBuf::from(text("originCwd")) };
    Some(Conversation {
        title: text("title"),
        folder: project(&origin),
        starred: data["isStarred"] == true,
        used: data["lastActivityAt"].as_u64().unwrap_or_default(),
        live: false,
        desktop: Some(text("sessionId")).filter(|id| id.starts_with("local_") && proper(id)),
        archived: data["isArchived"] == true,
        id,
    })
}

/// 沒有專案時桌面版會自動開一個臨時資料夾。
fn project(folder: &Path) -> String {
    let text = folder.to_string_lossy();
    if text.contains("/scratch-workspaces/") || !folder.is_dir() { String::new() } else { text.into_owned() }
}

/// 正在執行的對話，不管是誰開的。
pub fn running(home: &Path) -> HashSet<String> {
    children(&home.join(LIVE))
        .into_iter()
        .filter(|file| file.extension().is_some_and(|extension| extension == "json"))
        .filter_map(|file| {
            let data = json(&file)?;
            let pid = i32::try_from(data["pid"].as_i64()?).ok()?;
            let alive = unsafe { libc::kill(pid, 0) } == 0 && !reused(pid, &file); // 當掉的程式會留下檔案
            alive.then(|| data["sessionId"].as_str().unwrap_or_default().to_string())
        })
        .collect()
}

/// 這個編號是不是已經給了別的程式：檔案是對話開著的時候寫的，寫完之後才開始的程式就不是它。
fn reused(pid: i32, file: &Path) -> bool {
    let written = fs::metadata(file).and_then(|data| data.modified()).ok().and_then(|time| time.duration_since(UNIX_EPOCH).ok());
    matches!((began(pid), written), (Some(began), Some(written)) if began > written + Duration::from_secs(1))
}

/// 程式是什麼時候開始的；問不到就是 `None`。
#[cfg(target_os = "macos")]
fn began(pid: i32) -> Option<Duration> {
    let mut info: libc::proc_bsdinfo = unsafe { std::mem::zeroed() };
    let size = size_of::<libc::proc_bsdinfo>() as i32;
    let read = unsafe { libc::proc_pidinfo(pid, libc::PROC_PIDTBSDINFO, 0, std::ptr::from_mut(&mut info).cast(), size) };
    (read == size).then(|| Duration::new(info.pbi_start_tvsec, info.pbi_start_tvusec as u32 * 1000))
}

#[cfg(not(target_os = "macos"))]
fn began(_pid: i32) -> Option<Duration> {
    None
}

fn own(state: &Path) -> Vec<Own> {
    let all: Vec<Own> = fs::read_to_string(state.join(OWN)).ok().and_then(|text| serde_json::from_str(&text).ok()).unwrap_or_default();
    all.into_iter().filter(|own| proper(&own.id)).collect()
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
        let home = env::temp_dir().join(format!("desktop-library-{name}-{}", std::process::id()));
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
        put(&home, "1", &json!({"sessionId": "local_1", "cliSessionId": "one", "title": "舊的", "cwd": a, "originCwd": a, "lastActivityAt": 1, "isStarred": true}));
        put(&home, "2", &json!({"cliSessionId": "two", "title": "臨時的", "cwd": "/x/scratch-workspaces/y", "lastActivityAt": 3}));
        put(&home, "3", &json!({"cliSessionId": "three", "title": "封存的", "cwd": a, "isArchived": true}));
        put(&home, "4", &json!({"title": "還沒開始的", "cwd": a}));
        fs::write(home.join(DESKTOP).join("account/organisation/local_5.json"), "壞掉").unwrap();
        let own = |id: &str| json!({"id": id, "title": "以前在背景開的", "folder": a, "used": 2});
        fs::write(state.join(OWN), json!([own("own"), own("one"), own("three")]).to_string()).unwrap(); // 後兩個在 Claude 裡打開過，以那邊的為準
        fs::write(home.join(LIVE).join("1.json"), json!({"pid": std::process::id(), "sessionId": "one", "entrypoint": "claude-desktop"}).to_string()).unwrap();
        fs::write(home.join(LIVE).join("2.json"), json!({"pid": 99_999_999, "sessionId": "two"}).to_string()).unwrap(); // 已經不在的程式
        let left = home.join(LIVE).join("3.json"); // 編號被別的程式拿去用了：檔案比那支程式還舊
        fs::write(&left, json!({"pid": std::process::id(), "sessionId": "own"}).to_string()).unwrap();
        fs::File::options().write(true).open(&left).unwrap().set_modified(UNIX_EPOCH + Duration::from_secs(1)).unwrap();
        put(&home, "6", &json!({"cliSessionId": "one", "cwd": a, "isArchived": true})); // 同一個對話還有一份沒封存

        let (all, archived) = read(&home, &state);
        assert_eq!(archived.into_iter().collect::<Vec<_>>(), ["three"]);
        assert!(!all[1].live);
        assert_eq!(all.iter().map(|c| c.id.as_str()).collect::<Vec<_>>(), ["two", "own", "one"]);
        assert_eq!((all[0].folder.as_str(), all[0].live, all[0].desktop.as_deref()), ("", false, None));
        assert_eq!((all[2].folder.as_str(), all[2].live, all[2].starred), (a.as_str(), true, true));
        assert_eq!(all[2].desktop.as_deref(), Some("local_1"));
        assert_eq!(running(&home), HashSet::from(["one".to_string()]));
        fs::remove_dir_all(home).unwrap();
    }

    /// windows/tests/StoreTests.cs 有同一組。
    #[test]
    fn what_does_not_look_like_a_number_is_not_a_conversation() {
        for id in ["3f9a1c52-7b0e-4d8f-a6c1-90e2b4d7f815", "one", "a_1"] {
            assert!(proper(id), "{id}");
        }
        for id in ["", "-", "--model", "-p", "a b", "a\n", "a=b", "a/b", "一", &"a".repeat(65)] {
            assert!(!proper(id), "{id}");
        }
        let (home, state) = setup("proper");
        put(&home, "1", &json!({"cliSessionId": "--model", "title": "桌面版的"}));
        fs::write(state.join(OWN), r#"[{"id": "--model", "title": "a", "folder": "/a", "used": 1}, {"id": "own", "title": "b", "folder": "/a", "used": 2}]"#).unwrap();
        assert_eq!(read(&home, &state).0.into_iter().map(|c| c.id).collect::<Vec<_>>(), ["own"]);
        fs::remove_dir_all(home).unwrap();
    }
}

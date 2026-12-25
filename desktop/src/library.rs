//! 這台電腦上已經有的對話：Claude 桌面版的清單，加上從這個 App 開的。
//!
//! 桌面版的清單檔沒有公開的格式說明，所以每個欄位都可能不見；讀不到就少列一個，不能影響其他功能。

use serde::{Deserialize, Serialize};
use serde_json::Value;
use std::collections::{BTreeMap, HashMap, HashSet};
use std::path::{Path, PathBuf};
use std::time::{Duration, Instant, UNIX_EPOCH};
use std::{env, fs};

const DESKTOP: &str = "Library/Application Support/Claude/claude-code-sessions";
const LIVE: &str = ".claude/sessions";
const OWN: &str = "desktop-chats.json";
/// 背景裡的對話閒置這麼久就放掉，下次說話再叫醒。
const HOLD: Duration = Duration::from_secs(600);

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
    #[serde(skip)]
    pub archived: bool,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct Own {
    pub id: String,
    pub title: String,
    pub folder: PathBuf,
    pub used: u64,
}

/// 看起來是不是對話的編號。編號會變成 `claude` 指令的參數，而它是從檔案讀來的：`-` 開頭的會被當成選項。
pub fn proper(id: &str) -> bool {
    id.len() <= 64 && id.starts_with(|letter: char| letter.is_ascii_alphanumeric()) && id.chars().all(|letter| letter.is_ascii_alphanumeric() || "-_".contains(letter))
}

pub fn home() -> PathBuf {
    env::var_os("HOME").map(PathBuf::from).unwrap_or_default()
}

/// 所有沒封存的對話，最近用過的排前面；以及已經封存、不在清單上的。
pub fn read(home: &Path, state: &Path) -> (Vec<Conversation>, HashSet<String>) {
    let live: HashSet<String> = running(home).into_iter().map(|(id, _)| id).collect();
    let mut found: HashMap<String, Conversation> = HashMap::new();
    let mut archived: HashSet<String> = HashSet::new();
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
                archived: false,
                id: own.id,
            },
        );
    }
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
        archived: data["isArchived"] == true,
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
            let alive = unsafe { libc::kill(pid, 0) } == 0 && !reused(pid, &file); // 當掉的程式會留下檔案
            alive.then(|| (data["sessionId"].as_str().unwrap_or_default().to_string(), data["entrypoint"] == "claude-desktop"))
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

/// 由這個 App 在背景開著的對話，以及從什麼時候開始沒事做。名單存在狀態資料夾，App 重開之後才記得要放手。
#[derive(Default)]
pub struct Held(BTreeMap<String, Option<Instant>>);

impl Held {
    /// 放回上次關掉 App 時的名單，閒置時間從現在重新算。已經結束的，下一次整理就會拿掉。
    pub fn restore(saved: Vec<String>, now: Instant) -> Self {
        Self(saved.into_iter().filter(|id| proper(id)).map(|id| (id, Some(now))).collect())
    }

    pub fn ids(&self) -> Vec<String> {
        self.0.keys().cloned().collect()
    }

    pub fn has(&self, id: &str) -> bool {
        self.0.contains_key(id)
    }

    pub fn add(&mut self, id: &str) {
        self.0.insert(id.into(), None);
    }

    /// 從名單拿掉；回傳背景那一個是不是還在、要不要放手。
    pub fn remove(&mut self, id: &str, running: &[(String, bool)]) -> bool {
        self.0.remove(id).is_some() && behind(id, running)
    }

    /// 現在該放手的，並從名單拿掉：閒置太久，或使用者已經在 Claude 裡打開同一個。
    pub fn done(&mut self, running: &[(String, bool)], busy: impl Fn(&str) -> bool, now: Instant) -> Vec<String> {
        let mut done = Vec::new();
        self.0.retain(|id, idle| {
            if !behind(id, running) {
                return false; // 已經自己結束了
            }
            if busy(id) {
                *idle = None;
                return true;
            }
            let since = *idle.get_or_insert(now);
            let elsewhere = running.iter().any(|(other, desktop)| other == id && *desktop);
            if elsewhere || now.saturating_duration_since(since) > HOLD {
                done.push(id.clone());
                return false;
            }
            true
        });
        done
    }
}

/// 背景那一個還在。只剩桌面版開著的不是這個 App 開的，不能替使用者停掉。
fn behind(id: &str, running: &[(String, bool)]) -> bool {
    running.iter().any(|(other, desktop)| other == id && !*desktop)
}

fn own(state: &Path) -> Vec<Own> {
    let all: Vec<Own> = fs::read_to_string(state.join(OWN)).ok().and_then(|text| serde_json::from_str(&text).ok()).unwrap_or_default();
    all.into_iter().filter(|own| proper(&own.id)).collect()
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
    use crate::store;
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
        let left = home.join(LIVE).join("3.json"); // 編號被別的程式拿去用了：檔案比那支程式還舊
        fs::write(&left, json!({"pid": std::process::id(), "sessionId": "own"}).to_string()).unwrap();
        fs::File::options().write(true).open(&left).unwrap().set_modified(UNIX_EPOCH + Duration::from_secs(1)).unwrap();
        put(&home, "6", &json!({"cliSessionId": "one", "cwd": a, "isArchived": true})); // 同一個對話還有一份沒封存

        let (all, archived) = read(&home, &state);
        assert_eq!(archived.into_iter().collect::<Vec<_>>(), ["three"]);
        assert!(!all[1].live);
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

    /// windows/tests/StoreTests.cs 有同一組。
    #[test]
    fn what_would_be_read_as_an_option_is_not_a_conversation() {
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
        assert_eq!(Held::restore(vec!["--model".into(), "own".into()], Instant::now()).ids(), ["own"]);
        fs::remove_dir_all(home).unwrap();
    }

    #[test]
    fn a_conversation_held_in_the_background_is_still_let_go_after_a_restart() {
        let (home, state) = setup("held");
        let running: Vec<(String, bool)> = [("a", false), ("b", false), ("b", true), ("c", true)].map(|(id, desktop)| (id.to_string(), desktop)).into();
        let mut before = Held::default();
        for id in ["a", "b", "c", "d"] {
            before.add(id);
        }
        store::save_held(&state, &before.ids()).unwrap();

        let start = Instant::now();
        let mut after = Held::restore(store::load_held(&state), start);
        assert_eq!(after.ids(), ["a", "b", "c", "d"]); // 先全部放回，整理的時候才拿掉，檔案才會跟著更新
        assert_eq!(after.done(&running, |_| false, start), ["b"]); // 使用者已經在 Claude 裡打開
        assert_eq!(after.ids(), ["a"]); // c 只剩桌面版開著，d 已經結束：都不是這個 App 的，不留在名單上
        assert!(after.done(&running, |_| false, start + HOLD).is_empty()); // 從重開那一刻重新算
        assert_eq!(after.done(&running, |_| false, start + HOLD + Duration::from_secs(1)), ["a"]);
        assert!(after.ids().is_empty());

        fs::write(state.join("desktop-held.json"), "{").unwrap();
        assert!(store::load_held(&state).is_empty() && store::load_held(&home.join("沒有")).is_empty());
        fs::remove_dir_all(home).unwrap();
    }

    #[test]
    fn work_in_progress_is_not_let_go_and_neither_is_what_only_claude_has_open() {
        let start = Instant::now();
        let after = |seconds| start + Duration::from_secs(seconds);
        let background = [("a".to_string(), false)];
        let mut held = Held::default();
        held.add("a");
        held.done(&background, |_| false, start);
        assert!(held.done(&background, |_| true, after(700)).is_empty());
        assert!(held.done(&background, |_| false, after(1300)).is_empty()); // 做完了才開始算
        assert!(held.done(&[("a".to_string(), true)], |_| false, after(1901)).is_empty()); // 背景那一個自己結束了，剩下的是使用者開的
        assert!(!held.has("a"));
        held.add("a");
        held.add("b");
        assert!(held.remove("a", &[("a".to_string(), false), ("a".to_string(), true)])); // 在 Claude 裡打開之前先放手
        assert!(!held.remove("b", &[("b".to_string(), true)]));
        assert!(held.ids().is_empty());
    }
}

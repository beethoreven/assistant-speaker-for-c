//! 狀態資料夾裡的東西：角色列表與這個 App 的設定。

use crate::face::Profile;
use serde::{Deserialize, Serialize};
use std::fs;
use std::io;
use std::path::{Path, PathBuf};
use std::time::SystemTime;

/// 跟 assistant-arthur 其他程式共用的狀態資料夾。
pub fn state_dir() -> PathBuf {
    let base = std::env::var_os("XDG_STATE_HOME").filter(|v| !v.is_empty()).map(PathBuf::from);
    base.unwrap_or_else(|| {
        #[allow(deprecated)] // 只在很舊的 Windows 版本上有問題，新版 Rust 已修正
        let home = std::env::home_dir().unwrap_or_else(|| PathBuf::from("."));
        home.join(".local").join("state")
    })
    .join("assistant-arthur")
}

/// 準備好狀態資料夾：只有自己進得去，裡面有使用者說過的話。已經在的也改，以前的版本照系統的預設。
/// 背景服務也會建立同一個資料夾，規則一樣（assistant_arthur/state.py 的 private_folder）。
pub fn prepare(state: &Path) -> io::Result<()> {
    fs::create_dir_all(state)?;
    #[cfg(unix)]
    {
        use std::os::unix::fs::PermissionsExt;
        if fs::metadata(state)?.permissions().mode() & 0o777 != 0o700 {
            let _ = fs::set_permissions(state, fs::Permissions::from_mode(0o700)); // 放在不支援權限的磁碟上，照樣要能用
        }
    }
    Ok(())
}

/// 一個角色：`avatars/<代號>/` 裡有 `character.p2lrt`，個性寫在 `profile.json`（可省略）。
#[derive(Debug, Clone)]
pub struct Avatar {
    pub id: String,
    pub name: String,
    pub model: PathBuf,
    pub profile: Profile,
    /// 角色檔的修改時間：沒變就不用重新載入。
    pub stamp: Option<SystemTime>,
    /// 個性檔讀不懂的原因。
    pub problem: Option<String>,
}

pub fn avatars(state: &Path) -> Vec<Avatar> {
    let Ok(entries) = fs::read_dir(state.join("avatars")) else { return Vec::new() };
    let mut found: Vec<Avatar> = entries.flatten().filter_map(|entry| load_avatar(&entry.path())).collect();
    found.sort_by(|a, b| a.id.cmp(&b.id));
    found
}

/// 個性檔讀不懂、上一次還沒說過的，一個角色一行。
pub fn problems(now: &[Avatar], before: &[Avatar]) -> Vec<String> {
    now.iter()
        .filter_map(|avatar| {
            let problem = avatar.problem.as_ref()?;
            let told = before.iter().any(|old| old.id == avatar.id && old.problem.as_ref() == Some(problem));
            (!told).then(|| format!("角色 {} 的個性檔讀不懂，先用預設的個性：{problem}", avatar.id))
        })
        .collect()
}

fn load_avatar(folder: &Path) -> Option<Avatar> {
    let id = folder.file_name()?.to_str()?.to_string();
    let model = folder.join("character.p2lrt");
    if id.starts_with('.') || !model.is_file() {
        return None;
    }
    let (profile, problem) = match personality(&folder.join("profile.json")) {
        Ok(profile) => (profile, None),
        Err(problem) => (Profile::default(), Some(problem)),
    };
    let name = if profile.name.is_empty() { id.clone() } else { profile.name.clone() };
    let stamp = fs::metadata(&model).and_then(|data| data.modified()).ok();
    Some(Avatar { id, name, model, profile, stamp, problem })
}

/// 個性檔可以沒有。寫壞時照樣能用這個角色，只是回到預設個性。原因只說在哪一行，不帶檔案的內容：serde 的說明裡可能有。
fn personality(place: &Path) -> Result<Profile, String> {
    match fs::read_to_string(place) {
        Ok(text) => serde_json::from_str(&text).map_err(|error| format!("第 {} 行{}不對", error.line(), if error.is_data() { "內容" } else { "格式" })),
        Err(error) if error.kind() == io::ErrorKind::NotFound => Ok(Profile::default()),
        Err(error) => Err(error.to_string()),
    }
}

const QUEUE: &str = "desktop-queue.json";
const HELD: &str = "desktop-held.json";
const LOADING: &str = "desktop-loading.json";

/// 還沒確定送到的話。App 重開之後列出來，由使用者決定要不要送。
pub fn save_queue<T: Serialize>(state: &Path, queue: &[T]) -> io::Result<()> {
    save_list(state, QUEUE, queue)
}

pub fn load_queue<T: for<'a> Deserialize<'a>>(state: &Path) -> Vec<T> {
    load_list(state, QUEUE)
}

/// 這個 App 在背景開著的對話。這是執行狀態，不是設定，不用備份。
pub fn save_held(state: &Path, ids: &[String]) -> io::Result<()> {
    save_list(state, HELD, ids)
}

pub fn load_held(state: &Path) -> Vec<String> {
    load_list(state, HELD)
}

/// 正在載入的角色。一樣是執行狀態，不用備份。
pub fn save_loading(state: &Path, id: Option<&str>) -> io::Result<()> {
    save_list(state, LOADING, id.as_slice())
}

pub fn load_loading(state: &Path) -> Option<String> {
    load_list(state, LOADING).into_iter().next()
}

fn save_list<T: Serialize>(state: &Path, name: &str, list: &[T]) -> io::Result<()> {
    prepare(state)?;
    let temporary = state.join(format!("{name}.tmp"));
    fs::write(&temporary, serde_json::to_vec_pretty(list)?)?;
    fs::rename(temporary, state.join(name))
}

fn load_list<T: for<'a> Deserialize<'a>>(state: &Path, name: &str) -> Vec<T> {
    fs::read_to_string(state.join(name)).ok().and_then(|text| serde_json::from_str(&text).ok()).unwrap_or_default()
}

/// 正在載入哪個角色。有些角色檔會讓引擎整個當掉，App 跟著不見，每次打開都再當一次：載入前先記下來，打開時還留著的就是那一個。
pub struct Loading {
    now: Option<String>,
    stuck: Option<String>,
}

impl Loading {
    /// `left`：上次留下來的。
    pub fn new(left: Option<String>) -> Self {
        Self { now: None, stuck: left }
    }

    /// 上次載入到一半 App 就不見了的角色。使用者自己選角色之前，都不載入它。
    pub fn stuck(&self) -> Option<&str> {
        self.stuck.as_deref()
    }

    /// 要存起來的。
    pub fn id(&self) -> Option<&str> {
        self.now.as_deref().or(self.stuck.as_deref())
    }

    pub fn begin(&mut self, id: &str) {
        self.now = Some(id.to_string());
        self.stuck = None;
    }

    /// 載入好了，或正常地說載入不了。後來又換了別的角色，就等那一個做完。
    pub fn done(&mut self, id: &str) {
        if self.now.as_deref() == Some(id) {
            self.now = None;
        }
    }

    /// App 正常結束：載入到一半的不算出錯。
    pub fn end(&mut self) {
        self.now = None;
    }

    pub fn told(name: &str) -> String {
        format!("上次載入「{name}」的時候，App 沒有正常結束，這次先不載入。要再試一次，就自己選它。")
    }
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
#[serde(default)]
pub struct Settings {
    pub avatar: String,
    pub visible: bool,
    pub on_top: bool,
    /// 視窗左下角的位置；沒有就放在螢幕右下角。
    pub position: Option<[f64; 2]>,
    /// 視窗寬度（點），高度依比例。
    pub width: f64,
}

impl Default for Settings {
    fn default() -> Self {
        Self { avatar: String::new(), visible: true, on_top: true, position: None, width: 250.0 }
    }
}

impl Settings {
    fn path(state: &Path) -> PathBuf {
        state.join("desktop.json")
    }

    pub fn load(state: &Path) -> Self {
        fs::read_to_string(Self::path(state)).ok().and_then(|text| serde_json::from_str(&text).ok()).unwrap_or_default()
    }

    /// 先寫暫存檔再換名，寫到一半被中斷也不會留下壞掉的設定。
    pub fn save(&self, state: &Path) -> io::Result<()> {
        prepare(state)?;
        let temporary = state.join("desktop.json.tmp");
        fs::write(&temporary, serde_json::to_vec_pretty(self)?)?;
        fs::rename(temporary, Self::path(state))
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn folder(name: &str) -> PathBuf {
        let path = std::env::temp_dir().join(format!("aad-{name}-{}", std::process::id()));
        let _ = fs::remove_dir_all(&path);
        fs::create_dir_all(&path).unwrap();
        path
    }

    #[test]
    fn lists_only_folders_that_hold_a_model() {
        let state = folder("list");
        for id in ["b", "a", "empty"] {
            fs::create_dir_all(state.join("avatars").join(id)).unwrap();
        }
        fs::write(state.join("avatars/a/character.p2lrt"), b"x").unwrap();
        fs::write(state.join("avatars/b/character.p2lrt"), b"x").unwrap();
        fs::write(state.join("avatars/a/profile.json"), r#"{"name": "金髮"}"#).unwrap();
        fs::write(state.join("avatars/b/profile.json"), "壞掉的檔案").unwrap();
        let names: Vec<String> = avatars(&state).into_iter().map(|a| a.name).collect();
        assert_eq!(names, ["金髮", "b"]);
        fs::remove_dir_all(state).unwrap();
    }

    /// windows/tests/StoreTests.cs 有同一組：兩個平台寫的原因一樣，只有表格裡面的 null，那邊說不出在哪一行。
    #[test]
    fn a_profile_it_cannot_read_is_told_once_without_what_was_written() {
        for (text, reason) in [
            ("壞掉的檔案", "第 1 行格式不對"),
            ("{\n  \"name\": \"小青\",\n  \"front_only\": \"不要\"\n}", "第 3 行內容不對"),
            (r#"{"name": null}"#, "第 1 行內容不對"),
            ("null", "第 1 行內容不對"),
            (r#"{"limits": {"ParamMouthForm": null}}"#, "第 1 行內容不對"),
            (r#"{"replace": {"微笑": null}}"#, "第 1 行內容不對"),
            (r#"{"expressions": {"認可": null}}"#, "第 1 行內容不對"),
        ] {
            let state = folder("profile");
            for id in ["a", "b"] {
                fs::create_dir_all(state.join("avatars").join(id)).unwrap();
                fs::write(state.join("avatars").join(id).join("character.p2lrt"), b"x").unwrap();
            }
            let before = avatars(&state);
            assert!(problems(&before, &[]).is_empty()); // 本來就可以沒有這個檔案
            let file = state.join("avatars/b/profile.json");
            fs::write(&file, text).unwrap();
            let broken = avatars(&state);
            assert_eq!(problems(&broken, &before), [format!("角色 b 的個性檔讀不懂，先用預設的個性：{reason}")]);
            assert_eq!((broken[1].name.as_str(), broken[1].profile.front_only), ("b", true));
            assert!(problems(&avatars(&state), &broken).is_empty()); // 同一個壞檔，再讀一次不用再說
            fs::write(&file, r#"{"name": "小紅"}"#).unwrap();
            assert!(problems(&avatars(&state), &broken).is_empty());
            fs::remove_dir_all(state).unwrap();
        }
    }

    #[test]
    fn settings_survive_a_restart_and_a_broken_file() {
        let state = folder("settings");
        assert_eq!(Settings::load(&state), Settings::default());
        let changed = Settings { avatar: "a".into(), on_top: false, position: Some([12.0, 34.0]), ..Settings::default() };
        changed.save(&state).unwrap();
        assert_eq!(Settings::load(&state), changed);
        fs::write(state.join("desktop.json"), "{").unwrap();
        assert_eq!(Settings::load(&state), Settings::default());
        fs::remove_dir_all(state).unwrap();
    }

    /// windows/tests/StoreTests.cs 有同一組。
    #[test]
    fn a_character_the_app_did_not_survive_loading_waits_to_be_picked() {
        let state = folder("loading");
        let open = || Loading::new(load_loading(&state)); // 重新打開 App
        let save = |loading: &Loading| save_loading(&state, loading.id()).unwrap();
        assert_eq!(open().stuck(), None);
        let mut loading = open();
        loading.begin("a");
        save(&loading); // 載入到一半，App 就不見了
        assert_eq!(open().stuck(), Some("a"));
        assert_eq!(open().stuck(), Some("a")); // 還沒有人選它，再打開也一樣先不載入

        let mut loading = open();
        loading.begin("a"); // 使用者自己選了它，再試一次
        assert_eq!(loading.stuck(), None);
        save(&loading);
        assert_eq!(open().stuck(), Some("a")); // 又失敗了
        loading.done("a"); // 這次有載入好，或正常地說載入不了
        save(&loading);
        assert_eq!(open().stuck(), None);

        loading.begin("a");
        loading.begin("b");
        loading.done("a"); // 前一個做完，後一個還在載入
        save(&loading);
        assert_eq!(open().stuck(), Some("b"));
        loading.end(); // 載入到一半，使用者自己結束的，不算出錯
        save(&loading);
        assert_eq!(open().stuck(), None);

        save_loading(&state, Some("a")).unwrap();
        let mut loading = open();
        loading.end(); // 上次留下的，這次沒有人選它就結束了
        save(&loading);
        assert_eq!(open().stuck(), Some("a"));
        assert_eq!(Loading::told("小青"), "上次載入「小青」的時候，App 沒有正常結束，這次先不載入。要再試一次，就自己選它。");
        fs::write(state.join("desktop-loading.json"), "{").unwrap();
        assert_eq!(open().stuck(), None);
        fs::remove_dir_all(state).unwrap();
    }
}

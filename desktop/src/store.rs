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

/// 一個角色：`avatars/<代號>/` 裡有 `character.p2lrt`，個性寫在 `profile.json`（可省略）。
#[derive(Debug, Clone)]
pub struct Avatar {
    pub id: String,
    pub name: String,
    pub model: PathBuf,
    pub profile: Profile,
    /// 角色檔的修改時間：沒變就不用重新載入。
    pub stamp: Option<SystemTime>,
}

pub fn avatars(state: &Path) -> Vec<Avatar> {
    let Ok(entries) = fs::read_dir(state.join("avatars")) else { return Vec::new() };
    let mut found: Vec<Avatar> = entries.flatten().filter_map(|entry| load_avatar(&entry.path())).collect();
    found.sort_by(|a, b| a.id.cmp(&b.id));
    found
}

fn load_avatar(folder: &Path) -> Option<Avatar> {
    let id = folder.file_name()?.to_str()?.to_string();
    let model = folder.join("character.p2lrt");
    if id.starts_with('.') || !model.is_file() {
        return None;
    }
    // 個性檔寫壞時照樣能用這個角色，只是回到預設個性
    let profile = match fs::read_to_string(folder.join("profile.json")) {
        Ok(text) => serde_json::from_str(&text).unwrap_or_else(|error| {
            eprintln!("{id} 的 profile.json 讀不懂，改用預設個性：{error}");
            Profile::default()
        }),
        Err(_) => Profile::default(),
    };
    let name = if profile.name.is_empty() { id.clone() } else { profile.name.clone() };
    let stamp = fs::metadata(&model).and_then(|data| data.modified()).ok();
    Some(Avatar { id, name, model, profile, stamp })
}

/// 還沒確定送到的話，App 重開之後接著送。
pub fn save_queue<T: Serialize>(state: &Path, queue: &[T]) -> io::Result<()> {
    fs::create_dir_all(state)?;
    let temporary = state.join("desktop-queue.json.tmp");
    fs::write(&temporary, serde_json::to_vec_pretty(queue)?)?;
    fs::rename(temporary, state.join("desktop-queue.json"))
}

pub fn load_queue<T: for<'a> Deserialize<'a>>(state: &Path) -> Vec<T> {
    fs::read_to_string(state.join("desktop-queue.json")).ok().and_then(|text| serde_json::from_str(&text).ok()).unwrap_or_default()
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
        fs::create_dir_all(state)?;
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
}

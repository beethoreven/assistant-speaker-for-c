//! 紀錄檔：從 Finder 打開或登入時自動打開的 App，錯誤沒有別的地方看。對應 windows/app/App.cs 的 `Log`，檔名、寫法和大小上限一樣。
//!
//! 只寫出了什麼問題，不能寫使用者說的話。

use crate::store;
use std::fmt::Display;
use std::fs::{self, OpenOptions};
use std::io::Write;
use std::path::Path;

const LIMIT: u64 = 256 * 1024;

pub fn log(problem: impl Display) {
    eprintln!("{problem}"); // 從終端機執行時直接看得到
    write(&store::state_dir(), problem);
}

/// 寫不進去就算了。資料夾不在時不建立：移除之後不能又長出來。
fn write(state: &Path, problem: impl Display) {
    let place = state.join("desktop.log");
    if fs::metadata(&place).is_ok_and(|file| file.len() > LIMIT) {
        let _ = fs::remove_file(&place);
    }
    let line = format!("{} {} {problem}\n", now(), env!("CARGO_PKG_VERSION"));
    if let Ok(mut file) = OpenOptions::new().create(true).append(true).open(&place) {
        let _ = file.write_all(line.as_bytes()); // 整行一次寫，兩條執行緒同時寫也不會混在一起
    }
}

/// 這台電腦的時間。標準函式庫只有世界標準時間。
fn now() -> String {
    let mut local: libc::tm = unsafe { std::mem::zeroed() };
    unsafe {
        let now = libc::time(std::ptr::null_mut());
        libc::localtime_r(&raw const now, &raw mut local);
    }
    let (year, month) = (local.tm_year + 1900, local.tm_mon + 1);
    format!("{year:04}-{month:02}-{:02} {:02}:{:02}:{:02}", local.tm_mday, local.tm_hour, local.tm_min, local.tm_sec)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn problems_are_dated_and_a_long_log_starts_over() {
        let state = std::env::temp_dir().join(format!("desktop-log-{}", std::process::id()));
        let _ = fs::remove_dir_all(&state);
        write(&state, "移除之後");
        assert!(!state.exists());

        fs::create_dir_all(&state).unwrap();
        write(&state, "第一件");
        write(&state, "第二件");
        let place = state.join("desktop.log");
        let text = fs::read_to_string(&place).unwrap();
        let shape: String = text.chars().map(|letter| if letter.is_ascii_digit() { '0' } else { letter }).collect();
        let version = env!("CARGO_PKG_VERSION").replace(|letter: char| letter.is_ascii_digit(), "0");
        assert_eq!(shape, format!("0000-00-00 00:00:00 {version} 第一件\n0000-00-00 00:00:00 {version} 第二件\n"));

        fs::write(&place, vec![b'x'; LIMIT as usize + 1]).unwrap();
        write(&state, "第三件");
        assert_eq!(fs::read_to_string(&place).unwrap().lines().count(), 1);
        assert!(fs::metadata(&place).unwrap().len() < 100);
        fs::remove_dir_all(state).unwrap();
    }
}

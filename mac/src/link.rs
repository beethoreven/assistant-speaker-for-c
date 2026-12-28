//! 這支程式的另外兩種用法，由 Claude Code 啟動：
//!
//! - `--bridge`：一個對話開著的期間都在執行，把使用者在 App 裡說的話帶進那個對話。
//! - `--ask`：Claude 要使用者選擇或允許時執行，等使用者在 App 裡回答。
//!
//! App 沒開時，兩種都不影響 Claude：前者安靜地等 App 打開，後者立刻結束，由 Claude 自己的視窗詢問。

use crate::control::socket_path;
use crate::protocol::{AskInfo, SessionEvent, SessionInfo};
use crate::store;
use serde_json::{Value, json};
use std::io::{self, BufRead, BufReader, Read, Seek, SeekFrom, Write};
use std::os::fd::AsRawFd;
use std::os::unix::net::UnixStream;
use std::os::unix::process::CommandExt;
use std::path::PathBuf;
use std::sync::{Arc, Mutex};
use std::time::Duration;
use std::{env, fs, process, thread};

const RETRY: Duration = Duration::from_secs(5);

/// 連線的另一端是不是同一支程式。能送話、回答的連線只給自己人，別的程式不能冒充 App 或對話。
pub fn same_program(stream: &UnixStream) -> bool {
    let own = program(process::id() as i32);
    own.is_some() && own == peer(stream).and_then(program)
}

#[cfg(target_os = "macos")]
fn peer(stream: &UnixStream) -> Option<i32> {
    let mut pid: libc::pid_t = 0;
    let mut size = size_of::<libc::pid_t>() as libc::socklen_t;
    let result = unsafe {
        libc::getsockopt(stream.as_raw_fd(), libc::SOL_LOCAL, libc::LOCAL_PEERPID, std::ptr::from_mut(&mut pid).cast(), &raw mut size)
    };
    (result == 0 && pid > 0).then_some(pid)
}

#[cfg(target_os = "macos")]
fn program(pid: i32) -> Option<PathBuf> {
    let mut buffer = vec![0_u8; libc::PROC_PIDPATHINFO_MAXSIZE as usize];
    let length = unsafe { libc::proc_pidpath(pid, buffer.as_mut_ptr().cast(), buffer.len() as u32) };
    let length = usize::try_from(length).ok().filter(|length| *length > 0)?;
    Some(PathBuf::from(std::str::from_utf8(&buffer[..length]).ok()?))
}

fn connect() -> Option<UnixStream> {
    UnixStream::connect(socket_path(&store::state_dir())).ok().filter(same_program)
}

/// App 更新後，還在執行的舊程式要換成新的那一份，才會被認得。from 是還沒說的換對話之前是哪一個，說過就是空的。
fn restart_if_replaced(from: &str) {
    let current = env::current_exe().ok();
    let running = program(process::id() as i32);
    if running.as_ref().is_none_or(|path| !path.exists() || current.as_ref() != Some(path))
        && let Some(path) = env::args_os().next()
    {
        let mut arguments: Vec<_> = env::args_os().skip(1).collect();
        if from.is_empty() {
            arguments.truncate(arguments.iter().position(|argument| argument == "--from").unwrap_or(arguments.len())); // 外掛放在最後面
        }
        let _ = process::Command::new(path).args(arguments).exec();
    }
}

fn argument(name: &str) -> String {
    env::args().skip_while(|argument| argument != name).nth(1).unwrap_or_default()
}

pub fn bridge() {
    let transcript = PathBuf::from(argument("--transcript"));
    let app: Arc<Mutex<Option<UnixStream>>> = Arc::default();
    let status = Arc::new(Mutex::new("idle".to_string()));
    let mut hello = SessionInfo { session: argument("--bridge"), cwd: argument("--cwd"), title: title(&transcript), from: argument("--from") };

    // 對話 → App。標準輸入關閉代表對話結束了
    let (outgoing, last, shown, file) = (app.clone(), status.clone(), Mutex::new(hello.title.clone()), transcript.clone());
    thread::spawn(move || {
        for line in io::stdin().lines().map_while(Result::ok) {
            let Ok(event) = serde_json::from_str::<SessionEvent>(&line) else { continue };
            send(&outgoing, &event);
            if let SessionEvent::State { status } = event {
                last.lock().unwrap().clone_from(&status);
                if status != "busy" {
                    continue;
                }
                let now = title(&file);
                let mut shown = shown.lock().unwrap();
                if !now.is_empty() && now != *shown {
                    shown.clone_from(&now);
                    send(&outgoing, &SessionEvent::Title { title: now });
                }
            }
        }
        process::exit(0);
    });

    // App → 對話
    loop {
        if let Some(stream) = connect() {
            let greeting = SessionInfo { title: title(&transcript), ..hello.clone() };
            let mut line = serde_json::to_value(&greeting).unwrap_or_default();
            line["cmd"] = json!("session");
            if let Ok(reading) = stream.try_clone() {
                if writeln!(&stream, "{line}").is_ok() {
                    *app.lock().unwrap() = Some(stream); // 先報上名字，才開始轉送消息
                    hello.from.clear(); // 只說一次：之後舊的那個可能在別的視窗又打開了，對它說的話不能搬過來
                }
                send(&app, &SessionEvent::State { status: status.lock().unwrap().clone() });
                for line in BufReader::new(reading).lines().map_while(Result::ok) {
                    println!("{line}"); // 由對話裡的那一端讀取
                }
            }
            *app.lock().unwrap() = None;
        }
        thread::sleep(RETRY);
        restart_if_replaced(&hello.from);
    }
}

fn send(app: &Mutex<Option<UnixStream>>, data: &impl serde::Serialize) {
    if let (Some(stream), Ok(mut text)) = (app.lock().unwrap().as_mut(), serde_json::to_vec(data)) {
        text.push(b'\n');
        let _ = stream.write_all(&text);
    }
}

/// 對話的標題寫在對話紀錄裡，有改名就會再寫一次，所以取最後一個。
fn title(transcript: &PathBuf) -> String {
    const TAIL: u64 = 4 * 1024 * 1024;
    let read = || -> io::Result<String> {
        let mut file = fs::File::open(transcript)?;
        let length = file.metadata()?.len();
        file.seek(SeekFrom::Start(length.saturating_sub(TAIL)))?;
        let mut bytes = Vec::new();
        file.read_to_end(&mut bytes)?;
        Ok(String::from_utf8_lossy(&bytes).into_owned())
    };
    let text = read().unwrap_or_default();
    let find = |kind: &str, key: &str| {
        text.lines().rev().filter(|line| line.contains(kind)).find_map(|line| {
            let value: Value = serde_json::from_str(line).ok()?;
            (value["type"] == kind).then(|| value[key].as_str().map(str::to_string)).flatten()
        })
    };
    find("custom-title", "customTitle").or_else(|| find("ai-title", "aiTitle")).unwrap_or_default()
}

pub fn ask() {
    let mut text = String::new();
    if io::stdin().read_to_string(&mut text).is_err() {
        return;
    }
    if let Some(answer) = serde_json::from_str(&text).ok().and_then(|input| wait_for_answer(&input)) {
        println!("{answer}");
    }
}

fn wait_for_answer(input: &Value) -> Option<Value> {
    let text = |key: &str| input[key].as_str().unwrap_or_default().to_string();
    let unattended = env::var("CLAUDE_CODE_SESSION_ATTENDED").is_ok_and(|value| value == "0");
    let ask = AskInfo { session: text("session_id"), cwd: text("cwd"), tool: text("tool_name"), input: input["tool_input"].clone(), unattended };
    let mut line = serde_json::to_value(&ask).ok()?;
    line["cmd"] = json!("ask");
    let mut stream = connect()?;
    writeln!(stream, "{line}").ok()?;
    let mut reply = String::new();
    BufReader::new(stream).read_line(&mut reply).ok()?;
    let reply: Value = serde_json::from_str(&reply).ok()?;
    reply.get("answer").cloned()
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn recognises_itself_across_a_socket() {
        let (one, _other) = UnixStream::pair().unwrap();
        assert!(same_program(&one));
    }

    #[test]
    fn a_renamed_conversation_shows_its_new_name() {
        let path = env::temp_dir().join(format!("desktop-title-{}.jsonl", process::id()));
        fs::write(
            &path,
            "{\"type\":\"ai-title\",\"aiTitle\":\"舊的\"}\n{\"type\":\"user\",\"text\":\"custom-title\"}\n{\"type\":\"ai-title\",\"aiTitle\":\"新的\"}\n",
        )
        .unwrap();
        assert_eq!(title(&path), "新的");
        fs::write(&path, "{\"type\":\"custom-title\",\"customTitle\":\"自己取的\"}\n{\"type\":\"ai-title\",\"aiTitle\":\"新的\"}\n").unwrap();
        assert_eq!(title(&path), "自己取的");
        fs::remove_file(&path).unwrap();
        assert_eq!(title(&path), "");
    }
}

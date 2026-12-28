//! 給同一個使用者的其他程式連進來的通道（Unix socket）。不開網路埠；檔案權限只給自己。

use crate::{link, store};
use crate::protocol::{self, AskInfo, Reply, Request, SessionEvent, SessionInfo, WorkState};
use serde_json::Value;
use std::fs;
use std::io::{self, BufRead, BufReader, Read, Write};
use std::os::unix::fs::PermissionsExt;
use std::os::unix::net::{UnixListener, UnixStream};
use std::path::{Path, PathBuf};
use std::sync::atomic::{AtomicU64, Ordering};
use std::sync::mpsc::{self, RecvTimeoutError, Sender};
use std::thread;
use std::time::Duration;

/// 要使用者允許的內容可能是整個檔案，所以留得很寬。
const LONGEST_LINE: u64 = 16 * 1024 * 1024;

/// 要交給 App 處理的事，附上回覆用的通道。
pub enum Command {
    Play { path: PathBuf, face: Option<String>, text: Option<String>, done: Sender<Result<(), String>> },
    Caption(String),
    Stop,
    /// 回覆這一輪是不是從 App 問的。
    Work { session: String, state: WorkState, prompt: Option<String>, from_app: Sender<bool> },
    /// 對話連進來；`send` 送出的每一行都會到那個對話。數字是這條連線的編號。
    Open(u64, SessionInfo, Sender<String>),
    Event(u64, SessionEvent),
    Close(u64),
    /// 等使用者回答；收起來不回答時，`answer` 會直接被丟掉。
    Ask { info: AskInfo, answer: Sender<Value>, asked: Sender<u64> },
    /// 不用再問了，例如已經在 Claude 的視窗回答。
    Withdraw(u64),
    Avatar(String),
    Show(bool),
    OnTop(bool),
    Reload,
    Restored(bool),
    Window(String),
    Quit,
    Status(Sender<protocol::Status>),
}

pub fn socket_path(state: &Path) -> PathBuf {
    state.join("desktop.sock")
}

/// 開始接受連線。已經有一個 App 在執行時回傳 `AddrInUse`。
pub fn listen(state: &Path, handle: impl Fn(Command) + Clone + Send + 'static) -> io::Result<()> {
    store::prepare(state)?;
    let path = socket_path(state);
    if UnixStream::connect(&path).is_ok() {
        return Err(io::ErrorKind::AddrInUse.into());
    }
    // 先用暫時的名字建立並設好權限，再換成正式名字，中間沒有任何人都能連的空檔
    let temporary = state.join(format!("desktop.{}.sock", std::process::id()));
    let _ = fs::remove_file(&temporary);
    let listener = UnixListener::bind(&temporary)?;
    fs::set_permissions(&temporary, fs::Permissions::from_mode(0o600))?;
    fs::rename(&temporary, &path)?;
    thread::spawn(move || {
        for stream in listener.incoming().flatten() {
            let handle = handle.clone();
            thread::spawn(move || {
                let _ = serve(stream, &handle);
            });
        }
    });
    Ok(())
}

fn serve(stream: UnixStream, handle: &impl Fn(Command)) -> io::Result<()> {
    let mut writer = stream.try_clone()?;
    let mut reader = BufReader::new(stream);
    loop {
        let mut line = String::new();
        reader.get_ref().set_read_timeout(None)?;
        if (&mut reader).take(LONGEST_LINE).read_line(&mut line)? == 0 {
            return Ok(());
        }
        let reply = match protocol::parse(line.trim()) {
            Ok(Request::Session(_) | Request::Ask(_)) if !link::same_program(&writer) => Reply::failed("不是這個 App 的程式"),
            Ok(Request::Session(info)) => return converse(info, reader, writer, handle),
            Ok(request) => match answer(request, &mut reader, handle)? {
                Some(reply) => reply,
                None => return Ok(()), // 對方已經斷線
            },
            Err(error) => Reply::failed(error),
        };
        let mut text = serde_json::to_vec(&reply)?;
        text.push(b'\n');
        writer.write_all(&text)?;
    }
}

fn answer(request: Request, reader: &mut BufReader<UnixStream>, handle: &impl Fn(Command)) -> io::Result<Option<Reply>> {
    let command = match request {
        Request::Play { path, face, text } => {
            let (done, finished) = mpsc::channel();
            handle(Command::Play { path, face, text, done });
            return Ok(match wait(&finished, reader, Duration::from_millis(30)) {
                Waited::Got(Ok(())) => Some(Reply::done()),
                Waited::Got(Err(error)) => Some(Reply::failed(error)),
                Waited::Dropped => Some(Reply::failed("播放中斷")),
                Waited::Left => {
                    handle(Command::Stop);
                    None
                }
            });
        }
        Request::Status => {
            let (send, receive) = mpsc::channel();
            handle(Command::Status(send));
            let status = receive.recv_timeout(Duration::from_secs(3)).ok();
            return Ok(Some(match status {
                Some(status) => Reply { status: Some(status), ..Reply::done() },
                None => Reply::failed("沒有回應"),
            }));
        }
        Request::Ask(info) => {
            let (answer, answered) = mpsc::channel();
            let (asked, number) = mpsc::channel();
            handle(Command::Ask { info, answer, asked });
            let waited = wait(&answered, reader, Duration::from_millis(250)); // 可能要等人一小時，不用看得那麼勤
            if let (Waited::Left, Ok(id)) = (&waited, number.try_recv()) {
                handle(Command::Withdraw(id));
            }
            return Ok(match waited {
                Waited::Got(answer) => Some(Reply { answer: Some(answer), ..Reply::done() }),
                Waited::Dropped => Some(Reply::done()),
                Waited::Left => None,
            });
        }
        Request::Work { session, state, prompt } => {
            let (from_app, answer) = mpsc::channel();
            handle(Command::Work { session, state, prompt, from_app });
            let from_app = answer.recv_timeout(Duration::from_secs(1)).unwrap_or(false);
            return Ok(Some(Reply { from_app, ..Reply::done() }));
        }
        Request::Session(_) => return Ok(Some(Reply::failed("要用另一種連線"))),
        Request::Caption { text } => Command::Caption(text),
        Request::Stop => Command::Stop,
        Request::Avatar { id } => Command::Avatar(id),
        Request::Show { visible } => Command::Show(visible),
        Request::OnTop { on_top } => Command::OnTop(on_top),
        Request::Reload => Command::Reload,
        Request::Restored { login } => Command::Restored(login),
        Request::Quit => Command::Quit,
        Request::Open { window } => Command::Window(window),
    };
    handle(command);
    Ok(Some(Reply::done()))
}

/// 一個對話連著的期間：它送來的消息交給 App，使用者說的話送過去。
fn converse(info: SessionInfo, mut reader: BufReader<UnixStream>, mut writer: UnixStream, handle: &impl Fn(Command)) -> io::Result<()> {
    static NEXT: AtomicU64 = AtomicU64::new(1);
    let connection = NEXT.fetch_add(1, Ordering::Relaxed);
    let (send, outgoing) = mpsc::channel::<String>();
    thread::spawn(move || {
        for line in outgoing {
            if writeln!(writer, "{line}").is_err() {
                return;
            }
        }
    });
    handle(Command::Open(connection, info, send));
    loop {
        let mut line = String::new();
        if !matches!((&mut reader).take(LONGEST_LINE).read_line(&mut line), Ok(1..)) {
            handle(Command::Close(connection));
            return Ok(());
        }
        if let Ok(event) = serde_json::from_str(&line) {
            handle(Command::Event(connection, event));
        }
    }
}

enum Waited<T> {
    Got(T),
    /// App 決定不回覆了。
    Dropped,
    /// 對方先斷線了（例如朗讀被打斷）。
    Left,
}

/// 等 App 的結果，同時留意對方有沒有斷線。斷線馬上知道，結果每隔 `step` 看一次。
fn wait<T>(result: &mpsc::Receiver<T>, reader: &mut BufReader<UnixStream>, step: Duration) -> Waited<T> {
    if reader.get_ref().set_read_timeout(Some(step)).is_err() {
        return Waited::Left;
    }
    loop {
        match result.try_recv() {
            Ok(value) => return Waited::Got(value),
            Err(mpsc::TryRecvError::Disconnected) => return Waited::Dropped,
            Err(mpsc::TryRecvError::Empty) => {}
        }
        match reader.fill_buf() {
            Ok([]) => return Waited::Left,
            // 對方已經送來下一個指令：留著等這件事結束再處理，這裡改成單純等待
            Ok(_) => match result.recv_timeout(step) {
                Ok(value) => return Waited::Got(value),
                Err(RecvTimeoutError::Timeout) => {}
                Err(RecvTimeoutError::Disconnected) => return Waited::Dropped,
            },
            Err(error) if matches!(error.kind(), io::ErrorKind::WouldBlock | io::ErrorKind::TimedOut) => {}
            Err(_) => return Waited::Left,
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::sync::{Arc, Mutex};
    use std::time::Instant;

    fn folder(name: &str) -> PathBuf {
        // socket 路徑有長度上限（約 100 字），所以不用很長的暫存路徑
        let path = PathBuf::from("/tmp").join(format!("desktop-{name}-{}", std::process::id()));
        let _ = fs::remove_dir_all(&path);
        fs::create_dir_all(&path).unwrap();
        path
    }

    fn ask(stream: &mut UnixStream, line: &str) -> String {
        stream.write_all(format!("{line}\n").as_bytes()).unwrap();
        let mut answer = String::new();
        BufReader::new(stream.try_clone().unwrap()).read_line(&mut answer).unwrap();
        answer
    }

    #[test]
    fn only_the_owner_can_connect_and_only_one_app_can_listen() {
        let state = folder("own");
        listen(&state, |_| {}).unwrap();
        assert_eq!(fs::metadata(socket_path(&state)).unwrap().permissions().mode() & 0o777, 0o600);
        assert_eq!(fs::metadata(&state).unwrap().permissions().mode() & 0o777, 0o700); // 以前的版本建立的，別的帳號進得去
        assert_eq!(listen(&state, |_| {}).unwrap_err().kind(), io::ErrorKind::AddrInUse);
        fs::remove_dir_all(state).unwrap();
    }

    #[test]
    fn a_leftover_socket_from_a_crash_does_not_block_the_next_start() {
        let state = folder("stale");
        drop(UnixListener::bind(socket_path(&state)).unwrap());
        listen(&state, |_| {}).unwrap();
        let mut stream = UnixStream::connect(socket_path(&state)).unwrap();
        assert!(ask(&mut stream, r#"{"cmd":"stop"}"#).contains(r#""ok":true"#));
        assert!(ask(&mut stream, "亂七八糟").contains(r#""ok":false"#)); // 看不懂也不會斷線
        fs::remove_dir_all(state).unwrap();
    }

    #[test]
    fn playing_answers_when_finished_and_stops_when_the_caller_leaves() {
        let state = folder("play");
        let log = Arc::new(Mutex::new(Vec::new()));
        let seen = log.clone();
        let playing: Arc<Mutex<Vec<Sender<Result<(), String>>>>> = Arc::default();
        listen(&state, move |command| match command {
            Command::Play { path, done, .. } => {
                seen.lock().unwrap().push(format!("play {}", path.display()));
                if path.ends_with("short") {
                    thread::spawn(move || {
                        thread::sleep(Duration::from_millis(80));
                        let _ = done.send(Ok(()));
                    });
                } else {
                    playing.lock().unwrap().push(done); // 一直不結束
                }
            }
            Command::Stop => seen.lock().unwrap().push("stop".into()),
            _ => {}
        })
        .unwrap();
        let mut stream = UnixStream::connect(socket_path(&state)).unwrap();
        let start = Instant::now();
        assert!(ask(&mut stream, r#"{"cmd":"play","path":"/short"}"#).contains(r#""ok":true"#));
        assert!(start.elapsed() >= Duration::from_millis(80));
        stream.write_all(b"{\"cmd\":\"play\",\"path\":\"/long\"}\n").unwrap();
        thread::sleep(Duration::from_millis(120));
        drop(stream);
        thread::sleep(Duration::from_millis(200));
        assert_eq!(*log.lock().unwrap(), ["play /short", "play /long", "stop"]);
        fs::remove_dir_all(state).unwrap();
    }

    #[test]
    fn a_conversation_and_a_question_travel_both_ways() {
        let state = folder("chat");
        let sessions: Arc<Mutex<Vec<Sender<String>>>> = Arc::default();
        let log = Arc::new(Mutex::new(Vec::new()));
        let (keep, seen) = (sessions.clone(), log.clone());
        listen(&state, move |command| match command {
            Command::Open(_, info, send) => {
                seen.lock().unwrap().push(format!("open {}", info.session));
                keep.lock().unwrap().push(send);
            }
            Command::Event(_, event) => seen.lock().unwrap().push(format!("{event:?}")),
            Command::Close(_) => seen.lock().unwrap().push("close".into()),
            Command::Ask { info, answer, asked } => {
                let _ = asked.send(7);
                match info.tool.as_str() {
                    "Bash" => drop(answer.send(serde_json::json!({"yes": true}))),
                    "Wait" => std::mem::forget(answer), // 使用者一直沒回答
                    _ => {}                             // 收起來不回答
                }
            }
            Command::Withdraw(id) => seen.lock().unwrap().push(format!("withdraw {id}")),
            _ => {}
        })
        .unwrap();
        let connect = || UnixStream::connect(socket_path(&state)).unwrap();
        let mut session = connect();
        session.write_all(b"{\"cmd\":\"session\",\"session\":\"s1\",\"cwd\":\"/a\"}\n{\"event\":\"state\",\"status\":\"busy\"}\n").unwrap();
        thread::sleep(Duration::from_millis(100));
        sessions.lock().unwrap()[0].send("你好".into()).unwrap();
        let mut line = String::new();
        BufReader::new(session.try_clone().unwrap()).read_line(&mut line).unwrap();
        assert_eq!(line, "你好\n");
        drop(session);

        let ask_for = |tool: &str| format!(r#"{{"cmd":"ask","session":"s1","tool":"{tool}","input":{{}}}}"#);
        assert!(ask(&mut connect(), &ask_for("Bash")).contains(r#""answer":{"yes":true}"#));
        assert!(!ask(&mut connect(), &ask_for("Other")).contains("answer"));
        let mut waiting = connect();
        writeln!(waiting, "{}", ask_for("Wait")).unwrap();
        thread::sleep(Duration::from_millis(100));
        drop(waiting);
        thread::sleep(Duration::from_millis(200));
        assert_eq!(*log.lock().unwrap(), ["open s1", "State { status: \"busy\" }", "close", "withdraw 7"]);
        fs::remove_dir_all(state).unwrap();
    }
}

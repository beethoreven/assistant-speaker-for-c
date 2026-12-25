//! 呼叫 `claude` 指令：開新對話、叫醒既有的對話、用完放手。都會等一下子，只能在別的執行緒呼叫。

use crate::library::{Conversation, proper};
use serde_json::Value;
use std::path::Path;
use std::process::{Command, Output, Stdio};
use std::sync::mpsc::channel;
use std::thread;
use std::time::Duration;

const ALREADY_OPEN: &str = "這個對話正在 Claude 裡開著，但還沒接上人物。把 Claude 結束再重新打開一次，就能從這裡說話了。";
/// 只裝桌面版的人沒有這個指令。畫面認得後面的網址，會多放一個可以按的連結。
const NOT_INSTALLED: &str =
    "這台沒有終端機版的 Claude Code，只能對已經打開的對話說話；要叫醒或開新對話請先安裝：https://code.claude.com/docs/en/setup";

/// 使用者的設定檔（.zshrc 那些）也可能印字，這一行之後的才是 `claude` 說的。
const MARK: &str = "--- assistant-arthur-desktop ---";
/// 常見的安裝位置接在 PATH 後面：不是每個人的設定檔都有加。
const SCRIPT: &str = r#"export PATH="$PATH:$HOME/.local/bin:$HOME/.claude/local:/opt/homebrew/bin:/usr/local/bin"
cd -- "$1" && printf '%s\n' "$2" && shift 2 && exec claude "$@""#;

/// 用使用者平常的登入環境執行，才找得到 `claude`。參數分開傳，內容不會被當成指令。
fn shell(folder: &Path, arguments: &[&str]) -> Command {
    let mut command = Command::new("/bin/zsh");
    command.args(["-lic", SCRIPT, "zsh"]).arg(folder).arg(MARK).args(arguments).stdin(Stdio::null());
    command
}

fn run(folder: &Path, arguments: &[&str]) -> Result<String, String> {
    read(&shell(folder, arguments).output().map_err(|error| error.to_string())?)
}

/// 只查資料的可以有時限。送話的不行：時間到了也不知道送到了沒，再送會變成兩次。
fn ask(folder: &Path, arguments: &[&str]) -> Result<String, String> {
    let child = shell(folder, arguments).stdout(Stdio::piped()).stderr(Stdio::piped()).spawn().map_err(|error| error.to_string())?;
    let pid = child.id() as i32;
    let (done, output) = channel();
    thread::spawn(move || drop(done.send(child.wait_with_output())));
    match output.recv_timeout(Duration::from_secs(30)) {
        Ok(output) => read(&output.map_err(|error| error.to_string())?),
        Err(_) => {
            unsafe { libc::kill(pid, libc::SIGKILL) };
            Err("等了 30 秒，Claude 都沒有回應。".into())
        }
    }
}

/// `claude` 說的話。沒有那一行記號，就是根本沒執行到它。
fn answer(printed: &str) -> Option<&str> {
    printed.rsplit_once(MARK).map(|(_, said)| said.trim())
}

fn read(output: &Output) -> Result<String, String> {
    let text = |bytes: &[u8]| String::from_utf8_lossy(bytes).trim().to_string();
    let printed = text(&output.stdout);
    let said = answer(&printed);
    if output.status.success() {
        return said.map(str::to_string).ok_or_else(|| "沒有執行到 claude：終端機的設定檔（例如 ~/.zshrc）中途換到別的程式了。".into());
    }
    let error = format!("{}\n{}", text(&output.stderr), said.unwrap_or(&printed));
    Err(if error.contains("not trusted") {
        "這個資料夾還沒有被 Claude Code 信任。請先在終端機進到那個資料夾、執行 claude，選擇信任，再回來試一次。".into()
    } else if output.status.code() == Some(127) && error.contains("command not found: claude") {
        NOT_INSTALLED.into()
    } else {
        format!("Claude 沒有接下這句話：{}", error.trim())
    })
}

pub fn start(folder: &Path, text: &str) -> Result<(), String> {
    run(folder, &["--name", &name(text), "--bg", "--", text]).map(drop)
}

/// 新對話的名字用第一句話的開頭。
pub fn name(text: &str) -> String {
    text.trim().trim_start_matches('-').chars().take(24).collect::<String>().replace('\n', " ")
}

/// 真的要放進指令之前再看一次編號，不管它是從哪裡來的。
fn number(id: &str) -> Result<&str, String> {
    if proper(id) { Ok(id) } else { Err("這個對話的編號不對，沒有送出去。".into()) }
}

/// 在背景接著同一個對話說。先確認沒有別的程式開著它：兩邊同時寫同一份紀錄會漏掉訊息。
pub fn wake(conversation: &Conversation, text: &str) -> Result<(), String> {
    let id = number(&conversation.id)?;
    let running: Vec<Value> = serde_json::from_str(&ask(&conversation.cwd, &["agents", "--json"])?).map_err(|error| format!("查不到正在執行的對話：{error}"))?;
    if running.iter().any(|one| one["sessionId"] == id) {
        return Err(ALREADY_OPEN.into());
    }
    let mut arguments = vec!["--resume", id];
    arguments.extend(conversation.options.iter().map(String::as_str));
    arguments.extend(["--bg", "--", text]);
    run(&conversation.cwd, &arguments).map(drop)
}

/// 放掉背景裡的對話。內容都留著，之後在哪裡都能接著說。
pub fn release(id: &str) {
    let _ = number(id).and_then(|id| run(Path::new("/"), &["stop", id.get(..8).unwrap_or(id)]));
}

/// 在 Claude 裡打開。從 App 開的對話，桌面版還不知道，要請它接手。
pub fn reveal(conversation: &Conversation) -> Result<(), String> {
    match &conversation.desktop {
        Some(id) => Command::new("/usr/bin/open").arg(format!("claude://claude.ai/epitaxy/{id}")).status().map(drop).map_err(|error| error.to_string()),
        None => run(&conversation.cwd, &["--desktop", "--resume", number(&conversation.id)?]).map(drop),
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::os::unix::process::ExitStatusExt;

    fn ended(code: i32, printed: &str, error: &str) -> Output {
        Output { status: std::process::ExitStatus::from_raw(code << 8), stdout: printed.into(), stderr: error.into() }
    }

    #[test]
    fn a_missing_command_says_what_to_install() {
        let printed = format!("歡迎回來\n{MARK}\n");
        assert_eq!(read(&ended(127, &printed, "zsh:2: command not found: claude\n")), Err(NOT_INSTALLED.to_string()));
        // 指令在，只是它自己要用的東西不見了：照實說
        assert!(read(&ended(127, &printed, "env: node: No such file or directory\n")).unwrap_err().contains("env: node"));
        assert!(read(&ended(1, &printed, "Folder is not trusted\n")).unwrap_err().contains("信任"));
    }

    #[test]
    fn what_the_shell_prints_on_its_own_is_not_an_answer() {
        for noise in ["", "歡迎回來\n", "\u{1b}[32m歡迎回來\u{1b}[0m\n", "[oh-my-zsh] 要更新嗎？\n"] {
            assert_eq!(answer(&format!("{noise}{MARK}\n[]\n")), Some("[]"));
        }
        assert_eq!(answer("歡迎回來\n[]"), None); // 沒執行到，不能當成沒有對話在執行
    }

    #[test]
    fn a_number_that_is_not_one_never_reaches_the_command() {
        assert_eq!(number("3f9a1c52-7b0e-4d8f-a6c1-90e2b4d7f815"), Ok("3f9a1c52-7b0e-4d8f-a6c1-90e2b4d7f815"));
        assert!(number("--model").is_err());
    }

    #[test]
    fn a_name_is_short_and_never_looks_like_an_option() {
        assert_eq!(name("--dangerously 幫我\n看一下"), "dangerously 幫我 看一下");
        assert_eq!(name(&"字".repeat(100)).chars().count(), 24);
    }
}

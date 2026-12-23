//! 呼叫 `claude` 指令：開新對話、叫醒既有的對話、用完放手。都會等一下子，只能在別的執行緒呼叫。

use crate::library::Conversation;
use serde_json::Value;
use std::path::Path;
use std::process::{Command, Stdio};

const ALREADY_OPEN: &str = "這個對話正在 Claude 裡開著，但還沒接上人物。把 Claude 結束再重新打開一次，就能從這裡說話了。";

/// 用使用者平常的登入環境執行，才找得到 `claude`。參數分開傳，內容不會被當成指令。
fn run(folder: &Path, arguments: &[&str]) -> Result<String, String> {
    let output = Command::new("/bin/zsh")
        .args(["-lic", r#"cd -- "$1" && shift && exec claude "$@""#, "zsh"])
        .arg(folder)
        .args(arguments)
        .stdin(Stdio::null())
        .output()
        .map_err(|error| error.to_string())?;
    let text = |bytes: &[u8]| String::from_utf8_lossy(bytes).trim().to_string();
    if output.status.success() {
        return Ok(text(&output.stdout));
    }
    let error = format!("{}\n{}", text(&output.stderr), text(&output.stdout));
    Err(if error.contains("not trusted") {
        "這個資料夾還沒有被 Claude Code 信任。請先在終端機進到那個資料夾、執行 claude，選擇信任，再回來試一次。".into()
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

/// 在背景接著同一個對話說。先確認沒有別的程式開著它：兩邊同時寫同一份紀錄會漏掉訊息。
pub fn wake(conversation: &Conversation, text: &str) -> Result<(), String> {
    let running: Value = serde_json::from_str(&run(&conversation.cwd, &["agents", "--json"])?).map_err(|error| format!("查不到正在執行的對話：{error}"))?;
    if running.as_array().is_some_and(|all| all.iter().any(|one| one["sessionId"] == conversation.id.as_str())) {
        return Err(ALREADY_OPEN.into());
    }
    let mut arguments = vec!["--resume", &conversation.id];
    arguments.extend(conversation.options.iter().map(String::as_str));
    arguments.extend(["--bg", "--", text]);
    run(&conversation.cwd, &arguments).map(drop)
}

/// 放掉背景裡的對話。內容都留著，之後在哪裡都能接著說。
pub fn release(id: &str) {
    let _ = run(Path::new("/"), &["stop", id.get(..8).unwrap_or(id)]);
}

/// 在 Claude 裡打開。從 App 開的對話，桌面版還不知道，要請它接手。
pub fn reveal(conversation: &Conversation) -> Result<(), String> {
    match &conversation.desktop {
        Some(id) => Command::new("/usr/bin/open").arg(format!("claude://claude.ai/epitaxy/{id}")).status().map(drop).map_err(|error| error.to_string()),
        None => run(&conversation.cwd, &["--desktop", "--resume", &conversation.id]).map(drop),
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_name_is_short_and_never_looks_like_an_option() {
        assert_eq!(name("--dangerously 幫我\n看一下"), "dangerously 幫我 看一下");
        assert_eq!(name(&"字".repeat(100)).chars().count(), 24);
    }
}

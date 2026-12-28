//! 打開 Claude 桌面版：新對話，或已經有的對話。話由使用者在那裡送出，或等對話接上之後從這裡送。

use crate::library::Conversation;
use std::path::Path;
use std::process::Command;

/// 畫面認得後面的網址，會多放一個可以按的連結。
const NOT_OPENED: &str = "打不開 Claude 桌面版，從這裡開對話要有它。還沒安裝的話，先到這裡下載：https://claude.com/download";
/// 桌面版只收這麼多（UTF-16 的長度），超過的會直接切掉，不會說。
const LONGEST: usize = 14336;

/// 開新對話的連結，以及話有沒有放進去；太長的不放。連結只會填好輸入框，不會送出。
pub fn begin(folder: &Path, text: &str) -> (String, bool) {
    let whole = text.encode_utf16().count() <= LONGEST;
    let words = if whole { format!("&q={}", encode(text)) } else { String::new() };
    (format!("claude://code/new?folder={}{words}", encode(&folder.to_string_lossy())), whole)
}

/// 打開一個對話的連結。桌面版的清單裡還沒有的，請它接過去。
pub fn existing(conversation: &Conversation) -> String {
    match &conversation.desktop {
        Some(id) => format!("claude://claude.ai/epitaxy/{id}"),
        None => format!("claude://resume?session={}", conversation.id),
    }
}

/// 會等一下子，只能在別的執行緒呼叫。
pub fn open(link: &str) -> Result<(), String> {
    match Command::new("/usr/bin/open").arg(link).status() {
        Ok(status) if status.success() => Ok(()),
        _ => Err(NOT_OPENED.into()),
    }
}

/// 除了一定安全的字，其他都編碼：空白、換行、`&`、`+` 照原樣放進去會變成別的意思。
fn encode(text: &str) -> String {
    text.bytes().map(|byte| if byte.is_ascii_alphanumeric() || b"-._~".contains(&byte) { char::from(byte).to_string() } else { format!("%{byte:02X}") }).collect()
}

#[cfg(test)]
mod tests {
    use super::*;

    /// windows/tests/ChatTests.cs 有同一組。
    #[test]
    fn what_was_said_goes_into_the_link_unchanged() {
        assert_eq!(begin(Path::new("/code/a b"), "1+1&q=2 #%\n看"), ("claude://code/new?folder=%2Fcode%2Fa%20b&q=1%2B1%26q%3D2%20%23%25%0A%E7%9C%8B".into(), true));
        let long = "字".repeat(LONGEST);
        assert!(begin(Path::new("/a"), &long).1);
        assert_eq!(begin(Path::new("/a"), &(long + "多")), ("claude://code/new?folder=%2Fa".into(), false)); // 切掉一半不如整段都不放
    }
}

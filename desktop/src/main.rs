//! 桌面上的 2D 人物：浮在其他視窗上面，會說話、對嘴、換表情，也能跟 Claude 對話。

mod engine;
mod face;
mod lips;
mod mood;
mod protocol;
mod store;

#[cfg(unix)]
mod chat;
#[cfg(unix)]
mod control;
#[cfg(unix)]
mod library;
#[cfg(unix)]
mod link;
#[cfg(target_os = "macos")]
mod mac;

fn main() {
    #[cfg(unix)]
    match std::env::args().nth(1).as_deref() {
        Some("--bridge") => return link::bridge(),
        Some("--ask") => return link::ask(),
        _ => {}
    }
    #[cfg(target_os = "macos")]
    mac::run();
    #[cfg(not(target_os = "macos"))]
    eprintln!("這個平台還沒有支援。");
}

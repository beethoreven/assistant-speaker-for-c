//! 登入時自動打開：在 LaunchAgents 放一個設定檔，下次登入時生效。當掉會自動重開，正常結束就不再開。

use std::path::{Path, PathBuf};
use std::{env, fs, io};

const LABEL: &str = "com.assistant-speaker-for-c.desktop";

fn path() -> Option<PathBuf> {
    env::var_os("HOME").map(|home| PathBuf::from(home).join("Library/LaunchAgents").join(format!("{LABEL}.plist")))
}

pub fn enabled() -> bool {
    path().is_some_and(|path| path.exists())
}

pub fn set(on: bool) -> io::Result<()> {
    let path = path().ok_or(io::ErrorKind::NotFound)?;
    if !on {
        return match fs::remove_file(path) {
            Err(error) if error.kind() == io::ErrorKind::NotFound => Ok(()),
            result => result,
        };
    }
    if let Some(folder) = path.parent() {
        fs::create_dir_all(folder)?;
    }
    fs::write(path, contents(&env::current_exe()?))
}

fn contents(binary: &Path) -> String {
    let binary = binary.display().to_string().replace('&', "&amp;").replace('<', "&lt;");
    format!(
        r#"<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key><string>{LABEL}</string>
  <key>ProgramArguments</key><array><string>{binary}</string></array>
  <key>RunAtLoad</key><true/>
  <key>KeepAlive</key><dict><key>SuccessfulExit</key><false/></dict>
  <key>ThrottleInterval</key><integer>30</integer>
  <key>ProcessType</key><string>Interactive</string>
</dict>
</plist>
"#
    )
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::io::Write;
    use std::process::{Command, Stdio};

    #[test]
    fn the_login_file_is_a_valid_plist() {
        let mut lint = Command::new("/usr/bin/plutil").args(["-lint", "-"]).stdin(Stdio::piped()).stdout(Stdio::null()).spawn().unwrap();
        lint.stdin.take().unwrap().write_all(contents(Path::new("/Applications/a & b.app/x")).as_bytes()).unwrap();
        assert!(lint.wait().unwrap().success());
    }
}

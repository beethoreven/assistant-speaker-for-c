//! 把 ui/ 的 Swift 介面編成靜態函式庫，連結進 Mac 版。

use std::path::Path;
use std::process::Command;
use std::{env, fs};

fn main() {
    println!("cargo:rerun-if-changed=build.rs");
    if env::var("CARGO_CFG_TARGET_OS").unwrap() != "macos" {
        return;
    }
    println!("cargo:rerun-if-changed=ui");
    let out = env::var("OUT_DIR").unwrap();
    let arch = env::var("CARGO_CFG_TARGET_ARCH").unwrap().replace("aarch64", "arm64");
    let optimise = if env::var("PROFILE").unwrap() == "release" { "-O" } else { "-Onone" };
    let mut files: Vec<_> = fs::read_dir("ui").unwrap().flatten().map(|entry| entry.path()).filter(|path| path.extension().is_some_and(|e| e == "swift")).collect();
    files.sort();
    let done = Command::new("xcrun")
        .args(["swiftc", "-emit-library", "-static", "-parse-as-library", "-whole-module-optimization", optimise])
        .args(["-swift-version", "6", "-module-name", "AssistantSpeakerForCUI", "-target", &format!("{arch}-apple-macosx14.0")])
        .args(["-o", &format!("{out}/libassistant_speaker_for_c_ui.a")])
        .args(&files)
        .status()
        .expect("需要 Xcode 或 Command Line Tools");
    assert!(done.success(), "Swift 介面編譯失敗");
    let compiler = Command::new("xcrun").args(["--find", "swiftc"]).output().unwrap().stdout;
    let compiler = String::from_utf8(compiler).unwrap();
    let library = Path::new(compiler.trim()).parent().unwrap().join("../lib/swift/macosx");
    // Rust 連結時不帶編譯器的執行環境，而 Swift 檢查系統版本要用到它
    let runtime = Command::new("xcrun").args(["clang", "-print-resource-dir"]).output().unwrap().stdout;
    println!("cargo:rustc-link-arg={}/lib/darwin/libclang_rt.osx.a", String::from_utf8(runtime).unwrap().trim());
    println!("cargo:rustc-link-search=native={out}");
    println!("cargo:rustc-link-search=native={}", library.display());
    println!("cargo:rustc-link-search=native=/usr/lib/swift");
    println!("cargo:rustc-link-lib=static=assistant_speaker_for_c_ui");
    println!("cargo:rustc-link-arg=-Wl,-rpath,/usr/lib/swift"); // Swift 執行環境用系統內建的
}

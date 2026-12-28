//! 跟 Swift 介面（ui/）的接點。兩邊都在主執行緒，用 JSON 交換。

use objc2_app_kit::NSView;
use serde_json::Value;
use std::ffi::{CStr, CString, c_char};

type Act = extern "C" fn(*const c_char);

unsafe extern "C" {
    fn assistant_speaker_for_c_ui_start(stage: *const NSView, act: Act);
    fn assistant_speaker_for_c_ui_update(json: *const c_char);
}

/// 把按鈕、字幕、對話框和控制台接到人物的視窗上。之後使用者每做一件事都會呼叫 `act`。
pub fn start(stage: &NSView) {
    unsafe { assistant_speaker_for_c_ui_start(stage, act) }
}

pub fn update(data: &Value) {
    if let Ok(text) = CString::new(data.to_string()) {
        unsafe { assistant_speaker_for_c_ui_update(text.as_ptr()) }
    }
}

extern "C" fn act(json: *const c_char) {
    let text = unsafe { CStr::from_ptr(json) }.to_string_lossy();
    if let Ok(action) = serde_json::from_str(&text) {
        super::on_main(move |controller| controller.act(action)); // 等這次事件處理完再做，免得兩邊互相重入
    }
}

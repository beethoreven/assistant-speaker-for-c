//! 播放一段聲音，並算好每一刻的嘴型。

use crate::lips::Lips;
use objc2::AllocAnyThread;
use objc2::rc::Retained;
use objc2_avf_audio::{AVAudioFile, AVAudioPCMBuffer, AVAudioPlayer};
use objc2_foundation::{NSString, NSURL};
use std::path::Path;

pub struct Playback {
    player: Retained<AVAudioPlayer>,
    lips: Lips,
}

impl Playback {
    pub fn start(path: &Path) -> Result<Self, String> {
        let url = NSURL::fileURLWithPath(&NSString::from_str(&path.to_string_lossy()));
        let (samples, rate) = decode(&url)?;
        let player = unsafe { AVAudioPlayer::initWithContentsOfURL_error(AVAudioPlayer::alloc(), &url) }
            .map_err(|error| error.localizedDescription().to_string())?;
        if std::env::var_os("ASSISTANT_SPEAKER_FOR_C_DESKTOP_MUTED").is_some() {
            unsafe { player.setVolume(0.0) }; // 自動測試用：照樣播放和對嘴，只是沒有聲音
        }
        if !unsafe { player.play() } {
            return Err("無法開始播放".into());
        }
        Ok(Self { player, lips: Lips::new(&samples, rate) })
    }

    pub fn seconds(&self) -> f64 {
        unsafe { self.player.duration() }
    }

    pub fn playing(&self) -> bool {
        unsafe { self.player.isPlaying() }
    }

    pub fn mouth(&self) -> f32 {
        self.lips.at(unsafe { self.player.currentTime() })
    }

    pub fn stop(&self) {
        unsafe { self.player.stop() }
    }
}

/// 讀出整段聲音的第一個聲道。
fn decode(url: &NSURL) -> Result<(Vec<f32>, f64), String> {
    let describe = |error: Retained<objc2_foundation::NSError>| error.localizedDescription().to_string();
    unsafe {
        let file = AVAudioFile::initForReading_error(AVAudioFile::alloc(), url).map_err(describe)?;
        let format = file.processingFormat();
        let frames = u32::try_from(file.length()).map_err(|_| "聲音太長".to_string())?;
        let buffer = AVAudioPCMBuffer::initWithPCMFormat_frameCapacity(AVAudioPCMBuffer::alloc(), &format, frames)
            .ok_or("沒有足夠的記憶體讀聲音")?;
        file.readIntoBuffer_error(&buffer).map_err(describe)?;
        let channels = buffer.floatChannelData();
        if channels.is_null() {
            return Err("聲音格式不支援".into());
        }
        let samples = std::slice::from_raw_parts((*channels).as_ptr(), buffer.frameLength() as usize).to_vec();
        Ok((samples, format.sampleRate()))
    }
}

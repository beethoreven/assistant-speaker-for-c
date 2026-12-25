//! 畫圖執行緒：擁有角色、表情與聲音，決定每一刻的樣子並畫到視窗。
//!
//! 等待畫面更新會卡住執行緒，放在主執行緒會讓選單和拖曳沒有反應，所以獨立一條。

use super::audio::Playback;
use crate::engine::{self, Framing, Rig};
use crate::face::{Faces, mouth_of};
use crate::mood::{Mood, Work};
use crate::protocol::{AvatarInfo, WorkState};
use crate::store::Avatar;
use objc2::rc::{Retained, autoreleasepool};
use objc2::runtime::ProtocolObject;
use objc2_metal::{
    MTLBlitCommandEncoder, MTLCommandBuffer, MTLCommandEncoder, MTLCommandQueue, MTLCopyAllDevices, MTLCreateSystemDefaultDevice,
    MTLDevice, MTLDrawable, MTLOrigin, MTLSize, MTLTexture,
};
use objc2_quartz_core::{CAMetalDrawable, CAMetalLayer};
use p2l_runtime::ffi::*;
use p2l_runtime::gpu::{GpuDevice, GpuRenderTarget};
use std::collections::HashMap;
use std::path::PathBuf;
use std::sync::mpsc::{Receiver, RecvTimeoutError, Sender};
use std::time::{Duration, Instant};

const RGBA8_PREMULTIPLIED: i32 = 1;
const TRILINEAR: i32 = 2;
const TEXTURE_LIMIT: u32 = 2048;
const BUSY_FPS: f32 = 30.0;
const IDLE_FPS: f32 = 15.0;
/// 表情靠近目標的時間常數（秒）：大約三倍時間後看起來就到位。
const FACE_TIME: f32 = 0.14;
/// 一則回覆分成好幾段播放；停這麼久還沒有下一段，就當作對方已經不在了。
const NEXT_PART_WITHIN: Duration = Duration::from_secs(20);

pub enum Message {
    Load(Box<Avatar>),
    /// 只換個性，角色檔沒變。
    Restyle(Box<Avatar>),
    /// 試做一種表情。
    TryFace(String),
    /// 接上的對話裡有沒有人正在忙。
    Busy(bool),
    /// 可以選的角色變了，只影響狀態查詢。
    Library(Vec<AvatarInfo>),
    Visible(bool),
    Play { path: PathBuf, face: Option<String>, text: Option<String>, done: Sender<Result<(), String>> },
    Stop,
    /// App 要結束了：停下來，之後的都不播。停好了就回覆。
    End(Sender<()>),
    Work { session: String, state: WorkState },
    Report(Box<dyn FnOnce(Report) + Send>),
}

/// 畫圖執行緒要視窗知道的事。
pub enum Notice {
    Failed(String),
    /// 開始說這段話，會說這麼多秒。
    Saying(String, f64),
    Quiet,
}

#[derive(Default, Clone)]
pub struct Report {
    pub avatar: String,
    pub avatars: Vec<AvatarInfo>,
    pub face: String,
    pub speaking: bool,
    pub frames_per_second: f32,
}

/// 圖層只在這條執行緒上取得畫面；主執行緒建立後就不再碰它的畫面。
pub struct Surface {
    pub layer: Retained<CAMetalLayer>,
    pub width: u32,
    pub height: u32,
}

// CAMetalLayer 的 nextDrawable 可以在任何執行緒呼叫，尺寸在啟動前就設定好，之後不會改。
unsafe impl Send for Surface {}

pub fn device() -> Option<Retained<ProtocolObject<dyn MTLDevice>>> {
    // 優先用省電的內建顯示晶片，不要為了一個小人物喚醒獨立顯示卡
    let all = MTLCopyAllDevices();
    all.iter().find(|device| device.isLowPower()).or_else(|| MTLCreateSystemDefaultDevice())
}

unsafe extern "C" {
    fn malloc_zone_pressure_relief(zone: *mut std::ffi::c_void, goal: usize) -> usize;
}

struct Gpu {
    queue: Retained<ProtocolObject<dyn MTLCommandQueue>>,
    device: *mut GpuDevice,
    target: *mut GpuRenderTarget,
    pages: Vec<u32>,
}

impl Gpu {
    fn new(metal: &ProtocolObject<dyn MTLDevice>) -> Result<Self, String> {
        let queue = metal.newCommandQueue().ok_or("無法建立 Metal 指令佇列")?;
        let mut error = engine::error_buffer();
        let device = unsafe {
            p2l_gpu_create_metal(
                std::ptr::from_ref(metal).cast::<()>() as u64,
                Retained::as_ptr(&queue).cast::<()>() as u64,
                error.as_mut_ptr(),
                error.len(),
            )
        };
        if device.is_null() {
            return Err(engine::error_text(&error));
        }
        let target = unsafe { p2l_gpu_target_create(device) };
        Ok(Self { queue, device, target, pages: Vec::new() })
    }

    fn upload(&mut self, rig: &Rig) -> Result<(), String> {
        let textures = rig.textures(TEXTURE_LIMIT)?;
        for page in self.pages.drain(..) {
            unsafe { p2l_gpu_free_texture(self.device, page) }
        }
        self.pages = textures
            .iter()
            .map(|t| unsafe {
                p2l_gpu_upload_texture(self.device, t.pixels.as_ptr(), t.width, t.height, RGBA8_PREMULTIPLIED, true, TRILINEAR)
            })
            .collect();
        drop(textures);
        // 解開的貼圖有好幾十 MB，釋放後系統仍會留著備用；載入角色很少發生，直接還回去
        unsafe { malloc_zone_pressure_relief(std::ptr::null_mut(), 0) };
        Ok(())
    }

    /// 畫一張；視窗暫時拿不到畫面（例如螢幕睡眠）時略過，回傳有沒有畫。
    fn draw(&self, rig: &Rig, framing: Framing, surface: &Surface) -> bool {
        let Some(drawable) = surface.layer.nextDrawable() else { return false };
        let (width, height) = (surface.width, surface.height);
        let (mut native, mut capacity_width, mut capacity_height, mut format) = (0_u64, 0, 0, 0);
        let ready = unsafe {
            p2l_gpu_target_ensure(
                self.device, self.target, width, height, 4, 1, &mut native, &mut capacity_width, &mut capacity_height, &mut format,
            ) && p2l_gpu_draw_rig(
                self.device, self.target, rig.raw(), self.pages.as_ptr(), self.pages.len() as u32, width, height,
                framing.scale, framing.x, framing.y,
            )
        };
        if !ready || native == 0 {
            return false;
        }
        let Some(buffer) = self.queue.commandBuffer() else { return false };
        let Some(blit) = buffer.blitCommandEncoder() else { return false };
        // 引擎回傳它自己的 MTLTexture，在下一次 target_ensure 之前都有效
        let source = unsafe { &*(native as usize as *const ProtocolObject<dyn MTLTexture>) };
        let origin = MTLOrigin { x: 0, y: 0, z: 0 };
        let size = MTLSize { width: width as usize, height: height as usize, depth: 1 };
        unsafe {
            blit.copyFromTexture_sourceSlice_sourceLevel_sourceOrigin_sourceSize_toTexture_destinationSlice_destinationLevel_destinationOrigin(
                source, 0, 0, origin, size, &drawable.texture(), 0, 0, origin,
            );
        }
        blit.endEncoding();
        let presentable: &ProtocolObject<dyn MTLDrawable> = ProtocolObject::from_ref(&*drawable);
        buffer.presentDrawable(presentable);
        buffer.commit();
        true
    }
}

impl Drop for Gpu {
    fn drop(&mut self) {
        unsafe {
            p2l_gpu_target_destroy(self.device, self.target);
            p2l_gpu_destroy(self.device);
        }
    }
}

struct Actor {
    id: String,
    rig: Rig,
    faces: Faces,
    framing: Framing,
    /// 參數名稱 → 編號、預設值、目前的值。
    parameters: HashMap<String, (u32, f32, f32)>,
    mouth: f32,
}

impl Actor {
    fn load(avatar: &Avatar, width: u32) -> Result<Self, String> {
        let rig = Rig::load(&avatar.model)?;
        let framing = rig.upper_body(width as f32);
        let mut new = Self { id: avatar.id.clone(), rig, faces: Faces::new(&avatar.profile), framing, parameters: HashMap::new(), mouth: 0.0 };
        new.restyle(avatar);
        Ok(new)
    }

    /// 換個性：用到的參數可能變多，目前的樣子接著動，不會跳一下。
    fn restyle(&mut self, avatar: &Avatar) {
        self.faces = Faces::new(&avatar.profile);
        for id in self.faces.parameters() {
            if !self.parameters.contains_key(&id)
                && let Some((index, default)) = self.rig.parameter(&id)
            {
                self.parameters.insert(id, (index, default, default));
            }
        }
    }

    /// 往目標表情靠近一步並推進動作，回傳表情是否還在變。
    /// `exact`：照原本的樣子做，不換成這個角色的替代表情。
    fn step(&mut self, wanted: &str, exact: bool, voice: f32, seconds: f32, time: f32) -> bool {
        let goal = if exact { self.faces.exact(wanted) } else { self.faces.pick(wanted).1 };
        let share = 1.0 - (-seconds / FACE_TIME).exp();
        let mut moving = false;
        for (id, (index, default, now)) in &mut self.parameters {
            let target = goal.get(id).copied().unwrap_or(*default);
            moving |= (target - *now).abs() > 0.01;
            *now += (target - *now) * share;
            self.rig.set(*index, *now);
        }
        self.mouth += (mouth_of(goal) - self.mouth) * share;
        self.rig.mouth(voice.max(self.mouth));
        self.rig.wind(((time * 0.55).sin() + 0.5 * (time * 1.27).sin()) * 0.35); // 頭不動，只讓頭髮輕輕飄
        self.rig.update(seconds);
        moving
    }
}

struct Speaking {
    playback: Playback,
    done: Sender<Result<(), String>>,
}

pub fn run(surface: Surface, metal: Retained<ProtocolObject<dyn MTLDevice>>, messages: &Receiver<Message>, notify: impl Fn(Notice)) {
    let failed = |error| notify(Notice::Failed(error));
    let mut gpu = match Gpu::new(&metal) {
        Ok(gpu) => gpu,
        Err(error) => return failed(format!("無法使用顯示晶片：{error}")),
    };
    let started = Instant::now();
    let mut mood = Mood::new(started);
    let mut actor: Option<Actor> = None;
    let mut speaking: Option<Speaking> = None;
    let mut silent_since: Option<Instant> = None;
    let mut library = Vec::new();
    let (mut visible, mut last, mut next) = (true, started, started);
    let mut ended = false;
    let (mut counted, mut frames, mut fps) = (started, 0_u32, 0.0);
    loop {
        // 看不見又沒在說話時完全不用動，只等下一個指令
        let wait = if visible || speaking.is_some() { next.saturating_duration_since(Instant::now()) } else { Duration::from_secs(3600) };
        match messages.recv_timeout(wait) {
            Ok(message) => {
                match message {
                    Message::Load(avatar) => match Actor::load(&avatar, surface.width).and_then(|new| gpu.upload(&new.rig).map(|()| new)) {
                        Ok(new) => actor = Some(new),
                        Err(error) => failed(format!("無法載入「{}」：{error}", avatar.name)),
                    },
                    Message::Restyle(avatar) => {
                        if let Some(current) = actor.as_mut().filter(|current| current.id == avatar.id) {
                            current.restyle(&avatar);
                        }
                    }
                    Message::Busy(busy) => mood.busy(busy, Instant::now()),
                    Message::TryFace(name) => mood.try_on(&name, Instant::now()),
                    Message::Library(new) => library = new,
                    Message::Visible(now) => {
                        visible = now;
                        next = Instant::now();
                        last = next; // 藏起來的時間不算，免得一出現就跳一大步
                    }
                    Message::Play { path, face, text, done } => {
                        if ended {
                            let _ = done.send(Err("助教阿蛇正在結束".into()));
                            continue;
                        }
                        finish(&mut speaking, Ok(())); // 被打斷不是失敗，對方不需要重播
                        match autoreleasepool(|_| Playback::start(&path)) {
                            Ok(playback) => {
                                mood.speak(face.as_deref(), Instant::now());
                                if let Some(text) = text {
                                    notify(Notice::Saying(text, playback.seconds()));
                                }
                                speaking = Some(Speaking { playback, done });
                                silent_since = None;
                                next = Instant::now();
                            }
                            Err(error) => {
                                let _ = done.send(Err(error));
                            }
                        }
                    }
                    Message::Stop => {
                        finish(&mut speaking, Ok(()));
                        silent_since = None;
                        mood.quiet(Instant::now());
                        notify(Notice::Quiet);
                    }
                    Message::End(stopped) => {
                        ended = true;
                        finish(&mut speaking, Ok(()));
                        let _ = stopped.send(());
                    }
                    Message::Work { session, state } => {
                        let work = match state {
                            WorkState::Thinking => Work::Thinking,
                            WorkState::Done => Work::Done,
                            WorkState::Asking => Work::Asking,
                        };
                        mood.work(&session, work, Instant::now());
                    }
                    Message::Report(reply) => {
                        let wanted = mood.face(Instant::now()).to_string();
                        reply(Report {
                            avatar: actor.as_ref().map(|a| a.id.clone()).unwrap_or_default(),
                            avatars: library.clone(),
                            face: actor.as_ref().map_or(wanted.clone(), |a| a.faces.pick(&wanted).0.to_string()),
                            speaking: speaking.is_some(),
                            frames_per_second: if visible { fps } else { 0.0 },
                        });
                    }
                }
                continue;
            }
            Err(RecvTimeoutError::Timeout) => {}
            Err(RecvTimeoutError::Disconnected) => return,
        }

        let now = Instant::now();
        let seconds = now.duration_since(last).as_secs_f32().min(0.1);
        last = now;
        let mut voice = 0.0;
        if let Some(current) = &speaking {
            if current.playback.playing() {
                voice = current.playback.mouth();
            } else {
                finish(&mut speaking, Ok(()));
                silent_since = Some(now); // 段與段之間保持說話的表情，等對方送來下一段或 stop
            }
        }
        if silent_since.is_some_and(|since| now.duration_since(since) > NEXT_PART_WITHIN) {
            mood.quiet(now);
            notify(Notice::Quiet);
            silent_since = None;
        }
        let mut moving = false;
        if let Some(current) = &mut actor {
            let wanted = mood.face(now).to_string();
            moving = current.step(&wanted, mood.trying(now), voice, seconds, now.duration_since(started).as_secs_f32());
            if let Some(reason) = current.rig.failure() {
                failed(format!("角色「{}」發生錯誤：{reason}", current.id));
                actor = None;
            } else if visible && autoreleasepool(|_| gpu.draw(&current.rig, current.framing, &surface)) {
                frames += 1;
            }
        }
        if now.duration_since(counted) >= Duration::from_secs(2) {
            fps = frames as f32 / now.duration_since(counted).as_secs_f32();
            (counted, frames) = (now, 0);
        }
        let rate = if speaking.is_some() || moving { BUSY_FPS } else { IDLE_FPS };
        next = (next + Duration::from_secs_f32(1.0 / rate)).max(now);
    }
}

fn finish(speaking: &mut Option<Speaking>, result: Result<(), String>) {
    if let Some(current) = speaking.take() {
        current.playback.stop();
        let _ = current.done.send(result);
    }
}

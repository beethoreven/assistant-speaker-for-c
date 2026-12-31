//! 畫圖執行緒：擁有角色、表情與聲音，決定每一刻的樣子並畫到視窗。
//!
//! 等待畫面更新會卡住執行緒，放在主執行緒會讓選單和拖曳沒有反應，所以獨立一條。

use super::audio::Playback;
use super::load::Load;
use super::log::log;
use crate::engine::{self, Framing, Rig, Texture};
use crate::face::{Faces, mouth_of};
use crate::mood::{Mood, Work};
use crate::protocol::{AvatarInfo, WorkState};
use crate::store::Avatar;
use block2::RcBlock;
use objc2::rc::{Retained, autoreleasepool};
use objc2::runtime::ProtocolObject;
use objc2_metal::{
    MTLBlitCommandEncoder, MTLCommandBuffer, MTLCommandBufferStatus, MTLCommandEncoder, MTLCommandQueue, MTLCopyAllDevices, MTLCreateSystemDefaultDevice,
    MTLDevice, MTLDrawable, MTLOrigin, MTLSize, MTLTexture,
};
use objc2_quartz_core::{CAMetalDrawable, CAMetalLayer, CATransaction};
use p2l_runtime::ffi::*;
use p2l_runtime::gpu::{GpuDevice, GpuRenderTarget};
use std::collections::HashMap;
use std::path::PathBuf;
use std::ptr::NonNull;
use std::sync::mpsc::{Receiver, RecvTimeoutError, Sender, TryRecvError, channel};
use std::thread;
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
/// 圖層最多同時有三張畫布；都還沒畫好時再要一張，整條執行緒會停住最多一秒。
const CANVASES: usize = 3;
/// 改用另一顆顯示晶片時，隔這麼久讓原本那顆畫一張，看它有空了沒有。
const PROBE_EVERY: Duration = Duration::from_secs(1);
/// 原本的顯示晶片順了這麼久才換回去，不然忙一陣、停一陣的時候會一直換來換去。
const BACK_AFTER: Duration = Duration::from_secs(60);
/// 換過去之後畫好這麼多張，新的圖層上一定有畫面了。
const SETTLED: u32 = 3;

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
    /// 改用另一顆顯示晶片時的圖層，平常藏著。同一個圖層的畫面要照順序顯示，共用的話新畫面會排在塞住的舊畫面後面。
    pub spare: Retained<CAMetalLayer>,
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

/// 解開貼圖要好幾秒，兩顆顯示晶片都要用時只解一次。
fn upload<'a>(rig: &Rig, gpus: impl IntoIterator<Item = &'a mut Gpu>) -> Result<(), String> {
    let textures = rig.textures(TEXTURE_LIMIT)?;
    for gpu in gpus {
        gpu.upload(&textures);
    }
    drop(textures);
    // 解開的貼圖有好幾十 MB，釋放後系統仍會留著備用；載入角色很少發生，直接還回去
    unsafe { malloc_zone_pressure_relief(std::ptr::null_mut(), 0) };
    Ok(())
}

/// 平常那顆以外的另一顆顯示晶片；很多電腦沒有。
fn other_device(usual: u64) -> Option<Retained<ProtocolObject<dyn MTLDevice>>> {
    MTLCopyAllDevices().iter().find(|device| device.registryID() != usual)
}

struct Finished {
    sent: Instant,
    at: Instant,
    failed: bool,
}

struct Gpu {
    metal: Retained<ProtocolObject<dyn MTLDevice>>,
    queue: Retained<ProtocolObject<dyn MTLCommandQueue>>,
    device: *mut GpuDevice,
    target: *mut GpuRenderTarget,
    pages: Vec<u32>,
    load: Load,
    /// 每一張畫好時送來。送的是系統的執行緒。
    finished: (Sender<Finished>, Receiver<Finished>),
}

// Metal 的物件可以跨執行緒使用；`Gpu` 不能複製，同一時間只有一條執行緒擁有它。
unsafe impl Send for Gpu {}

impl Gpu {
    fn new(metal: Retained<ProtocolObject<dyn MTLDevice>>) -> Result<Self, String> {
        let queue = metal.newCommandQueue().ok_or("無法建立 Metal 指令佇列")?;
        let mut error = engine::error_buffer();
        let device = unsafe {
            p2l_gpu_create_metal(
                Retained::as_ptr(&metal).cast::<()>() as u64,
                Retained::as_ptr(&queue).cast::<()>() as u64,
                error.as_mut_ptr(),
                error.len(),
            )
        };
        if device.is_null() {
            return Err(engine::error_text(&error));
        }
        let target = unsafe { p2l_gpu_target_create(device) };
        Ok(Self { metal, queue, device, target, pages: Vec::new(), load: Load::default(), finished: channel() })
    }

    fn upload(&mut self, textures: &[Texture]) {
        for page in self.pages.drain(..) {
            unsafe { p2l_gpu_free_texture(self.device, page) }
        }
        self.pages = textures
            .iter()
            .map(|t| unsafe {
                p2l_gpu_upload_texture(self.device, t.pixels.as_ptr(), t.width, t.height, RGBA8_PREMULTIPLIED, true, TRILINEAR)
            })
            .collect();
    }

    /// 記下畫好的，回傳有幾張。
    fn collect(&mut self) -> u32 {
        let mut count = 0;
        for one in self.finished.1.try_iter() {
            self.load.finished(one.sent, one.at);
            if one.failed {
                self.load.failed();
            }
            count += 1;
        }
        count
    }

    /// 畫一張；視窗暫時拿不到畫面（例如螢幕睡眠）時略過，回傳有沒有畫。
    fn draw(&mut self, rig: &Rig, framing: Framing, layer: &CAMetalLayer, size: (u32, u32)) -> bool {
        if self.load.unfinished() >= CANVASES {
            return false;
        }
        let started = Instant::now();
        let Some(drawable) = layer.nextDrawable() else { return false };
        self.paint(rig, framing, size, started, Some((&drawable.texture(), ProtocolObject::from_ref(&*drawable))))
    }

    /// 畫一張但不顯示，只量要多久。
    fn probe(&mut self, rig: &Rig, framing: Framing, size: (u32, u32)) {
        self.paint(rig, framing, size, Instant::now(), None);
    }

    fn paint(
        &mut self, rig: &Rig, framing: Framing, (width, height): (u32, u32), started: Instant,
        shown: Option<(&ProtocolObject<dyn MTLTexture>, &ProtocolObject<dyn MTLDrawable>)>,
    ) -> bool {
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
        // 不顯示的只搬一個點到旁邊：要排在畫圖後面，才量得到畫完的時間
        let (canvas, to, size) = match shown {
            Some((canvas, _)) => (canvas, origin, MTLSize { width: width as usize, height: height as usize, depth: 1 }),
            None => (source, MTLOrigin { x: 1, y: 1, z: 0 }, MTLSize { width: 1, height: 1, depth: 1 }),
        };
        unsafe {
            blit.copyFromTexture_sourceSlice_sourceLevel_sourceOrigin_sourceSize_toTexture_destinationSlice_destinationLevel_destinationOrigin(
                source, 0, 0, origin, size, canvas, 0, 0, to,
            );
        }
        blit.endEncoding();
        if let Some((_, drawable)) = shown {
            buffer.presentDrawable(drawable);
        }
        let finished = self.finished.0.clone();
        let done = RcBlock::new(move |buffer: NonNull<ProtocolObject<dyn MTLCommandBuffer>>| {
            let failed = unsafe { buffer.as_ref() }.status() == MTLCommandBufferStatus::Error;
            let _ = finished.send(Finished { sent: started, at: Instant::now(), failed });
        });
        unsafe { buffer.addCompletedHandler(RcBlock::as_ptr(&done)) };
        self.load.sent(started);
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

/// 平常用省電的那顆顯示晶片；它忙起來就換到另一顆，順了再換回來，不讓耗電的那顆一直醒著。
struct Chips {
    usual: Gpu,
    other: Option<Gpu>,
    /// 現在用另一顆畫。
    away: bool,
    /// 剛換過，新的那顆畫好幾張了。夠了才把舊的圖層藏起來，中間才不會閃一下。
    settling: Option<u32>,
    /// 正在背景準備另一顆：叫醒它、解開貼圖要好幾秒，這段時間照樣用原本那顆畫。
    preparing: Option<Receiver<Result<Option<Gpu>, String>>>,
    /// 沒有另一顆，或是用不了。重新打開 App 才會再試。
    alone: bool,
    probed: Instant,
}

impl Chips {
    fn new(usual: Gpu) -> Self {
        Self { usual, other: None, away: false, settling: None, preparing: None, alone: false, probed: Instant::now() }
    }

    fn upload(&mut self, rig: &Rig) -> Result<(), String> {
        self.preparing = None; // 準備的是上一個角色
        upload(rig, std::iter::once(&mut self.usual).chain(&mut self.other))
    }

    fn draw(&mut self, actor: &Actor, surface: &Surface) -> bool {
        let (now, size) = (Instant::now(), (surface.width, surface.height));
        let done = (self.usual.collect(), self.other.as_mut().map_or(0, Gpu::collect));
        if let Some(other) = self.other.as_ref().filter(|other| self.away && other.load.broken(now)) {
            log(format!("{} 沒有反應，換回 {}，重新打開之前不再用它", other.metal.name(), self.usual.metal.name()));
            self.rest(surface);
            self.give_up();
        }
        if let Some(count) = &mut self.settling {
            *count += if self.away { done.1 } else { done.0 };
            if *count >= SETTLED {
                self.settle(surface);
            } else if !self.away && self.usual.load.busy(now) {
                self.turn(true, surface); // 正要換回去，它又忙起來
            }
        } else if self.away {
            if self.usual.load.calm_for(now) >= BACK_AFTER {
                log(format!("{} 有空了，換回去", self.usual.metal.name()));
                self.turn(false, surface);
            } else if self.usual.load.unfinished() == 0 && now.duration_since(self.probed) >= PROBE_EVERY {
                self.probed = now;
                self.usual.probe(&actor.rig, actor.framing, size);
            }
        } else if let Some(preparing) = &self.preparing {
            match preparing.try_recv() {
                Ok(Ok(Some(other))) => {
                    log(format!("{} 太忙，先換到 {}", self.usual.metal.name(), other.metal.name()));
                    surface.spare.setDevice(Some(&other.metal));
                    self.other = Some(other);
                    self.preparing = None;
                    self.turn(true, surface);
                }
                Ok(Ok(None)) => self.give_up(),
                Ok(Err(error)) => {
                    log(format!("{} 太忙，另一顆也不能用：{error}", self.usual.metal.name()));
                    self.give_up();
                }
                Err(TryRecvError::Disconnected) => self.give_up(),
                Err(TryRecvError::Empty) => {}
            }
        } else if !self.alone && self.usual.load.busy(now) {
            self.preparing = Some(prepare(self.usual.metal.registryID(), actor.model.clone(), actor.framing, size));
        }
        match &mut self.other {
            Some(other) if self.away => other.draw(&actor.rig, actor.framing, &surface.spare, size),
            _ => self.usual.draw(&actor.rig, actor.framing, &surface.layer, size),
        }
    }

    fn give_up(&mut self) {
        self.preparing = None;
        self.alone = true;
    }

    fn turn(&mut self, away: bool, surface: &Surface) {
        self.away = away;
        self.settling = Some(0);
        show(if away { &surface.spare } else { &surface.layer }, true);
    }

    /// 換好了：藏起沒在用的圖層。換回平常那顆時把另一顆放掉，它才會休息。
    fn settle(&mut self, surface: &Surface) {
        self.settling = None;
        if self.away {
            show(&surface.layer, false);
        } else {
            show(&surface.spare, false);
            surface.spare.setDevice(None);
            if let Some(other) = self.other.take() {
                thread::spawn(move || drop(other)); // 它如果壞了，放掉也可能卡住
            }
        }
    }

    /// 人物收起來，或另一顆壞了：不用等，直接換回平常那顆。
    fn rest(&mut self, surface: &Surface) {
        self.preparing = None;
        if self.other.is_some() {
            self.turn(false, surface);
            self.settle(surface);
        }
    }
}

fn show(layer: &CAMetalLayer, visible: bool) {
    CATransaction::begin();
    CATransaction::setDisableActions(true); // 不要淡入淡出
    layer.setHidden(!visible);
    CATransaction::commit();
}

/// 在背景把角色準備到另一顆顯示晶片上。另外讀一份角色檔，不跟正在畫的那份搶。
fn prepare(usual: u64, model: PathBuf, framing: Framing, size: (u32, u32)) -> Receiver<Result<Option<Gpu>, String>> {
    let (send, receive) = channel();
    thread::spawn(move || {
        let ready = autoreleasepool(|_| {
            let Some(device) = other_device(usual) else { return Ok(None) };
            let rig = Rig::load(&model)?;
            let mut gpu = Gpu::new(device)?;
            upload(&rig, [&mut gpu])?;
            gpu.probe(&rig, framing, size); // 先畫一張：第一張要編譯，比較久
            Ok(Some(gpu))
        });
        let _ = send.send(ready);
    });
    receive
}

struct Actor {
    id: String,
    model: PathBuf,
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
        let mut new = Self { id: avatar.id.clone(), model: avatar.model.clone(), rig, faces: Faces::new(&avatar.profile), framing, parameters: HashMap::new(), mouth: 0.0 };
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
    let mut chips = match Gpu::new(metal) {
        Ok(gpu) => Chips::new(gpu),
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
                    Message::Load(avatar) => match Actor::load(&avatar, surface.width).and_then(|new| chips.upload(&new.rig).map(|()| new)) {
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
                        if !visible {
                            chips.rest(&surface);
                        }
                        next = Instant::now();
                        last = next; // 藏起來的時間不算，免得一出現就跳一大步
                    }
                    Message::Play { path, face, text, done } => {
                        if ended {
                            let _ = done.send(Err("語音助教正在結束".into()));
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
            } else if visible && autoreleasepool(|_| chips.draw(current, &surface)) {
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

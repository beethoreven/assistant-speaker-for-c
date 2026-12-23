//! 角色引擎的安全包裝：載入角色、設定參數、推進時間。引擎本身是 C 介面，指標只留在這個檔案裡。

use p2l_runtime::ffi::*;
use std::ffi::{CStr, CString, c_char};
use std::path::Path;

const BLINK: u32 = 1;
const BREATH: u32 = 2;
const LIP_SYNC: u32 = 8;
const ERROR_SIZE: usize = 512;

pub fn error_text(buffer: &[c_char; ERROR_SIZE]) -> String {
    // 引擎保證以 0 結尾；最後一格再補一次，避免萬一
    let mut copy = *buffer;
    copy[ERROR_SIZE - 1] = 0;
    unsafe { CStr::from_ptr(copy.as_ptr()) }.to_string_lossy().into_owned()
}

pub fn error_buffer() -> [c_char; ERROR_SIZE] {
    [0; ERROR_SIZE]
}

/// 一張貼圖：預乘透明度的 RGBA。
pub struct Texture {
    pub width: u32,
    pub height: u32,
    pub pixels: Vec<u8>,
}

/// 畫面取景：角色座標乘上 `scale` 再加位移，就是視窗像素。
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct Framing {
    pub scale: f32,
    pub x: f32,
    pub y: f32,
}

pub struct Rig {
    handle: *mut Handle,
}

// 引擎允許角色在不同執行緒使用，只要同一時間只有一個；`Rig` 不能複製，擁有它的執行緒就是唯一的使用者。
unsafe impl Send for Rig {}

impl Rig {
    pub fn load(path: &Path) -> Result<Self, String> {
        let name = CString::new(path.to_string_lossy().as_bytes()).map_err(|_| "檔案路徑不合法".to_string())?;
        let mut error = error_buffer();
        let handle = unsafe { p2l_rig_load_file(name.as_ptr(), 1, error.as_mut_ptr(), ERROR_SIZE) };
        if handle.is_null() {
            return Err(error_text(&error));
        }
        unsafe {
            p2l_behaviors(handle, BLINK | BREATH | LIP_SYNC);
            p2l_behavior_strength(handle, 0.35, 0.0, 0.0);
            p2l_evaluate(handle);
        }
        Ok(Self { handle })
    }

    pub fn raw(&self) -> *const Handle {
        self.handle
    }

    /// 引擎內部出錯後，這個角色就不能再用了；回傳原因。
    pub fn failure(&self) -> Option<String> {
        let text = unsafe { p2l_rig_failure(self.handle) };
        if text.is_null() {
            return None;
        }
        let text = unsafe { CStr::from_ptr(text) }.to_string_lossy().into_owned();
        (!text.is_empty()).then_some(text)
    }

    pub fn update(&mut self, seconds: f32) {
        unsafe { p2l_update(self.handle, seconds) }
    }

    /// 參數的編號與預設值；角色沒有這個參數就是 `None`。
    pub fn parameter(&self, id: &str) -> Option<(u32, f32)> {
        let id = CString::new(id).ok()?;
        let index = u32::try_from(unsafe { p2l_parameter_index(self.handle, id.as_ptr()) }).ok()?;
        let (mut min, mut max, mut default) = (0.0, 0.0, 0.0);
        unsafe { p2l_parameter_range(self.handle, index, &mut min, &mut max, &mut default) }.then_some((index, default))
    }

    pub fn set(&mut self, index: u32, value: f32) {
        unsafe { p2l_set_parameter(self.handle, index, value) }
    }

    pub fn mouth(&mut self, open: f32) {
        unsafe { p2l_lip_sync(self.handle, open.clamp(0.0, 1.0)) }
    }

    pub fn wind(&mut self, x: f32) {
        unsafe { p2l_physics_wind(self.handle, x, 0.0) }
    }

    /// 所有貼圖，縮到最長邊不超過 `limit`：視窗很小，用原尺寸只會多佔記憶體。
    pub fn textures(&self, limit: u32) -> Result<Vec<Texture>, String> {
        (0..unsafe { p2l_texture_count(self.handle) })
            .map(|index| {
                let (mut length, mut width, mut height) = (0, 0, 0);
                let data = unsafe { p2l_texture_png(self.handle, index, &mut length, &mut width, &mut height) };
                if data.is_null() {
                    return Err(format!("第 {index} 張貼圖不是內嵌的 PNG"));
                }
                let image = p2l_runtime::png::decode(unsafe { std::slice::from_raw_parts(data, length) })
                    .ok_or_else(|| format!("第 {index} 張貼圖解不開"))?;
                let mut texture = Texture { width: image.width, height: image.height, pixels: image.rgba.to_vec() };
                premultiply(&mut texture.pixels);
                while texture.width.max(texture.height) > limit {
                    texture = halve(&texture);
                }
                Ok(texture)
            })
            .collect()
    }

    fn bounds(&self, wanted: impl Fn(&str) -> bool) -> Option<[f32; 4]> {
        let mut found: Option<[f32; 4]> = None;
        for index in 0..unsafe { p2l_mesh_count(self.handle) } {
            let id = unsafe { p2l_mesh_id(self.handle, index) };
            if id.is_null() || !wanted(&unsafe { CStr::from_ptr(id) }.to_string_lossy().to_lowercase()) {
                continue;
            }
            let [mut a, mut b, mut c, mut d] = [0.0_f32; 4];
            if unsafe { p2l_mesh_bounds(self.handle, index, &mut a, &mut b, &mut c, &mut d) } {
                found = Some(found.map_or([a, b, c, d], |f| [f[0].min(a), f[1].min(b), f[2].max(c), f[3].max(d)]));
            }
        }
        found
    }

    /// 以臉為中心取上半身。找不到臉的圖層時，用整個角色的寬度估。
    pub fn upper_body(&self, width: f32) -> Framing {
        let all = self.bounds(|_| true).unwrap_or([0.0, 0.0, 1.0, 1.0]);
        let (center, face_width) = match self.bounds(|id| id.contains("face")) {
            Some(face) => ((face[0] + face[2]) / 2.0, face[2] - face[0]),
            None => ((all[0] + all[2]) / 2.0, (all[2] - all[0]) / 3.0),
        };
        frame(center, face_width, all[1], width)
    }
}

impl Drop for Rig {
    fn drop(&mut self) {
        unsafe { p2l_rig_free(self.handle) }
    }
}

fn frame(center: f32, face_width: f32, top: f32, width: f32) -> Framing {
    let scale = width / (face_width.max(1.0) * 2.7);
    Framing { scale, x: width / 2.0 - center * scale, y: width * 0.028 - top * scale }
}

fn premultiply(pixels: &mut [u8]) {
    for pixel in pixels.chunks_exact_mut(4) {
        let alpha = u16::from(pixel[3]);
        for channel in &mut pixel[..3] {
            *channel = ((u16::from(*channel) * alpha + 127) / 255) as u8;
        }
    }
}

/// 長寬各縮一半，四個像素取平均。像素要先預乘，透明邊緣才不會混進雜色。
fn halve(source: &Texture) -> Texture {
    let (width, height) = ((source.width / 2).max(1), (source.height / 2).max(1));
    let at = |x: u32, y: u32, c: usize| {
        let (x, y) = (x.min(source.width - 1) as usize, y.min(source.height - 1) as usize);
        u32::from(source.pixels[(y * source.width as usize + x) * 4 + c])
    };
    let mut pixels = Vec::with_capacity((width * height * 4) as usize);
    for y in 0..height {
        for x in 0..width {
            for c in 0..4 {
                let sum = at(x * 2, y * 2, c) + at(x * 2 + 1, y * 2, c) + at(x * 2, y * 2 + 1, c) + at(x * 2 + 1, y * 2 + 1, c);
                pixels.push(((sum + 2) / 4) as u8);
            }
        }
    }
    Texture { width, height, pixels }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn the_face_is_centered_and_the_head_touches_the_top_margin() {
        let framing = frame(600.0, 200.0, 40.0, 500.0);
        assert!((600.0 * framing.scale + framing.x - 250.0).abs() < 0.01);
        assert!((40.0 * framing.scale + framing.y - 14.0).abs() < 0.01);
    }

    #[test]
    fn shrinking_keeps_clear_pixels_from_tinting_the_edge() {
        let mut pixels = vec![255, 0, 0, 255, 0, 255, 0, 0, 255, 0, 0, 255, 0, 255, 0, 0]; // 紅色旁邊是全透明的綠色
        premultiply(&mut pixels);
        let small = halve(&Texture { width: 2, height: 2, pixels });
        assert_eq!(small.pixels, [128, 0, 0, 128]);
    }

    #[test]
    fn a_missing_file_is_an_error_not_a_crash() {
        assert!(Rig::load(Path::new("/沒有/這個/檔案.p2lrt")).is_err());
    }
}

//! 表情：共用的表情表，加上每個角色的個性，算出這個角色實際會做的表情。

use serde::Deserialize;
use std::collections::BTreeMap;

/// 一種表情：參數名稱 → 數值。`_mouth` 是嘴巴至少張開多少，不是角色的參數。
pub type Expression = BTreeMap<String, f32>;

pub const NEUTRAL: &str = "平常";
const MOUTH: &str = "_mouth";
const BASE: &str = include_str!("../../shared/assets/expressions.json");
/// 給使用者看的順序：預設的排最前面，相近的放一起。這裡沒有的（角色自己的）接在後面。
const ORDER: [&str; 13] =
    [NEUTRAL, "微笑", "大笑", "害羞", "驚訝", "認可", "疑惑", "思考", "難過", "生氣", "冷眼", "別開視線", "想睡"];

/// 角色個性。全部省略也能用：固定正面、用共用的表情。
#[derive(Debug, Clone, Deserialize)]
#[serde(default)]
pub struct Profile {
    pub name: String,
    /// 固定正面：拿掉所有轉頭、歪頭、轉身的動作。自動綁定的側臉容易變形，所以預設開。
    pub front_only: bool,
    pub style: Style,
    /// 參數的上下限，套用在每一種表情上，例如嘴角永遠不上揚。
    pub limits: BTreeMap<String, [f32; 2]>,
    /// 這個角色不做的表情 → 改做哪一種。
    pub replace: BTreeMap<String, String>,
    /// 這個角色自己的表情；跟共用的同名時以這裡為準。
    pub expressions: BTreeMap<String, Expression>,
}

impl Default for Profile {
    fn default() -> Self {
        Self { name: String::new(), front_only: true, style: Style::default(), limits: BTreeMap::new(), replace: BTreeMap::new(), expressions: BTreeMap::new() }
    }
}

/// 個性的四個數字，套用在每一種表情上。
#[derive(Debug, Clone, PartialEq, Deserialize)]
#[serde(default)]
pub struct Style {
    /// 笑的程度：0 完全不會笑，1 正常。
    pub smile: f32,
    /// 表情的幅度：小於 1 冷淡，大於 1 誇張。
    pub energy: f32,
    /// 平常眼睛張開的程度。
    pub eyes: f32,
    /// 平常嘴角的位置：負的往下，正的往上。
    pub mouth: f32,
}

impl Default for Style {
    fn default() -> Self {
        Self { smile: 1.0, energy: 1.0, eyes: 1.0, mouth: 0.0 }
    }
}

impl Style {
    fn apply(&self, face: &mut Expression) {
        for (id, value) in face.iter_mut() {
            *value *= match id.as_str() {
                "ParamMouthForm" => 1.0,
                id if id.ends_with("Smile") => self.smile.min(1.0) * self.energy,
                id if id.starts_with("ParamEye") && id.ends_with("Open") => {
                    *value = 1.0 + (*value - 1.0) * self.energy; // 1 是正常張開，縮放的是跟它的差距
                    1.0
                }
                MOUTH | "ParamBlush" => 1.0, // 臉紅是害羞的重點，再冷淡的角色也看得出來
                _ => self.energy,
            };
        }
        for id in ["ParamEyeLOpen", "ParamEyeROpen"] {
            *face.entry(id.into()).or_insert(1.0) *= self.eyes;
        }
        let corner = face.entry("ParamMouthForm".into()).or_insert(0.0);
        let up = if *corner > 0.0 { *corner * self.smile } else { *corner };
        *corner = (up * self.energy + self.mouth).clamp(-1.0, 1.0);
        if self.smile <= 0.0 {
            *corner = corner.min(0.0); // 不會笑：嘴角永遠不上揚
        }
    }
}

#[derive(Debug, Clone)]
pub struct Faces {
    all: BTreeMap<String, Expression>,
    replace: BTreeMap<String, String>,
}

impl Faces {
    pub fn new(profile: &Profile) -> Self {
        let mut all: BTreeMap<String, Expression> = serde_json::from_str(BASE).expect("內建表情表格式錯誤");
        all.extend(profile.expressions.clone());
        for face in all.values_mut() {
            if profile.style != Style::default() {
                profile.style.apply(face);
            }
            if profile.front_only {
                face.retain(|id, _| !id.starts_with("ParamAngle") && !id.starts_with("ParamBodyAngle"));
            }
            for (id, [low, high]) in &profile.limits {
                let value = face.get(id).copied().unwrap_or(0.0);
                face.insert(id.clone(), value.max(*low).min(*high));
            }
        }
        Self { all, replace: profile.replace.clone() }
    }

    /// 想要的表情 → 這個角色實際做的表情。不認得的名稱回到平常。
    pub fn pick<'a>(&'a self, wanted: &'a str) -> (&'a str, &'a Expression) {
        let mut name = wanted;
        for _ in 0..4 {
            // 替換可以接替換，但設定寫成循環時要停得下來
            match self.replace.get(name) {
                Some(next) => name = next,
                None => break,
            }
        }
        match self.all.get(name) {
            Some(face) if !self.replace.contains_key(name) => (name, face),
            _ => (NEUTRAL, &self.all[NEUTRAL]),
        }
    }

    /// 所有表情用到的參數，換表情時沒寫到的要回到預設值。
    pub fn parameters(&self) -> Vec<String> {
        let mut ids: Vec<String> = self.all.values().flat_map(|f| f.keys()).filter(|id| *id != MOUTH).cloned().collect();
        ids.sort();
        ids.dedup();
        ids
    }

    /// 全部的表情，包含這個角色會改做別種的。
    pub fn all_names(&self) -> Vec<&str> {
        let mut names: Vec<&str> = self.all.keys().map(String::as_str).collect();
        names.sort_by_key(|name| ORDER.iter().position(|known| known == name).unwrap_or(ORDER.len()));
        names
    }

    /// Claude 可以標註的表情：這個角色真的會做的。
    pub fn names(&self) -> Vec<&str> {
        self.all_names().into_iter().filter(|name| !self.replace.contains_key(*name)).collect()
    }

    /// 這個表情原本的樣子，不管這個角色會不會改做別種。使用者要先看過才能決定要不要換掉。
    pub fn exact(&self, name: &str) -> &Expression {
        self.all.get(name).unwrap_or(&self.all[NEUTRAL])
    }
}

pub fn mouth_of(face: &Expression) -> f32 {
    face.get(MOUTH).copied().unwrap_or(0.0)
}

#[cfg(test)]
mod tests {
    use super::*;

    fn stern() -> Profile {
        serde_json::from_str(
            r#"{"limits": {"ParamMouthForm": [-1, -0.22], "ParamEyeLSmile": [0, 0]},
                "replace": {"微笑": "認可", "大笑": "認可"},
                "expressions": {"認可": {"ParamMouthForm": 0.9, "ParamBrowLY": 0.3}}}"#,
        )
        .unwrap()
    }

    #[test]
    fn a_character_who_never_smiles_shows_another_face_instead() {
        let faces = Faces::new(&stern());
        assert_eq!(faces.pick("微笑").0, "認可");
        assert_eq!(faces.pick("大笑").0, "認可");
        assert!(!faces.names().contains(&"微笑"));
        assert_eq!(faces.all_names()[..3], ["平常", "微笑", "大笑"]);
        assert_ne!(faces.exact("微笑"), faces.pick("微笑").1); // 試的時候看得到原本的
        assert_eq!(faces.exact("沒有這種"), faces.pick("平常").1);
    }

    #[test]
    fn limits_hold_for_every_face_even_ones_that_do_not_mention_the_parameter() {
        let faces = Faces::new(&stern());
        for name in faces.names() {
            assert!(faces.pick(name).1["ParamMouthForm"] <= -0.22, "{name} 的嘴角上揚了");
            assert_eq!(faces.pick(name).1["ParamEyeLSmile"], 0.0);
        }
    }

    #[test]
    fn front_only_removes_every_head_and_body_turn() {
        let front = Faces::new(&Profile::default());
        assert!(front.parameters().iter().all(|id| !id.contains("Angle") || id.starts_with("ParamBrow")));
        let free = Faces::new(&Profile { front_only: false, ..Profile::default() });
        assert!(free.parameters().contains(&"ParamAngleX".to_string()));
    }

    #[test]
    fn unknown_or_circular_names_fall_back_to_neutral() {
        assert_eq!(Faces::new(&Profile::default()).pick("沒有這種").0, NEUTRAL);
        let loops: Profile = serde_json::from_str(r#"{"replace": {"微笑": "大笑", "大笑": "微笑"}}"#).unwrap();
        assert_eq!(Faces::new(&loops).pick("微笑").0, NEUTRAL);
    }

    #[test]
    fn a_style_changes_every_face_but_the_default_changes_nothing() {
        let plain = Faces::new(&Profile::default());
        let style = |style| Faces::new(&Profile { style, ..Profile::default() });
        assert_eq!(style(Style::default()).all, plain.all);
        let cold = style(Style { smile: 0.0, energy: 0.5, eyes: 0.8, mouth: 0.2 });
        assert!(cold.all.values().all(|face| face["ParamMouthForm"] <= 0.0 && face["ParamEyeLOpen"] <= 1.0));
        assert_eq!(cold.all["微笑"]["ParamEyeLSmile"], 0.0);
        assert!(cold.all["驚訝"]["ParamBrowLY"] < plain.all["驚訝"]["ParamBrowLY"]);
        let lively = style(Style { energy: 1.4, ..Style::default() });
        assert!(lively.all["想睡"]["ParamEyeLOpen"] < plain.all["想睡"]["ParamEyeLOpen"]); // 差距放大，不是眼睛變大
    }
}

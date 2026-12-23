//! 對嘴：把聲音樣本變成每一刻嘴巴該張開多少。

const FRAMES_PER_SECOND: usize = 60;
const GATE: f32 = 0.003; // 約 -50 dB，比這還小聲當成沒有聲音
const PEAK_FLOOR: f32 = 0.01;
const PEAK_DECAY_PER_SECOND: f32 = 0.5; // 最大音量慢慢往下降，小聲的句子嘴巴也張得開
const ATTACK: f32 = 0.030;
const RELEASE: f32 = 0.075;

#[derive(Debug, Clone, Default)]
pub struct Lips {
    levels: Vec<f32>,
}

impl Lips {
    pub fn new(samples: &[f32], sample_rate: f64) -> Self {
        let step = (sample_rate / FRAMES_PER_SECOND as f64).max(1.0) as usize;
        let dt = 1.0 / FRAMES_PER_SECOND as f32;
        let (mut peak, mut level) = (PEAK_FLOOR, 0.0_f32);
        let levels = samples
            .chunks(step)
            .map(|chunk| {
                let rms = (chunk.iter().map(|s| s * s).sum::<f32>() / chunk.len() as f32).sqrt();
                peak = rms.max(peak * PEAK_DECAY_PER_SECOND.powf(dt)).max(PEAK_FLOOR);
                let target = if rms < GATE { 0.0 } else { (rms / peak).powf(1.4) };
                let time = if target > level { ATTACK } else { RELEASE };
                level += (target - level) * (1.0 - (-dt / time).exp());
                level
            })
            .collect();
        Self { levels }
    }

    pub fn at(&self, seconds: f64) -> f32 {
        if seconds < 0.0 {
            return 0.0;
        }
        self.levels.get((seconds * FRAMES_PER_SECOND as f64) as usize).copied().unwrap_or(0.0)
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    const RATE: f64 = 24_000.0;

    fn tone(seconds: f64, volume: f32) -> Vec<f32> {
        (0..(seconds * RATE) as usize).map(|i| (i as f32 * 0.08).sin() * volume).collect()
    }

    #[test]
    fn opens_with_sound_and_closes_in_silence() {
        let mut samples = tone(0.5, 0.4);
        samples.extend(vec![0.0; (0.5 * RATE) as usize]);
        let lips = Lips::new(&samples, RATE);
        assert!(lips.at(0.3) > 0.7);
        assert!(lips.at(0.95) < 0.05);
        assert_eq!(lips.at(5.0), 0.0); // 聲音結束之後
    }

    #[test]
    fn quiet_voices_still_open_the_mouth() {
        assert!(Lips::new(&tone(1.0, 0.03), RATE).at(0.5) > 0.6);
        assert!(Lips::new(&tone(1.0, 0.001), RATE).at(0.5) < 0.05); // 雜訊不算
    }
}

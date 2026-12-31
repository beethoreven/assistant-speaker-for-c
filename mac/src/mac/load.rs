//! 顯示晶片忙不忙：看送出去的畫面多久才畫好。
//!
//! 晶片塞滿時（例如一邊錄影，一邊開著很大的視窗），畫面要排隊好幾秒，畫好已經過期，系統直接丟掉：
//! 嘴巴和頭髮停住，聲音卻還在播。所以變慢了就要先處理，不能等到塞滿。

use std::collections::VecDeque;
use std::time::{Duration, Instant};

/// 平常 10 毫秒左右；錄影時就算沒有塞滿，每一張也都超過這麼久。
const SLOW: Duration = Duration::from_millis(30);
/// 連續這麼多張都慢才算忙。打開視窗、切換桌面時也會慢幾張，那不算。
const BUSY: u32 = 15;
/// 塞滿時「畫好了」的通知要好幾秒才會來，所以還沒畫好的也要看。
const HUNG: Duration = Duration::from_millis(250);
/// 這麼久都沒畫好就不是忙，是壞了。
const BROKEN: Duration = Duration::from_secs(2);
/// 平常也會零星慢一張，連續這麼多張才算又忙起來。
const NOT_CALM: u32 = 3;

#[derive(Default)]
pub struct Load {
    unfinished: VecDeque<Instant>,
    slow: u32,
    calm_since: Option<Instant>,
    failed: bool,
}

impl Load {
    pub fn sent(&mut self, at: Instant) {
        self.unfinished.push_back(at);
    }

    /// `sent` 那時送出去的畫好了。
    pub fn finished(&mut self, sent: Instant, at: Instant) {
        self.unfinished.retain(|other| *other != sent);
        if at.duration_since(sent) > SLOW {
            self.slow += 1;
            if self.slow >= NOT_CALM {
                self.calm_since = None;
            }
        } else {
            self.slow = 0;
            self.calm_since.get_or_insert(at);
        }
    }

    /// 系統說這一張畫失敗了。
    pub fn failed(&mut self) {
        self.failed = true;
    }

    pub fn unfinished(&self) -> usize {
        self.unfinished.len()
    }

    pub fn busy(&self, now: Instant) -> bool {
        self.slow >= BUSY || self.waited(now) > HUNG
    }

    pub fn broken(&self, now: Instant) -> bool {
        self.failed || self.waited(now) > BROKEN
    }

    /// 最早送出去、還沒畫好的那張等了多久。
    fn waited(&self, now: Instant) -> Duration {
        self.unfinished.front().map_or(Duration::ZERO, |sent| now.duration_since(*sent))
    }

    /// 已經順了這麼久。
    pub fn calm_for(&self, now: Instant) -> Duration {
        match self.calm_since {
            Some(since) if self.waited(now) <= HUNG => now.duration_since(since),
            _ => Duration::ZERO,
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    const FRAME: Duration = Duration::from_millis(33);

    fn draw(load: &mut Load, from: Instant, frames: u32, took: u64) -> Instant {
        (0..frames).fold(from, |now, _| {
            load.sent(now);
            load.finished(now, now + Duration::from_millis(took));
            now + FRAME
        })
    }

    #[test]
    fn a_few_slow_frames_are_normal_but_slow_all_the_time_is_busy() {
        let mut load = Load::default();
        let now = draw(&mut load, Instant::now(), 60, 10);
        let now = draw(&mut load, now, 6, 80); // 打開一個大視窗
        let now = draw(&mut load, now, 1, 10);
        let now = draw(&mut load, now, 14, 40);
        assert!(!load.busy(now));
        let now = draw(&mut load, now, 1, 40); // 開始錄影之後每一張都這樣
        assert!(load.busy(now));
    }

    #[test]
    fn a_frame_that_does_not_come_back_is_busy_right_away() {
        let mut load = Load::default();
        let now = draw(&mut load, Instant::now(), 60, 10);
        load.sent(now);
        load.sent(now + FRAME);
        assert_eq!(load.unfinished(), 2);
        assert!(!load.busy(now + Duration::from_millis(200)));
        assert!(load.busy(now + Duration::from_millis(300)));
        load.finished(now, now + Duration::from_millis(300));
        assert_eq!(load.unfinished(), 1);
    }

    #[test]
    fn slow_is_not_broken_but_never_finishing_or_failing_is() {
        let mut load = Load::default();
        let now = draw(&mut load, Instant::now(), 60, 1500);
        assert!(load.busy(now) && !load.broken(now));
        load.sent(now);
        assert!(!load.broken(now + Duration::from_millis(1900)));
        assert!(load.broken(now + Duration::from_millis(2100)));
        load.finished(now, now + Duration::from_millis(2200));
        assert!(!load.broken(now + Duration::from_millis(2200)));
        load.failed();
        assert!(load.broken(now));
    }

    #[test]
    fn a_single_slow_frame_does_not_restart_the_calm_but_several_do() {
        let mut load = Load::default();
        let start = Instant::now();
        assert_eq!(load.calm_for(start), Duration::ZERO); // 還沒量過
        let now = draw(&mut load, start, 300, 10);
        let now = draw(&mut load, now, 1, 60);
        let now = draw(&mut load, now, 1, 10);
        assert!(load.calm_for(now) > Duration::from_secs(9));
        load.sent(now);
        assert_eq!(load.calm_for(now + Duration::from_secs(5)), Duration::ZERO); // 有一張一直沒畫好
        load.finished(now, now);
        let now = draw(&mut load, now, 3, 60);
        let now = draw(&mut load, now, 30, 10);
        assert!(load.calm_for(now) < Duration::from_secs(1));
    }
}

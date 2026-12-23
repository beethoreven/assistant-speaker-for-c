//! 現在該做什麼表情：使用者在試的最優先，再來是說話時的標註，其次是 Claude 的工作狀態，最後是閒置多久。

use std::collections::HashSet;
use std::time::{Duration, Instant};

const DONE_FOR: Duration = Duration::from_secs(6);
const ASKING_FOR: Duration = Duration::from_secs(25);
/// 試做一種表情給使用者看多久。
const TRY_FOR: Duration = Duration::from_secs(4);
const SLEEPY_AFTER: Duration = Duration::from_secs(10 * 60);
/// 沒收到結束通知（例如程式被關掉）時，最多「思考」這麼久。
const THINKING_LIMIT: Duration = Duration::from_secs(15 * 60);

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Work {
    Thinking,
    Done,
    /// 出錯，或需要使用者處理。
    Asking,
}

#[derive(Debug)]
pub struct Mood {
    thinking: HashSet<String>,
    thinking_since: Instant,
    flash: Option<(&'static str, Instant)>,
    speaking: Option<String>,
    trying: Option<(String, Instant)>,
    /// 接上的對話裡有人正在忙；這是對方隨時回報的，不用猜多久算太久。
    busy: bool,
    last_activity: Instant,
}

impl Mood {
    pub fn new(now: Instant) -> Self {
        Self { thinking: HashSet::new(), thinking_since: now, flash: None, speaking: None, trying: None, busy: false, last_activity: now }
    }

    pub fn work(&mut self, session: &str, work: Work, now: Instant) {
        self.last_activity = now;
        match work {
            Work::Thinking => {
                self.thinking.insert(session.to_string());
                self.thinking_since = now;
            }
            Work::Done | Work::Asking => {
                self.thinking.remove(session);
                self.flash = Some(if work == Work::Done { ("微笑", now + DONE_FOR) } else { ("疑惑", now + ASKING_FOR) });
            }
        }
    }

    pub fn busy(&mut self, busy: bool, now: Instant) {
        if self.busy != busy {
            self.busy = busy;
            self.last_activity = now;
        }
    }

    pub fn try_on(&mut self, face: &str, now: Instant) {
        self.last_activity = now;
        self.trying = Some((face.to_string(), now + TRY_FOR));
    }

    /// 開始說話；沒有標註表情時用平常的樣子說。
    pub fn speak(&mut self, face: Option<&str>, now: Instant) {
        self.last_activity = now;
        self.speaking = Some(face.unwrap_or(super::face::NEUTRAL).to_string());
    }

    pub fn quiet(&mut self, now: Instant) {
        if self.speaking.take().is_some() {
            self.last_activity = now;
            self.flash = None; // 話說完就回到平常，不再補一次「完成」的表情
        }
    }

    /// 正在試做給使用者看的表情。
    pub fn trying(&self, now: Instant) -> bool {
        self.trying.as_ref().is_some_and(|(_, until)| now < *until)
    }

    pub fn face(&mut self, now: Instant) -> &str {
        if self.trying.as_ref().is_some_and(|(_, until)| now >= *until) {
            self.trying = None;
        }
        if let Some((face, _)) = &self.trying {
            return face;
        }
        if let Some(face) = &self.speaking {
            return face;
        }
        if let Some((face, until)) = self.flash {
            if now < until {
                return face;
            }
            self.flash = None;
        }
        if self.busy {
            return "思考";
        }
        if !self.thinking.is_empty() {
            if now.duration_since(self.thinking_since) < THINKING_LIMIT {
                return "思考";
            }
            self.thinking.clear();
        }
        if now.duration_since(self.last_activity) > SLEEPY_AFTER { "想睡" } else { super::face::NEUTRAL }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn secs(n: u64) -> Duration {
        Duration::from_secs(n)
    }

    #[test]
    fn follows_the_work_from_thinking_to_done_to_idle() {
        let t = Instant::now();
        let mut mood = Mood::new(t);
        assert_eq!(mood.face(t), "平常");
        mood.work("a", Work::Thinking, t);
        assert_eq!(mood.face(t + secs(60)), "思考");
        mood.work("a", Work::Done, t + secs(61));
        assert_eq!(mood.face(t + secs(62)), "微笑");
        assert_eq!(mood.face(t + secs(70)), "平常");
        assert_eq!(mood.face(t + secs(61 + 601)), "想睡");
    }

    #[test]
    fn keeps_thinking_while_another_session_still_works() {
        let t = Instant::now();
        let mut mood = Mood::new(t);
        mood.work("a", Work::Thinking, t);
        mood.work("b", Work::Thinking, t);
        mood.work("a", Work::Done, t + secs(5));
        assert_eq!(mood.face(t + secs(20)), "思考");
    }

    #[test]
    fn the_spoken_face_wins_and_then_returns_to_neutral() {
        let t = Instant::now();
        let mut mood = Mood::new(t);
        mood.work("a", Work::Done, t);
        mood.speak(Some("難過"), t);
        assert_eq!(mood.face(t + secs(1)), "難過");
        mood.try_on("驚訝", t + secs(1));
        assert!(mood.trying(t + secs(1)) && !mood.trying(t + secs(5)));
        assert_eq!(mood.face(t + secs(1)), "驚訝");
        assert_eq!(mood.face(t + secs(5)), "難過");
        mood.quiet(t + secs(6));
        assert_eq!(mood.face(t + secs(7)), "平常");
    }

    #[test]
    fn a_lost_ending_does_not_leave_it_thinking_forever() {
        let t = Instant::now();
        let mut mood = Mood::new(t);
        mood.work("a", Work::Thinking, t);
        assert_ne!(mood.face(t + secs(16 * 60)), "思考");
        // 但是真的還在忙的，忙再久都不會睡著
        mood.busy(true, t);
        assert_eq!(mood.face(t + secs(60 * 60)), "思考");
        mood.busy(false, t + secs(60 * 60));
        assert_eq!(mood.face(t + secs(60 * 60 + 5)), "平常");
    }
}

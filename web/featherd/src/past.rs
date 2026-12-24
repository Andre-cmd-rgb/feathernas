//! What the graphs show: the last 10 minutes, one point every 2 seconds, and the last 24 hours, one point a minute. It is
//! written down all the time, also while nobody looks, so a page that is opened has something to draw.
//!
//! The numbers live in memory only, in two rings that never grow (`SIZE`), and are gone after a restart. They come from
//! `/proc` and from files in `/run`. No disk is asked for anything.

use feather_common::json::Json;
use feather_common::obj;

/// Between two points, in milliseconds
pub const STEP: u64 = 2000;
const SHORT: usize = 300;
const DAY: usize = 1440;
/// Points of `short` in one of `day`
const PER_MINUTE: u64 = 60_000 / STEP;

const KINDS: usize = 7;
/// Speed to the PC and to the NAS in units of 4 KB/s, processor and memory in thousandths, temperature of the processor, of
/// disk 1 and of disk 2 in degrees. `NONE`: not known
pub type Point = [u16; KINDS];
pub const NONE: u16 = u16::MAX;
const UNIT: u64 = 4096;

/// What a point is made of. Processor: busy and all ticks since the start. Network: bytes sent and received
#[derive(Debug, Clone, Default)]
pub struct Raw {
    pub cpu: Option<(u64, u64)>,
    pub net: Option<(u64, u64)>,
    /// Used and all
    pub memory: Option<(u64, u64)>,
    pub chip: Option<u64>,
    pub disks: [Option<u64>; 2],
}

pub struct Past {
    short: Box<[Point]>,
    /// The mean and the highest value of a minute. Without the second one a short copy would not be seen
    day: Box<[[Point; 2]]>,
    /// Points since the first one. The place in a ring is this number modulo its length
    count: u64,
    /// The number of the 2 seconds that the first point belongs to
    first: u64,
    sum: [u32; KINDS],
    known: [u16; KINDS],
    high: Point,
    before: Option<(u64, Raw)>,
}

/// Memory of both rings in bytes
#[cfg(test)]
const SIZE: usize = SHORT * size_of::<Point>() + DAY * 2 * size_of::<Point>();

impl Default for Past {
    fn default() -> Past {
        Past {
            short: vec![[NONE; KINDS]; SHORT].into(),
            day: vec![[[NONE; KINDS]; 2]; DAY].into(),
            count: 0,
            first: 0,
            sum: [0; KINDS],
            known: [0; KINDS],
            high: [NONE; KINDS],
            before: None,
        }
    }
}

/// `a / b` in units of `1 / unit`
fn share(a: u64, b: u64, unit: u64) -> u16 {
    a.saturating_mul(unit).checked_div(b).map_or(NONE, |n| n.min(NONE as u64 - 1) as u16)
}

/// How fast a counter has grown, for one that may have begun again
fn speed(now: u64, before: u64, ms: u64) -> u16 {
    share(now.saturating_sub(before).saturating_mul(1000), ms * UNIT, 1)
}

impl Past {
    /// `ms`: since the start of this program. More than one call in the same 2 seconds counts once
    pub fn note(&mut self, ms: u64, raw: Raw) {
        let old = match &self.before {
            Some((at, _)) if ms / STEP <= at / STEP => return,
            Some((at, old)) => Some((ms - at, old)),
            None => None,
        };
        let mut p = [NONE; KINDS];
        if let Some((passed, old)) = old {
            if let (Some(a), Some(b)) = (raw.net, old.net) {
                (p[0], p[1]) = (speed(a.0, b.0, passed), speed(a.1, b.1, passed));
            }
            if let (Some(a), Some(b)) = (raw.cpu, old.cpu) {
                let all = a.1.saturating_sub(b.1);
                p[2] = share(a.0.saturating_sub(b.0).min(all), all, 1000);
            }
        }
        if let Some((used, all)) = raw.memory {
            p[3] = share(used, all, 1000);
        }
        for (to, t) in p[4..].iter_mut().zip([raw.chip, raw.disks[0], raw.disks[1]]) {
            *to = t.map_or(NONE, |t| t as u16);
        }
        // The first look only knows where the counters are
        if old.is_some() {
            self.add(ms / STEP, p);
        }
        self.before = Some((ms, raw));
    }

    /// The point of one step. If this program had to wait, the steps before it get the same: it is their mean
    pub fn add(&mut self, step: u64, p: Point) {
        // A day is all that is kept, however long it was away
        if self.count == 0 || step >= self.first + self.count + DAY as u64 * PER_MINUTE {
            (self.count, self.first) = (0, step);
            self.new_minute();
        }
        while self.first + self.count <= step {
            let at = self.first + self.count;
            self.short[(at % SHORT as u64) as usize] = p;
            self.minute(at / PER_MINUTE, p);
            if at % PER_MINUTE == PER_MINUTE - 1 {
                self.new_minute();
            }
            self.count += 1;
        }
    }

    fn new_minute(&mut self) {
        (self.sum, self.known, self.high) = ([0; KINDS], [0; KINDS], [NONE; KINDS]);
    }

    fn minute(&mut self, minute: u64, p: Point) {
        let out = &mut self.day[(minute % DAY as u64) as usize];
        for i in 0..KINDS {
            if p[i] != NONE {
                self.sum[i] += p[i] as u32;
                self.known[i] += 1;
                self.high[i] = if self.high[i] == NONE { p[i] } else { self.high[i].max(p[i]) };
            }
            out[0][i] = if self.known[i] == 0 { NONE } else { (self.sum[i] / self.known[i] as u32) as u16 };
        }
        out[1] = self.high;
    }

    /// For the page. `data`: the points as numbers of 16 bits, the lower byte first, the oldest first, in Base64. In a day,
    /// each point is followed by its highest values. `age`: how many milliseconds ago the last one was
    pub fn json(&self, ms: u64, day: bool) -> Json {
        let mut b: Vec<u8> = vec![];
        let mut put = |p: &Point| p.iter().for_each(|n| b.extend_from_slice(&n.to_le_bytes()));
        let next = self.first + self.count;
        let (step, last) = if self.count == 0 {
            (STEP, 0)
        } else if day {
            let (from, to) = (self.first / PER_MINUTE, (next - 1) / PER_MINUTE);
            for m in from.max((to + 1).saturating_sub(DAY as u64))..=to {
                self.day[(m % DAY as u64) as usize].iter().for_each(&mut put);
            }
            (STEP * PER_MINUTE, to * STEP * PER_MINUTE)
        } else {
            for n in self.first.max(next.saturating_sub(SHORT as u64))..next {
                put(&self.short[(n % SHORT as u64) as usize]);
            }
            (STEP, (next - 1) * STEP)
        };
        obj! {
            "ms": Json::num(ms),
            "step": Json::num(step),
            "age": Json::num(ms.saturating_sub(last)),
            "data": Json::Str(base64(&b)),
        }
    }
}

fn base64(b: &[u8]) -> String {
    const A: &[u8; 64] = b"ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/";
    let mut o = String::with_capacity(b.len().div_ceil(3) * 4);
    for c in b.chunks(3) {
        let n = (c[0] as u32) << 16 | (*c.get(1).unwrap_or(&0) as u32) << 8 | *c.get(2).unwrap_or(&0) as u32;
        for i in 0..4 {
            o.push(if i <= c.len() { A[(n >> (18 - 6 * i)) as usize & 63] as char } else { '=' });
        }
    }
    o
}

#[cfg(test)]
mod tests {
    use super::*;

    fn points(j: &Json) -> Vec<Point> {
        let t = j.get("data").as_str().unwrap();
        let six = |c: u8| match c {
            b'A'..=b'Z' => c - b'A',
            b'a'..=b'z' => c - b'a' + 26,
            b'0'..=b'9' => c - b'0' + 52,
            b'+' => 62,
            b'/' => 63,
            _ => 0,
        } as u32;
        let mut b: Vec<u8> = vec![];
        for c in t.as_bytes().chunks(4) {
            let n = c.iter().fold(0, |n, c| n << 6 | six(*c));
            b.extend([(n >> 16) as u8, (n >> 8) as u8, n as u8]);
        }
        b.truncate(t.trim_end_matches('=').len() * 3 / 4);
        assert_eq!(b.len() % (2 * KINDS), 0);
        let n: Vec<u16> = b.chunks(2).map(|c| u16::from_le_bytes([c[0], c[1]])).collect();
        n.chunks(KINDS).map(|c| c.try_into().unwrap()).collect()
    }

    fn raw(tx: u64, busy: u64, all: u64) -> Raw {
        Raw { cpu: Some((busy, all)), net: Some((tx, tx / 2)), memory: Some((250, 1000)), chip: Some(55), disks: [None, Some(31)] }
    }

    #[test]
    fn from_counters() {
        let mut p = Past::default();
        assert!(points(&p.json(5, false)).is_empty() && points(&p.json(5, true)).is_empty());
        p.note(2010, raw(1000, 50, 1000));
        assert!(points(&p.json(2020, false)).is_empty(), "one look says nothing about a speed");
        p.note(2900, raw(9000, 60, 1010));
        p.note(4010, raw(1000 + 100 * UNIT, 100, 1200));
        let j = p.json(5000, false);
        assert_eq!(points(&j), [[50, 25, 250, 250, 55, NONE, 31]]);
        assert_eq!((j.get("age").as_u64(), j.get("step").as_u64()), (Some(1000), Some(2000)));
        // It had to wait for three steps: nothing is lost, and there is no hole
        p.note(10_010, raw(1000 + 700 * UNIT, 100, 1800));
        assert_eq!(points(&p.json(10_020, false))[1..], [[100, 50, 0, 250, 55, NONE, 31]; 3]);
        // The counters began again, and something is not there
        p.note(12_010, raw(5, 1, 2));
        p.note(14_010, Raw::default());
        assert_eq!(points(&p.json(14_020, false))[4..], [[0, 0, NONE, 250, 55, NONE, 31], [NONE; KINDS]]);
        // More than 268 MB/s does not fit
        assert_eq!(speed(u64::MAX, 0, 2000), NONE - 1);
    }

    #[test]
    fn a_day_and_more() {
        let mut p = Past::default();
        // It begins in the middle of a minute. One point in the 10th minute is a short copy
        for step in 5..3 * 30 * 1440 {
            p.add(step, [if step == 305 { 3000 } else { 0 }, 7, 100, NONE, (step / 30 % 100) as u16, NONE, 20]);
            if step == 600 {
                let day = points(&p.json(600 * STEP + 5, true));
                assert_eq!(day.len(), 21 * 2);
                assert_eq!(day[20], [100, 7, 100, NONE, 10, NONE, 20], "the mean of a minute");
                assert_eq!(day[21], [3000, 7, 100, NONE, 10, NONE, 20], "and the highest value");
                assert_eq!(p.json(600 * STEP + 5, true).get("age").as_u64(), Some(5));
            }
        }
        let (short, day) = (points(&p.json(0, false)), points(&p.json(0, true)));
        assert_eq!((short.len(), day.len()), (SHORT, DAY * 2));
        assert_eq!((day[0][4], day[2 * DAY - 1][4]), ((2 * 1440 % 100) as u16, ((3 * 1440 - 1) % 100) as u16));
        // Away for longer than a day: begins again, without going through each step
        p.add(1 << 40, [1; KINDS]);
        assert_eq!(points(&p.json(0, false)), [[1; KINDS]]);
        assert_eq!(SIZE, 44_520);
    }
}

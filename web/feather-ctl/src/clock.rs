//! Can the clock be trusted for deleting old files? It comes from the network and from a chip with a battery, and both may be wrong.
//!
//! A file leaves the recycle bin 30 days after it was put there, and only its date tells when that was. So the clock has to have run
//! evenly for 30 days that have really passed: then everything with a date before that is really older, whatever the clock said
//! at the beginning. After a jump the 30 days begin again.
//!
//! What has really passed: while the NAS runs, the seconds since its start, which nothing can set. While it was off, what the chip
//! says at the next start, before the network has said anything. If the chip says something impossible, that time is unknown and does not
//! count.
//!
//! Files that were deleted while the clock was behind look older than they are. So if it was set back, or was behind and is now set
//! forward, only 30 even days help, and no update. If in doubt a file stays longer.
//!
//! A jump is only seen at the next look, up to half a minute later. If the power goes in between, and the chip has the wrong time
//! already, the jump counts as time that has passed. That needs a wrong time from the network and a power cut within this half minute.
//! The same is true if the chip itself jumps ahead while the NAS is off, by less than ten years, and no network corrects it within the
//! first hour.

use crate::env::{failed, Env};
use crate::ops;
use feather_common::Res;

/// Kept over restarts, with the other settings
const KEPT: &str = "/etc/feather/clock-steady";
/// The same, as it is now
const LIVE: &str = "/run/feather/clock-steady";
/// Written by `/etc/init.d/start` before the network is there: the time, and the seconds since the start
const AT_START: &str = "/run/feather/clock-at-start";
/// An empty battery makes the chip begin in the past. A time before this one says nothing, and files from then get a new date
/// before they are looked at
const FIRST: u64 = ops::CLOCK_IS_RIGHT;
const DAY: u64 = 86400;
pub const IN_BIN: u64 = 30 * DAY;
/// So long after the build of this system, the chip says something impossible: ten years
const TOO_LATE: u64 = 3650 * DAY;
/// Corrections up to this are no jump. In all, not each: many small ones count together
const TOLERANCE: u64 = DAY;
/// So long after a jump the clock counts as moving. If the NAS goes off in this time, it begins anew
const MOVING: u64 = 600;

#[derive(Clone, Debug, PartialEq, Eq)]
struct Steady {
    /// What the clock said when it began to run evenly
    since: u64,
    /// Seconds that have really passed since then
    real: u64,
    /// The last look: clock, seconds since the start, and which start
    wall: u64,
    up: u64,
    boot: String,
    moving: bool,
    /// The clock was set back, or it was behind. Then files may look older than they are
    back: bool,
    /// The last look has found an empty battery: nobody has set the clock yet
    unset: bool,
    /// When the system was built that ran at the very first look
    built: u64,
}

impl Steady {
    fn parse(text: &str) -> Option<Steady> {
        let w: Vec<&str> = text.split_whitespace().collect();
        let n = |i: usize| w.get(i)?.parse::<u64>().ok();
        Some(Steady { since: n(0)?, real: n(1)?, wall: n(2)?, up: n(3)?, moving: n(4)? != 0, back: n(5)? != 0, built: n(6)?, boot: (*w.get(7)?).to_string(), unset: n(8) == Some(1) })
    }

    fn text(&self) -> String {
        let (moving, back, unset) = (u8::from(self.moving), u8::from(self.back), u8::from(self.unset));
        format!("{} {} {} {} {moving} {back} {} {} {unset}\n", self.since, self.real, self.wall, self.up, self.built, self.boot)
    }

    /// One look later. `at_start`: time and seconds since the start, before the network was there
    /// `first`: an earlier time than this cannot be right, and one long after it neither
    fn next(&self, boot: &str, up: u64, wall: u64, at_start: Option<(u64, u64)>, first: u64) -> Steady {
        let same = self.boot == boot;
        let passed = if same {
            up.saturating_sub(self.up)
        } else {
            at_start.filter(|(clock, _)| (first..first.saturating_add(TOO_LATE)).contains(clock)).map_or(0, |(clock, then)| clock.saturating_add(up.saturating_sub(then)).saturating_sub(self.wall)).max(up)
        };
        let real = self.real.saturating_add(passed);
        if wall < FIRST {
            // Nobody has set the clock yet. That is no step back: wait until there is a time that can be true
            let anew = self.moving && !same;
            return Steady { since: if anew { 0 } else { self.since }, real, up, boot: boot.into(), moving: self.moving && same, unset: true, ..self.clone() };
        }
        // What the clock said before this look: something that may stand on a file? That only matters if it was wrong. A restart soon
        // after the clock was set finds the chip already right
        let set_before = if same { !self.unset } else { at_start.is_none_or(|(clock, _)| clock >= FIRST) };
        let even = wall.abs_diff(self.since.saturating_add(real)) <= TOLERANCE;
        let mut s = Steady { real, wall, up, boot: boot.into(), unset: false, ..self.clone() };
        if !even || (self.moving && !same) {
            s = Steady { since: wall, real: 0, moving: true, back: self.back || (!even && set_before) || wall.saturating_add(TOLERANCE) < self.wall, ..s };
        }
        s.moving &= s.real < MOVING;
        s.back = (s.back && s.real < IN_BIN) || wall < first;
        s
    }
}

fn built(env: &Env) -> u64 {
    let release = env.read("/etc/feather-release").unwrap_or_default();
    release.lines().find_map(|l| l.strip_prefix("BUILT=")?.trim_matches('"').parse().ok()).unwrap_or(0)
}

/// `None`: no look yet, and nobody has set the clock
fn look(env: &Env, wall: u64) -> Option<Steady> {
    let (boot, up, built) = (env.boot(), env.uptime(), built(env));
    // The time of a build may be that of its day, in any part of the world
    let first = built.saturating_sub(2 * DAY).max(FIRST);
    let at_start = env.read(AT_START).and_then(|t| {
        let mut w = t.split_whitespace().map(str::parse::<u64>);
        Some((w.next()?.ok()?, w.next()?.ok()?))
    });
    let Some(old) = read(env, LIVE).or_else(|| read(env, KEPT)) else {
        // The network may have corrected the chip already
        let was_behind = at_start.is_some_and(|(clock, then)| clock >= FIRST && clock.saturating_add(up.saturating_sub(then)).saturating_add(TOLERANCE) < wall);
        return (wall >= FIRST).then_some(Steady { since: wall, real: 0, wall, up, boot, moving: false, back: wall < first || was_behind, unset: false, built });
    };
    Some(old.next(&boot, up, wall, at_start, first))
}

fn read(env: &Env, file: &str) -> Option<Steady> {
    env.read(file).and_then(|t| Steady::parse(&t))
}

/// At the start, before the settings are stored: the first look ever goes along with that.
pub fn begin(env: &Env, wall: u64) -> Res<()> {
    match look(env, wall) {
        Some(s) if read(env, KEPT).is_none() => env.write(KEPT, &s.text(), 0o600, None),
        _ => Ok(()),
    }
}

/// Often, so that a jump is noticed before the chip has the wrong time and the NAS starts with it.
///
/// What was kept once stays true as long as the clock runs evenly: at the next start the chip says how much time has passed
/// since then. So only a jump is worth a write of its own, and that the clock has come to rest after it.
pub fn tick(env: &Env, wall: u64) {
    let Some(s) = look(env, wall) else { return };
    let kept = read(env, KEPT);
    let r = env.write(LIVE, &s.text(), 0o600, None).and_then(|()| match kept {
        // Not yet kept, for example without disks: it goes along with the next store
        None => env.write(KEPT, &s.text(), 0o600, None),
        // Already kept as moving: the next start begins anew in any case
        Some(k) if (k.since == s.since || k.moving) && k.moving == s.moving && (k.back || !s.back) => Ok(()),
        Some(_) => {
            env.write(KEPT, &s.text(), 0o600, None)?;
            if ops::keep(env) { Ok(()) } else { Err(failed(KEPT, &std::io::Error::other("not stored"))) }
        }
    });
    if let Err(e) = r {
        feather_common::log!("feather-ctl: clock: {e}");
    }
}

/// Files that were put into a bin before this time may go. `None`: nothing may.
pub fn limit(env: &Env, wall: u64) -> Option<u64> {
    tick(env, wall);
    let s = look(env, wall)?;
    if s.real >= IN_BIN {
        return wall.checked_sub(IN_BIN);
    }
    // With an empty battery the clock jumps at each start, and the 30 days are never over. But it has certainly been as late as the
    // day on which this system was built, so every update moves the bins on
    let built = built(env);
    (built > s.built && !s.back).then(|| built.saturating_sub(IN_BIN))
}

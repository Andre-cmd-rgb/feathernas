//! Made-up data for `--demo` and for tests. Everything is invented and lives in memory. The rules for
//! names, folders and access are the real ones. Not part of the program for the NAS.

use crate::demo_files::{DemoFiles, STICK};
use crate::past::{Past, STEP};
use feather_common::cmd::{secret_lines, Cmd, Mode, Tailscale, Vpn};
use feather_common::conf::Conf;
use feather_common::json::Json;
use feather_common::settings::{self, Net};
use feather_common::shares::{self, Level, DATA};
use feather_common::util::{self, files, hex, random};
use feather_common::{names, obj, password, Res};
use std::sync::{Arc, Mutex, MutexGuard};
use std::time::{Duration, Instant};

pub const NAME: &str = "robin";
pub const PASSWORD: &str = "feather-demo";
const CODE: &str = "abcdefghjkmnpqrs";
const TB: u64 = 1_000_204_886_016;
/// The demo presses the button by itself this long after the page began to wait
const PRESS_AFTER: Duration = Duration::from_secs(12);

struct Work {
    name: &'static str,
    text: &'static str,
    start: Instant,
    takes: Duration,
    percent: bool,
    said: String,
    result: Json,
    after: fn(&mut Inner),
    done: bool,
}

struct Inner {
    trouble: bool,
    /// Freshly installed: goes back to QNAP's system if nobody presses the button
    first: bool,
    /// Its settings cannot be read, its files are still on the disks
    lost: bool,
    /// The second disk stopped working, and the mirror goes on without it
    failed: bool,
    /// The same disk was taken back and gets everything it has missed
    healing: Option<Instant>,
    /// The disks refuse to be written, so the NAS only reads. It has no internet either
    readonly: bool,
    notes: Vec<String>,
    conf: Conf,
    users: Vec<String>,
    login: Option<String>,
    ready: bool,
    host: String,
    look: String,
    usb: String,
    /// One is plugged in
    stick: bool,
    signing: String,
    net: Net,
    /// `mirror`, `stripe`, `separate`, `single`, or empty before the setup
    mode: &'static str,
    plan: Option<(String, Mode)>,
    work: Option<Work>,
    bins: Vec<String>,
    update: bool,
    checking: Option<Instant>,
    /// The first copy of a new mirror: since when, and how far it was then in tenths of a percent
    copying: Option<(Instant, u64)>,
    waiting: Option<Instant>,
    /// First look at the disks during the setup. The second disk of the demo starts slowly
    looked: Option<Instant>,
    pressed: bool,
    rev: u64,
    vpn: DemoVpn,
    tail: DemoTail,
}

/// Seconds, and what Tailscale says in them. The last one stays. With a `+` there is a link to sign in as well
type Steps = &'static [(u64, &'static str)];

/// Tailscale: what happens since when. Somebody signs in by themselves after a moment
#[derive(Default)]
struct DemoTail {
    runs: Option<(Instant, Steps)>,
    /// The NAS has an identity from before: the next time nobody has to sign in
    known: bool,
    /// How long its key is good, in days
    days: u64,
    /// This page has come through it
    far: bool,
}

const TAIL_FIRST: Steps = &[(5, "loading"), (2, "starting"), (15, "login+"), (5, "approval"), (0, "connected")];
const TAIL_LINK: Steps = &[(1, "login"), (15, "login+"), (5, "approval"), (0, "connected")];
const TAIL_AGAIN: Steps = &[(2, "starting"), (0, "connected")];
const TAIL_RENEW: Steps = &[(1, "connected"), (15, "connected+"), (0, "connected")];
const TAIL_LATE: Steps = &[(1, "expired"), (15, "expired+"), (0, "connected")];

impl DemoTail {
    fn new(kind: &str) -> DemoTail {
        let stays: Steps = match kind {
            "loading" => &[(0, "loading")],
            "waiting" => &[(0, "waiting")],
            "starting" => &[(0, "starting")],
            "login" => &[(0, "login+")],
            "approval" => &[(0, "approval")],
            "connected" | "soon" | "far" => &[(0, "connected")],
            "expired" => &[(0, "expired")],
            "failed" => &[(0, "failed")],
            _ => return DemoTail { days: 180, ..Default::default() },
        };
        DemoTail { runs: Some((Instant::now(), stays)), known: true, days: if kind == "soon" { 5 } else { 180 }, far: kind == "far" }
    }

    /// And whether it has come there by itself, and stays
    fn state(&self) -> Option<(&'static str, bool)> {
        let (since, steps) = self.runs?;
        let (mut at, last) = (since.elapsed().as_secs(), steps.len() - 1);
        for (takes, state) in &steps[..last] {
            if at < *takes {
                return Some((state, false));
            }
            at -= takes;
        }
        Some((steps[last].1, last > 0))
    }

    /// As `feather-ctl tailscale run` writes it
    fn json(&self) -> Json {
        let Some((state, done)) = self.state() else { return obj! { "on": Json::Bool(false) } };
        let (state, link) = state.strip_suffix('+').map_or((state, false), |s| (s, true));
        let text = match state {
            "waiting" => "Tailscale waits for the disks.",
            "failed" => "The NAS could not load its program from the internet. It tries again in 10 minutes.",
            _ => "",
        };
        // Whoever has signed in just now has a new key
        let days = if done { 180 } else { self.days };
        let there = ["connected", "expired"].contains(&state);
        let expires = if state == "expired" { util::now() - 86400 } else { util::now() + days * 86400 + 3600 };
        obj! {
            "on": Json::Bool(true),
            "state": Json::str(state),
            "text": Json::str(text),
            "url": Json::str(if link { "https://login.tailscale.com/a/1de0de0de0de0" } else { "" }),
            "address": Json::str(if there { "100.100.1.2" } else { "" }),
            "name": Json::str(if there { "nas.tail1234.ts.net" } else { "" }),
            "account": Json::str(if there { "you@example.com" } else { "" }),
            "expires": Json::num(if there { expires } else { 0 }),
            "online": Json::Bool(there),
            "server": Json::str(""),
        }
    }

    fn run(&mut self, t: &Tailscale) -> Res<String> {
        let now = Instant::now();
        match t {
            Tailscale::On if self.runs.is_none() => self.runs = Some((now, if self.known { TAIL_AGAIN } else { TAIL_FIRST })),
            Tailscale::On => {}
            Tailscale::Off => (self.known, self.runs, self.far) = (self.known || self.state().is_some_and(|s| s.0.starts_with("connected")), None, false),
            Tailscale::Login => match self.state() {
                None => return Err("Tailscale is off. Switch it on first.".into()),
                Some((s, _)) => self.runs = Some((now, if s.starts_with("expired") { TAIL_LATE } else if s.starts_with("connected") { TAIL_RENEW } else { TAIL_LINK })),
            },
            Tailscale::Out => *self = DemoTail::new(""),
            Tailscale::Server { .. } => return Err("The demo has no other server.".into()),
        }
        Ok(String::new())
    }
}

/// The VPN of the torrents: which way, and since when there is a file. Its content does not matter here
#[derive(Default)]
struct DemoVpn {
    way: Option<&'static str>,
    since: Option<u64>,
    server: u64,
}

impl DemoVpn {
    fn json(&self) -> Option<(&'static str, Json)> {
        let now = feather_common::util::now();
        let vpn = self.since.map_or(obj! { "state": Json::str("off"), "text": Json::str("") }, |since| {
            obj! {
                "state": Json::str("up"),
                "text": Json::str(""),
                "provider": Json::str("mullvad"),
                "country": Json::str("Switzerland"),
                "city": Json::str("Zurich"),
                "address": Json::str(format!("198.51.100.{}", 70 + self.server)),
                "checked": Json::num(since),
                "since": Json::num(since),
                "server": Json::str(format!("ch-zrh-wg-{:03}", 1 + self.server)),
                "servers": Json::num(14),
                "handshake": Json::num(now - now % 120),
                "device": Json::str("Happy Seal"),
                "made": Json::num(since),
            }
        });
        Some((self.way?, vpn))
    }

    fn run(&mut self, v: &Vpn) -> Res<String> {
        match v {
            // RFC 7748, section 6.1. The private half is there as well, so everybody could open the seal
            Vpn::Key => return Ok("8520f0098930a754748b7ddcb43ef75a0dbf3a0d26381af4eba4a98eaa9b4e6a".into()),
            Vpn::File => {
                self.since = Some(feather_common::util::now());
                self.way.get_or_insert("vpn");
            }
            Vpn::Next => self.server = (self.server + 1) % 14,
            Vpn::Check => {}
            Vpn::Forget => self.since = None,
            Vpn::Way { open } => self.way = Some(if *open { "open" } else { "vpn" }),
        }
        Ok(String::new())
    }
}

pub struct Demo {
    start: Instant,
    inner: Arc<Mutex<Inner>>,
    pub files: DemoFiles,
    pub loads: crate::demo_downloads::DemoLoads,
}

fn sine(ms: u128, period: u64) -> u64 {
    // 0 to 1000, from a small table: enough to look alive
    const S: [u64; 13] = [500, 750, 933, 1000, 933, 750, 500, 250, 67, 0, 67, 250, 500];
    let p = (ms as u64 % period) * 12_000 / period;
    let (i, f) = ((p / 1000) as usize, p % 1000);
    (S[i] * (1000 - f) + S[i + 1] * f) / 1000
}

// Bytes per second and processor in per cent at a moment, in milliseconds since the start of the demo
fn to_pc(t: u128) -> u64 {
    // A film, and later many small files
    let film = copies(t + 130_000, 450, 0, 210) * (58_000 + 5 * sine(t, 9_000) + 3 * sine(t, 2_600));
    film + copies(t + 130_000, 450, 285, 340) * (15_000 + 14 * sine(t, 11_000) + 4 * sine(t, 2_600)) + 150_000 + 250 * sine(t, 7_000)
}
fn to_nas(t: u128) -> u64 {
    copies(t + 60_000, 390, 120, 262) * (31_000 + 4 * sine(t, 5_000) + 3 * sine(t, 13_000)) + 100_000 + 200 * sine(t, 11_000)
}
/// Something is copied from second `a` to `b` of every `round` seconds: 0 to 1000, with 4 seconds to get going and to end
fn copies(t: u128, round: u64, a: u64, b: u64) -> u64 {
    let p = t as u64 % (round * 1000);
    p.saturating_sub(a * 1000).min((b * 1000).saturating_sub(p)).min(4000) / 4
}
fn busy(t: u128) -> u64 {
    24 + sine(t, 13_000) / 40
}
fn programs(t: u128) -> u64 {
    96_000 + sine(t, 40_000) * 6
}
/// The waves above are the same again after this time, so the past of the demo can be before its start
const AGAIN: u64 = 1_801_800_000;
/// How much there was to do 0, 1, 2 ... hours ago, in per cent
const HOURS: [u64; 24] = [100, 70, 5, 60, 90, 30, 0, 0, 0, 0, 0, 0, 0, 0, 4, 40, 80, 100, 65, 10, 45, 5, 0, 55];

impl Demo {
    pub fn new(kind: &str) -> Demo {
        let fresh = matches!(kind, "setup" | "first" | "lost");
        let mut conf = Conf::parse("[global]\n\tforce user = feather-files\n");
        let user = |n: &str, l| (n.to_string(), l);
        if !fresh {
            let all = [user(NAME, Level::Write), user("dad", Level::Read), user("sam", Level::Write)];
            let _ = shares::add(&mut conf, "Photos", "/srv/data/Photos", &all);
            let _ = shares::add(&mut conf, "Documents", "/srv/data/Documents", &[user(NAME, Level::Write)]);
            let _ = shares::add(&mut conf, "Films", "/srv/data/Films", &[user(NAME, Level::Write), user("sam", Level::Read)]);
        }
        let inner = Arc::new(Mutex::new(Inner {
                trouble: kind == "trouble",
                first: kind == "first",
                lost: kind == "lost",
                failed: kind == "failed",
                healing: None,
                readonly: kind == "readonly",
                notes: match kind {
                    "trouble" => vec!["The NAS restarted by itself on 24 December at 11:23, because the system had crashed.".into()],
                    "failed" => vec![
                        "The data area had a fault and was repaired on 24 December at 09:12. Files that were saved shortly before may be missing.".into(),
                        "File sharing had stopped answering on 24 December at 09:40. It was started again.".into(),
                    ],
                    _ => vec![],
                },
                conf,
                users: if fresh { vec![] } else { vec!["dad".into(), NAME.into(), "sam".into()] },
                login: (!fresh).then(|| format!("{NAME}:{}", password::hash_with(PASSWORD, 10).unwrap_or_default())),
                ready: !fresh,
                host: if fresh { "feathernas" } else { "nas" }.into(),
                look: settings::LOOK.into(),
                usb: settings::USB[0].into(),
                stick: kind.is_empty(),
                signing: settings::SIGNING[0].into(),
                net: Net::Auto,
                mode: if fresh { "" } else { "mirror" },
                plan: None,
                work: None,
                bins: vec!["Photos".into(), "Films".into()],
                update: kind == "trouble",
                checking: None,
                copying: (kind == "copy").then(|| (Instant::now(), 310)),
                waiting: None,
                looked: None,
                pressed: false,
                vpn: Default::default(),
                tail: DemoTail::new(kind.strip_prefix("tailscale-").unwrap_or("")),
                rev: 1,
        }));
        let see = inner.clone();
        let mut files = DemoFiles::new(move || {
            let i = see.lock().unwrap();
            let all = shares::list(&i.conf, &i.users).into_iter();
            // Only the owner sees what is on a stick
            let owner = i.login.as_ref().and_then(|l| Some((l.split_once(':')?.0.to_string(), Level::Read)));
            let stick = i.stick.then(|| (STICK.2.to_string(), STICK.2.to_string(), owner.into_iter().collect(), false));
            all.map(|s| (i.bins.contains(&s.name), s)).map(|(bin, s)| (s.name, s.path, s.access, bin)).chain(stick).collect()
        });
        let begin = inner.clone();
        files.job = Box::new(move |said| {
            let mut i = begin.lock().unwrap();
            if let Some(w) = i.work.as_ref().filter(|w| !w.done && w.start.elapsed() < w.takes) {
                return Err(format!("The NAS is still busy: {}. Try again when it is done.", w.text).into());
            }
            if let Some(said) = said {
                let takes = Duration::from_secs(8);
                i.work = Some(Work { name: "pick", text: "Copying from HOLIDAYS", start: Instant::now(), takes, percent: true, said, result: Json::Null, after: |_| (), done: false });
            }
            Ok(())
        });
        Demo { start: Instant::now(), inner, files, loads: crate::demo_downloads::DemoLoads::new(kind) }
    }

    /// Also finishes work whose time is over.
    fn lock(&self) -> MutexGuard<'_, Inner> {
        let mut i = self.inner.lock().unwrap();
        let over = i.work.as_ref().is_some_and(|w| !w.done && w.start.elapsed() >= w.takes);
        if over {
            let after = i.work.as_ref().map(|w| w.after);
            if let Some(w) = &mut i.work {
                w.done = true;
            }
            if let Some(f) = after {
                f(&mut i);
            }
            i.rev += 1;
        }
        i
    }

    pub fn first_start(&self) -> bool {
        let i = self.lock();
        i.first && i.login.is_none()
    }

    pub fn lost(&self) -> bool {
        self.lock().lost
    }

    pub fn stored_login(&self) -> Option<String> {
        self.lock().login.clone()
    }

    #[cfg(test)]
    pub fn press(&self) {
        self.lock().pressed = true;
    }

    pub fn pressed(&self) -> Option<u64> {
        let mut i = self.lock();
        let since = *i.waiting.get_or_insert_with(Instant::now);
        (i.pressed || since.elapsed() > PRESS_AFTER).then_some(1)
    }

    pub fn live(&self, _: u128) -> Json {
        let ms = self.start.elapsed().as_millis();
        let i = self.lock();
        let s = ms / 1000;
        // Sent and received bytes are sums, so add up what the waves below would have moved
        let sum = |f: fn(u128) -> u64| (0..s).map(|t| f(t * 1000)).sum::<u64>() + f(ms) * (ms % 1000) as u64 / 1000;
        let busy: u64 = (0..=s).map(|t| busy(t * 1000)).sum();
        let volume = |used: u64, total: u64| Json::Arr(vec![Json::num(used), Json::num(total)]);
        let volumes = match (i.mode, i.ready) {
            ("", _) => vec![],
            ("stripe", _) => vec![volume(39_000_000, 1_940_000_000_000)],
            ("separate", _) => vec![volume(39_000_000, 970_000_000_000), volume(39_000_000, 970_000_000_000)],
            (_, false) => vec![volume(39_000_000, 970_000_000_000)],
            _ if i.trouble => vec![volume(921_000_000_000, 970_000_000_000)],
            _ => vec![volume(242_600_000_000, 970_000_000_000)],
        };
        let work = |kind: &str, done: u64, minutes: u64| {
            obj! { "kind": Json::str(kind), "done": Json::num(done), "minutes": Json::num(minutes) }
        };
        let array = |level: &str, places: u32, working: u32, disks: &[&str], work: Json| {
            Json::Arr(vec![obj! {
                "name": Json::str("md1"), "level": Json::str(level), "places": Json::num(places), "working": Json::num(working),
                "failed": Json::Arr(vec![]), "disks": Json::Arr(disks.iter().map(|d| Json::str(*d)).collect()), "work": work,
            }])
        };
        let arrays = match i.mode {
            "mirror" if i.trouble || i.failed => array("raid1", 2, 1, &["sda"], Json::Null),
            "mirror" if i.healing.is_some_and(|t| t.elapsed().as_secs() < 100) => {
                let done = i.healing.map_or(0, |t| t.elapsed().as_secs() * 10);
                array("raid1", 2, 1, &["sda", "sdb"], work("recovery", done, (1000 - done) * 12 / 100 + 1))
            }
            "mirror" => {
                let copied = i.copying.map(|(t, from)| from + t.elapsed().as_secs() / 4).filter(|d| *d < 1000);
                let w = match (i.checking, copied) {
                    (Some(t), _) => work("check", t.elapsed().as_secs().min(990), 141),
                    (None, Some(d)) => work("resync", d, (1000 - d) * 18 / 100),
                    _ => Json::Null,
                };
                array("raid1", 2, 2, &["sda", "sdb"], w)
            }
            "stripe" => array("raid0", 0, 0, &["sda", "sdb"], Json::Null),
            // As the image builds it: a mirror with one place
            "single" | "separate" => array("raid1", 1, 1, &["sda"], Json::Null),
            _ => Json::Arr(vec![]),
        };
        let notes: Vec<Json> = i.notes.iter().map(Json::str).collect();
        let alerts = [
            (i.trouble, "The fan is slower than it should be. Clean it."),
            (i.failed, "Disk 2 (serial number ending in 0002) stopped working on 24 December. Replace it, or try it again."),
            (i.readonly, "The disks do not accept anything new. Files that were saved in the last minutes may be missing. Copy what is important to another computer, then restart the NAS."),
        ];
        let alerts = alerts.iter().filter(|a| a.0).map(|a| Json::str(a.1));
        let job = i.work.as_ref().map_or(Json::Null, |w| {
            let p = (w.start.elapsed().as_millis() * 100 / w.takes.as_millis().max(1)).min(99);
            obj! {
                "name": Json::str(w.name),
                "state": Json::str(if w.done { "done" } else { "run" }),
                "text": Json::str(if w.done { w.said.as_str() } else { w.text }),
                "percent": if w.percent && !w.done { Json::num(p) } else { Json::Null },
                "result": if w.done { w.result.clone() } else { Json::Null },
                "at": Json::num(w.start.duration_since(self.start).as_millis()),
            }
        });
        obj! {
            "ms": Json::num(ms),
            "up": Json::num(1_153_260 + s),
            "cpu": Json::Arr(vec![Json::num(busy), Json::num((s + 1) * 100)]),
            "memory": Json::Arr([programs(ms), 515_000, 371_000 + sine(ms, 90_000) * 30].map(Json::num).into()),
            "net": obj! { "rx": Json::num(sum(to_nas)), "tx": Json::num(sum(to_pc)), "link": Json::num(1), "speed": Json::num(1000) },
            "volumes": Json::Arr(volumes),
            "arrays": arrays,
            "chip": Json::num(54),

            "fan": Json::Bool(true),
            "sleep": obj! { "sda": Json::str("awake"), "sdb": Json::str("awake") },
            "alerts": Json::Arr(alerts.chain(notes.iter().cloned()).collect()),
            "notes": Json::Arr(notes),
            "job": job,
            "rev": Json::Str(i.rev.to_string()),
        }
    }

    /// The last minutes are those of the waves in `live`. What was before gets the shape of a day
    pub fn past(&self, day: bool) -> Json {
        let ms = self.start.elapsed().as_millis() as u64;
        let (now, mut past) = (ms + AGAIN, Past::default());
        for step in now / STEP - if day { 24 * 1800 } else { 300 }..=now / STEP {
            let (t, ago) = ((step * STEP) as u128, now - step * STEP);
            let (hour, on) = ((ago / 3_600_000 % 24) as usize, ago % 3_600_000 / 1000);
            let much = if ago < 12 * 60_000 { 100 } else { (HOURS[hour] * (3600 - on) + HOURS[(hour + 1) % 24] * on) / 3600 };
            // Every now and then a short copy, also in the night
            let copy = if much < 10 && step % 700 < 9 { 88_000_000 } else { 0 };
            let part = |n: u64| (n * much / 100 + copy) / 4096;
            past.add(step, [
                part(to_pc(t)) as u16,
                part(to_nas(t)) as u16 / if copy > 0 { 30 } else { 1 },
                (20 + busy(t) * 10 * much / 100 + copy / 200_000).min(1000) as u16,
                (programs(t) * 1000 / 515_000) as u16,
                (48 + much * 6 / 100) as u16,
                (20 + much * 3 / 100) as u16,
                (19 + much * 3 / 100) as u16,
            ]);
        }
        let Json::Obj(mut o) = past.json(now, day) else { return Json::Null };
        o[0].1 = Json::num(ms);
        Json::Obj(o)
    }

    fn scan(i: &Inner) -> Json {
        let state = |bay: u64| match i.mode {
            "" if i.lost => ("feather", "0123abcd:4567cdef:89ab0123:cdef4567"),
            "" => ("foreign", if bay == 1 { "QNAP system" } else { "ntfs" }),
            "single" if bay == 2 => ("blank", ""),
            _ if i.trouble && bay == 2 => ("blank", ""),
            _ => ("member", ""),
        };
        let disk = |bay: u64| {
            let s = state(bay);
            obj! {
                "dev": Json::str(if bay == 1 { "sda" } else { "sdb" }), "seq": Json::num(bay), "bytes": Json::num(TB),
                "model": Json::str("ST1000VX000-1CU162"), "serial": Json::str(if bay == 1 { "DEMO0001" } else { "DEMO0002" }),
                "bay": Json::num(bay), "state": Json::str(s.0), "detail": Json::str(s.1), "files": Json::Bool(s.0 == "feather"),
                "failed": if i.failed && bay == 2 { Json::num(1_798_099_200) } else { Json::Null },
            }
        };
        let looking = i.mode.is_empty() && !i.looked.is_some_and(|t| t.elapsed().as_secs() >= 8);
        let modes: &[&str] = match (i.mode, looking) {
            ("", true) => &["single"],
            ("", false) => &["mirror", "separate", "stripe", "single"],
            _ => &[],
        };
        obj! {
            "data": Json::str(if i.mode.is_empty() { "none" } else if i.trouble { "degraded" } else { "ok" }),
            "mode": Json::str(i.mode),
            "modes": Json::Arr(modes.iter().map(|m| Json::str(*m)).collect()),
            "looking": Json::Bool(looking),
            "disks": Json::Arr(if looking { vec![disk(1)] } else { vec![disk(1), disk(2)] }),
        }
    }

    pub fn vpn(&self) -> Option<(&'static str, Json)> {
        self.lock().vpn.json()
    }

    pub fn tailnet(&self) -> String {
        self.lock().tail.json().text()
    }

    pub fn far(&self) -> bool {
        self.lock().tail.far
    }

    /// Also without a login, which the page cannot do
    #[cfg(test)]
    pub fn connect(&self) {
        self.lock().tail = DemoTail::new("connected");
    }

    pub fn state(&self) -> Json {
        let i = self.lock();
        let list = shares::list(&i.conf, &i.users).into_iter().map(|s| {
            let bin = i.bins.contains(&s.name);
            let Json::Obj(mut o) = s.json() else { return Json::Null };
            o.push(("bin".into(), Json::Bool(bin)));
            Json::Obj(o)
        });
        let now = 1_798_110_000 + self.start.elapsed().as_secs();
        let disk = |bay: u64, hours: u64, temp: u64, moved: u64| {
            obj! {
                "dev": Json::str(if bay == 1 { "sda" } else { "sdb" }), "seq": Json::num(bay), "bytes": Json::num(TB),
                "model": Json::str("ST1000VX000-1CU1"), "bay": Json::num(bay), "usb": Json::Bool(false),
                "health": obj! {
                    "model": Json::str("ST1000VX000-1CU162"), "serial": Json::str(if bay == 1 { "DEMO0001" } else { "DEMO0002" }),
                    "health": Json::str(if moved > 0 { "watch" } else { "good" }), "hours": Json::num(hours),
                    "temp": Json::num(temp), "moved": Json::num(moved), "waiting": Json::num(0),
                },
            }
        };
        obj! {
            "now": Json::num(now),
            "conf": obj! {
                "owner": Json::opt_str(i.login.as_ref().and_then(|l| Some(l.split_once(':')?.0))),
                "ready": Json::Bool(i.ready),
                "name": Json::str(&i.host),
                "look": Json::str(&i.look),
                "usb": Json::str(&i.usb),
                "signing": Json::str(&i.signing),
                "network": i.net.words().map_or(Json::Null, |w| Json::Arr(w.iter().map(Json::str).collect())),
                "sharing": Json::Bool(true),
                "bad_line": Json::Null,
                "can_rescue": Json::Bool(true),
                "can_update": Json::Bool(true),
                "can_bin": Json::Bool(true),
                "can_rules": Json::Bool(true),
                "can_address": Json::Bool(true),
                "can_tailscale": Json::Bool(true),
                "update_state": Json::str("good"),
                "other_version": Json::str("2026.11.30"),
                "version": Json::str("2026.12.24.7"),
                "release": Json::str("v0.9.0"),
                "built": Json::num(now - if i.trouble { 130 } else { 5 } * 86400),
                "users": Json::Arr(i.users.iter().map(Json::str).collect()),
                "shares": Json::Arr(list.collect()),
            },
            "disks": Json::Arr([disk(1, 28_114, 23, if i.trouble { 8 } else { 0 }), disk(2, 19_320, 22, 0)].into_iter().chain(i.stick.then(|| obj! {
                "dev": Json::str(STICK.0), "seq": Json::str(STICK.1), "bytes": Json::num(64_023_257_088u64),
                "model": Json::str("DataTraveler 3.0"), "bay": Json::Null, "usb": Json::Bool(true),
                "parts": Json::Arr(vec![Json::Arr(vec![Json::str("sdc1"), Json::num(64_022_208_512u64)])]), "health": Json::Null,
            })).collect()),
            "left": Json::num(1),
            "scan": Self::scan(&i),
            "update": obj! {
                "checked": Json::num(now - 7200), "online": Json::Bool(!i.readonly),
                "worked": Json::num(now - if i.readonly { 20 * 86400 } else { 7200 }),
                "version": Json::str(if i.update { "2027.01.03" } else { "" }),
                "release": Json::str(if i.update { "v0.9.1" } else { "" }),
                "notes": Json::str("Newer kernel with security fixes"),
            },
            "check": if i.copying.is_some() { Json::Null } else { Json::num(now - 23 * 86400) },
            "trial": Json::Bool(false),
        }
    }

    pub fn run(&self, cmd: &Cmd, stdin: &str) -> Res<String> {
        let secrets = secret_lines(stdin, cmd.secrets())?;
        // The files look up the shares by themselves, so not while we hold them
        match cmd {
            Cmd::FolderAccess { share, path, access } => self.files.set_rules(share, path, Some(access.clone()))?,
            Cmd::FolderSame { share, path } => self.files.set_rules(share, path, None)?,
            _ => {}
        }
        let (mut gone, mut stay, mut about) = (0, vec![], vec![]);
        let (bins, sure) = match cmd {
            Cmd::ShareEmptyBin { name, sure } => (vec![name.clone()], *sure),
            Cmd::BinEmpty { sure: Some((_, names)) } => (names.clone(), true),
            Cmd::BinEmpty { .. } => (self.lock().bins.clone(), false),
            _ => (vec![], false),
        };
        for name in bins {
            let (n, left) = self.files.empty_bin(&name, sure)?;
            if !left.is_empty() {
                about.push(Json::str(&name));
            }
            gone += n;
            stay.extend(left);
        }
        let gone = files(gone);
        let mut i = self.lock();
        i.rev += 1;
        let i = &mut *i;
        let work = |i: &mut Inner, name, text, secs, percent, said: &str, result, after| {
            if let Some(w) = i.work.as_ref().filter(|w| !w.done) {
                return Err(format!("The NAS is still busy: {}. Try again when it is done.", w.text).into());
            }
            let takes = Duration::from_secs(secs);
            i.work = Some(Work { name, text, start: Instant::now(), takes, percent, said: said.into(), result, after, done: false });
            Ok(String::new())
        };
        let ok = Ok(String::new());
        let known = |i: &Inner, n: &str| {
            if i.users.iter().any(|u| u == n) { Ok(()) } else { Err(format!("{n} does not exist any more.")) }
        };
        let owner = i.login.as_ref().and_then(|l| Some(l.split_once(':')?.0.to_string()));
        let check = |i: &Inner, pw: &str| {
            let hash = i.login.as_ref().and_then(|l| Some(l.split_once(':')?.1.to_string())).unwrap_or_default();
            if password::check(pw, &hash) == Some(true) { Ok(()) } else { Err("The password is not right.") }
        };
        match cmd {
            Cmd::ShareAdd { name, second, access } => {
                let path = format!("{}/{name}", DATA[*second as usize]);
                shares::add(&mut i.conf, name, &path, access)?;
                i.bins.push(name.clone());
                ok
            }
            Cmd::ShareRename { old, new } => shares::rename(&mut i.conf, old, new).and(ok),
            Cmd::ShareRemove { name } => shares::remove(&mut i.conf, name).and(ok),
            Cmd::ShareAccess { name, access } => shares::set_access(&mut i.conf, name, access).and(ok),
            // The page of the demo asks for these before it holds the lock
            Cmd::FolderAccess { .. } | Cmd::FolderSame { .. } => ok,
            Cmd::ShareBin { name, on } => {
                shares::find(&i.conf, name)?;
                i.bins.retain(|b| b != name);
                if *on {
                    i.bins.push(name.clone());
                }
                ok
            }
            Cmd::ShareEmptyBin { .. } | Cmd::BinEmpty { .. } => {
                let (said, result) = match &stay[..] {
                    [] => (format!("The recycle bin is empty. {gone} deleted."), Json::Null),
                    [one] => (
                        format!("{gone} deleted from the recycle bin. {one} has rules of its own and is still there."),
                        obj! { "ask": Json::Str(format!("{one} has rules of its own for who can use it. Delete it for good as well?")), "bins": Json::Arr(about), "question": Json::str("1") },
                    ),
                    all => (
                        format!("{gone} deleted from the recycle bin. These folders have rules of their own and are still there: {}.", all.join(", ")),
                        obj! { "ask": Json::Str(format!("These folders have rules of their own for who can use them: {}. Delete them for good as well?", all.join(", "))), "bins": Json::Arr(about), "question": Json::str("1") },
                    ),
                };
                work(i, "bin", "Emptying the recycle bin", 3, false, &said, result, |_| ())
            }
            Cmd::UserAdd { name, access } => {
                names::password(secrets[0])?;
                if i.users.contains(name) {
                    return Err("There is already a person with that name.".into());
                }
                i.users.push(name.clone());
                i.users.sort();
                let users = i.users.clone();
                shares::set_user_access(&mut i.conf, name, access, &users).and(ok)
            }
            Cmd::UserRemove { name } => {
                known(i, name)?;
                if owner.as_deref() == Some(name) {
                    return Err("This is your own login. It cannot be removed.".into());
                }
                i.users.retain(|u| u != name);
                shares::forget_user(&mut i.conf, name).and(ok)
            }
            Cmd::UserPasswd { name } => {
                known(i, name)?;
                names::password(secrets[0]).and(ok)
            }
            Cmd::UserAccess { name, access } => {
                let users = i.users.clone();
                shares::set_user_access(&mut i.conf, name, access, &users).and(ok)
            }
            Cmd::AdminSetup { name } => {
                if secrets[0] != "button" && secrets[0] != CODE {
                    return Err("That setup code is not right.".into());
                }
                let h = password::hash_with(names::admin_password(secrets[1])?, 10).map_err(|e| e.to_string())?;
                i.login = Some(format!("{name}:{h}"));
                i.users = vec![name.clone()];
                ok
            }
            Cmd::AdminPasswd => {
                check(i, secrets[0])?;
                let h = password::hash_with(names::admin_password(secrets[1])?, 10).map_err(|e| e.to_string())?;
                i.login = Some(format!("{}:{h}", owner.unwrap_or_default()));
                ok
            }
            Cmd::HostName { name } => {
                i.host = name.clone();
                ok
            }
            Cmd::Look { name } => {
                i.look = name.clone();
                ok
            }
            Cmd::Network { net } => {
                i.net = net.clone();
                ok
            }
            Cmd::DisksPlan { mode, disks } => {
                let mut t = [0; 16];
                random(&mut t).map_err(|e| e.to_string())?;
                i.plan = Some((hex(&t), *mode));
                let all = Self::scan(i);
                let hit = |d: &&Json| disks.iter().any(|x| d.get("dev").as_str() == Some(x));
                let picked = all.get("disks").items().iter().filter(hit).cloned().collect();
                Ok(obj! { "token": Json::Str(hex(&t)), "word": Json::str(if i.lost { "ERASE MY FILES" } else { "ERASE" }), "disks": Json::Arr(picked) }.text())
            }
            Cmd::DisksCreate { token, .. } => {
                if i.ready {
                    check(i, secrets[0])?;
                }
                let (t, mode) = i.plan.take().ok_or("Look at the list of disks again.")?;
                if t != *token {
                    return Err("Look at the list of disks again.".into());
                }
                let done: fn(&mut Inner) = match mode {
                    Mode::Safe => |i| (i.mode, i.copying) = ("mirror", Some((Instant::now(), 4))),
                    Mode::Big => |i| i.mode = "stripe",
                    Mode::Separate => |i| i.mode = "separate",
                    Mode::Single => |i| i.mode = "single",
                    Mode::Repair => |i| (i.trouble, i.mode) = (false, "mirror"),
                };
                work(i, "disks", "Setting up the disks", 6, false, "", Json::Null, done)
            }
            Cmd::DisksSpeed { disk } => {
                let r = obj! {
                    "dev": Json::str(disk), "seq": Json::str("1"),
                    "start": Json::num(171), "middle": Json::num(138), "end": Json::num(82),
                };
                work(i, "speed", "Reading from the disk", 5, true, "", r, |_| ())
            }
            Cmd::DisksCheck => {
                i.checking = Some(Instant::now());
                ok
            }
            Cmd::UsbWhen { when } => {
                i.usb = when.clone();
                ok
            }
            Cmd::Signing { which } => {
                i.signing = which.clone();
                ok
            }
            Cmd::UsbCopy => work(
                i, "usb", "Copying the USB stick", 9, true,
                "Copied from HOLIDAYS: 214 files new, 3 changed. You can take it out.", Json::Null, |_| (),
            ),
            Cmd::UsbStop => {
                if let Some(w) = i.work.as_mut().filter(|w| w.name == "pick" && !w.done) {
                    (w.takes, w.said) = (Duration::ZERO, format!("Stopped. {}", w.said));
                }
                ok
            }
            Cmd::UpdatesCheck => work(i, "update-check", "Looking for updates", 2, false, "", Json::Null, |i| i.update = true),
            Cmd::UpdatesInstall => work(
                i, "update", "Downloading and checking the update", 7, true,
                "The update is in place. The NAS restarts now.", Json::Null, |i| i.update = false,
            ),
            Cmd::SetupFinish => {
                i.ready = true;
                ok
            }
            Cmd::Vpn(v) => i.vpn.run(v),
            Cmd::Tailscale(t) => i.tail.run(t),
            Cmd::PowerRestart | Cmd::PowerOff | Cmd::RescueOnce | Cmd::UpdatesUndo => {
                Err("This is only a demo, there is no NAS to restart.".into())
            }
            Cmd::Torrents(_) => Err("Downloads have a page of their own.".into()),
            Cmd::Tailscale(_) => Err("This is only a demo, there is no NAS to reach.".into()),
            Cmd::DisksScan => {
                i.looked.get_or_insert_with(Instant::now);
                ok
            }
            Cmd::DisksRetry => {
                (i.failed, i.healing) = (false, Some(Instant::now()));
                ok
            }
            Cmd::NoteRead { text } => {
                i.notes.retain(|n| n != text);
                ok
            }
            Cmd::DisksAdopt { .. } => work(i, "disks", "Opening your data", 2, false, "", Json::Null, |i| i.mode = "mirror"),
            Cmd::NetworkKeep | Cmd::StartKeep | Cmd::BinPrepare { .. } => ok,
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn everything_is_valid_json() {
        for kind in ["", "setup", "first", "lost", "copy", "trouble", "failed", "readonly"] {
            let d = Demo::new(kind);
            for j in [d.live(0), d.state(), d.past(false), d.past(true)] {
                assert_eq!(Json::parse(&j.text()), Some(j));
            }
        }
        for (kind, says) in [
            ("", "Off"), ("loading", "Loading"), ("waiting", "Loading"), ("starting", "Loading"), ("login", "Sign in"), ("approval", "Needs attention"),
            ("connected", "Connected"), ("far", "Connected"), ("soon", "Needs attention"), ("expired", "Needs attention"), ("failed", "Needs attention"),
        ] {
            let d = Demo::new(&format!("tailscale-{kind}"));
            let t = crate::tailscale::Tailnet::parse(&d.tailnet()).unwrap();
            let j = t.json(util::now(), None);
            assert_eq!((t.on, j.get("says").as_str(), d.far()), (!kind.is_empty(), Some(says), kind == "far"), "{kind}");
            // What is made up has to look like a real one, or it would not be shown
            assert_eq!(j.get("url").as_str() != Some(""), kind == "login", "{kind}");
        }
        assert!((0..20_000).all(|t| sine(t, 9_000) <= 1000));
        for f in [to_pc, to_nas, busy, programs] {
            assert!((0..90_000).all(|t| f(t) == f(t + AGAIN as u128)), "the past and the present have to fit together");
        }
    }
}

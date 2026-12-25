//! Made-up downloads for `--demo`. They move, so that the page can be built and looked at. The checks are the real ones.

use crate::api::App;
use crate::downloads::{name, words, Act, Done, Loads, Moment, NOT_NOW, OFF, RESERVE};
use feather_common::json::Json;
use feather_common::torrents::{self, After, Entry, Set, Stage};
use feather_common::{obj, Res};
use std::sync::{Mutex, MutexGuard};
use std::time::Instant;

const GB: u64 = 1_000_000_000;

struct One {
    e: Entry,
    name: String,
    size: u64,
    /// At `since`, and what is added in each second
    have: u64,
    speed: u64,
    given: u64,
    partners: u64,
    status: u64,
    files: u64,
    error: &'static str,
    since: Instant,
}

struct Inner {
    set: Set,
    network: &'static str,
    kind: String,
    all: Vec<One>,
    /// Switched on a moment ago
    since: Option<Instant>,
}

impl Inner {
    /// Nothing goes in or out
    fn dead(&self) -> bool {
        matches!(self.kind.as_str(), "failed" | "offline" | "waiting")
    }
}

pub struct DemoLoads(Mutex<Inner>);

fn now() -> u64 {
    std::time::SystemTime::now().duration_since(std::time::UNIX_EPOCH).map_or(0, |d| d.as_secs())
}

impl One {
    fn now(&self) -> u64 {
        let more = if self.status == 4 { self.since.elapsed().as_secs() * self.speed } else { 0 };
        (self.have + more).min(self.size)
    }

    /// From here on with another speed
    fn go(&mut self, status: u64) {
        (self.have, self.since, self.status) = (self.now(), Instant::now(), status);
    }

    /// The words of Transmission, so that the page gets what the real NAS makes of them
    fn json(&self) -> Json {
        let (have, on) = (self.now(), self.status == 4);
        obj! {
            "hash_string": Json::str(&self.e.id),
            "name": Json::str(&self.name),
            "status": Json::num(self.status),
            "size_when_done": Json::num(self.size),
            "left_until_done": Json::num(self.size - have),
            "rate_download": Json::num(if on { self.speed + have / 7 % 300_000 } else { 0 }),
            "rate_upload": Json::num(if self.status == 6 { 180_000 } else { 0 }),
            "eta": if on && self.speed > 0 { Json::num((self.size - have) / self.speed) } else { Json::num(-1) },
            "error": Json::num(if self.error.is_empty() { 0 } else { 3 }),
            "error_string": Json::str(self.error),
            "peers_connected": Json::num(self.partners),
            "uploaded_ever": Json::num(self.given),
            "file_count": Json::num(self.files),
            "recheck_progress": Json::Num(format!("0.{:03}", 200 + self.since.elapsed().as_secs() * 13 % 800)),
        }
    }
}

fn id(n: u64) -> String {
    format!("{:016x}{:024x}", n.wrapping_mul(0x9e37_79b9_7f4a_7c15), n)
}

/// `at`: this one, or with `all` everything that is not ready
fn some(list: &mut [One], at: Option<usize>, all: bool, status: u64) {
    for (n, o) in list.iter_mut().enumerate() {
        if o.error.is_empty() && (Some(n) == at || all && o.e.stage != Stage::Ready) {
            o.go(if status > 0 && o.e.stage == Stage::Ready { 6 } else { status });
        }
    }
}

impl DemoLoads {
    /// `kind`: what stands behind `--demo=`
    pub fn new(kind: &str) -> DemoLoads {
        let kind = kind.strip_prefix("downloads-").unwrap_or(if kind.is_empty() { "on" } else { "off" });
        let set = Set { on: !matches!(kind, "off" | "novpn"), share: "Films".into(), ..Default::default() };
        let t = now();
        let one = |n: u64, name: &str, size: u64, have: u64, status: u64, stage: Stage| One {
            e: Entry {
                id: id(n), share: "Films".into(), path: String::new(), added: t - 9000 + n * 60, stage,
                place: if stage == Stage::Ready { name.into() } else { String::new() }, size, finished: if stage == Stage::Ready { t - 40_000 } else { 0 },
                // Nobody else could say the names then
                link: if kind == "failed" { format!("magnet:?dn={}", name.replace(' ', "+")) } else { String::new() },
                ..Default::default()
            },
            name: name.into(), size, have, speed: 0, given: 0, partners: 0, status, files: 1, error: "", since: Instant::now(),
        };
        let all = vec![
            One { files: 12, ..one(1, "Maps of the Alps", 2 * GB, 2 * GB, 0, Stage::Ready) },
            One { given: 14 * GB / 10, partners: 4, ..one(2, "debian-13.3.0-amd64-DVD-1.iso", 37 * GB / 10, 37 * GB / 10, 6, Stage::Ready) },
            One { error: "I/O error", ..one(3, "Old radio plays", 700_000_000, 90_000_000, 0, Stage::Loading) },
            One { files: 214, ..one(4, "All of Bach", 29 * GB / 10, 12 * GB / 10, 0, Stage::Loading) },
            one(5, "Tears of Steel 4K", 6 * GB, 0, 3, Stage::Loading),
            One { files: 0, ..one(6, "Sintel", 0, 0, 4, Stage::Loading) },
            One { speed: 3_100_000, partners: 9, ..one(7, "LibreOffice for Windows", 356_000_000, 64_000_000, 4, Stage::Loading) },
            One { speed: 11_500_000, partners: 23, files: 3, given: 41_943_040, ..one(8, "Big Buck Bunny 4K", 5_368_709_120, 3_350_074_490, 4, Stage::Loading) },
        ];
        let network = match kind {
            "off" | "novpn" => "none",
            "offline" => "open",
            _ => "vpn",
        };
        let mut i = Inner { set, network, kind: kind.into(), all, since: None };
        if i.dead() {
            for o in &mut i.all {
                (o.speed, o.partners) = (0, 0);
            }
        }
        DemoLoads(Mutex::new(i))
    }

    fn lock(&self) -> MutexGuard<'_, Inner> {
        let mut i = self.0.lock().unwrap();
        let (after, dead) = (i.set.after, i.dead());
        for o in &mut i.all {
            if !dead && o.e.stage == Stage::Loading && o.status == 4 && o.size == 0 && o.since.elapsed().as_secs() > 25 {
                // Somebody was found
                (o.size, o.files, o.partners, o.speed, o.since) = (12 * GB / 10, 2, 2, 6_000_000, Instant::now());
            }
            if o.e.stage == Stage::Loading && o.size > 0 && o.now() == o.size {
                (o.e.stage, o.e.finished, o.e.place) = (Stage::Ready, now(), o.name.clone());
                o.go(if after == After::None { 0 } else { 6 });
            }
        }
        i
    }
}

impl Loads for DemoLoads {
    fn loading(&self) -> Option<u64> {
        let i = self.lock();
        let still = i.dead() || i.kind == "full" || i.since.is_some_and(|s| s.elapsed().as_secs() < 6);
        i.set.on.then(|| i.all.iter().filter(|o| !still && o.e.stage == Stage::Loading && o.status == 4 && o.size > 0 && o.partners > 0).count() as u64)
    }

    fn view(&self, app: &App) -> Option<Json> {
        let chosen = app.demo_vpn(); // in place of what this demo begins with
        let mut i = self.lock();
        if let Some((way, _)) = &chosen {
            i.network = way;
        }
        let young = i.since.is_some_and(|s| s.elapsed().as_secs() < 6);
        let service = match i.kind.as_str() {
            "failed" => ("failed", "It could not be loaded. Is the NAS connected to the internet?"),
            _ if young => ("getting", ""),
            _ => ("starting", ""),
        };
        let vpn = match (i.network, i.kind.as_str()) {
            ("vpn", _) if chosen.is_some() => chosen.map_or(Json::Null, |c| c.1),
            ("vpn", "waiting") => obj! {
                "state": Json::str("down"), "text": Json::str("The VPN does not answer since 21:04. Nothing goes out until it is back."),
                "country": Json::str("Switzerland"), "city": Json::str("Zurich"), "address": Json::str(""), "since": Json::num(now() - 900),
            },
            ("vpn", _) => obj! {
                "state": Json::str("up"), "text": Json::str(""), "country": Json::str("Switzerland"), "city": Json::str("Zurich"),
                "address": Json::str("193.32.127.70"), "since": Json::num(now() - 90_000),
            },
            _ => Json::Null,
        };
        let m = Moment {
            ours: obj! {
                "on": Json::Bool(i.set.on), "network": Json::str(i.network), "set": i.set.json(),
                "list": Json::Arr(i.all.iter().map(|o| o.e.json()).collect()),
            },
            service: obj! { "state": Json::str(service.0), "text": Json::str(service.1) },
            vpn,
            // Without a way out Transmission may never have been loaded. Then new links only wait on our own list
            torrents: (i.kind != "failed")
                .then(|| i.all.iter().filter(|o| (o.e.stage != Stage::Ready || o.status != 0) && !(i.dead() && o.e.can_wait())).map(One::json).collect()),
            free: Some(if i.kind == "full" { RESERVE / 2 } else { 727_400_000_000 }),
            route: i.kind != "offline",
            ..Default::default()
        };
        drop(i);
        m.json()
    }

    fn there(&self) -> bool {
        true
    }

    fn act(&self, app: &App, _: &str, a: Act) -> Res<Done> {
        let chosen = app.demo_vpn(); // in place of what this demo begins with
        let mut i = self.lock();
        if let Some((way, _)) = chosen {
            i.network = way;
        }
        let standard = (i.set.share.clone(), i.set.path.clone());
        let gone = "This download is not on the list any more.";
        let at = i.all.iter().position(|o| matches!(&a, Act::Remove { id, .. } | Act::Folder { id, .. } | Act::Pause(Some(id)) | Act::Go(Some(id)) if *id == o.e.id));
        let done = Ok((String::new(), None));
        match a {
            Act::On => {
                if i.network == "none" {
                    return Err("Choose first how torrents should go out.".into());
                }
                (i.set.on, i.since) = (true, Some(Instant::now()));
                done
            }
            Act::Off => {
                i.set.on = false;
                done
            }
            Act::Add { .. } | Act::File { .. } => {
                if !i.set.on {
                    return Err(OFF.into());
                }
                let (link, id, to) = match a {
                    Act::Add { link, to } => {
                        let m = torrents::magnet(&link)?;
                        (m.link, m.id, to)
                    }
                    Act::File { .. } if i.kind == "failed" => return Err(NOT_NOW.into()),
                    Act::File { data, to } => (String::new(), id(1000 + data.len() as u64), to),
                    _ => return done,
                };
                if i.all.iter().any(|o| o.e.id == id) {
                    return Ok(("This is on the list already.".into(), Some(id)));
                }
                let (share, path) = to.as_ref().map_or(Ok(standard), words)?;
                let e = Entry { id: id.clone(), share, path, added: now(), link, ..Default::default() };
                let name = name(&e);
                i.all.push(One { e, name, size: 0, have: 0, speed: 0, given: 0, partners: 0, status: 4, files: 0, error: "", since: Instant::now() });
                Ok((String::new(), Some(id)))
            }
            Act::Pause(id) => {
                some(&mut i.all, at, id.is_none(), 0);
                done
            }
            Act::Go(id) => {
                some(&mut i.all, at, id.is_none(), 4);
                done
            }
            Act::Remove { .. } => {
                i.all.remove(at.ok_or(gone)?);
                done
            }
            Act::Free(id) => {
                i.all.iter_mut().filter(|o| o.e.id == id).for_each(|o| o.e.kept = false);
                done
            }
            Act::Clear => {
                i.all.retain(|o| o.e.stage != Stage::Ready || o.status != 0);
                done
            }
            Act::Folder { to, .. } => {
                let o = &mut i.all[at.ok_or(gone)?];
                if o.e.stage == Stage::Ready {
                    return Err("This is in its folder already.".into());
                }
                (o.e.share, o.e.path) = words(&to)?;
                (o.error, o.speed, o.partners) = ("", 900_000, 3);
                o.go(4);
                done
            }
            Act::Set { to, rest } => {
                let mut s = i.set.clone();
                for (k, v) in &rest {
                    s.change(k, v)?;
                }
                if let Some(at) = to {
                    (s.share, s.path) = words(&at)?;
                }
                i.set = s;
                done
            }
        }
    }
}


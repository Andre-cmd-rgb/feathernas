//! The service `vpn`: makes the room, finds a server that answers, stays with the tunnel, and says how it is.
//!
//! It may end or be restarted at any time. The room and the tunnel are in the kernel and go on without it, and the next one
//! takes over what is there. Nothing here can open another way out: it only decides which server the tunnel leads to.

use super::ask::https;
use super::conf::{out_there, Tunnel};
use super::netlink::{Peer, Status};
use super::room::Room;
use super::{names, wall, Way, DIR, STATE, USER};
use crate::env::{now, Env};
use feather_common::json::Json;
use feather_common::util::{hex, random, wipe};
use feather_common::{log, obj, Res};
use sha2::{Digest, Sha256};
use std::fs;
use std::net::{Ipv4Addr, SocketAddrV4};
use std::sync::atomic::{AtomicBool, AtomicU32, Ordering::Relaxed};
use std::sync::Mutex;
use std::time::{Duration, Instant};

/// Without a new handshake for so long, WireGuard itself gives the keys up
const DEAD: Duration = Duration::from_secs(185);
/// Nothing heard for so long: ask whether the server is still there
const SILENT: Duration = Duration::from_secs(60);
/// Says which address others see. Mullvad names it in its guides for other WireGuard programs, "to verify your connection"
const CHECK: &str = "am.i.mullvad.net";
/// Not more often than this without somebody asking for it
const HOUR: u64 = 3600;
/// Not more often than this the torrent program begins anew because the tunnel is back. Its service gives up after too many starts
const ANEW: Duration = Duration::from_secs(300);
/// Only to see whether the name server in the tunnel answers. It belongs to nobody
const ANY: &str = "example.com";

/// What `am.i.mullvad.net` has seen, asked through the tunnel
#[derive(Clone)]
struct Seen {
    address: String,
    country: String,
    city: String,
    theirs: bool,
    at: u64,
}

/// Results of threads that ask, so that nobody has to wait for them
static SEEN: Mutex<Option<Seen>> = Mutex::new(None);
/// Counts the servers. An answer that was asked for with the one before does not count
static SERVER: AtomicU32 = AtomicU32::new(0);
static ASKING: AtomicBool = AtomicBool::new(false);

fn seen() -> std::sync::MutexGuard<'static, Option<Seen>> {
    SEEN.lock().unwrap_or_else(|e| e.into_inner())
}

/// Runs `f` in a thread, but never twice at the same time.
fn aside(busy: &'static AtomicBool, env: &Env, f: fn(&Env)) {
    if !busy.swap(true, Relaxed) {
        let env = env.clone();
        let t = std::thread::Builder::new().spawn(move || {
            f(&env);
            busy.store(false, Relaxed);
        });
        if t.is_err() {
            busy.store(false, Relaxed);
        }
    }
}

/// Did a time server set the clock? The kernel knows.
fn synced() -> bool {
    // SAFETY: all zero is a valid `timex` that changes nothing, and the pointer is to it.
    let t = unsafe {
        let mut t: libc::timex = std::mem::zeroed();
        if libc::adjtimex(&mut t) < 0 {
            return false;
        }
        t
    };
    t.status & libc::STA_UNSYNC == 0
}

/// WireGuard's servers refuse a client whose clock is behind its last visit, and certificates have a date. A clock before the
/// day this system was built is wrong for sure. A time server is believed. If none answers for a minute, the clock chip is good
/// enough, unless it is behind the time at which the file came.
pub fn clock_is_right(env: &Env, made: u64, waited: Duration) -> bool {
    let built = env.read("/etc/feather-release").and_then(|t| t.lines().find_map(|l| l.strip_prefix("BUILT=")?.parse().ok())).unwrap_or(0);
    now() >= built && (synced() || (now() >= made && waited > Duration::from_secs(60)))
}

/// The kernel encrypts in workers of its own. They get what is left when nobody else wants the processor, so file copies go
/// first. The first line needs `kernel/patches/vpn`. A new server has a new thread, so this comes after each change.
fn step_back(env: &Env) {
    pace(env, 19);
}

/// Before the tunnel leads to another server or goes. The kernel waits then for all that is still in the queue of the encryption, and nobody
/// else can ask or change anything of the network meanwhile. Behind file copies, with the lowest priority, that could take a minute
fn hurry(env: &Env) {
    pace(env, 0);
}

fn pace(env: &Env, nice: i32) {
    let _ = fs::write(env.path("/sys/devices/virtual/workqueue/wg-crypt-wg0/nice"), nice.to_string());
    for e in fs::read_dir(env.path("/proc")).into_iter().flatten().flatten() {
        let Some(p) = e.file_name().to_str().and_then(|n| n.parse::<u32>().ok()) else { continue };
        if env.read(&format!("/proc/{p}/comm")).is_some_and(|c| c.starts_with("napi/wg0-")) {
            // SAFETY: no pointers.
            unsafe { libc::setpriority(libc::PRIO_PROCESS as _, p, nice) };
        }
    }
}

/// Is there a way out of the home network?
fn has_router(env: &Env) -> bool {
    let t = env.read("/proc/net/route").unwrap_or_default();
    t.lines().skip(1).any(|l| {
        let f: Vec<&str> = l.split_whitespace().collect();
        f.get(1) == Some(&"00000000") && f.get(7) == Some(&"00000000")
    })
}

/// Processes of the torrent program
pub fn programs(env: &Env) -> Vec<u32> {
    programs_of(env, USER)
}

/// Processes of a user that has only one program
pub fn programs_of(env: &Env, user: u32) -> Vec<u32> {
    let all = fs::read_dir(env.path("/proc")).into_iter().flatten().flatten();
    all.filter_map(|e| e.file_name().to_str()?.parse::<u32>().ok())
        .filter(|p| {
            let t = env.read(&format!("/proc/{p}/status")).unwrap_or_default();
            let ids = t.lines().find_map(|l| l.strip_prefix("Uid:")).unwrap_or("");
            ids.split_whitespace().any(|u| u.parse() == Ok(user))
        })
        .collect()
}

/// Ends a torrent program that is where it may not be, and says so.
fn stop(env: &Env, program: u32, text: &str) {
    // SAFETY: no pointers.
    unsafe { libc::kill(program as i32, libc::SIGKILL) };
    log!("feather-ctl: {text}");
    let _ = env.write("/run/feather/alerts/vpn", &format!("{text} Please report this.\n"), 0o644, None);
}

/// Nobody but the door puts the program anywhere, so this never finds anything. If it does, that program ends at once.
fn guard(env: &Env, room: &Room) {
    for p in programs(env).into_iter().filter(|p| matches!(room.has(*p), Ok(false))) {
        stop(env, p, "A torrent program was found outside of the VPN and was stopped at once.");
    }
}

/// The server that is in use or being tried
struct At {
    peer: Peer,
    name: String,
    since: Instant,
    /// Since when it works, as a time of day
    up: Option<u64>,
    handshake: u64,
    fresh: Instant,
    received: u64,
    heard: Instant,
    /// It worked already when this run of the service began
    known: bool,
}

struct Watch<'a> {
    env: &'a Env,
    room: Room,
    t: Tunnel,
    at: Option<At>,
    /// Places in the list of servers: the last one that worked, and what was tried since then. So the next one is another one
    tried: Vec<usize>,
    fails: usize,
    /// The torrent program has been without a tunnel, and shall begin anew
    anew: bool,
    /// When it did so the last time
    began: Option<Instant>,
    /// When `CHECK` was asked by itself the last time
    asked: u64,
    state: &'static str,
    text: String,
    said: String,
}

pub fn publish(env: &Env, j: &Json, said: &mut String) {
    let t = j.text();
    if t != *said && env.publish(STATE, &t).is_ok() {
        *said = t;
    }
}

fn plain_state(state: &str, text: &str) -> Json {
    obj! { "state": Json::str(state), "text": Json::str(text) }
}

/// Stands behind the mark if the server has answered since the torrent program has its numbers
const MET: &str = " met";

/// One line for what others can see of the way out: our key, and the server with its key and address
fn mark(t: &Tunnel, to: &Peer) -> String {
    let text = format!("{} {} {}", t.private.text(), to.public.text(), to.at);
    let line = hex(&Sha256::digest(&text)[..8]);
    wipe(text);
    line
}

/// The lock of the service of the torrents, if there is no program of it and none that is about to start: that one has chosen its numbers
/// already. As long as it is held, none begins
fn quiet(env: &Env) -> Option<fs::File> {
    super::lock_of_torrents(env).filter(|_| programs(env).is_empty())
}

/// Has anybody behind the mark that stands there now seen the numbers of the torrent program? `answered`: what the kernel says since the
/// last call. A server that is called again begins at zero there, so what was seen once stays written down next to the mark
fn met(env: &Env, answered: bool) -> bool {
    env.read(super::SERVER).is_some_and(|s| answered || s.ends_with(MET))
}

/// Does the tunnel lead away from somebody who has seen them?
fn leads_away(env: &Env, to: &str, met: bool) -> bool {
    met && env.read(super::SERVER).is_some_and(|s| s.split_whitespace().next() != Some(to))
}

/// Ends or starts the torrent program, for a reason that is not its own. So it does not count as one of its many starts
fn again(env: &Env, what: &str) {
    if env.has("/etc/sv/torrents") {
        let _ = env.write("/run/feather/torrents.again", "", 0o600, None);
        let _ = env.run("sv", &["-w", "20", what, "torrents"], Duration::from_secs(30));
    }
}

impl Watch<'_> {
    fn say(&mut self, state: &'static str, text: &str) {
        if self.state != state {
            log!("feather-ctl: the tunnel: {state}{}{text}", if text.is_empty() { "" } else { ": " });
        }
        self.state = state;
        self.text = text.into();
    }

    fn publish(&mut self) {
        let up = self.state == "up";
        let s = seen().clone().filter(|_| up);
        let at = self.at.as_ref().filter(|_| up || self.state == "connecting");
        let mullvad = self.t.is_mullvad();
        let text = match &s {
            Some(s) if !s.theirs && mullvad => format!("{CHECK} does not know this address as one of Mullvad's."),
            _ => self.text.clone(),
        };
        let some = |t: Option<&str>| Json::opt_str(t.filter(|t| !t.is_empty()));
        let j = obj! {
            "state": Json::str(self.state),
            "text": Json::str(text),
            "provider": Json::str(if mullvad { "mullvad" } else { "other" }),
            "country": some(s.as_ref().map(|s| s.country.as_str())),
            "city": some(s.as_ref().map(|s| s.city.as_str())),
            "address": some(s.as_ref().map(|s| s.address.as_str())),
            "checked": Json::opt(s.as_ref().map(|s| s.at)),
            "since": Json::opt(at.and_then(|a| a.up)),
            "server": some(at.map(|a| a.name.as_str())),
            "servers": Json::num(self.t.servers.len()),
            "handshake": Json::opt(at.map(|a| a.handshake).filter(|h| *h > 0)),
            "device": some(Some(self.t.device.as_str())),
            "made": Json::num(self.t.made),
        };
        publish(self.env, &j, &mut self.said);
    }

    /// Leads the tunnel to this server. First the firewall, then the kernel starts to call.
    ///
    /// What others in a torrent know of the program must not come to them from a second address. So it ends before, and gets new numbers with
    /// its next start (`torrents prepare`). But not while one server after the other is only tried and nobody answers
    fn call(&mut self, peer: Peer, name: String) -> Res<()> {
        let env = self.env;
        let odd = |e: std::io::Error| {
            log!("feather-ctl: the tunnel: {e}");
            "The tunnel could not be changed."
        };
        // From here on the server until now cannot answer any more, so what the kernel says about it stays true
        wall::answers(env, None)?;
        let s = self.room.status().map_err(odd)?;
        let met = met(env, !matches!(&s.peers[..], [p] if p.handshake == 0));
        let to = mark(&self.t, &peer);
        let away = leads_away(env, &to, met);
        let mut none = quiet(env);
        let ended = away && none.is_none();
        let r = (|| -> Res<()> {
            if ended {
                again(env, "down");
                let end = Instant::now() + Duration::from_secs(10);
                while none.is_none() {
                    for p in programs(env) {
                        // SAFETY: no pointers.
                        unsafe { libc::kill(p as i32, libc::SIGKILL) };
                    }
                    if Instant::now() > end {
                        return Err("The torrents do not end, so the tunnel stays closed.".into());
                    }
                    std::thread::sleep(Duration::from_millis(200));
                    none = quiet(env);
                }
            }
            // Before the first packet can go there
            let same = env.read(super::SERVER).is_some_and(|s| s.split_whitespace().next() == Some(&to));
            env.write(super::SERVER, &if met && same { to + MET } else { to }, 0o600, None)?;
            wall::answers(env, Some((peer.at, s.port)))?;
            hurry(env);
            self.room.set_peer(Some(&peer)).map_err(odd)?;
            Ok(())
        })();
        drop(none);
        if ended {
            again(env, "up");
        }
        r?;
        step_back(env);
        let now = Instant::now();
        SERVER.fetch_add(1, Relaxed);
        *seen() = None;
        self.at = Some(At { peer, name, since: now, up: None, handshake: 0, fresh: now, received: 0, heard: now, known: false });
        Ok(())
    }

    fn next(&mut self) -> Res<()> {
        self.at = None;
        if !has_router(self.env) {
            self.say("down", "The NAS has no way to the internet. Plug it into your router. Torrents wait.");
            return Ok(());
        }
        let all = self.t.servers.len();
        if self.fails < all.min(5) {
            self.say("connecting", "");
        } else if all == 1 {
            self.say("down", "The VPN server does not answer. Torrents wait. If this stays, take a new file from your provider: the server may be gone, or your time there is over.");
        } else {
            self.say("down", "No VPN server answers. Torrents wait. If this stays, take a new file from your provider: your time there may be over, or the key was removed.");
        }
        // Any of those that were not tried yet, and when all were, again from the beginning
        if self.tried.len() >= all {
            self.tried.clear();
        }
        let left: Vec<usize> = (0..all).filter(|i| !self.tried.contains(i)).collect();
        let mut r = [0; 4];
        let _ = random(&mut r);
        let i = left[u32::from_ne_bytes(r) as usize % left.len()];
        self.tried.push(i);
        let s = self.t.servers[i].clone();
        let at = match s.host.parse() {
            Ok(a) => Some(a),
            // The name of the server is the only name that is ever looked up outside. Each time again, and each time it has to be out there
            Err(_) => super::names_outside(self.env).iter().find_map(|n| names::ask(*n, &s.host, 1).ok()).and_then(|v| v.into_iter().find(|a| out_there(*a))),
        };
        let Some(at) = at else {
            self.fails += 1;
            self.say("down", "The address of the VPN server cannot be found. Torrents wait.");
            return Ok(());
        };
        self.call(Peer { public: s.public, shared: s.shared, at: SocketAddrV4::new(at, s.port) }, if s.name.is_empty() { s.host } else { s.name })
    }

    /// Goes on with the server that an earlier run of this service has chosen, if it still works.
    fn take_over(&mut self, s: &Status) -> bool {
        let [p] = &s.peers[..] else { return false };
        let Some(at) = p.at else { return false };
        let Some(i) = self.t.servers.iter().position(|x| x.public == p.public && x.port == at.port()) else { return false };
        let x = &self.t.servers[i];
        // With a name, the address may be another one by now. A handshake is good for 180 seconds, and WireGuard makes the next one
        // only after 120: so an older one than that is nothing special
        if x.host != at.ip().to_string() || now().abs_diff(p.handshake) > 180 || wall::answers(self.env, Some((at, s.port))).is_err() {
            return false;
        }
        let t = Instant::now();
        let peer = Peer { public: p.public.clone(), shared: x.shared.clone(), at };
        // Always there already, or something odd has happened. Then the program gets new numbers
        if self.env.read(super::SERVER).unwrap_or_default().split_whitespace().next() != Some(&mark(&self.t, &peer)) {
            return false;
        }
        self.at = Some(At { peer, name: x.name.clone(), since: t, up: None, handshake: 0, fresh: t, received: 0, heard: t, known: true });
        self.tried = vec![i];
        true
    }

    /// One look at the tunnel. An error means that something is not as it should be; then the service starts anew.
    fn look(&mut self) -> Res<()> {
        let s = self.room.status().map_err(|_| "The tunnel is gone.")?;
        let (new_key, one) = (now().saturating_sub(self.t.made) < 180, self.t.servers.len() == 1);
        let Some(at) = &mut self.at else { return self.next() };
        let Some(p) = s.peers.iter().find(|p| p.public == at.peer.public) else { return self.next() };
        if p.handshake != at.handshake {
            (at.handshake, at.fresh) = (p.handshake, Instant::now());
        }
        if p.received != at.received {
            (at.received, at.heard) = (p.received, Instant::now());
        }
        let alive = at.handshake != 0 && at.fresh.elapsed() < DEAD;
        if alive && at.up.is_none() {
            at.up = Some(now());
            self.anew |= !at.known && !programs(self.env).is_empty();
            self.fails = 0;
            let this = self.tried.pop();
            self.tried.clear();
            self.tried.extend(this);
            self.say("up", "");
        } else if alive && at.heard.elapsed() > SILENT && !one {
            let dns = self.t.dns;
            if self.room.inside(move || names::ask(dns, ANY, 3)).is_err() {
                self.say("connecting", "");
                return self.next();
            }
            at.heard = Instant::now();
        } else if !alive {
            // A new key needs up to a minute until all servers know it
            let most = if new_key || one || self.fails >= 5 { 60 } else { 12 };
            if at.up.is_some() || at.since.elapsed() > Duration::from_secs(most) {
                self.fails += 1;
                return self.next();
            }
        }
        if self.state == "up" && self.anew && self.began.is_none_or(|t| t.elapsed() > ANEW) {
            (self.anew, self.began) = (false, Some(Instant::now()));
            // Without a tunnel it believes that all partners and trackers are gone, and waits up to two hours before it asks again.
            // And with another server it shall have another number, or partners could connect the two addresses
            if self.env.has("/etc/sv/torrents") && !programs(self.env).is_empty() {
                log!("feather-ctl: the tunnel is back, so the torrents begin anew");
                again(self.env, "restart");
            }
        }
        // With another provider only the owner decides whether Mullvad is asked
        // The program for the question comes with the torrents, which may be switched on later
        if self.state == "up" && self.t.is_mullvad() && seen().is_none() && self.asked + HOUR < now() && self.env.has(&format!("{}/ask", super::PART)) {
            self.asked = now();
            aside(&ASKING, self.env, check);
        }
        Ok(())
    }

    /// Wishes of the owner, left as empty files by the other half of this program
    fn wishes(&mut self) -> Res<()> {
        let wish = |w: &str| fs::remove_file(self.env.path(&format!("{DIR}/{w}"))).is_ok();
        let (check_now, other) = (wish("check"), wish("next"));
        if check_now && self.state == "up" {
            aside(&ASKING, self.env, check);
        }
        if other {
            // The owner waits for it, so it does not have to be spared
            self.began = None;
            self.next()
        } else {
            Ok(())
        }
    }
}

/// Asks through the tunnel which address others see.
fn check(env: &Env) {
    let server = SERVER.load(Relaxed);
    let r = (|| {
        let room = Room::look(&env.root).ok()?;
        let dns = super::load(env)?.dns;
        let at = *room.inside(move || names::ask(dns, CHECK, 3)).ok()?.first()?;
        let a = https(env, &room, at, CHECK, "/json").map_err(|e| log!("feather-ctl: {CHECK}: {e:?}")).ok()?;
        let j = Json::parse(a.text()).filter(|_| a.status == 200)?;
        let get = |k: &str| j.get(k).as_str().unwrap_or("").chars().filter(|c| !c.is_control()).take(60).collect::<String>();
        let address = get("ip").parse::<Ipv4Addr>().ok()?.to_string();
        Some(Seen { address, country: get("country"), city: get("city"), theirs: j.get("mullvad_exit_ip").as_bool() == Some(true), at: now() })
    })();
    if r.is_some() {
        let mut s = seen();
        if server == SERVER.load(Relaxed) {
            *s = r;
        }
    }
    // However often somebody presses the button
    std::thread::sleep(Duration::from_secs(10));
}

pub fn run(env: &Env) -> Res<String> {
    crate::job::use_background();
    let way = super::way(env);
    // `vpn way` has done it already, except after a crash in between
    if way != Some(Way::Open) {
        // Held until the rules are gone
        if let Some(_none) = quiet(env) {
            if let Err(e) = wall::close(env) {
                log!("feather-ctl: {e}");
            }
        }
    }
    let r = match way {
        Some(Way::Vpn) => vpn(env),
        Some(Way::Open) => open(env),
        None => idle(env),
    };
    // Not again at once
    std::thread::sleep(Duration::from_secs(3));
    r.map(|()| String::new())
}

fn sleep_for_ever() -> ! {
    loop {
        std::thread::sleep(Duration::from_secs(1 << 30));
    }
}

/// Nothing chosen: there is no room, and nothing to do
fn idle(env: &Env) -> Res<()> {
    if let Ok(r) = Room::look(&env.root) {
        hurry(env);
        r.close(&env.root);
    }
    let _ = wall::answers(env, None);
    publish(env, &plain_state("off", ""), &mut String::new());
    sleep_for_ever()
}

/// Without VPN: only the name servers of the router have to be followed
fn open(env: &Env) -> Res<()> {
    if let Ok(r) = Room::look(&env.root) {
        hurry(env);
        r.close(&env.root);
    }
    let _ = wall::answers(env, None);
    publish(env, &plain_state("off", ""), &mut String::new());
    super::announce(env)?;
    let mut last = None;
    for round in 0u32.. {
        let running = programs(env);
        // This way depends on rules. Somebody could have taken them away
        if round % 6 == 5 && !running.is_empty() && !wall::holds(env) {
            running.iter().for_each(|p| stop(env, *p, "The firewall rules for torrents were gone, so they were stopped."));
        }
        let n = super::names_outside(env);
        if last.as_ref() != Some(&n) {
            super::write_names(env, &n)?;
            // The rules are there as soon as the program has gone through the door
            if last.is_some() && !running.is_empty() {
                wall::names(env, &n)?;
            }
            last = Some(n);
        }
        std::thread::sleep(Duration::from_secs(10));
    }
    Ok(())
}

fn vpn(env: &Env) -> Res<()> {
    let odd = |e: std::io::Error| {
        log!("feather-ctl: the room: {e}");
        "The protected network could not be made, so torrents stay off."
    };
    let conf = super::load(env);
    super::announce(env)?;
    // From here on the torrent program can start. In this room it reaches nobody
    let room = Room::open(&env.root).map_err(odd)?;
    guard(env, &room);
    let Some(t) = conf else {
        hurry(env);
        let _ = (room.no_tunnel(), wall::answers(env, None));
        publish(env, &plain_state("off", "No VPN is set up, so torrents wait."), &mut String::new());
        loop {
            guard(env, &room);
            std::thread::sleep(Duration::from_secs(15));
        }
    };
    // The tunnel of another key ends now, and not only when the clock is right
    // In case the run before ended in the middle of a change
    let _ = env.run("sv", &["up", "torrents"], super::SHORT);
    let whose = super::who(Some(&t));
    if env.read(super::TUNNEL_OF).as_deref() != Some(&whose) {
        hurry(env);
        room.no_tunnel().map_err(odd)?;
    }
    let began = Instant::now();
    let mut w = Watch {
        env, room, t, at: None, tried: vec![], fails: 0, anew: false, began: None, asked: 0, state: "", text: String::new(), said: String::new(),
    };
    while !clock_is_right(env, w.t.made, began.elapsed()) {
        w.say("clock", "The NAS does not know the right time yet. Torrents wait for it.");
        w.publish();
        guard(env, &w.room);
        std::thread::sleep(Duration::from_secs(3));
    }
    let before = w.room.status().ok().and_then(|s| s.public);
    w.room.tunnel(&w.t.private, w.t.address, w.t.dns, w.t.mtu).map_err(odd)?;
    env.write(super::TUNNEL_OF, &whose, 0o600, None)?;
    let s = w.room.status().map_err(odd)?;
    // With another key, the last handshake says nothing
    if before != s.public || !w.take_over(&s) {
        w.next()?;
    }
    for n in 0u32.. {
        if n % 4 == 0 {
            guard(env, &w.room);
            w.room.links().map_err(odd)?;
        }
        w.look()?;
        w.wishes()?;
        w.publish();
        std::thread::sleep(Duration::from_secs(if w.state == "up" { 4 } else { 2 }));
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::super::{conf, key::Key, SERVER};
    use super::*;

    /// Another server, another address of the same one, another key of ours: each time others would see the old numbers behind a new address
    #[test]
    fn who_has_seen_the_numbers() {
        let env = Env { root: std::env::temp_dir().join(format!("feather-watch-{}", std::process::id())) };
        fs::create_dir_all(env.path("/run/feather/vpn")).unwrap();
        fs::create_dir_all(env.path("/proc")).unwrap();
        let tunnel = |k: u8| {
            let text = format!(
                "[Interface]\nPrivateKey={}\nAddress=10.66.1.2/32\nDNS=10.64.0.1\n[Peer]\nPublicKey={}\nAllowedIPs=0.0.0.0/0\nEndpoint=193.32.127.66:51820\n",
                Key([k; 32]).text(),
                Key([9; 32]).text()
            );
            conf::read(&text, 100).unwrap().0
        };
        let peer = |k: u8, at: &str| Peer { public: Key([k; 32]), shared: None, at: at.parse().unwrap() };
        let (mine, here) = (tunnel(1), peer(9, "193.32.127.66:51820"));
        let now = mark(&mine, &here);
        assert!(!leads_away(&env, &now, true), "nobody has seen anything yet");
        env.write(SERVER, &now, 0o600, None).unwrap();
        assert!(!leads_away(&env, &mark(&mine, &here), true), "the same one again");
        for (t, p) in [(&mine, peer(8, "193.32.127.66:51820")), (&mine, peer(9, "193.32.127.67:51820")), (&tunnel(2), peer(9, "193.32.127.66:51820"))] {
            assert!(leads_away(&env, &mark(t, &p), true));
            assert!(!leads_away(&env, &mark(t, &p), false), "the one until now has never answered, so there is nothing to hide");
        }
        // It has answered once, and is called again: the kernel knows nothing of the first time, but the note does
        assert!(met(&env, true) && !met(&env, false));
        env.write(SERVER, &(now.clone() + MET), 0o600, None).unwrap();
        assert!(met(&env, false) && !leads_away(&env, &now, true));
        assert!(leads_away(&env, &mark(&mine, &peer(9, "193.32.127.67:51820")), met(&env, false)));
        assert_eq!(super::super::seen_as(&env, Way::Vpn).unwrap().trim(), now, "for the numbers it is the same");
        // A start between its preparation and the program holds the lock, and there is no process of its user yet
        assert!(quiet(&env).is_some());
        let begun = env.try_lock("torrents").unwrap().unwrap();
        assert!(quiet(&env).is_none());
        drop(begun);
        fs::create_dir(env.path("/proc/77")).unwrap();
        fs::write(env.path("/proc/77/status"), "Name:\ttransmission\nUid:\t902\t902\t902\t902\n").unwrap();
        assert!(quiet(&env).is_none());
        fs::remove_dir_all(&env.root).unwrap();
    }
}

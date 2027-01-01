//! The service `tailscale`. While it is off, it takes away what is left and sleeps.
//!
//! It may end or be restarted at any time. The program ends with it, because the kernel sees to that, and the device goes with the program.
//! Only the firewall rules are left then, and the next run begins with taking them away.

use super::talk::{Budget, Line, Notes, Said, Status};
use super::{clash, conf, forget, identity, mark, wall, words, Identity, LINK, PORT, SHORT, SOCKET, USER, WORLD};
use crate::env::{failed, Env};
use crate::ops;
use crate::vpn::netlink::{Interface, Route};
use crate::vpn::{clock_is_right, names, names_outside, programs_of};
use feather_common::json::Json;
use feather_common::tailscale::{Conf, Server, IDENTITY, STATUS};
use feather_common::{log, obj, wire, Msg, Res};
use std::fs::{self, File};
use std::io;
use std::net::{Ipv4Addr, SocketAddrV4};
use std::os::fd::{AsRawFd, OwnedFd, RawFd};
use std::os::unix::fs::{OpenOptionsExt, PermissionsExt};
use std::os::unix::net::{UnixListener, UnixStream};
use std::process::{Child, ChildStderr, Stdio};
use std::time::{Duration, Instant};

/// It fits through every tunnel that somebody may have on the way
const MTU: u16 = 1280;
/// The program says at least every 10 seconds how it is. After so long without a word it hangs
const SILENT: Duration = Duration::from_secs(120);
/// How often we look whether something around us has changed
const TICK: Duration = Duration::from_secs(10);
/// So long it must have worked before a new end counts as the first one
const GOOD: Duration = Duration::from_secs(600);
/// Signing out: less than what `tailscale out` waits for
const OUT: Duration = Duration::from_secs(18);
const MINUTE: Duration = Duration::from_secs(60);

/// What is there while it is off, or before the service has said anything
pub fn publish(env: &Env, state: &str) -> Res<()> {
    env.publish(STATUS, &words(state, "", &conf(env).url).text())
}

fn sleep_for_ever() -> ! {
    loop {
        std::thread::sleep(Duration::from_secs(1 << 30));
    }
}

/// Waits until one of these has something, at most so long. Says which
fn wait<const N: usize>(on: [RawFd; N], limit: Duration) -> [bool; N] {
    let mut p = on.map(|fd| libc::pollfd { fd, events: libc::POLLIN, revents: 0 });
    let ms = limit.as_millis().clamp(1, 3_600_000) as libc::c_int;
    // SAFETY: N valid pollfds. One with a negative number is left out by the kernel.
    unsafe { libc::poll(p.as_mut_ptr(), N as libc::nfds_t, ms) };
    p.map(|p| p.revents != 0)
}

/// 5, 10, 20 ... seconds, at most 10 minutes
fn later(first: u64, fails: u32) -> Duration {
    Duration::from_secs((first << fails.saturating_sub(1).min(20)).min(600))
}

/// The device. It exists as long as somebody has it open, and this is the only one. Packets come in groups (`IFF_VNET_HDR`), which
/// costs far fewer calls.
fn device() -> io::Result<OwnedFd> {
    let f = File::options().read(true).write(true).custom_flags(libc::O_NONBLOCK).open("/dev/net/tun")?;
    // SAFETY: all zero is a valid `ifreq`, the name is shorter than its place, and the pointer is to it.
    unsafe {
        let mut r: libc::ifreq = std::mem::zeroed();
        for (to, from) in r.ifr_name.iter_mut().zip(LINK.bytes()) {
            *to = from as _;
        }
        r.ifr_ifru.ifru_flags = (libc::IFF_TUN | libc::IFF_NO_PI | libc::IFF_VNET_HDR) as _;
        if libc::ioctl(f.as_raw_fd(), libc::TUNSETIFF as _, std::ptr::addr_of_mut!(r)) < 0 {
            return Err(io::Error::last_os_error());
        }
    }
    Ok(f.into())
}

fn our_link(r: &Route) -> Option<Interface> {
    r.links().ok()?.into_iter().find(|l| l.name == LINK)
}

/// Whatever an earlier run has left: first the program, then the interface, the rules last
fn clear(env: &Env) -> Res<()> {
    let end = Instant::now() + Duration::from_secs(10);
    loop {
        let left = programs_of(env, USER);
        let link = Route::new().ok().and_then(|r| our_link(&r).map(|l| (r, l)));
        if left.is_empty() && link.is_none() {
            break;
        }
        for p in left {
            // SAFETY: no pointers.
            unsafe { libc::kill(p as i32, libc::SIGKILL) };
        }
        if Instant::now() > end {
            return Err("What is left of Tailscale does not end. Restart the NAS.".into());
        }
        std::thread::sleep(Duration::from_millis(50));
        // It goes with the program. One that somebody has made by hand does not
        if let Some((r, l)) = link.filter(|_| Instant::now() + Duration::from_secs(7) > end) {
            let _ = r.remove(l.index);
        }
    }
    wall::close(env)
}

pub fn run(env: &Env) -> Res<String> {
    crate::job::use_background();
    let Some(_only_one) = env.try_lock("tailscale")? else { return Err("The service for Tailscale runs already.".into()) };
    let cleared = clear(env);
    let _ = fs::remove_file(env.path(SOCKET));
    let conf = conf(env);
    if !conf.on {
        // Without the word "off", the command that waits for it says that something is left
        if let Err(e) = cleared {
            std::thread::sleep(Duration::from_secs(3));
            return Err(e);
        }
        env.publish(STATUS, &obj! { "on": Json::Bool(false) }.text())?;
        // The lock is there since somebody has wanted the program, even if it is not unpacked yet
        if env.has("/run/feather/part/tailscale") || env.has("/run/feather/part-tailscale.lock") {
            // Who was just unpacking it goes on without this service, and would put it back into the memory. That takes some seconds. A download can
            // take much longer, but puts nothing there. This program waits and not "part", so nobody waits any more when it is switched on again
            let end = Instant::now() + Duration::from_secs(20);
            while matches!(env.try_lock("part-tailscale"), Ok(None)) && Instant::now() < end {
                std::thread::sleep(Duration::from_millis(200));
            }
            env.run("part", &["close", "tailscale"], SHORT);
        }
        sleep_for_ever()
    }
    let asks = UnixListener::bind(env.path(SOCKET)).map_err(|e| failed(SOCKET, &e))?;
    fs::set_permissions(env.path(SOCKET), fs::Permissions::from_mode(0o600)).map_err(|e| failed(SOCKET, &e))?;
    let mut w = Watch { env, conf, asks, said: String::new(), began: Instant::now(), loads: 0, fails: 0, saves: Budget::new(8, 15 * MINUTE), unsaved: None };
    loop {
        match w.ready() {
            Ok(server) => w.live(server),
            Err((state, text, limit)) => {
                w.say(state, &text);
                w.rest(limit);
            }
        }
    }
}

/// Why it cannot start now: the word and the sentence for the page, and when to look again
type NotYet = (&'static str, String, Duration);

struct Watch<'a> {
    env: &'a Env,
    conf: Conf,
    asks: UnixListener,
    /// What the page knows
    said: String,
    began: Instant,
    /// How often in a row the part could not be loaded, and how often the program has ended
    loads: u32,
    fails: u32,
    /// Each one is a write into the flash memory, and a program that has gone mad must not wear it out
    saves: Budget,
    /// What could not be stored yet
    unsaved: Option<Json>,
}

impl Watch<'_> {
    fn say(&mut self, state: &str, text: &str) {
        self.tell(words(state, text, &self.conf.url));
    }

    fn tell(&mut self, j: Json) {
        let t = j.text();
        if t != self.said && self.env.publish(STATUS, &t).is_ok() {
            self.said = t;
        }
    }

    /// Nothing runs. Whoever presses "try again" or wants a link does not have to wait for the end of it
    fn rest(&mut self, limit: Duration) {
        let end = Instant::now() + limit;
        while let Some(left) = end.checked_duration_since(Instant::now()).filter(|l| !l.is_zero()) {
            if !wait([self.asks.as_raw_fd()], left)[0] {
                continue;
            }
            let Some((s, what)) = self.asked() else { continue };
            if what == "out" {
                reply(s, Err("Tailscale is not connected."));
                continue;
            }
            // Somebody who is signed in to the page wants a login for this NAS: what another one has left does not count any more
            let r = match server_and(self.env, &self.conf) {
                Ok((_, Identity::Foreign)) if what == "login" => forget(self.env),
                _ => Ok(()),
            };
            reply(s, r.as_ref().map(|_| "").map_err(|e| e.as_ref()));
            return;
        }
    }

    /// One who asks for something
    fn asked(&self) -> Option<(UnixStream, String)> {
        let (mut s, _) = self.asks.accept().ok()?;
        let limit = Some(Duration::from_secs(1));
        s.set_read_timeout(limit).and_then(|()| s.set_write_timeout(limit)).ok()?;
        let (args, _) = wire::read_request(&mut s).ok()?;
        Some((s, args.into_iter().next()?))
    }

    /// Is everything there that it needs? Gets what is missing
    fn ready(&mut self) -> Result<Option<Server>, NotYet> {
        let env = self.env;
        let no = |text: &str, limit: Duration| ("failed", text.to_string(), limit);
        let (server, who) = server_and(env, &self.conf).map_err(|_| {
            no("The address of your own Tailscale server cannot be read. Switch Tailscale off and choose the server again.", 10 * MINUTE)
        })?;
        if matches!(who, Identity::Foreign) {
            return Err(no("This NAS has the Tailscale login of another NAS, which is not used here. Switch Tailscale off and on again to sign in with this one.", 10 * MINUTE));
        }
        let route = Route::new().map_err(|e| no(&format!("The NAS cannot look at its network: {e}."), MINUTE))?;
        if let Some(text) = clash(env, &route) {
            return Err(no(text, MINUTE));
        }
        // Two minutes after the start of the NAS the network has been there for one, and the clock is asked no longer than that
        let waited = self.began.elapsed().max(Duration::from_secs(env.uptime().saturating_sub(60)));
        if !clock_is_right(env, 0, waited) {
            return Err(("waiting", "The NAS does not know the right time yet. Tailscale waits for it.".into(), Duration::from_secs(3)));
        }
        self.part()?;
        Ok(server)
    }

    /// The program is in the memory afterwards. Once it is there, it needs no disks
    fn part(&mut self) -> Result<(), NotYet> {
        let env = self.env;
        let there = || env.has(&format!("{WORLD}/bin/tailscale"));
        let (mut text, mut useless) = ("The program for Tailscale could not be loaded.".to_string(), false);
        if env.is_mounted("/srv/data") {
            if !there() {
                self.say("loading", "");
            }
            for what in ["open", "get", "open"] {
                let r = env.run("part", &[what, "tailscale"], 20 * MINUTE);
                // What is in the memory was looked at when it came there. It does while the disks have none
                if what == "open" && there() {
                    break;
                }
                if let Some(r) = r.filter(|r| !r.ok()) {
                    text = r.why(&text).into();
                    if what == "get" {
                        useless = r.code == Some(3);
                        break;
                    }
                }
            }
        } else if !there() {
            let why = env.open("/srv/data").err().unwrap_or_default();
            return Err(("waiting", why.into(), Duration::from_secs(3)));
        }
        if there() {
            self.loads = 0;
            return Ok(());
        }
        // It never gives up: the owner may be far away, and this is the way to the NAS
        self.loads += 1;
        // What came was whole, but not for this system. The same one would come again, and some pay for what they load
        let limit = if useless { 60 * MINUTE } else { later(30, self.loads) };
        Err(("failed", format!("{text} The NAS tries it again by itself."), limit))
    }

    /// From the start of the program to its end, and then the time until the next one
    fn live(&mut self, server: Option<Server>) {
        let (began, mut met) = (Instant::now(), false);
        if self.fails < 2 {
            self.say("starting", "");
        }
        let end = match Run::begin(self, server) {
            Ok(mut r) => loop {
                if let Err(e) = r.step(self) {
                    met = r.met;
                    break e;
                }
            },
            Err(e) => End::Failed(e),
        };
        // Here the program is gone
        if let Err(e) = clear(self.env) {
            log!("feather-ctl: {e}");
        }
        let End::Failed(text) = end else {
            self.fails = 0;
            return;
        };
        log!("feather-ctl: {text}");
        self.fails = if met && began.elapsed() > GOOD { 1 } else { self.fails + 1 };
        // Once or twice is nothing that somebody has to know
        if self.fails < 3 { self.say("starting", "") } else { self.say("failed", &format!("{text} It starts again by itself.")) }
        self.rest(later(5, self.fails));
    }

    /// Stores who the NAS is, for good. The program goes on only after that: if it used a new key that is gone after a power cut, nobody
    /// could reach the NAS any more.
    fn save(&mut self, state: Json) -> Result<(), &'static str> {
        let text = obj! { "of": Json::str(mark(self.env)), "server": Json::str(self.conf.url.as_str()), "state": state.clone() }.text();
        if self.unsaved.is_none() && self.env.read(IDENTITY).as_deref() == Some(&text) {
            return Ok(());
        }
        self.unsaved = Some(state);
        if !self.saves.take() {
            return Err("Too many changes within a short time.");
        }
        // Not in the middle of another change
        let r = self.env.lock().and_then(|_lock| {
            self.env.write(IDENTITY, &text, 0o600, None)?;
            if ops::keep(self.env) { Ok(()) } else { Err("The NAS could not store its settings.".into()) }
        });
        feather_common::util::wipe(text);
        match r {
            Ok(()) => {
                self.unsaved = None;
                Ok(())
            }
            Err(e) => {
                log!("feather-ctl: the login of Tailscale is not stored: {e}");
                Err("The NAS could not store its settings.")
            }
        }
    }
}

fn server_and(env: &Env, c: &Conf) -> Res<(Option<Server>, Identity)> {
    let server = c.server()?;
    let who = identity(env, server.as_ref());
    Ok((server, who))
}

fn reply(mut s: UnixStream, r: Result<&str, &str>) {
    let (ok, text) = match r {
        Ok(t) => (true, t),
        Err(t) => (false, t),
    };
    let _ = wire::send_answer(&mut s, ok, text);
}

/// Why there is no program any more
enum End {
    /// Something around it has changed, so it begins anew at once
    Anew,
    Failed(Msg),
}

impl From<Msg> for End {
    fn from(e: Msg) -> End {
        End::Failed(e)
    }
}

/// The name of the NAS, as the script `name` reads it
fn host(env: &Env) -> String {
    let t = env.read("/etc/hostname").unwrap_or_default();
    let n: String = t.lines().next().unwrap_or("").chars().filter(|c| c.is_ascii_alphanumeric() || *c == '-').take(63).collect();
    if n.is_empty() { "feathernas".into() } else { n.to_ascii_lowercase() }
}

/// The program may not reach anybody at home, except this one
fn at_home(names: &[Ipv4Addr], server: Option<&Server>) -> Vec<SocketAddrV4> {
    let Some(s) = server else { return vec![] };
    let all = match s.address() {
        Some(a) => vec![a],
        None => names.iter().find_map(|n| names::ask(*n, &s.host, 2).ok().filter(|v| !v.is_empty())).unwrap_or_default(),
    };
    let mut all: Vec<_> = all.into_iter().filter(|a| a.is_private() || a.is_link_local()).map(|a| SocketAddrV4::new(a, s.port)).collect();
    all.sort();
    all.dedup();
    all
}

/// The program has a file system of its own, and looks there for the name servers
fn write_names(env: &Env, names: &[Ipv4Addr]) -> Res<()> {
    let text: String = names.iter().map(|n| format!("nameserver {n}\n")).collect();
    let _ = fs::create_dir_all(env.path(WORLD).join("etc"));
    env.write(&format!("{WORLD}/etc/resolv.conf"), &text, 0o644, None)
}

/// The program while it runs
struct Run {
    child: Child,
    line: Line,
    err: Option<ChildStderr>,
    notes: Notes,
    server: Option<Server>,
    route: Route,
    link: u32,
    address: Option<Ipv4Addr>,
    /// What it was started with, or what it was told since
    name: String,
    names: Vec<Ipv4Addr>,
    home: Vec<SocketAddrV4>,
    heard: Instant,
    ticked: Instant,
    ticks: u32,
    status: Status,
    /// It has come so far that it spoke with the server
    met: bool,
    /// Who waits for the end of signing out, and since when
    out: Option<(UnixStream, Instant)>,
}

impl Drop for Run {
    fn drop(&mut self) {
        let _ = self.child.kill();
        let _ = self.child.wait();
        // Its last words say why. The other end is closed now
        while self.err.as_mut().is_some_and(|e| wait([e.as_raw_fd()], Duration::from_millis(200))[0] && self.notes.read(e)) {}
    }
}

impl Run {
    fn begin(w: &Watch, server: Option<Server>) -> Res<Run> {
        let env = w.env;
        let odd = |e: io::Error| -> Msg {
            log!("feather-ctl: {LINK}: {e}");
            "The network device for Tailscale could not be made.".into()
        };
        let (name, names) = (host(env), names_outside(env));
        let home = at_home(&names, server.as_ref());
        write_names(env, &names)?;
        // First the wall, then the door, and somebody behind it last
        wall::open(env, &names, &home)?;
        let device = device().map_err(odd)?;
        let route = Route::new().map_err(odd)?;
        let link = our_link(&route).ok_or("The network device for Tailscale could not be made.")?.index;
        route.up(link, Some(MTU)).map_err(odd)?;
        let (ours, theirs) = UnixStream::pair().map_err(odd)?;
        let root = env.root.to_string_lossy();
        let args = ["--root", &root, "tailscale", "enter"];
        let started = env.command("feather-ctl", if root == "/" { &args[2..] } else { &args }).map(|mut c| {
            // See `enter`. Here nobody keeps the device: it goes with the program
            c.stdin(OwnedFd::from(theirs)).stdout(device).stderr(Stdio::piped()).spawn()
        });
        let mut child = started.ok_or("The program for Tailscale could not be started.")?.map_err(odd)?;
        let (err, now) = (child.stderr.take(), Instant::now());
        let mut r = Run {
            child, line: Line::new(ours).map_err(odd)?, err, notes: Notes::new(), server, route, link, address: None, name, names, home,
            heard: now, ticked: now, ticks: 0, status: Status::default(), met: false, out: None,
        };
        let state = match identity(env, r.server.as_ref()) {
            Identity::Ours(s) => s,
            _ => Json::Obj(vec![]),
        };
        r.line.start(&r.name, r.server.as_ref(), PORT, state)?;
        Ok(r)
    }

    /// Waits for the next thing that happens and does what follows from it
    fn step(&mut self, w: &mut Watch) -> Result<(), End> {
        let on = [w.asks.as_raw_fd(), self.line.socket().as_raw_fd(), self.err.as_ref().map_or(-1, |e| e.as_raw_fd())];
        let mut limit = TICK.saturating_sub(self.ticked.elapsed());
        if let Some((_, since)) = &self.out {
            limit = limit.min(OUT.saturating_sub(since.elapsed()));
        }
        let [asks, line, err] = wait(on, limit);
        if err && !self.err.as_mut().is_some_and(|e| self.notes.read(e)) {
            self.err = None;
        }
        if line {
            for said in self.line.read(self.server.as_ref())? {
                self.said(w, said)?;
            }
        }
        if asks {
            self.asked(w)?;
        }
        if let Some((s, _)) = self.out.take_if(|(_, since)| since.elapsed() >= OUT) {
            reply(s, Err("The server of Tailscale does not answer."));
        }
        if self.ticked.elapsed() >= TICK { self.tick(w) } else { Ok(()) }
    }

    fn said(&mut self, w: &mut Watch, said: Said) -> Result<(), End> {
        match said {
            Said::Store(n, state) => {
                let r = w.save(state);
                self.line.stored(n, r.err())?;
                self.tell(w);
            }
            Said::Status(s) => {
                // Nobody has asked for an end. After a while without another word it has to begin anew
                if !s.stopped {
                    self.heard = Instant::now();
                }
                if let Some(a) = s.address.filter(|a| s.state == "connected" && self.address != Some(*a)) {
                    self.connect(w.env, a)?;
                }
                self.met |= s.state != "starting";
                self.status = *s;
                self.tell(w);
            }
            Said::Out(problem) => {
                if let Some((s, _)) = self.out.take() {
                    reply(s, problem.as_deref().map_or(Ok(""), Err));
                }
            }
        }
        Ok(())
    }

    /// From now on others reach the NAS at this address. The firewall first
    fn connect(&mut self, env: &Env, a: Ipv4Addr) -> Res<()> {
        wall::us(env, a)?;
        let r = self.route.set_address(self.link, a).and_then(|()| self.route.route(Ipv4Addr::new(100, 64, 0, 0), 10, Some(self.link)));
        r.map_err(|e| {
            log!("feather-ctl: {LINK}: {e}");
            "The NAS could not use its address in the tailnet."
        })?;
        self.address = Some(a);
        Ok(())
    }

    fn tell(&self, w: &mut Watch) {
        if self.status.state.is_empty() {
            return;
        }
        let s = &self.status;
        let text = if w.unsaved.is_some() { "The NAS could not store its login for Tailscale. After a restart you may have to sign in again." } else { &s.problem };
        let address = s.address.map_or(String::new(), |a| a.to_string());
        let j = obj! {
            "on": Json::Bool(true), "state": Json::str(s.state), "text": Json::str(text), "url": Json::str(s.url.as_str()), "address": Json::Str(address),
            "name": Json::str(s.name.as_str()), "account": Json::str(s.account.as_str()), "expires": Json::num(s.expires), "online": Json::Bool(s.online),
            "server": Json::str(w.conf.url.as_str()),
        };
        w.tell(j);
    }

    fn asked(&mut self, w: &Watch) -> Res<()> {
        let Some((s, what)) = w.asked() else { return Ok(()) };
        match what.as_str() {
            "login" => {
                self.line.ask("login")?;
                reply(s, Ok(""));
            }
            "out" => {
                self.line.ask("logout")?;
                self.out = Some((s, Instant::now()));
            }
            "again" => reply(s, Ok("")),
            _ => reply(s, Err("The service for Tailscale does not know that.")),
        }
        Ok(())
    }

    /// Has something around us changed?
    fn tick(&mut self, w: &mut Watch) -> Result<(), End> {
        let env = w.env;
        self.ticked = Instant::now();
        self.ticks += 1;
        if !matches!(self.child.try_wait(), Ok(None)) {
            return Err(End::Failed("The program for Tailscale has ended.".into()));
        }
        if self.heard.elapsed() > SILENT {
            return Err(End::Failed("The program for Tailscale did not answer any more.".into()));
        }
        // It hears its name only when it starts. And whatever has changed about the network, `ready` says what it means
        if host(env) != self.name || clash(env, &self.route).is_some() {
            return Err(End::Anew);
        }
        let names = names_outside(env);
        if names != self.names {
            write_names(env, &names)?;
            wall::names(env, &names)?;
            self.names = names;
        }
        // Once a minute, and where the server is every five minutes
        if self.ticks % 6 == 0 {
            if our_link(&self.route).is_none_or(|l| l.index != self.link) {
                return Err(End::Failed("The network device of Tailscale was gone.".into()));
            }
            if !wall::holds(env) {
                log!("feather-ctl: the firewall rules for Tailscale were gone, they are made again");
                wall::open(env, &self.names, &self.home)?;
                if let Some(a) = self.address {
                    wall::us(env, a)?;
                }
            }
            if let Some(state) = w.unsaved.clone() {
                let _ = w.save(state);
                self.tell(w);
            }
        }
        if self.ticks % 30 == 0 && self.server.as_ref().is_some_and(|s| s.address().is_none()) {
            let home = at_home(&self.names, self.server.as_ref());
            // No answer says nothing
            if !home.is_empty() && home != self.home {
                wall::server(env, &home)?;
                self.home = home;
            }
        }
        Ok(())
    }
}

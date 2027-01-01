//! What the page can ask, and every check that comes before an answer.
//!
//! | Request | Needs | Does |
//! |---|---|---|
//! | `GET /` | | the page |
//! | `GET /api/hello` | | first start, setup or ready; signed in or not |
//! | `POST /api/button` | same origin | waits for the button on the front, or stops waiting (first start only) |
//! | `POST /api/claim` | same origin | creates the login (first start only) |
//! | `POST /api/login` | same origin | signs in |
//! | `GET /api/live`, `/api/state` | session | numbers and settings |
//! | `POST /api/do`, `/api/logout` | same origin, session, token | one change |
//! | `POST /api/files`, `/api/put` | same origin, session, token | files in the shared folders, see `files.rs` |
//! | `GET /get/ID` | session | a download that was prepared with `/api/files` |
//! | `/api/downloads`, `/api/torrent` | the same | torrents, see `downloads.rs` |
//!
//! Who is let in at all, at home and through Tailscale: `let_in` in `auth.rs`.

use crate::auth::{self, Button, Claim, Sessions, Throttle};
#[cfg(any(test, not(target_arch = "arm")))]
use crate::demo::Demo;
use crate::files::{Kept, Store};
use crate::downloads;
use crate::http::{form, Conn, Method, Request, Response, FILES, PUT, TORRENT};
use crate::past::{Past, STEP};
use crate::sys::Sys;
use crate::tailscale::Tailnet;
use crate::{os, page};
use feather_common::cmd::{Cmd, Tailscale};
use feather_common::json::Json;
use feather_common::settings::{self, Settings};
use feather_common::util::{now, read_small, wipe};
use feather_common::{names, obj, password, Res};
use std::net::{IpAddr, Ipv4Addr, UdpSocket};
use std::sync::atomic::{AtomicBool, Ordering::Relaxed};
use std::sync::{Mutex, MutexGuard};
use std::time::{Duration, Instant};

/// How long a press of the button on the front counts, as in feather-ctl
const PRESS_SECONDS: u64 = 300;
/// Whoever is in the tailnet shall not become the owner of a NAS that has none, for example after its login was deleted
const AT_HOME: &str = "This NAS has no owner. Make the login at home, that is not possible through Tailscale.";

pub enum Source {
    System(Sys),
    #[cfg(any(test, not(target_arch = "arm")))]
    Demo(Box<Demo>),
}

pub struct App {
    source: Source,
    set: Settings,
    start: Instant,
    past: Mutex<Past>,
    sessions: Mutex<Sessions>,
    throttle: Mutex<Throttle>,
    claim: Mutex<Claim>,
    /// Checking a password takes all of the processor and 32 MB, so only one at a time
    checking: Mutex<()>,
    keeping: AtomicBool,
    /// Downloads that were prepared, and deletions that can be taken back
    pub kept: Kept,
}

fn lock<T>(m: &Mutex<T>) -> MutexGuard<'_, T> {
    m.lock().unwrap_or_else(|e| e.into_inner())
}

fn say(status: u16, text: &str) -> Response {
    Response::json(status, obj! { "ok": Json::Bool(status == 200), "text": Json::str(text) }.text())
}

fn wait(seconds: u64) -> Response {
    let s = if seconds == 1 { "1 second".to_string() } else { format!("{seconds} seconds") };
    let mut r = say(429, &format!("Too many wrong tries. Wait {s}."));
    r.headers = format!("Retry-After: {seconds}\r\n");
    r
}

/// The fields of a form, each at most once and no others.
fn fields<const N: usize>(body: &[u8], names: [&str; N]) -> Option<[String; N]> {
    let f = form(body)?;
    let mut out = [const { String::new() }; N];
    let mut seen = [false; N];
    for (k, v) in f {
        let i = names.iter().position(|n| *n == k)?;
        if std::mem::replace(&mut seen[i], true) {
            return None;
        }
        out[i] = v;
    }
    Some(out)
}

impl App {
    pub fn new(source: Source, set: Settings) -> App {
        App {
            source,
            set,
            start: Instant::now(),
            past: Default::default(),
            sessions: Default::default(),
            throttle: Default::default(),
            claim: Default::default(),
            checking: Default::default(),
            keeping: Default::default(),
            kept: Default::default(),
        }
    }

    pub fn store(&self) -> Option<&dyn Store> {
        match &self.source {
            #[cfg(target_os = "linux")]
            Source::System(s) => Some(&s.files),
            #[cfg(not(target_os = "linux"))]
            Source::System(_) => None,
            #[cfg(any(test, not(target_arch = "arm")))]
            Source::Demo(d) => Some(&d.files),
        }
    }

    // --- Downloads, see downloads.rs ---------------------------------------------------------------

    pub fn loads(&self) -> Option<&dyn crate::downloads::Loads> {
        match &self.source {
            #[cfg(target_os = "linux")]
            Source::System(s) => Some(&s.loads),
            #[cfg(not(target_os = "linux"))]
            Source::System(_) => None,
            #[cfg(any(test, not(target_arch = "arm")))]
            Source::Demo(d) => Some(&d.loads),
        }
    }

    #[cfg(target_os = "linux")]
    pub fn system(&self) -> Option<&Sys> {
        #[allow(irrefutable_let_patterns)]
        if let Source::System(s) = &self.source { Some(s) } else { None }
    }

    /// Who the login of the page belongs to
    pub fn me(&self) -> String {
        self.conf().get("owner").as_str().unwrap_or("").to_string()
    }

    // --- Tailscale, see tailscale.rs ---------------------------------------------------------------

    fn tailnet(&self) -> Option<Tailnet> {
        match &self.source {
            Source::System(s) => Tailnet::read(&s.root.join("run/feather/tailscale.json")),
            #[cfg(any(test, not(target_arch = "arm")))]
            Source::Demo(d) => Tailnet::parse(&d.tailnet()),
        }
    }

    pub fn lets_in(&self, ip: IpAddr, local: IpAddr) -> bool {
        auth::let_in(ip, local, || self.tailnet().filter(|t| t.on)?.address)
    }

    /// Whether this visitor has come through it
    fn from_far(&self, local: IpAddr) -> bool {
        match &self.source {
            Source::System(_) => auth::through_tailnet(local),
            #[cfg(any(test, not(target_arch = "arm")))]
            Source::Demo(d) => auth::through_tailnet(local) || d.far(),
        }
    }

    /// The address at home, for somebody who has come another way: the one from which the NAS would speak to the internet. Nothing is
    /// sent for that. Without a router it is the fixed one, if there is one
    fn at_home(&self, conf: &Json) -> String {
        let asks = || -> Option<IpAddr> {
            let s = UdpSocket::bind("0.0.0.0:0").ok()?;
            s.connect("192.0.2.1:9").ok()?;
            Some(s.local_addr().ok()?.ip()).filter(|a| auth::from_home(*a) && !a.is_loopback())
        };
        let fixed = || conf.get("network").items().first()?.as_str()?.split('/').next().map(str::to_string);
        if self.is_demo() {
            return "192.168.1.20".into();
        }
        asks().map(|a| a.to_string()).or_else(fixed).unwrap_or_default()
    }

    // --- Where data comes from -------------------------------------------------------------------

    fn live(&self) -> Json {
        let ms = self.start.elapsed().as_millis();
        match &self.source {
            Source::System(s) => s.live(ms),
            #[cfg(any(test, not(target_arch = "arm")))]
            Source::Demo(d) => d.live(ms),
        }
    }

    /// Writes down the numbers for the graphs, for as long as this program lives. See `past.rs`
    pub fn keep_the_past(&self) {
        #[allow(irrefutable_let_patterns)]
        let Source::System(s) = &self.source else { return };
        let ms = || self.start.elapsed().as_millis() as u64;
        loop {
            let raw = s.numbers();
            lock(&self.past).note(ms(), raw);
            // A moment after the full step, so that none is left out
            std::thread::sleep(Duration::from_millis(STEP - ms() % STEP + 5));
        }
    }

    fn past(&self, day: bool) -> Json {
        match &self.source {
            Source::System(_) => lock(&self.past).json(self.start.elapsed().as_millis() as u64, day),
            #[cfg(any(test, not(target_arch = "arm")))]
            Source::Demo(d) => d.past(day),
        }
    }

    fn state(&self) -> Json {
        match &self.source {
            Source::System(s) => s.state(),
            #[cfg(any(test, not(target_arch = "arm")))]
            Source::Demo(d) => d.state(),
        }
    }

    #[cfg(any(test, not(target_arch = "arm")))]
    pub fn demo_vpn(&self) -> Option<(&'static str, Json)> {
        match &self.source {
            Source::Demo(d) => d.vpn(),
            Source::System(_) => None,
        }
    }

    fn conf(&self) -> Json {
        match &self.source {
            Source::System(s) => s.json("state"),
            #[cfg(any(test, not(target_arch = "arm")))]
            Source::Demo(d) => d.state().get("conf").clone(),
        }
    }

    pub fn run(&self, cmd: &Cmd, stdin: &str) -> Res<String> {
        match &self.source {
            Source::System(s) => os::ask(&s.root, cmd, stdin),
            #[cfg(any(test, not(target_arch = "arm")))]
            Source::Demo(d) => d.run(cmd, stdin),
        }
    }

    fn stored_login(&self) -> Option<String> {
        match &self.source {
            Source::System(s) => read_small(&s.root.join("etc/feather/admin"), 1024).ok(),
            #[cfg(any(test, not(target_arch = "arm")))]
            Source::Demo(d) => d.stored_login(),
        }
    }

    fn pressed(&self) -> Option<u64> {
        match &self.source {
            Source::System(s) => s.pressed(PRESS_SECONDS),
            #[cfg(any(test, not(target_arch = "arm")))]
            Source::Demo(d) => d.pressed(),
        }
    }

    fn is_demo(&self) -> bool {
        match self.source {
            Source::System(_) => false,
            #[cfg(any(test, not(target_arch = "arm")))]
            Source::Demo(_) => true,
        }
    }

    /// Also counts as a use of the session
    pub fn is_signed_in(&self, r: &Request) -> bool {
        lock(&self.sessions).find(r.cookie.as_deref(), Instant::now()).is_some()
    }

    // --- Requests --------------------------------------------------------------------------------

    /// The answer, and whether it went to somebody who is signed in. An upload is read from `conn`.
    pub fn answer(&self, r: &Request, ip: IpAddr, local: IpAddr, conn: Option<&mut Conn>) -> (Response, bool) {
        let conf = self.conf();
        let me = conf.get("owner").as_str().unwrap_or("");
        // While the NAS starts, only its own file knows the name. Who opens the page by name shall see that it starts
        let early = if conf == Json::Null { self.system().map(|s| s.read("etc/hostname").trim().to_ascii_lowercase()) } else { None };
        let name = early.as_deref().or(conf.get("name").as_str()).unwrap_or("");
        let far = self.from_far(local);
        // Once more: a connection can be older than what was switched off
        if !self.lets_in(ip, local) {
            return (Response::text(403, "Tailscale is off. Open this page at home.\n"), false);
        }
        let its = if far { self.tailnet().map(|t| t.name) } else { None };
        if !auth::good_host(&r.host, name, its.as_deref().unwrap_or(""), &self.set) {
            let t = "Open this page with the name or the address of the NAS.\n";
            return (Response::text(421, t), false);
        }
        let get = matches!(r.method, Some(Method::Get | Method::Head));
        if get && r.path == "/" {
            return (page::answer(r, conf.get("look").as_str()), false);
        }
        if let Some(a) = if get { page::second(r) } else { None } {
            return (a, false);
        }
        // Newer browsers say where a request comes from
        if r.fetch_site.as_deref().is_some_and(|s| s != "same-origin") {
            return (say(403, "This request came from another page."), false);
        }
        if !get && r.origin.as_deref() != Some(&format!("http://{}", r.host)) {
            return (say(403, "This request came from another page."), false);
        }
        let token = lock(&self.sessions).find(r.cookie.as_deref(), Instant::now());
        let signed_in = token.is_some();
        let a = match (r.path.as_str(), get, token) {
            ("/api/hello", true, token) => Response::json(200, self.hello(&conf, token.as_deref(), local)),
            ("/api/button" | "/api/claim", false, _) if far => say(403, AT_HOME),
            ("/api/button", false, _) => self.button(r, ip, &conf),
            ("/api/claim", false, _) => self.first_login(r, ip, local, &conf),
            ("/api/login", false, _) => self.login(r, ip, local, &conf),
            ("/api/live" | "/api/past" | "/api/past/day" | "/api/state" | "/api/do" | "/api/logout" | FILES | PUT | TORRENT | downloads::GET, _, None) => say(401, "Sign in first."),
            ("/api/live", true, _) => {
                self.keep_address(&conf, local);
                let mut live = self.live();
                // For the menu: how many downloads are loading
                if let (Json::Obj(o), Some(n)) = (&mut live, self.loads().and_then(|l| l.loading())) {
                    o.push(("loading".into(), Json::num(n)));
                }
                if let (Json::Obj(o), Some(t)) = (&mut live, self.tailnet()) {
                    let number = r.host.split(':').next().is_some_and(|h| h.parse::<Ipv4Addr>().is_ok());
                    o.push(("tailscale".into(), t.json(now(), far.then(|| (number, self.at_home(&conf))))));
                }
                Response::json(200, live.text())
            }
            ("/api/past", true, _) => Response::json(200, self.past(false).text()),
            ("/api/past/day", true, _) => Response::json(200, self.past(true).text()),
            ("/api/state", true, _) => {
                let mut state = self.state();
                // Else the page has no "Downloads" in its menu, and does not ask for any
                if let (Json::Obj(o), true) = (&mut state, self.loads().is_some_and(|l| l.there())) {
                    o.push(("downloads".into(), Json::Bool(true)));
                }
                Response::json(200, state.text())
            }
            ("/api/do" | "/api/logout" | FILES | PUT | TORRENT | downloads::GET, false, Some(t)) if !auth::good_token(r.token.as_deref(), &t) => {
                say(403, "This page is out of date. Load it again.")
            }
            (FILES, false, _) => self.files(me, ip, &r.body),
            (PUT, false, _) => {
                let a = conn.map_or_else(|| say(400, "Load the page again."), |c| self.upload(me, ip, r, c));
                self.is_signed_in(r);
                a
            }
            (p, true, Some(_)) if p.starts_with("/get/") => self.download(me, ip, &p[5..], r),
            ("/api/do", false, _) => self.change(r, ip, far),
            // Downloads
            (downloads::GET, true, _) => self.downloads(),
            (downloads::GET, false, _) => self.change_downloads(me, &r.body),
            (TORRENT, false, _) => conn.map_or_else(|| say(400, "Load the page again."), |c| self.torrent_file(me, r, c)),

            ("/api/logout", false, _) => {
                lock(&self.sessions).close(r.cookie.as_deref());
                let mut a = say(200, "");
                a.headers = cookie(auth::COOKIE, "", 0);
                a
            }
            _ => say(404, "There is nothing here."),
        };
        (a, signed_in)
    }

    fn hello(&self, conf: &Json, token: Option<&str>, local: IpAddr) -> String {
        let owner = conf.get("owner").as_str();
        let ready = conf.get("ready").as_bool() == Some(true);
        let phase = match (owner, ready) {
            // The helper has not written its file yet
            _ if conf == &Json::Null => "starting",
            (None, _) => "claim",
            (_, false) => "setup",
            _ => "ready",
        };
        let first = match &self.source {
            Source::System(s) => s.first_start(),
            #[cfg(any(test, not(target_arch = "arm")))]
            Source::Demo(d) => d.first_start(),
        };
        let lost = match &self.source {
            Source::System(s) => s.lost(),
            #[cfg(any(test, not(target_arch = "arm")))]
            Source::Demo(d) => d.lost(),
        };
        let far = self.from_far(local);
        let first_words = match phase {
            "claim" if far => AT_HOME,
            _ if lost => "The settings of this NAS cannot be read. Your files are still on the disks, and nothing is erased.",
            _ => "",
        };
        obj! {
            "ok": Json::Bool(true),
            "phase": Json::str(phase),
            // The page can say that there are 15 minutes for the button
            "first_start": Json::Bool(first),
            // What to know before one makes a login. This is no new NAS: its settings cannot be read, but the files are still there. The words
            // are here, the page has no room left
            "lost": Json::str(first_words),
            "name": Json::str(conf.get("name").as_str().unwrap_or("")),
            "look": Json::str(settings::look(conf.get("look").as_str())),
            // Where it is at home, also if somebody has come through Tailscale. Strangers there do not hear it
            "address": Json::Str(if far && token.is_some() { self.at_home(conf) } else { local.to_string() }),
            "demo": Json::Bool(self.is_demo()),
            "user": token.and(owner).map_or(Json::Null, Json::str),
            "token": Json::opt_str(token),
        }
        .text()
    }

    /// Opened at the new fixed address: it works, so it may stay.
    fn keep_address(&self, conf: &Json, local: IpAddr) {
        #[allow(irrefutable_let_patterns)]
        let Source::System(s) = &self.source else { return };
        let fixed = conf.get("network").items().first().and_then(|a| a.as_str()?.split('/').next()?.parse().ok());
        if fixed == Some(local) && s.trial() && !self.keeping.swap(true, Relaxed) {
            let _ = self.run(&Cmd::NetworkKeep, "");
            self.keeping.store(false, Relaxed);
        }
    }

    /// The owner has reached this system from the network: a very first start may stay. An open page alone does not
    /// count, because routers and PCs open port 80 by themselves. See "The very first start" in rootfs/INTERFACES.md.
    fn keep_start(&self, ip: IpAddr) {
        #[allow(irrefutable_let_patterns)]
        let Source::System(s) = &self.source else { return };
        if !ip.is_loopback() && s.unconfirmed() {
            let _ = self.run(&Cmd::StartKeep, "");
        }
    }

    fn button(&self, r: &Request, ip: IpAddr, conf: &Json) -> Response {
        if conf.get("owner") != &Json::Null {
            return say(403, "This NAS already has an owner. Sign in.");
        }
        let Some([id, bye]) = fields(&r.body, ["id", "bye"]) else { return say(400, "Load the page again.") };
        if !bye.is_empty() {
            lock(&self.claim).leave(&id, ip);
            return say(200, "");
        }
        let id = Some(id).filter(|i| !i.is_empty());
        let answer = lock(&self.claim).poll(id.as_deref(), ip, self.pressed(), Instant::now());
        match answer {
            Err(_) => say(500, "The NAS has a problem. Restart it."),
            Ok((id, b)) => {
                if matches!(b, Button::Yours) {
                    self.keep_start(ip);
                }
                let b = match b {
                    Button::Waiting => "waiting",
                    Button::Yours => "yours",
                    Button::Crowded => "crowded",
                };
                Response::json(200, obj! { "ok": Json::Bool(true), "id": Json::Str(id), "button": Json::str(b) }.text())
            }
        }
    }

    fn first_login(&self, r: &Request, ip: IpAddr, local: IpAddr, conf: &Json) -> Response {
        if conf.get("owner") != &Json::Null {
            return say(403, "This NAS already has an owner. Sign in.");
        }
        let Some([name, password, code, id]) = fields(&r.body, ["name", "password", "code", "id"]) else {
            return say(400, "Load the page again.");
        };
        if let Err(e) = names::user(&name).and_then(|_| names::admin_password(&password)) {
            return say(400, &e);
        }
        // The button cannot be guessed. So only the code has to wait, and strangers who try codes cannot hold
        // up the person who has pressed it
        let proof = if code.is_empty() {
            let b = lock(&self.claim).poll(Some(&id), ip, self.pressed(), Instant::now());
            if !matches!(b, Ok((_, Button::Yours))) {
                return say(403, "Press the button on the front of the NAS, or type the setup code.");
            }
            "button".to_string()
        } else {
            if let Err(s) = lock(&self.throttle).check(ip, false, Instant::now()) {
                return wait(s);
            }
            match names::setup_code(&code) {
                Some(c) => c,
                None => return say(400, "A setup code has 16 letters and numbers."),
            }
        };
        let stdin = format!("{proof}\n{password}\n");
        wipe(password);
        let done = self.run(&Cmd::AdminSetup { name }, &stdin);
        wipe(stdin);
        match done {
            Err(e) => {
                lock(&self.throttle).wrong(ip, false, Instant::now());
                say(400, &e)
            }
            Ok(_) => {
                feather_common::log!("featherd: this NAS now belongs to somebody at {ip}");
                self.welcome(ip, local)
            }
        }
    }

    fn login(&self, r: &Request, ip: IpAddr, local: IpAddr, conf: &Json) -> Response {
        let Some([name, password]) = fields(&r.body, ["name", "password"]) else {
            return say(400, "Load the page again.");
        };
        // The page may have been open during a restart, and its owner is faster than the NAS
        if conf == &Json::Null {
            return say(503, "The NAS is still starting. Try again in a moment.");
        }
        let stored = self.stored_login().unwrap_or_default();
        let known = auth::is_known(r.cookie.as_deref(), password::mark(&stored).as_deref());
        // Refuse before any hard work, so that nobody can keep the processor busy with wrong tries
        if let Err(s) = lock(&self.throttle).check(ip, known, Instant::now()) {
            return wait(s);
        }
        let Ok(_one) = self.checking.try_lock() else {
            return say(429, "Somebody else is signing in right now. Try again.");
        };
        let (owner, hash) = stored.split_once(':').unwrap_or(("", ""));
        if owner.is_empty() || conf.get("owner") == &Json::Null {
            return say(400, "This NAS is not set up yet. Load the page again.");
        }
        // Also with a wrong name, so that the time does not tell whether the name was right
        let ok = password::check(&password, hash);
        wipe(password);
        match ok {
            None => say(500, "The stored password is damaged. On the NAS, run: feather-ctl admin reset"),
            Some(true) if name.trim().to_ascii_lowercase() == owner => self.welcome(ip, local),
            Some(_) => {
                lock(&self.throttle).wrong(ip, known, Instant::now());
                feather_common::log!("featherd: wrong password from {ip}");
                say(403, "Name or password is wrong.")
            }
        }
    }

    fn welcome(&self, ip: IpAddr, local: IpAddr) -> Response {
        self.keep_start(ip);
        lock(&self.throttle).right(ip);
        match lock(&self.sessions).open(Instant::now()) {
            Err(_) => say(500, "The NAS has a problem. Restart it."),
            Ok((id, token)) => {
                let mut a = Response::json(200, self.hello(&self.conf(), Some(&token), local));
                a.headers = cookie(auth::COOKIE, &id, 12 * 3600) + &self.remember();
                a
            }
        }
    }

    /// Marks this browser as one that knows the current password.
    fn remember(&self) -> String {
        let mark = self.stored_login().and_then(|s| password::mark(&s));
        mark.map_or(String::new(), |m| cookie(auth::KNOWN, &m, 400 * 86400))
    }

    fn change(&self, r: &Request, ip: IpAddr, far: bool) -> Response {
        let Some(f) = form(&r.body) else { return say(400, "Load the page again.") };
        let mut args = vec![];
        let mut secrets = String::new();
        for (k, v) in f {
            match k.as_str() {
                "a" => args.push(v),
                // A line break would turn one secret into two
                "s" if !v.contains('\n') => {
                    secrets.push_str(&v);
                    secrets.push('\n');
                    wipe(v);
                }
                _ => return say(400, "Load the page again."),
            }
        }
        let args: Vec<&str> = args.iter().map(String::as_str).collect();
        let cmd = match Cmd::parse(&args) {
            Ok(Cmd::AdminSetup { .. }) => return say(403, "This NAS already has an owner."),
            // Here a yes always belongs to a question, see `bin empty sure`. Only a page from before an update sends this
            Ok(Cmd::ShareEmptyBin { sure: true, .. }) => return say(400, "Load the page again."),
            // The others are only for the page program itself, see nas_downloads.rs
            Ok(Cmd::Torrents(d)) if !d.for_the_page() => return say(403, "This is not for the page."),
            // Only for the command line
            Ok(Cmd::Tailscale(Tailscale::Server { .. })) => return say(403, "This is not for the page."),
            // Somebody has to open the page at the new one within two minutes, and nobody can do that from far away
            Ok(Cmd::Network { .. }) if far => return say(400, "The address can only be changed at home, not through Tailscale."),
            Ok(c) => c,
            Err(e) => return say(400, &e),
        };
        // These check the password of the page once more
        let guess = matches!(cmd, Cmd::AdminPasswd | Cmd::DisksCreate { .. });
        // A new password that cannot be used says nothing about the current one, so it is no wrong try
        if cmd == Cmd::AdminPasswd {
            if let Err(e) = secrets.lines().nth(1).map_or(Ok(""), names::admin_password) {
                let a = say(400, &e);
                wipe(secrets);
                return a;
            }
        }
        if guess {
            if let Err(s) = lock(&self.throttle).check(ip, true, Instant::now()) {
                return wait(s);
            }
        }
        let done = self.run(&cmd, &secrets);
        wipe(secrets);
        match done {
            Ok(t) => {
                let mut a = say(200, &t);
                if cmd == Cmd::AdminPasswd {
                    lock(&self.sessions).close_others(r.cookie.as_deref());
                    a.headers = self.remember();
                }
                a
            }
            Err(e) => {
                if guess {
                    lock(&self.throttle).wrong(ip, true, Instant::now());
                }
                say(400, &e)
            }
        }
    }
}

fn cookie(name: &str, value: &str, age: u32) -> String {
    format!("Set-Cookie: {name}={value}; Path=/; Max-Age={age}; HttpOnly; SameSite=Strict\r\n")
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::demo;

    struct Browser {
        app: App,
        cookie: Option<String>,
        token: Option<String>,
        ip: IpAddr,
    }

    impl Browser {
        fn new(kind: &str) -> Browser {
            let app = App::new(Source::Demo(Demo::new(kind).into()), Settings::default());
            Browser { app, cookie: None, token: None, ip: [192, 168, 1, 7].into() }
        }

        fn request(&self, method: Method, path: &str, body: &str) -> Request {
            let post = method == Method::Post;
            Request {
                method: Some(method),
                path: path.into(),
                host: "192.168.1.5".into(),
                origin: post.then(|| "http://192.168.1.5".to_string()),
                cookie: self.cookie.clone(),
                token: self.token.clone().filter(|_| post),
                body: body.as_bytes().to_vec(),
                ..Default::default()
            }
        }

        fn send(&self, r: Request) -> (u16, Json, String) {
            let (a, _) = self.app.answer(&r, self.ip, [192, 168, 1, 5].into(), None);
            let j = Json::parse(std::str::from_utf8(&a.body).unwrap_or("")).unwrap_or(Json::Null);
            (a.status, j, a.headers)
        }

        fn get(&self, path: &str) -> (u16, Json) {
            let (s, j, _) = self.send(self.request(Method::Get, path, ""));
            (s, j)
        }

        fn post(&self, path: &str, body: &str) -> (u16, Json) {
            let (s, j, _) = self.send(self.request(Method::Post, path, body));
            (s, j)
        }

        fn sign_in(&mut self) {
            let body = format!("name={}&password={}", demo::NAME, demo::PASSWORD);
            let (s, j, h) = self.send(self.request(Method::Post, "/api/login", &body));
            assert_eq!(s, 200, "{j:?}");
            assert!(h.contains("HttpOnly") && h.contains("SameSite=Strict"));
            self.cookie = Some(h["Set-Cookie: ".len()..].split(';').next().unwrap().to_string());
            self.token = j.get("token").as_str().map(str::to_string);
        }
    }

    /// Somebody in the tailnet, and the NAS there
    const FAR: [u8; 4] = [100, 101, 1, 1];
    const THERE: [u8; 4] = [100, 100, 1, 2];

    fn from_afar(b: &Browser, method: Method, path: &str, body: &str, host: &str) -> (u16, Json, String) {
        let origin = (method == Method::Post).then(|| format!("http://{host}"));
        let r = Request { host: host.into(), origin, ..b.request(method, path, body) };
        let (a, _) = b.app.answer(&r, FAR.into(), THERE.into(), None);
        (a.status, Json::parse(std::str::from_utf8(&a.body).unwrap_or("")).unwrap_or(Json::Null), a.headers)
    }

    #[test]
    fn who_comes_through_tailscale() {
        let (far, there): (IpAddr, IpAddr) = (FAR.into(), THERE.into());
        for (kind, on) in [("", false), ("tailscale-login", false), ("tailscale-failed", false), ("tailscale-connected", true)] {
            let b = Browser::new(kind);
            assert_eq!(b.app.lets_in(far, there), on, "{kind}");
            assert!(!b.app.lets_in(far, [100, 100, 1, 3].into()) && !b.app.lets_in(far, [192, 168, 1, 5].into()) && !b.app.lets_in(b.ip, there));
            assert!(b.app.lets_in(b.ip, [192, 168, 1, 5].into()));
            // Also if the connection is older
            assert_eq!(from_afar(&b, Method::Get, "/", "", "100.100.1.2").0, if on { 200 } else { 403 }, "{kind}");
        }
        let mut b = Browser::new("tailscale-connected");
        for (host, status) in [("100.100.1.2", 200), ("nas.tail1234.ts.net", 200), ("nas", 200), ("nas.tail1235.ts.net", 421), ("evil.com", 421)] {
            assert_eq!(from_afar(&b, Method::Get, "/", "", host).0, status, "{host}");
        }
        // At home that name is none of the NAS
        assert_eq!(b.send(Request { host: "nas.tail1234.ts.net".into(), ..b.request(Method::Get, "/", "") }).0, 421);
        // Whoever is not signed in hears nothing about it, neither the link nor where the NAS is at home
        assert_eq!(from_afar(&b, Method::Get, "/api/live", "", "nas").0, 401);
        let hello = |b: &Browser| from_afar(b, Method::Get, "/api/hello", "", "nas").1;
        assert!(hello(&b).get("tailscale") == &Json::Null && hello(&b).get("address").as_str() == Some("100.100.1.2"));
        b.sign_in();
        assert_eq!(hello(&b).get("address").as_str(), Some("192.168.1.20"));
        let here = |host: &str| {
            let (_, j, _) = from_afar(&b, Method::Get, "/api/live", "", host);
            (j.get("tailscale").get("here").as_str().unwrap().to_string(), j.get("tailscale").get("home").as_str().unwrap().to_string())
        };
        assert_eq!(here("nas"), ("nas.tail1234.ts.net".into(), "192.168.1.20".into()));
        assert_eq!(here("100.100.1.2:80").0, "100.100.1.2");
        let live = b.get("/api/live").1;
        assert_eq!((live.get("tailscale").get("here").as_str(), live.get("tailscale").get("home").as_str()), (Some(""), Some("")));
        // What only works at home, or only on the command line
        let (s, j, _) = from_afar(&b, Method::Post, "/api/do", "a=network&a=auto", "nas");
        assert!(s == 400 && j.get("text").as_str().unwrap().contains("at home"), "{s} {j:?}");
        assert_eq!(b.post("/api/do", "a=tailscale&a=server&a=https%3A%2F%2Fvpn.example.com").0, 403);
        // Switched off: from then on nobody is let in there, and at home all is as before
        assert_eq!(from_afar(&b, Method::Post, "/api/do", "a=tailscale&a=off", "nas").0, 200);
        assert_eq!(from_afar(&b, Method::Get, "/api/live", "", "100.100.1.2").0, 403);
        assert!(!b.app.lets_in(far, there));
        assert_eq!(b.get("/api/live").1.get("tailscale").get("says").as_str(), Some("Off"));
    }

    #[test]
    fn no_first_setup_through_tailscale() {
        for kind in ["first", "setup", "lost"] {
            let b = Browser::new(kind);
            let Source::Demo(d) = &b.app.source else { unreachable!() };
            d.connect();
            let (_, hello, _) = from_afar(&b, Method::Get, "/api/hello", "", "nas");
            assert_eq!((hello.get("phase").as_str(), hello.get("lost").as_str()), (Some("claim"), Some(AT_HOME)), "{kind}");
            for (path, body) in [("/api/button", "id="), ("/api/claim", "code=&name=eve&password=long-enough-7"), ("/api/claim", "")] {
                let (s, j, h) = from_afar(&b, Method::Post, path, body, "nas");
                assert_eq!((s, j.get("text").as_str(), h.contains("Set-Cookie")), (403, Some(AT_HOME), false), "{kind} {path}");
            }
            assert_ne!(b.get("/api/hello").1.get("lost").as_str(), Some(AT_HOME), "at home it is as before");
            assert_ne!(b.post("/api/button", "id=").0, 403, "{kind}");
        }
    }

    #[test]
    fn nothing_without_signing_in() {
        let mut b = Browser::new("");
        assert_eq!(b.get("/").0, 200);
        let (s, hello) = b.get("/api/hello");
        assert_eq!((s, hello.get("phase").as_str()), (200, Some("ready")));
        assert_eq!((hello.get("token"), hello.get("user")), (&Json::Null, &Json::Null));
        for p in ["/api/live", "/api/state", "/api/past", "/api/past/day"] {
            assert_eq!(b.get(p).0, 401);
        }
        for p in ["/api/do", "/api/logout"] {
            assert_eq!(b.post(p, "a=power&a=off").0, 401);
        }
        assert_eq!(b.get("/api/nothing").0, 404);
        b.sign_in();
        assert_eq!(b.get("/api/live").0, 200);
        assert_eq!(b.get("/api/state").0, 200);
        for (p, step, points) in [("/api/past", 2000, 300), ("/api/past/day", 60_000, 2 * 1440)] {
            let (s, j) = b.get(p);
            assert_eq!((s, j.get("step").as_u64(), j.get("data").as_str().map(str::len)), (200, Some(step), Some(points * 14 * 4 / 3)));
            assert!(j.get("age").as_u64().unwrap() < step);
        }
        assert_eq!(b.get("/api/do").0, 404, "changes only with POST");
        assert_eq!(b.post("/api/live", "").0, 404);
        assert_eq!(b.post("/api/logout", "").0, 200);
        assert_eq!(b.get("/api/live").0, 401);
    }

    #[test]
    fn requests_from_other_pages() {
        let mut b = Browser::new("");
        b.sign_in();
        let body = "a=share&a=add&a=Evil";
        let with = |f: &dyn Fn(&mut Request)| {
            let mut r = b.request(Method::Post, "/api/do", body);
            f(&mut r);
            b.send(r).0
        };
        assert_eq!(with(&|r| r.origin = None), 403);
        assert_eq!(with(&|r| r.origin = Some("null".into())), 403);
        assert_eq!(with(&|r| r.origin = Some("http://evil.com".into())), 403);
        assert_eq!(with(&|r| r.origin = Some("http://192.168.1.5:8000".into())), 403, "another program on the NAS");
        assert_eq!(with(&|r| r.origin = Some("https://192.168.1.5".into())), 403);
        assert_eq!(with(&|r| r.token = None), 403);
        assert_eq!(with(&|r| r.token = Some("0".repeat(32))), 403);
        assert_eq!(with(&|r| r.fetch_site = Some("cross-site".into())), 403);
        assert_eq!(with(&|r| r.fetch_site = Some("same-site".into())), 403);
        // DNS rebinding: the attacker's name points at the NAS, so origin and host fit each other
        assert_eq!(
            with(&|r| {
                r.host = "evil.com".into();
                r.origin = Some("http://evil.com".into());
            }),
            421
        );
        assert_eq!(b.app.answer(&Request { host: "evil.com".into(), ..b.request(Method::Get, "/", "") }, b.ip, b.ip, None).0.status, 421);
        assert!(!b.get("/api/state").1.text().contains("Evil"));
        assert_eq!(with(&|_| ()), 200);
        assert!(b.get("/api/state").1.text().contains("Evil"));
    }

    #[test]
    fn login_from_another_page_is_refused() {
        let b = Browser::new("");
        let mut r = b.request(Method::Post, "/api/login", "name=robin&password=x");
        r.origin = Some("http://evil.com".into());
        assert_eq!(b.send(r).0, 403);
    }

    #[test]
    fn wrong_passwords_get_slower() {
        let mut b = Browser::new("");
        for _ in 0..3 {
            assert_eq!(b.post("/api/login", "name=robin&password=wrong").0, 403);
        }
        let (s, j, h) = b.send(b.request(Method::Post, "/api/login", "name=robin&password=wrong"));
        assert_eq!(s, 429, "{j:?}");
        assert!(h.contains("Retry-After: "));
        let right = format!("name={}&password={}", demo::NAME, demo::PASSWORD);
        assert_eq!(b.post("/api/login", &right).0, 429, "even the right one has to wait");
        b.ip = [192, 168, 1, 8].into();
        assert_eq!(b.post("/api/login", &right.replace("name=", "name=x")).0, 403, "wrong name, right password");
        b.sign_in();
    }

    #[test]
    fn while_the_nas_starts() {
        let nowhere = std::env::temp_dir().join("featherd-has-not-started");
        let mut b = Browser::new("");
        b.app = App::new(Source::System(Sys::new(nowhere, Settings::default())), Settings::default());
        for _ in 0..5 {
            let (s, j) = b.post("/api/login", "name=robin&password=1234567890");
            assert_eq!(s, 503);
            assert!(j.get("text").as_str().unwrap().contains("still starting"), "{j:?}");
        }
    }

    #[test]
    fn the_name_of_a_nas_that_starts() {
        let root = std::env::temp_dir().join(format!("featherd-starts-{}", std::process::id()));
        std::fs::create_dir_all(root.join("etc")).unwrap();
        std::fs::write(root.join("etc/hostname"), "Attic\n").unwrap();
        let mut b = Browser::new("");
        b.app = App::new(Source::System(Sys::new(root.clone(), Settings::default())), Settings::default());
        let status = |path: &str, host: &str| b.send(Request { host: host.into(), ..b.request(Method::Get, path, "") });
        for host in ["attic", "Attic.local", "attic.lan:80", "192.168.1.5"] {
            assert_eq!(status("/", host).0, 200, "{host}");
            assert_eq!(status("/api/hello", host).1.get("phase").as_str(), Some("starting"), "{host}");
        }
        for host in ["evil.com", "attic.evil.com", "nas", ""] {
            assert_eq!(status("/", host).0, 421, "{host}");
        }
        std::fs::remove_dir_all(root).unwrap();
    }

    #[test]
    fn a_new_password_that_cannot_be_used_is_no_wrong_try() {
        let mut b = Browser::new("");
        b.sign_in();
        let change = |old: &str, new: &str| b.post("/api/do", &format!("a=admin&a=passwd&s={old}&s={new}"));
        for new in ["short".to_string(), "x".repeat(65), "%D0%BF".repeat(33)] {
            for _ in 0..3 {
                assert_eq!(change(demo::PASSWORD, &new).0, 400);
            }
        }
        for _ in 0..3 {
            assert_eq!(change("wrong", "1234567890").0, 400);
        }
        assert_eq!(change("wrong", "1234567890").0, 429, "guessing gets slower");
    }

    #[test]
    fn a_flood_does_not_lock_out_a_known_browser() {
        let mut b = Browser::new("");
        let right = format!("name={}&password={}", demo::NAME, demo::PASSWORD);
        let (_, _, h) = b.send(b.request(Method::Post, "/api/login", &right));
        let known = h.split("feather-known=").nth(1).unwrap().split(';').next().unwrap();
        let known = Some(format!("feather-known={known}"));
        for n in 0..20 {
            b.ip = [10, 0, 0, n].into();
            assert_eq!(b.post("/api/login", "name=robin&password=wrong").0, 403);
        }
        // The router has given the owner a new address
        b.ip = [192, 168, 1, 200].into();
        assert_eq!(b.post("/api/login", &right).0, 429);
        b.cookie = known;
        assert_eq!(b.post("/api/login", &right).0, 200);
    }

    #[test]
    fn odd_forms() {
        let mut b = Browser::new("");
        for body in ["", "name=a", "password=a&password=b", "name=a&password=b&x=c", "%", "name"] {
            let s = b.post("/api/login", body).0;
            assert!(s == 400 || s == 403, "{body} {s}");
        }
        b.ip = [192, 168, 1, 9].into();
        b.sign_in();
        for body in ["", "a", "x=y", "a=share", "a=user&a=add&a=tom&s=12345678%0Asecond", "a=admin&a=setup&a=eve&s=button&s=1234567890"] {
            let s = b.post("/api/do", body).0;
            assert!(s == 400 || s == 403, "{body} {s}");
        }
    }

    #[test]
    fn lost_settings() {
        assert_eq!(Browser::new("setup").get("/api/hello").1.get("lost").as_str(), Some(""));
        let hello = Browser::new("lost").get("/api/hello").1;
        assert_eq!(hello.get("phase").as_str(), Some("claim"));
        assert!(hello.get("lost").as_str().unwrap().contains("Your files are still on the disks"));
    }

    #[test]
    fn first_start() {
        assert_eq!(Browser::new("setup").get("/api/hello").1.get("first_start").as_bool(), Some(false));
        let mut b = Browser::new("first");
        let hello = b.get("/api/hello").1;
        assert_eq!((hello.get("phase").as_str(), hello.get("first_start").as_bool()), (Some("claim"), Some(true)));
        assert_eq!(b.post("/api/claim", "name=robin&password=1234567890").0, 403, "no proof");
        assert_eq!(b.post("/api/claim", "name=robin&password=1234567890&code=aaaa").0, 400);
        // Another device looks at the page and closes it again
        b.ip = [192, 168, 1, 8].into();
        let id = b.post("/api/button", "").1.get("id").as_str().unwrap().to_string();
        assert_eq!(b.post("/api/button", &format!("id={id}&bye=1")).0, 200);
        b.ip = [192, 168, 1, 7].into();
        assert_eq!(b.post("/api/claim", "name=robin&password=short&code=aaaa").0, 400);
        let id = b.post("/api/button", "").1.get("id").as_str().unwrap().to_string();
        let Source::Demo(d) = &b.app.source else { panic!() };
        d.press();
        let (_, j) = b.post("/api/button", &format!("id={id}"));
        assert_eq!(j.get("button").as_str(), Some("yours"));
        let claim = format!("name=robin&password=1234567890&id={id}");
        b.ip = [192, 168, 1, 66].into();
        assert_eq!(b.post("/api/claim", &claim).0, 403, "somebody else with a stolen id");
        b.ip = [192, 168, 1, 7].into();
        let (s, j, _) = b.send(b.request(Method::Post, "/api/claim", &claim));
        assert_eq!((s, j.get("phase").as_str(), j.get("first_start").as_bool()), (200, Some("setup"), Some(false)));
        assert!(j.get("token").as_str().is_some());
        assert_eq!(b.post("/api/claim", &claim).0, 403, "only once");
        assert_eq!(b.post("/api/button", "").0, 403);
    }

    /// The right colours have to be there with the first byte, also for somebody who is not signed in
    #[test]
    fn everybody_gets_the_look_of_the_nas() {
        let mut b = Browser::new("");
        let etag = |b: &Browser| b.send(b.request(Method::Get, "/", "")).2.split("ETag: ").nth(1).unwrap().split('\r').next().unwrap().to_string();
        let standard = etag(&b);
        assert_eq!(b.get("/api/hello").1.get("look").as_str(), Some(settings::LOOK));
        assert_eq!(b.post("/api/do", "a=look&a=midnight").0, 401);
        b.sign_in();
        assert_eq!(b.post("/api/do", "a=look&a=purple").0, 400);
        assert_eq!(etag(&b), standard);
        assert_eq!(b.post("/api/do", "a=look&a=midnight").0, 200);
        (b.cookie, b.token) = (None, None);
        assert_eq!(b.get("/api/hello").1.get("look").as_str(), Some("midnight"));
        assert_ne!(etag(&b), standard, "another page, so that no browser keeps the old one");
        let old = Request { known: Some(standard), ..b.request(Method::Get, "/", "") };
        assert_eq!(b.send(old).0, 200);
    }

    #[test]
    fn password_change_signs_the_others_out() {
        let mut b = Browser::new("");
        b.sign_in();
        let other = b.cookie.clone();
        b.sign_in();
        assert_eq!(b.post("/api/do", "a=admin&a=passwd&s=wrong&s=another+long+one").0, 400);
        let body = format!("a=admin&a=passwd&s={}&s=another+long+one", demo::PASSWORD);
        assert_eq!(b.post("/api/do", &body).0, 200);
        assert_eq!(b.get("/api/live").0, 200);
        b.cookie = other;
        assert_eq!(b.get("/api/live").0, 401);
    }
}

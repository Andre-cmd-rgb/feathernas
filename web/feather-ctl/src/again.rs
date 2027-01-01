//! The first login went to the wrong device: whoever stands at the NAS takes it back with five quick presses of the copy button.
//! Accounts, access to the folders and the small settings are then as they were before that login. No file is touched, and what was
//! done to the disks stays.
//!
//! The order matters. First the programs of the page end, so nobody asks for anything new. Then what is still waiting is
//! thrown away unread. Only then everything is put back and compared. Before the end, nobody is told that it worked.

use crate::env::{failed, Env};
use crate::{folders, job, ops, torrents, vpn};
use feather_common::json::Json;
use feather_common::{obj, Res};
use std::fs;
use std::time::{Duration, Instant};

/// How long the login exists, and what it was like before it
const CLAIMED: &str = "/etc/feather/claimed";
/// The last presses of the button
const PRESSES: &str = "/run/feather/again";
/// `busy`, `done` or `failed`, and since when
const OVER: &str = "/run/feather/start-over";
/// Red light, and a sentence on the page
const ALERT: &str = "/run/feather/alerts/start-over";
/// The same, without the red light: a note that stays until somebody has read it
const NOTE: &str = "/etc/feather/notes/start-over";
const UNKNOWN: &str = "The first login was deleted, but accounts and access to the folders were not put back, because nothing is known from before it. Please look at both.";
const NOT_DONE: &str = "The login was deleted, but not everything that was made with it could be taken back. Restart the NAS, then choose your login: it tries once more.";
/// What is put back. The network comes last, see `put_back`
const KEPT: [&str; 14] = [
    ops::USERS, ops::CONF, folders::PEOPLE, ops::HOST, ops::LOOK, ops::USB, ops::SIGNING, SWITCH, WAY, vpn::CONF, ops::WANTED, FAR, LOGIN, ops::NET,
];
/// Downloads: whether they are on, which way they go, and the file of the VPN. They change only while their service has ended
const SWITCH: &str = feather_common::torrents::CONF;
const WAY: &str = feather_common::torrents::NETWORK;
/// Tailscale: whether it is on, and who the NAS is there. Whoever had the first login may have taken the NAS into a network of their own,
/// and could come in from anywhere with that. Normally there was nothing before, so it is off and forgotten afterwards
const FAR: &str = feather_common::tailscale::CONF;
const LOGIN: &str = feather_common::tailscale::IDENTITY;
/// So long the login counts as new, in seconds that the NAS has run
const HOUR: u64 = 3600;
/// So often it is written down how much of it is over. A restart loses no more than that, and the hour gets longer by it
const EVERY: u64 = 60;
/// After it is over, more presses do nothing for so long: they were meant for what has just happened
const QUIET: u64 = 30;

struct Login {
    boot: String,
    /// Seconds since the start when this was written, and how old the login was then
    up: u64,
    used: u64,
    /// Taking it back has begun and is not finished
    open: bool,
    /// The files of `KEPT`. `Null`: there was none
    before: Json,
}

impl Login {
    fn read(env: &Env) -> Option<Login> {
        let j = Json::parse(&env.read(CLAIMED)?)?;
        let n = |k: &str| j.get(k).as_u64();
        Some(Login {
            boot: j.get("boot").as_str()?.into(),
            up: n("up")?,
            used: n("used")?,
            open: j.get("open").as_bool()?,
            before: j.get("before").clone(),
        })
    }

    fn write(&self, env: &Env) -> Res<()> {
        let j = obj! {
            "boot": Json::str(&self.boot),
            "up": Json::num(self.up),
            "used": Json::num(self.used),
            "open": Json::Bool(self.open),
            "before": self.before.clone(),
        };
        env.write(CLAIMED, &j.text(), 0o600, None)
    }

    /// Seconds that the NAS has run since this was written
    fn not_written(&self, env: &Env) -> u64 {
        if self.boot == env.boot() { env.uptime().saturating_sub(self.up) } else { env.uptime() }
    }

    fn age(&self, env: &Env) -> u64 {
        self.used + self.not_written(env)
    }
}

/// Before the first login is made
pub fn remember(env: &Env) -> Res<()> {
    let before = KEPT.iter().map(|f| ((*f).to_string(), Json::opt_str(env.read(f)))).collect();
    Login { boot: env.boot(), up: env.uptime(), used: 0, open: false, before: Json::Obj(before) }.write(env)
}

/// Every half minute: counts the hour. It writes once a minute, and only while the login is new
pub fn tick(env: &Env) {
    let due = |l: &Login| {
        !l.open && ((l.age(env) >= HOUR && env.has(ops::DONE)) || (l.used < HOUR && l.not_written(env) >= EVERY))
    };
    if !Login::read(env).is_some_and(|l| due(&l)) {
        return;
    }
    let Ok(_lock) = env.lock() else { return };
    let Some(l) = Login::read(env).filter(due) else { return };
    let age = l.age(env);
    let r = if age >= HOUR && env.has(ops::DONE) {
        fs::remove_file(env.path(CLAIMED)).map_err(|e| failed(CLAIMED, &e))
    } else {
        Login { boot: env.boot(), up: env.uptime(), used: age, ..l }.write(env)
    };
    match r {
        Ok(()) => _ = ops::keep(env),
        Err(e) => feather_common::log!("feather-ctl: {e}"),
    }
}

/// Is it just being done, or has it just been done? Presses that waited meanwhile must not be taken for a new claim.
/// `at`: when the button was pressed
pub fn quiet(env: &Env, at: u64) -> bool {
    let Some(t) = env.read(OVER) else { return false };
    let mut w = t.split_whitespace();
    let (what, since) = (w.next(), w.next().and_then(|n| n.parse::<u64>().ok()));
    let limit = if what == Some("busy") { 600 } else { QUIET };
    since.is_some_and(|since| at.saturating_sub(since) <= limit)
}

/// Five presses within ten seconds, while the login is new
pub fn pressed(env: &Env, at: u64) -> bool {
    if env.has(ops::DONE) && !Login::read(env).is_some_and(|l| l.age(env) < HOUR) {
        return false;
    }
    let old = env.read(PRESSES).unwrap_or_default();
    let mut presses: Vec<u64> = old.split_whitespace().filter_map(|w| w.parse().ok()).filter(|p| at.abs_diff(*p) <= 10).collect();
    presses.push(at);
    let line: Vec<String> = presses.iter().map(u64::to_string).collect();
    if let Err(e) = env.write(PRESSES, &line.join(" "), 0o600, None) {
        feather_common::log!("feather-ctl: {e}");
    }
    presses.len() >= 5
}

/// `drop_waiting`: closes every connection that waits at our own socket, without reading a command from it
pub fn start_over(env: &Env, at: u64, drop_waiting: &dyn Fn()) -> Res<String> {
    let _lock = env.lock()?;
    // The next press may have waited for the lock
    if quiet(env, at) {
        return Ok(String::new());
    }
    let mark = |what: &str| env.write(OVER, &format!("{what} {}\n", env.uptime()), 0o600, None);
    // First of all: from here on no press counts
    mark("busy")?;
    // Each of the five was one for the copy as well
    ops::forget_press(env);
    feather_common::log!("feather-ctl: the button was pressed five times, the login is deleted");
    let r = give_back(env, drop_waiting);
    let _ = fs::remove_file(env.path(ops::CLAIM));
    let _ = fs::remove_file(env.path(PRESSES));
    let _ = ops::publish(env);
    drop_waiting();
    match &r {
        Ok(()) => _ = fs::remove_file(env.path(ALERT)),
        Err(e) => {
            feather_common::log!("feather-ctl: not everything could be taken back: {e}");
            let _ = env.write(ALERT, &format!("{NOT_DONE}\n"), 0o644, None);
        }
    }
    for service in PAGE {
        env.run("sv", &["start", service], SHORT);
    }
    mark(if r.is_ok() { "done" } else { "failed" })?;
    r.map(|()| String::new())
}

const PAGE: [&str; 2] = ["web", "files"];
const SHORT: Duration = Duration::from_secs(20);

fn give_back(env: &Env, drop_waiting: &dyn Fn()) -> Res<()> {
    let l = Login::read(env);
    // If the power goes now, the next login finishes it
    let kept = l.map_or(Ok(()), |l| Login { open: true, ..l }.write(env));
    // While there is no owner, nothing that comes from the page is carried out, see `serve.rs`
    let mut r = kept;
    for f in [ops::ADMIN, ops::CODE] {
        r = r.and(match fs::remove_file(env.path(f)) {
            Err(e) if e.kind() != std::io::ErrorKind::NotFound => Err(failed(f, &e)),
            _ => Ok(()),
        });
    }
    // The presses are stored at once. What cannot be done now is finished with the next login
    if let Err(e) = store(env) {
        feather_common::log!("feather-ctl: {e}");
    }
    // An upload, or deleting files, ends with these two
    for service in PAGE {
        r = r.and(stop(env, service));
    }
    drop_waiting();
    r = r.and(end_job(env));
    let l = Login::read(env);
    if r.is_err() {
        // As much as possible now. It stays open, so the next login does it once more
        let _ = l.map_or(Ok(()), |l| put_back(env, &l.before));
        return r.and(store(env));
    }
    if l.is_some() {
        return finish(env);
    }
    // A login from an older version
    let dir = env.path(NOTE);
    fs::create_dir_all(dir.parent().unwrap_or(&dir)).map_err(|e| failed(NOTE, &e))?;
    env.write(NOTE, &format!("{UNKNOWN}\n"), 0o644, None)?;
    store(env)
}

fn store(env: &Env) -> Res<()> {
    end_trial(env)?;
    if ops::keep(env) { Ok(()) } else { Err("The NAS could not store its settings.".into()) }
}

/// A new address that nobody has confirmed: back to the last good one. As long as it is on trial, nothing is stored
fn end_trial(env: &Env) -> Res<()> {
    let Some(good) = env.read(ops::TRIAL) else { return Ok(()) };
    if !good.trim().is_empty() {
        env.write(ops::NET, &good, 0o644, None)?;
    }
    use_network(env)
}

/// Takes the address that is in the settings, for good
fn use_network(env: &Env) -> Res<()> {
    env.run("network", &["apply"], SHORT);
    if !env.run("network", &["confirm"], SHORT).is_some_and(|r| r.ok()) || env.has(ops::TRIAL) {
        return Err("The network settings could not be put back.".into());
    }
    Ok(())
}

/// Ends a service, with force if needed, and looks whether it is really gone
fn stop(env: &Env, service: &str) -> Res<()> {
    if env.tool("sv").is_none() {
        return Ok(());
    }
    // Transmission says goodbye to its trackers first, and gets as long for it as at a shutdown
    let wait = if service == "torrents" { "20" } else { "7" };
    env.run("sv", &["-w", wait, "force-stop", service], SHORT + Duration::from_secs(10));
    let end = Instant::now() + Duration::from_secs(5);
    loop {
        if env.run("sv", &["status", service], SHORT).is_some_and(|r| r.out.starts_with("down:")) {
            return Ok(());
        }
        if Instant::now() > end {
            return Err(format!("{service} does not end.").into());
        }
        std::thread::sleep(Duration::from_millis(200));
    }
}

/// Work in the background that the page has started: emptying a bin stops, setting up disks has to come to its end
fn end_job(env: &Env) -> Res<()> {
    let name = env.read(job::FILE).and_then(|t| Json::parse(&t)).and_then(|j| j.get("name").as_str().map(str::to_string));
    let wait = match name.as_deref() {
        // They change neither accounts nor access, and an update is one of ours in any case
        Some("usb" | "update" | "update-check") => return Ok(()),
        Some("disks") => 150,
        _ => 20,
    };
    let end = Instant::now() + Duration::from_secs(wait);
    if job::busy(env) {
        job::ask_to_stop(true);
    }
    while job::busy(env) && Instant::now() < end {
        std::thread::sleep(Duration::from_millis(100));
    }
    let busy = job::busy(env);
    job::ask_to_stop(false);
    if busy { Err("Something in the background does not end.".into()) } else { Ok(()) }
}

/// Puts everything back, if that has been begun. Also before the next login, so that nothing that is left can count as older.
pub fn finish(env: &Env) -> Res<()> {
    let Some(l) = Login::read(env).filter(|l| l.open) else { return Ok(()) };
    // A page that did not end would still know who was signed in. After a restart this file is gone
    if env.read(OVER).is_some_and(|t| t.starts_with("failed")) {
        return Err("The NAS has to be restarted first.".into());
    }
    if let Err(e) = put_back(env, &l.before) {
        // It stays open, see `give_back`
        let _ = store(env);
        return Err(e);
    }
    fs::remove_file(env.path(CLAIMED)).map_err(|e| failed(CLAIMED, &e))?;
    if let Err(e) = store(env) {
        l.write(env)?;
        return Err(e);
    }
    let _ = fs::remove_file(env.path(ALERT));
    Ok(())
}

fn put_back(env: &Env, before: &Json) -> Res<()> {
    use std::os::unix::fs::PermissionsExt;
    const LOADS: [&str; 3] = [SWITCH, WAY, vpn::CONF];
    let mut changed = vec![];
    let same = |f: &str| before.get(f).as_str() == env.read(f).as_deref();
    let downloads = env.has("/etc/sv/torrents") && !LOADS.into_iter().all(same);
    // If that does not work, the accounts and their access go back all the same
    let ended = if downloads { stop(env, "torrents") } else { Ok(()) };
    // Its service could still store who it is
    let far = env.has("/etc/sv/tailscale") && !(same(FAR) && same(LOGIN));
    let closed = if far { stop(env, "tailscale") } else { Ok(()) };
    for f in KEPT {
        if ended.is_err() && LOADS.contains(&f) {
            continue;
        }
        let (old, now) = (before.get(f).as_str(), env.read(f));
        if old == now.as_deref() {
            continue;
        }
        changed.push(f);
        match old {
            Some(text) => {
                let mode = fs::metadata(env.path(f)).map_or(0o600, |m| m.permissions().mode() & 0o777);
                env.write(f, text, if [ops::USERS, vpn::CONF, FAR, LOGIN].contains(&f) { 0o600 } else { mode.max(0o644) }, None)?;
            }
            // The script for the network needs a file
            None if f == ops::NET => env.write(f, "mode = auto\n", 0o644, None)?,
            None => fs::remove_file(env.path(f)).map_err(|e| failed(f, &e))?,
        }
    }
    if downloads && ended.is_ok() {
        // The tunnel of that login goes with it. It is over before anything of the torrents can start again
        env.run("sv", &["-w", "7", "force-restart", "vpn"], SHORT);
        let _ = torrents::publish(env);
        env.run("sv", &["start", "torrents"], SHORT);
    }
    if far {
        // Also if it did not end: with these files it finds nothing any more that it could use
        env.run("sv", &["-w", "7", "force-restart", "tailscale"], SHORT);
    }
    ops::apply_people(env)?;
    if changed.contains(&ops::HOST) {
        ops::apply_name(env);
    }
    // An address on trial would keep the settings from being stored
    if (changed.contains(&ops::NET) || env.has(ops::TRIAL)) && env.tool("network").is_some() {
        use_network(env)?;
    }
    // Whoever is signed in there would stay so. The kernel waits for the last request of everybody, see `ops::disconnect`
    if env.has("/run/ksmbd.lock") && !env.run("sv", &["-w", "45", "restart", "ksmbd"], Duration::from_secs(50)).is_some_and(|r| r.ok()) && !env.run("sv", &["-w", "7", "force-restart", "ksmbd"], SHORT).is_some_and(|r| r.ok()) {
        return Err("The file server could not be started again.".into());
    }
    // Is it really so now?
    for f in [ops::USERS, ops::CONF] {
        if before.get(f).as_str() != env.read(f).as_deref() {
            return Err(format!("{f} is not as it was.").into());
        }
    }
    ended.and(closed)
}

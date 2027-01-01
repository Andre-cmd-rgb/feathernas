//! The service: answers the web page over a Unix socket and does the monthly chores.

use crate::env::{failed, now, Env};
use crate::{again, clock, disks, job, ops, torrents};
use feather_common::cmd::Cmd;
use feather_common::util::wipe;
use feather_common::{wire, Res};
use std::os::fd::AsRawFd;
use std::os::unix::fs::{chown, PermissionsExt};
use std::os::unix::net::{UnixListener, UnixStream};
use std::time::{Duration, Instant};

const SOCKET: &str = "/run/feather/ctl.sock";
/// Only for root. A press must not wait behind everything that the page wants
const BUTTON: &str = "/run/feather/button.sock";
/// The same: whoever switches the downloads off keeps the first one busy until Transmission has ended, and the end of it asks here
const DOWNLOADS: &str = "/run/feather/ctl-downloads.sock";
/// A USB stick has come. Only for root as well, and not for the web page
pub const PLUGGED: &str = "plugged";
/// Before Transmission starts, and after it has ended
pub const BEGIN: &str = "torrents-begin";
pub const END: &str = "torrents-end";

pub fn run(env: &Env) -> Res<String> {
    job::use_background();
    job::settle(env);
    ops::forget_wanted(env);
    let path = env.path(SOCKET);
    let _ = std::fs::remove_file(&path);
    // Connecting needs the right to write, which only root has until the next step
    let listener = UnixListener::bind(&path).map_err(|e| failed(SOCKET, &e))?;
    let web = env.id("/etc/group", "feather");
    let r = chown(&path, None, web).and_then(|()| {
        std::fs::set_permissions(&path, std::fs::Permissions::from_mode(if web.is_some() { 0o660 } else { 0o600 }))
    });
    r.map_err(|e| failed(SOCKET, &e))?;

    let path = env.path(BUTTON);
    let _ = std::fs::remove_file(&path);
    let button = UnixListener::bind(&path).map_err(|e| failed(BUTTON, &e))?;
    std::fs::set_permissions(&path, std::fs::Permissions::from_mode(0o600)).map_err(|e| failed(BUTTON, &e))?;

    let path = env.path(DOWNLOADS);
    let _ = std::fs::remove_file(&path);
    let own = UnixListener::bind(&path).map_err(|e| failed(DOWNLOADS, &e))?;
    std::fs::set_permissions(&path, std::fs::Permissions::from_mode(0o600)).map_err(|e| failed(DOWNLOADS, &e))?;

    if !env.has("/etc/feather/admin") {
        // For the console. Also readable later with `feather-ctl admin code`
        println!("{}", ops::admin_code(env)?);
    }
    ops::read_versions(env);
    ops::publish(env)?;
    torrents::publish(env)?;
    disks::publish_check(env);
    // Fails without the script or without disks, the page copes with both
    if let Err(e) = disks::scan(env) {
        feather_common::log!("feather-ctl: {e}");
    }
    let env2 = env.clone();
    std::thread::spawn(move || chores(&env2));

    let web = env.id("/etc/passwd", "feather");
    // Without it everything works but looking at USB sticks
    #[cfg(target_os = "linux")]
    if let Err(e) = crate::sticks::listen(env) {
        feather_common::log!("feather-ctl: USB sticks: {e}");
    }
    let env2 = env.clone();
    std::thread::spawn(move || own.incoming().flatten().for_each(|s| answer(&env2, web, s)));

    listen(env, &listener, &button, web)
}

/// One request after the other: changes are rare and must not overlap. The button comes first
pub fn listen(env: &Env, listener: &UnixListener, button: &UnixListener, web: Option<u32>) -> Res<String> {
    loop {
        let mut p = [button, listener].map(|l| libc::pollfd { fd: l.as_raw_fd(), events: libc::POLLIN, revents: 0 });
        // SAFETY: two valid pollfds.
        unsafe { libc::poll(p.as_mut_ptr(), 2, -1) };
        let r = if p[0].revents != 0 {
            button.accept().map(|(s, _)| answer_button(env, listener, s))
        } else if p[1].revents != 0 {
            listener.accept().map(|(s, _)| answer(env, web, s))
        } else {
            Ok(())
        };
        if let Err(e) = r {
            feather_common::log!("feather-ctl: {e}");
            std::thread::sleep(Duration::from_secs(1));
        }
    }
}

/// Closes everybody who waits here, without reading what they want
fn drop_waiting(listener: &UnixListener) {
    let mut n = 0;
    if listener.set_nonblocking(true).is_ok() {
        while listener.accept().is_ok() {
            n += 1;
        }
    }
    let _ = listener.set_nonblocking(false);
    if n > 0 {
        feather_common::log!("feather-ctl: {n} requests from before are thrown away");
    }
}

/// While the NAS has no owner, the page needs nothing else: the first login, that this first start may stay, and that a new address
/// works. A second lock, should something of an earlier login still be on its way. The list is also in `web/README.md`
pub fn without_owner(c: &Cmd) -> bool {
    matches!(c, Cmd::AdminSetup { .. } | Cmd::StartKeep | Cmd::NetworkKeep)
}

fn peer(s: &UnixStream) -> Option<u32> {
    let mut p = libc::ucred { pid: 0, uid: u32::MAX, gid: u32::MAX };
    let mut len = std::mem::size_of_val(&p) as libc::socklen_t;
    // SAFETY: pointer and length describe `p`.
    let r = unsafe {
        let ptr = std::ptr::addr_of_mut!(p).cast();
        libc::getsockopt(s.as_raw_fd(), libc::SOL_SOCKET, libc::SO_PEERCRED, ptr, &mut len)
    };
    (r == 0).then_some(p.uid)
}

const LIMIT: Duration = Duration::from_secs(3);

/// One limit for the whole request, so that the next one has its turn soon. The button as well
struct Until<'a>(&'a UnixStream, Instant);

impl std::io::Read for Until<'_> {
    fn read(&mut self, b: &mut [u8]) -> std::io::Result<usize> {
        let left = self.1.saturating_duration_since(Instant::now());
        if left.is_zero() {
            return Err(std::io::ErrorKind::TimedOut.into());
        }
        self.0.set_read_timeout(Some(left))?;
        self.0.read(b)
    }
}

fn request(s: &UnixStream) -> std::io::Result<(Vec<String>, String)> {
    let _ = s.set_write_timeout(Some(LIMIT));
    wire::read_request(&mut Until(s, Instant::now() + LIMIT))
}

fn say(mut s: UnixStream, res: &Res<String>) {
    let (ok, text) = match res {
        Ok(m) => (true, m.as_str()),
        Err(m) => (false, m.as_ref()),
    };
    if !ok {
        feather_common::log!("feather-ctl: not done: {text}");
    }
    let _ = wire::send_answer(&mut s, ok, text);
}

/// The request says when the button was pressed, in seconds since the start
fn answer_button(env: &Env, listener: &UnixListener, s: UnixStream) {
    let at = match request(&s) {
        Ok((args, _)) => args.first().and_then(|a| a.parse().ok()),
        Err(e) => return feather_common::log!("feather-ctl: bad request: {e}"),
    };
    let now = env.uptime();
    say(s, &ops::button(env, at.map_or(now, |at: u64| at.min(now)), &|| drop_waiting(listener)));
}

fn answer(env: &Env, web: Option<u32>, s: UnixStream) {
    let uid = peer(&s);
    // SAFETY: no preconditions.
    let me = unsafe { libc::getuid() };
    if uid.is_none() || !(uid == Some(0) || uid == Some(me) || uid == web) {
        feather_common::log!("feather-ctl: refused a request from user {uid:?}");
        return;
    }
    let (args, stdin) = match request(&s) {
        Ok(r) => r,
        Err(e) => return feather_common::log!("feather-ctl: bad request: {e}"),
    };
    let args: Vec<&str> = args.iter().map(String::as_str).collect();
    if args == [PLUGGED] && uid != web {
        return say(s, &ops::plugged(env));
    }
    // Not for the page
    let own = args.first().filter(|_| args.len() == 1 && uid != web);
    let res = if own == Some(&BEGIN) {
        torrents::begin(env)
    } else if own == Some(&END) {
        torrents::end(env)
    } else {
        Cmd::parse(&args).and_then(|c| run_one(env, &c, uid == web, &stdin))
    };
    wipe(stdin);
    say(s, &res);
}

fn run_one(env: &Env, c: &Cmd, web: bool, stdin: &str) -> Res<String> {
    if web && !env.has(ops::ADMIN) && !without_owner(c) {
        return Err("This NAS has no owner yet.".into());
    }
    // Secrets are never part of the arguments
    if !matches!(c, Cmd::DisksCreate { .. }) {
        // What somebody loads is nobody's business, also not in the log. The same with a control server of his own
        let words = if matches!(c, Cmd::Torrents(_) | Cmd::Tailscale(_)) { 2 } else { usize::MAX };
        let line = c.args().into_iter().take(words).collect::<Vec<_>>().join(" ").replace(char::is_control, "?");
        feather_common::log!("feather-ctl: {line}");
    }
    ops::run(env, c, stdin)
}

/// `BEGIN` or `END`, for the running service. `None` if there is none
pub fn ask_downloads(env: &Env, word: &str) -> Option<Res<String>> {
    let mut s = UnixStream::connect(env.path(DOWNLOADS)).ok()?;
    let _ = s.set_read_timeout(Some(Duration::from_secs(60)));
    wire::send_request(&mut s, &[word.to_string()], "").ok()?;
    let (ok, text) = wire::read_answer(&mut s).ok()?;
    Some(if ok { Ok(text) } else { Err(text.into()) })
}

/// Passes a button press on to the running service. `None` if there is none. Once it was passed on, nobody else may do it too.
pub fn ask_button(env: &Env) -> Option<Res<String>> {
    let at = env.uptime();
    let mut s = UnixStream::connect(env.path(BUTTON)).ok()?;
    let _ = s.set_read_timeout(Some(Duration::from_secs(600)));
    let answer = wire::send_request(&mut s, &[at.to_string()], "").and_then(|()| wire::read_answer(&mut s));
    Some(match answer {
        Ok((true, text)) => Ok(text),
        Ok((false, text)) => Err(text.into()),
        Err(e) => Err(format!("The service does not answer: {e}").into()),
    })
}

/// Passes the news of a USB stick on to the running service. `None` if there is none
pub fn tell_plugged(env: &Env) -> Option<Res<String>> {
    let mut s = UnixStream::connect(env.path(SOCKET)).ok()?;
    let _ = s.set_read_timeout(Some(Duration::from_secs(60)));
    wire::send_request(&mut s, &[PLUGGED.to_string()], "").ok()?;
    let (ok, text) = wire::read_answer(&mut s).ok()?;
    Some(if ok { Ok(text) } else { Err(text.into()) })
}

/// Empties old files from the recycle bins once a day, but only in an hour in which the disks are awake anyway. And
/// looks at the clock and at the age of a new login every half minute.
fn chores(env: &Env) {
    // The first time one hour after the start, so that a NAS that is switched off every night gets its turn
    let mut due = env.uptime() + 3600;
    loop {
        clock::tick(env, now());
        again::tick(env);
        let _ = ops::asked_by_button(env);
        if env.uptime() >= due {
            let idle = disks::awake(env) && !job::busy(env);
            if idle {
                ops::tidy_bins(env);
            }
            due = env.uptime() + if idle { 24 * 3600 } else { 3600 };
        }
        std::thread::sleep(Duration::from_secs(30));
    }
}

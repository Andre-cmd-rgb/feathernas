//! The service: answers the web page over a Unix socket and does the monthly chores.

use crate::env::{failed, Env};
use crate::{disks, job, ops, torrents};
use feather_common::cmd::Cmd;
use feather_common::util::wipe;
use feather_common::{wire, Res};
use std::os::fd::AsRawFd;
use std::os::unix::fs::{chown, PermissionsExt};
use std::os::unix::net::{UnixListener, UnixStream};
use std::time::Duration;

const SOCKET: &str = "/run/feather/ctl.sock";
const BUTTON: &str = "button";
/// A door of its own, only for root: whoever switches the downloads off keeps the other one busy until Transmission has ended, and
/// the end of it asks here
const DOWNLOADS: &str = "/run/feather/ctl-downloads.sock";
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
    let own = env.path(DOWNLOADS);
    let _ = std::fs::remove_file(&own);
    let own = UnixListener::bind(&own).map_err(|e| failed(DOWNLOADS, &e))?;
    let env2 = env.clone();
    std::thread::spawn(move || own.incoming().flatten().for_each(|s| answer(&env2, s)));

    // One request after the other: changes are rare and must not overlap
    for s in listener.incoming() {
        match s {
            Ok(s) => answer(env, s),
            Err(e) => {
                feather_common::log!("feather-ctl: {e}");
                std::thread::sleep(Duration::from_secs(1));
            }
        }
    }
    Ok(String::new())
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

fn answer(env: &Env, mut s: UnixStream) {
    let uid = peer(&s);
    // SAFETY: no preconditions.
    let me = unsafe { libc::getuid() };
    let web = env.id("/etc/passwd", "feather");
    if uid.is_none() || !(uid == Some(0) || uid == Some(me) || uid == web) {
        feather_common::log!("feather-ctl: refused a request from user {uid:?}");
        return;
    }
    let limit = Some(Duration::from_secs(3));
    let _ = (s.set_read_timeout(limit), s.set_write_timeout(limit));
    let (args, stdin) = match wire::read_request(&mut s) {
        Ok(r) => r,
        Err(e) => return feather_common::log!("feather-ctl: bad request: {e}"),
    };
    let args: Vec<&str> = args.iter().map(String::as_str).collect();
    let own = args.first().filter(|_| args.len() == 1 && uid != web);
    let res = if own == Some(&BUTTON) {
        ops::button(env)
    } else if own == Some(&BEGIN) {
        torrents::begin(env)
    } else if own == Some(&END) {
        torrents::end(env)
    } else {
        Cmd::parse(&args).and_then(|c| {
            // Secrets are never part of the arguments
            if !matches!(c, Cmd::DisksCreate { .. }) {
                // What somebody loads is nobody's business, also not in the log
                let words = if matches!(c, Cmd::Torrents(_)) { 2 } else { usize::MAX };
                let line = c.args().into_iter().take(words).collect::<Vec<_>>().join(" ").replace(char::is_control, "?");
                feather_common::log!("feather-ctl: {line}");
            }
            ops::run(env, &c, &stdin)
        })
    };
    wipe(stdin);
    let (ok, text) = match &res {
        Ok(m) => (true, m.as_str()),
        Err(m) => (false, m.as_ref()),
    };
    if !ok {
        feather_common::log!("feather-ctl: not done: {text}");
    }
    let _ = wire::send_answer(&mut s, ok, text);
}

/// Passes a button press on to the running service. `None` if there is none.
pub fn ask_button(env: &Env) -> Option<Res<String>> {
    ask(env, SOCKET, BUTTON)
}

/// `BEGIN` or `END`
pub fn ask_downloads(env: &Env, word: &str) -> Option<Res<String>> {
    ask(env, DOWNLOADS, word)
}

fn ask(env: &Env, door: &str, word: &str) -> Option<Res<String>> {
    let mut s = UnixStream::connect(env.path(door)).ok()?;
    let _ = s.set_read_timeout(Some(Duration::from_secs(60)));
    wire::send_request(&mut s, &[word.to_string()], "").ok()?;
    let (ok, text) = wire::read_answer(&mut s).ok()?;
    Some(if ok { Ok(text) } else { Err(text.into()) })
}

/// Empties old files from the recycle bins once a day, but only in an hour in which the disks are
/// awake anyway.
fn chores(env: &Env) {
    // The first time one hour after the start, so that a NAS that is switched off every night gets its turn
    let mut hours = 23;
    loop {
        std::thread::sleep(Duration::from_secs(3600));
        hours += 1;
        if hours >= 24 && disks::awake(env) && !job::busy(env) {
            ops::tidy_bins(env);
            hours = 0;
        }
    }
}

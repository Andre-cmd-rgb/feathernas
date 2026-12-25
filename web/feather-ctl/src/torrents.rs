//! Downloads (torrents), the part that needs root: the switch, our own list, the hand-over of finished files, and the way into
//! the small world of Transmission. How it all fits together: `common/src/torrents.rs`.

use crate::env::{failed, now, Env};
use crate::{job, ops};
use feather_common::json::Json;
use feather_common::shares::{self, Level, DATA};
use feather_common::torrents::{self, Do, Entry, Set, Stage, Way, CONF, HOME, MOST, NETWORK, STANDARD};
use feather_common::{log, obj, Res};
#[cfg(target_os = "linux")]
use std::fs;
use std::time::Duration;

/// For `featherd`
const PUBLIC: &str = "/run/feather/downloads.json";
const TAKING: &str = "torrents-take";
const GONE: &str = "This download is not on the list any more.";
const NO_DISK: &str = "The disks are not ready yet.";

pub fn set(env: &Env) -> Set {
    Set::parse(&env.read(CONF).unwrap_or_default())
}

/// Which way torrents go now, if the owner has chosen one
pub fn way(env: &Env) -> Option<Way> {
    Way::parse(env.read(NETWORK).as_deref())
}

/// The folder of this way, and nothing without one
fn home(env: &Env) -> Res<String> {
    way(env).map(|w| format!("{HOME}/{}", w.name())).ok_or("Choose first how torrents should go out.".into())
}

fn list(env: &Env) -> Vec<Entry> {
    // Without the disks, the folder of the same name would be in memory
    if !env.is_mounted(DATA[0]) {
        return vec![];
    }
    // 200 lines with the longest names are more than the usual limit for small files
    let Ok(home) = home(env) else { return vec![] };
    let text = feather_common::util::read_small(&env.path(&format!("{home}/list")), 2 << 20).unwrap_or_default();
    Json::parse(&text).map(|j| torrents::list(&j)).unwrap_or_default()
}

fn text(all: &[Entry]) -> Json {
    Json::Arr(all.iter().map(Entry::json).collect())
}

pub fn publish(env: &Env) -> Res<()> {
    if !crate::world::CHOICE && way(env).is_none() {
        // For the page this is a system without downloads
        return env.publish(PUBLIC, "null");
    }
    let s = set(env);
    let j = obj! {
        "on": Json::Bool(s.on),
        "network": Json::str(way(env).map_or("none", Way::name)),
        "set": s.json(),
        "list": text(&list(env)),
    };
    env.publish(PUBLIC, &j.text())
}

fn store(env: &Env, all: &[Entry]) -> Res<()> {
    env.write(&format!("{}/list", home(env)?), &obj! { "list": text(all) }.text(), 0o600, None)?;
    publish(env)
}

fn change(env: &Env, id: &str, f: impl FnOnce(&mut Entry)) -> Res<()> {
    let mut all = list(env);
    f(all.iter_mut().find(|e| e.id == id).ok_or(GONE)?);
    store(env, &all)
}

/// The service looks at everything again: switched on or off, with a VPN or without
fn restart(env: &Env) {
    let _ = env.run("sv", &["-w", "20", "restart", "torrents"], Duration::from_secs(30));
}

/// Called with the lock of all changes
pub fn run(env: &Env, d: &Do) -> Res<String> {
    match d {
        Do::On => return on(env),
        Do::Off => {
            let s = Set { on: false, ..set(env) };
            write(env, &s)?;
            restart(env);
        }
        Do::Set(all) => {
            let mut s = set(env);
            for (k, v) in all {
                s.change(k, v)?;
            }
            write(env, &s)?;
        }
        Do::Add { id, share, path, link } => {
            if !env.is_mounted(DATA[0]) {
                return Err(NO_DISK.into());
            }
            // A link is in our list. A .torrent file is only with Transmission, which does not wait for the disk. We do, before
            // anybody hears that it was added
            #[cfg(target_os = "linux")]
            if link.is_empty() {
                hand::keep(env, &home(env)?, id).map_err(|e| failed("a .torrent file", &e))?;
            }
            let mut all = list(env);
            let full = all.len() >= MOST;
            match all.iter_mut().find(|e| e.id == *id) {
                // Another folder for something that is not in one yet
                Some(e) if e.stage != Stage::Ready => (e.share, e.path) = (share.clone(), path.clone()),
                Some(_) => return Err("This is in its folder already.".into()),
                None if full => return Err(format!("There are {MOST} downloads on the list. Clear those that are ready first.").into()),
                None => all.push(Entry { id: id.clone(), share: share.clone(), path: path.clone(), added: now(), link: link.clone(), ..Default::default() }),
            }
            store(env, &all)?;
        }
        Do::Take { id } => take(env, id)?,
        Do::Placed { id, size, name } => change(env, id, |e| {
            (e.stage, e.place, e.size, e.finished) = (Stage::Ready, name.clone(), *size, now());
            e.link.clear();
        })?,
        Do::Forget { id } => {
            let mut all = list(env);
            all.retain(|e| e.id != *id);
            store(env, &all)?;
            #[cfg(target_os = "linux")]
            hand::forget(env, &home(env)?, id);
        }
    }
    Ok(String::new())
}

fn write(env: &Env, s: &Set) -> Res<()> {
    env.write(CONF, &s.text(), 0o644, None)?;
    if !ops::keep(env) {
        log!("feather-ctl: the settings of the downloads are not stored");
    }
    publish(env)
}

fn on(env: &Env) -> Res<String> {
    if !env.is_mounted(DATA[0]) {
        return Err(NO_DISK.into());
    }
    home(env)?;
    let mut s = Set { on: true, ..set(env) };
    let mut warn = String::new();
    if s.share.is_empty() || ops::share_folder(env, &s.share).is_err() {
        if ops::share_folder(env, STANDARD).is_err() {
            // Only for the person whose NAS it is. Others can be let in on the page Folders
            let owner = env.read("/etc/feather/admin").and_then(|a| Some(a.split_once(':')?.0.to_string()));
            let known = shares::users(&env.read(ops::USERS).unwrap_or_default());
            let access = owner.into_iter().filter(|o| known.contains(o)).map(|o| (o, Level::Write)).collect();
            warn = ops::share_add(env, STANDARD, 0, &access)?;
        }
        (s.share, s.path) = (STANDARD.into(), String::new());
    }
    write(env, &s)?;
    if let Err(e) = ops::publish(env) {
        log!("feather-ctl: {e}");
    }
    restart(env);
    Ok(warn)
}

/// Can take minutes, because it waits until everything is on the disk. `featherd` sees in the list when it is done
fn take(env: &Env, id: &str) -> Res<()> {
    let all = list(env);
    if all.iter().find(|e| e.id == id).ok_or(GONE)?.stage != Stage::Loading {
        return Ok(());
    }
    // Somebody else is first. It is asked for again
    let Some(turn) = env.try_lock(TAKING)? else { return Ok(()) };
    let owner = ops::owner(env)?;
    let work = {
        let (env, id, home) = (env.clone(), id.to_string(), home(env)?);
        move || {
            #[cfg(target_os = "linux")]
            let r = hand::take(&env, &home, &id, owner).map_err(|e| failed("a finished download", &e));
            #[cfg(not(target_os = "linux"))]
            let r: Res<()> = { let _ = (owner, home); Err("not here".into()) };
            let r = r.and_then(|()| {
                let _all = if job::in_service() { Some(env.lock()?) } else { None };
                change(&env, &id, |e| e.stage = Stage::Taken)
            });
            if let Err(e) = r {
                log!("feather-ctl: a download was not taken: {e}");
            }
            drop(turn);
        }
    };
    if !job::in_service() {
        work();
    } else if std::thread::Builder::new().name("take".into()).spawn(work).is_err() {
        return Err("The NAS has too little memory for this right now.".into());
    }
    Ok(())
}

#[cfg(target_os = "linux")]
mod hand {
    use super::Env;
    use feather_common::kernel::{self, stat_open, Dir};
    use feather_common::log;
    use std::io;
    use std::os::unix::fs::{fchown, PermissionsExt};

    /// More files than any real torrent has. The list of 4 MB that may be sent to us names fewer
    const MANY: u32 = 400_000;
    const DEEP: u32 = 64;

    fn folder(env: &Env, home: &str, id: &str) -> io::Result<Dir> {
        Dir::top(&env.path(home))?.dir(format!("files/{id}").as_bytes())
    }

    fn inside(d: &Dir) -> io::Result<Vec<Vec<u8>>> {
        let (mut all, mut buf) = (vec![], vec![0; 32 * 1024]);
        while let Some(v) = d.next(&mut buf)? {
            all.extend(v.into_iter().map(|(_, _, n)| n.to_vec()));
        }
        Ok(all)
    }

    /// Gives all files in the folder of a torrent to the account of all shared files. From then on Transmission can only read
    /// them. The folders stay its own, nobody else sees them. Strangers have chosen the names, so nothing is followed
    pub fn take(env: &Env, home: &str, id: &str, owner: (u32, u32)) -> io::Result<()> {
        kernel::step_back(true);
        let r = folder(env, home, id).and_then(|d| all(&d, owner, 0, &mut 0).and_then(|()| d.sync()));
        kernel::step_back(false);
        r
    }

    fn all(d: &Dir, owner: (u32, u32), depth: u32, count: &mut u32) -> io::Result<()> {
        for n in inside(d)? {
            *count += 1;
            if *count > MANY || depth > DEEP {
                return Err(io::Error::other("too many files in it"));
            }
            let s = d.stat(&n)?;
            if s.is_dir() {
                all(&d.dir(&n)?, owner, depth + 1, count)?;
                continue;
            }
            // Whatever is there now, from here on it is this open file
            let f = if s.is_file() { d.file(&n)? } else { return Err(io::Error::other("something in it is not a file")) };
            if !stat_open(&f)?.is_file() {
                return Err(io::Error::other("something in it is not a file"));
            }
            fchown(&f, Some(owner.0), Some(owner.1))?;
            f.set_permissions(std::fs::Permissions::from_mode(0o664))?;
            // Before anybody is told that it is ready
            f.sync_all()?;
        }
        Ok(())
    }

    /// Its .torrent file is on the disk afterwards, if there is one
    pub fn keep(env: &Env, home: &str, id: &str) -> io::Result<()> {
        let r = Dir::top(&env.path(home))?.dir(b"state/torrents").and_then(|d| {
            d.file(format!("{id}.torrent").as_bytes())?.sync_all()?;
            d.sync()
        });
        r.or_else(|e| if e.kind() == io::ErrorKind::NotFound { Ok(()) } else { Err(e) })
    }

    /// What is left of a torrent on our side. Its files in the shared folder have a name of their own there. Transmission has
    /// deleted its own notes already, if it runs. If not, it would begin again with them at its next start
    pub fn forget(env: &Env, home: &str, id: &str) {
        let go = |dir: &str, name: String| -> io::Result<()> { remove(&Dir::top(&env.path(home))?.dir(dir.as_bytes())?, name.as_bytes(), 0) };
        for (dir, end) in [("files", ""), ("state/torrents", ".torrent"), ("state/torrents", ".magnet"), ("state/resume", ".resume")] {
            match go(dir, format!("{id}{end}")) {
                Err(e) if e.kind() != io::ErrorKind::NotFound => log!("feather-ctl: rests of a download stay: {e}"),
                _ => {}
            }
        }
    }

    fn remove(d: &Dir, name: &[u8], depth: u32) -> io::Result<()> {
        if !d.stat(name)?.is_dir() {
            return d.remove(name, false);
        }
        if depth > DEEP {
            return Err(io::Error::other("too many folders in each other"));
        }
        let below = d.dir(name)?;
        for n in inside(&below)? {
            remove(&below, &n, depth + 1)?;
        }
        d.remove(name, true)
    }
}

/// The last step of the service `torrents`: becomes Transmission, in a world that has nothing but itself. The folder of it was
/// made by `/usr/lib/feather/torrents`. Never returns if it works.
#[cfg(target_os = "linux")]
pub fn enter(env: &Env) -> Res<String> {
    use feather_common::kernel::World;
    let id = |file: &str| env.id(file, torrents::USER).filter(|n| *n > 0);
    let (Some(uid), Some(gid)) = (id("/etc/passwd"), id("/etc/group")) else {
        return Err(format!("The account {} is missing.", torrents::USER).into());
    };
    // If the NAS runs out of memory, this one goes first
    let _ = fs::write("/proc/self/oom_score_adj", "800");
    // The network that belongs to the choice of the owner, or nothing starts
    crate::world::enter(env)?;
    let world = World { root: env.path(torrents::WORLD), uid, gid, files: 512, memory: 160 << 20 };
    let args = [c"transmission-daemon", c"-f", c"-g", c"/state"];
    let e = world.become_program(c"/bin/transmission-daemon", &args, &[c"TR_SAVE_VERSION_FORMAT=5", c"HOME=/state", c"CURL_CA_BUNDLE=/etc/ssl/cert.pem"]);
    Err(format!("Transmission could not be started: {e}").into())
}

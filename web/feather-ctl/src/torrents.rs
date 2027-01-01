//! Downloads (torrents), the part that needs root: the switch, our own list, the hand-over of finished files, and the way into
//! the small world of Transmission. How it all fits together: `common/src/torrents.rs`.

use crate::env::{failed, now, Env};
#[cfg(target_os = "linux")]
use crate::vpn;
use crate::{job, ops};
use feather_common::json::Json;
use feather_common::shares::{self, Level, DATA};
use feather_common::torrents::{self, Do, Entry, Set, Stage, Way, CONF, HOME, MOST, NETWORK, STANDARD};
use feather_common::{log, obj, Res};
use std::fs;
use std::path::PathBuf;
use std::sync::{Mutex, MutexGuard};
use std::time::Duration;

/// For `featherd`
const PUBLIC: &str = "/run/feather/downloads.json";
const TAKING: &str = "torrents-take";
const GONE: &str = "This download is not on the list any more.";
const DAMAGED: &str = "The list of the downloads cannot be read, so nothing is changed. Look at the page Disks.";
const NO_DISK: &str = "The disks are not ready yet.";

/// The kernel tells about a lost write only once to whoever opens a file afterwards, and that can be anybody. So the service keeps one
/// file on the disk open from before Transmission starts until it has ended, which hears of all of them
struct Eye {
    root: PathBuf,
    disk: fs::File,
    /// Something was lost, and that is not in the list yet
    lost: bool,
}

static EYES: Mutex<Vec<Eye>> = Mutex::new(vec![]);

fn eyes() -> MutexGuard<'static, Vec<Eye>> {
    EYES.lock().unwrap_or_else(|e| e.into_inner())
}

pub fn begin(env: &Env) -> Res<String> {
    let mut all = eyes();
    if !all.iter().any(|e| e.root == env.root) {
        let disk = fs::File::open(env.path(DATA[0])).map_err(|e| failed(DATA[0], &e))?;
        all.push(Eye { root: env.root.clone(), disk, lost: false });
    }
    Ok(String::new())
}

/// Whether the disk has lost something since `begin`. If nobody has looked all the time, because this service is a new one, nobody
/// can know that, and it counts as lost
fn lost(env: &Env) -> bool {
    let mut all = eyes();
    if let Some(e) = all.iter_mut().find(|e| e.root == env.root) {
        #[cfg(target_os = "linux")]
        if let Err(why) = feather_common::kernel::sync_disk(&e.disk) {
            log!("feather-ctl: the disk has lost something since the downloads began: {why}");
            e.lost = true;
        }
        return e.lost;
    }
    drop(all);
    if begin(env).is_ok() {
        eyes().iter_mut().filter(|e| e.root == env.root).for_each(|e| e.lost = true);
    }
    true
}

/// Transmission has ended. If this works, what it has written down can be believed at the next start
pub fn end(env: &Env) -> Res<String> {
    // Whoever has switched the downloads off has the lock, and waits for this. So it is only taken if there is something to change
    let r = if lost(env) { env.lock().and_then(|_all| doubt(env, "")) } else { Ok(()) };
    // Nothing of ours keeps the disk busy any more
    eyes().retain(|e| e.root != env.root);
    r.map(|()| String::new())
}

/// The disk has not taken `id`, or has lost something of nobody knows whom. What is on it is compared with its checksums before
/// anybody calls it complete: read from the disk, and not from the memory, where it still looks good
fn doubt(env: &Env, id: &str) -> Res<()> {
    let all_of_them = eyes().iter().any(|e| e.root == env.root && e.lost);
    let mut all = list(env)?;
    for e in all.iter_mut().filter(|e| matches!(e.stage, Stage::Loading | Stage::Taking) && (all_of_them || e.id == id)) {
        fresh(env, &e.id);
        (e.stage, e.check) = (Stage::Loading, true);
        e.fault += u64::from(e.id == id);
    }
    store(env, &all)?;
    eyes().iter_mut().filter(|e| e.root == env.root).for_each(|e| e.lost = false);
    Ok(())
}

/// The files of one that is to be checked: out of the memory, and Transmission can write to them again
fn fresh(env: &Env, id: &str) {
    #[cfg(target_os = "linux")]
    if let Err(e) = home(env).and_then(|h| hand::give_back(env, &h, id).map_err(|e| failed("a download that is to be checked", &e))) {
        log!("feather-ctl: {e}");
    }
    #[cfg(not(target_os = "linux"))]
    let _ = (env, id);
}

pub fn set(env: &Env) -> Set {
    Set::parse(&env.read(CONF).unwrap_or_default())
}

/// Whether the page shows downloads before the owner has chosen a way. Only as long as every case of `tests/vpn/leaks.py` passes
pub const CHOICE: bool = true;

/// Which way torrents go now, if the owner has chosen one. A file that is damaged never opens the way without a VPN
pub fn way(env: &Env) -> Option<Way> {
    match fs::read(env.path(NETWORK)) {
        Ok(t) => Way::parse(Some(&String::from_utf8_lossy(&t))),
        Err(e) if e.kind() == std::io::ErrorKind::NotFound => None,
        Err(_) => Some(Way::Vpn),
    }
}

/// The folder of this way, and nothing without one
fn home(env: &Env) -> Res<String> {
    way(env).map(|w| format!("{HOME}/{}", w.name())).ok_or("Choose first how torrents should go out.".into())
}

/// An error if there is one that cannot be read. Then nothing is changed, or the next change would write an empty one over it
fn list(env: &Env) -> Res<Vec<Entry>> {
    // Without the disks, the folder of the same name would be in memory
    if !env.is_mounted(DATA[0]) {
        return Ok(vec![]);
    }
    let Ok(home) = home(env) else { return Ok(vec![]) };
    read_list(env, &format!("{home}/list"))
}

fn read_list(env: &Env, file: &str) -> Res<Vec<Entry>> {
    // 200 lines with the longest names are more than the usual limit for small files
    match feather_common::util::read_small(&env.path(file), 2 << 20) {
        Ok(t) => Json::parse(&t).map(|j| torrents::list(&j)).ok_or(DAMAGED.into()),
        Err(e) if e.kind() == std::io::ErrorKind::NotFound => Ok(vec![]),
        Err(e) => {
            log!("feather-ctl: the list of the downloads: {e}");
            Err(DAMAGED.into())
        }
    }
}

fn text(all: &[Entry]) -> Json {
    Json::Arr(all.iter().map(Entry::json).collect())
}

pub fn publish(env: &Env) -> Res<()> {
    if !CHOICE && way(env).is_none() {
        // For the page this is a system without downloads
        return env.publish(PUBLIC, "null");
    }
    let s = set(env);
    let j = obj! {
        "on": Json::Bool(s.on),
        "network": Json::str(way(env).map_or("none", Way::name)),
        "set": s.json(),
        "list": text(&list(env).unwrap_or_default()),
    };
    env.publish(PUBLIC, &j.text())
}

fn store(env: &Env, all: &[Entry]) -> Res<()> {
    env.write(&format!("{}/list", home(env)?), &obj! { "list": text(all) }.text(), 0o600, None)?;
    publish(env)
}

/// A shared folder has another name. The downloads that go there, or are there, go on in it, in both ways
pub fn renamed(env: &Env, old: &str, new: &str) {
    let mut s = set(env);
    if s.share == old {
        s.share = new.into();
        if let Err(e) = write(env, &s) {
            log!("feather-ctl: {e}");
        }
    }
    for way in [Way::Vpn, Way::Open] {
        let file = format!("{HOME}/{}/list", way.name());
        let Some(mut all) = env.is_mounted(DATA[0]).then(|| read_list(env, &file)).and_then(Res::ok) else { continue };
        if all.iter_mut().filter(|e| e.share == old).map(|e| e.share = new.into()).count() > 0 {
            if let Err(e) = env.write(&file, &obj! { "list": text(&all) }.text(), 0o600, None) {
                log!("feather-ctl: the list of the downloads: {e}");
            }
        }
    }
    let _ = publish(env);
}

fn change(env: &Env, id: &str, f: impl FnOnce(&mut Entry)) -> Res<()> {
    let mut all = list(env)?;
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
            let mut all = list(env)?;
            let full = all.len() >= MOST;
            match all.iter_mut().find(|e| e.id == *id) {
                // Another folder for something that is not in one yet
                Some(e) if e.stage != Stage::Ready => (e.share, e.path, e.ino, e.dir, e.gone) = (share.clone(), path.clone(), 0, 0, false),
                Some(_) => return Err("This is in its folder already.".into()),
                None if full => return Err(format!("There are {MOST} downloads on the list. Clear those that are ready first.").into()),
                None => all.push(Entry { id: id.clone(), share: share.clone(), path: path.clone(), added: now(), link: link.clone(), ..Default::default() }),
            }
            store(env, &all)?;
        }
        Do::Take { id } => take(env, id)?,
        Do::Staged { id, ino, dir } => change(env, id, |e| {
            if e.stage == Stage::Taken {
                (e.ino, e.dir) = (*ino, *dir);
            }
        })?,
        Do::Gone { id } => change(env, id, |e| {
            if matches!(e.stage, Stage::Taken | Stage::Ready) {
                (e.stage, e.ino, e.dir, e.gone, e.kept) = (Stage::Taken, 0, 0, true, false);
            }
        })?,
        Do::Kept { id, on } => change(env, id, |e| e.kept = *on && e.stage == Stage::Ready)?,
        // Where it really is, also if somebody has chosen another folder in the meantime
        Do::Placed { id, size, ino, name, share, path } => change(env, id, |e| {
            (e.stage, e.place, e.size, e.finished) = (Stage::Ready, name.clone(), *size, now());
            (e.share, e.path, e.ino, e.dir, e.gone) = (share.clone(), path.clone(), *ino, 0, false);
            e.link.clear();
        })?,
        Do::Check { id, due } => change(env, id, |e| e.check = *due)?,
        Do::Forget { id } => {
            let mut all = list(env)?;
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
    // The owner does it, and the program has not ended by itself
    let _ = fs::remove_file(env.path("/run/feather/torrents.starts"));
    if let Err(e) = ops::publish(env) {
        log!("feather-ctl: {e}");
    }
    restart(env);
    Ok(warn)
}

/// Can take minutes, because it waits until everything is on the disk. `featherd` sees in the list when it is done
fn take(env: &Env, id: &str) -> Res<()> {
    let all = list(env)?;
    let e = all.iter().find(|e| e.id == id).ok_or(GONE)?;
    if !matches!(e.stage, Stage::Loading | Stage::Taking) || e.check {
        return Ok(());
    }
    // Somebody else is first. It is asked for again
    let Some(turn) = env.try_lock(TAKING)? else { return Ok(()) };
    if e.stage == Stage::Taking {
        // The last try has broken off, and could not even say so
        return doubt(env, id);
    }
    let owner = ops::owner(env)?;
    // First of all, on the disk. Only a good end takes this word away again
    change(env, id, |e| e.stage = Stage::Taking)?;
    let work = {
        let (env, id, home) = (env.clone(), id.to_string(), home(env)?);
        move || {
            #[cfg(target_os = "linux")]
            let r = hand::take(&env, &home, &id, owner).map_err(|e| failed("a finished download", &e));
            #[cfg(not(target_os = "linux"))]
            let r: Res<()> = { let _ = (owner, home); Err("not here".into()) };
            // Also if the kernel has told somebody else about it
            let r = if lost(&env) { r.and(Err("The disk has lost something.".into())) } else { r };
            // While others change something for longer than that, the word in the list says enough
            let all = if job::in_service() { env.lock().map(Some) } else { Ok(None) };
            let r = all.and_then(|_all| match r {
                Ok(()) => change(&env, &id, |e| {
                    if e.stage == Stage::Taking {
                        (e.stage, e.fault) = (Stage::Taken, 0);
                    }
                }),
                Err(why) => doubt(&env, &id).and(Err(why)),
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
    use feather_common::{log, torrents};
    use std::io;
    use std::os::unix::fs::{fchown, PermissionsExt};

    /// More files than any real torrent has. The list of 4 MB that may be sent to us names fewer
    const MANY: u32 = 400_000;
    const DEEP: u32 = 64;
    /// So long, in quarters of a second, we wait until Transmission has closed what is complete. The file helper copies what is
    /// still open, and that would write a large file twice
    const PATIENCE: u32 = 80;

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
        let mut patience = PATIENCE;
        let r = folder(env, home, id).and_then(|d| all(&d, owner, 0, &mut 0, &mut patience).and_then(|()| d.sync()));
        kernel::step_back(false);
        r
    }

    fn all(d: &Dir, owner: (u32, u32), depth: u32, count: &mut u32, patience: &mut u32) -> io::Result<()> {
        for n in inside(d)? {
            *count += 1;
            if *count > MANY || depth > DEEP {
                return Err(io::Error::other("too many files in it"));
            }
            let s = d.stat(&n)?;
            if s.is_dir() {
                all(&d.dir(&n)?, owner, depth + 1, count, patience)?;
                continue;
            }
            // Whatever is there now, from here on it is this open file
            let f = if s.is_file() { d.file(&n)? } else { return Err(io::Error::other("something in it is not a file")) };
            if !stat_open(&f)?.is_file() {
                return Err(io::Error::other("something in it is not a file"));
            }
            fchown(&f, Some(owner.0), Some(owner.1))?;
            f.set_permissions(std::fs::Permissions::from_mode(0o664))?;
            while *patience > 0 && kernel::is_written(&f).unwrap_or(false) {
                *patience -= 1;
                std::thread::sleep(std::time::Duration::from_millis(250));
            }
            // Before anybody is told that it is ready
            f.sync_all()?;
        }
        Ok(())
    }

    /// The opposite of `take`, before a check: what is missing can be loaded again. And what is read next comes from the disk. A file
    /// that has a second name already belongs to somebody
    pub fn give_back(env: &Env, home: &str, id: &str) -> io::Result<()> {
        let d = match folder(env, home, id) {
            Err(e) if e.kind() == io::ErrorKind::NotFound => return Ok(()),
            d => d?,
        };
        let user = env.id("/etc/passwd", torrents::USER).ok_or_else(|| io::Error::other("its account is missing"))?;
        let group = stat_open(&d)?.gid;
        back(&d, (user, group), 0)
    }

    fn back(d: &Dir, owner: (u32, u32), depth: u32) -> io::Result<()> {
        for n in inside(d)? {
            let s = d.stat(&n)?;
            if s.is_dir() && depth < DEEP {
                back(&d.dir(&n)?, owner, depth + 1)?;
            }
            if !s.is_file() {
                continue;
            }
            let f = d.file(&n)?;
            let s = stat_open(&f)?;
            if !s.is_file() || s.links != 1 {
                continue;
            }
            // What is not written yet cannot be read from the disk. Its error is no news
            let _ = f.sync_all();
            kernel::forget(&f);
            f.set_permissions(std::fs::Permissions::from_mode(0o644))?;
            if s.uid != owner.0 {
                fchown(&f, Some(owner.0), Some(owner.1))?;
            }
        }
        Ok(())
    }

    /// Before Transmission deletes a download, it moves all of it into a folder `NAME__XXXXXX`, where nobody else can look in. It never comes
    /// back to one that is left from a power cut. What a torrent brings along is not closed like this
    fn closed(d: &Dir, n: &[u8]) -> bool {
        n.len() >= 8 && n[n.len() - 8..].starts_with(b"__") && d.stat(n).is_ok_and(|s| s.is_dir() && s.mode & 0o777 == 0o700)
    }

    pub fn half_deleted(env: &Env, home: &str, id: &str) -> bool {
        folder(env, home, id).is_ok_and(|d| inside(&d).is_ok_and(|all| all.iter().any(|n| closed(&d, n))))
    }

    /// Deletes what lies in there, or `all`. That folder is the last one: if the power fails again, it still says what was going on
    pub fn finish(env: &Env, home: &str, id: &str, all: bool) -> io::Result<()> {
        let d = folder(env, home, id)?;
        let (last, first): (Vec<_>, Vec<_>) = inside(&d)?.into_iter().partition(|n| closed(&d, n));
        first.iter().filter(|_| all).chain(&last).try_for_each(|n| remove(&d, n, 0))?;
        d.sync()
    }

    /// Deletes everything in this folder of ours
    pub fn empty(env: &Env, home: &str, dir: &str) -> io::Result<()> {
        let d = match Dir::top(&env.path(home))?.dir(dir.as_bytes()) {
            Err(e) if e.kind() == io::ErrorKind::NotFound => return Ok(()),
            d => d?,
        };
        inside(&d)?.iter().try_for_each(|n| remove(&d, n, 0))
    }

    /// Deletes one thing, and it is gone from the disk afterwards
    pub fn delete(env: &Env, home: &str, dir: &str, name: &str) -> io::Result<()> {
        let d = Dir::top(&env.path(home))?.dir(dir.as_bytes())?;
        match remove(&d, name.as_bytes(), 0) {
            Err(e) if e.kind() == io::ErrorKind::NotFound => Ok(()),
            r => r.and_then(|()| d.sync()),
        }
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

/// For the service, right before Transmission starts. If this does not work, it must not start
#[cfg(target_os = "linux")]
pub fn prepare(env: &Env, begun: &str) -> Res<String> {
    let turn = env.lock()?;
    if !env.is_mounted(DATA[0]) {
        return Err(NO_DISK.into());
    }
    let way = vpn::same(env, begun)?;
    let home = format!("{HOME}/{}", way.name());
    // Each folder belongs to one way for good
    if !env.has(&format!("{home}/way")) {
        env.write(&format!("{home}/way"), begun, 0o600, None)?;
    }
    // The power has failed, or the program has crashed. Then what Transmission has written down may be more than what has reached the
    // disk. That stands in the list before anything else goes on, and stays there until each check has come to its end
    let running = format!("{home}/running");
    let clean = match fs::read_to_string(env.path(&running)) {
        Ok(t) => t.trim() == "no",
        Err(e) => e.kind() == std::io::ErrorKind::NotFound,
    };
    let mut all = list(env)?;
    let before = all.clone();
    let mut half = vec![];
    for e in &mut all {
        if !clean && hand::half_deleted(env, &home, &e.id) {
            // The owner has all of a ready one, or did not want it any more. Of another one a part is missing now
            half.push((e.id.clone(), e.stage == Stage::Ready));
            e.kept = false;
            if e.stage == Stage::Taken {
                (e.stage, e.ino, e.dir, e.gone) = (Stage::Loading, 0, 0, false);
            }
        }
        if e.stage == Stage::Taking || !clean && e.stage == Stage::Loading {
            (e.stage, e.check) = (Stage::Loading, true);
        }
        // After a start, a check that has to wait for a while begins at once
        e.fault = e.fault.min(1);
    }
    if all != before {
        store(env, &all)?;
    }
    for (id, ready) in half {
        match hand::finish(env, &home, &id, ready) {
            Ok(()) if ready => hand::forget(env, &home, &id),
            Ok(()) => {}
            Err(e) => log!("feather-ctl: a download that was being deleted when the power failed: {e}"),
        }
    }
    all.iter().filter(|e| e.stage == Stage::Loading && e.check).for_each(|e| fresh(env, &e.id));
    let bad = |what: &'static str| move |e: std::io::Error| failed(what, &e);
    // Another key or server: nothing of what others could know us by goes on
    let (now, known) = (vpn::seen_as(env, way), format!("{home}/identity"));
    if now.as_deref().map(str::trim) != Some(env.read(&known).unwrap_or_default().trim()) {
        hand::delete(env, &home, "state", "dht.dat").map_err(bad("the number for others"))?;
        env.write(&known, &now.unwrap_or_default(), 0o600, None)?;
    }
    // What has not got a folder of its own yet has nothing in it that counts
    hand::empty(env, &home, "files/new").map_err(bad("the folder for new downloads"))?;
    env.write(&running, "yes\n", 0o600, None)?;
    publish(env)?;
    drop(turn);
    // Without an answer, `lost` says that nobody has looked, and everything is checked once more
    let _ = crate::serve::ask_downloads(env, crate::serve::BEGIN);
    Ok(String::new())
}

/// The settings of Transmission, which it finds in its world
#[cfg(target_os = "linux")]
fn settings(s: &Set, way: Way) -> String {
    let (yes, no) = (|| Json::Bool(true), || Json::Bool(false));
    let limit = |n: u32| (Json::num(n), Json::Bool(n > 0));
    let (down, up) = (limit(s.speed), limit(s.up));
    obj! {
        "bind_address_ipv4": Json::str("0.0.0.0"),
        "cache_size_mib": Json::num(0),
        "dht_enabled": yes(),
        "download_dir": Json::str("/files/new"),
        "download_queue_enabled": yes(),
        "download_queue_size": Json::num(5),
        // Inside of the VPN everything is encrypted already, a second time only costs the processor
        "encryption": Json::str(if way == Way::Open { "preferred" } else { "allowed" }),
        "idle_seeding_limit_enabled": no(),
        "incomplete_dir_enabled": no(),
        "lpd_enabled": no(),
        "message_level": Json::num(1),
        "peer_limit_global": Json::num(120),
        "peer_limit_per_torrent": Json::num(40),
        "peer_port": Json::num(51413),
        "pex_enabled": yes(),
        "port_forwarding_enabled": no(),
        "preallocation": Json::num(1),
        "preferred_transports": Json::Arr(vec![Json::str("tcp")]),
        "ratio_limit_enabled": no(),
        // Nobody sees a half one here. A torrent with "x" and "x.part" in it would lose one of them
        "rename_partial_files": no(),
        "reqq": Json::num(100),
        "rpc_authentication_required": no(),
        "rpc_bind_address": Json::str("unix:/run/rpc.sock"),
        "rpc_enabled": yes(),
        "rpc_host_whitelist_enabled": no(),
        "rpc_socket_mode": Json::str("0770"),
        "rpc_whitelist_enabled": no(),
        "script_torrent_done_enabled": no(),
        "seed_queue_enabled": no(),
        "speed_limit_down": down.0,
        "speed_limit_down_enabled": down.1,
        "speed_limit_up": up.0,
        "speed_limit_up_enabled": up.1,
        // One whose note was lost in a power cut would begin again by itself, and in the wrong folder. featherd starts them all
        "start_added_torrents": no(),
        "umask": Json::str("022"),
        "upload_slots_per_torrent": Json::num(8),
    }
    .text()
}

/// Are the folders in that small world those of this way?
#[cfg(target_os = "linux")]
fn fits(env: &Env, way: Way) -> Res<()> {
    use std::os::unix::fs::MetadataExt;
    let home = format!("{HOME}/{}", way.name());
    let which = |p: String| fs::metadata(env.path(&p)).map(|m| (m.dev(), m.ino())).ok();
    let same = |d: &str| which(format!("{home}/{d}")).is_some_and(|m| which(format!("{}/{d}", torrents::WORLD)) == Some(m));
    if env.read(&format!("{home}/way")).as_deref() == Some(way.name()) && same("state") && same("files") {
        return Ok(());
    }
    Err("The folders of the downloads do not belong to the way that was chosen.".into())
}

/// The last step of the service `torrents`: becomes Transmission, in a world that has nothing but itself. The folder of it was
/// made by `/usr/lib/feather/torrents`, for the way `begun`. Never returns if it works.
#[cfg(target_os = "linux")]
pub fn enter(env: &Env, begun: &str) -> Res<String> {
    use feather_common::kernel::{Memory, World};
    let id = |file: &str| env.id(file, torrents::USER).filter(|n| *n > 0);
    let (Some(uid), Some(gid)) = (id("/etc/passwd"), id("/etc/group")) else {
        return Err(format!("The account {} is missing.", torrents::USER).into());
    };
    // If the NAS runs out of memory, this one goes first
    let _ = fs::write("/proc/self/oom_score_adj", "800");
    // The network that belongs to the choice of the owner, and the folders that belong to this network, or nothing starts
    let way = vpn::same(env, begun)?;
    vpn::world::enter(env, way)?;
    fits(env, way)?;
    let settings = settings(&set(env), way);
    let own = [("/state/settings.json", &settings[..])];
    let world = World {
        name: "torrents", root: env.path(torrents::WORLD), uid, gid, nice: 19, files: 512, threads: 32,
        memory: Memory::Addresses(160 << 20), with_parent: false, own: &own,
    };
    let args = [c"transmission-daemon", c"-f", c"-g", c"/state"];
    let e = world.become_program(c"/bin/transmission-daemon", &args, &[c"TR_SAVE_VERSION_FORMAT=5", c"HOME=/state", c"CURL_CA_BUNDLE=/etc/ssl/cert.pem"]);
    Err(format!("Transmission could not be started: {e}").into())
}

#[cfg(all(test, target_os = "linux"))]
mod tests {
    use super::*;

    #[test]
    fn settings_of_transmission() {
        let of = |speed, up, way| Json::parse(&settings(&Set { speed, up, ..Default::default() }, way)).unwrap();
        let j = of(0, 500, Way::Open);
        assert_eq!((j.get("speed_limit_down_enabled").as_bool(), j.get("speed_limit_up").as_u64(), j.get("speed_limit_up_enabled").as_bool()), (Some(false), Some(500), Some(true)));
        assert_eq!((j.get("encryption").as_str(), j.get("rpc_bind_address").as_str()), (Some("preferred"), Some("unix:/run/rpc.sock")));
        let j = of(7, 0, Way::Vpn);
        assert_eq!((j.get("speed_limit_down").as_u64(), j.get("speed_limit_down_enabled").as_bool(), j.get("speed_limit_up_enabled").as_bool()), (Some(7), Some(true), Some(false)));
        // Inside of the VPN
        assert_eq!(j.get("encryption").as_str(), Some("allowed"));
        for k in ["port_forwarding_enabled", "lpd_enabled", "script_torrent_done_enabled", "rename_partial_files", "start_added_torrents"] {
            assert_eq!(j.get(k).as_bool(), Some(false), "{k}");
        }
    }
}

//! Shares, users, the page's password, name, network and power. Every function checks its own input
//! again, whatever the web page did.

use crate::env::{failed, now, Env};
#[cfg(target_os = "linux")]
use crate::marks;
use crate::{again, clock, disks, folders, job, torrents};
use feather_common::cmd::{secret_lines, Cmd, Vpn};
use feather_common::conf::Conf;
use feather_common::files::TICK;
use feather_common::json::Json;
#[cfg(target_os = "linux")]
use feather_common::kernel::{set_time, stat_open, stat_path};
use feather_common::settings::{self, Net, Settings};
use feather_common::shares::{self, Access, Level, BIN, DATA, FILE_OWNER, MAX_USERS};
use feather_common::util::{files, random, same};
use feather_common::{names, obj, password, Msg, Res};
use std::fs;
use std::path::{Path, PathBuf};
use std::time::Duration;

pub const CONF: &str = "/etc/ksmbd/ksmbd.conf";
pub const USERS: &str = "/etc/ksmbd/ksmbdpwd.db";
pub const ADMIN: &str = "/etc/feather/admin";
pub const CODE: &str = "/etc/feather/setup-code";
pub const DONE: &str = "/etc/feather/setup-done";
pub const NET: &str = "/etc/feather/network";
/// An address that somebody has chosen but that was not tried yet. A file of its own, so that a wrong one
/// can never be what the NAS starts with
pub const WANTED: &str = "/etc/feather/network.wanted";
pub const HOST: &str = "/etc/hostname";
pub const LOOK: &str = "/etc/feather/look";
/// Written when somebody presses the button on the front during setup
pub const CLAIM: &str = "/run/feather/claim";
pub const CLAIM_SECONDS: u64 = 300;
/// Exists while a new address waits for its first visitor
pub const TRIAL: &str = "/run/feather/network.good";
/// The kernel's file server ends all connections of the person whose name is written here. After that, nothing of them is under way
/// any more
const END: &str = "/sys/class/ksmbd-control/end_sessions";
const SHORT: Duration = Duration::from_secs(20);
pub const NOT_KEPT: &str = "Done. But the NAS could not store its settings, so the change may be lost at the next start.";

pub fn run(env: &Env, cmd: &Cmd, stdin: &str) -> Res<String> {
    let secrets = secret_lines(stdin, cmd.secrets())?;
    // Takes the lock itself: signing out waits for a server, and the service needs the lock meanwhile
    if let Cmd::Tailscale(t) = cmd {
        #[cfg(target_os = "linux")]
        return crate::tailscale::run(env, t);
        #[cfg(not(target_os = "linux"))]
        return Err(format!("{t:?}: only on the NAS.").into());
    }
    let _lock = env.lock()?;
    // These have nothing to do with people and file sharing, and one comes for each download
    if let Cmd::Torrents(d) = cmd {
        return torrents::run(env, d);
    }
    if *cmd == Cmd::UsbStop {
        return pick_stop(env);
    }
    let r = match cmd {
        // Nobody is asked for the disk if there is only one. Of two separate ones, that can be the second
        Cmd::ShareAdd { name, second, access } => share_add(env, name, (*second || env.open(DATA[0]).is_err() && env.is_mounted(DATA[1])) as usize, access),
        Cmd::ShareRename { old, new } => edit(env, |c, _| shares::rename(c, old, new)).inspect(|_| torrents::renamed(env, old, new)),
        Cmd::ShareRemove { name } => edit(env, |c, _| shares::remove(c, name)),
        Cmd::ShareAccess { name, access } => {
            known_users(env, access)?;
            edit(env, |c, _| shares::set_access(c, name, access))
        }
        Cmd::FolderAccess { share, path, access } => folders::set(env, share, path, Some(access)),
        Cmd::FolderSame { share, path } => folders::set(env, share, path, None),
        Cmd::BinPrepare { share, path } => folders::prepare_bin(env, share, path),
        Cmd::ShareBin { name, on } => bin_switch(env, name, *on),
        Cmd::ShareEmptyBin { name, sure } => bin_empty(env, vec![(name.clone(), bin_path(env, name)?)], if *sure { Ruled::Too } else { Ruled::Stay }),
        Cmd::BinEmpty { sure: Some((question, names)) } => {
            // Before the first one is touched: all of them have to be there
            bin_empty(env, names.iter().map(|n| Ok((n.clone(), bin_path(env, n)?))).collect::<Res<_>>()?, Ruled::Only(*question))
        }
        Cmd::BinEmpty { sure: None } => {
            let all = shares::list(&load(env)?, &[]);
            // One that was set up by hand has no recycle bin of ours
            bin_empty(env, all.iter().filter_map(|s| Some((s.name.clone(), bin_path(env, &s.name).ok()?))).collect(), Ruled::Stay)
        }
        Cmd::UserAdd { name, access } => user_add(env, name, secrets[0], access),
        Cmd::UserRemove { name } => user_remove(env, name),
        Cmd::UserPasswd { name } => user_passwd(env, name, secrets[0]),
        Cmd::UserAccess { name, access } => {
            known_users(env, &one(name))?;
            edit(env, |c, users| shares::set_user_access(c, name, access, users))
        }
        Cmd::AdminSetup { name } => admin_setup(env, name, secrets[0], secrets[1]),
        Cmd::AdminPasswd => admin_passwd(env, secrets[0], secrets[1]),
        Cmd::HostName { name } => host_name(env, name),
        Cmd::Look { name } => env.write(LOOK, &format!("{name}\n"), 0o644, None).map(|()| String::new()),
        Cmd::Network { net } => network(env, net),
        Cmd::NetworkKeep => match env.run("network", &["confirm"], SHORT) {
            Some(r) if !r.ok() => Err(r.why("The new address could not be stored.")),
            _ => Ok(String::new()),
        },
        // The script "healthy" waits for this file and confirms the start, but only if everything else works too
        Cmd::StartKeep => env.write("/run/feather/reached", "", 0o644, None).map(|()| String::new()),
        Cmd::NoteRead { text } => note_read(env, text),
        Cmd::DisksRetry => disks::retry(env),
        Cmd::DisksScan => disks::scan(env).map(|_| String::new()),
        Cmd::DisksPlan { mode, disks } => disks::plan(env, *mode, disks),
        Cmd::DisksCreate { token, files } => {
            // After setup, a stolen session must not be enough to erase anything
            if env.has(DONE) {
                check_admin(env, secrets[0])?;
            }
            disks::create(env, token, *files)
        }
        Cmd::DisksAdopt { id } => disks::adopt(env, id),
        Cmd::DisksSpeed { disk } => disks::speed(env, disk),
        Cmd::DisksCheck => disks::check(env).map(|()| String::new()),
        Cmd::SetupFinish => finish(env),
        Cmd::UpdatesCheck => update_check(env),
        Cmd::UpdatesInstall => update_install(env),
        Cmd::UpdatesUndo => update_undo(env),
        Cmd::UsbCopy => usb_copy(env, false),
        Cmd::UsbWhen { when } => env.write(USB, &format!("{when}\n"), 0o644, None).map(|()| String::new()),
        Cmd::Signing { which } => signing(env, which),
        Cmd::PowerRestart => power(env, "reboot"),
        Cmd::PowerOff => power(env, "poweroff"),
        Cmd::RescueOnce => rescue(env),
        Cmd::Torrents(_) | Cmd::Tailscale(_) | Cmd::UsbStop => Ok(String::new()),
        #[cfg(target_os = "linux")]
        Cmd::Vpn(v) => crate::vpn::run(env, v, secrets.first().unwrap_or(&"")),
        #[cfg(not(target_os = "linux"))]
        Cmd::Vpn(_) => Err("Only on the NAS.".into()),
    };
    // Accounts can be made in several places. A new one gets its number here, and the file server hears of it
    let r = match apply_people(env) {
        Ok(true) => {
            let warn = reload(env);
            r.map(|m| if m.is_empty() { warn } else { m })
        }
        Ok(false) => r,
        Err(e) => r.and(Err(e)),
    };
    // Also after a failure: part of the change may have been made
    if let Err(e) = publish(env) {
        feather_common::log!("feather-ctl: {e}");
    }
    match r {
        // What is said about the key of the VPN is no reason to keep this back: it would be there again
        Ok(m) if !keep(env) && (m.is_empty() || matches!(cmd, Cmd::Vpn(Vpn::File | Vpn::Forget))) => {
            Ok(if m.is_empty() { NOT_KEPT.into() } else { format!("{m} {}", NOT_KEPT.trim_start_matches("Done. ")) })
        }
        r => r,
    }
}

/// True if something was new, and the file server has to read it.
pub fn apply_people(env: &Env) -> Res<bool> {
    folders::sync_people(env, &users(env))
}

/// Before the services start. The first time with this version, everybody gets a number.
pub fn start_people(env: &Env) -> Res<String> {
    if let Err(e) = clock::begin(env, now()) {
        feather_common::log!("feather-ctl: clock: {e}");
    }
    let before = folders::people(env);
    apply_people(env)?;
    if before != folders::people(env) {
        keep(env);
    }
    Ok(String::new())
}

/// Notes are about something that is over. They stay until somebody has read them: those in `/etc` also over restarts.
fn note_read(env: &Env, text: &str) -> Res<String> {
    for dir in ["/etc/feather/notes", "/run/feather/notes"] {
        for e in fs::read_dir(env.path(dir)).into_iter().flatten().flatten() {
            let first = fs::read_to_string(e.path()).ok().and_then(|t| t.lines().next().map(|l| l.trim().to_string()));
            if first.as_deref() == Some(text) {
                let _ = fs::remove_file(e.path());
            }
        }
    }
    Ok(String::new())
}

/// The system runs from memory. This stores `/etc/feather` and the other settings for the next start.
pub fn keep(env: &Env) -> bool {
    // Before the disks are set up there may be no place to store anything. And while a new address is
    // on trial nothing may be stored, else a wrong one would survive a restart
    if env.has(TRIAL) || env.read("/run/feather/settings").is_some_and(|s| s.trim() == "nowhere") {
        return true;
    }
    env.run("settings", &["save"], Duration::from_secs(60)).is_none_or(|r| r.ok())
}

// --- Shares ---------------------------------------------------------------------------------

fn load(env: &Env) -> Res<Conf> {
    let text = match fs::read(env.path(CONF)) {
        Ok(b) => String::from_utf8(b).map_err(|_| Msg::Borrowed("The file-sharing settings are damaged."))?,
        Err(e) if e.kind() == std::io::ErrorKind::NotFound => String::new(),
        Err(e) => return Err(failed(CONF, &e)),
    };
    let c = Conf::parse(&text);
    if let Some(n) = c.bad_line() {
        return Err(format!("Line {n} of {CONF} is not valid. Correct it by hand first.").into());
    }
    Ok(c)
}

/// Changes the settings of ksmbd and tells it to read them again. Whoever can do less now is disconnected.
fn edit(env: &Env, change: impl FnOnce(&mut Conf, &[String]) -> Res<()>) -> Res<String> {
    let (warn, lost) = edit_only(env, change)?;
    if lost.is_empty() {
        return Ok(warn);
    }
    disconnect(env, &lost, true).map(|()| String::new())
}

/// The same without the last step. The caller has to disconnect the people that come back.
fn edit_only(env: &Env, change: impl FnOnce(&mut Conf, &[String]) -> Res<()>) -> Res<(String, Vec<String>)> {
    let mut c = load(env)?;
    let before = c.clone();
    let users = users(env);
    change(&mut c, &users)?;
    // Last safety net: ksmbd would drop every share if one line were wrong
    if c.bad_line().is_some() {
        return Err("The NAS could not save the change.".into());
    }
    if c != before {
        env.write(CONF, &c.text(), 0o644, None)?;
    }
    Ok((reload(env), shares::lost(&shares::list(&before, &users), &shares::list(&c, &users))))
}

/// Ends all connections of these people, and nobody else's. When this returns, nothing that they have asked for is still being read
/// or written. What they do next counts by the new rules.
///
/// `accounts`: accounts or shares have changed, so the file server has to know the new ones first. Else somebody could sign in
/// again with the old ones right after. If any of this is not certain, the whole file server starts again, for everybody.
pub fn disconnect(env: &Env, who: &[String], accounts: bool) -> Res<()> {
    if who.is_empty() || !env.has("/run/ksmbd.lock") {
        return Ok(());
    }
    // "sharing" asks it for its folders. It answers that only after it has read everything that was changed before
    let knows = || !accounts || (reload(env).is_empty() && env.run("sharing", &[], SHORT).is_some_and(|r| r.ok()));
    let end = |name: &String| match fs::write(env.path(END), name) {
        Ok(()) => true,
        Err(e) => {
            feather_common::log!("feather-ctl: {name} is still connected: {e}");
            false
        }
    };
    if env.has(END) && knows() && at_once(who, end) {
        return Ok(());
    }
    // Stored first: this takes a moment, and if it does not work, the NAS is to be restarted. The old rights must not be back then
    keep(env);
    // The kernel waits for the last request of everybody. One that hangs can take 35 s, and "sv" alone gives up after 7
    if env.run("sv", &["-w", "45", "restart", "ksmbd"], Duration::from_secs(50)).is_some_and(|r| r.ok()) {
        return Ok(());
    }
    Err(format!("The change is saved, but {} may still be connected. Restart the NAS to be sure.", who.join(", ")).into())
}

/// Does this for everybody at the same time: it can take seconds for one of them, and nobody else shall go on for that long.
/// True if it is true for all.
pub fn at_once(who: &[String], what: impl Fn(&String) -> bool + Sync) -> bool {
    let what = &what;
    std::thread::scope(|s| {
        let all: Vec<_> = who.iter().map(|name| std::thread::Builder::new().spawn_scoped(s, move || what(name))).collect();
        // Every result, not only those up to the first failure
        let done: Vec<bool> = all.into_iter().map(|t| t.is_ok_and(|t| t.join().unwrap_or(false))).collect();
        done.iter().all(|d| *d)
    })
}

/// A change and the `disconnect` after it. If the change has failed, that is what the page has to say.
pub fn both(change: Res<String>, ended: Res<()>) -> Res<String> {
    let said = change?;
    ended.map(|()| said)
}

fn reload(env: &Env) -> String {
    if !env.has("/run/ksmbd.lock") {
        return String::new();
    }
    match env.run("ksmbd.control", &["--reload"], SHORT) {
        Some(r) if r.ok() => String::new(),
        _ => "Saved. File sharing did not notice, so restart the NAS to use the change.".into(),
    }
}

fn users(env: &Env) -> Vec<String> {
    shares::users(&env.read(USERS).unwrap_or_default())
}

fn one(user: &str) -> Access {
    vec![(user.to_string(), Level::Read)]
}

pub fn known_users(env: &Env, access: &Access) -> Res<()> {
    let all = users(env);
    match access.iter().find(|(u, _)| !all.contains(u)) {
        Some((u, _)) => Err(format!("{u} does not exist any more.").into()),
        None => Ok(()),
    }
}

/// User and group that own all shared files. ksmbd refuses to start if they are missing.
pub fn owner(env: &Env) -> Res<(u32, u32)> {
    match (env.id("/etc/passwd", FILE_OWNER), env.id("/etc/group", FILE_OWNER)) {
        (Some(u), Some(g)) => Ok((u, g)),
        _ => {
            feather_common::log!("feather-ctl: the account {FILE_OWNER} is missing");
            Err("This system is not set up for folders yet.".into())
        }
    }
}

pub fn share_add(env: &Env, name: &str, disk: usize, access: &Access) -> Res<String> {
    known_users(env, access)?;
    let (uid, gid) = owner(env)?;
    env.open(DATA[disk])?;
    let path = format!("{}/{}", DATA[disk], names::share(name)?);
    let mut note = String::new();
    let warn = edit(env, |c, _| {
        shares::add(c, name, &path, access)?;
        note = with_bin(env, &path, uid, gid)?;
        Ok(())
    })?;
    Ok(if warn.is_empty() { note } else { warn })
}

/// A new folder starts with a recycle bin, so that nobody has to think of it beforehand
fn with_bin(env: &Env, path: &str, uid: u32, gid: u32) -> Res<String> {
    let note = folder(&env.path(path), uid, gid)?;
    if note.is_empty() && has_bin(env) {
        if let Err(e) = folder(&env.path(path).join(BIN), uid, gid) {
            feather_common::log!("feather-ctl: no recycle bin in {path}: {e}");
        }
    }
    Ok(note)
}

/// New disks are empty, but the settings still have the shared folders and who may use them. So they are made anew, and nobody has to add them again.
/// `one`: there is a single data area now. What was on the second disk before gets its place there
pub fn folders_again(env: &Env, one: bool) -> Res<()> {
    let (uid, gid) = owner(env)?;
    edit(env, |c, users| {
        for s in shares::list(c, users).iter().filter(|s| shares::inside_data(&s.path)) {
            let mut path = s.path.trim_end_matches('/').to_string();
            if let Some(rest) = path.strip_prefix(DATA[1]).filter(|r| one && r.starts_with('/')) {
                let first = format!("{}{rest}", DATA[0]);
                // Two people would find the files of each other
                if shares::list(c, users).iter().any(|o| o.path.trim_end_matches('/').eq_ignore_ascii_case(&first)) {
                    continue;
                }
                c.set(&s.name, "path", &first)?;
                path = first;
            }
            let ready = DATA.iter().any(|d| path.strip_prefix(d).is_some_and(|r| r.starts_with('/')) && env.is_mounted(d));
            if ready && !env.has(&path) {
                if let Err(e) = with_bin(env, &path, uid, gid) {
                    feather_common::log!("feather-ctl: {path} was not made: {e}");
                }
            }
        }
        Ok(())
    })
    .map(|_| ())
}

/// Old disks were opened. One of two separate disks may lie in the other place now, so the shared folders that are on it go along. Only if nothing is
/// at the place that they had
pub fn folders_follow(env: &Env) -> Res<()> {
    edit(env, |c, users| {
        for s in shares::list(c, users) {
            let path = s.path.trim_end_matches('/');
            let places = [(DATA[0], DATA[1]), (DATA[1], DATA[0])];
            let Some((rest, other)) = places.iter().find_map(|(d, o)| path.strip_prefix(d).filter(|r| r.starts_with('/')).map(|r| (r, o))) else { continue };
            let new = format!("{other}{rest}");
            let there = env.is_mounted(other) && fs::symlink_metadata(env.path(&new)).is_ok_and(|m| m.is_dir());
            if there && !env.has(path) && !shares::list(c, users).iter().any(|o| o.path.trim_end_matches('/').eq_ignore_ascii_case(&new)) {
                c.set(&s.name, "path", &new)?;
            }
        }
        Ok(())
    })
    .map(|_| ())
}

/// Makes the folder of a new share. A folder that is already there is used as it is.
fn folder(p: &Path, uid: u32, gid: u32) -> Res<String> {
    match fs::create_dir(p) {
        Ok(()) => {
            if let Err(e) = own(p, uid, gid) {
                let _ = fs::remove_dir(p);
                return Err(failed("new folder", &e));
            }
            Ok(String::new())
        }
        Err(e) if e.kind() == std::io::ErrorKind::AlreadyExists => {
            // A link could lead out of the shared folders
            let m = fs::symlink_metadata(p).map_err(|e| failed("folder", &e))?;
            if !m.is_dir() {
                return Err("There is already something else with that name on the disk.".into());
            }
            #[cfg(unix)]
            if std::os::unix::fs::MetadataExt::uid(&m) != uid {
                return Ok("This folder was already on the disk. Its files belong to another account, so people may not be able to open them.".into());
            }
            Ok("This folder was already on the disk, with its files.".into())
        }
        Err(e) => Err(failed("new folder", &e)),
    }
}

/// Gives a new folder to the account that owns all shared files. Nobody else can look inside, also not
/// the web page.
#[cfg(unix)]
fn own(p: &Path, uid: u32, gid: u32) -> std::io::Result<()> {
    use std::os::unix::fs::{fchown, PermissionsExt};
    let (f, _) = hold(p)?;
    fchown(&f, Some(uid), Some(gid))?;
    f.set_permissions(fs::Permissions::from_mode(0o770))?;
    // The settings do not go through this file system. After a power cut they would name a folder that is not there
    f.sync_all()
}

#[cfg(not(unix))]
fn own(_: &Path, _: u32, _: u32) -> std::io::Result<()> {
    Ok(())
}

// --- Recycle bin ----------------------------------------------------------------------------

/// True once the kernel moves deleted files. Until then nobody is offered a bin that does nothing.
fn has_bin(env: &Env) -> bool {
    env.has("/sys/module/ksmbd/parameters/recycle_bin") || Settings::load(&env.root).recycle_bin
}

/// Clients do not see a recycle bin with this attribute, see `kernel/patches/shares/README.md`
#[cfg(target_os = "linux")]
fn hide(bin: &Path) {
    use std::os::unix::ffi::OsStrExt;
    let Ok(p) = std::ffi::CString::new(bin.as_os_str().as_bytes()) else { return };
    let name = c"trusted.feather-hidden".as_ptr();
    // SAFETY: both texts end with a zero byte, and the value has one byte.
    unsafe {
        if libc::lgetxattr(p.as_ptr(), name, std::ptr::null_mut(), 0) < 0 && libc::lsetxattr(p.as_ptr(), name, b"1".as_ptr().cast(), 1, 0) < 0 {
            let e = std::io::Error::last_os_error();
            // On a file system or for a user that cannot have it, Windows shows the folder. Nothing else is different
            if !matches!(e.raw_os_error(), Some(libc::EPERM | libc::EOPNOTSUPP | libc::EROFS)) {
                feather_common::log!("feather-ctl: the recycle bin stays visible: {e}");
            }
        }
    }
}

#[cfg(not(target_os = "linux"))]
fn hide(_: &Path) {}

/// Where a share is on the disk. Only for shares in the data area
pub fn share_folder(env: &Env, name: &str) -> Res<PathBuf> {
    let c = load(env)?;
    shares::find(&c, name)?;
    let path = c.get(name, "path").unwrap_or("");
    if !shares::inside_data(path) {
        return Err("This folder was set up by hand, so the page cannot change it.".into());
    }
    Ok(env.path(path))
}

/// Who may do what in a whole share
pub fn share_access(env: &Env, name: &str) -> Res<Access> {
    let all = shares::list(&load(env)?, &users(env));
    all.into_iter().find(|s| s.name.eq_ignore_ascii_case(name)).map(|s| s.access).ok_or("That folder does not exist any more.".into())
}

fn bin_path(env: &Env, name: &str) -> Res<PathBuf> {
    share_folder(env, name).map(|p| p.join(BIN))
}

fn is_real_dir(p: &Path) -> bool {
    fs::symlink_metadata(p).is_ok_and(|m| m.is_dir())
}

fn bin_switch(env: &Env, name: &str, on: bool) -> Res<String> {
    let p = bin_path(env, name)?;
    if on {
        if !has_bin(env) {
            return Err("This system has no recycle bin yet.".into());
        }
        let (uid, gid) = owner(env)?;
        return folder(&p, uid, gid).map(|_| String::new());
    }
    match fs::remove_dir(&p) {
        Err(e) if e.kind() == std::io::ErrorKind::NotFound => Ok(String::new()),
        Err(e) if e.kind() == std::io::ErrorKind::DirectoryNotEmpty => {
            Err("There are still files in the recycle bin. Empty it first.".into())
        }
        Err(e) => Err(failed("recycle bin", &e)),
        Ok(()) => Ok(String::new()),
    }
}

/// `bins`: names of the shared folders and where their bins are. The result has the question for the page and the names that it is about.
/// The page may be another one by then, or another person's, so it must not have to remember them
fn bin_empty(env: &Env, mut bins: Vec<(String, PathBuf)>, ruled: Ruled) -> Res<String> {
    bins.retain(|b| is_real_dir(&b.1));
    if bins.is_empty() {
        return Ok(String::new());
    }
    let (account, _) = owner(env)?;
    let (_, start) = times(env);
    job::start(env, "bin", "Emptying the recycle bin", move |env, _| {
        let asked = if let Ruled::Only(question) = ruled { Asked::read(env, question) } else { Asked::default() };
        let mut done = Emptied { account, ruled, asked, ..Emptied::default() };
        // One that cannot be read does not stop the others
        let (mut r, mut about) = (Ok(()), vec![]);
        for (name, p) in &bins {
            let before = done.with_rules.len();
            r = empty(p, None, MAX_DEPTH, &mut done).and(r);
            if done.with_rules.len() > before {
                about.push(Json::str(name));
            }
        }
        r.map_err(|e| failed("recycle bin", &e))?;
        let (n, left) = (done.files, bins.iter().any(|b| fs::read_dir(&b.1).is_ok_and(|mut d| d.next().is_some())));
        // Also if nothing is left: an old yes from another tab must not find an old question
        if !done.with_rules.is_empty() {
            // What this job itself has just changed was changed before the question
            std::thread::sleep(Duration::from_millis(2 * TICK));
            let (at, start_now) = times(env);
            done.ask.at = at;
            // Somebody has set the clock meanwhile: what was changed before looks as if it came later, or the other way round
            if start_now.abs_diff(start) > SAME_CLOCK {
                done.ask.all.clear();
            }
        }
        done.ask.write(env)?;
        if !done.with_rules.is_empty() {
            let (mut which, mut ask) = done.question();
            // Whoever says yes can read all of them. So many that they would not fit are more than anybody reads
            let names = done.with_rules.iter().take(1000).map(|n| Json::str(n)).collect();
            // Whoever said yes and is asked again should know why
            if matches!(ruled, Ruled::Only(_)) {
                const NEW: &str = "Something has come or changed since the question.";
                (which, ask) = (format!("{NEW} {which}"), format!("{NEW} {ask}"));
            }
            return Ok((format!("{} deleted from the recycle bin. {which}", files(n)), obj! { "ask": Json::str(ask), "names": Json::Arr(names), "bins": Json::Arr(about), "question": Json::str(&done.ask.at.to_string()) }));
        }
        let text = if matches!(ruled, Ruled::Only(_)) {
            format!("{} deleted from the recycle bin.", files(n))
        } else if left {
            format!("{} deleted from the recycle bin. The rest could not be deleted.", files(n))
        } else {
            format!("The recycle bin is empty. {} deleted.", files(n))
        };
        Ok((text, Json::Null))
    })
}

/// Opens a folder, but not a link to one. The path that comes back leads to exactly this folder, also when
/// somebody moves it or puts something else in its place.
#[cfg(unix)]
fn hold(dir: &Path) -> std::io::Result<(fs::File, PathBuf)> {
    use std::os::{fd::AsRawFd, unix::fs::OpenOptionsExt};
    let f = fs::OpenOptions::new().read(true).custom_flags(libc::O_DIRECTORY | libc::O_NOFOLLOW).open(dir)?;
    let here = format!("/proc/self/fd/{}", f.as_raw_fd());
    Ok((f, here.into()))
}

#[cfg(not(unix))]
fn hold(dir: &Path) -> std::io::Result<((), PathBuf)> {
    Ok(((), dir.into()))
}

/// 1 January 2026. A file that was deleted before that was deleted while the clock was wrong
pub const CLOCK_IS_RIGHT: u64 = 1_767_225_600;

/// Gives a file the time of now, as if it had been deleted now. Does not follow a link.
#[cfg(unix)]
fn renew(p: &Path) -> std::io::Result<()> {
    use std::os::unix::fs::OpenOptionsExt;
    let f = fs::OpenOptions::new().read(true).custom_flags(libc::O_NOFOLLOW | libc::O_NONBLOCK).open(p)?;
    // Changes nothing but the time of change
    f.set_permissions(f.metadata()?.permissions())
}

/// Somebody can also move a whole folder into the bin. Then only the folder itself gets a new time, and what
/// is in it may look as if it had been deleted long ago. So that counts from now on. Who it was and on which day is noted on each
/// file, because its own time does not say it any more.
#[cfg(target_os = "linux")]
fn renew_all(dir: &Path, depth: u32, account: u32, up: Option<marks::Event>) -> std::io::Result<()> {
    use std::os::unix::ffi::OsStrExt;
    let (f, here) = hold(dir)?;
    let event = marks::event(marks::get(&f, b""), &stat_open(&f)?, up);
    for e in fs::read_dir(&here)? {
        let name = e?.file_name();
        let p = here.join(&name);
        let m = fs::symlink_metadata(&p)?;
        if m.is_dir() && has_rules(&m, account) {
            continue;
        } else if m.is_dir() && depth > 0 {
            renew_all(&p, depth - 1, account, event)?;
        } else {
            renew_file(&f, name.as_bytes(), &p, event)?;
        }
    }
    // Later than its time of change, so that this is done only once
    set_time(&f, (now() as i64 + 5, 0))?;
    let seen = marks::Mark { who: 0, day: 0, at: marks::seconds() };
    marks::set(&f, b"", Some(event.map_or(seen, |e| e.mark())))
}

/// The time of now, but the person and the day stay
#[cfg(target_os = "linux")]
fn renew_file(dir: &fs::File, name: &[u8], p: &Path, event: Option<marks::Event>) -> std::io::Result<()> {
    let s = stat_path(p)?;
    let (who, day) = marks::deleted(marks::get(dir, name), &s, event);
    // A link gets the time of now with its note
    if s.is_file() {
        renew(p)?;
    }
    // A day from a clock that was wrong is none
    let day = if day < CLOCK_IS_RIGHT as i64 { 0 } else { day.try_into().unwrap_or(0) };
    // Without a name as well: from here on it is known how long it has been here
    marks::set(dir, name, Some(marks::Mark { who, day, at: marks::seconds() }))
}

/// Whether the tidying sees this folder for the first time. Nothing tells for certain how long the things in it have been there: it may
/// have come here as a whole, and their times are from before. So they get new ones
#[cfg(target_os = "linux")]
fn is_new(dir: &Path) -> bool {
    let Ok((f, _)) = hold(dir) else { return false };
    let Ok(s) = stat_open(&f) else { return false };
    marks::get(&f, b"").filter(|m| m.counts(&s)).is_none_or(|m| m.day == m.at)
}

/// Whether the tidying has seen this folder before that time
#[cfg(target_os = "linux")]
fn seen_before(dir: &Path, time: u64) -> bool {
    let Ok((f, _)) = hold(dir) else { return false };
    marks::get(&f, b"").is_some_and(|m| u64::from(m.at) <= time && stat_open(&f).is_ok_and(|s| m.counts(&s)))
}

/// An empty folder with rules of its own is not looked into. Its days begin with this note
#[cfg(target_os = "linux")]
fn note_empty(dir: &Path) {
    let Ok((f, here)) = hold(dir) else { return };
    let known = stat_open(&f).is_ok_and(|s| marks::get(&f, b"").is_some_and(|m| m.counts(&s)));
    if !known && fs::read_dir(here).is_ok_and(|mut d| d.next().is_none()) {
        let _ = marks::set(&f, b"", Some(marks::Mark { who: 0, day: 0, at: marks::seconds() }));
    }
}

/// Whether somebody has noted when this file came here, or the tidying itself
#[cfg(target_os = "linux")]
fn is_noted(dir: &fs::File, name: &[u8], p: &Path) -> bool {
    stat_path(p).is_ok_and(|s| marks::get(dir, name).is_some_and(|m| m.counts(&s)))
}

/// Folders inside folders. Each level keeps two files open, and nobody has that many
pub const MAX_DEPTH: u32 = 100;

/// The folder does not belong to the account of all shared files, see `common/src/rules.rs`
#[cfg(unix)]
fn has_rules(m: &fs::Metadata, account: u32) -> bool {
    std::os::unix::fs::MetadataExt::uid(m) != account
}

/// What `empty` does with folders that have rules of their own
#[derive(Clone, Copy, Default, PartialEq)]
pub enum Ruled {
    /// They stay, and are named
    #[default]
    Stay,
    /// Deleted like all the rest
    Too,
    /// For a yes to the question with this number: only the folders in `asked`. Neither they nor a folder on the way to them may have
    /// changed since, and in them only what was there at that time goes. The yes may come hours later, and what was deleted since then
    /// was not part of the question
    Only(u64),
}

/// Which folder this is: the disk, the number there, and `Stat::id`. As soon as a folder is deleted, the next new one can get its number,
/// but not its time of birth
type Key = (u64, u64, u64);

/// The folders with rules that the last question was about, and when it was asked, in nanoseconds. That is also its number, and a yes
/// says which question it belongs to. It is only in memory: after a restart the question comes once more
#[derive(Default)]
pub struct Asked {
    at: u64,
    all: Vec<Key>,
}

/// Hundredths of a second. The network corrects the clock all the time by very little: that is no jump
const SAME_CLOCK: u64 = 30;

const ASKED: &str = "/run/feather/bin-asked";

/// The clock in nanoseconds, and when the NAS started by that clock, in hundredths of a second. If the second one has changed, somebody has set the clock
fn times(env: &Env) -> (u64, u64) {
    let wall = feather_common::util::now_nanos();
    // "1000.52 900.10". The kernel always writes two digits
    let up = env.read("/proc/uptime").and_then(|t| t.split(' ').next()?.replace('.', "").parse::<u64>().ok()).unwrap_or(0);
    (wall, (wall / 10_000_000).saturating_sub(up))
}

impl Asked {
    /// Nothing if there was another question since, or if the clock was set: no time on the disk could be compared with the question
    fn read(env: &Env, question: u64) -> Asked {
        let text = env.read(ASKED).unwrap_or_default();
        let mut l = text.lines();
        let mut head = l.next().unwrap_or_default().split(' ').map(str::parse::<u64>);
        let (Some(Ok(at)), Some(Ok(start))) = (head.next(), head.next()) else { return Asked::default() };
        if at != question || start.abs_diff(times(env).1) > SAME_CLOCK {
            return Asked::default();
        }
        let one = |l: &str| {
            let mut w = l.split(' ');
            let mut n = || w.next()?.parse::<u64>().ok();
            Some((n()?, n()?, n()?))
        };
        Asked { at, all: l.filter_map(one).collect() }
    }

    fn write(&self, env: &Env) -> Res<()> {
        let all: String = self.all.iter().map(|(disk, number, id)| format!("{disk} {number} {id}\n")).collect();
        env.write(ASKED, &format!("{} {}\n{all}", self.at, times(env).1), 0o600, None)
    }
}

/// Without a time of birth `Stat::id` is 0. Then the number counts alone, together with the time of the question: a new folder has changed
/// after that. Else such a folder could never be deleted, the question would come again and again
#[cfg(target_os = "linux")]
fn key(dir: &fs::File) -> Option<Key> {
    let s = stat_open(dir).ok()?;
    Some((u64::from(s.dev.0) << 32 | u64::from(s.dev.1), s.ino, s.id()))
}

#[cfg(not(target_os = "linux"))]
fn key<T>(_: &T) -> Option<Key> {
    None
}

/// When it was changed or moved for the last time, in nanoseconds. If nobody knows, just now
#[cfg(target_os = "linux")]
fn changed(p: &Path, _: &fs::Metadata) -> i64 {
    stat_path(p).map_or(i64::MAX, |s| s.changed.0.saturating_mul(1_000_000_000).saturating_add(s.changed.1.into()))
}

#[cfg(all(unix, not(target_os = "linux")))]
fn changed(_: &Path, m: &fs::Metadata) -> i64 {
    use std::os::unix::fs::MetadataExt;
    m.ctime() * 1_000_000_000 + m.ctime_nsec()
}

#[cfg(not(unix))]
fn changed(_: &Path, _: &fs::Metadata) -> i64 {
    i64::MAX
}

/// What `empty` may do and has done
#[derive(Default)]
pub struct Emptied {
    /// User that owns all shared files
    pub account: u32,
    pub ruled: Ruled,
    pub asked: Asked,
    /// Now in a folder with rules, and only what is older than this may go, in nanoseconds
    pub inside: Option<i64>,
    /// The last change of a folder on the way from the bin to here. The bin itself does not count, it changes all the time. If a folder
    /// moves with all that is in it, only its own time tells
    pub way: Option<i64>,
    /// Files and folders
    pub gone: u64,
    pub files: u64,
    /// These are still there
    pub with_rules: Vec<String>,
    /// For the next question
    pub ask: Asked,
}

impl Emptied {
    /// Stays, and the next question names it
    #[cfg(unix)]
    fn stays(&mut self, name: &std::ffi::OsStr, key: Option<Key>) {
        self.ask.all.extend(key);
        self.with_rules.push(name.to_string_lossy().into_owned());
    }

    /// A sentence that says what is left, and the question for the page
    fn question(&self) -> (String, String) {
        const SHOWN: usize = 5;
        let all = &self.with_rules;
        let names = all.iter().take(SHOWN).map(String::as_str).collect::<Vec<_>>().join(", ");
        let more = if all.len() > SHOWN { format!(" and {} more", all.len() - SHOWN) } else { String::new() };
        if let [one] = &all[..] {
            return (
                format!("{one} has rules of its own and is still there."),
                format!("{one} has rules of its own for who can use it. Delete it for good as well?"),
            );
        }
        (
            format!("These folders have rules of their own and are still there: {names}{more}."),
            format!("These folders have rules of their own for who can use them: {names}{more}. Delete them for good as well?"),
        )
    }
}

/// Deletes what is in the folder and counts the files. `older` keeps files that were deleted after that
/// time. People can change the folder meanwhile, so this follows no links and nothing outside can be hit.
/// What cannot be deleted stays, and does not stop the rest.
///
/// This runs as root, so it gets into folders that are closed for the people who fill the bin. Whoever may change the folder
/// around such a one can move both into the bin, on purpose or by accident, and nothing on the disk tells for certain
/// whether it is that one or a place that the kernel has made for deleted files. So a folder with rules is left alone until the
/// owner says that it may go.
pub fn empty(dir: &Path, older: Option<u64>, depth: u32, done: &mut Emptied) -> std::io::Result<()> {
    let (_held, here) = hold(dir)?;
    // The open folder, not its name: that may belong to another one by now
    #[cfg(unix)]
    let m = _held.metadata()?;
    #[cfg(unix)]
    let own = has_rules(&m, done.account);
    #[cfg(not(unix))]
    let own = false;
    let only = matches!(done.ruled, Ruled::Only(_));
    let (around, way) = (done.inside, done.way);
    let time = changed(&here.join("."), &m);
    if own && around.is_none() {
        let key = key(&_held);
        let limit = i64::try_from(done.asked.at.saturating_sub(TICK * 1_000_000)).unwrap_or(0);
        let asked = (done.asked.all.iter().any(|a| Some(*a) == key) && time.max(way.unwrap_or(0)) < limit).then_some(limit);
        #[cfg(unix)]
        if done.ruled == Ruled::Stay || only && asked.is_none() {
            done.stays(dir.file_name().unwrap_or_default(), key);
            return Ok(());
        }
        done.inside = asked.or(Some(i64::MAX));
    }
    done.way = Some(way.map_or(0, |w| w.max(time)));
    let all = match fs::read_dir(&here) {
        Ok(all) => all,
        Err(e) => {
            (done.inside, done.way) = (around, way);
            return Err(e);
        }
    };
    for e in all.flatten() {
        if job::stopped() {
            (done.inside, done.way) = (around, way);
            return Err(std::io::Error::other("stopped"));
        }
        let p = here.join(e.file_name());
        let Ok(m) = fs::symlink_metadata(&p) else { continue };
        // It came here after the question
        if only && done.inside.is_some_and(|at| changed(&p, &m) >= at) {
            continue;
        }
        if m.is_dir() {
            #[cfg(target_os = "linux")]
            if older.is_some() && depth > 0 && !has_rules(&m, done.account) && is_new(&p) && renew_all(&p, depth - 1, done.account, None).is_err() {
                continue;
            }
            let before = done.gone;
            if depth > 0 {
                let _ = empty(&p, older, depth - 1, done);
            }
            #[cfg(unix)]
            let own = has_rules(&m, done.account);
            // An empty folder that somebody has deleted is a thing of its own
            if only && done.inside.is_none() && !own && done.gone == before {
                continue;
            }
            // Also an empty folder is something that somebody may want back
            #[cfg(target_os = "linux")]
            if older.is_some_and(|o| !seen_before(&p, o)) {
                note_empty(&p);
                continue;
            }
            // Fails if something is left inside, which is right
            match fs::remove_dir(&p) {
                Ok(()) => done.gone += 1,
                #[cfg(unix)]
                Err(_) if only && own && done.inside.is_none() => {
                    let key = hold(&p).ok().and_then(|(f, _)| key(&f));
                    if !done.ask.all.iter().any(|a| Some(*a) == key) {
                        done.stays(&e.file_name(), key);
                    }
                }
                Err(_) => {}
            }
            continue;
        }
        if only && done.inside.is_none() {
            continue;
        }
        // Moving a file into the bin sets its change time
        #[cfg(unix)]
        let ctime = changed(&p, &m).max(0) as u64 / 1_000_000_000;
        #[cfg(target_os = "linux")]
        let noted = is_noted(&_held, std::os::unix::ffi::OsStrExt::as_bytes(&*e.file_name()), &p);
        #[cfg(all(unix, not(target_os = "linux")))]
        let noted = true;
        // What is unsure stays, and its 30 days begin now
        #[cfg(unix)]
        if older.is_some() && (ctime < CLOCK_IS_RIGHT || !noted) {
            #[cfg(target_os = "linux")]
            let _ = renew_file(&_held, std::os::unix::ffi::OsStrExt::as_bytes(&*e.file_name()), &p, None);
            #[cfg(not(target_os = "linux"))]
            let _ = renew(&p);
            continue;
        }
        #[cfg(unix)]
        let keep = older.is_some_and(|o| ctime > o);
        #[cfg(not(unix))]
        let keep = older.is_some();
        if !keep && fs::remove_file(&p).is_ok() {
            done.files += 1;
            done.gone += 1;
        }
    }
    (done.inside, done.way) = (around, way);
    Ok(())
}

/// Deletes files that have been in a bin for 30 days, if the clock can be trusted for that.
pub fn tidy_bins(env: &Env) {
    let (Ok(c), Ok((account, _))) = (load(env), owner(env)) else { return };
    if now() < CLOCK_IS_RIGHT {
        return;
    }
    // Without a clock that has run evenly, nothing goes. But what nobody has noted gets its note already now, so that its 30 days begin
    let limit = clock::limit(env, now()).unwrap_or(0);
    for s in shares::list(&c, &[]) {
        if let Ok(p) = bin_path(env, &s.name) {
            if is_real_dir(&p) {
                let mut done = Emptied { account, ..Emptied::default() };
                match empty(&p, Some(limit), MAX_DEPTH, &mut done) {
                    Ok(()) if done.files == 0 => {}
                    Ok(()) => feather_common::log!("feather-ctl: {} old files removed from the recycle bin of {}", done.files, s.name),
                    Err(e) => feather_common::log!("feather-ctl: recycle bin of {}: {e}", s.name),
                }
            }
        }
    }
}

// --- Users ----------------------------------------------------------------------------------

const NO_KSMBD: &str = "File sharing (ksmbd) is not installed.";

#[cfg(unix)]
fn adduser(env: &Env, flag: &str, name: &str, pw: Option<&str>) -> Res<()> {
    let (db, conf) = (env.path(USERS), env.path(CONF));
    let (db, conf) = (db.to_string_lossy(), conf.to_string_lossy());
    let args = [flag, "-P", &db, "-C", &conf, names::user(name)?];
    let cmd = env.command("ksmbd.adduser", &args).ok_or(NO_KSMBD)?;
    match pw {
        Some(pw) => crate::pty::type_password(cmd, names::password(pw)?),
        None => match env.run("ksmbd.adduser", &args, SHORT) {
            Some(r) if r.ok() => Ok(()),
            _ => Err("File sharing did not accept the change.".into()),
        },
    }
}

#[cfg(not(unix))]
fn adduser(_: &Env, _: &str, _: &str, _: Option<&str>) -> Res<()> {
    Err(NO_KSMBD.into())
}

fn user_add(env: &Env, name: &str, pw: &str, access: &Access) -> Res<String> {
    names::password(pw)?;
    let all = users(env);
    if all.iter().any(|u| u == name) {
        return Err("There is already a person with that name.".into());
    }
    if all.len() >= MAX_USERS {
        return Err("There are too many people.".into());
    }
    let c = load(env)?;
    for (s, _) in access {
        shares::find(&c, s)?;
    }
    if env.tool("ksmbd.adduser").is_none() {
        return Err(NO_KSMBD.into());
    }
    // Old rules for a removed person with this name must not come back to life
    edit(env, |c, _| shares::forget_user(c, name))?;
    adduser(env, "-a", name, Some(pw))?;
    if !users(env).iter().any(|u| u == name) {
        return Err("File sharing did not save the person.".into());
    }
    // A folder without rules is open to everybody with an account. A new person starts with nothing
    let all: Vec<String> = shares::list(&load(env)?, &[]).into_iter().filter(|s| s.editable).map(|s| s.name).collect();
    let access: Access = all
        .into_iter()
        .map(|s| {
            let l = access.iter().find(|(n, _)| n.eq_ignore_ascii_case(&s)).map_or(Level::None, |(_, l)| *l);
            (s, l)
        })
        .collect();
    edit(env, |c, users| shares::set_user_access(c, name, &access, users))
}

fn user_passwd(env: &Env, name: &str, pw: &str) -> Res<String> {
    names::password(pw)?;
    known_users(env, &one(name))?;
    if admin(env).is_some_and(|(n, _)| n == name) {
        return Err("This is your own login. Change its password under Settings.".into());
    }
    adduser(env, "-u", name, Some(pw))?;
    // Whoever knows only the old one is out
    disconnect(env, &[name.to_string()], true).map(|()| String::new())
}

fn user_remove(env: &Env, name: &str) -> Res<String> {
    known_users(env, &one(name))?;
    if admin(env).is_some_and(|(n, _)| n == name) {
        return Err("This is your own login. It cannot be removed.".into());
    }
    if env.tool("ksmbd.adduser").is_none() {
        return Err(NO_KSMBD.into());
    }
    // First out of the shares: ksmbd.adduser keeps a user that a share still names
    edit_only(env, |c, _| shares::forget_user(c, name))?;
    let gone = adduser(env, "-d", name, None).and_then(|()| {
        if users(env).iter().any(|u| u == name) {
            return Err("File sharing did not remove the person.".into());
        }
        apply_people(env).map(|_| String::new())
    });
    // Also if that has failed: the folders are closed to them already
    let ended = disconnect(env, &[name.to_string()], true);
    both(gone, ended)
}

// --- The page's own login --------------------------------------------------------------------

/// Name and stored password
fn admin(env: &Env) -> Option<(String, String)> {
    let t = env.read(ADMIN)?;
    let (n, h) = t.split_once(':')?;
    Some((n.to_string(), h.to_string()))
}

fn store_admin(env: &Env, name: &str, pw: &str) -> Res<()> {
    let h = password::hash(names::admin_password(pw)?).map_err(|e| failed("password", &e))?;
    env.publish(ADMIN, &format!("{name}:{h}"))
}

fn check_admin(env: &Env, pw: &str) -> Res<String> {
    let (name, stored) = admin(env).ok_or("No password is set yet.")?;
    match password::check(pw, &stored) {
        Some(true) => Ok(name),
        Some(false) => {
            std::thread::sleep(Duration::from_secs(1));
            Err("The password is not right.".into())
        }
        None => Err("The stored password is damaged. Run: feather-ctl admin reset".into()),
    }
}

/// The same person also opens the shared folders with the same password. Done before the login itself
/// is stored, so that both change or none.
fn also_for_files(env: &Env, name: &str, pw: &str) -> Res<()> {
    if env.tool("ksmbd.adduser").is_some() {
        let flag = if users(env).iter().any(|u| u == name) { "-u" } else { "-a" };
        adduser(env, flag, name, Some(pw))?;
        reload(env);
    }
    Ok(())
}

fn admin_setup(env: &Env, name: &str, proof: &str, pw: &str) -> Res<String> {
    if env.has(ADMIN) {
        return Err("This NAS already has an owner. Sign in.".into());
    }
    names::admin_password(pw)?;
    if proof == "button" {
        if !button_pressed(env) {
            return Err("Press the button on the front of the NAS again.".into());
        }
    } else {
        let want = env.read(CODE).unwrap_or_default();
        let want = names::setup_code(want.trim()).ok_or("There is no setup code. Run: feather-ctl admin code")?;
        if !names::setup_code(proof).is_some_and(|c| same(c.as_bytes(), want.as_bytes())) {
            std::thread::sleep(Duration::from_secs(1));
            return Err("That setup code is not right.".into());
        }
    }
    again::finish(env).map_err(|e| {
        feather_common::log!("feather-ctl: {e}");
        Msg::Borrowed("What was made with the last login could not be taken back. Restart the NAS and try again.")
    })?;
    again::remember(env)?;
    also_for_files(env, name, pw)?;
    let stored = store_admin(env, name, pw).map(|()| String::new());
    if stored.is_ok() {
        for f in [CODE, CLAIM] {
            let _ = fs::remove_file(env.path(f));
        }
    }
    // After "admin reset" the name can be there already, and has a new password now
    let ended = disconnect(env, &[name.to_string()], true);
    both(stored, ended)
}

fn button_pressed(env: &Env) -> bool {
    let at = env.read(CLAIM).and_then(|t| t.trim().parse::<u64>().ok());
    at.is_some_and(|at| env.uptime().checked_sub(at).is_some_and(|age| age <= CLAIM_SECONDS))
}

/// The front button. During setup it proves that somebody stands in front of the NAS. `at`: when it was pressed, which may be a
/// while ago if the service had something to finish.
pub fn button(env: &Env, at: u64, drop_waiting: &dyn Fn()) -> Res<String> {
    if again::quiet(env, at) {
        return Ok(String::new());
    }
    if !env.has(ADMIN) {
        // Everybody may read it: the page only learns that the button was pressed
        env.write(CLAIM, &format!("{at}\n"), 0o644, None)?;
        return Ok(String::new());
    }
    if again::pressed(env, at) {
        return again::start_over(env, at, drop_waiting);
    }
    env.write(PRESS, "", 0o644, None)?;
    asked_by_button(env)
}

/// Does what the last press of the button wanted. Something else may be running: then the press stays, and this is called again when
/// that has ended (`job::start`), or at the latest within half a minute (`serve::chores`). `usb-copy new` looks at it as well before
/// anybody hears that all is well, because the copy by itself compares less than the button.
pub fn asked_by_button(env: &Env) -> Res<String> {
    if !env.has(PRESS) {
        return Ok(String::new());
    }
    let later = || {
        feather_common::log!("feather-ctl: the copy button waits for: {}", job::running(env));
        Ok(String::new())
    };
    if job::stays_busy(env) {
        return later();
    }
    let Ok(_lock) = env.lock() else { return later() };
    // Five presses have deleted the login meanwhile: then nothing is copied, as a copy makes a folder, and all has to be as it was before
    if !env.has(ADMIN) {
        forget_press(env);
        return Ok(String::new());
    }
    // Somebody else has done it while we waited. That copy still needs what was wrong before it
    if !env.has(PRESS) {
        return Ok(String::new());
    }
    let _ = fs::remove_file(env.path(PRESS));
    let mut r = usb_copy(env, false);
    while matches!(&r, Err(e) if e.starts_with(job::BUSY)) {
        if job::stays_busy(env) {
            // Something has begun just now
            env.write(PRESS, "", 0o644, None)?;
            return later();
        }
        r = usb_copy(env, false);
    }
    and_keep(env, r)
}

pub fn forget_press(env: &Env) {
    for f in [PRESS, BEFORE] {
        let _ = fs::remove_file(env.path(f));
    }
}

fn admin_passwd(env: &Env, old: &str, new: &str) -> Res<String> {
    names::admin_password(new)?;
    let name = check_admin(env, old)?;
    also_for_files(env, &name, new)?;
    let stored = store_admin(env, &name, new).map(|()| String::new());
    // The new one counts for the folders in any case
    let ended = disconnect(env, &[name], true);
    both(stored, ended)
}

/// Shows the setup code and makes one if needed. Only for root on the NAS itself.
pub fn admin_code(env: &Env) -> Res<String> {
    if env.has(ADMIN) {
        return Ok("The web page already has an owner. To start over: feather-ctl admin reset".into());
    }
    let code = match env.read(CODE).and_then(|c| names::setup_code(c.trim())) {
        Some(c) => c,
        None => {
            let c = new_code().map_err(|e| failed("setup code", &e))?;
            env.write(CODE, &format!("{c}\n"), 0o600, None)?;
            keep(env);
            c
        }
    };
    let groups: Vec<&str> = (0..code.len()).step_by(4).map(|i| &code[i..i + 4]).collect();
    publish(env)?;
    Ok(format!("Setup code for the web page: {}", groups.join("-")))
}

fn new_code() -> std::io::Result<String> {
    let mut code = String::new();
    while code.len() < names::CODE_LEN {
        let mut b = [0; 32];
        random(&mut b)?;
        // 31 letters: throw away the value that does not fit, so every letter is equally likely
        code.extend(b.iter().filter_map(|x| names::CODE_ALPHABET.get((x & 31) as usize)).map(|c| *c as char));
    }
    code.truncate(names::CODE_LEN);
    Ok(code)
}

pub fn admin_reset(env: &Env) -> Res<String> {
    let lock = env.lock()?;
    for f in [ADMIN, CODE] {
        match fs::remove_file(env.path(f)) {
            Err(e) if e.kind() != std::io::ErrorKind::NotFound => return Err(failed(f, &e)),
            _ => {}
        }
    }
    drop(lock);
    let m = admin_code(env)?;
    // Signs everybody out
    env.run("sv", &["restart", "web"], SHORT);
    Ok(m)
}

// --- Name, network, end of setup ---------------------------------------------------------------

fn host_name(env: &Env, name: &str) -> Res<String> {
    env.write(HOST, &format!("{}\n", names::host(name)?), 0o644, None)?;
    // During setup the name changes at the very end, else the page would lose its own address
    if env.has(DONE) {
        apply_name(env);
    }
    Ok(String::new())
}

/// Which transfers have a signature. The script `name` writes it into the image's part of ksmbd.conf, at every start as well. The
/// file server takes it only when it starts, so everybody is disconnected for a moment, and afterwards nobody has a connection of the old kind
fn signing(env: &Env, which: &str) -> Res<String> {
    let before = env.read(SIGNING);
    env.write(SIGNING, &format!("{which}\n"), 0o644, None)?;
    match env.run("name", &["signing"], Duration::from_secs(60)) {
        Some(r) if r.ok() => Ok(String::new()),
        _ => {
            // The page must not say "always" while it is not so. Once more, because the server may just have come up with the other one
            match before {
                Some(b) => env.write(SIGNING, &b, 0o644, None)?,
                None => drop(fs::remove_file(env.path(SIGNING))),
            }
            env.run("name", &["signing"], Duration::from_secs(60));
            Err("File sharing did not take the change. Restart the NAS, then try again.".into())
        }
    }
}

pub fn apply_name(env: &Env) {
    env.run("name", &["apply"], Duration::from_secs(60));
}

fn network(env: &Env, net: &Net) -> Res<String> {
    if env.tool("network").is_none() {
        return Err("This system cannot change its address.".into());
    }
    env.write(WANTED, &net.text(), 0o644, None)?;
    if env.has(DONE) {
        apply_network(env);
    }
    Ok(String::new())
}

/// The answer to the browser has to leave before the address changes, so the service does it a second
/// later. Commands typed at a console do it at once.
fn apply_network(env: &Env) {
    if !job::in_service() {
        return switch_address(env);
    }
    let env = env.clone();
    std::thread::spawn(move || {
        std::thread::sleep(Duration::from_secs(1));
        // Nothing may store the settings between the new file and the start of the trial
        let lock = env.lock();
        switch_address(&env);
        drop(lock);
        let _ = publish(&env);
        while env.has(TRIAL) {
            std::thread::sleep(Duration::from_secs(3));
        }
        // Other changes had to wait for the end of the trial
        keep(&env);
        let _ = publish(&env);
    });
}

/// A wrong address would lock everybody out. So the script goes back to the old one by itself if
/// nobody opens the page at the new one within two minutes.
fn switch_address(env: &Env) {
    let Some(wanted) = env.read(WANTED) else { return };
    let _ = fs::remove_file(env.path(WANTED));
    let net = Net::parse(&wanted);
    if net == Net::parse(&env.read(NET).unwrap_or_default()) || env.write(NET, &wanted, 0o644, None).is_err() {
        return;
    }
    env.run("network", &["apply"], Duration::from_secs(60));
    if net == Net::Auto {
        // Always works, so nobody has to prove it
        env.run("network", &["confirm"], SHORT);
    }
}

/// An address that was still waiting when the NAS went off was never tried. Without this the page would
/// show it for ever.
pub fn forget_wanted(env: &Env) {
    if env.has(DONE) {
        let _ = fs::remove_file(env.path(WANTED));
    }
}

fn finish(env: &Env) -> Res<String> {
    if !env.has(ADMIN) {
        return Err("Create your login first.".into());
    }
    if !DATA.iter().any(|d| env.is_mounted(d)) {
        return Err("Set up the disks first.".into());
    }
    env.write(DONE, "", 0o644, None)?;
    apply_name(env);
    apply_network(env);
    Ok(String::new())
}

// --- Updates and power --------------------------------------------------------------------------

const NO_UPDATES: &str = "This system cannot update itself yet.";

fn update_check(env: &Env) -> Res<String> {
    if env.tool("update").is_none() {
        return Err(NO_UPDATES.into());
    }
    job::start(env, "update-check", "Looking for updates", |env, _| {
        let r = env.run("update", &["check"], Duration::from_secs(120)).ok_or(NO_UPDATES)?;
        if !r.ok() {
            return Err(r.why("The NAS could not look for updates."));
        }
        let j = Json::parse(r.out.trim()).ok_or("The NAS could not look for updates.")?;
        if j.get("none").as_bool() == Some(true) {
            return Err("No published version was found.".into());
        }
        if j.get("online").as_bool() != Some(true) {
            return Err("The NAS could not reach the internet.".into());
        }
        Ok((String::new(), Json::Null))
    })
}

fn update_install(env: &Env) -> Res<String> {
    if env.tool("update").is_none() {
        return Err(NO_UPDATES.into());
    }
    job::start(env, "update", "Downloading and checking the update", |env, _| {
        let r = own_downloads(env).and_then(|()| env.run("update", &["install"], Duration::from_secs(2 * 3600)).ok_or(NO_UPDATES.into()));
        // Also after a failure
        for f in DOWNLOADS {
            let _ = fs::remove_file(env.path(f));
        }
        let r = r?;
        if !r.ok() {
            return Err(r.why("The update was not installed. The NAS keeps its current version."));
        }
        reboot_now(env, "reboot")?;
        Ok(("The update is in place. The NAS restarts now.".into(), Json::Null))
    })
}

/// Where the script keeps the update while it checks and stores it
const DOWNLOADS: [&str; 2] = ["/tmp/update.img", "/tmp/update.payload"];

/// Everybody may make files in `/tmp`, also a web server that was taken over. A file that is already there
/// keeps its owner, who could change the update after its signature was checked. So we make both files
/// first, and only root can open them.
fn own_downloads(env: &Env) -> Res<()> {
    for f in DOWNLOADS {
        let p = env.path(f);
        let _ = fs::remove_file(&p);
        let mut o = fs::OpenOptions::new();
        o.write(true).create_new(true);
        #[cfg(unix)]
        std::os::unix::fs::OpenOptionsExt::mode(&mut o, 0o600);
        o.open(&p).map_err(|e| failed(f, &e))?;
    }
    Ok(())
}

fn update_undo(env: &Env) -> Res<String> {
    not_busy(env)?;
    match env.run("update", &["rollback"], Duration::from_secs(60)) {
        Some(r) if r.ok() => reboot_now(env, "reboot"),
        Some(r) => Err(r.why("There is no earlier version to go back to.")),
        None => Err(NO_UPDATES.into()),
    }
}

fn not_busy(env: &Env) -> Res<()> {
    if job::busy(env) {
        return Err(format!("The NAS is still busy: {}. Wait until it is done, so that nothing gets lost.", job::running(env)).into());
    }
    Ok(())
}

fn power(env: &Env, tool: &str) -> Res<String> {
    not_busy(env)?;
    reboot_now(env, tool)
}

fn reboot_now(env: &Env, tool: &str) -> Res<String> {
    keep(env);
    match env.run(tool, &[], SHORT) {
        Some(r) if r.ok() => Ok(String::new()),
        _ => Err("The NAS did not accept that. Try again in a minute.".into()),
    }
}

/// The hook belongs to the boot part of featherNAS. It prepares one start of the QNAP system and
/// ends with 0 when that is safely done. Only then the NAS restarts.
fn rescue(env: &Env) -> Res<String> {
    not_busy(env)?;
    match env.run("rescue-once", &[], Duration::from_secs(60)) {
        None => Err("This system cannot start the QNAP system.".into()),
        Some(r) if r.ok() => {
            // Tells the image's stop script not to choose our own system again
            env.write("/run/feather/rescue", "", 0o644, None)?;
            reboot_now(env, "reboot")
        }
        Some(r) => Err(r.why("The QNAP system could not be prepared. Nothing was changed, the NAS keeps running.")),
    }
}

// --- USB sticks ---------------------------------------------------------------------------------

/// Where the copies of USB sticks go, see `usb_copy_to` in board.conf
const COPIES: &str = "USB copies";

pub const USB: &str = "/etc/feather/usb";
pub const SIGNING: &str = "/etc/feather/signing";
/// The button was pressed, and nobody has done anything about it yet. "usb-copy new" makes the second out of it when it has
const PRESS: &str = "/run/feather/usb-press";
const PRESS_DONE: &str = "/run/feather/usb-press-done";
/// What was wrong with the copy before that press. "usb-copy" gives no good beep then
const BEFORE: &str = "/run/feather/usb-before";
const NOT_YET: &str = " Do not empty the stick yet.";
const NOT_COPIED: &str = "The USB stick could not be copied. Plug it in again. Do not empty the stick yet.";

/// A stick was plugged in. Quiet if it is not to be copied by itself, and as long as something else runs: the script
/// `usb-plugged` asks again. It also looks whether this start is good and the disks can be written to.
pub fn plugged(env: &Env) -> Res<String> {
    if !env.has(ADMIN) || !env.has(DONE) || settings::usb(env.read(USB).as_deref()) != "plugged" || job::busy(env) {
        return Ok(String::new());
    }
    let _lock = env.lock()?;
    and_keep(env, usb_copy(env, true))
}

/// For what does not come through `run`: the page hears of the change, and it survives a restart
fn and_keep(env: &Env, r: Res<String>) -> Res<String> {
    if let Err(e) = publish(env) {
        feather_common::log!("feather-ctl: {e}");
    }
    keep(env);
    r
}

/// The image's `usb-copy` does the work. We make sure that the copies land in a folder that only the
/// owner can open, and show the progress. `alone`: nobody has asked for it, only the sticks that are new
fn usb_copy(env: &Env, alone: bool) -> Res<String> {
    let cannot = |why: &str| {
        // The press that it belonged to ends here. It must not wait for some good copy later
        if !alone {
            let _ = fs::remove_file(env.path(BEFORE));
        }
        Err(format!("{why}{NOT_YET}").into())
    };
    if env.tool("usb-copy").is_none() {
        return cannot("This system cannot copy USB sticks.");
    }
    if let Err(why) = env.open(DATA[0]) {
        return cannot(&format!("Nothing was copied. {why}"));
    }
    let copies = format!("{}/{COPIES}", DATA[0]);
    // By its place on the disk: the folder may have got another name
    if !shares::list(&load(env)?, &[]).iter().any(|s| s.path == copies) {
        let all = users(env);
        let owner = admin(env).map(|a| a.0).filter(|n| all.contains(n));
        let made = share_add(env, COPIES, 0, &owner.map(|o| (o, Level::Write)).into_iter().collect());
        if let Err(e) = made {
            // Whoever has plugged it in waits for the light and the beep, and reads the page later. Another try would end in the same way
            let line = format!("The folder \"{COPIES}\" cannot be made, so the USB stick was not copied: {} Do not empty the stick yet.", e.trim_end());
            said_last(env, false, &line);
            let _ = fs::remove_file(env.path(BEFORE));
            env.run("usb-copy", &["refused"], Duration::from_secs(60));
            return Err(line.into());
        }
    }
    job::start(env, "usb", "Looking at the USB stick", move |env, job| {
        let state = |env: &Env| env.read("/run/feather/usb.json").and_then(|t| Json::parse(&t)).unwrap_or(Json::Null);
        let _ = fs::remove_file(env.path("/run/feather/usb.json"));
        let _ = fs::remove_file(env.path(PRESS_DONE));
        // It was about a stick that was not copied
        let _ = fs::remove_file(env.path("/run/feather/notes/usb"));
        let worker = {
            let env = env.clone();
            let args: &[&str] = if alone { &["new"] } else { &[] };
            std::thread::spawn(move || env.run("usb-copy", args, Duration::from_secs(7 * 24 * 3600)))
        };
        while !worker.is_finished() {
            std::thread::sleep(Duration::from_millis(700));
            let j = state(env);
            if let (Some("copying"), Some(n), Some(all @ 1..)) = (j.get("state").as_str(), j.get("bytes").as_u64(), j.get("total").as_u64()) {
                job.step(&format!("Copying {}", stick(&j)), Some((n / 1024 * 100 / (all / 1024).max(1)).min(99) as u32));
            }
            // How long it takes to look at everything once more is not known
            if j.get("state").as_str() == Some("checking") {
                job.step(&format!("Checking that everything on {} was copied", stick(&j)), None);
            }
        }
        let r = worker.join().ok().flatten();
        let j = state(env);
        // The button was pressed meanwhile, and everything was compared because of that
        let alone = alone && !env.has(PRESS_DONE);
        // Nobody has waited for a stick that was looked at already
        if j == Json::Null && alone && r.as_ref().is_some_and(|r| r.ok()) {
            return Ok((String::new(), Json::Null));
        }
        let said = match &r {
            // The script itself has a reason
            Some(r) if j == Json::Null => Err(r.why(NOT_COPIED)),
            // "done" stands there, and then the script has died
            r => usb_result(&j).and_then(|s| if r.as_ref().is_some_and(|r| r.ok()) { Ok(s) } else { Err(NOT_COPIED.into()) }),
        };
        // The copy before this one has ended badly, and only the button that somebody had pressed meanwhile has started this one, at once.
        // So nobody has had the time to read about it, and that it is well now is only half of the truth
        let before = env.read(BEFORE);
        let _ = fs::remove_file(env.path(BEFORE));
        let said = match before {
            Some(bad) => {
                let now = said.unwrap_or_else(|e| e.to_string());
                Err(format!("{} {}{NOT_YET}", bad.trim_end().trim_end_matches(NOT_YET), now.trim_end_matches(NOT_YET)).into())
            }
            None => said,
        };
        if let (Err(e), true) = (&said, env.has(PRESS)) {
            let _ = env.write(BEFORE, e, 0o644, None);
        }
        let line = said.as_ref().map_or_else(|e| e.to_string(), |s| s.clone());
        said_last(env, said.is_ok(), &line);
        let nothing = j.get("files").as_u64() == Some(0) && j.get("changed").as_u64() == Some(0);
        match said {
            // Whoever has pressed the button wants to hear it. For the others it stands on the page Disks
            Ok(_) if alone && nothing && j.get("skipped").as_u64() == Some(0) => Ok((String::new(), Json::Null)),
            Ok(text) => Ok((text + " You can take it out.", Json::Null)),
            Err(e) => Err(e),
        }
    })
}

/// Whoever copies what was chosen on a stick looks for this file, see `sticks.rs`
pub const PICK_STOP: &str = "/run/feather/pick.stop";

/// Nothing happens if that has just ended
pub fn pick_stop(env: &Env) -> Res<String> {
    let j = env.read(job::FILE).and_then(|t| Json::parse(&t)).unwrap_or(Json::Null);
    if j.get("name").as_str() == Some("pick") && j.get("state").as_str() == Some("run") {
        env.write(PICK_STOP, "", 0o600, None)?;
    }
    Ok(String::new())
}

/// The line on the page Disks
fn said_last(env: &Env, ok: bool, line: &str) {
    let last = obj! { "at": Json::num(now()), "ok": Json::Bool(ok), "text": Json::str(line) };
    let _ = env.publish("/run/feather/usb-last.json", &last.text());
}

/// The name of a stick as in `usb.json`
fn stick(j: &Json) -> String {
    j.get("stick").as_str().filter(|s| !s.is_empty()).unwrap_or("the USB stick").to_string()
}

/// One or two sentences about a copy that has ended
fn usb_result(j: &Json) -> Res<String> {
    let said = j.get("message").as_str().unwrap_or("");
    let state = j.get("state").as_str().unwrap_or("");
    if state != "done" && state != "doubt" {
        return Err(if said.is_empty() || state != "failed" { NOT_COPIED } else { said }.to_string().into());
    }
    let n = |k: &str| j.get(k).as_u64().unwrap_or(0);
    let text = match (n("files"), n("changed"), n("same")) {
        (0, 0, 0) => "There are no files on the USB stick.".to_string(),
        (0, 0, _) => format!("Nothing new on {}.", stick(j)),
        (new, 0, _) => format!("Copied from {}: {} new.", stick(j), files(new)),
        (0, changed, _) => format!("Copied from {}: {} changed.", stick(j), files(changed)),
        (new, changed, _) => format!("Copied from {}: {} new, {changed} changed.", stick(j), files(new)),
    };
    // Something may be missing. The message says what, and not to empty the stick yet
    if state == "doubt" || n("failed") > 0 {
        // Not "nothing new": nobody knows
        let some = n("files") + n("changed") > 0;
        return Err(if some { format!("{text} {said}") } else { said.to_string() }.into());
    }
    let links = match n("skipped") {
        0 => String::new(),
        1 => " One link was left out.".into(),
        n => format!(" {n} links were left out."),
    };
    Ok(text + &links)
}

// --- What the web page may know --------------------------------------------------------------

/// Writes everything the page shows about settings to `/run`. So the page needs no right to read
/// the settings themselves, and never opens a file on a disk.
pub fn publish(env: &Env) -> Res<()> {
    let users = users(env);
    let c = Conf::parse(&env.read(CONF).unwrap_or_default());
    let update = env.read("/run/feather/update-status.json").and_then(|t| Json::parse(&t)).unwrap_or(Json::Null);
    let release = env.read("/etc/feather-release").unwrap_or_default();
    let rel = |k: &str| release.lines().find_map(|l| l.strip_prefix(k)?.strip_prefix('=')).map(|v| v.trim_matches('"'));
    let net = env.read(WANTED).or_else(|| env.read(NET)).unwrap_or_default();
    let net = Net::parse(&net).words();
    let list = shares::list(&c, &users).into_iter().map(|s| {
        // Only what the page can show. A bin of a share that was set up by hand somewhere else is a folder in Windows, as it always was
        let bin = shares::inside_data(&s.path).then(|| env.path(&s.path).join(BIN)).filter(|p| is_real_dir(p));
        if let Some(p) = &bin {
            hide(p);
        }
        let bin = bin.is_some();
        let Json::Obj(mut o) = s.json() else { return Json::Null };
        o.push(("bin".into(), Json::Bool(bin)));
        Json::Obj(o)
    });
    let state = obj! {
        "owner": Json::opt_str(admin(env).map(|a| a.0)),
        "ready": Json::Bool(env.has(DONE)),
        "name": Json::str(env.read(HOST).unwrap_or_default().trim()),
        "look": Json::str(settings::look(env.read(LOOK).as_deref())),
        "usb": Json::str(settings::usb(env.read(USB).as_deref())),
        "signing": Json::str(settings::signing(env.read(SIGNING).as_deref())),
        "network": net.map_or(Json::Null, |w| Json::Arr(w.iter().map(Json::str).collect())),
        "sharing": Json::Bool(env.tool("ksmbd.adduser").is_some()),
        "bad_line": Json::opt(c.bad_line()),
        // Our system in the flash memory (copy 1 or 2) lies where QNAP's was. The alert says that it is there although a disk has started
        "can_rescue": Json::Bool(env.tool("rescue-once").is_some() && !matches!(update.get("slot").as_str(), Some("1" | "2")) && !env.has("/run/feather/alerts/flash")),
        "can_update": Json::Bool(env.tool("update").is_some()),
        "can_bin": Json::Bool(has_bin(env)),
        "can_tailscale": Json::Bool(env.has(feather_common::tailscale::KIND)),
        "can_rules": Json::Bool(folders::known(env)),
        "people": Json::Obj(folders::people(env).into_iter().map(|(p, n)| (p, Json::num(n))).collect()),
        "can_address": Json::Bool(env.tool("network").is_some()),
        // `rolled-back` if the last update did not start properly
        "update_state": update.get("state").clone(),
        "other_version": update.get("other").clone(),
        "version": Json::opt_str(rel("VERSION")),
        // The name of a release, such as `v0.9.0`. Empty for test versions
        "release": Json::str(rel("RELEASE").unwrap_or("")),
        "built": Json::opt(rel("BUILT").and_then(|b| b.parse::<u64>().ok())),
        "users": Json::Arr(users.iter().map(Json::str).collect()),
        "shares": Json::Arr(list.collect()),
    };
    env.publish("/run/feather/state.json", &state.text())
}

/// Asks once per start which versions there are. The answer changes only with a restart.
pub fn read_versions(env: &Env) {
    if let Some(r) = env.run("update", &["status"], SHORT) {
        if r.ok() && Json::parse(r.out.trim()).is_some() {
            let _ = env.write("/run/feather/update-status.json", r.out.trim(), 0o600, None);
        }
    }
}

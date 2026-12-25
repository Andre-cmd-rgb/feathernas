//! Shares, users, the page's password, name, network and power. Every function checks its own input
//! again, whatever the web page did.

use crate::env::{failed, now, Env};
use crate::{again, clock, disks, folders, job};
use feather_common::cmd::{secret_lines, Cmd};
use feather_common::conf::Conf;
use feather_common::json::Json;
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

pub fn run(env: &Env, cmd: &Cmd, stdin: &str) -> Res<String> {
    let secrets = secret_lines(stdin, cmd.secrets())?;
    let _lock = env.lock()?;
    let r = match cmd {
        Cmd::ShareAdd { name, second, access } => share_add(env, name, *second as usize, access),
        Cmd::ShareRename { old, new } => edit(env, |c, _| shares::rename(c, old, new)),
        Cmd::ShareRemove { name } => edit(env, |c, _| shares::remove(c, name)),
        Cmd::ShareAccess { name, access } => {
            known_users(env, access)?;
            edit(env, |c, _| shares::set_access(c, name, access))
        }
        Cmd::FolderAccess { share, path, access } => folders::set(env, share, path, Some(access)),
        Cmd::FolderSame { share, path } => folders::set(env, share, path, None),
        Cmd::BinPrepare { share, path } => folders::prepare_bin(env, share, path),
        Cmd::ShareBin { name, on } => bin_switch(env, name, *on),
        Cmd::ShareEmptyBin { name, sure } => bin_empty(env, name, *sure),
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
        Cmd::DisksCreate { token } => {
            // After setup, a stolen session must not be enough to erase anything
            if env.has(DONE) {
                check_admin(env, secrets[0])?;
            }
            disks::create(env, token)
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
        Cmd::PowerRestart => power(env, "reboot"),
        Cmd::PowerOff => power(env, "poweroff"),
        Cmd::RescueOnce => rescue(env),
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
        Ok(m) if !keep(env) && m.is_empty() => {
            Ok("Done. But the NAS could not store its settings, so the change may be lost at the next start.".into())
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
    // Without this check the folder would end up in memory instead of on the disk
    if !env.is_mounted(DATA[disk]) {
        return Err("The disks are not ready yet.".into());
    }
    let path = format!("{}/{}", DATA[disk], names::share(name)?);
    let mut note = String::new();
    let warn = edit(env, |c, _| {
        shares::add(c, name, &path, access)?;
        note = folder(&env.path(&path), uid, gid)?;
        // A new folder starts with a recycle bin, so that nobody has to think of it beforehand
        if note.is_empty() && has_bin(env) {
            if let Err(e) = folder(&env.path(&path).join(BIN), uid, gid) {
                feather_common::log!("feather-ctl: no recycle bin for {name}: {e}");
            }
        }
        Ok(())
    })?;
    Ok(if warn.is_empty() { note } else { warn })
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
    f.set_permissions(fs::Permissions::from_mode(0o770))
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

/// Where a share is on the disk. Only for shares in the data area
pub fn share_folder(env: &Env, name: &str) -> Res<PathBuf> {
    let c = load(env)?;
    shares::find(&c, name)?;
    let path = c.get(name, "path").unwrap_or("");
    let inside = DATA.iter().any(|d| path.strip_prefix(d).is_some_and(|p| p.starts_with('/')));
    if !inside || path.contains("/..") {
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

fn bin_empty(env: &Env, name: &str, sure: bool) -> Res<String> {
    let p = bin_path(env, name)?;
    if !is_real_dir(&p) {
        return Ok(String::new());
    }
    let (account, _) = owner(env)?;
    job::start(env, "bin", "Emptying the recycle bin", move |_, _| {
        let mut done = Emptied { account, rules_too: sure, ..Emptied::default() };
        empty(&p, None, MAX_DEPTH, &mut done).map_err(|e| failed("recycle bin", &e))?;
        let (n, left) = (done.files, fs::read_dir(&p).is_ok_and(|mut d| d.next().is_some()));
        if !done.with_rules.is_empty() {
            let (which, ask) = done.question();
            return Ok((format!("{} deleted from the recycle bin. {which}", files(n)), obj! { "ask": Json::str(ask) }));
        }
        let text = if left {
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
/// is in it may look as if it had been deleted long ago. So that counts from now on.
#[cfg(unix)]
fn renew_all(dir: &Path, depth: u32, account: u32) -> std::io::Result<()> {
    let (f, here) = hold(dir)?;
    for e in fs::read_dir(&here)? {
        let p = here.join(e?.file_name());
        let m = fs::symlink_metadata(&p)?;
        if m.is_dir() && has_rules(&m, account) {
            continue;
        } else if m.is_dir() && depth > 0 {
            renew_all(&p, depth - 1, account)?;
        } else if m.is_file() {
            renew(&p)?;
        }
    }
    // Later than its time of change, so that this is done only once
    f.set_modified(std::time::UNIX_EPOCH + Duration::from_secs(now() + 5))
}

/// Moving a folder changes its time of change only, adding and removing files both times
#[cfg(unix)]
fn moved(m: &fs::Metadata) -> bool {
    use std::os::unix::fs::MetadataExt;
    (m.ctime(), m.ctime_nsec()) > (m.mtime(), m.mtime_nsec())
}

/// Folders inside folders. Each level keeps two files open, and nobody has that many
pub const MAX_DEPTH: u32 = 100;

/// The folder does not belong to the account of all shared files, see `common/src/rules.rs`
#[cfg(unix)]
fn has_rules(m: &fs::Metadata, account: u32) -> bool {
    std::os::unix::fs::MetadataExt::uid(m) != account
}

/// What `empty` may do and has done
#[derive(Default)]
pub struct Emptied {
    /// User that owns all shared files
    pub account: u32,
    /// Delete folders with rules of their own as well
    pub rules_too: bool,
    pub files: u64,
    /// These are still there
    pub with_rules: Vec<String>,
}

impl Emptied {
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
    if !done.rules_too && has_rules(&_held.metadata()?, done.account) {
        done.with_rules.push(dir.file_name().unwrap_or_default().to_string_lossy().into_owned());
        return Ok(());
    }
    for e in fs::read_dir(&here)?.flatten() {
        if job::stopped() {
            return Err(std::io::Error::other("stopped"));
        }
        let p = here.join(e.file_name());
        let Ok(m) = fs::symlink_metadata(&p) else { continue };
        if m.is_dir() {
            #[cfg(unix)]
            if older.is_some() && depth > 0 && moved(&m) && !has_rules(&m, done.account) && renew_all(&p, depth - 1, done.account).is_err() {
                continue;
            }
            if depth > 0 {
                let _ = empty(&p, older, depth - 1, done);
            }
            // Fails if something is left inside, which is right
            let _ = fs::remove_dir(&p);
            continue;
        }
        // Moving a file into the bin sets its change time
        #[cfg(unix)]
        let ctime = std::os::unix::fs::MetadataExt::ctime(&m).max(0) as u64;
        #[cfg(unix)]
        if older.is_some() && ctime < CLOCK_IS_RIGHT && m.is_file() {
            let _ = renew(&p);
            continue;
        }
        #[cfg(unix)]
        let keep = older.is_some_and(|o| ctime > o);
        #[cfg(not(unix))]
        let keep = older.is_some();
        if !keep && fs::remove_file(&p).is_ok() {
            done.files += 1;
        }
    }
    Ok(())
}

/// Deletes files that have been in a bin for 30 days, if the clock can be trusted for that.
pub fn tidy_bins(env: &Env) {
    let (Ok(c), Ok((account, _))) = (load(env), owner(env)) else { return };
    if now() < CLOCK_IS_RIGHT {
        return;
    }
    let Some(limit) = clock::limit(env, now()) else { return };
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
    // Somebody else may have done it while we waited. Or five presses have deleted the login meanwhile: then nothing is copied, as a copy
    // makes a folder, and all has to be as it was before
    if !env.has(PRESS) || !env.has(ADMIN) {
        forget_press(env);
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
    if !env.is_mounted(DATA[0]) {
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
        own_downloads(env)?;
        let r = env.run("update", &["install"], Duration::from_secs(3600)).ok_or(NO_UPDATES)?;
        for f in DOWNLOADS {
            let _ = fs::remove_file(env.path(f));
        }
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

const USB: &str = "/etc/feather/usb";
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
    if env.tool("usb-copy").is_none() {
        return Err("This system cannot copy USB sticks. Do not empty the stick yet.".into());
    }
    if !env.is_mounted(DATA[0]) {
        return Err("The disks are not ready yet, so nothing was copied. Do not empty the stick yet.".into());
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
        let bin = is_real_dir(&env.path(&s.path).join(BIN));
        let Json::Obj(mut o) = s.json() else { return Json::Null };
        o.push(("bin".into(), Json::Bool(bin && !s.path.is_empty())));
        Json::Obj(o)
    });
    let state = obj! {
        "owner": Json::opt_str(admin(env).map(|a| a.0)),
        "ready": Json::Bool(env.has(DONE)),
        "name": Json::str(env.read(HOST).unwrap_or_default().trim()),
        "look": Json::str(settings::look(env.read(LOOK).as_deref())),
        "usb": Json::str(settings::usb(env.read(USB).as_deref())),
        "network": net.map_or(Json::Null, |w| Json::Arr(w.iter().map(Json::str).collect())),
        "sharing": Json::Bool(env.tool("ksmbd.adduser").is_some()),
        "bad_line": Json::opt(c.bad_line()),
        "can_rescue": Json::Bool(env.tool("rescue-once").is_some()),
        "can_update": Json::Bool(env.tool("update").is_some()),
        "can_bin": Json::Bool(has_bin(env)),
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

//! Disk setup, speed test and mirror check. The image's own script `/usr/lib/feather/disks` does the
//! erasing. This module makes sure that it erases only what a person has seen and confirmed:
//! 1. `plan` lists the disks and their content and gives out a random token.
//! 2. `create` wants that token and the typed word, soon after, and only if it still finds exactly
//!    the same disks. Swapping a disk or restarting the NAS makes the token worthless.

use crate::env::{failed, now, Env};
use crate::job;
use feather_common::cmd::{self, Mode};
use feather_common::json::Json;
use feather_common::settings::Settings;
use feather_common::shares::DATA;
use feather_common::util::{hex, random, same};
use feather_common::{disk, log, md, obj, Msg, Res};
use std::time::Duration;

const PLAN: &str = "/run/feather/plan.json";
const LIST: &str = "/run/feather/disks.json";
/// Not "mirror-check": the script `watch` keeps there how far it is with places that were not the same
const CHECKED: &str = "/etc/feather/mirror-checked";
const PLAN_SECONDS: u64 = 900;
const NOT_READY: &str = "This system cannot set up disks yet.";
/// Made by the script `settings`: none could be read at this start, although this NAS had some
const LOST: &str = "/run/feather/settings.lost";

/// Asks the script what is on the disks, and adds what only we know: the bay and the plug-in number.
pub fn scan(env: &Env) -> Res<Json> {
    let r = env.run("disks", &["list"], Duration::from_secs(60)).ok_or(NOT_READY)?;
    let j = Json::parse(r.out.trim()).filter(|_| r.ok()).ok_or("The NAS could not look at the disks.")?;
    let known = disk::list(&env.root, &Settings::load(&env.root));
    let list = known.iter().filter_map(|d| {
        let s = j.get("disks").items().iter().find(|s| s.get("name").as_str() == Some(&d.dev))?;
        let text = |k: &str| Json::str(s.get(k).as_str().unwrap_or(""));
        Some(obj! {
            "dev": Json::str(&d.dev),
            "seq": Json::str(&d.seq),
            "bytes": Json::num(d.bytes),
            "model": Json::str(s.get("model").as_str().unwrap_or(&d.model).trim()),
            "serial": text("serial"),
            "bay": match d.place { disk::Place::Bay(n) => Json::num(n), _ => Json::Null },
            "state": text("state"),
            "detail": text("detail"),
            // A data area of ours that is not in use: nobody can see these files now
            "files": Json::Bool(s.get("files").as_bool() == Some(true)),
            // And it is not the one of the settings in use. If that one cannot be started, the page offers to open this one
            "other": Json::Bool(s.get("other").as_bool() == Some(true)),
            // When it stopped working (unix time). Then the mirror does without it until somebody decides
            "failed": Json::opt(s.get("failed").as_u64().filter(|t| *t > 0)),
            // It has files that the disk in use could not store, so nobody shall pull it out or erase it
            "keep": Json::Bool(s.get("keep").as_bool() == Some(true)),
        })
    });
    // Places that the monthly comparison has evened out by itself, and when
    let mirror = j.get("mode").as_str() == Some("mirror");
    let now = Some(()).filter(|()| mirror).and_then(|()| env.run("disks", &["status"], Duration::from_secs(20)));
    let now = now.and_then(|r| Json::parse(r.out.trim())).unwrap_or(Json::Null);
    let k = obj! {
        "data": Json::str(j.get("data").as_str().unwrap_or("none")),
        // Of two separate disks: where the folders were that nobody can open now
        "gone": Json::opt_str(DATA.iter().find(|d| j.get("data").as_str() == Some("half") && !env.is_mounted(d)).map(|d| format!("{d}/"))),
        "mode": Json::str(j.get("mode").as_str().unwrap_or("")),
        "modes": j.get("modes").clone(),
        // A disk may still show up: the page says so and offers nothing yet
        "looking": Json::Bool(j.get("looking").as_bool() == Some(true)),
        "evened": Json::num(now.get("evened").as_u64().unwrap_or(0)),
        "evened_time": Json::num(now.get("evened_time").as_u64().unwrap_or(0)),
        "disks": Json::Arr(list.collect()),
    };
    env.publish(LIST, &k.text())?;
    Ok(k)
}

/// The script's word for a mode
fn word(m: Mode) -> &'static str {
    match m {
        Mode::Safe => "mirror",
        Mode::Big => "stripe",
        Mode::Separate => "separate",
        Mode::Single => "single",
        Mode::Repair => "replace",
    }
}

/// The entries of exactly these disks, or the reason why they cannot be used.
fn pick(all: &Json, mode: Mode, disks: &[String]) -> Res<Vec<Json>> {
    let data = all.get("data").as_str().unwrap_or("none");
    let modes = all.get("modes").items();
    if mode == Mode::Repair {
        // One disk without RAID can also get a partner, and "half" is one of two separate disks without the other one
        if !matches!(data, "degraded" | "half") && !(data == "ok" && all.get("mode").as_str() == Some("single")) {
            return Err("The mirror is complete. It does not need another disk.".into());
        }
    } else if !matches!(data, "none" | "failed") {
        return Err("The disks are already set up.".into());
    } else if !modes.iter().any(|m| m.as_str() == Some(word(mode))) {
        return Err("This system cannot do that yet.".into());
    } else if mode == Mode::Single && all.get("looking").as_bool() == Some(true) {
        // One disk can take much longer to start than the other
        return Err("Another disk may still be starting. Wait a moment and look again.".into());
    }
    disks
        .iter()
        .map(|dev| {
            let d = all.get("disks").items().iter().find(|d| d.get("dev").as_str() == Some(dev));
            let d = d.ok_or("One of the disks is gone.")?;
            // On eSATA or USB, a loose cable would break the array
            if d.get("bay") == &Json::Null {
                return Err(Msg::Borrowed("Only the disks inside the NAS can be used for this."));
            }
            if d.get("state").as_str() == Some("member") {
                return Err("One of these disks is in use.".into());
            }
            Ok(d.clone())
        })
        .collect()
}

pub fn plan(env: &Env, mode: Mode, disks: &[String]) -> Res<String> {
    let all = scan(env)?;
    let picked = pick(&all, mode, disks)?;
    let mut t = [0; 16];
    random(&mut t).map_err(|e| failed("token", &e))?;
    let token = hex(&t);
    let j = obj! {
        "token": Json::str(&token),
        "mode": Json::str(mode.name()),
        "at": Json::num(env.uptime()),
        "disks": Json::Arr(picked.clone()),
    };
    env.write(PLAN, &j.text(), 0o600, None)?;
    let word = if has_files(env, &picked) { cmd::ERASE_FILES } else { cmd::ERASE };
    Ok(obj! { "token": Json::str(token), "word": Json::str(word), "disks": Json::Arr(picked) }.text())
}

/// Is there a data area of ours that is not in use? Then one word is not enough to erase it. A NAS that has lost its settings looks like a new one
fn has_files(env: &Env, disks: &[Json]) -> bool {
    let lost = env.has(LOST);
    disks.iter().any(|d| d.get("files").as_bool() == Some(true) || (lost && d.get("state").as_str() == Some("feather")))
}

pub fn create(env: &Env, token: &str, files: bool) -> Res<String> {
    let old = "Too much time has passed. Look at the list of disks again.";
    let plan = env.read(PLAN).and_then(|t| Json::parse(&t)).ok_or(old)?;
    // One try per token
    let _ = std::fs::remove_file(env.path(PLAN));
    let fresh = plan.get("at").as_u64().and_then(|at| env.uptime().checked_sub(at)).is_some_and(|a| a <= PLAN_SECONDS);
    if !fresh || !plan.get("token").as_str().is_some_and(|t| same(t.as_bytes(), token.as_bytes())) {
        return Err(old.into());
    }
    let mode = plan.get("mode").as_str().and_then(Mode::parse).ok_or(old)?;
    let disks: Vec<String> =
        plan.get("disks").items().iter().filter_map(|d| d.get("dev").as_str().map(str::to_string)).collect();
    // With the number of each one, because the script may have to wait, and somebody may put in another disk meanwhile
    let exact: Vec<String> = plan.get("disks").items().iter()
        .filter_map(|d| Some(format!("{}:{}", d.get("dev").as_str()?, d.get("seq").as_str()?)))
        .collect();
    let all = scan(env)?;
    let now_there = pick(&all, mode, &disks)?;
    if now_there != plan.get("disks").items() || disks.len() != mode.disks() || exact.len() != disks.len() {
        return Err("The disks have changed. Nothing was erased. Look at the list again.".into());
    }
    // The script asks once more
    if !files && has_files(env, now_there.as_slice()) {
        return Err("Your files are still on these disks, and they are not in use now. Nothing was erased. Open them first, or type ERASE MY FILES.".into());
    }
    let half = all.get("data").as_str() == Some("half");
    let what = match mode {
        Mode::Repair if half => "Setting up the new disk",
        Mode::Repair => "Adding the disk to the mirror",
        _ => "Setting up the disks",
    };
    job::start(env, "disks", what, move |env, _| {
        let w = word(mode);
        let mut args: Vec<&str> = if mode == Mode::Repair { vec![w] } else { vec!["setup", w] };
        args.extend(exact.iter().map(String::as_str));
        if files {
            args.push("--erase-files");
        }
        let r = env.run("disks", &args, Duration::from_secs(1800)).ok_or(NOT_READY)?;
        after(env);
        if !r.ok() {
            return Err(r.why("The disks could not be set up. Try again, or try with one disk."));
        }
        if !env.is_mounted(DATA[0]) || half && !env.is_mounted(DATA[1]) {
            return Err("The disks were set up but do not open. Restart the NAS and look again.".into());
        }
        change_folders(env, |e| crate::ops::folders_again(e, matches!(mode, Mode::Safe | Mode::Big | Mode::Single)));
        Ok((String::new(), Json::Null))
    })
}

fn change_folders(env: &Env, change: impl FnOnce(&Env) -> Res<()>) {
    // The page may change folders meanwhile. A command at a console has the lock already
    let lock = if job::in_service() { env.lock().map(Some) } else { Ok(None) };
    if let Err(e) = lock.and_then(|_lock| change(env)) {
        log!("feather-ctl: the folders were not made: {e}");
    }
    after(env);
}

pub fn adopt(env: &Env, id: &str) -> Res<String> {
    let all = scan(env)?;
    let found = all.get("disks").items().iter().any(|d| {
        d.get("state").as_str() == Some("feather") && d.get("detail").as_str() == Some(id)
    });
    // A single disk can get the second one of two separate disks back
    let second = all.get("data").as_str() == Some("ok") && all.get("mode").as_str() == Some("single");
    if !found || !(second || matches!(all.get("data").as_str(), Some("none" | "failed"))) {
        return Err("Those disks are not there any more.".into());
    }
    let id = id.to_string();
    job::start(env, "disks", "Opening your data", move |env, _| {
        // A damaged file system is repaired first, and with large disks that can take very long. At the limit only the script ends: e2fsck would go on
        // without the one who stops it when the disk refuses, and nobody opens the data afterwards
        let r = env.run("disks", &["adopt", &id], Duration::from_secs(24 * 3600)).ok_or(NOT_READY)?;
        after(env);
        if !r.ok() {
            return Err(r.why("The data on these disks could not be opened. Nothing was erased."));
        }
        if !env.is_mounted(DATA[0]) {
            return Err("The data on these disks could not be opened. Nothing was erased.".into());
        }
        change_folders(env, crate::ops::folders_follow);
        Ok((String::new(), Json::Null))
    })
}

/// Gives a disk that had stopped working another chance. Erases nothing.
pub fn retry(env: &Env) -> Res<String> {
    // While disks are opened or set up, their script has its lock, and a repair can take hours. Everything else, also the button, would wait
    // for this one meanwhile
    let of_disks = |j: Json| j.get("name").as_str() == Some("disks") && j.get("state").as_str() == Some("run");
    if env.read(job::FILE).and_then(|t| Json::parse(&t)).is_some_and(of_disks) && job::busy(env) {
        return Err(format!("{}: {}. Try again when it is done.", job::BUSY, job::running(env)).into());
    }
    let r = env.run("disks", &["retry"], Duration::from_secs(120)).ok_or(NOT_READY)?;
    after(env);
    if r.ok() { Ok(String::new()) } else { Err(r.why("The disk was not taken back yet. The page Disks says what to do.")) }
}

fn after(env: &Env) {
    crate::ops::keep(env);
    let _ = scan(env);
    let _ = crate::ops::publish(env);
}

// --- Mirror check --------------------------------------------------------------------------------

/// Compares both halves of every healthy mirror. The kernel does it in the background.
pub fn check(env: &Env) -> Res<()> {
    let arrays = md::read(&env.root);
    let mut any = false;
    for a in arrays.iter().filter(|a| a.level == "raid1" && a.places > 1 && a.places == a.working && a.work.is_none()) {
        let f = env.path(&format!("/sys/block/{}/md/sync_action", a.name));
        std::fs::write(&f, "check\n").map_err(|e| failed("mirror check", &e))?;
        any = true;
    }
    if !any {
        return Err("There is no complete mirror to check right now.".into());
    }
    env.write(CHECKED, &format!("{}\n", now()), 0o644, None)?;
    publish_check(env);
    Ok(())
}

/// When the last check began.
pub fn publish_check(env: &Env) {
    let at = env.read(CHECKED).and_then(|t| t.trim().parse::<u64>().ok());
    let _ = env.publish("/run/feather/check.json", &obj! { "at": Json::opt(at) }.text());
}

/// True if no disk sleeps, as far as the fan and disk service knows.
pub fn awake(env: &Env) -> bool {
    let j = env.read("/run/feather/board.json").and_then(|t| Json::parse(&t)).unwrap_or(Json::Null);
    match j.get("disks") {
        Json::Obj(o) => o.iter().all(|(_, s)| s.as_str() == Some("awake")),
        _ => false,
    }
}

// --- Speed test ------------------------------------------------------------------------------------

/// Reads from three places of a disk, past the memory cache.
pub fn speed(env: &Env, dev: &str) -> Res<String> {
    let all = disk::list(&env.root, &Settings::load(&env.root));
    let d = all.into_iter().find(|d| d.dev == dev).ok_or("That disk is gone.")?;
    job::start(env, "speed", "Reading from the disk", move |env, job| {
        let path = env.path(&format!("/dev/{}", d.dev));
        let mut kbs = [0; 3];
        for (i, k) in kbs.iter_mut().enumerate() {
            job.step("Reading from the disk", Some(i as u32 * 33));
            *k = read_speed(&path, d.bytes / 1000 * [1, 500, 990][i]).map_err(|e| failed("speed test", &e))?;
        }
        let j = obj! {
            "dev": Json::str(&d.dev),
            "seq": Json::str(&d.seq),
            "start": Json::num(kbs[0] / 1000),
            "middle": Json::num(kbs[1] / 1000),
            "end": Json::num(kbs[2] / 1000),
        };
        Ok((String::new(), j))
    })
}

/// Kilobytes per second over at most 3 s or 256 MB.
#[cfg(unix)]
fn read_speed(path: &std::path::Path, from: u64) -> std::io::Result<u64> {
    use std::io::{Read, Seek, SeekFrom};
    use std::os::unix::fs::OpenOptionsExt;
    const CHUNK: usize = 1 << 20;
    let mut o = std::fs::OpenOptions::new();
    // Regular files (tests) may sit on a file system without O_DIRECT
    let mut f = o.read(true).custom_flags(libc::O_DIRECT).open(path).or_else(|_| std::fs::File::open(path))?;
    f.seek(SeekFrom::Start(from / CHUNK as u64 * CHUNK as u64))?;
    // O_DIRECT wants the memory aligned
    let mut raw = vec![0u8; CHUNK + 4096];
    let skip = raw.as_ptr().align_offset(4096);
    let buf = &mut raw[skip..skip + CHUNK];
    // The first read contains the arm movement
    let _ = f.read(buf)?;
    let t = std::time::Instant::now();
    let mut n = 0u64;
    while n < 256 << 20 && t.elapsed() < Duration::from_secs(3) {
        match f.read(buf)? {
            0 => break,
            r => n += r as u64,
        }
    }
    Ok(n * 1000 / (t.elapsed().as_micros() as u64).max(1))
}

#[cfg(not(unix))]
fn read_speed(_: &std::path::Path, _: u64) -> std::io::Result<u64> {
    Err(std::io::ErrorKind::Unsupported.into())
}

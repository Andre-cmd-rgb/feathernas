//! Opens USB sticks for the page, and copies what the owner has chosen there. A part of the service `feather-ctl serve`, with a socket and
//! threads of its own: a bad stick can keep it waiting for a long time, and nothing else on the page may wait for that.
//!
//! The work is done by the scripts `usb-open` and `usb-pick`. Names from a stick are any bytes, so the questions come like those for the file
//! helper, see `common/src/files.rs`, and not as words like all other changes.

use crate::env::{failed, wait, Env};
use crate::files::{is_known, place_of, socket, Fail};
use crate::job;
use crate::ops::{self, ADMIN};
use feather_common::files::{Ask, Name, Say, Stick, Talk, Word, GONE, STICKS};
use feather_common::json::Json;
use feather_common::kernel;
use feather_common::rules::{good_path, stick_name, stick_path};
use feather_common::util::write_atomic;
use feather_common::{log, Res};
use std::fs;
use std::io::{BufRead, BufReader, Read};
use std::os::unix::net::UnixStream;
use std::os::unix::process::CommandExt;
use std::process::{Child, Stdio};
use std::sync::atomic::{AtomicUsize, Ordering::Relaxed};
use std::sync::{mpsc, Condvar, Mutex};
use std::time::{Duration, Instant};

/// So long somebody waits for a stick. A large one with a slow file system takes some seconds
const LIMIT: Duration = Duration::from_secs(75);
/// So long the copy may go on after "Cancel". Then it is killed: it hangs, and nothing of it has a name yet
const LAST_WORDS: Duration = Duration::from_secs(60);
/// The same after five presses of the button. `again.rs` waits for 20 seconds
const HURRY: Duration = Duration::from_secs(10);
const MAX_THREADS: usize = 6;

const LIST: &str = "/run/feather/pick.list";
const STATE: &str = "/run/feather/pick.json";
const SILENT: &str = "The USB stick does not answer. Pull it out and plug it in again.";
const NOT_COPIED: &str = "The copy has ended early. What was copied so far is complete.";

/// Sticks that are just being opened
static OPENING: (Mutex<Vec<String>>, Condvar) = (Mutex::new(vec![]), Condvar::new());

pub fn listen(env: &Env) -> Res<()> {
    let (listener, web) = socket(env, STICKS)?;
    let env = env.clone();
    let serve = move || {
        // Until then, whoever asks has to wait
        clear_up(&env);
        static BUSY: AtomicUsize = AtomicUsize::new(0);
        for s in listener.incoming().flatten() {
            // Without an owner nobody can be signed in
            if !is_known(&s, web) || (kernel::peer(&s) == web && !env.has(ADMIN)) {
                continue;
            }
            // Whoever comes now hears that nobody answers. It waits for a stick that hangs in any case
            if BUSY.fetch_add(1, Relaxed) >= MAX_THREADS {
                BUSY.fetch_sub(1, Relaxed);
                continue;
            }
            let env = env.clone();
            let r = std::thread::Builder::new().name("stick".into()).spawn(move || {
                answer(&env, s);
                BUSY.fetch_sub(1, Relaxed);
            });
            if r.is_err() {
                BUSY.fetch_sub(1, Relaxed);
            }
        }
    };
    std::thread::Builder::new().name("sticks".into()).spawn(serve).map(drop).map_err(|e| failed(STICKS, &e))
}

/// If this service has ended while something was copied, that goes on, and nobody can see or cancel it any more. What has a name is complete
pub fn clear_up(env: &Env) {
    if env.has(LIST) {
        log!("feather-ctl: ends a copy from a USB stick that has gone on without it");
        env.run("usb-pick", &["end"], Duration::from_secs(60));
        forget(env);
    }
}

fn forget(env: &Env) {
    for f in [LIST, ops::PICK_STOP] {
        let _ = fs::remove_file(env.path(f));
    }
}

fn answer(env: &Env, s: UnixStream) {
    let Ok(mut t) = Talk::new(s, Duration::from_secs(10)) else { return };
    let ask = match t.asked() {
        Ok(a) => a,
        Err(e) => return log!("feather-ctl: bad request about a stick: {e}"),
    };
    let r = match (Stick::parse(&ask.share), ask.word) {
        (Some(s), Word::Stick) => open(env, &s),
        (Some(s), Word::Pick) => pick(env, &s, ask),
        _ => Err(GONE.into()),
    };
    let _ = match r {
        Ok(()) => t.say(&Say::Yes(vec![]), None),
        Err(e) => {
            log!("feather-ctl: not done: {e}");
            t.say(&Say::No(e.into_owned()), None)
        }
    };
}

/// Comes back when `Stick::socket` can be asked. For each stick only one tries it, the others wait for that
fn open(env: &Env, s: &Stick) -> Res<()> {
    let id = s.id();
    let (all, news) = &OPENING;
    let is_there = || env.root.join(s.socket()).exists();
    let mut now = all.lock().unwrap();
    if now.contains(&id) {
        let (now, _) = news.wait_timeout_while(now, LIMIT, |all| all.contains(&id)).unwrap();
        return if !now.contains(&id) && is_there() { Ok(()) } else { Err(SILENT.into()) };
    }
    let mut c = env.command("usb-open", &[&s.part, &s.seq]).ok_or("This system cannot open USB sticks.")?;
    let mut child = c.stdout(Stdio::piped()).spawn().map_err(|e| failed("usb-open", &e))?;
    now.push(id.clone());
    drop(now);
    let (tell, told) = mpsc::channel();
    let out = child.stdout.take();
    let done = {
        let id = id.clone();
        move || {
            all.lock().unwrap().retain(|x| *x != id);
            news.notify_all();
        }
    };
    // It hears how that ends also if nobody waits any more. Until then nobody else tries it
    let hear = move || {
        let mut line = String::new();
        if let Some(out) = out {
            let _ = BufReader::new(out).take(1000).read_line(&mut line);
        }
        done();
        let _ = tell.send(line);
        let _ = child.wait();
    };
    if std::thread::Builder::new().name("usb-open".into()).spawn(hear).is_err() {
        all.lock().unwrap().retain(|x| *x != id);
        return Err("The NAS has too little memory for this right now.".into());
    }
    match told.recv_timeout(LIMIT).as_deref().map(str::trim) {
        Ok("open") => Ok(()),
        Ok(why) if !why.is_empty() => Err(why.to_string().into()),
        Ok(_) => Err("The USB stick cannot be opened. Plug it in again.".into()),
        Err(_) => Err(SILENT.into()),
    }
}

fn pick(env: &Env, s: &Stick, a: Ask) -> Res<()> {
    let [share, into, names @ ..] = &a.names[..] else { return Err(GONE.into()) };
    let good = |p: &Name, how: fn(&[u8]) -> bool| p.is_empty() || how(p);
    if !good(into, good_path) || !good(&a.path, stick_path) || !names.iter().all(|n| stick_name(n)) {
        return Err(GONE.into());
    }
    if env.tool("usb-pick").is_none() {
        return Err("This system cannot copy from USB sticks.".into());
    }
    let _lock = env.lock()?;
    let (data, folder) = place_of(env, share).map_err(Fail::text)?;
    if !env.is_mounted(data) {
        return Err("The disks are not ready yet, so nothing was copied.".into());
    }
    if ["alerts/readonly", "only-read-md0"].iter().any(|f| env.has(&format!("/run/feather/{f}"))) {
        return Err("The disks of the NAS can only be read right now, so nothing was copied.".into());
    }
    // Shared folder, folder in it, folder on the stick, and then the names
    let list: Vec<u8> = [folder.as_bytes(), into, &a.path].into_iter().chain(names.iter().map(|n| &n[..])).flat_map(|t| [t, b"\0"]).flatten().copied().collect();
    let to = String::from_utf8_lossy(into.rsplit(|b| *b == b'/').next().filter(|n| !n.is_empty()).unwrap_or(share)).into_owned();
    let (s, how) = (s.clone(), if a.flag == 0 { "skip" } else { "both" });
    job::start(env, "pick", "Looking at what is to be copied", move |env, job| {
        for f in [STATE, ops::PICK_STOP] {
            let _ = fs::remove_file(env.path(f));
        }
        // It stays closed: names can be private as well
        write_atomic(&env.path(LIST), &list, 0o600, None).map_err(|e| failed(LIST, &e))?;
        let mut c = env.command("usb-pick", &[&s.part, &s.seq, how, data]).ok_or(NOT_COPIED)?;
        let child = c.process_group(0).spawn().map_err(|e| failed("usb-pick", &e))?;
        follow(env, job, child);
        let j = state(env);
        forget(env);
        picked(&j, &to).map(|t| (t, Json::Null))
    })
    .map(drop)
}

/// Shows how far it is, until it has ended
fn follow(env: &Env, job: &job::Job, mut child: Child) {
    let mut asked: Option<Instant> = None;
    loop {
        if wait_a_moment(&mut child) {
            return;
        }
        // Five presses of the button want to go on as well
        if job::stopped() && !env.has(ops::PICK_STOP) {
            let _ = ops::pick_stop(env);
        }
        if env.has(ops::PICK_STOP) {
            let since = *asked.get_or_insert_with(Instant::now);
            job.step("Stopping", None);
            let limit = if job::stopped() { HURRY } else { LAST_WORDS };
            if since.elapsed() > limit {
                log!("feather-ctl: the copy from a USB stick hangs, and is killed");
                kernel::kill_group(child.id());
                wait(&mut child, Duration::from_secs(5));
                env.run("usb-pick", &["end"], Duration::from_secs(30));
                return;
            }
            continue;
        }
        let j = state(env);
        if let (Some("copying"), Some(n), Some(all @ 1..)) = (j.get("state").as_str(), j.get("bytes").as_u64(), j.get("total").as_u64()) {
            job.step(&format!("Copying from {}", stick(&j)), Some((n / 1024 * 100 / (all / 1024).max(1)).min(99) as u32));
        }
    }
}

fn wait_a_moment(child: &mut Child) -> bool {
    for _ in 0..7 {
        if !matches!(child.try_wait(), Ok(None)) {
            return true;
        }
        std::thread::sleep(Duration::from_millis(100));
    }
    false
}

fn state(env: &Env) -> Json {
    env.read(STATE).and_then(|t| Json::parse(&t)).unwrap_or(Json::Null)
}

fn stick(j: &Json) -> String {
    j.get("stick").as_str().filter(|s| !s.is_empty()).unwrap_or("the USB stick").to_string()
}

/// What the page says at the end. Never that the stick can be emptied: nobody has proven that
fn picked(j: &Json, to: &str) -> Res<String> {
    let n = |k: &str| j.get(k).as_u64().unwrap_or(0);
    let (said, state) = (j.get("message").as_str().unwrap_or(""), j.get("state").as_str().unwrap_or(""));
    let to = to.replace(char::is_control, "?");
    let many = |n: u64, one: &str, more: &str| if n == 1 { one.to_string() } else { format!("{n} {more}") };
    let mut t = vec![];
    match (n("files"), n("folders")) {
        (0, 0) if n("there") > 0 && state == "done" => t.push(format!("Nothing was copied, because these names are taken in {to}.")),
        (0, 0) if state == "done" => t.push("There was nothing to copy.".into()),
        (0, 0) => {}
        (0, d) => t.push(format!("Copied from {} to {to}: {}.", stick(j), many(d, "1 folder", "folders"))),
        (f, _) => t.push(format!("Copied from {} to {to}: {}.", stick(j), many(f, "1 file", "files"))),
    }
    if n("files") + n("folders") > 0 && n("there") > 0 {
        t.push(many(n("there"), "One was left out because its name is taken.", "were left out because their names are taken."));
    }
    if n("renamed") > 0 {
        t.push(many(n("renamed"), "One got a number behind its name.", "got a number behind their names."));
    }
    if n("skipped") > 0 {
        t.push(many(n("skipped"), "One link was left out.", "links were left out."));
    }
    match state {
        "done" => Ok(t.join(" ")),
        "stopped" => {
            t.insert(0, if t.is_empty() { "Stopped. Nothing was copied." } else { "Stopped." }.into());
            if !said.is_empty() {
                t.push(said.into());
            }
            Ok(t.join(" "))
        }
        "failed" | "doubt" if !said.is_empty() => {
            t.push(said.into());
            Err(t.join(" ").into())
        }
        // It was killed, or has died
        _ => {
            t.push(NOT_COPIED.into());
            Err(t.join(" ").into())
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn what_the_page_says() {
        let say = |t: &str| picked(&Json::parse(t).unwrap(), "Photos").map_err(|e| e.into_owned());
        for (state, want) in [
            (r#"{"state":"done","stick":"CAMERA","files":12,"folders":3}"#, Ok("Copied from CAMERA to Photos: 12 files.")),
            (r#"{"state":"done","stick":"CAMERA","files":1,"there":1,"renamed":1,"skipped":1}"#,
             Ok("Copied from CAMERA to Photos: 1 file. One was left out because its name is taken. One got a number behind its name. One link was left out.")),
            (r#"{"state":"done","stick":"","files":0,"folders":2,"there":5}"#, Ok("Copied from the USB stick to Photos: 2 folders. 5 were left out because their names are taken.")),
            (r#"{"state":"done","there":5}"#, Ok("Nothing was copied, because these names are taken in Photos.")),
            (r#"{"state":"done"}"#, Ok("There was nothing to copy.")),
            (r#"{"state":"stopped","stick":"CAMERA","files":2}"#, Ok("Stopped. Copied from CAMERA to Photos: 2 files.")),
            (r#"{"state":"stopped"}"#, Ok("Stopped. Nothing was copied.")),
            (r#"{"state":"failed","message":"No space."}"#, Err("No space.")),
            (r#"{"state":"doubt","stick":"CAMERA","files":2,"failed":1,"message":"Could not be copied: a."}"#, Err("Copied from CAMERA to Photos: 2 files. Could not be copied: a.")),
            (r#"{"state":"copying","stick":"CAMERA","files":2}"#, Err("Copied from CAMERA to Photos: 2 files. The copy has ended early. What was copied so far is complete.")),
            ("null", Err(NOT_COPIED)),
        ] {
            let got = say(state);
            assert_eq!(got.as_deref().map_err(|e| e.as_str()), want, "{state}");
            assert!(!got.unwrap_or_else(|e| e).contains("empty"), "nobody has proven that");
        }
    }
}

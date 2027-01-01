//! Downloads on a real NAS. This is the only one who speaks with Transmission, over a unix socket, and who sees when something is
//! complete. What needs more rights is done by others: `feather-ctl` keeps the list and gives finished files to the account of
//! all shared files, and the file helper puts them into their folder.

use crate::api::App;
use crate::downloads::{fault, has_given, is_complete, number, reason, words, Act, Done, Loads, Moment, NOT_NOW, NO_ROOM, OFF, RESERVE};
use crate::files::{Delete, Spot};
use crate::undo::Moves;
use feather_common::cmd::Cmd;
use feather_common::files::{step, Ask, Word};
use feather_common::json::Json;
#[cfg(target_os = "linux")]
use feather_common::kernel::connect;
use feather_common::torrents::{self, After, Do, Entry, Set, Stage, SOCKET, WORLD};
use feather_common::util::{now, read_small};
use feather_common::{log, obj, Res};
use std::io::{self, Read, Write};
#[cfg(not(target_os = "linux"))]
use std::os::unix::net::UnixStream;
use std::path::{Path, PathBuf};
use std::sync::{Arc, Condvar, Mutex, MutexGuard};
use std::time::{Duration, Instant};

const SILENT: &str = "The program for the downloads does not answer. Try again in a minute.";
const THERE: &str = "This is on the list already.";
/// More than 200 torrents with the longest names and words. Transmission is not trusted: it speaks with strangers
const MAX_ANSWER: usize = 1 << 20;
/// The page asks every two seconds. After this long without a question nobody looks
const LOOKS: Duration = Duration::from_secs(10);
/// How long until a search that has led to nothing is tried again
const DAY: Duration = Duration::from_secs(86_400);
/// How long a folder that did not take something gets before it is tried again
const AGAIN: Duration = Duration::from_secs(600);
/// There as long as Transmission runs, and something else in it at each start
const WENT: &str = "run/feather/torrents.went";
const MOVING: &str = "This one is just going into its folder. Try again in a moment.";

const FIELDS: [&str; 15] = [
    "hash_string", "name", "status", "size_when_done", "left_until_done", "rate_download", "rate_upload", "eta", "error", "error_string",
    "peers_connected", "uploaded_ever", "file_count", "recheck_progress", "download_dir",
];

#[derive(Default)]
struct Mind {
    /// What Transmission said last
    torrents: Option<Vec<Json>>,
    looked: Option<Instant>,
    /// Number, sentence, since when
    trouble: Vec<(String, String, Instant)>,
    /// On its way into its folder right now, one at a time
    moving: Option<String>,
    /// This start of Transmission was asked to check them
    asked: Vec<String>,
    /// What `WENT` said then
    start: String,
    /// Ready ones that nobody shares any more: whether the owner has all of their files is found out beside, one at a time. If that could
    /// not be found out, not again before a day has passed, or a large folder would keep the disks awake
    looking: bool,
    later: Vec<(String, Instant)>,
    /// What lies in its folder under a hidden name, and could not be written down: not to be copied again
    staged: Vec<(String, u64, u64)>,
    /// The disk has refused them more than once. Their next check waits since then, so that a bad disk is not written to all the time
    rest: Vec<(String, Instant)>,
    /// To be paused when their check is over
    halt: Vec<String>,
    /// On our list with a link, and not in Transmission at the last look
    missing: Vec<String>,
    /// Stopped with a fault at the last look, so it is in the log already
    faults: Vec<String>,
    /// When something that had no room was tried again
    tried: Option<Instant>,
    /// Speeds that Transmission knows already
    told: Option<(u32, u32, bool)>,
    /// `X-Transmission-Session-Id`. Another one means that it has started again
    session: String,
    poke: bool,
}

impl Mind {
    /// Something went wrong with it a short while ago. Then it is not tried again yet
    fn stuck(&self, id: &str) -> bool {
        self.trouble.iter().any(|(i, _, since)| i == id && since.elapsed() < AGAIN)
    }
}

pub struct NasLoads {
    root: PathBuf,
    mind: Mutex<Mind>,
    bell: Condvar,
    /// One change after the other, also those that happen by themselves
    turn: Mutex<()>,
}

fn lock<T>(m: &Mutex<T>) -> MutexGuard<'_, T> {
    m.lock().unwrap_or_else(|e| e.into_inner())
}

fn base64(d: &[u8]) -> String {
    const L: &[u8; 64] = b"ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/";
    let mut o = String::with_capacity(d.len().div_ceil(3) * 4);
    for c in d.chunks(3) {
        let n = (c[0] as u32) << 16 | (*c.get(1).unwrap_or(&0) as u32) << 8 | *c.get(2).unwrap_or(&0) as u32;
        for i in 0..4 {
            o.push(if i <= c.len() { L[(n >> (18 - 6 * i) & 63) as usize] as char } else { '=' });
        }
    }
    o
}

#[cfg(not(target_os = "linux"))]
fn connect(path: &Path) -> io::Result<UnixStream> {
    UnixStream::connect(path)
}

/// How much of a ready one the owner has
#[derive(Debug, Clone, Copy, PartialEq)]
enum Whole {
    Yes,
    Part,
    No,
}

const PART_LEFT: &str = "Some of its files were moved, renamed, changed or deleted. What the NAS keeps itself may be the only complete copy, and it would be deleted now.";
const NONE_LEFT: &str = "Its files are not where they were any more. What the NAS keeps itself may be the last copy, and it would be deleted now.";
const NOT_NOTED: &str = "The NAS cannot write down where it is. Look at the page Disks. It tries again in 10 minutes.";

fn place(e: &Entry, step: u8) -> Ask {
    let names = vec![e.id.clone().into(), e.dir.to_string().into()];
    Ask { word: Word::Place, flag: step, number: e.ino, share: e.share.clone().into(), path: e.path.clone().into(), names }
}

/// Each has a folder of its own. If Transmission does not say where, that is no reason to move anything
fn in_its_folder(t: &Json, id: &str) -> bool {
    t.get("download_dir").as_str().is_none_or(|d| d.strip_prefix("/files/") == Some(id))
}

/// All of it in this time, because everybody else waits for the lock `turn`
fn whole_answer(mut s: impl Read, time: Duration) -> io::Result<Vec<u8>> {
    let (mut b, mut part, end) = (vec![], [0; 16 << 10], Instant::now() + time);
    loop {
        match s.read(&mut part)? {
            0 => return Ok(b),
            n => b.extend_from_slice(&part[..n]),
        }
        if b.len() > MAX_ANSWER || Instant::now() > end {
            return Err(io::ErrorKind::TimedOut.into());
        }
    }
}

/// Status, the session of Transmission if it names one, and the body
fn parse(b: &[u8]) -> Option<(u16, Option<String>, &[u8])> {
    let end = b.windows(4).position(|w| w == b"\r\n\r\n")?;
    let head = std::str::from_utf8(&b[..end]).ok()?;
    let mut lines = head.split("\r\n");
    let status = lines.next()?.split(' ').nth(1)?.parse().ok()?;
    let session = lines.find_map(|l| {
        let (k, v) = l.split_once(':')?;
        let good = |v: &str| (1..=100).contains(&v.len()) && v.bytes().all(|b| b.is_ascii_alphanumeric());
        k.eq_ignore_ascii_case("X-Transmission-Session-Id").then(|| v.trim().to_string()).filter(|v| good(v))
    });
    Some((status, session, &b[end + 4..]))
}

impl NasLoads {
    pub fn new(root: &Path) -> NasLoads {
        NasLoads { root: root.into(), mind: Default::default(), bell: Condvar::new(), turn: Mutex::new(()) }
    }

    fn json(&self, name: &str) -> Json {
        read_small(&self.root.join("run/feather").join(name), 2 << 20).ok().and_then(|t| Json::parse(&t)).unwrap_or(Json::Null)
    }

    // --- Transmission ------------------------------------------------------------------------------

    fn once(&self, session: &str, body: &str) -> io::Result<Vec<u8>> {
        let mut s = connect(&self.root.join(WORLD.trim_start_matches('/')).join(SOCKET))?;
        s.set_read_timeout(Some(Duration::from_secs(30)))?;
        s.set_write_timeout(Some(Duration::from_secs(30)))?;
        let head = format!(
            "POST /transmission/rpc HTTP/1.1\r\nHost: localhost\r\nConnection: close\r\nContent-Type: application/json\r\nX-Transmission-Session-Id: {session}\r\nContent-Length: {}\r\n\r\n",
            body.len()
        );
        s.write_all(head.as_bytes())?;
        s.write_all(body.as_bytes())?;
        whole_answer(s, Duration::from_secs(60))
    }

    /// `Err` is a sentence for the page
    fn rpc(&self, method: &str, params: Json) -> Res<Json> {
        let body = obj! { "jsonrpc": Json::str("2.0"), "id": Json::num(1), "method": Json::str(method), "params": params }.text();
        let mut session = lock(&self.mind).session.clone();
        for _ in 0..2 {
            let b = self.once(if session.is_empty() { "none" } else { &session }, &body).map_err(|_| SILENT)?;
            let (status, new, rest) = parse(&b).ok_or(SILENT)?;
            if status == 409 {
                session = new.ok_or(SILENT)?;
                let mut m = lock(&self.mind);
                (m.session, m.told) = (session.clone(), None);
                continue;
            }
            // A tracker may answer in other letters than UTF-8, and Transmission gives its words on as they are
            let j = Json::parse(&String::from_utf8_lossy(rest)).ok_or(SILENT)?;
            return match j.get("error") {
                Json::Null => Ok(j.get("result").clone()),
                e => {
                    log!("featherd: transmission refuses {method}: {}", e.get("code").as_i64().unwrap_or(0));
                    Err("The NAS cannot load this. Maybe the file or the link is damaged.".into())
                }
            };
        }
        Err(SILENT.into())
    }

    fn ask_all(&self) -> Option<Vec<Json>> {
        let fields = Json::Arr(FIELDS.iter().map(|f| Json::str(*f)).collect());
        let all = self.rpc("torrent_get", obj! { "fields": fields }).ok()?.get("torrents").items().to_vec();
        (!all.is_empty() || !self.still_reads()).then_some(all)
    }

    /// Transmission answers already before it has read its own list, and then it has nothing. That counts as no answer, or the page
    /// would say that the downloads are lost. After a minute it is the truth
    fn still_reads(&self) -> bool {
        let seconds = |f: &str| read_small(&self.root.join(f), 100).ok().and_then(|t| t.split(['.', ' ', '\n']).next()?.parse::<u64>().ok());
        let young = seconds("proc/uptime").zip(seconds(WENT)).is_some_and(|(now, start)| now.saturating_sub(start) < 60);
        young && self.list().iter().any(|e| e.stage != Stage::Ready && !e.can_wait())
    }

    fn for_one(&self, method: &str, id: &str) -> Res<()> {
        self.rpc(method, obj! { "ids": Json::Arr(vec![Json::str(id)]) }).map(drop)
    }

    /// `None`: all that are not ready
    fn some_or_all(&self, method: &str, id: Option<String>) -> Res<()> {
        let ids: Vec<Json> = match id {
            Some(i) => vec![Json::Str(i)],
            None => self.list().into_iter().filter(|e| e.stage != Stage::Ready).map(|e| Json::Str(e.id)).collect(),
        };
        // An empty list would mean all of them
        if ids.is_empty() { Ok(()) } else { self.rpc(method, obj! { "ids": Json::Arr(ids) }).map(drop) }
    }

    // --- By itself -----------------------------------------------------------------------------------

    fn list(&self) -> Vec<Entry> {
        torrents::list(&self.json("downloads.json"))
    }

    fn moment(&self) -> Moment {
        let trouble = lock(&self.mind).trouble.iter().map(|(id, why, _)| (id.clone(), why.clone())).collect();
        // The second field of the first line below the headline that leads everywhere
        let routes = read_small(&self.root.join("proc/net/route"), 16 * 1024).unwrap_or_default();
        Moment {
            ours: self.json("downloads.json"),
            service: self.json("torrents.json"),
            vpn: self.json("vpn.json"),
            torrents: lock(&self.mind).torrents.clone(),
            trouble,
            free: crate::sys::free(&self.root.join("srv/data")),
            route: routes.lines().skip(1).any(|l| l.split_whitespace().nth(1) == Some("00000000")),
        }
    }

    pub fn poke(&self) {
        lock(&self.mind).poke = true;
        self.bell.notify_all();
    }

    /// Runs as long as the page does. Without downloads it only looks once a minute whether somebody has switched them on
    pub fn keep_going(&self, app: &Arc<App>) {
        loop {
            let nap = self.round(app);
            let m = lock(&self.mind);
            let (mut m, _) = self.bell.wait_timeout_while(m, nap, |m| !m.poke).unwrap_or_else(|e| e.into_inner());
            m.poke = false;
        }
    }

    /// One look at everything, and what has to be done now. Returns when to look again
    fn round(&self, app: &Arc<App>) -> Duration {
        let ours = self.json("downloads.json");
        if ours.get("on").as_bool() != Some(true) {
            let mut m = lock(&self.mind);
            (m.torrents, m.told) = (None, None);
            return Duration::from_secs(60);
        }
        // First this, then the question: what somebody removes in between would come back
        let _turn = lock(&self.turn);
        let all = self.ask_all();
        lock(&self.mind).torrents = all.clone();
        let Some(all) = all else { return Duration::from_secs(3) };
        self.speeds(&ours);
        self.faults(&all);
        let list = self.list();
        let after = ours.get("set").get("after").as_str().and_then(After::parse).unwrap_or_default();
        let mut busy = false;
        for t in &all {
            let Some(id) = t.get("hash_string").as_str().filter(|i| torrents::good_id(i)) else { continue };
            match list.iter().find(|e| e.id == id) {
                // Added a moment before the NAS lost its power, and not on our list yet
                None => self.adopt(app, t, id, &ours),
                Some(e) => busy |= self.step(app, t, e, after),
            }
        }
        let new = self.links(&all, &list);
        let watched = lock(&self.mind).looked.is_some_and(|l| l.elapsed() < LOOKS);
        busy |= all.iter().any(|t| matches!(number(t, "status"), 1..=4));
        Duration::from_secs(if watched || new { 2 } else if busy { 15 } else { 120 })
    }

    /// Links that came while Transmission was not there, or that it has forgotten. Not at the first look: it may just be reading
    /// its own list. True if there is one for the next look
    fn links(&self, all: &[Json], list: &[Entry]) -> bool {
        let there = |e: &Entry| all.iter().any(|t| t.get("hash_string").as_str() == Some(&e.id));
        let mut m = lock(&self.mind);
        let missing: Vec<&Entry> = list.iter().filter(|e| e.can_wait() && !there(e) && !m.stuck(&e.id)).collect();
        let before = std::mem::replace(&mut m.missing, missing.iter().map(|e| e.id.clone()).collect());
        drop(m);
        for e in missing.iter().filter(|e| before.contains(&e.id)) {
            let r = self.bring(e);
            let mut m = lock(&self.mind);
            m.trouble.retain(|(id, ..)| *id != e.id);
            if let Err(why) = r.or_else(|e| if e == SILENT { Ok(()) } else { Err(e) }) {
                m.trouble.push((e.id.clone(), why.into_owned(), Instant::now()));
            }
        }
        !missing.is_empty()
    }

    /// The words of Transmission go into the log once, without the names in them
    fn faults(&self, all: &[Json]) {
        let bad: Vec<&Json> = all.iter().filter(|t| number(t, "error") == 3).collect();
        let id = |t: &Json| t.get("hash_string").as_str().unwrap_or("").to_string();
        let before = std::mem::replace(&mut lock(&self.mind).faults, bad.iter().map(|t| id(t)).collect());
        for t in bad.iter().filter(|t| !before.contains(&id(t))) {
            log!("featherd: transmission has stopped a download: {}", reason(t));
        }
    }

    /// What the next step for this one is. True if there is still something to do
    fn step(&self, app: &Arc<App>, t: &Json, e: &Entry, after: After) -> bool {
        match e.stage {
            // Transmission writes down late where something goes, and a power cut was quicker. What was loaded before lies in the
            // right folder already, so nothing is moved over it: the check finds it
            Stage::Loading if !in_its_folder(t, &e.id) => {
                if e.check || self.tell(app, Do::Check { id: e.id.clone(), due: true }) {
                    let _ = self.settle(t, &e.id);
                }
                true
            }
            Stage::Loading if e.check => {
                if e.fault > 1 && self.rests(&e.id) {
                    return false;
                }
                self.compare(app, t, &e.id);
                true
            }
            Stage::Loading if number(t, "error") == 3 => {
                // Somebody has made room. Anything else waits for the owner
                let room = || crate::sys::free(&self.root.join("srv/data")).is_some_and(|f| f > number(t, "left_until_done") + RESERVE);
                if fault(t) == NO_ROOM && lock(&self.mind).tried.is_none_or(|l| l.elapsed() > AGAIN) && room() {
                    lock(&self.mind).tried = Some(Instant::now());
                    let _ = self.for_one("torrent_start", &e.id);
                }
                false
            }
            Stage::Taking => self.take(app, e),
            Stage::Loading if is_complete(t) => self.take(app, e),
            // The owner chooses first
            Stage::Taken if e.gone => false,
            Stage::Taken => {
                self.put_away(app, t, e);
                true
            }
            Stage::Ready if has_given(t, e, after, now()) => {
                self.let_go(app, t, e);
                false
            }
            _ => false,
        }
    }

    /// Whether the owner has all of its files, so that Transmission's own ones can go. `far`: also looks for them in the whole shared folder,
    /// which can take most of a minute. Without the lock `turn`
    fn whole(&self, app: &App, e: &Entry, far: bool) -> Res<Whole> {
        let mut ask = place(e, step::CHECK);
        if !far {
            ask.names.push(vec![]);
        }
        Ok(match app.system().ok_or(SILENT)?.files.place(&ask)?.what {
            1 => Whole::Yes,
            2 => Whole::Part,
            _ => Whole::No,
        })
    }

    /// The only way on which something that Transmission has loaded is deleted, whether it runs or not. `sure`: the owner has decided it, or
    /// it was never complete. `off`: it is taken off the list as well
    fn release(&self, app: &App, e: &Entry, whole: Whole, sure: bool, off: bool) -> Res<()> {
        if whole != Whole::Yes && !sure {
            return Err(format!("?{}", if whole == Whole::Part { PART_LEFT } else { NONE_LEFT }).into());
        }
        let there = self.ask_or_gone()?.map(|a| a.iter().any(|t| t.get("hash_string").as_str() == Some(&e.id)));
        match there {
            Some(true) => self.rpc("torrent_remove", obj! { "ids": Json::Arr(vec![Json::str(&e.id)]), "delete_local_data": Json::Bool(true) }).map(drop)?,
            None if !off => return Err("The NAS can do that only while Downloads is on.".into()),
            _ => {}
        }
        if off {
            // Deletes also what is left if Transmission does not run
            app.run(&Cmd::Torrents(Do::Forget { id: e.id.clone() }), "")?;
        } else if e.kept {
            self.tell(app, Do::Kept { id: e.id.clone(), on: false });
        }
        Ok(())
    }

    /// Its time is over: nobody gets it from us any more, whatever comes next. Transmission's own files only go if the owner has all of them.
    /// To find that out can take a while, so it happens beside
    fn let_go(&self, app: &Arc<App>, t: &Json, e: &Entry) {
        if number(t, "status") != 0 {
            let _ = self.for_one("torrent_stop", &e.id);
        }
        {
            let mut m = lock(&self.mind);
            m.later.retain(|(_, at)| at.elapsed() < DAY);
            if e.kept || m.looking || m.later.iter().any(|(i, _)| *i == e.id) {
                return;
            }
            m.looking = true;
        }
        let (app, e) = (app.clone(), e.clone());
        let go = move || {
            let Some(sys) = app.system() else { return };
            let me = &sys.loads;
            let r = me.whole(&app, &e, true);
            {
                let _turn = lock(&me.turn);
                // Somebody may have done something with it meanwhile
                let same = me.list().iter().any(|n| *n == e);
                match r {
                    _ if !same => {}
                    Ok(Whole::Yes) if me.release(&app, &e, Whole::Yes, false, false).is_ok() => {}
                    Ok(Whole::Part) if me.tell(&app, Do::Kept { id: e.id.clone(), on: true }) => {}
                    Ok(Whole::No) if me.tell(&app, Do::Gone { id: e.id.clone() }) => {}
                    r => {
                        log!("featherd: nobody knows whether the files of a download are all there, so what was loaded stays: {}", r.err().unwrap_or_default());
                        lock(&me.mind).later.push((e.id.clone(), Instant::now()));
                    }
                }
            }
            lock(&me.mind).looking = false;
            me.poke();
        };
        if std::thread::Builder::new().stack_size(128 * 1024).spawn(go).is_err() {
            lock(&self.mind).looking = false;
        }
    }

    fn take(&self, app: &App, e: &Entry) -> bool {
        let r = app.run(&Cmd::Torrents(Do::Take { id: e.id.clone() }), "");
        let mut m = lock(&self.mind);
        m.trouble.retain(|(id, ..)| *id != e.id);
        if let Err(why) = r {
            m.trouble.push((e.id.clone(), format!("It is complete, but not safe on the disk yet. {why}"), Instant::now()));
        }
        true
    }

    /// Whether its check has to wait a little longer
    fn rests(&self, id: &str) -> bool {
        let mut m = self.this_start();
        if m.asked.iter().any(|i| i == id) {
            return false;
        }
        if let Some((_, since)) = m.rest.iter().find(|(i, _)| i == id) {
            return since.elapsed() < AGAIN;
        }
        m.rest.push((id.into(), Instant::now()));
        true
    }

    fn tell(&self, app: &App, d: Do) -> bool {
        match app.run(&Cmd::Torrents(d), "") {
            Ok(_) => true,
            Err(e) => {
                log!("featherd: downloads: {e}");
                false
            }
        }
    }

    /// Into its folder. To another disk it has to be copied, so it is not done here but beside, one after the other
    fn put_away(&self, app: &Arc<App>, t: &Json, e: &Entry) {
        {
            let mut m = lock(&self.mind);
            if m.moving.is_some() || m.stuck(&e.id) {
                return;
            }
            m.moving = Some(e.id.clone());
            // What was wrong at the last try. Now it moves, and the page says so
            m.trouble.retain(|(id, ..)| *id != e.id);
        }
        let (app, mut e, size) = (app.clone(), e.clone(), number(t, "size_when_done"));
        let go = move || {
            let Some(sys) = app.system() else { return };
            let me = &sys.loads;
            // Which folder it is, and then which file or folder, stand in the list before the next step. So the next try finds both, whatever
            // breaks off here, and whatever the owner does in the meantime. Others may be changing something for a while, and a large
            // copy shall not be made for nothing
            let note = |e: &Entry| -> Res<()> {
                let staged = || Do::Staged { id: e.id.clone(), ino: e.ino, dir: e.dir };
                if (0..3).any(|_| me.tell(&app, staged())) { Ok(()) } else { Err(NOT_NOTED.into()) }
            };
            let mut go = || -> Res<()> {
                if e.dir == 0 {
                    e.dir = sys.files.place(&place(&e, step::WHERE))?.dir;
                    note(&e)?;
                }
                if e.ino == 0 {
                    let known = lock(&me.mind).staged.iter().find(|(i, _, dir)| *i == e.id && *dir == e.dir).map(|s| s.1);
                    e.ino = match known {
                        Some(i) => i,
                        None => sys.files.place(&place(&e, step::MAKE))?.what,
                    };
                    if e.ino != 0 {
                        lock(&me.mind).staged.push((e.id.clone(), e.ino, e.dir));
                        note(&e)?;
                    }
                }
                let r = if e.ino == 0 { None } else { Some(sys.files.place(&place(&e, step::NAME))?).filter(|r| r.what != 0) };
                let done = me.tell(&app, match r {
                    None => Do::Gone { id: e.id.clone() },
                    Some(r) => {
                        // Somebody may have moved it into a folder that our list cannot name. What it is counts, not where
                        let text = |b: Vec<u8>| String::from_utf8(b).ok();
                        let (path, name) = text(r.path).filter(|p| torrents::below(p).is_ok()).zip(text(r.name)).unwrap_or_else(|| (e.path.clone(), crate::downloads::name(&e)));
                        Do::Placed { id: e.id.clone(), size, ino: r.what, name, share: e.share.clone(), path }
                    }
                });
                if !done {
                    return Err(NOT_NOTED.into());
                }
                lock(&me.mind).staged.retain(|(i, ..)| *i != e.id);
                Ok(())
            };
            let r = go();
            let mut m = lock(&me.mind);
            m.moving = None;
            m.trouble.retain(|(id, ..)| *id != e.id);
            match r {
                Ok(()) => {}
                Err(why) => {
                    log!("featherd: a finished download stays outside of its folder: {why}");
                    m.trouble.push((e.id.clone(), if why == NOT_NOTED { why.into_owned() } else { format!("It is complete, but cannot go into its folder. {why} Choose another one.") }, Instant::now()));
                }
            }
            drop(m);
            me.poke();
        };
        if std::thread::Builder::new().stack_size(128 * 1024).spawn(go).is_err() {
            lock(&self.mind).moving = None;
        }
    }

    fn speeds(&self, ours: &Json) {
        let mut s = Set::default();
        for k in ["speed", "up"] {
            let _ = s.change(k, &number(ours.get("set"), k).to_string());
        }
        let full = self.moment().is_full();
        let want = (s.speed, s.up, full);
        if lock(&self.mind).told == Some(want) {
            return;
        }
        // Without room, nothing is loaded. It goes on by itself, and nobody has to remember which ones were paused by the owner
        let p = obj! {
            "speed_limit_down": Json::num(if full { 0 } else { s.speed }),
            "speed_limit_down_enabled": Json::Bool(full || s.speed > 0),
            "speed_limit_up": Json::num(s.up),
            "speed_limit_up_enabled": Json::Bool(s.up > 0),
        };
        if self.rpc("session_set", p).is_ok() {
            lock(&self.mind).told = Some(want);
        }
    }

    /// One that has to be compared with its checksums first, because the power failed or the program crashed: that stands in our
    /// list. Transmission does not say how a check has ended. It ends early if the program ends, which has another start then, and if
    /// somebody pauses it, which waits until then
    fn compare(&self, app: &App, t: &Json, id: &str) {
        // The check begins when Transmission knows what belongs to it. From a link it learns that later
        if number(t, "size_when_done") == 0 {
            return;
        }
        if !self.this_start().asked.iter().any(|i| i == id) {
            let _ = self.check(id);
        } else if !matches!(number(t, "status"), 1 | 2) && self.tell(app, Do::Check { id: id.into(), due: false }) {
            let mut m = lock(&self.mind);
            m.asked.retain(|i| i != id);
            let halt = m.halt.iter().any(|i| i == id);
            m.halt.retain(|i| i != id);
            drop(m);
            if halt {
                let _ = self.for_one("torrent_stop", id);
            }
        }
    }

    /// What we know, without what an earlier start of Transmission was asked
    fn this_start(&self) -> MutexGuard<'_, Mind> {
        let start = read_small(&self.root.join(WENT), 100).unwrap_or_default();
        let mut m = lock(&self.mind);
        if m.start != start {
            (m.start, m.asked) = (start, vec![]);
        }
        m
    }

    fn check(&self, id: &str) -> Res<()> {
        self.for_one("torrent_verify", id)?;
        let mut m = self.this_start();
        m.rest.retain(|(i, _)| i != id);
        m.asked.push(id.into());
        Ok(())
    }

    /// Whether Transmission was started and has not ended. Then nobody else touches what is its own
    fn runs(&self) -> bool {
        self.root.join(WENT).exists()
    }

    /// What Transmission has, `None` if it is not there. An error if it is there and says nothing
    fn ask_or_gone(&self) -> Res<Option<Vec<Json>>> {
        match self.ask_all() {
            None if self.runs() => Err(SILENT.into()),
            all => Ok(all),
        }
    }

    /// Pauses this one, or all that are not ready. Those that are being checked follow when that is over
    fn pause(&self, id: Option<String>) -> Res<()> {
        let (due, rest): (Vec<Entry>, Vec<Entry>) =
            self.list().into_iter().filter(|e| e.stage != Stage::Ready && id.as_ref().is_none_or(|i| *i == e.id)).partition(|e| e.check);
        let mut m = lock(&self.mind);
        for e in due {
            if !m.halt.contains(&e.id) {
                m.halt.push(e.id);
            }
        }
        drop(m);
        let ids: Vec<Json> = rest.into_iter().map(|e| Json::Str(e.id)).collect();
        // An empty list would mean all of them
        if ids.is_empty() { Ok(()) } else { self.rpc("torrent_stop", obj! { "ids": Json::Arr(ids) }).map(drop) }
    }

    fn adopt(&self, app: &App, t: &Json, id: &str, ours: &Json) {
        let text = |k: &str| ours.get("set").get(k).as_str().unwrap_or("").to_string();
        if self.tell(app, Do::Add { id: id.into(), share: text("share"), path: text("path"), link: String::new() })
            && self.tell(app, Do::Check { id: id.into(), due: true })
        {
            let _ = self.settle(t, id);
        }
    }

    /// Gives one its own folder
    fn house(&self, id: &str) -> Res<()> {
        let ids = Json::Arr(vec![Json::str(id)]);
        self.rpc("torrent_set_location", obj! { "ids": ids, "location": Json::Str(format!("/files/{id}")), "move": Json::Bool(false) }).map(drop)
    }

    /// The same for one that may have been loaded before. The check comes first: what arrives before it would be loaded twice, and on
    /// a fast line that is everything. Transmission waits with the start until the check is over
    fn settle(&self, t: &Json, id: &str) -> Res<()> {
        self.house(id)?;
        if number(t, "size_when_done") > 0 {
            self.check(id)?;
        }
        self.for_one("torrent_start", id)
    }

    fn standard(&self) -> Res<(String, String)> {
        let s = self.json("downloads.json");
        let text = |k: &str| s.get("set").get(k).as_str().unwrap_or("").to_string();
        Some((text("share"), text("path"))).filter(|(s, _)| !s.is_empty()).ok_or("Choose a folder for the downloads first.".into())
    }

    /// Where a new one goes
    fn target(&self, to: Option<Spot>) -> Res<(String, String)> {
        if self.json("downloads.json").get("on").as_bool() != Some(true) {
            return Err(OFF.into());
        }
        to.as_ref().map_or_else(|| self.standard(), words)
    }

    /// Hands a link from our list to Transmission
    fn bring(&self, e: &Entry) -> Res<()> {
        let to = Json::Str(format!("/files/{}", e.id));
        self.rpc("torrent_add", obj! { "filename": Json::str(&e.link), "download_dir": to, "paused": Json::Bool(false) }).map(drop)
    }

    /// A link goes on our list first. So it can wait there until Transmission is loaded, and the NAS has a way to the internet
    fn add_link(&self, app: &App, link: &str, to: Option<Spot>) -> Res<Done> {
        let m = torrents::magnet(link)?;
        let (share, path) = self.target(to)?;
        if self.list().iter().any(|e| e.id == m.id) {
            return Ok((THERE.into(), Some(m.id)));
        }
        app.run(&Cmd::Torrents(Do::Add { id: m.id.clone(), share, path, link: m.link }), "")?;
        // If it does not work now, it is tried again at every look
        if let Some(e) = self.list().iter().find(|e| e.id == m.id) {
            let _ = self.bring(e);
        }
        Ok((String::new(), Some(m.id)))
    }

    fn add_file(&self, app: &App, data: &[u8], to: Option<Spot>) -> Res<Done> {
        let (share, path) = self.target(to)?;
        // Paused in a place of its own, until we know its number and it is on our list
        let p = obj! { "paused": Json::Bool(true), "download_dir": Json::str("/files/new"), "metainfo": Json::Str(base64(data)) };
        let r = self.rpc("torrent_add", p).map_err(|e| if e == SILENT { NOT_NOW.into() } else { e })?;
        let number = |k: &str| r.get(k).get("hash_string").as_str().filter(|i| torrents::good_id(i)).map(str::to_string);
        if let Some(i) = number("torrent_duplicate") {
            if self.list().iter().any(|e| e.id == i) {
                return Ok((THERE.into(), Some(i)));
            }
        }
        let id = number("torrent_added").or_else(|| number("torrent_duplicate")).ok_or(SILENT)?;
        if let Err(e) = app.run(&Cmd::Torrents(Do::Add { id: id.clone(), share, path, link: String::new() }), "") {
            // Nothing of it was loaded, and it is on no list
            let _ = self.release(app, &Entry { id: id.clone(), ..Default::default() }, Whole::No, true, false);
            return Err(e);
        }
        self.house(&id)?;
        self.for_one("torrent_start", &id)?;
        Ok((String::new(), Some(id)))
    }

    /// `whole`: what was found out before, without the lock
    fn remove(&self, app: &App, me: &str, e: Entry, files: bool, whole: Whole, sure: bool) -> Res<String> {
        let id = &e.id[..];
        if lock(&self.mind).moving.as_deref() == Some(id) {
            return Err(MOVING.into());
        }
        if !self.list().iter().any(|n| *n == e) {
            return Err("It has just changed. Look at it again.".into());
        }
        // Before anything is deleted, also not what is in the shared folder
        if whole != Whole::Yes && !sure {
            self.release(app, &e, whole, false, true)?;
        }
        if let Some(s) = app.system().filter(|_| e.stage == Stage::Taken) {
            // Half of it may lie in the folder already, where nobody sees it
            let _ = s.files.place(&place(&e, step::UNDO));
        }
        let mut remark = String::new();
        if e.stage == Stage::Ready && files {
            let at = Spot::new(&e.share, e.path.as_bytes());
            let store = app.store().ok_or(SILENT)?;
            // Somebody may have moved it since. Then it is not ours to look for it, and what has its name now is not ours at all
            let now = app.system().and_then(|s| s.files.number(&at.with(e.place.as_bytes())));
            if now.is_some_and(|n| n != e.ino || n == 0) {
                remark = "It is off the list. In its folder there is something else with this name now, so nothing was deleted there.".into();
            } else if now.is_some() {
                let mut moves = Moves::default();
                let r = store.delete(me, &at, &[e.place.clone().into_bytes()], Delete { bin: true, sure: true, seen: 0 }, &mut moves, &mut |_| true)?;
                if let Some((_, why)) = r.left.first() {
                    return Err(format!("Its files could not be deleted. {why}").into());
                }
            }
        }
        self.release(app, &e, whole, true, true)?;
        let mut m = lock(&self.mind);
        m.trouble.retain(|(i, ..)| i != id);
        m.staged.retain(|(i, ..)| i != id);
        Ok(remark)
    }
}

impl Loads for NasLoads {
    fn loading(&self) -> Option<u64> {
        // What was heard last. Nobody is asked for this, `live` comes every two seconds
        lock(&self.mind).torrents.as_ref()?;
        self.moment().loading()
    }

    fn view(&self, _: &App) -> Option<Json> {
        let first = lock(&self.mind).looked.replace(Instant::now()).is_none_or(|l| l.elapsed() > LOOKS);
        if first {
            self.poke();
        }
        self.moment().json()
    }

    fn there(&self) -> bool {
        self.moment().json().is_some()
    }

    fn act(&self, app: &App, me: &str, a: Act) -> Res<Done> {
        let helper = |d: Do| app.run(&Cmd::Torrents(d), "");
        // Whether all files are there is found out before anybody has to wait for the lock
        let mut whole = vec![];
        for e in self.list() {
            let far = match &a {
                Act::Remove { id, .. } if *id == e.id => true,
                Act::Clear if e.stage == Stage::Ready => false,
                _ => continue,
            };
            // Half ones belong only to the NAS. The owner has seen on the page what is deleted then
            let w = if e.stage == Stage::Ready && !matches!(a, Act::Remove { sure: true, .. }) { self.whole(app, &e, far) } else { Ok(Whole::Yes) };
            whole.push((e, w));
        }
        let _turn = lock(&self.turn);
        let nothing = Ok((String::new(), None));
        let r = match a {
            Act::On => helper(Do::On).map(|t| (t, None)),
            Act::Off => helper(Do::Off).and(nothing),
            Act::Set { to, rest } => {
                let mut all = rest;
                if let Some(at) = to {
                    let (share, path) = words(&at)?;
                    all.extend([("share".to_string(), share), ("path".to_string(), path)]);
                }
                helper(Do::Set(all)).and(nothing)
            }
            Act::Add { link, to } => self.add_link(app, &link, to),
            Act::File { data, to } => self.add_file(app, &data, to),
            Act::Pause(id) => self.pause(id).and(nothing),
            Act::Go(id) => {
                lock(&self.mind).halt.retain(|i| id.as_ref().is_some_and(|id| id != i));
                // What has stopped with a fault goes on from what is really on the disk
                let list = self.list();
                for e in list.iter().filter(|e| e.check && e.fault > 0 && id.as_ref().is_none_or(|i| *i == e.id)) {
                    self.check(&e.id)?;
                }
                // It was moved or deleted. Once more into the same folder
                for e in list.iter().filter(|e| e.gone && id.as_ref() == Some(&e.id)) {
                    helper(Do::Add { id: e.id.clone(), share: e.share.clone(), path: e.path.clone(), link: String::new() })?;
                }
                let mine = |t: &Json| list.iter().any(|e| e.stage != Stage::Ready && id.as_ref().is_none_or(|i| *i == e.id) && t.get("hash_string").as_str() == Some(&e.id));
                for t in self.ask_all().iter().flatten().filter(|t| number(t, "error") == 3 && mine(t)) {
                    self.for_one("torrent_verify", t.get("hash_string").as_str().unwrap_or(""))?;
                }
                self.some_or_all("torrent_start", id).and(nothing)
            }
            Act::Remove { files, sure, .. } => match whole.pop().ok_or("This download is not on the list any more.")? {
                // It cannot even be looked for: the disk or the shared folder is not there
                (_, Err(why)) => Err(format!("?{NONE_LEFT} {why}").into()),
                (e, Ok(w)) => self.remove(app, me, e, files, w, sure).map(|t| (t, None)),
            },
            Act::Free(id) => {
                let e = self.list().into_iter().find(|e| e.id == id && e.kept).ok_or("There is no second copy any more.")?;
                self.release(app, &e, Whole::Part, true, false).and(nothing)
            }
            Act::Clear => {
                let shared: Vec<Json> = self.ask_or_gone()?.unwrap_or_default();
                let still = |e: &Entry| shared.iter().any(|t| t.get("hash_string").as_str() == Some(&e.id));
                let mut stay = 0;
                let now = self.list();
                for (e, w) in whole.iter().filter(|(e, _)| !still(e) && now.contains(e)) {
                    match w {
                        Ok(Whole::Yes) => self.release(app, e, Whole::Yes, false, true)?,
                        _ => {
                            stay += 1;
                            helper(Do::Kept { id: e.id.clone(), on: true })?;
                        }
                    }
                }
                let text = match stay {
                    0 => String::new(),
                    1 => "One stays on the list, because not all of its files are where they were.".into(),
                    n => format!("{n} stay on the list, because not all of their files are where they were."),
                };
                Ok((text, None))
            }
            Act::Folder { id, to } => {
                let (share, path) = words(&to)?;
                // It is on its way into the old one, and nobody could say afterwards where it is
                if lock(&self.mind).moving.as_deref() == Some(&id) {
                    return Err(MOVING.into());
                }
                if let Some((e, s)) = self.list().iter().find(|e| e.id == id && e.stage == Stage::Taken).zip(app.system()) {
                    // It is there, only our list does not say so yet. If the old folder cannot be reached any more, nothing is in the way
                    if s.files.place(&place(e, step::UNDO)).is_ok_and(|r| r.what != 0) {
                        self.poke();
                        return Err(MOVING.into());
                    }
                }
                helper(Do::Add { id: id.clone(), share, path, link: String::new() })?;
                let mut m = lock(&self.mind);
                m.trouble.retain(|(i, ..)| *i != id);
                m.staged.retain(|(i, ..)| *i != id);
                nothing
            }
        };
        if r.is_ok() {
            // The page looks again at once, and shall see what it has just done
            let all = self.ask_all();
            lock(&self.mind).torrents = all;
        }
        self.poke();
        r
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn as_text() {
        for (d, t) in [(&b""[..], ""), (b"f", "Zg=="), (b"fo", "Zm8="), (b"foo", "Zm9v"), (b"foob", "Zm9vYg=="), (b"\xff\xfe\xfd", "//79")] {
            assert_eq!(base64(d), t);
        }
    }

    #[test]
    fn nothing_without_a_way() {
        let root = std::env::temp_dir().join(format!("featherd-way-{}", std::process::id()));
        std::fs::create_dir_all(root.join("run/feather")).unwrap();
        let set = feather_common::settings::Settings::default;
        let app = App::new(crate::api::Source::System(crate::sys::Sys::new(root.clone(), set())), set());
        let ask = || (app.downloads().status, app.change_downloads("anna", b"do=on").status, app.loads().and_then(|l| l.loading()));
        let there = || app.loads().is_some_and(|l| l.there());
        // `feather-ctl` has never written it, or says that there is no way
        assert_eq!(ask(), (404, 404, None));
        assert!(!there());
        let list = root.join("run/feather/downloads.json");
        std::fs::write(&list, "null").unwrap();
        assert_eq!(ask(), (404, 404, None));
        // Now there is one. Nobody is there to switch it on in this test
        std::fs::write(&list, r#"{"on":false,"network":"open","set":{},"list":[]}"#).unwrap();
        assert_eq!(ask(), (200, 400, None));
        assert!(there());
        std::fs::remove_dir_all(&root).unwrap();
    }

    #[test]
    fn what_has_to_wait() {
        let id = "0123456789abcdef0123456789abcdef01234567";
        let root = std::env::temp_dir().join(format!("featherd-wait-{}", std::process::id()));
        std::fs::create_dir_all(root.join("run/feather")).unwrap();
        let set = feather_common::settings::Settings::default;
        let app = App::new(crate::api::Source::System(crate::sys::Sys::new(root.clone(), set())), set());
        let one = format!(r#"{{"id":"{id}","share":"Films","path":"","stage":"loading","check":true}}"#);
        std::fs::write(root.join("run/feather/downloads.json"), format!(r#"{{"on":true,"network":"open","set":{{}},"list":[{one}]}}"#)).unwrap();
        let me = &app.system().unwrap().loads;
        // Another folder while it is on its way into the old one: nobody could say afterwards where it is
        let to = || Act::Folder { id: id.into(), to: Spot::new("Films", b"In") };
        lock(&me.mind).moving = Some(id.into());
        assert_eq!(me.act(&app, "anna", to()).unwrap_err(), MOVING);
        assert_eq!(me.act(&app, "anna", Act::Remove { id: id.into(), files: true, sure: false }).unwrap_err(), MOVING);
        lock(&me.mind).moving = None;
        assert_ne!(me.act(&app, "anna", to()).unwrap_err(), MOVING);
        // A pause would end the check early, so it waits
        me.act(&app, "anna", Act::Pause(Some(id.into()))).unwrap();
        assert_eq!(lock(&me.mind).halt, [id]);
        assert!(me.act(&app, "anna", Act::Go(None)).is_err());
        assert!(lock(&me.mind).halt.is_empty());
        // Transmission runs and says nothing: its files are not touched under it
        std::fs::write(root.join(WENT), "5").unwrap();
        assert_eq!(me.act(&app, "anna", Act::Remove { id: id.into(), files: true, sure: false }).unwrap_err(), SILENT);
        assert_eq!(me.act(&app, "anna", Act::Clear).unwrap_err(), SILENT);
        std::fs::remove_dir_all(&root).unwrap();
    }

    /// A made-up Transmission. It gives these answers to "torrent_get", the last one again and again, and writes down what it is asked
    #[cfg(target_os = "linux")]
    fn made_up<T: AsRef<[u8]>>(root: &Path, answers: &[T]) -> Arc<Mutex<Vec<String>>> {
        let at = root.join(WORLD.trim_start_matches('/')).join(SOCKET);
        std::fs::create_dir_all(at.parent().unwrap()).unwrap();
        let door = std::os::unix::net::UnixListener::bind(&at).unwrap();
        let mut answers: Vec<Vec<u8>> = answers.iter().rev().map(|a| a.as_ref().to_vec()).collect();
        let heard = Arc::new(Mutex::new(vec![]));
        let all = heard.clone();
        std::thread::spawn(move || {
            while let Ok((mut s, _)) = door.accept() {
                let (mut b, mut one) = (vec![], [0; 2048]);
                // The question ends with the bracket around everything
                while !b.ends_with(b"}}") {
                    let n = s.read(&mut one).unwrap();
                    assert!(n > 0, "half a question");
                    b.extend_from_slice(&one[..n]);
                }
                let t = String::from_utf8(b).unwrap();
                let method = Json::parse(t.split("\r\n\r\n").nth(1).unwrap()).unwrap().get("method").as_str().unwrap().to_string();
                let list = if method != "torrent_get" { &b""[..] } else if answers.len() > 1 { &answers.pop().unwrap() } else { &answers[0] };
                lock(&all).push(method);
                s.write_all(&[b"HTTP/1.1 200 OK\r\n\r\n{\"result\":{\"torrents\":[", list, b"]}}"].concat()).unwrap();
            }
        });
        heard
    }

    /// One of them has a tracker that answers in letters of its own. All of them are on the page
    #[test]
    #[cfg(target_os = "linux")]
    fn a_tracker_with_other_letters() {
        let root = std::env::temp_dir().join(format!("featherd-letters-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&root);
        made_up(&root, &[b"{\"name\":\"One\"},{\"name\":\"Two\",\"error\":2,\"error_string\":\"nicht verf\xfcgbar\"}"]);
        let all = NasLoads::new(&root).ask_all().unwrap();
        assert_eq!((all.len(), all[1].get("error_string").as_str()), (2, Some("nicht verf\u{fffd}gbar")));
        std::fs::remove_dir_all(&root).unwrap();
    }

    /// Everybody else waits meanwhile, so it has to be there in time, and no longer than any real one
    #[test]
    fn an_answer_has_an_end() {
        struct Slow(usize);
        impl Read for Slow {
            fn read(&mut self, b: &mut [u8]) -> io::Result<usize> {
                std::thread::sleep(Duration::from_millis(20));
                self.0 = self.0.saturating_sub(1);
                Ok(b.len().min(1).min(self.0))
            }
        }
        let time = Duration::from_millis(500);
        assert_eq!(whole_answer(Slow(5), time).unwrap().len(), 4);
        assert!(whole_answer(Slow(100), time).is_err());
        let long = |n: usize| whole_answer(io::repeat(b'x').take(n as u64), Duration::from_secs(60)).map(|b| b.len()).ok();
        assert_eq!((long(1 << 20), long(2 << 20)), (Some(1 << 20), None));
    }

    /// As many as the list takes, each with the longest name and the longest words that Transmission gives on, and every letter written as six.
    /// How long those are stands in the patch for it
    #[test]
    #[cfg(target_os = "linux")]
    fn the_longest_answer() {
        let patch = "../../parts/torrents/patches/transmission-feather/0005-words-of-strangers-are-short-and-can-be-read.patch";
        let patch = std::fs::read_to_string(Path::new(env!("CARGO_MANIFEST_DIR")).join(patch)).unwrap();
        let most = |what: &str| {
            let new = patch.lines().filter(|l| l.starts_with('+') && l.contains(what));
            let n = new.flat_map(|l| l.split(|c: char| !c.is_ascii_digit())).filter_map(|n| n.parse().ok()).max().unwrap();
            format!("\"{}\"", "\\u0001".repeat(n))
        };
        let one = FIELDS.map(|f| match f {
            "name" => format!("\"{f}\":{}", most("name.substr")),
            "error_string" => format!("\"{f}\":{}", most("errmsg")),
            "hash_string" | "download_dir" => format!("\"{f}\":\"/files/{ONE}\""),
            _ => format!("\"{f}\":{}", u64::MAX),
        });
        let all = vec![format!("{{{}}}", one.join(",")); torrents::MOST].join(",");
        assert!(all.len() < MAX_ANSWER * 4 / 5, "{} bytes, and no more than {MAX_ANSWER} are read", all.len());
        let root = std::env::temp_dir().join(format!("featherd-longest-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&root);
        made_up(&root, &[all]);
        assert_eq!(NasLoads::new(&root).ask_all().unwrap().len(), torrents::MOST);
        std::fs::remove_dir_all(&root).unwrap();
    }

    /// What arrives before the check would be loaded twice, so the start comes last
    #[test]
    #[cfg(target_os = "linux")]
    fn the_check_comes_before_the_start() {
        let id = "0123456789abcdef0123456789abcdef01234567";
        let root = std::env::temp_dir().join(format!("featherd-order-{}", std::process::id()));
        let heard = made_up(&root, &[""]);
        let set = feather_common::settings::Settings::default;
        let app = App::new(crate::api::Source::System(crate::sys::Sys::new(root.clone(), set())), set());
        let me = &app.system().unwrap().loads;
        me.settle(&obj! { "size_when_done": Json::num(9) }, id).unwrap();
        assert_eq!(*lock(&heard), ["torrent_set_location", "torrent_verify", "torrent_start"]);
        // The next look does not ask for the same check again
        assert_eq!(me.this_start().asked, [id]);
        std::fs::remove_dir_all(&root).unwrap();
    }

    /// From the start after a power cut to the check, look by look: never "problem", "paused" or "ready"
    #[test]
    #[cfg(target_os = "linux")]
    fn the_words_after_a_power_cut() {
        let id = "0123456789abcdef0123456789abcdef01234567";
        let root = std::env::temp_dir().join(format!("featherd-words-{}", std::process::id()));
        let t = |status: u32, dir: &str| format!(r#"{{"hash_string":"{id}","status":{status},"size_when_done":9,"left_until_done":4,"download_dir":"/files/{dir}"}}"#);
        // Its door is open, and it has not read its list. Then it has lost its note. Then the check waits, runs, and is over
        let heard = made_up(&root, &["", &t(0, "new"), &t(1, id), &t(2, id), &t(4, id)]);
        for (f, text) in [
            ("proc/uptime", "103.50 90.00\n"),
            (WENT, "100.00\n"),
            ("run/feather/torrents.json", r#"{"state":"starting","text":""}"#),
            ("run/feather/downloads.json", &format!(r#"{{"on":true,"network":"open","set":{{}},"list":[{{"id":"{id}","share":"Films","path":"","stage":"loading","check":true}}]}}"#)),
        ] {
            std::fs::create_dir_all(root.join(f).parent().unwrap()).unwrap();
            std::fs::write(root.join(f), text).unwrap();
        }
        let set = feather_common::settings::Settings::default;
        let app = Arc::new(App::new(crate::api::Source::System(crate::sys::Sys::new(root.clone(), set())), set()));
        let me = &app.system().unwrap().loads;
        for (look, want) in ["waiting", "checking", "checking", "checking", "checking"].iter().enumerate() {
            me.round(&app);
            let j = me.moment().json().unwrap();
            let l = &j.get("list").items()[0];
            assert_eq!((l.get("state").as_str(), l.get("error").as_str()), (Some(*want), Some("")), "look {look}");
        }
        assert_eq!(lock(&heard).iter().filter(|m| *m == "torrent_verify").count(), 1);
        // A minute later an empty answer is the truth
        std::fs::write(root.join("proc/uptime"), "161.00 90.00\n").unwrap();
        assert!(!me.still_reads());
        std::fs::remove_dir_all(&root).unwrap();
    }

    /// Everybody whom featherd asks, made up: Transmission has this one if it runs, the file helper says how much of it the owner has, and
    /// feather-ctl cannot write if `full`. What they are asked is written down in one list, in order
    #[cfg(target_os = "linux")]
    struct Partners {
        root: PathBuf,
        app: Arc<App>,
        heard: Arc<Mutex<Vec<String>>>,
        check: Arc<Mutex<Option<u64>>>,
        full: Arc<Mutex<bool>>,
    }

    #[cfg(target_os = "linux")]
    const ONE: &str = "0123456789abcdef0123456789abcdef01234567";

    #[cfg(target_os = "linux")]
    impl Partners {
        fn new(name: &str, runs: bool, entry: &str) -> Partners {
            use std::os::unix::net::UnixListener;
            let root = std::env::temp_dir().join(format!("featherd-{name}-{}", std::process::id()));
            let _ = std::fs::remove_dir_all(&root);
            std::fs::create_dir_all(root.join("run/feather")).unwrap();
            let heard = if runs {
                made_up(&root, &[&format!(r#"{{"hash_string":"{ONE}","status":6,"size_when_done":9,"left_until_done":0,"uploaded_ever":99,"download_dir":"/files/{ONE}"}}"#)])
            } else {
                Arc::new(Mutex::new(vec![]))
            };
            let (check, full) = (Arc::new(Mutex::new(Some(1))), Arc::new(Mutex::new(false)));
            let list = format!(r#"{{"on":{runs},"network":"open","set":{{"after":"none"}},"list":[{{"id":"{ONE}","share":"Films","path":"","place":"Album","size":9,{entry}}}]}}"#);
            std::fs::write(root.join("run/feather/downloads.json"), list).unwrap();
            std::fs::write(root.join("run/feather/torrents.json"), r#"{"state":"starting","text":""}"#).unwrap();
            let (door, all, answer) = (UnixListener::bind(root.join(feather_common::files::SOCKET)).unwrap(), heard.clone(), check.clone());
            std::thread::spawn(move || {
                while let Ok((s, _)) = door.accept() {
                    let mut t = feather_common::files::Talk::new(s, Duration::from_secs(5)).unwrap();
                    let a = t.asked().unwrap();
                    lock(&all).push(match a.flag {
                        _ if a.word != Word::Place => format!("{:?}", a.word),
                        step::CHECK => format!("CHECK {}", a.names.len()),
                        step::MAKE => "MAKE".into(),
                        n => format!("step {n}"),
                    });
                    let what = match a.flag {
                        step::CHECK => *lock(&answer),
                        step::WHERE | step::UNDO => Some(0),
                        _ => Some(5),
                    };
                    let say = |n: u64| feather_common::files::Say::Yes([&n.to_be_bytes()[..], &6u64.to_be_bytes(), b"In\0Album"].concat());
                    t.say(&what.map_or(feather_common::files::Say::No("The disk is not there.".into()), say), None).unwrap();
                }
            });
            let (door, all, no) = (UnixListener::bind(root.join("run/feather/ctl.sock")).unwrap(), heard.clone(), full.clone());
            std::thread::spawn(move || {
                while let Ok((mut s, _)) = door.accept() {
                    let words = feather_common::wire::read_request(&mut s).unwrap().0;
                    lock(&all).push(words[1..].iter().filter(|w| *w != ONE).cloned().collect::<Vec<_>>().join(" "));
                    let ok = !*lock(&no);
                    let _ = feather_common::wire::send_answer(&mut s, ok, if ok { "" } else { "The NAS could not save the change." });
                }
            });
            let set = feather_common::settings::Settings::default;
            let app = Arc::new(App::new(crate::api::Source::System(crate::sys::Sys::new(root.clone(), set())), set()));
            Partners { root, app, heard, check, full }
        }

        fn me(&self) -> &NasLoads {
            &self.app.system().unwrap().loads
        }

        /// One look, and everything that it has begun beside. Then what was asked, without the looks themselves
        fn look(&self) -> Vec<String> {
            self.me().round(&self.app);
            for _ in 0..500 {
                let m = lock(&self.me().mind);
                if m.moving.is_none() && !m.looking {
                    break;
                }
                drop(m);
                std::thread::sleep(Duration::from_millis(10));
            }
            self.told()
        }

        fn told(&self) -> Vec<String> {
            std::mem::take(&mut *lock(&self.heard)).into_iter().filter(|h| h != "torrent_get" && h != "session_set").collect()
        }
    }

    #[cfg(target_os = "linux")]
    impl Drop for Partners {
        fn drop(&mut self) {
            let _ = std::fs::remove_dir_all(&self.root);
        }
    }

    /// Whatever the owner presses, and whether Transmission runs or not: what it has loaded is only deleted if all of it is in the shared
    /// folder, or if he has said so after he has read what that means
    #[test]
    #[cfg(target_os = "linux")]
    fn nothing_goes_before_somebody_has_looked() {
        let deletes = |all: &[String]| all.iter().any(|h| h == "torrent_remove" || h == "forget" || h == "Delete");
        for runs in [false, true] {
            let p = Partners::new(&format!("look{runs}"), runs, r#""stage":"ready","ino":5"#);
            let act = |a: Act| (p.me().act(&p.app, "anna", a), p.told());
            let remove = |files, sure| Act::Remove { id: ONE.into(), files, sure };
            for check in [Some(0), Some(2), None] {
                *lock(&p.check) = check;
                for files in [false, true] {
                    let (r, all) = act(remove(files, false));
                    assert!(r.as_ref().is_err_and(|e| e.starts_with('?')) && !deletes(&all), "{runs} {check:?} {files}: {r:?} {all:?}");
                }
                let (r, all) = act(Act::Clear);
                assert!(!deletes(&all), "{runs} {check:?}: {all:?}");
                // Is it still with Transmission? Then it is not one of those that can go
                assert_eq!(r.unwrap().0.contains("stays on the list"), !runs);
                assert_eq!(all, if runs { vec!["CHECK 3"] } else { vec!["CHECK 3", "kept on"] });
                let (r, all) = act(remove(false, true));
                assert!(r.is_ok() && all.last().unwrap() == "forget", "he has decided it: {r:?} {all:?}");
            }
            *lock(&p.check) = Some(1);
            let (r, all) = act(remove(false, false));
            assert_eq!((r.unwrap().0, all), (String::new(), if runs { vec!["CHECK 2".to_string(), "torrent_remove".into(), "forget".into()] } else { vec!["CHECK 2".into(), "forget".into()] }));
            if !runs {
                assert_eq!(act(Act::Clear).1, ["CHECK 3", "forget"]);
            }
        }
    }

    /// Its time is over: the sharing ends in any case, and only the deletion depends on what the owner has
    #[test]
    #[cfg(target_os = "linux")]
    fn the_sharing_ends() {
        for (check, then) in [(Some(1), Some("torrent_remove")), (Some(2), Some("kept on")), (Some(0), Some("gone")), (None, None)] {
            let p = Partners::new(&format!("ends{check:?}"), true, r#""stage":"ready","ino":5"#);
            *lock(&p.check) = check;
            let mut want = vec!["torrent_stop", "CHECK 2"];
            want.extend(then);
            assert_eq!(p.look(), want);
            if check.is_none() {
                // Not at each look, or the disks would never sleep
                assert_eq!(p.look(), ["torrent_stop"]);
            }
        }
        // The owner lets the second copy go
        let p = Partners::new("free", true, r#""stage":"ready","ino":5,"kept":true"#);
        assert_eq!(p.look(), ["torrent_stop"], "it stays until then");
        let j = p.me().moment().json().unwrap();
        assert!(j.get("list").items()[0].get("error").as_str().unwrap().contains("keeps its own copy"));
        p.me().act(&p.app, "anna", Act::Free(ONE.into())).unwrap();
        assert_eq!(p.told(), ["torrent_remove", "kept off"]);
    }

    /// The list cannot be written: it waits, the page says why, and what was copied already is not copied again
    #[test]
    #[cfg(target_os = "linux")]
    fn a_list_that_cannot_be_written() {
        let p = Partners::new("full", true, r#""stage":"taken","dir":6"#);
        *lock(&p.full) = true;
        assert_eq!(p.look(), ["MAKE", "staged 5 6", "staged 5 6", "staged 5 6"]);
        assert_eq!(p.look(), [""; 0], "it waits");
        let l = p.me().moment().json().unwrap().get("list").items()[0].clone();
        assert_eq!((l.get("state").as_str(), l.get("error").as_str()), (Some("problem"), Some(NOT_NOTED)));
        lock(&p.me().mind).trouble.clear();
        *lock(&p.full) = false;
        assert_eq!(p.look(), ["staged 5 6", "step 1", "placed 9 5 Album Films In"]);
    }

    /// The first check after a refusal begins at once, the next ones wait, or a bad disk would be written to without an end
    #[test]
    #[cfg(target_os = "linux")]
    fn a_bad_disk_gets_a_rest() {
        let id = "0123456789abcdef0123456789abcdef01234567";
        let root = std::env::temp_dir().join(format!("featherd-rest-{}", std::process::id()));
        let heard = made_up(&root, &[&format!(r#"{{"hash_string":"{id}","status":6,"size_when_done":9,"left_until_done":0,"download_dir":"/files/{id}"}}"#)]);
        std::fs::create_dir_all(root.join("run/feather")).unwrap();
        let set = feather_common::settings::Settings::default;
        let app = Arc::new(App::new(crate::api::Source::System(crate::sys::Sys::new(root.clone(), set())), set()));
        let me = &app.system().unwrap().loads;
        let checks = || lock(&heard).iter().filter(|m| *m == "torrent_verify").count();
        for (fault, want) in [(2, 0), (1, 1)] {
            let list = format!(r#"{{"on":true,"network":"open","set":{{}},"list":[{{"id":"{id}","share":"Films","path":"","stage":"loading","check":true,"fault":{fault}}}]}}"#);
            std::fs::write(root.join("run/feather/downloads.json"), list).unwrap();
            me.round(&app);
            me.round(&app);
            assert_eq!(checks(), want, "fault {fault}");
        }
        // "Try again" does not wait
        me.act(&app, "anna", Act::Go(Some(id.into()))).unwrap();
        assert_eq!(checks(), 2);
        std::fs::remove_dir_all(&root).unwrap();
    }

    #[test]
    fn a_folder_for_each() {
        let id = "0123456789abcdef0123456789abcdef01234567";
        for (dir, yes) in [(format!("/files/{id}"), true), ("/files/new".into(), false), ("/files".into(), false), (format!("/files/{id}/x"), false)] {
            assert_eq!(in_its_folder(&obj! { "download_dir": Json::str(&dir) }, id), yes, "{dir}");
        }
        assert!(in_its_folder(&Json::Null, id));
    }

    #[test]
    fn answers_of_transmission() {
        let b = b"HTTP/1.1 409 Conflict\r\nServer: T\r\nx-transmission-session-id: abC123\r\n\r\nbody";
        assert_eq!(parse(b), Some((409, Some("abC123".into()), &b"body"[..])));
        assert_eq!(parse(b"HTTP/1.1 200 OK\r\nX-Transmission-Session-Id: a b\r\n\r\n{}"), Some((200, None, &b"{}"[..])));
        for bad in [&b""[..], b"HTTP/1.1 200 OK\r\n", b"\r\n\r\n", b"HTTP/1.1 x\r\n\r\n", b"\xff\r\n\r\n"] {
            assert_eq!(parse(bad), None);
        }
    }
}

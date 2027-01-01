//! The file helper: the only part of the web page that gets at files in the shared folders.
//!
//! `feather-ctl files` starts as root, opens its socket and becomes `feather-files` for good, the account that owns all
//! shared files. It answers only `featherd`, one question per connection, see `common/src/files.rs`. To read a file it
//! only opens it and hands it over, so a slow browser never keeps anything busy here.
//!
//! Deleted files go into the recycle bin in the same way as with ksmbd, see `kernel/patches/shares/README.md`.

use crate::env::Env;
use crate::marks;
use crate::ops::{ADMIN, CLOCK_IS_RIGHT, CONF};
use feather_common::conf::Conf;
use feather_common::files::{how, step, Ask, Found, Name, Say, Sum, Talk, Word, CHANGED, GONE, OWN_RULES, SOCKET, TAKEN, TICK};
use feather_common::kernel::{self, stat_open, Access, Dir, Limits, Stat};
use feather_common::rules::{good_name, good_path, look, Folder, FILES, MAX_PATH};
use feather_common::shares::{BIN, DATA, FILE_OWNER};
use feather_common::torrents;
use feather_common::util::{now_nanos, random};
use feather_common::{log, Msg, Res};
use std::collections::HashSet;
use std::fs::{File, Permissions};
use std::hash::{DefaultHasher, Hash, Hasher};
use std::io::{self, ErrorKind};
use std::os::unix::fs::{chown, PermissionsExt};
use std::os::unix::net::{UnixListener, UnixStream};
use std::sync::atomic::{AtomicUsize, Ordering::Relaxed};
use std::sync::{Arc, Condvar, Mutex};
use std::time::{Duration, Instant};

const WEB: &str = "feather";
/// May do everything in folders with rules of their own
pub const HELPER_GROUP: &str = "feather-owner";
/// As ksmbd makes them, see `create mask` and `directory mask` in ksmbd-global.conf
const NEW_FILE: u32 = 0o664;
const NEW_FOLDER: u32 = 0o775;
/// Of the file system, not of the owner
const LOST: &[u8] = b"lost+found";
const MAX_THREADS: usize = 16;
const STACK: usize = 128 * 1024;
/// How long the other side may be silent. Also what a zip waits for a slow browser
const SILENT: Duration = Duration::from_secs(90);
const NEWS: Duration = Duration::from_millis(if cfg!(test) { 0 } else { 200 });
const PORTION: usize = 32 * 1024;
/// Folders up to this size, some 4000 names, are searched for names that only differ in case, as in the kernel
const SEARCH: u64 = 128 * 1024;
/// Of more names than this nobody keeps track. A table for so many has 131,072 places of 9 bytes, 1.2 MB, and while it grows the
/// one of half the size is there as well. With all threads at once that is 28 MB. Together with `TREES` and 2 MB of stacks, 18 of the
/// 64 MB are left
const MANY: usize = 114_000;
/// What all questions together may keep in mind about trees of folders. Everything else that they need has a
/// limit of its own, so with this the program stays well below `MEMORY` and never has to end because of it
const TREES: usize = 16 << 20;
const MEMORY: u32 = 64 << 20;

const NO_SHARE: &str = "That folder does not exist any more.";
const TOO_MANY: &str = "There are too many folders in this for one step. Do it in smaller parts.";
const NO_BIN: &str = "This folder has no recycle bin.";
const NO_SPACE: &str = "There is not enough space on the disk.";
const BIN_GONE: &str = "This folder has no recycle bin any more, so the old file would be gone for good. Nothing was changed.";
const NO_FILE: &str = "There is a folder with that name.";
pub const DAMAGED: &str = "The NAS could not do that.";
pub const UNREADABLE: &str = "The disk could not read this. Look at its health on the page Disks.";
const MORE_OPEN: &str = "This comes from a folder with rules of its own, and other people can use the place where it was. Put it back all the same?";

/// A socket for the page and root, and the number of the user that the page runs as
pub fn socket(env: &Env, name: &str) -> Res<(UnixListener, Option<u32>)> {
    let path = env.root.join(name);
    let failed = |e: io::Error| crate::env::failed(name, &e);
    let _ = std::fs::remove_file(&path);
    // Connecting needs the right to write, which only root has until the next step
    let listener = UnixListener::bind(&path).map_err(failed)?;
    let web = env.id("/etc/group", WEB);
    chown(&path, None, web).map_err(failed)?;
    std::fs::set_permissions(&path, Permissions::from_mode(if web.is_some() { 0o660 } else { 0o600 })).map_err(failed)?;
    Ok((listener, env.id("/etc/passwd", WEB)))
}

/// Whether the other side is the page, root or ourselves
pub fn is_known(s: &UnixStream, web: Option<u32>) -> bool {
    let who = kernel::peer(s);
    let known = who.is_some() && (who == Some(0) || who == Some(kernel::my_uid()) || who == web);
    if !known {
        log!("feather-ctl: refused a request about files from user {who:?}");
    }
    known
}

pub fn run(env: &Env) -> Res<String> {
    let (listener, web) = socket(env, SOCKET)?;

    // It keeps a right that this program gives away in the next step. Without it everything works but the names
    if let Err(e) = marks::start(env) {
        log!("feather-ctl files: cannot note who deletes something: {e}");
    }
    // On a PC, the memory of each thread alone reserves more addresses than this
    let memory = cfg!(target_arch = "arm").then_some(MEMORY);
    let limits = Limits { files: Some(256), memory };
    kernel::become_user(&env.root, FILE_OWNER, HELPER_GROUP, &limits).map_err(|e| format!("feather-ctl files: {e}"))?;
    kernel::no_umask();
    // One barrier of several, so a system without it still works
    if let Err(e) = kernel::refuse_the_rest() {
        log!("feather-ctl files: runs without seccomp: {e}");
    }

    // A thread for each question, up to a limit. Without questions nothing runs
    let busy = Arc::new((Mutex::new(0), Condvar::new()));
    for s in listener.incoming() {
        let s = match s {
            Ok(s) => s,
            Err(e) => {
                log!("feather-ctl files: {e}");
                std::thread::sleep(Duration::from_secs(1));
                continue;
            }
        };
        if !is_known(&s, web) {
            continue;
        }
        // Without an owner nobody can be signed in. Something of an earlier login may still be on its way
        if kernel::peer(&s) == web && !env.has(ADMIN) {
            continue;
        }
        *busy.1.wait_while(busy.0.lock().unwrap(), |n| *n >= MAX_THREADS).unwrap() += 1;
        let (env, mine) = (env.clone(), busy.clone());
        let done = move || {
            let mut n = mine.0.lock().unwrap();
            *n -= 1;
            if *n == 0 && marks::is_gone() {
                log!("feather-ctl files: starts again, because it cannot note any more who deletes something");
                std::process::exit(1);
            }
            drop(n);
            mine.1.notify_one();
        };
        let r = std::thread::Builder::new().stack_size(STACK).spawn({
            let done = done.clone();
            move || {
                answer(&env, s);
                done();
            }
        });
        if let Err(e) = r {
            log!("feather-ctl files: no thread: {e}");
            done();
        }
    }
    Ok(String::new())
}

/// Whether the helper still answers. Asks for a shared folder without a name, so no disk has to wake up
pub fn ping(env: &Env) -> Res<String> {
    let talk = || -> io::Result<Say> {
        let mut t = Talk::new(UnixStream::connect(env.root.join(SOCKET))?, Duration::from_secs(10))?;
        t.ask(&Ask::default(), None)?;
        t.said()
    };
    match talk() {
        Ok(Say::No(m)) if m == NO_SHARE => Ok(String::new()),
        r => {
            log!("feather-ctl files: no good answer: {:?}", r.map_err(|e| e.to_string()));
            Err("The files on the web page do not answer.".into())
        }
    }
}

pub fn answer(env: &Env, s: UnixStream) {
    let Ok(mut t) = Talk::new(s, SILENT) else { return };
    let ask = match t.asked() {
        Ok(a) => a,
        Err(e) => return log!("feather-ctl files: bad request: {e}"),
    };
    // Nobody has to wait for these, and they can keep a disk busy for a long time
    if matches!(ask.word, Word::Count | Word::Walk | Word::Delete | Word::Rules | Word::Deleted) {
        kernel::step_back(true);
    }
    let r = work(env, &ask, &mut t);
    // Fails if the page does not want to know it any more
    let _ = match r {
        Ok(b) => t.say(&Say::Yes(b), None),
        Err(e) => t.say(&Say::No(e.text().into_owned()), None),
    };
}

/// Why something was not done
pub enum Fail {
    /// A sentence for the page
    No(Msg),
    /// A question. It will be done after a yes
    Ask(Msg),
    /// Nobody wants it any more
    Stopped,
}
pub type Do<T> = Result<T, Fail>;

impl Fail {
    pub fn text(self) -> Msg {
        match self {
            Fail::No(m) | Fail::Ask(m) => m,
            Fail::Stopped => "Stopped.".into(),
        }
    }
}

impl From<&'static str> for Fail {
    fn from(m: &'static str) -> Fail {
        Fail::No(m.into())
    }
}

impl From<io::Error> for Fail {
    fn from(e: io::Error) -> Fail {
        Fail::No(Msg::Borrowed(match e.raw_os_error() {
            Some(libc::ENOENT | libc::ENOTDIR) => GONE,
            Some(libc::EEXIST) => TAKEN,
            Some(libc::ENOSPC | libc::EDQUOT) => NO_SPACE,
            Some(libc::EROFS) => "The disk cannot be written to right now.",
            Some(libc::EACCES | libc::EPERM) => "This belongs to another account, so the page cannot use it.",
            Some(libc::ELOOP | libc::EXDEV) => "This leads out of the shared folder, so the page does not open it.",
            Some(libc::ENOTEMPTY) => "Somebody has just put something new into this folder. Try again.",
            Some(libc::ENAMETOOLONG) => "This name is too long, or there are too many folders inside each other.",
            Some(libc::EIO | libc::EUCLEAN) => {
                log!("feather-ctl files: {e}");
                UNREADABLE
            }
            Some(libc::EINVAL) => "A folder cannot be moved into itself.",
            // The page has gone away
            Some(libc::EPIPE | libc::ECONNRESET | libc::EAGAIN) => return Fail::Stopped,
            _ => {
                if !matches!(e.kind(), ErrorKind::UnexpectedEof | ErrorKind::InvalidInput) {
                    log!("feather-ctl files: {e}");
                }
                DAMAGED
            }
        }))
    }
}

fn is(e: &io::Error, code: i32) -> bool {
    e.raw_os_error() == Some(code)
}

// --- Places -----------------------------------------------------------------------------------

/// Where a shared folder is: the data area, and the path in it. Only what is in the settings of the file server, and on a data disk.
pub fn place_of(env: &Env, name: &[u8]) -> Do<(&'static str, String)> {
    let c = Conf::parse(&env.read(CONF).unwrap_or_default());
    let known = c.sections().into_iter().find(|s| s.as_bytes() == name && !s.eq_ignore_ascii_case("global"));
    let path = known.and_then(|s| c.get(s, "path")).ok_or(NO_SHARE)?.trim_end_matches('/');
    for d in DATA {
        if let Some(rest) = path.strip_prefix(d).and_then(|p| p.strip_prefix('/')) {
            if good_path(rest.as_bytes()) {
                return Ok((d, rest.into()));
            }
        }
    }
    Err("This folder was set up by hand. The page cannot open it.".into())
}

fn share(env: &Env, name: &[u8]) -> Do<Dir> {
    let (data, path) = place_of(env, name)?;
    // Nothing is there if the disk is not: that is no reason to say that somebody has deleted the folder
    Dir::top(&env.path(data)).and_then(|d| d.dir(path.as_bytes())).map_err(|e| env.open(data).err().map_or_else(|| e.into(), Fail::No))
}

/// The folder and the last name of a path
pub fn split(path: &[u8]) -> (&[u8], &[u8]) {
    match path.iter().rposition(|b| *b == b'/') {
        Some(i) => (&path[..i], &path[i + 1..]),
        None => (b"", path),
    }
}

/// Where each folder on the way ends: `a/b` gives 1 and 3
fn ends(p: &[u8]) -> Vec<usize> {
    (1..=p.len()).filter(|i| *i == p.len() || p[*i] == b'/').collect()
}

pub fn join(path: &[u8], name: &[u8]) -> Name {
    if path.is_empty() { name.to_vec() } else { [path, b"/", name].concat() }
}

/// The same for a name that somebody has sent: one step, never a path
fn single(path: &[u8], name: &[u8]) -> Do<Name> {
    if good_name(name) { Ok(join(path, name)) } else { Err(GONE.into()) }
}

fn first(path: &[u8]) -> &[u8] {
    path.split(|b| *b == b'/').next().unwrap_or(b"")
}

fn in_bin(path: &[u8]) -> bool {
    first(path) == BIN.as_bytes()
}

/// A path the page may name at all
fn reachable(path: &[u8]) -> Do<()> {
    if (path.is_empty() || good_path(path)) && first(path) != LOST { Ok(()) } else { Err(GONE.into()) }
}

/// A path that may be made, renamed or deleted. A folder `recycle bin` in other letters is one like any other. Beside a recycle bin,
/// nothing can get such a name, because names in other letters are taken as well
fn changeable(path: &[u8]) -> Do<()> {
    reachable(path)?;
    if path.is_empty() || path == BIN.as_bytes() {
        return Err("The recycle bin and the shared folder itself stay as they are.".into());
    }
    Ok(())
}

// --- Names ------------------------------------------------------------------------------------

/// Small letters, so that names which are the same for Windows are the same here
fn fold(n: &[u8]) -> Name {
    match std::str::from_utf8(n) {
        Ok(s) if !s.is_ascii() => s.to_lowercase().into_bytes(),
        _ => n.to_ascii_lowercase(),
    }
}

/// `name.ext`, `name (2).ext` and so on, never longer than 255 bytes. The same as `recycle_lookup()` in the kernel
fn numbered(name: &[u8], n: u32, folder: bool) -> Name {
    if n == 1 {
        return name.to_vec();
    }
    let dot = name.iter().rposition(|b| *b == b'.').filter(|i| *i > 0 && name.len() - i <= 16 && !folder);
    let (stem, ext) = name.split_at(dot.unwrap_or(name.len()));
    let num = format!(" ({n})");
    let mut len = stem.len().min(255 - num.len() - ext.len());
    // Never cuts a character in two
    while len > 1 && len < stem.len() && stem[len] & 0xc0 == 0x80 {
        len -= 1;
    }
    [&stem[..len], num.as_bytes(), ext].concat()
}

/// Calls `each` with everything in a folder until it returns false
fn names(d: &Dir, mut each: impl FnMut(u8, &[u8]) -> bool) -> io::Result<()> {
    let mut buf = vec![0; PORTION];
    d.rewind()?;
    while let Some(v) = d.next(&mut buf)? {
        if !v.iter().all(|(_, kind, n)| each(*kind, n)) {
            break;
        }
    }
    Ok(())
}

/// How a name is written that is there already, maybe in other letters. In a large folder that takes a moment, so an upload of
/// many new files goes without (`any_size`). The page has looked for all of their names before
fn spelled(d: &Dir, name: &[u8], any_size: bool) -> io::Result<Option<Name>> {
    match d.stat(name) {
        Ok(_) => return Ok(Some(name.to_vec())),
        Err(e) if e.kind() != ErrorKind::NotFound => return Err(e),
        _ => {}
    }
    let (want, mut found) = (fold(name), None);
    if any_size || stat_open(d)?.size <= SEARCH {
        names(d, |_, n| {
            if fold(n) == want {
                found = Some(n.to_vec());
            }
            found.is_none()
        })?;
    }
    Ok(found)
}

/// The names in a folder, to find free ones for many files
struct Used {
    /// One number for each name in small letters: they need little memory, and if two were the same, a file would only get a
    /// number behind its name for nothing. `None`: not read, the folder is large
    names: Option<HashSet<u64>>,
}

fn number_of(name: &[u8]) -> u64 {
    let mut h = DefaultHasher::new();
    fold(name).hash(&mut h);
    h.finish()
}

impl Used {
    /// `any_size`: also if that takes a moment, but only once for all files
    fn new(d: &Dir, any_size: bool) -> io::Result<Used> {
        if !any_size && stat_open(d)?.size > SEARCH {
            return Ok(Used { names: None });
        }
        let mut v = HashSet::new();
        names(d, |_, n| {
            v.insert(number_of(n));
            v.len() <= MANY
        })?;
        Ok(Used { names: Some(v).filter(|v| v.len() <= MANY) })
    }

    /// Calls `take` with free names until it does not say that somebody else was quicker
    fn free(&mut self, name: &[u8], mut take: impl FnMut(&[u8]) -> io::Result<()>) -> io::Result<Name> {
        let mut n = 1;
        while n < u32::MAX / 2 {
            let try_ = numbered(name, n, false);
            // Without the names, the numbers grow quickly, so that the thousandth one is found soon
            n = if self.names.is_none() && n > 9 { n * 2 } else { n + 1 };
            if let Some(all) = &mut self.names {
                if !all.insert(number_of(&try_)) {
                    continue;
                }
                if all.len() > MANY {
                    self.names = None;
                }
            }
            match take(&try_) {
                Err(e) if is(&e, libc::EEXIST) => {}
                r => return r.map(|()| try_),
            }
        }
        Err(ErrorKind::AlreadyExists.into())
    }
}

// --- Questions --------------------------------------------------------------------------------

pub struct News(Instant);

/// Tells how far the work is, now and then, and ends it if nobody waits any more
fn tell(t: &mut Talk, news: &mut News, sum: Sum) -> Do<()> {
    if !news.due() {
        return Ok(());
    }
    if t.is_stopped() {
        return Err(Fail::Stopped);
    }
    t.say(&Say::Sum(sum), None)?;
    Ok(t.flush()?)
}

/// Something that goes wrong with one thing does not stop the others. It is told instead
fn left(t: &mut Talk, asked: &mut bool, name: &[u8], r: Do<()>) -> Do<()> {
    let why = match r {
        Ok(()) => return Ok(()),
        Err(Fail::Stopped) => return Err(Fail::Stopped),
        Err(Fail::No(m)) => m,
        Err(Fail::Ask(m)) => {
            if !std::mem::replace(asked, true) {
                t.say(&Say::Ask(m.to_string()), None)?;
            }
            m
        }
    };
    Ok(t.say(&Say::Left(name.to_vec(), why.into_owned()), None)?)
}

impl News {
    pub fn new() -> News {
        News(Instant::now())
    }

    pub fn due(&mut self) -> bool {
        let now = self.0.elapsed() >= NEWS;
        if now {
            self.0 = Instant::now();
        }
        now
    }
}

/// What the page gets to know. Links, pipes and devices do not exist for it
pub fn entry(name: &[u8], s: &Stat) -> Option<Found> {
    let size = if s.is_file() { s.size } else { 0 };
    (s.is_dir() || s.is_file()).then(|| Found { dir: s.is_dir(), time: s.time.0, size, name: name.to_vec(), ..Found::default() })
}

/// Bytes that are free, and how many an upload may use. The same reserve as for copies of USB sticks
fn space(d: &Dir) -> io::Result<(u64, u64)> {
    let (free, all) = d.space()?;
    Ok((free, free.saturating_sub((all / 50).min(4 << 30))))
}

/// Whatever changes something ends with `sync`: what the page calls done has to be there after a power cut, and the file
/// system alone writes such changes only every 15 seconds
fn work(env: &Env, a: &Ask, t: &mut Talk) -> Do<Vec<u8>> {
    let root = share(env, &a.share)?;
    let path = &a.path[..];
    reachable(path)?;
    let (up, name) = split(path);
    let to = a.names.first().map_or(&b""[..], |n| n);
    let nothing = Ok(vec![]);
    match a.word {
        Word::Look => {
            let s = if path.is_empty() { stat_open(&root)? } else { root.dir(up)?.stat(name)? };
            t.say(&Say::Entry(entry(name, &s).ok_or(GONE)?), None)?;
            Ok(s.id().to_be_bytes().to_vec())
        }
        Word::List => list(&root.dir(path)?, path.is_empty(), t).and(nothing),
        Word::Deleted => deleted(&root, t).and(nothing),
        Word::Count => {
            count(&root.dir(path)?, path.is_empty(), hidden, t).and(nothing)
        }
        Word::Taken => {
            let mut want: Vec<(Name, &Name)> = a.names.iter().map(|n| (fold(n), n)).collect();
            want.sort_unstable();
            let d = root.dir(path)?;
            names(&d, |kind, n| {
                let small = fold(n);
                let from = want.partition_point(|w| w.0 < small);
                want[from..].iter().take_while(|w| w.0 == small).all(|w| {
                    let home = mark_of(&d, if d.stat(w.1).is_ok() { w.1 } else { n });
                    t.say(&Say::Entry(Found { name: w.1.clone(), dir: is_folder(&d, kind, n), home, ..Default::default() }), None).is_ok()
                })
            })?;
            // Nothing has no name
            Ok(mark_of(&d, b""))
        }
        Word::Free => {
            let (free, usable) = space(&root.dir(path)?)?;
            Ok([free.to_be_bytes(), usable.to_be_bytes()].concat())
        }
        Word::Folder => {
            changeable(path)?;
            let d = root.dir(up)?;
            if let Some(name) = spelled(&d, name, true)? {
                t.say(&Say::Entry(Found { dir: d.stat(&name)?.is_dir(), name, ..Default::default() }), None)?;
                return Err(TAKEN.into());
            }
            d.mkdir(name, NEW_FOLDER)?;
            d.sync()?;
            nothing
        }
        Word::Rename => {
            changeable(path)?;
            changeable(to)?;
            let (new_up, new) = split(to);
            let (d, into) = (root.dir(up)?, root.dir(new_up)?);
            // Only other letters is fine, if it is the same file
            if spelled(&into, new, true)?.is_some_and(|n| up != new_up || n != name || n == new) {
                return Err(TAKEN.into());
            }
            d.rename(name, &into, new)?;
            into.sync()?;
            nothing
        }
        Word::Delete => {
            for n in &a.names {
                changeable(&single(path, n)?)?;
            }
            if a.flag != 0 && !in_bin(path) {
                return into_bin(&root, path, &a.names, a.number.try_into().unwrap_or(0), t);
            }
            let d = root.dir(path)?;
            // For good goes only what somebody has seen in the list
            let seen = if in_bin(path) { a.number.saturating_sub(TICK) } else { 0 };
            if in_bin(path) && (seen == 0 || has_moved(&root, path, seen)?) {
                return Err(NEWER.into());
            }
            let mut c = Cleaner { t, sum: Sum::default(), news: News(Instant::now()), seen, newer: false };
            for n in &a.names {
                let r = c.gone(&d, n);
                left(c.t, &mut false, n, r)?;
            }
            // Without this, a folder in the bin that has nothing in it any more would look like a deleted one
            without_empty(&root, path);
            d.sync()?;
            nothing
        }
        Word::Home => {
            if !in_bin(path) {
                return Err(DAMAGED.into());
            }
            let d = root.dir(path)?;
            let (home, mut certain) = home_of(&root, path)?;
            let mut names = vec![];
            for n in &a.names {
                let whole = single(path, n)?;
                let is_dir = d.stat(n).is_ok_and(|s| s.is_dir());
                let (p, sure) = if is_dir { home_of(&root, &whole)? } else { (n.clone(), true) };
                certain &= sure;
                names.push(split(&p).1.to_vec());
            }
            for (i, name) in std::iter::once(home).chain(names).enumerate() {
                t.say(&Say::Entry(Found { dir: i == 0 && !certain, name, ..Found::default() }), None)?;
            }
            nothing
        }
        Word::Restore => {
            let all = a.names.get(1..).unwrap_or(&[]);
            if !in_bin(path) || in_bin(to) || all.len() % 3 != 0 {
                return Err(DAMAGED.into());
            }
            reachable(to)?;
            for p in all.chunks(3) {
                reachable(&single(path, &p[0])?)?;
                changeable(&single(to, if p[1].is_empty() { &p[0] } else { &p[1] })?)?;
            }
            restore(&root, path, to, all, a.flag != 0, t)
        }
        Word::Open => {
            let f = root.file(path)?;
            let s = stat_open(&f)?;
            let e = entry(name, &s).filter(|e| !e.dir).ok_or(GONE)?;
            t.say(&Say::Entry(e), Some(&f))?;
            Ok(s.mark())
        }
        Word::Walk => {
            let mut p = Packer { t, top: path.is_empty() };
            match root.dir(path) {
                Ok(d) => tour(&d, &mut p)?,
                Err(e) if is(&e, libc::ENOTDIR) => p.file(&root.dir(up)?, name, b"")?,
                Err(e) => return Err(e.into()),
            }
            nothing
        }
        Word::New => {
            let d = root.dir(path)?;
            if space(&d)?.1 < a.number {
                return Err(NO_SPACE.into());
            }
            t.say(&Say::Sum(Sum::default()), Some(&d.unnamed(NEW_FILE)?))?;
            Ok(if to.is_empty() { vec![] } else { mark_of(&d, spelled(&d, to, takes_place(a.flag))?.as_deref().unwrap_or(to)) })
        }
        Word::Place => place(env, &root, a, t),
        // Others answer these
        Word::Read | Word::Stick | Word::Pick => Err(DAMAGED.into()),
        Word::Finish => {
            changeable(path)?;
            finish(&root, path, a, t)
        }
        Word::Rules => {
            let d = root.dir(path)?;
            let mut f = Finder { t, news: News(Instant::now()), top: vec![] };
            for n in &a.names {
                changeable(&single(path, n)?)?;
                if d.stat(n).is_ok_and(|s| s.is_dir()) {
                    f.top = n.clone();
                    tour(&d.dir(n)?, &mut f)?;
                }
            }
            nothing
        }
        Word::Steps => {
            t.say(&Say::Step(rules_of(&root)), None)?;
            for end in ends(path) {
                match root.dir(&path[..end]) {
                    Ok(d) => t.say(&Say::Step(rules_of(&d)), None)?,
                    // A file has the rules of its folder
                    Err(e) if is(&e, libc::ENOTDIR) => break,
                    Err(e) => return Err(e.into()),
                }
            }
            nothing
        }
    }
}

/// Whether this is what somebody has noted. If the time of birth is not known, nobody can say so
pub fn is_it(s: &Stat, noted: &[u8]) -> bool {
    s.id() != 0 && s.id().to_string().as_bytes() == noted
}

/// Where the time of the last change begins in what `mark_of` returns: after the folder and `Stat::mark`
const UNTIL_CHANGED: usize = 8 + 40;

/// Which folder this is, and which version of a file is there: nothing more if there is none. Without a time of birth nobody can know
/// that it is still the same one, so then no two answers are alike. A program can write into a file and give it its old time again, but
/// nobody can set `Stat::changed`
fn mark_of(d: &Dir, name: &[u8]) -> Vec<u8> {
    static ANOTHER: AtomicUsize = AtomicUsize::new(0);
    let mut m = stat_open(d).map_or(0, |s| s.id()).to_be_bytes().to_vec();
    if let Ok(s) = d.stat(name) {
        m.extend(s.mark());
        m.extend(s.changed.0.to_be_bytes());
        m.extend(s.changed.1.to_be_bytes());
        if s.id() == 0 {
            m.extend(ANOTHER.fetch_add(1, Relaxed).to_be_bytes());
        }
    }
    m
}

/// Damaged means closed, as for the kernel
fn rules_of(d: &Dir) -> Folder {
    look(d).unwrap_or(Folder { uid: 0, gid: 0, mode: 0, acl: vec![0] })
}

fn list(d: &Dir, top: bool, t: &mut Talk) -> Do<()> {
    let (mut buf, mut n, mut news) = (vec![0; PORTION], 0, News(Instant::now()));
    while let Some(v) = d.next(&mut buf)? {
        for (_, _, name) in v {
            // Something that is gone meanwhile, or that the disk cannot read
            let Ok(s) = d.stat(name) else { continue };
            // The recycle bin has a page of its own
            let Some(mut e) = entry(name, &s).filter(|_| !hidden(top, b"", name)) else { continue };
            if e.dir && s.uid != FILES {
                e.folder = Some(Box::new(d.dir(name).map_or(Folder { acl: vec![0], ..Folder::default() }, |d| rules_of(&d))));
            }
            t.say(&Say::Entry(e), None)?;
            n += 1;
            // The first page of a large folder is there at once
            if n == 100 || news.due() {
                t.flush()?;
            }
        }
    }
    Ok(())
}

// --- Whole folders ----------------------------------------------------------------------------

/// What to do in each folder of a tree
pub trait Visitor {
    /// Names in `below` are visited later. `path` is empty for the first folder
    fn enter(&mut self, d: &Dir, path: &[u8], below: &mut Below) -> Do<()>;
    /// Everything below it was visited
    fn leave(&mut self, _top: &Dir, _path: &[u8]) -> Do<()> {
        Ok(())
    }
    /// A folder that is not open to this program: somebody has made it by hand, or its path is too long
    fn closed(&mut self, _path: &[u8], e: io::Error) -> Do<()> {
        Err(e.into())
    }
}

/// Counts what is kept in mind, over all threads. Gives it back when it is dropped
#[derive(Default)]
pub struct Mind(usize);

static IN_MIND: AtomicUsize = AtomicUsize::new(0);

impl Mind {
    fn more(&mut self, bytes: usize) -> Do<()> {
        self.0 += bytes;
        if IN_MIND.fetch_add(bytes, Relaxed) + bytes > TREES { Err(TOO_MANY.into()) } else { Ok(()) }
    }

    fn less(&mut self, bytes: usize) {
        self.0 -= bytes;
        IN_MIND.fetch_sub(bytes, Relaxed);
    }
}

impl Drop for Mind {
    fn drop(&mut self) {
        IN_MIND.fetch_sub(self.0, Relaxed);
    }
}

/// Names of folders in one piece of memory, because there can be very many
#[derive(Default)]
pub struct Below(Vec<u8>, Mind);

impl Below {
    pub fn push(&mut self, n: &[u8]) -> Do<()> {
        self.1.more(n.len() + 1)?;
        self.0.extend(n);
        self.0.push(0);
        Ok(())
    }

    fn pop(&mut self) -> Option<Name> {
        self.0.pop()?;
        let at = self.0.iter().rposition(|b| *b == 0).map_or(0, |i| i + 1);
        self.1.less(self.0.len() - at + 1);
        Some(self.0.split_off(at))
    }
}

/// Visits a folder and everything below it. No function calls itself, only one folder is open at a time, and each one is
/// opened from the top by the kernel. So neither a deep tree nor somebody who moves folders meanwhile can do harm.
pub fn tour(top: &Dir, v: &mut dyn Visitor) -> Do<()> {
    let (mut path, mut todo) = (vec![], vec![Below::default()]);
    v.enter(top, b"", &mut todo[0])?;
    while let Some(level) = todo.last_mut() {
        let Some(n) = level.pop() else {
            todo.pop();
            if !path.is_empty() {
                v.leave(top, &path)?;
                path.truncate(split(&path).0.len());
            }
            continue;
        };
        let deeper = join(&path, &n);
        match top.dir(&deeper) {
            Ok(d) => {
                let mut below = Below::default();
                v.enter(&d, &deeper, &mut below)?;
                path = deeper;
                todo.push(below);
            }
            // Somebody else has removed it
            Err(e) if e.kind() == ErrorKind::NotFound => {}
            // Or its path is longer than the kernel takes, after somebody has moved a deep folder into another one
            Err(e) if e.kind() == ErrorKind::PermissionDenied || is(&e, libc::ENAMETOOLONG) => v.closed(&deeper, e)?,
            Err(e) => return Err(e.into()),
        }
    }
    Ok(())
}

/// The file system says what something is; only some old ones make us ask for each
pub fn is_folder(d: &Dir, kind: u8, name: &[u8]) -> bool {
    kind == libc::DT_DIR || (kind == libc::DT_UNKNOWN && d.stat(name).is_ok_and(|s| s.is_dir()))
}

/// Tells how much is in a folder. `hidden`: what is no part of it, by whether this is the top, the path and the name
pub fn count(d: &Dir, top: bool, hidden: fn(bool, &[u8], &[u8]) -> bool, t: &mut Talk) -> Do<()> {
    let mut c = Counter { t, sum: Sum::default(), news: News::new(), top, hidden };
    tour(d, &mut c)?;
    let Counter { t, sum, .. } = c;
    Ok(t.say(&Say::Sum(sum), None)?)
}

/// Not a part of what somebody counts or downloads
fn hidden(top: bool, path: &[u8], name: &[u8]) -> bool {
    top && path.is_empty() && (name == LOST || name == BIN.as_bytes())
}

struct Counter<'a> {
    t: &'a mut Talk,
    sum: Sum,
    news: News,
    top: bool,
    hidden: fn(bool, &[u8], &[u8]) -> bool,
}

impl Visitor for Counter<'_> {
    fn enter(&mut self, d: &Dir, path: &[u8], below: &mut Below) -> Do<()> {
        self.sum.folders += !path.is_empty() as u64;
        let mut buf = vec![0; PORTION];
        while let Some(v) = d.next(&mut buf)? {
            for (_, kind, n) in v {
                if (self.hidden)(self.top, path, n) {
                } else if is_folder(d, kind, n) {
                    below.push(n)?;
                } else if let Ok(s) = d.stat(n) {
                    self.sum.files += s.is_file() as u64;
                    self.sum.bytes += if s.is_file() { s.size } else { 0 };
                }
                tell(self.t, &mut self.news, self.sum)?;
            }
        }
        Ok(())
    }
}

/// Finds what was deleted, see `Word::Deleted`
struct Thrown<'a> {
    t: &'a mut Talk,
    news: News,
    sum: Sum,
    root: &'a Dir,
    /// The folder that is one thing, and what is known about it until now
    whole: Option<Whole>,
    /// What has happened to the folders on the way, by the length of their path
    events: Vec<(usize, Option<marks::Event>)>,
    /// Where the folders on the way were, by the length of their path in the bin
    homes: Vec<(usize, Name)>,
}

struct Whole {
    found: Found,
    /// Several people have deleted what is in it
    mixed: bool,
    empty: bool,
}

impl Visitor for Thrown<'_> {
    fn enter(&mut self, d: &Dir, path: &[u8], below: &mut Below) -> Do<()> {
        if !path.is_empty() {
            let up = self.events.last().and_then(|e| e.1);
            self.events.push((path.len(), marks::event(marks::of(d, &[b""])[0], &stat_open(d)?, up)));
            let name = split(path).1;
            let name = without_number(name).filter(|_| marks::is_numbered(d, b"") == Some(true)).unwrap_or(name);
            let home = join(self.homes.last().map_or(b"", |h| &h.1), name);
            if self.whole.is_none() && !self.root.dir(&home).is_ok_and(|d| stat_open(&d).is_ok()) {
                let found = Found { dir: true, name: path.to_vec(), home: other(&home, path), ..Found::default() };
                self.whole = Some(Whole { found, mixed: false, empty: true });
            }
            self.homes.push((path.len(), home));
        }
        let event = self.events.last().and_then(|e| e.1);
        let mut buf = vec![0; PORTION];
        while let Some(v) = d.next(&mut buf)? {
            let mut files = vec![];
            for (_, kind, n) in v {
                if is_folder(d, kind, n) {
                    below.push(n)?;
                } else if let Some((s, e)) = d.stat(n).ok().and_then(|s| Some((s, entry(n, &s)?))) {
                    files.push((n, s, e));
                }
            }
            let own = marks::of(d, &files.iter().map(|f| f.0).collect::<Vec<_>>());
            for ((n, s, mut e), own) in files.into_iter().zip(own) {
                (e.who, e.time) = marks::deleted(own, &s, event);
                self.sum.files += 1;
                if let Some(w) = &mut self.whole {
                    w.mixed |= !w.empty && w.found.who != e.who;
                    w.empty = false;
                    w.found.who = e.who;
                    w.found.size += e.size;
                    w.found.time = w.found.time.max(e.time);
                } else {
                    e.name = join(path, n);
                    e.home = other(&join(self.homes.last().map_or(b"", |h| &h.1), n), &e.name);
                    e.time = known(e.time);
                    self.t.say(&Say::Entry(e), None)?;
                }
                tell(self.t, &mut self.news, self.sum)?;
            }
        }
        // Nothing in it says who that was, or when
        if let Some(w) = self.whole.as_mut().filter(|w| w.empty && w.found.name == path) {
            (w.found.who, w.found.time) = match event {
                Some(e) => (e.who, e.day),
                None => (0, stat_open(d)?.time.0),
            };
        }
        Ok(())
    }

    /// One of them must not hide all the others. Who has deleted what is in it cannot be seen
    fn closed(&mut self, path: &[u8], _: io::Error) -> Do<()> {
        match &mut self.whole {
            Some(w) => (w.mixed, w.empty) = (true, false),
            None => self.t.say(&Say::Entry(Found { dir: true, name: path.to_vec(), ..Found::default() }), None)?,
        }
        Ok(())
    }

    fn leave(&mut self, _: &Dir, path: &[u8]) -> Do<()> {
        self.events.retain(|e| e.0 < path.len());
        self.homes.retain(|h| h.0 < path.len());
        if let Some(mut w) = self.whole.take_if(|w| w.found.name == path) {
            w.found.who = if w.mixed { 0 } else { w.found.who };
            w.found.time = known(w.found.time);
            self.t.say(&Say::Entry(w.found), None)?;
        }
        Ok(())
    }
}

/// Nothing if it is the same
fn other(home: &[u8], path: &[u8]) -> Name {
    if home == path { vec![] } else { home.to_vec() }
}

/// `Own (2)` without its number, if it can be one from `numbered`. A name that was cut for it does not say what it was
fn without_number(name: &[u8]) -> Option<&[u8]> {
    let rest = name.strip_suffix(b")")?;
    let at = rest.iter().rposition(|b| *b == b'(')?;
    let (stem, n) = (rest[..at].strip_suffix(b" ")?, &rest[at + 1..]);
    let n: u32 = std::str::from_utf8(n).ok().filter(|n| !n.starts_with(['0', '+']))?.parse().ok()?;
    (n > 1 && !stem.is_empty() && name.len() < 252).then_some(stem)
}

/// The name that a folder in the bin had before
fn real_name<'a>(d: &Dir, name: &'a [u8]) -> &'a [u8] {
    without_number(name).filter(|_| marks::is_numbered(d, name) == Some(true)).unwrap_or(name)
}

/// Where a folder in the bin was, and whether that is certain. It is not if the name looks as if it had got a number, nothing says so, and
/// the folder without that number is or was there: then an older version has put it there, or its note could not be written
fn home_of(root: &Dir, path: &[u8]) -> Do<(Name, bool)> {
    let (mut home, mut certain): (Name, bool) = (vec![], true);
    for end in ends(path).into_iter().skip(1) {
        let (up, name) = split(&path[..end]);
        let Some(stem) = without_number(name) else {
            home = join(&home, name);
            continue;
        };
        if real_name(&root.dir(up)?, name) != name {
            home = join(&home, stem);
            continue;
        }
        let is_there = |p: &[u8]| root.dir(p).is_ok();
        certain &= is_there(&join(&home, name)) || !(is_there(&join(&home, stem)) || is_there(&join(up, stem)));
        home = join(&home, name);
    }
    Ok((home, certain))
}

/// If the clock was wrong, nobody knows when that was
fn known(time: i64) -> i64 {
    if time < CLOCK_IS_RIGHT as i64 { 0 } else { time }
}

fn deleted(root: &Dir, t: &mut Talk) -> Do<()> {
    let bin = match root.dir(BIN.as_bytes()) {
        Err(e) if matches!(e.raw_os_error(), Some(libc::ENOENT | libc::ENOTDIR | libc::ELOOP)) => return Ok(()),
        r => r?,
    };
    tour(&bin, &mut Thrown { t, news: News(Instant::now()), sum: Sum::default(), root, whole: None, events: vec![], homes: vec![] })
}

/// What is in a folder was not deleted any more, once it is back
#[derive(Default)]
struct Forgetter {
    /// Folders in it whose names got a number in the bin. Each one comes after those around it
    numbered: Vec<Name>,
}

impl Visitor for Forgetter {
    fn closed(&mut self, _: &[u8], _: io::Error) -> Do<()> {
        Ok(())
    }

    fn enter(&mut self, d: &Dir, path: &[u8], below: &mut Below) -> Do<()> {
        let mut buf = vec![0; PORTION];
        while let Some(v) = d.next(&mut buf)? {
            let names: Vec<&[u8]> = v.iter().map(|x| x.2).collect();
            for (n, _) in names.iter().zip(marks::of(d, &names)).filter(|x| x.1.is_some()) {
                marks::clear(d, n);
            }
            for (_, _, n) in v.iter().filter(|(_, kind, n)| is_folder(d, *kind, n)) {
                if real_name(d, n) != *n {
                    marks::number(d, n, false);
                    self.numbered.push(join(path, n));
                }
                below.push(n)?;
            }
        }
        Ok(())
    }
}

const NEWER: &str = "Something has been put there since this list was read, and that is still there. Look at the new list.";

/// Whether something was changed or moved since then, in milliseconds since 1970
fn is_after(s: &Stat, then: u64) -> bool {
    let changed = s.changed.0.saturating_mul(1000).saturating_add(i64::from(s.changed.1 / 1_000_000));
    u64::try_from(changed).is_ok_and(|c| c >= then)
}

/// Whether a folder on the way to this place in the bin has come here since then: put back and deleted again as a whole, it brings along
/// what is in it, and nothing in there has a new time. If only something in it was deleted, which happens after each press on "Delete",
/// both of its times are the same. Then its note tells when it came, also if something was deleted after that
fn has_moved(root: &Dir, path: &[u8], then: u64) -> Do<bool> {
    for end in ends(path).into_iter().skip(1) {
        let d = root.dir(&path[..end])?;
        let s = stat_open(&d)?;
        let noted = || marks::of(&d, &[b""])[0].is_some_and(|m| u64::from(m.day.max(m.at)) * 1000 + 999 >= then);
        if is_after(&s, then) && (s.changed != s.time || noted()) {
            return Ok(true);
        }
    }
    Ok(false)
}

/// Deletes for good
struct Cleaner<'a> {
    t: &'a mut Talk,
    sum: Sum,
    news: News,
    /// When the list was read that somebody has chosen from, in milliseconds since 1970. What has come or changed since then stays: nobody
    /// has seen it there. 0: everything goes
    seen: u64,
    /// Something has stayed for that reason
    newer: bool,
}

impl Cleaner<'_> {
    fn gone(&mut self, d: &Dir, name: &[u8]) -> Do<()> {
        self.newer = false;
        let s = d.stat(name)?;
        if self.is_newer(&s) {
            return Err(NEWER.into());
        }
        if !s.is_dir() {
            d.remove(name, false)?;
            return self.one();
        }
        tour(&d.dir(name)?, self)?;
        if self.newer {
            return Err(NEWER.into());
        }
        d.remove(name, true)?;
        self.one()
    }

    fn is_newer(&self, s: &Stat) -> bool {
        self.seen > 0 && is_after(s, self.seen)
    }

    fn one(&mut self) -> Do<()> {
        self.sum.files += 1;
        tell(self.t, &mut self.news, self.sum)
    }
}

impl Visitor for Cleaner<'_> {
    fn enter(&mut self, d: &Dir, _: &[u8], below: &mut Below) -> Do<()> {
        let mut buf = vec![0; PORTION];
        while let Some(v) = d.next(&mut buf)? {
            for (_, kind, n) in v {
                // Before anything in it is deleted, because that changes the time of a folder
                if self.seen > 0 && d.stat(n).is_ok_and(|s| self.is_newer(&s)) {
                    self.newer = true;
                    continue;
                }
                if is_folder(d, kind, n) {
                    below.push(n)?;
                    continue;
                }
                match d.remove(n, false) {
                    Err(e) if e.kind() != ErrorKind::NotFound => return Err(e.into()),
                    _ => self.one()?,
                }
            }
        }
        Ok(())
    }

    fn leave(&mut self, top: &Dir, path: &[u8]) -> Do<()> {
        let (up, name) = split(path);
        match top.dir(up)?.remove(name, true) {
            Err(e) if self.newer && is(&e, libc::ENOTEMPTY) => Ok(()),
            Err(e) if e.kind() != ErrorKind::NotFound => Err(e.into()),
            _ => Ok(()),
        }
    }
}

/// Looks for folders with rules of their own. Somebody has once decided who may use them
struct Finder<'a> {
    t: &'a mut Talk,
    news: News,
    top: Name,
}

impl Visitor for Finder<'_> {
    fn enter(&mut self, d: &Dir, path: &[u8], below: &mut Below) -> Do<()> {
        if stat_open(d)?.uid != FILES {
            let name = if path.is_empty() { self.top.clone() } else { join(&self.top, path) };
            self.t.say(&Say::Entry(Found { dir: true, name, folder: Some(Box::new(rules_of(d))), ..Default::default() }), None)?;
        }
        let mut buf = vec![0; PORTION];
        while let Some(v) = d.next(&mut buf)? {
            for (_, _, n) in v.iter().filter(|(_, kind, n)| is_folder(d, *kind, n)) {
                below.push(n)?;
            }
            tell(self.t, &mut self.news, Sum::default())?;
        }
        Ok(())
    }
}

/// Hands over one file after the other, for a zip
struct Packer<'a> {
    t: &'a mut Talk,
    top: bool,
}

impl Packer<'_> {
    fn file(&mut self, d: &Dir, name: &[u8], as_: &[u8]) -> Do<()> {
        let f = match d.file(name) {
            // Gone meanwhile, or a link
            Err(e) if matches!(e.raw_os_error(), Some(libc::ENOENT | libc::ELOOP | libc::ENXIO)) => return Ok(()),
            // One that nobody can read is no reason to do without all the others
            Err(e) => return left(self.t, &mut false, as_, Err(e.into())),
            Ok(f) => f,
        };
        if let Some(e) = entry(as_, &stat_open(&f)?).filter(|e| !e.dir) {
            self.t.say(&Say::Entry(e), Some(&f))?;
            drop(f);
            self.t.wait_for_next()?;
        }
        Ok(())
    }
}

impl Visitor for Packer<'_> {
    /// Also one folder that nobody can open is no reason to do without all the others
    fn closed(&mut self, path: &[u8], e: io::Error) -> Do<()> {
        left(self.t, &mut false, path, Err(e.into()))
    }

    fn enter(&mut self, d: &Dir, path: &[u8], below: &mut Below) -> Do<()> {
        self.t.say(&Say::Entry(entry(path, &stat_open(d)?).ok_or(GONE)?), None)?;
        let mut buf = vec![0; PORTION];
        while let Some(v) = d.next(&mut buf)? {
            for (_, kind, n) in v {
                if hidden(self.top, path, n) {
                } else if is_folder(d, kind, n) {
                    below.push(n)?;
                } else if matches!(kind, libc::DT_REG | libc::DT_UNKNOWN) {
                    self.file(d, n, &join(path, n))?;
                }
            }
        }
        Ok(())
    }
}

// --- Recycle bin ------------------------------------------------------------------------------

/// Finds the folder in `d` that stands for one with this name, or the name for a new one. With `like`, only a folder counts
/// that is open to exactly the same people: else a file could become visible to more people by being deleted. `top`: this is the shared
/// folder itself, and its recycle bin does not stand for a folder with this name in other letters.
///
/// With `like`, a folder with a number also needs the note that it got it here, and one without must not have it: else `Own (2)` would be
/// the place of things from `Own` and from a real `Own (2)`. The last value says whether the name has got a number.
fn same_folder(d: &Dir, name: &[u8], like: Option<&Access>, top: bool) -> io::Result<(Name, Option<Dir>, bool)> {
    let name = spelled(d, name, true)?.filter(|n| !top || n != BIN.as_bytes()).unwrap_or(name.to_vec());
    for n in 1..=1000 {
        let try_ = numbered(&name, n, true);
        match d.stat(&try_) {
            Err(e) if e.kind() == ErrorKind::NotFound => return Ok((try_, None, n > 1)),
            Err(e) => return Err(e),
            Ok(s) if s.is_dir() => {
                let f = d.dir(&try_)?;
                if like.is_none() || (like == Some(&f.access()?) && marks::is_numbered(&f, b"").is_none_or(|x| x == (n > 1))) {
                    return Ok((try_, Some(f), n > 1));
                }
            }
            _ => {}
        }
    }
    Err(io::Error::from_raw_os_error(libc::ENOSPC))
}

/// Makes the folders in the bin for things from `path`, as root and so with every owner. For `feather-ctl serve`
pub fn prepare_bin(env: &Env, name: &str, path: &str) -> Res<()> {
    let root = share(env, name.as_bytes()).map_err(Fail::text)?;
    place_in_bin(&root, path.as_bytes()).map(drop).map_err(Fail::text)
}

/// The folder in the bin for things from the folder `path`, and its path. Made if it is missing.
fn place_in_bin(root: &Dir, path: &[u8]) -> Do<(Dir, Name)> {
    let bin = match root.dir(BIN.as_bytes()) {
        // Also a link with this name is not a bin
        Err(e) if matches!(e.raw_os_error(), Some(libc::ENOENT | libc::ENOTDIR | libc::ELOOP)) => return Err(NO_BIN.into()),
        r => r?,
    };
    let (mut at, mut there, mut all) = (root.dir(BIN.as_bytes())?, BIN.as_bytes().to_vec(), vec![]);
    let go = || -> Do<Option<Dir>> {
        for end in ends(path) {
            let name = split(&path[..end]).1;
            let like = root.dir(&path[..end])?.access()?;
            let root = kernel::my_uid() == 0;
            let mine = root || like.uid == kernel::my_uid();
            all.push(like.clone());
            let (name, found, numbered) = same_folder(&at, name, Some(&like), false)?;
            there = join(&there, &name);
            if there.len() > MAX_PATH {
                return Ok(None);
            }
            at = match found {
                Some(d) => d,
                // Only root could make one that is open to the same people
                None if !mine => return Err(OWN_RULES.into()),
                None => {
                    // Closed for everybody until it has the rights of the other one
                    match at.mkdir(&name, 0o700) {
                        Err(e) if is(&e, libc::ENOSPC) || is(&e, libc::EDQUOT) => return Ok(None),
                        r => r?,
                    }
                    let d = at.dir(&name)?;
                    // It is the one that we have made, not something that somebody has just put there
                    let s = stat_open(&d)?;
                    let mut empty = true;
                    names(&d, |_, _| {
                        empty = false;
                        false
                    })?;
                    if s.uid != kernel::my_uid() || s.mode & 0o777 != 0o700 || !empty {
                        return Err(DAMAGED.into());
                    }
                    // Without the note, root would not use this folder for what is below it. Then root has to make it
                    if numbered && !marks::number(&d, b"", true) && marks::is_helper() {
                        let _ = at.remove(&name, true);
                        return Err(OWN_RULES.into());
                    }
                    let r = d.set_access(&like).and_then(|()| if root { d.give(&like) } else { Ok(()) });
                    // Somebody may have changed the rules just now
                    if let Err(e) = r.and_then(|()| if d.access()? == like { Ok(()) } else { Err(ErrorKind::Other.into()) }) {
                        let _ = at.remove(&name, true);
                        return Err(e.into());
                    }
                    d
                }
            };
        }
        Ok(Some(at))
    };
    if let Some(d) = go()? {
        return Ok((d, there));
    }
    // The disk is full or the path would get too long. As in the kernel, the bin itself is good enough for single files then, if
    // nobody can see more there. That asks for the rights of every folder on the way, also of those that were not looked at yet
    for end in ends(path).into_iter().skip(all.len()) {
        all.push(root.dir(&path[..end])?.access()?);
    }
    let open = bin.access()?;
    if all.iter().any(|a| !open.within(a)) {
        return Err(NO_SPACE.into());
    }
    Ok((bin, BIN.into()))
}

/// Moves things and tells where they are now
struct Mover<'a> {
    t: &'a mut Talk,
    news: News,
    moves: u64,
    /// Only folders that are open to the same people are taken for the same
    strict: bool,
    /// Things may become visible to other people
    sure: bool,
    /// The person who deletes them. `None`: they come back
    who: Option<u32>,
}

impl Mover<'_> {
    fn told(&mut self, now: Name, before: Name, ino: u64) -> Do<()> {
        self.moves += 1;
        self.t.say(&Say::Moved(now, before, ino), None)?;
        tell(self.t, &mut self.news, Sum { files: self.moves, ..Default::default() })
    }

    /// Moves one thing. If there is such a folder already, nothing is done and its name comes back
    fn one(&mut self, from: (&Dir, &[u8]), name: &[u8], to: (&Dir, &[u8]), new: &[u8], used: &mut Used) -> Do<(Name, bool)> {
        let s = from.0.stat(name)?;
        // Before the move, so that nothing in the bin has a mark from another time. With a second name somewhere else, that one would
        // say who has deleted this one
        let mark = || match self.who {
            Some(who) if s.is_dir() || s.links == 1 => marks::put(from.0, name, marks::Mark::now(who)),
            Some(_) => marks::clear(from.0, name),
            None => {}
        };
        let not_moved = || {
            if self.who.is_some() {
                marks::clear(from.0, name);
                if s.is_dir() {
                    marks::number(from.0, name, false);
                }
            }
        };
        let now = loop {
            if !s.is_dir() {
                mark();
                break used.free(new, |n| from.0.rename(name, to.0, n)).inspect_err(|_| not_moved())?;
            }
            let like = from.0.dir(name)?.access()?;
            match same_folder(to.0, new, Some(&like).filter(|_| self.strict), to.1.is_empty())? {
                (n, Some(d), _) => {
                    if !self.strict && !self.sure && like.uid != kernel::my_uid() && d.access()? != like {
                        return Err(Fail::Ask(MORE_OPEN.into()));
                    }
                    return Ok((n, true));
                }
                (n, None, numbered) => {
                    mark();
                    if self.who.is_some() {
                        marks::number(from.0, name, numbered);
                    }
                    match from.0.rename(name, to.0, &n) {
                        Err(e) if is(&e, libc::EEXIST) => {}
                        r => {
                            r.inspect_err(|_| not_moved())?;
                            break n;
                        }
                    }
                }
            }
        };
        if self.who.is_none() {
            marks::clear(to.0, &now);
            if s.is_dir() {
                marks::number(to.0, &now, false);
            }
            // Else the tidying would believe them when an older version deletes all of it again
            if s.is_dir() {
                // It is back already, so nothing here may say that it is not
                if self.as_before(&to.0.dir(&now)?, &join(to.1, &now)).is_err() {
                    log!("feather-ctl files: not every note was taken away from what is back");
                }
            }
        }
        self.told(join(to.1, &now), join(from.1, name), s.id())?;
        Ok((now, false))
    }

    /// For a whole folder that is back: takes the notes away, and joins the folders in it that had to be two in the bin. Those with other
    /// rights stay beside each other, because nobody was asked about that
    fn as_before(&mut self, d: &Dir, path: &[u8]) -> Do<()> {
        let mut f = Forgetter::default();
        let r = tour(d, &mut f);
        for p in f.numbered.iter().rev() {
            let (up, name) = split(p);
            let (at, there) = (d.dir(up)?, join(path, up));
            let there = there.strip_suffix(b"/").unwrap_or(&there);
            if let Some(stem) = without_number(name) {
                let _ = self.all((&at, there), name, (&at, there), stem, &mut Used::new(&at, true)?);
            }
        }
        r
    }

    /// Moves something with all that is in it. A folder that is there already gets what is in this one. Returns the new name
    fn all(&mut self, from: (&Dir, &[u8]), name: &[u8], to: (&Dir, &[u8]), new: &[u8], used: &mut Used) -> Do<Name> {
        let (now, both) = self.one(from, name, to, new, used)?;
        if !both {
            return Ok(now);
        }
        let (old, there) = (from.0.dir(name)?, to.0.dir(&now)?);
        let (old_path, there_path) = (join(from.1, name), join(to.1, &now));
        let (mut todo, mut done, mut mind) = (vec![(vec![], vec![])], vec![], Mind::default());
        while let Some((a, b)) = todo.pop() {
            let (d, into) = (old.dir(&a)?, there.dir(&b)?);
            let (dp, ip) = (join(&old_path, &a), join(&there_path, &b));
            let (dp, ip) = (dp.strip_suffix(b"/").unwrap_or(&dp), ip.strip_suffix(b"/").unwrap_or(&ip));
            let mut used = Used::new(&into, !self.strict)?;
            let mut buf = vec![0; PORTION];
            while let Some(v) = d.next(&mut buf)? {
                for (_, kind, n) in v {
                    let new = if self.who.is_none() && is_folder(&d, kind, n) { real_name(&d, n) } else { n };
                    if let (m, true) = self.one((&d, dp), n, (&into, ip), new, &mut used)? {
                        let both = (join(&a, n), join(&b, &m));
                        // Both paths, and what a program needs to find them again
                        mind.more(both.0.len() + both.1.len() + 100)?;
                        todo.push(both);
                    }
                }
            }
            done.push(a);
        }
        // Each folder came before those in it
        for a in done.iter().rev().filter(|a| !a.is_empty()) {
            let (up, n) = split(a);
            old.dir(up)?.remove(n, true)?;
        }
        from.0.remove(name, true)?;
        Ok(now)
    }
}

fn into_bin(root: &Dir, path: &[u8], names: &[Name], who: u32, t: &mut Talk) -> Do<Vec<u8>> {
    let (to, there) = place_in_bin(root, path)?;
    let itself = !path.is_empty() && there == BIN.as_bytes();
    let (from, mut used) = (root.dir(path)?, Used::new(&to, false)?);
    let mut m = Mover { t, news: News(Instant::now()), moves: 0, strict: true, sure: false, who: Some(who) };
    for n in names {
        // A silent disk can take so long that the page has given up. Then nothing more is moved, nobody would hear of it
        if m.t.is_stopped() {
            return Err(Fail::Stopped);
        }
        // In the bin itself, nothing tells any more where a folder has come from. With the next one of the same name both would become one
        let r = if itself && from.stat(n).is_ok_and(|s| s.is_dir()) {
            Err(NO_SPACE.into())
        } else {
            m.all((&from, path), n, (&to, &there), n, &mut used).map(drop)
        };
        left(m.t, &mut false, n, r)?;
    }
    // First the page hears what was moved. A disk that is silent can take longer than it waits, and it could not offer Undo
    t.flush()?;
    // The last change of each move is in this folder, and the journal writes everything before it as well
    from.sync()?;
    Ok(vec![])
}

/// The folders on the way that decide who can use what is below them
fn rules_above(root: &Dir, path: &[u8]) -> Do<Vec<Access>> {
    let mut v = vec![];
    for end in ends(path) {
        match root.dir(&path[..end]) {
            // It will be made, and then it has the rules of the folder above
            Err(e) if e.kind() == ErrorKind::NotFound => break,
            r => v.push(r?.access()?),
        }
    }
    v.retain(|a| a.uid != kernel::my_uid());
    Ok(v)
}

/// Empty folders in the bin are of no use to anybody. This one goes, and those above it
fn without_empty(root: &Dir, mut path: &[u8]) {
    while in_bin(path) && path != BIN.as_bytes() {
        let (above, n) = split(path);
        if !root.dir(above).is_ok_and(|d| d.remove(n, true).is_ok()) {
            break;
        }
        path = above;
    }
}

/// `all`: name in the bin, the one it had before, if that was another one, and its number, if that is known
fn restore(root: &Dir, path: &[u8], home: &[u8], all: &[Name], sure: bool, t: &mut Talk) -> Do<Vec<u8>> {
    let (from, mut asked) = (root.dir(path)?, false);
    let private = rules_above(root, path)?;
    if !sure && !private.is_empty() && private != rules_above(root, home)? {
        for p in all.chunks(3) {
            left(t, &mut asked, &p[0], Err(Fail::Ask(MORE_OPEN.into())))?;
        }
        return Ok(vec![]);
    }
    for end in ends(home) {
        let (above, n) = split(&home[..end]);
        match root.dir(&home[..end]) {
            Err(e) if e.kind() == ErrorKind::NotFound => root.dir(above)?.mkdir(n, NEW_FOLDER)?,
            r => drop(r?),
        }
    }
    let into = root.dir(home)?;
    let mut used = Used::new(&into, true)?;
    let mut m = Mover { t, news: News(Instant::now()), moves: 0, strict: false, sure, who: None };
    for p in all.chunks(3) {
        let new = if p[1].is_empty() { &p[0] } else { &p[1] };
        // Something else may have this name by now
        let same = p[2].is_empty() || from.stat(&p[0]).is_ok_and(|s| is_it(&s, &p[2]));
        let r = if same { m.all((&from, path), &p[0], (&into, home), new, &mut used).map(drop) } else { Err(GONE.into()) };
        left(m.t, &mut asked, &p[0], r)?;
    }
    without_empty(root, path);
    t.flush()?;
    from.sync()?;
    Ok(vec![])
}

// --- Downloads --------------------------------------------------------------------------------

/// Puts files that Transmission has loaded into a shared folder, see `common/src/torrents.rs`
struct Placer<'a> {
    t: &'a mut Talk,
    news: News,
    sum: Sum,
    /// The folder is on another disk, so a second name is not possible there
    copy: bool,
}

/// So much of a file is copied in one go
const STEP: u64 = 16 << 20;

impl Placer<'_> {
    fn file(&mut self, from: &Dir, name: &[u8], to: &Dir, new: &[u8]) -> Do<()> {
        // From here on it is this open file, whatever gets its name
        let mut old = from.file(name)?;
        let s = stat_open(&old)?;
        if !s.is_file() {
            return Err(io::Error::from_raw_os_error(libc::EINVAL).into());
        }
        // Only what nobody can write to any more is given on as it is. A copy is the slower way, and always right
        let finished = s.uid == kernel::my_uid() && s.mode & 0o002 == 0 && !kernel::is_written(&old).unwrap_or(true);
        if !self.copy {
            if finished {
                return Ok(to.name(&old, new)?);
            }
            if space(to)?.1 < s.size {
                return Err(io::Error::from_raw_os_error(libc::ENOSPC).into());
            }
        }
        let f = to.unnamed(NEW_FILE)?;
        kernel::reads_on(&old);
        // A large file takes longer than the page waits without a word
        while io::copy(&mut io::Read::take(&mut old, STEP), &mut &f)? > 0 {
            tell(self.t, &mut self.news, self.sum)?;
        }
        kernel::set_time(&f, s.time)?;
        f.sync_all()?;
        Ok(to.name(&f, new)?)
    }

    fn all(&mut self, from: &Dir, to: &Dir, depth: usize) -> Do<()> {
        if depth > 60 {
            return Err(io::Error::from_raw_os_error(libc::ENAMETOOLONG).into());
        }
        let mut inside = vec![];
        names(from, |_, n| {
            inside.push(n.to_vec());
            true
        })?;
        for n in inside {
            let s = from.stat(&n)?;
            if s.is_dir() {
                to.mkdir(&n, NEW_FOLDER)?;
                self.all(&from.dir(&n)?, &to.dir(&n)?, depth + 1)?;
                self.sum.folders += 1;
            } else if s.is_file() {
                self.file(from, &n, to, &n)?;
                self.sum.files += 1;
                self.sum.bytes += s.size;
            }
            tell(self.t, &mut self.news, self.sum)?;
        }
        Ok(())
    }
}

/// The bytes of all files in it, and whether each of them has a second name somewhere
fn weight(d: &Dir, name: &[u8], depth: usize) -> io::Result<(u64, bool)> {
    let s = d.stat(name)?;
    if !s.is_dir() || depth > 60 {
        return Ok(if s.is_file() { (s.size, s.links > 1) } else { (0, false) });
    }
    let below = d.dir(name)?;
    all_names(&below)?.iter().try_fold((0, true), |sum, n| {
        let (size, given) = weight(&below, n, depth + 1)?;
        Ok((sum.0 + size, sum.1 && given))
    })
}

fn all_names(d: &Dir) -> io::Result<Vec<Name>> {
    let mut all = vec![];
    names(d, |_, n| {
        all.push(n.to_vec());
        true
    })?;
    Ok(all)
}

/// Whether every file of `a` is in `b` as well: a second name of the same one, or a copy by `Placer::file`, which has the time of the original.
/// Somebody can put another one there that is called the same and is as long
fn has_all(a: &Dir, name: &[u8], b: &Dir, other: &[u8], depth: usize) -> io::Result<bool> {
    let (s, o) = (a.stat(name)?, match b.stat(other) {
        Err(e) if e.kind() == ErrorKind::NotFound => return Ok(false),
        o => o?,
    });
    if !s.is_dir() || depth > 60 {
        return Ok(s.is_file() && o.is_file() && (s.size, s.time) == (o.size, o.time) && (s.ino == o.ino || o.links == 1));
    }
    if !o.is_dir() {
        return Ok(false);
    }
    let (a, b) = (a.dir(name)?, b.dir(other)?);
    for n in all_names(&a)? {
        if !has_all(&a, &n, &b, &n, depth + 1)? {
            return Ok(false);
        }
    }
    Ok(true)
}

/// Looks for exactly this file or folder (`Stat::id`), whatever its name is now. And until when
struct Seeker(u64, Option<Name>, Instant);

/// Whoever asks waits 90 seconds for an answer
const SEEK: Duration = Duration::from_secs(45);

impl Seeker {
    /// In one folder. The upper half is what the folder itself says about each, so hardly any has to be asked
    fn here(&self, d: &Dir, mut below: Option<&mut Below>) -> Do<Option<Name>> {
        let mut buf = vec![0; PORTION];
        d.rewind()?;
        while let Some(v) = d.next(&mut buf)? {
            for (ino, kind, n) in v {
                if self.0 != 0 && ino as u32 == (self.0 >> 32) as u32 && d.stat(n).is_ok_and(|s| s.id() == self.0) {
                    return Ok(Some(n.to_vec()));
                }
                if let Some(b) = below.as_mut().filter(|_| is_folder(d, kind, n)) {
                    b.push(n)?;
                }
            }
        }
        Ok(None)
    }
}

impl Visitor for Seeker {
    fn enter(&mut self, d: &Dir, path: &[u8], below: &mut Below) -> Do<()> {
        if Instant::now() > self.2 {
            return Err("It is not where it was, and this shared folder is too large to look for it.".into());
        }
        self.1 = self.here(d, Some(below))?.map(|n| join(path, &n));
        // Nothing else is of interest then
        if self.1.is_some() { Err(Fail::Stopped) } else { Ok(()) }
    }
}

/// The same in the whole shared folder. Only for what is not where it was
fn seek(root: &Dir, id: u64) -> Do<Option<Name>> {
    seek_until(root, id, Instant::now() + SEEK)
}

fn seek_until(root: &Dir, id: u64, end: Instant) -> Do<Option<Name>> {
    let mut s = Seeker(id, None, end);
    if id == 0 {
        return Ok(None);
    }
    match tour(root, &mut s) {
        Err(e) if s.1.is_none() => Err(e),
        _ => Ok(s.1),
    }
}

#[cfg(test)]
pub fn seek_for(root: &std::path::Path, id: u64, time: Duration) -> Result<Option<Name>, String> {
    seek_until(&Dir::top(root).unwrap(), id, Instant::now() + time).map_err(|e| e.text().into_owned())
}

/// `a`: the number of a torrent whose files belong to us now, and a `step`. A folder gets its real name only when everything is in it, so
/// nobody ever sees half of one, also not after a power cut
fn place(env: &Env, root: &Dir, a: &Ask, t: &mut Talk) -> Do<Vec<u8>> {
    let mut path = a.path.clone();
    if in_bin(&path) {
        return Err("Nothing can be loaded into the recycle bin.".into());
    }
    let text = |i: usize| a.names.get(i).and_then(|n| std::str::from_utf8(n).ok());
    let id = text(0).filter(|i| torrents::good_id(i)).ok_or(DAMAGED)?;
    let which: u64 = text(1).and_then(|n| n.parse().ok()).unwrap_or(0);
    let way = crate::torrents::way(env).ok_or(DAMAGED)?;
    let part = format!(".feather-{}", &id[..16]).into_bytes();
    let answer = |what: u64, dir: u64, path: &[u8], name: &[u8]| Ok([&what.to_be_bytes()[..], &dir.to_be_bytes(), path, b"\0", name].concat());

    // The folder, also with another name or in another place
    let other = |e: &io::Error| !matches!(e.raw_os_error(), Some(libc::ENOENT | libc::ENOTDIR | libc::ELOOP));
    let same = |d: &Dir| stat_open(d).is_ok_and(|s| s.id() == which);
    let mut into = match root.dir(&path) {
        Ok(d) if which == 0 || same(&d) => Some(d),
        // It is ready, and nobody has noted the folder any more: the whole shared folder counts
        Err(e) if a.flag == step::CHECK && !other(&e) => None,
        Err(e) if which == 0 || other(&e) => return Err(e.into()),
        _ => match seek(root, which)? {
            Some(p) => {
                path = p;
                Some(root.dir(&path)?).filter(same)
            }
            None => None,
        },
    };
    if a.flag == step::WHERE {
        let dir = into.as_ref().map_or(Ok(0), |d| stat_open(d).map(|s| s.id()))?;
        // Without the time of birth nobody could find it again
        return if dir == 0 { Err(DAMAGED.into()) } else { answer(0, dir, &path, b"") };
    }
    // Transmission's files. We may go through the folder above, but not look into it. If even that one is missing, a disk is not there, and
    // nobody can say that the files are gone. A torrent is one file, or one folder with everything in it
    let files = || -> io::Result<(Dir, Option<Name>)> {
        let home = Dir::top(&env.path(&format!("{}/{}", torrents::HOME, way.name()))).map_err(|_| ErrorKind::Other)?;
        let d = home.dir(format!("files/{id}").as_bytes())?;
        let mut all = all_names(&d)?;
        // Without a name of its own its files lie side by side. Then the folder with the number is the one with everything in it
        if all.len() > 1 {
            return Ok((home.dir(b"files")?, Some(id.into())));
        }
        Ok((d, all.pop()))
    };
    // What has the hidden name is deleted if all of it is ours. Everybody can open it, so there may be something of somebody else in it.
    // Then it stays, with a name that people see. The same if something comes while we look: that is newer than `seen`
    let clean = |into: &Dir, t: &mut Talk| -> Do<()> {
        if into.stat(&part).is_err() {
            return Ok(());
        }
        let seen = now_nanos() / 1_000_000 + 1;
        let ours = files().is_ok_and(|(d, n)| n.is_some_and(|n| has_all(into, &part, &d, &n, 0).unwrap_or(false)));
        let r = if ours { Cleaner { t, sum: Sum::default(), news: News(Instant::now()), seen, newer: false }.gone(into, &part) } else { Err(NEWER.into()) };
        match r {
            Err(Fail::No(_)) => drop(Used::new(into, true)?.free(b"Left from a download", |n| into.rename(&part, into, n))?),
            r => r?,
        }
        Ok(into.sync()?)
    };
    // The owner has thrown the folder away, and what lies hidden in it is ours
    if let Some(d) = into.take_if(|_| in_bin(&path)) {
        clean(&d, t)?;
        path = a.path.clone();
    }
    // What `MAKE` has made: in the folder, or wherever somebody has put it since
    let found = match &into {
        Some(d) if a.number != 0 => Seeker(a.number, None, Instant::now()).here(d, None)?,
        _ => None,
    };
    // A third word: do not look for it anywhere else
    let moved = if a.number != 0 && found.is_none() && a.names.len() < 3 { seek(root, a.number)? } else { None };
    if a.flag == step::UNDO {
        if moved.is_some() || found.is_some_and(|n| n != part) {
            return answer(a.number, which, &path, b"");
        }
        if let Some(d) = &into {
            clean(d, t)?;
        }
        return answer(0, which, &path, b"");
    }

    let (from, name) = match files() {
        // It is gone already
        Err(e) if a.flag == step::CHECK && !other(&e) => return answer(1, which, &path, b""),
        // Transmission deletes the files, and leaves this folder
        Ok((_, None)) if a.flag == step::CHECK => return answer(1, which, &path, b""),
        r => r?,
    };
    let name = name.ok_or(GONE)?;
    let given = || weight(&from, &name, 0).map(|w| w.1);
    if a.flag == step::CHECK {
        let all = given()? || match (&moved, found.zip(into)) {
            (Some(p), _) => has_all(&from, &name, &root.dir(split(p).0)?, split(p).1, 0)?,
            (_, Some((n, d))) => has_all(&from, &name, &d, &n, 0)?,
            _ => return answer(0, which, &path, b""),
        };
        return answer(if all { 1 } else { 2 }, which, &path, b"");
    }
    if a.flag == step::NAME {
        let done = match (found.zip(into), moved) {
            (Some((n, d)), _) if n == part => {
                // A download that is called like the recycle bin, in whatever letters, gets a number, as if there was one
                let n = Used::new(&d, true)?.free(&name, |n| {
                    if path.is_empty() && fold(n) == fold(BIN.as_bytes()) {
                        return Err(io::Error::from_raw_os_error(libc::EEXIST));
                    }
                    d.rename(&part, &d, n)
                })?;
                d.sync()?;
                n
            }
            (Some((n, _)), _) => n,
            // In the recycle bin it is where the owner wants it
            (_, Some(p)) if !in_bin(&p) => {
                path = split(&p).0.to_vec();
                split(&p).1.to_vec()
            }
            (_, Some(_)) => name,
            // On this disk every file of it still has a second name, but not in this shared folder
            _ if given()? => name,
            _ => return answer(0, 0, b"", b""),
        };
        return answer(a.number, which, &path, &done);
    }
    let Some(into) = into else { return answer(0, 0, b"", b"") };
    let copy = stat_open(&from)?.dev != stat_open(&into)?.dev;
    if copy && t.is_stopped() {
        return Err(Fail::Stopped);
    }
    let s = from.stat(&name)?;
    // On its own disk it needs no space twice. On another one, people keep the same reserve as with an upload
    if copy && space(&into)?.1 < weight(&from, &name, 0)?.0 {
        return Err(NO_SPACE.into());
    }
    // From a time when the power failed
    clean(&into, t)?;
    let mut p = Placer { t, news: News(Instant::now()), sum: Sum::default(), copy };
    let r = if s.is_dir() {
        into.mkdir(&part, NEW_FOLDER)?;
        into.dir(&part).map_err(Fail::from).and_then(|d| p.all(&from.dir(&name)?, &d, 0))
    } else if s.is_file() {
        p.file(&from, &name, &into, &part)
    } else {
        Err(DAMAGED.into())
    };
    if let Err(e) = r {
        let _ = clean(&into, p.t);
        return Err(e);
    }
    into.sync()?;
    answer(into.stat(&part)?.id(), which, &path, b"")
}

// --- Uploads ----------------------------------------------------------------------------------

/// Gives a complete file its name. Until here nobody could see it. Returns when all of it is on the disk, because then
/// somebody may delete the original
fn finish(root: &Dir, path: &[u8], a: &Ask, t: &mut Talk) -> Do<Vec<u8>> {
    let f = &t.file().ok_or(DAMAGED)?;
    let d = root.dir(split(path).0)?;
    // Another folder can have this name by now, and other people can open that one
    let now = stat_open(&d)?.id().to_be_bytes();
    if a.names.first().is_some_and(|m| !m.is_empty() && !m.starts_with(&now)) {
        return Err(GONE.into());
    }
    // Before it has a name: else a power cut or a disk that refuses could leave half a file that looks like a whole one.
    // `sync_all` and nothing less: it also empties the cache of the disk, which the journal does too late with a mirror
    f.sync_all()?;
    // If a disk was silent for so long that the page has given up, the person will try again, and would have it twice
    if t.is_stopped() {
        return Err(Fail::Stopped);
    }
    let name = arrive(root, &d, path, a, f)?;
    // With the journal of ext4, the first one writes the name as well
    f.sync_all().and_then(|()| d.sync())?;
    Ok(name)
}

/// The person was told that there is a file with this name, so it has to be found, however large the folder is
fn takes_place(flag: u8) -> bool {
    matches!(flag, how::REPLACE | how::GONE)
}

fn arrive(root: &Dir, d: &Dir, path: &[u8], a: &Ask, f: &File) -> Do<Name> {
    let (up, name) = split(path);
    let s = stat_open(f)?;
    // Only a file that we have made for this
    if !s.is_file() || s.links != 0 || s.uid != kernel::my_uid() || s.dev != stat_open(d)?.dev {
        return Err(DAMAGED.into());
    }
    if let Ok(time @ 0..=0xffff_ffff) = i64::try_from(a.number) {
        kernel::set_time(f, (time, 0))?;
    }
    let old = match a.flag {
        how::BOTH => return Ok(Used::new(d, true)?.free(name, |n| d.name(f, n))?),
        _ => spelled(d, name, takes_place(a.flag))?,
    };
    let Some(old) = old else {
        d.name(f, name)?;
        return Ok(name.to_vec());
    };
    if !takes_place(a.flag) {
        return Err(TAKEN.into());
    }
    if !d.stat(&old)?.is_file() {
        return Err(NO_FILE.into());
    }
    // Before the file gets a name, because one that has lost its name can never get another
    let place = if in_bin(path) { Err(NO_BIN.into()) } else { place_in_bin(root, up) };
    let place = match place {
        Err(Fail::No(m)) if m == NO_BIN && a.flag == how::GONE => None,
        // The person was told that the old one goes there
        Err(Fail::No(m)) if m == NO_BIN => return Err(BIN_GONE.into()),
        r => Some(r?.0),
    };
    let mut b = [0; 4];
    random(&mut b)?;
    // For a moment, and `Used::free` never gives such a high number. If the power goes in between, people see this name and know what it is
    let part = numbered(&old, u32::from_be_bytes(b) | 1 << 31, false);
    d.name(f, &part)?;
    let who = a.names.get(1).and_then(|n| std::str::from_utf8(n).ok()?.parse().ok()).unwrap_or(0);
    // Before anything changes its place: whatever goes wrong here must not leave the old one under the name of `part`
    let mark = marks::Mark::now(who);
    let seen = a.names.first().filter(|_| place.is_none());
    let ours = |n: &[u8]| d.stat(n).is_ok_and(|s| stat_open(f).is_ok_and(|ours| ours.ino == s.ino));
    // Both change their places in one step. So there is a complete file under this name at any time, also in a power cut,
    // and what we have then is exactly what was there, whatever somebody has saved a moment before
    let go = || -> Do<()> {
        // Gone for good only if it is the one that the person was asked about
        if seen.is_some_and(|m| *m != mark_of(d, &old)) {
            return Err(CHANGED.into());
        }
        match d.swap(&part, &old) {
            Err(e) if is(&e, libc::ENOENT) => return Ok(d.rename(&part, d, &old)?),
            r => r?,
        }
        let r = match &place {
            _ if !d.stat(&part)?.is_file() => Err(NO_FILE.into()),
            Some(to) => {
                if d.stat(&part)?.links == 1 {
                    marks::put(d, &part, mark);
                } else {
                    marks::clear(d, &part);
                }
                Used::new(to, false)?.free(&old, |n| d.rename(&part, to, n)).map(drop).map_err(Fail::from).inspect_err(|_| marks::clear(d, &part))
            }
            // Or somebody has saved another one in between. The swap has set `Stat::changed`, so only what comes before it counts here
            None if seen.is_some_and(|m| m.get(..UNTIL_CHANGED) != mark_of(d, &part).get(..UNTIL_CHANGED)) => Err(CHANGED.into()),
            None => d.remove(&part, false).map_err(Fail::from),
        };
        // Unless somebody has moved ours away or put another one in its place meanwhile. Theirs keeps the name then
        if r.is_err() && ours(&old) {
            d.swap(&part, &old)?;
        }
        r
    };
    if let Err(e) = go() {
        // Only our own goes away. What somebody else has gets the best name that is free
        if ours(&part) {
            let _ = d.remove(&part, false);
        } else if d.stat(&part).is_ok() {
            let _ = Used::new(d, true).and_then(|mut u| u.free(&old, |n| d.rename(&part, d, n)));
        }
        return Err(e);
    }
    Ok(old)
}

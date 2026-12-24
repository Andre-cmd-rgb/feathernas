//! The file helper: the only part of the web page that gets at files in the shared folders.
//!
//! `feather-ctl files` starts as root, opens its socket and becomes `feather-files` for good, the account that owns all
//! shared files. It answers only `featherd`, one question per connection, see `common/src/files.rs`. To read a file it
//! only opens it and hands it over, so a slow browser never keeps anything busy here.
//!
//! Deleted files go into the recycle bin in the same way as with ksmbd, see `kernel/patches/shares/README.md`.

use crate::env::Env;
use crate::ops::CONF;
use feather_common::conf::Conf;
use feather_common::files::{how, Ask, Found, Name, Say, Sum, Talk, Word, GONE, MAX_MOVES, OWN_RULES, SOCKET, TAKEN};
use feather_common::kernel::{self, stat_open, Access, Dir, Limits, Stat};
use feather_common::rules::{good_path, look, Folder, FILES, MAX_PATH};
use feather_common::shares::{BIN, DATA, FILE_OWNER};
use feather_common::util::{hex, random};
use feather_common::{log, Msg, Res};
use std::fs::{FileTimes, Permissions};
use std::io::{self, ErrorKind};
use std::os::unix::fs::{chown, PermissionsExt};
use std::os::unix::net::{UnixListener, UnixStream};
use std::sync::{Arc, Condvar, Mutex};
use std::time::{Duration, Instant, UNIX_EPOCH};

const WEB: &str = "feather";
/// May do everything in folders with rules of their own
const HELPER_GROUP: &str = "feather-owner";
/// As ksmbd makes them, see `create mask` and `directory mask` in ksmbd-global.conf
const NEW_FILE: u32 = 0o664;
const NEW_FOLDER: u32 = 0o775;
/// Of the file system, not of the owner
const LOST: &[u8] = b"lost+found";
const MAX_THREADS: usize = 16;
const STACK: usize = 128 * 1024;
/// How long the other side may be silent. Also what a zip waits for a slow browser
const SILENT: Duration = Duration::from_secs(90);
const NEWS: Duration = Duration::from_millis(200);
const PORTION: usize = 32 * 1024;
/// Folders up to this size, some 4000 names, are searched for names that only differ in case, as in the kernel
const SEARCH: u64 = 128 * 1024;

const NO_BIN: &str = "This folder has no recycle bin.";
const NO_SPACE: &str = "There is not enough space on the disk.";
const DAMAGED: &str = "The NAS could not do that.";
const BACK_AS_ONE: &str = "This was in a folder with rules of its own. Put back the whole folder.";

pub fn run(env: &Env) -> Res<String> {
    let path = env.root.join(SOCKET);
    let failed = |e: io::Error| crate::env::failed(SOCKET, &e);
    let _ = std::fs::remove_file(&path);
    // Connecting needs the right to write, which only root has until the next step
    let listener = UnixListener::bind(&path).map_err(failed)?;
    let web = env.id("/etc/group", WEB);
    chown(&path, None, web).map_err(failed)?;
    std::fs::set_permissions(&path, Permissions::from_mode(if web.is_some() { 0o660 } else { 0o600 })).map_err(failed)?;
    let web = env.id("/etc/passwd", WEB);

    let limits = Limits { files: Some(256), memory: Some(64 << 20) };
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
        let who = kernel::peer(&s);
        if who.is_none() || !(who == Some(0) || who == Some(kernel::my_uid()) || who == web) {
            log!("feather-ctl files: refused a request from user {who:?}");
            continue;
        }
        *busy.1.wait_while(busy.0.lock().unwrap(), |n| *n >= MAX_THREADS).unwrap() += 1;
        let (env, mine) = (env.clone(), busy.clone());
        let done = move || {
            *mine.0.lock().unwrap() -= 1;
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

pub fn answer(env: &Env, s: UnixStream) {
    let Ok(mut t) = Talk::new(s, SILENT) else { return };
    let ask = match t.asked() {
        Ok(a) => a,
        Err(e) => return log!("feather-ctl files: bad request: {e}"),
    };
    // Nobody has to wait for these, and they can keep a disk busy for a long time
    if matches!(ask.word, Word::Count | Word::Walk | Word::Delete) {
        kernel::step_back(true);
    }
    let r = work(env, &ask, &mut t);
    // Fails if the page does not want to know it any more
    let _ = match r {
        Ok(b) => t.say(&Say::Yes(b), None),
        Err(Fail(m)) => t.say(&Say::No(m.into_owned()), None),
    };
}

/// Why something was not done, as a sentence for the page
struct Fail(Msg);
type Do<T> = Result<T, Fail>;

impl From<&'static str> for Fail {
    fn from(m: &'static str) -> Fail {
        Fail(m.into())
    }
}

impl From<io::Error> for Fail {
    fn from(e: io::Error) -> Fail {
        Fail(Msg::Borrowed(match e.raw_os_error() {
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
                "The disk could not read this. Look at its health on the page Disks."
            }
            Some(libc::EINVAL) => "A folder cannot be moved into itself.",
            // The page has gone away
            Some(libc::EPIPE | libc::ECONNRESET | libc::EAGAIN) => "Stopped.",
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

/// Opens a shared folder. Only what is in the settings of the file server, and on a data disk.
fn share(env: &Env, name: &[u8]) -> Do<Dir> {
    let c = Conf::parse(&env.read(CONF).unwrap_or_default());
    let known = c.sections().into_iter().find(|s| s.as_bytes() == name && !s.eq_ignore_ascii_case("global"));
    let path = known.and_then(|s| c.get(s, "path")).ok_or("That folder does not exist any more.")?.trim_end_matches('/');
    for d in DATA {
        if let Some(rest) = path.strip_prefix(d).and_then(|p| p.strip_prefix('/')) {
            if good_path(rest.as_bytes()) {
                return Ok(Dir::top(&env.path(d))?.dir(rest.as_bytes())?);
            }
        }
    }
    Err("This folder was set up by hand. The page cannot open it.".into())
}

/// The folder and the last name of a path
fn split(path: &[u8]) -> (&[u8], &[u8]) {
    match path.iter().rposition(|b| *b == b'/') {
        Some(i) => (&path[..i], &path[i + 1..]),
        None => (b"", path),
    }
}

/// Where each folder on the way ends: `a/b` gives 1 and 3
fn ends(p: &[u8]) -> Vec<usize> {
    (1..=p.len()).filter(|i| *i == p.len() || p[*i] == b'/').collect()
}

fn join(path: &[u8], name: &[u8]) -> Name {
    if path.is_empty() { name.to_vec() } else { [path, b"/", name].concat() }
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

/// A path that may be made, renamed or deleted. Windows would take `recycle bin` for the recycle bin
fn changeable(path: &[u8]) -> Do<()> {
    reachable(path)?;
    if path.is_empty() || path.eq_ignore_ascii_case(BIN.as_bytes()) {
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

/// How a name is written that is there already, maybe in other letters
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
    /// In small letters and in order. `None`: not read, the folder is large
    names: Option<Vec<Name>>,
}

impl Used {
    fn new(d: &Dir) -> io::Result<Used> {
        let mut u = Used { names: None };
        if stat_open(d)?.size <= SEARCH {
            u.read(d)?;
        }
        Ok(u)
    }

    fn read(&mut self, d: &Dir) -> io::Result<()> {
        let mut v = vec![];
        names(d, |_, n| {
            v.push(fold(n));
            true
        })?;
        v.sort_unstable();
        self.names = Some(v);
        Ok(())
    }

    /// Calls `take` with free names until it does not say that somebody else was quicker
    fn free(&mut self, d: &Dir, name: &[u8], folder: bool, mut take: impl FnMut(&[u8]) -> io::Result<()>) -> io::Result<Name> {
        if self.names.is_none() {
            match take(name) {
                Err(e) if is(&e, libc::EEXIST) => self.read(d)?,
                r => return r.map(|()| name.to_vec()),
            }
        }
        let all = self.names.get_or_insert_default();
        for n in 1.. {
            let try_ = numbered(name, n, folder);
            let small = fold(&try_);
            let Err(i) = all.binary_search(&small) else { continue };
            all.insert(i, small);
            match take(&try_) {
                Err(e) if is(&e, libc::EEXIST) => {}
                r => return r.map(|()| try_),
            }
        }
        Err(ErrorKind::AlreadyExists.into())
    }
}

// --- Questions --------------------------------------------------------------------------------

struct News(Instant);

impl News {
    fn due(&mut self) -> bool {
        let now = self.0.elapsed() >= NEWS;
        if now {
            self.0 = Instant::now();
        }
        now
    }
}

/// What the page gets to know. Links, pipes and devices do not exist for it
fn entry(name: &[u8], s: &Stat) -> Option<Found> {
    let size = if s.is_file() { s.size } else { 0 };
    (s.is_dir() || s.is_file()).then(|| Found { dir: s.is_dir(), time: s.time.0, size, name: name.to_vec(), folder: None })
}

/// Bytes that are free, and how many an upload may use. The same reserve as for copies of USB sticks
fn space(d: &Dir) -> io::Result<(u64, u64)> {
    let (free, all) = d.space()?;
    Ok((free, free.saturating_sub((all / 50).min(4 << 30))))
}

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
            nothing
        }
        Word::List => list(&root.dir(path)?, path.is_empty(), t).and(nothing),
        Word::Count => {
            let mut c = Counter { t, sum: Sum::default(), news: News(Instant::now()), top: path.is_empty() };
            tour(&root.dir(path)?, &mut c)?;
            let Counter { t, sum, .. } = c;
            t.say(&Say::Sum(sum), None)?;
            nothing
        }
        Word::Taken => {
            let mut want: Vec<(Name, &Name)> = a.names.iter().map(|n| (fold(n), n)).collect();
            want.sort_unstable();
            let mut found = vec![];
            names(&root.dir(path)?, |_, n| {
                let small = fold(n);
                let from = want.partition_point(|w| w.0 < small);
                found.extend(want[from..].iter().take_while(|w| w.0 == small).map(|w| w.1));
                true
            })?;
            for n in found {
                t.say(&Say::Entry(Found { name: n.clone(), ..Default::default() }), None)?;
            }
            nothing
        }
        Word::Free => {
            let (free, usable) = space(&root.dir(path)?)?;
            Ok([free.to_be_bytes(), usable.to_be_bytes()].concat())
        }
        Word::Folder => {
            changeable(path)?;
            let d = root.dir(up)?;
            if spelled(&d, name, false)?.is_some() {
                return Err(TAKEN.into());
            }
            d.mkdir(name, NEW_FOLDER)?;
            nothing
        }
        Word::Rename => {
            changeable(path)?;
            changeable(to)?;
            let (new_up, new) = split(to);
            let (d, into) = (root.dir(up)?, root.dir(new_up)?);
            // Only other letters is fine, if it is the same file
            if spelled(&into, new, false)?.is_some_and(|n| up != new_up || n != name || n == new) {
                return Err(TAKEN.into());
            }
            d.rename(name, &into, new, false)?;
            nothing
        }
        Word::Delete => {
            for n in &a.names {
                changeable(&join(path, n))?;
            }
            if a.flag == 0 || in_bin(path) {
                let (d, mut c) = (root.dir(path)?, Cleaner { t, sum: Sum::default(), news: News(Instant::now()) });
                for n in &a.names {
                    c.gone(&d, n)?;
                }
                return nothing;
            }
            into_bin(&root, path, &a.names, t)
        }
        Word::Restore => {
            changeable(path)?;
            changeable(to)?;
            if !in_bin(path) || in_bin(to) {
                return Err(DAMAGED.into());
            }
            restore(&root, path, to, t)
        }
        Word::Open => {
            let f = root.file(path)?;
            let s = stat_open(&f)?;
            let e = entry(name, &s).filter(|e| !e.dir).ok_or(GONE)?;
            t.say(&Say::Entry(e), Some(&f))?;
            // Together with size and time, this is a mark for exactly this content
            Ok([&s.ino.to_be_bytes()[..], &s.time.1.to_be_bytes()].concat())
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
            nothing
        }
        Word::Finish => {
            changeable(path)?;
            finish(&root, path, a, t)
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
            let Some(mut e) = entry(name, &s).filter(|_| !(top && name == LOST)) else { continue };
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
trait Visitor {
    /// Names in `below` are visited later. `path` is empty for the first folder
    fn enter(&mut self, d: &Dir, path: &[u8], below: &mut Below) -> Do<()>;
    /// Everything below it was visited
    fn leave(&mut self, _top: &Dir, _path: &[u8]) -> Do<()> {
        Ok(())
    }
}

/// Names of folders in one piece of memory, because there can be very many
#[derive(Default)]
struct Below(Vec<u8>);

impl Below {
    fn push(&mut self, n: &[u8]) {
        self.0.extend(n);
        self.0.push(0);
    }

    fn pop(&mut self) -> Option<Name> {
        self.0.pop()?;
        let at = self.0.iter().rposition(|b| *b == 0).map_or(0, |i| i + 1);
        Some(self.0.split_off(at))
    }
}

/// Visits a folder and everything below it. No function calls itself, only one folder is open at a time, and each one is
/// opened from the top by the kernel. So neither a deep tree nor somebody who moves folders meanwhile can do harm.
fn tour(top: &Dir, v: &mut dyn Visitor) -> Do<()> {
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
            Err(e) => return Err(e.into()),
        }
    }
    Ok(())
}

/// The file system says what something is; only some old ones make us ask for each
fn is_folder(d: &Dir, kind: u8, name: &[u8]) -> bool {
    kind == libc::DT_DIR || (kind == libc::DT_UNKNOWN && d.stat(name).is_ok_and(|s| s.is_dir()))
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
}

impl Visitor for Counter<'_> {
    fn enter(&mut self, d: &Dir, path: &[u8], below: &mut Below) -> Do<()> {
        self.sum.folders += !path.is_empty() as u64;
        let mut buf = vec![0; PORTION];
        while let Some(v) = d.next(&mut buf)? {
            for (_, kind, n) in v {
                if hidden(self.top, path, n) {
                } else if is_folder(d, kind, n) {
                    below.push(n);
                } else if let Ok(s) = d.stat(n) {
                    self.sum.files += s.is_file() as u64;
                    self.sum.bytes += if s.is_file() { s.size } else { 0 };
                }
                if self.news.due() {
                    self.t.say(&Say::Sum(self.sum), None)?;
                    // Fails when nobody is waiting any more
                    self.t.flush()?;
                }
            }
        }
        Ok(())
    }
}

/// Deletes for good
struct Cleaner<'a> {
    t: &'a mut Talk,
    sum: Sum,
    news: News,
}

impl Cleaner<'_> {
    fn gone(&mut self, d: &Dir, name: &[u8]) -> Do<()> {
        if !d.stat(name)?.is_dir() {
            d.remove(name, false)?;
            return self.one();
        }
        tour(&d.dir(name)?, self)?;
        d.remove(name, true)?;
        self.one()
    }

    fn one(&mut self) -> Do<()> {
        self.sum.files += 1;
        if self.news.due() {
            self.t.say(&Say::Sum(self.sum), None)?;
            self.t.flush()?;
        }
        Ok(())
    }
}

impl Visitor for Cleaner<'_> {
    fn enter(&mut self, d: &Dir, _: &[u8], below: &mut Below) -> Do<()> {
        let mut buf = vec![0; PORTION];
        while let Some(v) = d.next(&mut buf)? {
            for (_, kind, n) in v {
                if is_folder(d, kind, n) {
                    below.push(n);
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
            Err(e) if e.kind() != ErrorKind::NotFound => Err(e.into()),
            _ => Ok(()),
        }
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
            r => r?,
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
    fn enter(&mut self, d: &Dir, path: &[u8], below: &mut Below) -> Do<()> {
        self.t.say(&Say::Entry(entry(path, &stat_open(d)?).ok_or(GONE)?), None)?;
        let mut buf = vec![0; PORTION];
        while let Some(v) = d.next(&mut buf)? {
            for (_, kind, n) in v {
                if hidden(self.top, path, n) {
                } else if is_folder(d, kind, n) {
                    below.push(n);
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
/// that is open to exactly the same people: else a file could become visible to more people by being deleted.
fn same_folder(d: &Dir, name: &[u8], like: Option<&Access>) -> io::Result<(Name, Option<Dir>)> {
    let name = spelled(d, name, true)?.unwrap_or(name.to_vec());
    for n in 1..=1000 {
        let try_ = numbered(&name, n, true);
        match d.stat(&try_) {
            Err(e) if e.kind() == ErrorKind::NotFound => return Ok((try_, None)),
            Err(e) => return Err(e),
            Ok(s) if s.is_dir() => {
                let f = d.dir(&try_)?;
                if like.is_none() || like == Some(&f.access()?) {
                    return Ok((try_, Some(f)));
                }
            }
            _ => {}
        }
    }
    Err(io::Error::from_raw_os_error(libc::ENOSPC))
}

/// Makes the folders in the bin for things from `path`, as root and so with every owner. For `feather-ctl serve`
pub fn prepare_bin(env: &Env, name: &str, path: &str) -> Res<()> {
    let root = share(env, name.as_bytes()).map_err(|Fail(m)| m)?;
    place_in_bin(&root, path.as_bytes()).map(drop).map_err(|Fail(m)| m)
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
            let (name, found) = same_folder(&at, name, Some(&like))?;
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
    // The disk is full or the path would get too long. As in the kernel, the bin itself is good enough then, if
    // nobody can see more there
    let open = bin.access()?;
    if all.iter().any(|a| *a != open) {
        return Err(NO_SPACE.into());
    }
    Ok((bin, BIN.into()))
}

/// Moves things and tells where they are now
struct Mover<'a> {
    t: &'a mut Talk,
    news: News,
    moves: usize,
    /// Only folders that are open to the same people are taken for the same
    strict: bool,
}

impl Mover<'_> {
    fn told(&mut self, now: Name, before: Name) -> Do<()> {
        self.moves += 1;
        if self.moves <= MAX_MOVES {
            self.t.say(&Say::Moved(now, before), None)?;
        }
        if self.news.due() {
            self.t.say(&Say::Sum(Sum { files: self.moves as u64, ..Default::default() }), None)?;
            self.t.flush()?;
        }
        Ok(())
    }

    /// Moves one thing. If there is such a folder already, nothing is done and its name comes back
    fn one(&mut self, from: (&Dir, &[u8]), name: &[u8], to: (&Dir, &[u8]), new: &[u8], used: &mut Used) -> Do<(Name, bool)> {
        let is_dir = from.0.stat(name)?.is_dir();
        let now = loop {
            if !is_dir {
                break used.free(to.0, new, false, |n| from.0.rename(name, to.0, n, false))?;
            }
            let like = from.0.dir(name)?.access()?;
            match same_folder(to.0, new, Some(&like).filter(|_| self.strict))? {
                (n, Some(_)) => return Ok((n, true)),
                (n, None) => match from.0.rename(name, to.0, &n, false) {
                    Err(e) if is(&e, libc::EEXIST) => {}
                    r => {
                        r?;
                        break n;
                    }
                },
            }
        };
        self.told(join(to.1, &now), join(from.1, name))?;
        Ok((now, false))
    }

    /// Moves something with all that is in it. A folder that is there already gets what is in this one. Returns the new name
    fn all(&mut self, from: (&Dir, &[u8]), name: &[u8], to: (&Dir, &[u8]), new: &[u8], used: &mut Used) -> Do<Name> {
        let (now, both) = self.one(from, name, to, new, used)?;
        if !both {
            return Ok(now);
        }
        let (old, there) = (from.0.dir(name)?, to.0.dir(&now)?);
        let (old_path, there_path) = (join(from.1, name), join(to.1, &now));
        let (mut todo, mut done) = (vec![(vec![], vec![])], vec![]);
        while let Some((a, b)) = todo.pop() {
            let (d, into) = (old.dir(&a)?, there.dir(&b)?);
            let (dp, ip) = (join(&old_path, &a), join(&there_path, &b));
            let (dp, ip) = (dp.strip_suffix(b"/").unwrap_or(&dp), ip.strip_suffix(b"/").unwrap_or(&ip));
            let mut used = Used::new(&into)?;
            let mut buf = vec![0; PORTION];
            while let Some(v) = d.next(&mut buf)? {
                for (_, _, n) in v {
                    if let (m, true) = self.one((&d, dp), n, (&into, ip), n, &mut used)? {
                        todo.push((join(&a, n), join(&b, &m)));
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

/// The answer says with one byte whether every move was told
fn into_bin(root: &Dir, path: &[u8], names: &[Name], t: &mut Talk) -> Do<Vec<u8>> {
    let (to, there) = place_in_bin(root, path)?;
    let (from, mut used) = (root.dir(path)?, Used::new(&to)?);
    let mut m = Mover { t, news: News(Instant::now()), moves: 0, strict: true };
    for n in names {
        m.all((&from, path), n, (&to, &there), n, &mut used)?;
    }
    Ok(vec![(m.moves <= MAX_MOVES) as u8])
}

fn restore(root: &Dir, path: &[u8], to: &[u8], t: &mut Talk) -> Do<Vec<u8>> {
    let ((up, name), (home, new)) = (split(path), split(to));
    let from = root.dir(up)?;
    from.stat(name)?;
    // Folders that are gone are made again, but never one that is open to more people than the one it stands for
    let there = ends(up);
    for (i, end) in ends(home).into_iter().enumerate() {
        match root.dir(&home[..end]) {
            Err(e) if e.kind() == ErrorKind::NotFound => {}
            r => {
                r?;
                continue;
            }
        }
        let twin = there.get(i + 1).filter(|_| there.len() == ends(home).len() + 1).map(|e| root.dir(&up[..*e]));
        if let Some(twin) = twin {
            if stat_open(&twin?)?.uid != kernel::my_uid() {
                return Err(BACK_AS_ONE.into());
            }
        }
        let (above, n) = split(&home[..end]);
        root.dir(above)?.mkdir(n, NEW_FOLDER)?;
    }
    let into = root.dir(home)?;
    let mut m = Mover { t, news: News(Instant::now()), moves: 0, strict: false };
    let now = m.all((&from, up), name, (&into, home), new, &mut Used::new(&into)?)?;
    // Empty folders in the bin are of no use to anybody
    let mut p = up;
    while p != BIN.as_bytes() {
        let (above, n) = split(p);
        if !root.dir(above).is_ok_and(|d| d.remove(n, true).is_ok()) {
            break;
        }
        p = above;
    }
    Ok(join(home, &now))
}

// --- Uploads ----------------------------------------------------------------------------------

/// Gives a complete file its name. Until here nobody could see it
fn finish(root: &Dir, path: &[u8], a: &Ask, t: &mut Talk) -> Do<Vec<u8>> {
    let (up, name) = split(path);
    let f = t.file().ok_or(DAMAGED)?;
    let (s, d) = (stat_open(&f)?, root.dir(up)?);
    // Only a file that we have made for this
    if !s.is_file() || s.links != 0 || s.uid != kernel::my_uid() || s.dev != stat_open(&d)?.dev {
        return Err(DAMAGED.into());
    }
    if let Ok(time @ 0..=0x7fff_ffff) = i64::try_from(a.number) {
        f.set_times(FileTimes::new().set_modified(UNIX_EPOCH + Duration::from_secs(time as u64)))?;
    }
    let old = match a.flag {
        how::BOTH => return Ok(Used::new(&d)?.free(&d, name, false, |n| d.name(&f, n))?),
        _ => spelled(&d, name, false)?,
    };
    let Some(old) = old else {
        d.name(&f, name)?;
        return Ok(name.to_vec());
    };
    if a.flag != how::REPLACE {
        return Err(TAKEN.into());
    }
    if !d.stat(&old)?.is_file() {
        return Err("There is a folder with that name.".into());
    }
    // As the file server does it: the old file gets a second name in the bin, then the new one takes its place in one
    // step. So there is a complete file under this name at any time, also in a power cut
    let mut b = [0; 6];
    random(&mut b)?;
    let part = format!(".feather-{}", hex(&b)).into_bytes();
    let mut kept = None;
    d.name(&f, &part)?;
    let mut swap = || -> Do<()> {
        if !in_bin(path) {
            match place_in_bin(root, up) {
                Err(Fail(m)) if m == NO_BIN => {}
                r => {
                    let to = r?.0;
                    let n = Used::new(&to)?.free(&to, &old, false, |n| d.second_name(&old, &to, n))?;
                    kept = Some((to, n));
                }
            }
        }
        Ok(d.rename(&part, &d, &old, true)?)
    };
    if let Err(e) = swap() {
        let _ = d.remove(&part, false);
        if let Some((to, n)) = kept {
            let _ = to.remove(&n, false);
        }
        return Err(e);
    }
    Ok(old)
}

//! Who has deleted something, and when. The one who moves it into the recycle bin notes that on it: the file server
//! (`ksmbd`, see `kernel/patches/shares`) or the file helper.
//!
//! The note is the attribute `trusted.feather`: three numbers of 32 bits, the highest byte first.
//!
//! | Number | |
//! |---|---|
//! | `who` | the number of the person in `/etc/feather/people`, which nobody else ever gets. 0: not known |
//! | `day` | when it was deleted, in seconds since 1970. 0: not known |
//! | `at` | when this note was written |
//!
//! Only programs with `CAP_SYS_ADMIN` can read or write such attributes, so nobody can make one up over the network, and copies do
//! not take it along. The file helper does not have that right. It asks a small process for it that can do nothing else.
//!
//! **A wrong name is worse than none.** A note stays on a file that somebody takes out of the bin with an older version, and is wrong when
//! that version deletes it again. But then the file was changed (its ctime) at another time than `at`. Such a note does not count.

use feather_common::kernel::{self, Dir, Stat};
use feather_common::log;
use feather_common::rules::good_name;
use std::ffi::{CStr, CString};
use std::io::{self, Read, Write};
use std::os::fd::{AsRawFd, FromRawFd, OwnedFd};
use std::os::unix::net::UnixStream;
use std::os::unix::process::CommandExt;
use std::path::Path;
use std::process::{Command, Stdio};
use std::sync::atomic::{AtomicBool, Ordering::Relaxed};
use std::sync::{Mutex, OnceLock};
use std::time::{Duration, SystemTime, UNIX_EPOCH};

const NAME: &CStr = c"trusted.feather";
/// On a folder in the bin whose name got a number there. `Own (2)` without it is for things from a folder that really has this name
const NUMBERED: &CStr = c"trusted.feather-number";
const SIZE: usize = 12;
/// So long can a disk need between the note and the move. In that time nobody starts an older version
const TOGETHER: i64 = 100;
/// Longer than this nobody waits for a name. Then it goes on without, until the disk has answered
const PATIENCE: Duration = Duration::from_secs(10);

#[derive(Debug, Clone, Copy, PartialEq, Default)]
pub struct Mark {
    pub who: u32,
    pub day: u32,
    pub at: u32,
}

impl Mark {
    /// Written now, before the thing is moved
    pub fn now(who: u32) -> Mark {
        let day = seconds();
        Mark { who, day, at: day }
    }

    fn bytes(&self) -> [u8; SIZE] {
        let mut b = [0; SIZE];
        for (to, n) in b.chunks_mut(4).zip([self.who, self.day, self.at]) {
            to.copy_from_slice(&n.to_be_bytes());
        }
        b
    }

    fn from(b: &[u8]) -> Option<Mark> {
        let n = |i: usize| Some(u32::from_be_bytes(b.get(i..i + 4)?.try_into().ok()?));
        (b.len() == SIZE).then(|| Some(Mark { who: n(0)?, day: n(4)?, at: n(8)? }))?
    }

    /// Whether nothing has happened to the thing since. A folder changes also when something is put into it or taken out, and
    /// then both of its times are the same
    pub fn counts(&self, s: &Stat) -> bool {
        (s.changed.0 - i64::from(self.at)).abs() <= TOGETHER || (s.is_dir() && s.changed == s.time)
    }
}

pub fn seconds() -> u32 {
    SystemTime::now().duration_since(UNIX_EPOCH).map_or(0, |d| d.as_secs().try_into().unwrap_or(0))
}

/// Something that has happened to a whole folder in the bin, and so to all that was in it at that time
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct Event {
    pub who: u32,
    pub day: i64,
    since: i64,
}

/// What has happened to this folder. `up`: the same for the one it is in
pub fn event(own: Option<Mark>, s: &Stat, up: Option<Event>) -> Option<Event> {
    let mine = match own.filter(|m| m.counts(s)) {
        // The tidying has seen it, no more. That says nothing about the things in it, which have notes of their own
        Some(m) if m.who == 0 && m.day == 0 => None,
        Some(m) => Some(Event { who: m.who, day: m.day.into(), since: if m.day > 0 { m.day } else { m.at }.into() }),
        // Only a move changes the one time and not the other. Nobody has noted who that was
        None => (s.changed > s.time).then_some(Event { who: 0, day: s.changed.0, since: s.changed.0 }),
    };
    match (mine, up) {
        // In the same second, a folder that was only changed there is part of what has happened to the one around it
        (Some(m), Some(u)) if u.since > m.since || (u.since == m.since && m.who == 0) => Some(u),
        (m, u) => m.or(u),
    }
}

impl Event {
    /// The same written down again, after something has changed the time of the thing. `day` and `at` are never the same then
    pub fn mark(&self) -> Mark {
        let (day, now) = (self.day.try_into().unwrap_or(0), seconds());
        Mark { who: self.who, day, at: if now == day { now + 1 } else { now } }
    }
}

/// Who has deleted a file, and when
pub fn deleted(own: Option<Mark>, s: &Stat, up: Option<Event>) -> (u32, i64) {
    match (own.filter(|m| m.counts(s)), up) {
        (Some(m), up) if up.is_none_or(|u| i64::from(m.at) >= u.since) => (m.who, m.day.into()),
        // Deleted before the whole folder was, or after it by a clock that was behind. Nothing tells which one it is
        (Some(m), Some(u)) if m.who != u.who => (0, u.day),
        // It was in the folder already. Whatever came later says something about itself, or nobody knows it
        (_, Some(u)) if s.changed.0 <= u.since => (u.who, u.day),
        _ => (0, s.changed.0),
    }
}

// --- The attribute ------------------------------------------------------------------------------

/// A thing in an open folder, or the folder itself if there is no name
fn place(d: &impl AsRawFd, name: &[u8]) -> io::Result<CString> {
    let name = if name.is_empty() { b"." } else { name };
    if name != b"." && !good_name(name) {
        return Err(io::ErrorKind::InvalidInput.into());
    }
    Ok(CString::new([format!("/proc/self/fd/{}/", d.as_raw_fd()).as_bytes(), name].concat())?)
}

pub fn get(d: &impl AsRawFd, name: &[u8]) -> Option<Mark> {
    let (p, mut b) = (place(d, name).ok()?, [0u8; SIZE + 1]);
    // SAFETY: both texts end with a zero byte, pointer and length describe `b`. Links are not followed.
    let n = unsafe { libc::lgetxattr(p.as_ptr(), NAME.as_ptr(), b.as_mut_ptr().cast(), b.len()) };
    Mark::from(b.get(..usize::try_from(n).ok()?)?)
}

/// `None` takes it away
pub fn set(d: &impl AsRawFd, name: &[u8], m: Option<Mark>) -> io::Result<()> {
    let p = place(d, name)?;
    // SAFETY: as above.
    let r = unsafe {
        match m {
            Some(m) => libc::lsetxattr(p.as_ptr(), NAME.as_ptr(), m.bytes().as_ptr().cast(), SIZE, 0),
            None => libc::lremovexattr(p.as_ptr(), NAME.as_ptr()),
        }
    };
    if r == 0 {
        return Ok(());
    }
    let e = io::Error::last_os_error();
    if m.is_some() {
        // Never an old one. Taking it away needs no room
        let _ = set(d, name, None);
    }
    if m.is_none() && e.raw_os_error() == Some(libc::ENODATA) { Ok(()) } else { Err(e) }
}

/// `None`: this file system cannot say it
fn get_number(d: &impl AsRawFd, name: &[u8]) -> Option<bool> {
    let p = place(d, name).ok()?;
    // SAFETY: as above. Without room for the answer it only says how long it is.
    let n = unsafe { libc::lgetxattr(p.as_ptr(), NUMBERED.as_ptr(), std::ptr::null_mut(), 0) };
    if n >= 0 {
        return Some(true);
    }
    (io::Error::last_os_error().raw_os_error() == Some(libc::ENODATA)).then_some(false)
}

fn set_number(d: &impl AsRawFd, name: &[u8], yes: bool) -> bool {
    let Ok(p) = place(d, name) else { return false };
    // SAFETY: as above.
    unsafe {
        if yes {
            libc::lsetxattr(p.as_ptr(), NUMBERED.as_ptr(), b"1".as_ptr().cast(), 1, 0) == 0
        } else {
            libc::lremovexattr(p.as_ptr(), NUMBERED.as_ptr()) == 0 || io::Error::last_os_error().raw_os_error() == Some(libc::ENODATA)
        }
    }
}

// --- The small process ----------------------------------------------------------------------------

/// Question: number(u32) length(u32), then with the open folder: word(u8) mark(12 bytes) and names, each with a zero byte behind it.
/// Answer: the same number and length, and 12 bytes for each name, all of them 0 if there is no mark
const GET: u8 = 0;
const SET: u8 = 1;
const CLEAR: u8 = 2;
/// The same for the note that a name has got a number. In the answer `who` is 1 for yes, 2 for no and 0 if nobody knows it
const NUMBER: u8 = 3;
const SET_NUMBER: u8 = 4;
const CLEAR_NUMBER: u8 = 5;
/// Names in one question. All of them together fit into the buffer of a socket, so nobody waits for the other
const MANY: usize = 200;
const MOST: usize = 64 * 1024;

struct Link {
    s: UnixStream,
    count: u32,
    /// It has not answered in time. Nobody waits again before that answer is there
    owes: bool,
    /// It has worked. One that never did, as in an emulator without seccomp, would not do so the next time either. If it is gone after that, the file helper starts again as soon as nobody needs it, see `is_gone`
    worked: bool,
}

static GONE: AtomicBool = AtomicBool::new(false);
static HELPER: AtomicBool = AtomicBool::new(false);

/// The process has ended, although it works here. Only the start of the file helper can start another one
pub fn is_gone() -> bool {
    GONE.load(Relaxed) && LINK.get().is_some_and(|l| l.lock().unwrap_or_else(|e| e.into_inner()).worked)
}

static LINK: OnceLock<Mutex<Link>> = OnceLock::new();

fn is_late(e: &io::Error) -> bool {
    matches!(e.kind(), io::ErrorKind::WouldBlock | io::ErrorKind::TimedOut)
}

/// Starts it. Before the file helper gives its own rights away
pub fn start(env: &crate::env::Env) -> io::Result<()> {
    HELPER.store(true, Relaxed);
    let (mine, theirs) = UnixStream::pair()?;
    let mut c = Command::new("/proc/self/exe");
    // The name that a list of processes shows
    c.arg0("feather-ctl").arg("--root").arg(&env.root).arg("marks").stdin(Stdio::from(OwnedFd::from(theirs))).stdout(Stdio::null());
    // It ends when we do, because then nobody has the other end any more
    c.spawn()?;
    mine.set_read_timeout(Some(PATIENCE))?;
    mine.set_write_timeout(Some(PATIENCE))?;
    let mut link = Link { s: mine, count: 0, owes: false, worked: false };
    // Whether it works here at all
    let r = link.ask(&Dir::top(Path::new("/"))?, GET, Mark::default(), &[b"."]).map(drop);
    // One that is only slow, because everything starts at the same time, still answers later
    link.owes = r.as_ref().is_err_and(is_late);
    link.worked = r.is_ok() || link.owes;
    GONE.store(!link.worked, Relaxed);
    let _ = LINK.set(Mutex::new(link));
    r
}

/// `feather-ctl marks`. Its only input is the socket from `start`
pub fn serve(root: &Path, user: &str, group: &str) -> feather_common::Res<String> {
    kernel::become_user_who_marks(root, user, group)?;
    // SAFETY: the standard input is open and nobody else uses it.
    let mut s = unsafe { UnixStream::from_raw_fd(0) };
    while let Ok(true) = one(&mut s) {}
    Ok(String::new())
}

fn one(s: &mut UnixStream) -> io::Result<bool> {
    let mut head = [0; 8];
    let (n, dir) = kernel::receive(s, &mut head)?;
    if n == 0 {
        return Ok(false);
    }
    s.read_exact(&mut head[n..])?;
    let len = u32::from_be_bytes([head[4], head[5], head[6], head[7]]) as usize;
    let mut b = vec![0; len.min(MOST)];
    s.read_exact(&mut b)?;
    let mut out = head.to_vec();
    if let (Some(dir), Some((mark, names))) = (dir, b.split_at_checked(SIZE + 1)) {
        let mark_ = Mark::from(&mark[1..]).unwrap_or_default();
        for n in names.split(|b| *b == 0).take(names.iter().filter(|b| **b == 0).count()) {
            let m = one_name(&dir, mark[0], mark_, n);
            out.extend(m.unwrap_or_default().bytes());
        }
    }
    let len = (out.len() - 8) as u32;
    out[4..8].copy_from_slice(&len.to_be_bytes());
    s.write_all(&out)?;
    Ok(true)
}

fn one_name(d: &impl AsRawFd, word: u8, m: Mark, n: &[u8]) -> Option<Mark> {
    let say = |yes: bool| Mark { who: if yes { 1 } else { 2 }, ..Mark::default() };
    match word {
        GET => get(d, n),
        SET => set(d, n, Some(m)).ok().map(|()| m),
        CLEAR => set(d, n, None).ok().and(None),
        NUMBER => get_number(d, n).map(say),
        SET_NUMBER | CLEAR_NUMBER => set_number(d, n, word == SET_NUMBER).then(|| say(word == SET_NUMBER)),
        _ => None,
    }
}

impl Link {
    fn ask(&mut self, d: &Dir, word: u8, m: Mark, names: &[&[u8]]) -> io::Result<Vec<u8>> {
        self.count = self.count.wrapping_add(1);
        let mut b = [&self.count.to_be_bytes()[..], &[0; 4], &[word], &m.bytes()].concat();
        for n in names {
            b.extend(*n);
            b.push(0);
        }
        let len = (b.len() - 8) as u32;
        b[4..8].copy_from_slice(&len.to_be_bytes());
        let sent = kernel::send_with(&self.s, &b, d)?;
        self.s.write_all(&b[sent..])?;
        loop {
            let mut head = [0; 8];
            self.s.read_exact(&mut head)?;
            let mut a = vec![0; (u32::from_be_bytes([head[4], head[5], head[6], head[7]]) as usize).min(MOST)];
            self.s.read_exact(&mut a)?;
            // An answer that came too late belongs to somebody who has given up
            if head[..4] == self.count.to_be_bytes() {
                return Ok(a);
            }
        }
    }
}

fn ask(d: &Dir, word: u8, m: Mark, names: &[&[u8]]) -> Vec<Option<Mark>> {
    let Some(link) = LINK.get() else {
        // Without the right for it, every folder looks as if it had no note
        if word == NUMBER && kernel::my_uid() != 0 {
            return vec![None; names.len()];
        }
        // A test, or a program that has the right itself
        return names.iter().map(|n| one_name(d, word, m, n)).collect();
    };
    let mut link = link.lock().unwrap_or_else(|e| e.into_inner());
    let mut all = vec![];
    for some in names.chunks(MANY) {
        if GONE.load(Relaxed) || (link.owes && !kernel::has_news(&link.s)) {
            break;
        }
        let r = link.ask(d, word, m, some);
        link.owes = r.as_ref().is_err_and(is_late);
        match r {
            Ok(a) => {
                link.worked = true;
                all.extend(a.chunks(SIZE).map(|b| Mark::from(b).filter(|m| *m != Mark::default())));
            }
            Err(e) => {
                log!("feather-ctl files: goes on without the names of who has deleted something: {e}");
                GONE.store(!link.owes, Relaxed);
                break;
            }
        }
    }
    all.resize(names.len(), None);
    all
}

/// For the file helper: the marks of these things in a folder
pub fn of(d: &Dir, names: &[&[u8]]) -> Vec<Option<Mark>> {
    if names.is_empty() { vec![] } else { ask(d, GET, Mark::default(), names) }
}

/// For the file helper: notes that this person deletes it now. If that does not work, nothing says who it was
pub fn put(d: &Dir, name: &[u8], who: u32) {
    ask(d, SET, Mark::now(who), &[name]);
}

/// For the file helper: it was not deleted, or is back
pub fn clear(d: &Dir, name: &[u8]) {
    ask(d, CLEAR, Mark::default(), &[name]);
}

/// Whether the name of a folder in the bin got a number there. `None`: nobody knows it
pub fn is_numbered(d: &Dir, name: &[u8]) -> Option<bool> {
    ask(d, NUMBER, Mark::default(), &[name])[0].map(|m| m.who == 1)
}

/// Returns whether it is noted now
pub fn number(d: &Dir, name: &[u8], yes: bool) -> bool {
    ask(d, if yes { SET_NUMBER } else { CLEAR_NUMBER }, Mark::default(), &[name])[0].is_some()
}

/// This is the file helper of the NAS, so if a note cannot be written, root can be asked to do the work
pub fn is_helper() -> bool {
    HELPER.load(Relaxed)
}

#[cfg(test)]
mod tests {
    use super::*;

    const DAY: i64 = 86_400;
    const T: i64 = 1_798_000_000;

    fn mark(who: u32, day: i64, at: i64) -> Option<Mark> {
        Some(Mark { who, day: day as u32, at: at as u32 })
    }

    fn file(changed: i64) -> Stat {
        Stat { mode: 0o100_664, time: (T - 900 * DAY, 0), changed: (changed, 5), ..Stat::default() }
    }

    fn dir(changed: i64, content: i64) -> Stat {
        Stat { mode: 0o040_775, time: (content, 5), changed: (changed, 5), ..Stat::default() }
    }

    #[test]
    fn who_and_when() {
        // One file
        assert_eq!(deleted(mark(7, T, T), &file(T), None), (7, T));
        assert_eq!(deleted(None, &file(T), None), (0, T), "nobody has noted it");
        assert_eq!(deleted(mark(7, T, T), &file(T + DAY), None), (0, T + DAY), "taken out and deleted again by an older version");
        // A folder in one piece, and what is in it
        let e = event(mark(7, T, T), &dir(T, T - DAY), None);
        assert_eq!(deleted(None, &file(T - 40 * DAY), e), (7, T));
        assert_eq!(deleted(mark(8, T - DAY, T - DAY), &file(T - DAY), e), (0, T), "deleted once before by 8, or later with a clock that is behind");
        assert_eq!(deleted(mark(7, T - DAY, T - DAY), &file(T - DAY), e), (7, T), "in both cases it was 7");
        // Deleted later into the same place
        assert_eq!(deleted(mark(9, T + DAY, T + DAY), &file(T + DAY), e), (9, T + DAY));
        assert_eq!(deleted(None, &file(T + DAY), e), (0, T + DAY), "that was not 7");
        let more = event(mark(7, T, T), &dir(T + DAY, T + DAY), None);
        assert_eq!(more, e, "something was put into it");
        // Folders in it
        assert_eq!(event(None, &dir(T - DAY, T - DAY), e), e);
        assert_eq!(event(mark(8, T - DAY, T - DAY), &dir(T - DAY, T - 2 * DAY), e), e);
        assert_eq!(event(None, &dir(T, T - DAY), e), e, "it got other rights or another place a moment before");
        let later = event(mark(9, T + DAY, T + DAY), &dir(T + DAY, T), e);
        assert_eq!(deleted(None, &file(T), later), (9, T + DAY));
        // Without a mark, and with one that is wrong by now
        let moved = Some(Event { who: 0, day: T, since: T });
        assert_eq!(event(None, &dir(T, T - DAY), None), moved);
        assert_eq!(event(mark(7, T - 9 * DAY, T - 9 * DAY), &dir(T, T - DAY), None), moved);
        assert_eq!(deleted(mark(8, T - DAY, T - DAY), &file(T - DAY), moved), (0, T));
        // After the tidying: every file has a mark of its own with the right day
        let spread = event(mark(7, T, T + DAY), &dir(T + DAY, T + DAY + 5), None);
        assert_eq!(deleted(mark(7, T, T + DAY), &file(T + DAY), spread), (7, T));
        // An ordinary place that the tidying has seen: a second after its files, because there are many of them
        assert_eq!(event(mark(0, 0, T + DAY + 1), &dir(T + DAY + 1, T + DAY + 6), None), None);
        assert_eq!(event(mark(0, 0, T + DAY + 1), &dir(T + DAY + 1, T + DAY + 6), e), e);
        // The day is not known
        assert_eq!(deleted(mark(7, 0, T), &file(T), event(mark(7, 0, T), &dir(T, T + 5), None)), (7, 0));
    }

    #[test]
    fn as_the_kernel_writes_it() {
        let m = Mark { who: 0x0012_3456, day: 0x6b2e_3920, at: 1 };
        assert_eq!(m.bytes(), [0, 0x12, 0x34, 0x56, 0x6b, 0x2e, 0x39, 0x20, 0, 0, 0, 1]);
        assert_eq!(Mark::from(&m.bytes()), Some(m));
        assert!(Mark::from(&[0; 11]).is_none() && Mark::from(&[0; 13]).is_none() && Mark::from(b"").is_none());
    }

    #[test]
    fn over_the_socket() {
        let top = std::env::temp_dir().join(format!("feather-marks-{}", std::process::id()));
        std::fs::create_dir_all(top.join("sub")).unwrap();
        std::fs::write(top.join("a\u{e9}"), "x").unwrap();
        let d = Dir::top(&top).unwrap();
        let (mine, mut theirs) = UnixStream::pair().unwrap();
        let t = std::thread::spawn(move || while let Ok(true) = one(&mut theirs) {});
        let mut link = Link { s: mine, count: u32::MAX, owes: false, worked: false };
        let m = Mark { who: 1, day: 2, at: 3 };
        let names: [&[u8]; 5] = ["a\u{e9}".as_bytes(), b"sub", b"../x", b"nothing", b"."];
        let set = link.ask(&d, SET, m, &names[..4]).unwrap();
        let got = link.ask(&d, GET, Mark::default(), &names).unwrap();
        // Without the right for it, nothing is marked and nothing goes wrong
        let want = if kernel::my_uid() == 0 { m } else { Mark::default() }.bytes();
        assert_eq!(set, [want, want, [0; SIZE], [0; SIZE]].concat());
        assert_eq!(got, [want, want, [0; SIZE], [0; SIZE], [0; SIZE]].concat());
        let sub = d.dir(b"sub").unwrap();
        assert_eq!(link.ask(&sub, GET, Mark::default(), &[b""]).unwrap(), want, "the folder itself");
        link.ask(&d, CLEAR, Mark::default(), &names[..2]).unwrap();
        assert_eq!(link.ask(&d, GET, Mark::default(), &names[..2]).unwrap(), [0; 2 * SIZE]);
        drop(link);
        t.join().unwrap();
        std::fs::remove_dir_all(&top).unwrap();
    }
}

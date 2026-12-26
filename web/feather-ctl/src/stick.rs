//! What is on a USB stick, for the page. `feather-ctl stick PLACE ID` runs as long as somebody looks at it, one for each file system. The script
//! `usb-open` starts it, and closes the file system when it ends.
//!
//! A stick is foreign: its files belong to accounts of other systems, its file system may be damaged on purpose, and a bad one can keep whoever
//! reads it waiting for minutes. So nobody else on the NAS opens anything on it, not even the file helper of the shared folders. This process
//! sees nothing but the stick, has no rights except to read, and hands over names and content, never an open file. When it hangs,
//! only the page of this stick has to wait, and it can be killed at any time.

use crate::env::Env;
use crate::files::{self, count, entry, is_folder, is_known, join, split, tour, Below, Do, News, Visitor, DAMAGED, UNREADABLE};
use feather_common::files::{Ask, Say, Stick, Talk, Word, GONE};
use feather_common::kernel::{self, send_file, stat_open, windows_marks, Dir, Limits, Stat};
use feather_common::rules::stick_path;
use feather_common::{log, Res};
use std::fs::File;
use std::io::{self, ErrorKind, Write};
use std::os::unix::fs::FileExt;
use std::os::unix::net::UnixStream;
use std::sync::{Arc, Condvar, Mutex};
use std::time::{Duration, Instant};

const USER: &str = "feather-usb";
/// So long after the last question the stick is closed. The next one opens it again
const QUIET: Duration = Duration::from_secs(5 * 60);
/// How often it looks whether the stick is still there
const LOOK: Duration = Duration::from_secs(5);
/// How long the other side may be silent, also a slow browser with a film
const SILENT: Duration = Duration::from_secs(90);
/// `featherd` asks at most six things at once. For a zip, each of them asks for the content of a file as well
const MAX_THREADS: usize = 14;
const STACK: usize = 128 * 1024;
const PORTION: usize = 32 * 1024;
const LOST: &[u8] = b"lost+found";
/// What Windows and macOS keep for themselves at the top of a stick. The same as in `usb.c`
const PRIVATE: [&str; 7] = ["System Volume Information", "$RECYCLE.BIN", ".Spotlight-V100", ".fseventsd", ".Trashes", ".TemporaryItems", ".DocumentRevisions-V100"];

pub const PULLED: &str = "The USB stick was pulled out.";
const CLOUD: &str = "This file is only in the cloud, not on the stick.";
const WINDOWS: &str = "Only Windows can read this file. It is compressed or encrypted there.";
const BAD: &str = "This cannot be read from the stick.";

/// What the kernel says about the disk. Open since before this process has shut itself in
struct Alive(Vec<(File, Vec<u8>)>);

impl Alive {
    fn new(env: &Env, s: &Stick) -> Alive {
        let disk = s.part.trim_end_matches(|c: char| c.is_ascii_digit());
        let files = [format!("/sys/block/{disk}/diskseq"), format!("/sys/class/block/{}/size", s.part)];
        Alive(files.iter().filter_map(|f| File::open(env.path(f)).ok()).map(|f| (Alive::read(&f), f)).map(|(was, f)| (f, was)).collect())
    }

    /// Nothing once it is gone
    fn read(f: &File) -> Vec<u8> {
        let mut b = [0; 64];
        f.read_at(&mut b, 0).map_or(vec![], |n| b[..n].to_vec())
    }

    fn there(&self) -> bool {
        self.0.iter().all(|(f, was)| Alive::read(f) == *was)
    }
}

pub fn run(env: &Env, place: &str, id: &str) -> Res<String> {
    let stick = Stick::parse(format!("{}{id}", Stick::PREFIX).as_bytes()).ok_or("That is not a USB stick.")?;
    let alive = Arc::new(Alive::new(env, &stick));
    let null = File::options().write(true).open("/dev/null").map_err(|e| format!("/dev/null: {e}"))?;
    let (listener, web) = files::socket(env, &stick.socket())?;
    // All stacks and what a list needs. On a PC, the memory of each thread alone reserves more addresses than this
    let memory = cfg!(target_arch = "arm").then_some(48 << 20);
    let top = kernel::become_user_on_a_stick(&env.root, USER, &env.path(place), &Limits { files: Some(64), memory }).map_err(|e| format!("feather-ctl stick: {e}"))?;
    if let Err(e) = kernel::refuse_the_rest_on_a_stick() {
        log!("feather-ctl stick: runs without seccomp: {e}");
    }
    println!("open");
    let _ = io::stdout().flush();
    kernel::close_the_output(&null);

    let top = Arc::new(top);
    let busy = Arc::new((Mutex::new(0), Condvar::new()));
    let mut last = Instant::now();
    while alive.there() {
        if *busy.0.lock().unwrap() > 0 {
            last = Instant::now();
        } else if last.elapsed() > QUIET {
            break;
        }
        if !kernel::somebody_comes(&listener, LOOK) {
            continue;
        }
        let Ok((s, _)) = listener.accept() else {
            std::thread::sleep(Duration::from_secs(1));
            continue;
        };
        last = Instant::now();
        if !is_known(&s, web) {
            continue;
        }
        // If all of them hang, it goes on looking whether the stick is there
        let full = |n: &mut usize| *n >= MAX_THREADS;
        let (mut n, r) = busy.1.wait_timeout_while(busy.0.lock().unwrap(), LOOK, full).unwrap();
        if r.timed_out() {
            continue;
        }
        *n += 1;
        drop(n);
        let (top, alive, mine) = (top.clone(), alive.clone(), busy.clone());
        let r = std::thread::Builder::new().stack_size(STACK).spawn(move || {
            answer(&top, &alive, s);
            *mine.0.lock().unwrap() -= 1;
            mine.1.notify_one();
        });
        if r.is_err() {
            *busy.0.lock().unwrap() -= 1;
        }
    }
    // Whatever still waits for the disk ends as well
    std::process::exit(0);
}

fn answer(top: &Dir, alive: &Alive, s: UnixStream) {
    let Ok(mut t) = Talk::new(s, SILENT) else { return };
    let ask = match t.asked() {
        Ok(a) => a,
        // Somebody has only looked whether anybody is here
        Err(e) if e.kind() == ErrorKind::UnexpectedEof => return,
        Err(e) => return log!("feather-ctl stick: bad request: {e}"),
    };
    if matches!(ask.word, Word::Count | Word::Walk | Word::Read) {
        kernel::step_back(true);
    }
    match work(top, &ask, &mut t) {
        Ok((mark, None)) => drop(t.say(&Say::Yes(mark), None)),
        Ok((mark, Some((f, size)))) => {
            // An error in the middle has no words any more: the other side gets less than it was told
            if let Err(e) = t.say(&Say::Yes(mark), None).and_then(|()| content(&f, ask.number, size, &mut t)) {
                if !matches!(e.kind(), ErrorKind::BrokenPipe | ErrorKind::ConnectionReset | ErrorKind::WouldBlock) {
                    log!("feather-ctl stick: {e}");
                }
            }
        }
        Err(e) => {
            let why = e.text();
            let why = if !alive.there() { PULLED } else if why == UNREADABLE { BAD } else { &*why };
            drop(t.say(&Say::No(why.into()), None));
        }
    }
}

fn content(f: &File, mut at: u64, size: u64, t: &mut Talk) -> io::Result<()> {
    while at < size {
        let left = size - at;
        match send_file(t.raw(), f, &mut at, left) {
            Ok(0) => break,
            Err(e) if e.kind() != ErrorKind::Interrupted => return Err(e),
            _ => {}
        }
    }
    Ok(())
}

/// The answer, and what follows behind it
type Answer = (Vec<u8>, Option<(File, u64)>);

fn work(top: &Dir, a: &Ask, t: &mut Talk) -> Do<Answer> {
    let path = &a.path[..];
    if !path.is_empty() && !stick_path(path) {
        return Err(GONE.into());
    }
    let (up, name) = split(path);
    let nothing = Ok((vec![], None));
    match a.word {
        Word::Look => {
            let s = if path.is_empty() { stat_open(top)? } else { top.dir(up)?.stat(name)? };
            t.say(&Say::Entry(entry(name, &s).ok_or(GONE)?), None)?;
            nothing
        }
        Word::List => list(&top.dir(path)?, path.is_empty(), t).and(nothing),
        Word::Count => count(&top.dir(path)?, path.is_empty(), private, t).and(nothing),
        Word::Open | Word::Read => {
            let f = top.file(path)?;
            let s = stat_open(&f)?;
            let e = entry(name, &s).filter(|e| !e.dir).ok_or(GONE)?;
            if let Some(why) = elsewhere(&f, &s) {
                return Err(why.into());
            }
            t.say(&Say::Entry(e), None)?;
            Ok((mark(&s), (a.word == Word::Read).then_some((f, s.size))))
        }
        Word::Walk => {
            let mut p = Packer { t, top: path.is_empty() };
            match top.dir(path) {
                Ok(d) => tour(&d, &mut p)?,
                // One file. Or a link, and then there is nothing
                Err(e) if e.raw_os_error() == Some(libc::ENOTDIR) => p.file(&Some(top.dir(up)?.stat(name)?).filter(Stat::is_file).ok_or(GONE)?, b"")?,
                Err(e) => return Err(e.into()),
            }
            nothing
        }
        _ => Err(DAMAGED.into()),
    }
}

/// Without the number of the file: FAT has none, and the kernel makes up a new one whenever the stick is opened again
fn mark(s: &Stat) -> Vec<u8> {
    [&s.size.to_be_bytes()[..], &s.time.0.to_be_bytes(), &s.time.1.to_be_bytes()].concat()
}

fn private(top: bool, path: &[u8], name: &[u8]) -> bool {
    top && path.is_empty() && PRIVATE.iter().any(|p| p.as_bytes().eq_ignore_ascii_case(name))
}

/// NTFS: a file can be there with its name, size and time while its content is somewhere else, and the kernel gives zeros for it. See `elsewhere` in `usb.c`
fn elsewhere(f: &File, s: &Stat) -> Option<&'static str> {
    const SPARSE: u32 = 0x200;
    const REPARSE: u32 = 0x400;
    const ENCRYPTED: u32 = 0x4000;
    /// Offline, recall on open, recall on data access
    const AWAY: u32 = 0x1000 | 0x4_0000 | 0x40_0000;
    let is = windows_marks(f).filter(|m| m & (REPARSE | ENCRYPTED) != 0)?;
    if s.size > 0 && f.read_at(&mut [0], 0).is_err_and(|e| e.raw_os_error() == Some(libc::EOPNOTSUPP)) {
        return Some(WINDOWS);
    }
    let holes = s.taken < s.size && (is & SPARSE != 0 || s.size - s.taken >= 512);
    (is & REPARSE != 0 && (holes || is & AWAY != 0)).then_some(CLOUD)
}

fn list(d: &Dir, top: bool, t: &mut Talk) -> Do<()> {
    let (mut buf, mut n, mut news) = (vec![0; PORTION], 0, News::new());
    while let Some(v) = d.next(&mut buf)? {
        for (_, _, name) in v {
            // Every ext4 has this one. After a repair, files are in it
            let empty = |n: &[u8]| d.dir(n).and_then(|d| d.next(&mut [0; 1024]).map(|v| v.is_none_or(|v| v.is_empty()))).unwrap_or(false);
            if private(top, b"", name) || (top && name == LOST && empty(name)) {
                continue;
            }
            // The kernel cannot read what it is, or it is a link: the list goes on without it
            let Some(e) = d.stat(name).ok().and_then(|s| entry(name, &s)) else { continue };
            t.say(&Say::Entry(e), None)?;
            n += 1;
            if n == 100 || news.due() {
                t.flush()?;
            }
        }
    }
    Ok(())
}

/// Names everything for a zip. The page asks for the content of each file by itself, and then for the next one
struct Packer<'a> {
    t: &'a mut Talk,
    top: bool,
}

impl Packer<'_> {
    fn file(&mut self, s: &Stat, path: &[u8]) -> Do<()> {
        if let Some(e) = entry(path, s).filter(|e| !e.dir) {
            self.t.say(&Say::Entry(e), None)?;
            self.t.flush()?;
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
                if private(self.top, path, n) {
                } else if is_folder(d, kind, n) {
                    below.push(n)?;
                } else if let Ok(s) = d.stat(n) {
                    self.file(&s, &join(path, n))?;
                }
            }
        }
        Ok(())
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::fs;
    use std::io::Read;
    use std::os::unix::fs::symlink;
    use std::path::PathBuf;

    struct Folder(PathBuf);

    impl Drop for Folder {
        fn drop(&mut self) {
            let _ = fs::remove_dir_all(&self.0);
        }
    }

    impl Folder {
        fn new(name: &str) -> Folder {
            let p = std::env::temp_dir().join(format!("feather-stick-{name}-{}", std::process::id()));
            let _ = fs::remove_dir_all(&p);
            for d in ["stick/DCIM/100", "stick/system volume information", "stick/lost+found", "stick/DCIM/$RECYCLE.BIN"] {
                fs::create_dir_all(p.join(d)).unwrap();
            }
            fs::write(p.join("stick/DCIM/100/a.jpg"), "picture").unwrap();
            fs::write(p.join("stick/DCIM/note.txt"), "note").unwrap();
            fs::write(p.join("secret"), "secret").unwrap();
            symlink("../secret", p.join("stick/link")).unwrap();
            symlink("..", p.join("stick/up")).unwrap();
            Folder(p)
        }

        /// Asks in the same way as `featherd`. The last one is what comes behind the answer
        fn ask(&self, a: &Ask) -> (Vec<Say>, Result<Vec<u8>, String>, Vec<u8>) {
            let (ours, theirs) = UnixStream::pair().unwrap();
            let top = Dir::top(&self.0.join("stick")).unwrap();
            let h = std::thread::spawn(move || answer(&top, &Alive(vec![]), theirs));
            let mut t = Talk::new(ours, Duration::from_secs(5)).unwrap();
            t.ask(a, None).unwrap();
            let mut all = vec![];
            let end = loop {
                match t.said().unwrap() {
                    Say::Yes(b) => break Ok(b),
                    Say::No(m) => break Err(m),
                    s => {
                        assert!(t.file().is_none(), "an open file of a stick has left its process");
                        if a.word == Word::Walk && matches!(&s, Say::Entry(e) if !e.dir) {
                            t.next().unwrap();
                        }
                        all.push(s);
                    }
                }
            };
            let mut rest = vec![];
            t.read_to_end(&mut rest).unwrap();
            h.join().unwrap();
            (all, end, rest)
        }

        fn names(&self, word: Word, path: &str) -> Vec<String> {
            let (all, end, _) = self.ask(&Ask { word, path: path.into(), ..Ask::default() });
            end.unwrap();
            let mut v: Vec<String> = all.iter().filter_map(|s| if let Say::Entry(e) = s { Some(String::from_utf8_lossy(&e.name).into_owned()) } else { None }).collect();
            v.sort();
            v
        }
    }

    #[test]
    fn what_is_on_it() {
        let f = Folder::new("list");
        assert_eq!(f.names(Word::List, ""), ["DCIM"], "neither links nor what computers keep there for themselves");
        assert_eq!(f.names(Word::List, "DCIM"), ["$RECYCLE.BIN", "100", "note.txt"], "deeper it is a folder like any other");
        fs::write(f.0.join("stick/lost+found/#12"), "found").unwrap();
        assert_eq!(f.names(Word::List, ""), ["DCIM", "lost+found"]);
        assert_eq!(f.names(Word::Walk, "DCIM"), ["", "$RECYCLE.BIN", "100", "100/a.jpg", "note.txt"]);
        assert_eq!(f.names(Word::Walk, "DCIM/note.txt"), [""]);
        let (all, _, _) = f.ask(&Ask { word: Word::Count, path: "DCIM".into(), ..Ask::default() });
        assert_eq!(all.last(), Some(&Say::Sum(feather_common::files::Sum { files: 2, folders: 2, bytes: 11 })));
    }

    #[test]
    fn content_from_any_place() {
        let f = Folder::new("read");
        let read = |number, path: &str| f.ask(&Ask { word: Word::Read, number, path: path.into(), ..Ask::default() });
        let (_, mark, all) = read(0, "DCIM/100/a.jpg");
        assert_eq!(all, b"picture");
        assert_eq!(read(3, "DCIM/100/a.jpg").2, b"ture");
        assert_eq!(read(7, "DCIM/100/a.jpg").2, b"");
        assert_eq!(read(u64::MAX, "DCIM/100/a.jpg").2, b"");
        let (one, same, none) = f.ask(&Ask { word: Word::Open, path: "DCIM/100/a.jpg".into(), ..Ask::default() });
        assert_eq!((one.len(), same, none.len()), (1, mark, 0));
        assert_eq!(read(0, "DCIM").1.unwrap_err(), GONE);
    }

    #[test]
    fn no_way_out_and_nothing_to_change() {
        let f = Folder::new("out");
        for path in ["..", "../secret", "link", "up", "up/secret", "/etc/passwd", "DCIM/../../secret", "DCIM//note.txt", "nothing"] {
            for word in [Word::Look, Word::List, Word::Count, Word::Open, Word::Read, Word::Walk] {
                let (all, end, rest) = f.ask(&Ask { word, path: path.into(), ..Ask::default() });
                assert!(end.is_err() && rest.is_empty(), "{word:?} {path}: {all:?}");
            }
        }
        for word in [Word::New, Word::Folder, Word::Rename, Word::Delete, Word::Restore, Word::Finish, Word::Place, Word::Free, Word::Pick, Word::Stick] {
            assert_eq!(f.ask(&Ask { word, path: "DCIM".into(), names: vec![b"x".to_vec()], ..Ask::default() }).1.unwrap_err(), DAMAGED, "{word:?}");
        }
        assert_eq!(f.names(Word::List, "DCIM").len(), 3);
    }

    #[test]
    fn pulled_out() {
        let f = Folder::new("gone");
        let seq = f.0.join("seq");
        fs::write(&seq, "12\n").unwrap();
        let file = File::open(&seq).unwrap();
        let a = Alive(vec![(file, b"12\n".to_vec())]);
        assert!(a.there());
        fs::write(&seq, "13\n").unwrap();
        assert!(!a.there(), "another stick with the same name");
        let (ours, theirs) = UnixStream::pair().unwrap();
        let top = Dir::top(&f.0.join("stick")).unwrap();
        let h = std::thread::spawn(move || answer(&top, &a, theirs));
        let mut t = Talk::new(ours, Duration::from_secs(5)).unwrap();
        t.ask(&Ask { word: Word::List, path: "nothing".into(), ..Ask::default() }, None).unwrap();
        assert_eq!(t.said().unwrap(), Say::No(PULLED.into()));
        h.join().unwrap();
    }
}

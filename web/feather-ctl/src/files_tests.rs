//! The file helper on a real file system, asked in the same way as by `featherd`. As root on ext4 nothing is skipped.

use crate::env::Env;
use crate::files::{answer, is_it, seek_for};
use feather_common::cmd::Cmd;
use feather_common::files::{how, step, Ask, Name, Say, Talk, Word, GONE, TAKEN};
use feather_common::kernel::no_umask;
use std::collections::BTreeSet;
use std::ffi::OsStr;
use std::fs;
use std::io::{Read, Write};
use std::os::unix::ffi::OsStrExt;
use std::os::unix::fs::{symlink, MetadataExt, PermissionsExt};
use std::os::unix::net::UnixStream;
use std::path::PathBuf;
use std::sync::atomic::{AtomicBool, Ordering::Relaxed};
use std::sync::{RwLock, RwLockReadGuard, RwLockWriteGuard};
use std::time::{Duration, Instant, UNIX_EPOCH};

struct Nas(Env, #[allow(dead_code)] Turn);

/// The helper counts what it keeps in mind for the whole program. A test that fills it up must be alone
static TURNS: RwLock<()> = RwLock::new(());

#[allow(dead_code)]
enum Turn {
    Shared(RwLockReadGuard<'static, ()>),
    Alone(RwLockWriteGuard<'static, ()>),
}

impl Drop for Nas {
    fn drop(&mut self) {
        let _ = fs::remove_dir_all(&self.0.root);
    }
}

type Answer = (Vec<Say>, Result<Vec<u8>, String>);

impl Nas {
    fn new(name: &str) -> Nas {
        Nas::with(name, Turn::Shared(TURNS.read().unwrap_or_else(|e| e.into_inner())))
    }

    fn alone(name: &str) -> Nas {
        Nas::with(name, Turn::Alone(TURNS.write().unwrap_or_else(|e| e.into_inner())))
    }

    fn with(name: &str, turn: Turn) -> Nas {
        no_umask();
        let root = std::env::temp_dir().join(format!("feather-files-{name}-{}", std::process::id()));
        let _ = fs::remove_dir_all(&root);
        for d in ["etc/ksmbd", "srv/data/Photos/Recycle bin", "srv/data/Documents", "srv/data/lost+found", "srv/data2"] {
            fs::create_dir_all(root.join(d)).unwrap();
        }
        let conf = "[global]\n\tforce user = feather-files\n[Photos]\n\tpath = /srv/data/Photos\n[Papers]\n\tpath = /srv/data/Documents/\n\
                    [Second]\n\tpath = /srv/data2/Gone\n[Hand]\n\tpath = /etc\n[Up]\n\tpath = /srv/data/../../etc\n[All]\n\tpath = /srv/data\n";
        fs::write(root.join("etc/ksmbd/ksmbd.conf"), conf).unwrap();
        fs::write(root.join("secret"), "secret").unwrap();
        Nas(Env { root }, turn)
    }

    fn at(&self, p: &str) -> PathBuf {
        self.0.root.join("srv/data").join(p)
    }

    fn put(&self, p: &str, text: &str) {
        fs::create_dir_all(self.at(p).parent().unwrap()).unwrap();
        fs::write(self.at(p), text).unwrap();
    }

    fn has(&self, p: &str) -> bool {
        self.at(p).symlink_metadata().is_ok()
    }

    fn text(&self, p: &str) -> String {
        fs::read_to_string(self.at(p)).unwrap_or_else(|e| format!("{p}: {e}"))
    }

    fn start(&self, a: &Ask, file: Option<&fs::File>) -> Talk {
        let (mine, theirs) = UnixStream::pair().unwrap();
        let env = self.0.clone();
        std::thread::spawn(move || answer(&env, theirs));
        // Also on a computer that is very busy with something else
        let mut t = Talk::new(mine, Duration::from_secs(600)).unwrap();
        t.ask(a, file).unwrap();
        t
    }

    fn ask(&self, a: &Ask) -> Answer {
        all(&mut self.start(a, None))
    }

    fn list(&self, share: &str, path: &str) -> Result<BTreeSet<String>, String> {
        let (v, r) = self.ask(&ask(Word::List, share, path));
        r.map(|_| v.iter().map(|s| if let Say::Entry(e) = s { String::from_utf8_lossy(&e.name).into_owned() } else { panic!() }).collect())
    }

    /// Everything below, as the file system has it. Links end with `@`
    fn tree(&self, p: &str) -> Vec<String> {
        fn go(p: &std::path::Path, below: &str, v: &mut Vec<String>) {
            for e in fs::read_dir(p).unwrap().flatten() {
                let n = format!("{below}{}", e.file_name().to_string_lossy());
                let t = e.file_type().unwrap();
                v.push(if t.is_symlink() { n.clone() + "@" } else if t.is_dir() { n.clone() + "/" } else { n.clone() });
                if t.is_dir() {
                    go(&e.path(), &(n + "/"), v);
                }
            }
        }
        let mut v = vec![];
        go(&self.at(p), "", &mut v);
        v.sort();
        v
    }

    fn delete(&self, share: &str, path: &str, names: &[&str], bin: bool) -> Answer {
        // As from a list that is read right now
        let number = if path.starts_with("Recycle bin") { u64::MAX } else { 0 };
        self.ask(&Ask { flag: bin as u8, number, names: names.iter().map(|n| n.as_bytes().to_vec()).collect(), ..ask(Word::Delete, share, path) })
    }

    fn with_name(&self, word: Word, share: &str, path: &str, name: &str) -> Result<String, String> {
        let r = self.ask(&Ask { names: vec![name.into()], ..ask(word, share, path) }).1;
        r.map(|b| String::from_utf8(b).unwrap())
    }

    /// From the bin back to `to`. What was left there is an error, a question begins with `?`
    fn back(&self, now: &str, to: &str, sure: bool) -> Result<(), String> {
        let split = |p: &str| p.rsplit_once('/').map_or((String::new(), p.to_string()), |(a, b)| (a.to_string(), b.to_string()));
        let ((from, name), (home, new)) = (split(now), split(to));
        let names = vec![home.into_bytes(), name.into_bytes(), new.into_bytes(), vec![]];
        let a = self.ask(&Ask { flag: sure as u8, names, ..ask(Word::Restore, "Photos", &from) });
        a.1.clone()?;
        match (question(&a), &left(&a)[..]) {
            (Some(q), _) => Err(format!("?{q}")),
            (None, [(_, why)]) => Err(why.clone()),
            _ => Ok(()),
        }
    }

    fn upload(&self, share: &str, path: &str, data: &[u8], how: u8) -> Result<String, String> {
        let up = path.rsplit_once('/').map_or("", |p| p.0);
        let mut t = self.start(&Ask { number: data.len() as u64, ..ask(Word::New, share, up) }, None);
        all(&mut t).1?;
        let mut f = t.file().unwrap();
        f.write_all(data).unwrap();
        let mut t = self.start(&Ask { flag: how, number: 1_700_000_000, ..ask(Word::Finish, share, path) }, Some(&f));
        all(&mut t).1.map(|b| String::from_utf8(b).unwrap())
    }
}

fn ask(word: Word, share: &str, path: &str) -> Ask {
    Ask { word, share: share.into(), path: path.into(), ..Default::default() }
}

fn all(t: &mut Talk) -> Answer {
    let mut v = vec![];
    loop {
        match t.said().unwrap() {
            Say::Yes(b) => return (v, Ok(b)),
            Say::No(m) => return (v, Err(m)),
            s => v.push(s),
        }
    }
}

fn moved(a: &Answer) -> Vec<(String, String)> {
    let s = |n: &Name| String::from_utf8_lossy(n).into_owned();
    a.0.iter().filter_map(|x| if let Say::Moved(a, b, _) = x { Some((s(a), s(b))) } else { None }).collect()
}

fn left(a: &Answer) -> Vec<(String, String)> {
    a.0.iter().filter_map(|x| if let Say::Left(n, why) = x { Some((String::from_utf8_lossy(n).into_owned(), why.clone())) } else { None }).collect()
}

fn question(a: &Answer) -> Option<String> {
    a.0.iter().find_map(|x| if let Say::Ask(q) = x { Some(q.clone()) } else { None })
}

fn is_root() -> bool {
    // SAFETY: no preconditions.
    let yes = unsafe { libc::getuid() } == 0;
    if !yes {
        println!("SKIPPED: needs root");
    }
    yes
}

#[test]
fn only_what_is_shared() {

    let n = Nas::new("shared");
    n.put("Photos/a.jpg", "abc");
    n.put("Documents/b.txt", "b");
    assert_eq!(n.list("Photos", "").unwrap(), ["a.jpg"].map(String::from).into(), "the recycle bin has a word of its own");
    assert_eq!(n.list("Papers", "").unwrap(), ["b.txt"].map(String::from).into(), "by the name of the share, not of the folder");
    for s in ["Documents", "photos", "global", "", "..", "/srv/data", "Hand", "Up", "All", "Second", "Photos\0"] {
        assert!(n.list(s, "").is_err(), "{s:?}");
    }
    for p in ["..", "../..", "a/../..", "/", "/etc", "./a", "a//b", "a/", "\0", "a.jpg\0", "../Photos/a.jpg", "a.jpg", "a.jpg/..", "nothing", "lost+found"] {
        assert!(n.list("Photos", p).is_err(), "{p:?}");
        for w in [Word::Count, Word::New, Word::Free] {
            assert!(n.ask(&ask(w, "Photos", p)).1.is_err(), "{w:?} {p:?}");
        }
    }
    let long = "x/".repeat(2000);
    for p in ["..", "/etc/passwd", "../../../secret", "a.jpg/../../../secret", "", "x\0", &long, &"x".repeat(300)] {
        for w in [Word::Look, Word::Open, Word::Folder, Word::Rename, Word::Finish] {
            if w != Word::Look || !p.is_empty() {
                let r = n.ask(&Ask { names: vec![b"ok".into()], ..ask(w, "Photos", p) });
                assert!(r.1.is_err(), "{w:?} {p:?}");
            }
        }
        assert!(n.with_name(Word::Rename, "Photos", "a.jpg", p).is_err(), "to {p:?}");
        for names in [["", p, "", ""], ["", "a", p, ""], [p, "a", "", ""]] {
            let names = names.map(|x| x.as_bytes().to_vec()).to_vec();
            assert!(names[1..].iter().all(|x| x == b"a" || x.is_empty()) || n.ask(&Ask { names, ..ask(Word::Restore, "Photos", "Recycle bin") }).1.is_err(), "back {p:?}");
        }
        assert!(n.ask(&Ask { names: vec![b"".into(), b"a".into(), b"".into(), b"".into()], ..ask(Word::Restore, "Photos", p) }).1.is_err(), "from {p:?}");
        assert!(n.delete("Photos", "", &[p], false).1.is_err(), "{p:?}");
        assert!(n.delete("Photos", "", &[p], true).1.is_err(), "{p:?}");
    }
    assert_eq!(n.tree("Photos"), ["Recycle bin/", "a.jpg"]);
    assert_eq!(fs::read_to_string(n.0.root.join("secret")).unwrap(), "secret");
}

#[test]
fn links_do_not_exist_and_are_never_followed() {
    let n = Nas::new("links");
    n.put("Photos/dir/file", "x");
    n.put("Documents/private", "private");
    for (to, at) in [("../../..", "up"), ("/etc", "etc"), ("../Documents/private", "file"), ("dir", "inside"), ("nowhere", "dead")] {
        symlink(to, n.at("Photos").join(at)).unwrap();
    }
    symlink("../../Documents", n.at("Photos/dir/out")).unwrap();
    assert_eq!(n.list("Photos", "").unwrap(), ["dir"].map(String::from).into());
    for p in ["up", "etc", "file", "inside", "inside/file", "dir/out", "dir/out/private", "up/secret", "dead"] {
        for w in [Word::Look, Word::Open, Word::List, Word::Count] {
            assert!(n.ask(&ask(w, "Photos", p)).1.is_err(), "{w:?} {p}");
        }
    }
    assert!(n.back("Recycle bin/../dir", "z", true).is_err());
    // Deleting a folder deletes the links in it, not what they lead to
    n.delete("Photos", "", &["dir", "up", "dead"], false).1.unwrap();
    assert_eq!(n.tree("Photos"), ["Recycle bin/", "etc@", "file@", "inside@"]);
    assert_eq!((n.text("Documents/private").as_str(), n.0.root.join("secret").exists()), ("private", true));
    // A link is not a recycle bin, and nothing is deleted instead
    fs::remove_dir(n.at("Photos/Recycle bin")).unwrap();
    symlink("../Documents", n.at("Photos/Recycle bin")).unwrap();
    n.put("Photos/keep", "x");
    assert_eq!(n.delete("Photos", "", &["keep"], true).1.unwrap_err(), "This folder has no recycle bin.");
    assert!(n.has("Photos/keep") && !n.has("Documents/keep"));
}

/// Somebody changes a folder into a link again and again while the page uses it
#[test]
fn links_that_change_while_we_look() {
    let n = Nas::new("race");
    n.put("Documents/dir/file", "PRIVATE");
    n.put("Photos/real/file", "public");
    symlink("../Documents/dir", n.at("Photos/link")).unwrap();
    let stop = AtomicBool::new(false);
    let (a, b) = (n.at("Photos/real"), n.at("Photos/link"));
    let place = n.at("Photos/dir");
    std::thread::scope(|s| {
        s.spawn(|| {
            while !stop.load(Relaxed) {
                for x in [&a, &b] {
                    let _ = fs::rename(x, &place);
                    let _ = fs::rename(&place, x);
                }
            }
        });
        let (end, mut opened, mut listed) = (Instant::now() + Duration::from_secs(3), 0, 0);
        while Instant::now() < end {
            let mut t = n.start(&ask(Word::Open, "Photos", "dir/file"), None);
            if all(&mut t).1.is_ok() {
                let mut x = String::new();
                t.file().unwrap().read_to_string(&mut x).unwrap();
                assert_eq!(x, "public");
                opened += 1;
            }
            listed += n.list("Photos", "dir").is_ok() as u32;
            let _ = n.ask(&Ask { names: vec![b"dir/made".into()], ..ask(Word::Rename, "Photos", "dir/nothing") });
            let _ = n.ask(&ask(Word::Folder, "Photos", "dir/made"));
            let _ = n.delete("Photos", "dir", &["made"], false);
        }
        stop.store(true, Relaxed);
        println!("opened {opened}, listed {listed}");
        assert!(opened > 0 && listed > 0, "the right folder was never there");
    });
    assert_eq!(n.tree("Documents"), ["dir/", "dir/file"], "nothing was made or deleted there");
}

#[test]
fn names_are_bytes() {
    let n = Nas::new("bytes");
    let odd = [&b"caf\xe9"[..], b"two\nlines", b"<b>x<b>", "x\u{202e}gpj.exe".as_bytes(), b"\xed\xb2\x80", b" ", b"...", b"%41+&=", &[0xff; 255]];
    for o in odd {
        fs::write(n.at("Photos").join(OsStr::from_bytes(o)), "x").unwrap();
    }
    let (v, _) = n.ask(&ask(Word::List, "Photos", ""));
    let got: BTreeSet<Name> = v.iter().filter_map(|s| if let Say::Entry(e) = s { Some(e.name.clone()) } else { None }).collect();
    assert!(odd.iter().all(|o| got.contains(*o)));
    for o in odd {
        let q = Ask { path: o.to_vec(), ..ask(Word::Look, "Photos", "") };
        assert!(matches!(&n.ask(&q).0[..], [Say::Entry(e)] if e.name == o && e.size == 1 && !e.dir));
        n.ask(&Ask { names: vec![o.to_vec()], flag: 1, ..ask(Word::Delete, "Photos", "") }).1.unwrap();
        assert!(!got.contains(&b"Recycle bin/x".to_vec()) && n.ask(&q).0.is_empty(), "it is gone");
        let back = Ask { names: vec![vec![], o.to_vec(), vec![], vec![]], ..ask(Word::Restore, "Photos", "Recycle bin") };
        let r = n.ask(&back);
        assert_eq!((left(&r), question(&r), r.1), (vec![], None, Ok(vec![])));
        assert_eq!(n.ask(&q).0.len(), 1);
    }
}

#[test]
fn makes_and_renames() {
    let n = Nas::new("names");
    n.put("Photos/a.txt", "a");
    n.put("Photos/sub/b.txt", "b");
    n.ask(&ask(Word::Folder, "Photos", "new")).1.unwrap();
    assert_eq!(fs::metadata(n.at("Photos/new")).unwrap().mode() & 0o7777, 0o775);
    for p in ["new", "NEW", "a.txt", "A.TXT"] {
        assert_eq!(n.ask(&ask(Word::Folder, "Photos", p)).1.unwrap_err(), TAKEN, "{p}");
    }
    assert_eq!(n.ask(&ask(Word::Folder, "Photos", "gone/x")).1.unwrap_err(), GONE);
    // The second of two separate disks is missing. Nobody has deleted the folders on it
    assert!(n.ask(&ask(Word::Folder, "Second", "")).1.unwrap_err().contains("not ready yet"));
    for (f, text) in [("etc/feather/data.conf", "uuid=a\nuuid2=b\n"), ("proc/self/mountinfo", "1 2 3 / /srv/data rw\n")] {
        fs::create_dir_all(n.0.root.join(f).parent().unwrap()).unwrap();
        fs::write(n.0.root.join(f), text).unwrap();
    }
    assert!(n.ask(&ask(Word::Folder, "Second", "")).1.unwrap_err().contains("missing or does not work"));
    assert_eq!(n.with_name(Word::Rename, "Photos", "a.txt", "SUB").unwrap_err(), TAKEN);
    assert_eq!(n.with_name(Word::Rename, "Photos", "a.txt", "a.txt").unwrap_err(), TAKEN);
    n.with_name(Word::Rename, "Photos", "a.txt", "A.txt").unwrap();
    n.with_name(Word::Rename, "Photos", "A.txt", "sub/ä.txt").unwrap();
    assert_eq!(n.with_name(Word::Rename, "Photos", "sub/b.txt", "sub/Ä.TXT").unwrap_err(), TAKEN);
    assert!(n.with_name(Word::Rename, "Photos", "sub", "sub/new").is_err(), "into itself");
    for (from, to) in [("Recycle bin", "x"), ("sub", "Recycle bin"), ("sub", "recycle BIN"), ("sub", "lost+found")] {
        assert!(n.with_name(Word::Rename, "Photos", from, to).is_err());
    }
    assert!(n.ask(&ask(Word::Folder, "Papers", "Recycle bin")).1.is_err(), "a bin is switched on in the settings");
    for b in [true, false] {
        assert!(n.delete("Photos", "", &["Recycle bin"], b).1.is_err());
    }
    assert_eq!(n.tree("Photos"), ["Recycle bin/", "new/", "sub/", "sub/b.txt", "sub/ä.txt"]);

    let taken = Ask { names: vec![b"B.txt".into(), b"x".into(), b"b.txt".into(), "Ä.txt".into()], ..ask(Word::Taken, "Photos", "sub") };
    let got = |a: &Ask| n.ask(a).0.into_iter().filter_map(|s| if let Say::Entry(e) = s { Some((e.name, e.dir)) } else { None }).collect::<BTreeSet<_>>();
    assert_eq!(got(&taken), [(b"B.txt".to_vec(), false), (b"b.txt".to_vec(), false), ("Ä.txt".into(), false)].into());
    assert_eq!(got(&Ask { names: vec![b"Sub".into(), b"x".into()], ..ask(Word::Taken, "Photos", "") }), [(b"Sub".to_vec(), true)].into());
}

/// The same layout as `kernel/patches/shares/0012` makes
#[test]
fn into_the_bin_and_back() {
    let n = Nas::new("bin");
    n.put("Photos/2024/Norway/a.jpg", "1");
    fs::set_permissions(n.at("Photos/2024"), fs::Permissions::from_mode(0o750)).unwrap();
    let r = n.delete("Photos", "2024/Norway", &["a.jpg"], true);
    assert_eq!((r.1.clone(), moved(&r)), (Ok(vec![]), vec![("Recycle bin/2024/Norway/a.jpg".into(), "2024/Norway/a.jpg".into())]));
    assert_eq!(fs::metadata(n.at("Photos/Recycle bin/2024")).unwrap().mode() & 0o7777, 0o750, "open to the same people");
    assert!(n.has("Photos/2024/Norway"));

    // The same name again, also in other letters
    for (name, there) in [("a.jpg", "a (2).jpg"), ("A.jpg", "A (3).jpg"), ("a.JPG", "a (4).JPG")] {
        n.put(&format!("Photos/2024/Norway/{name}"), name);
        let r = n.delete("Photos", "2024/Norway", &[name], true);
        assert_eq!(moved(&r)[0].0, format!("Recycle bin/2024/Norway/{there}"));
    }
    // A whole folder: what is there already stays, the rest comes to it
    n.put("Photos/2024/Norway/a.jpg", "5");
    n.put("Photos/2024/Norway/deep/er/b.jpg", "6");
    n.put("Photos/2024/Norway/Empty/x", "");
    fs::remove_file(n.at("Photos/2024/Norway/Empty/x")).unwrap();
    let r = n.delete("Photos", "", &["2024"], true);
    assert_eq!((r.1.clone(), left(&r)), (Ok(vec![]), vec![]));
    let bin = ["2024/", "2024/Norway/", "2024/Norway/A (3).jpg", "2024/Norway/Empty/", "2024/Norway/a (2).jpg", "2024/Norway/a (4).JPG", "2024/Norway/a (5).jpg", "2024/Norway/a.jpg", "2024/Norway/deep/", "2024/Norway/deep/er/", "2024/Norway/deep/er/b.jpg"];
    assert_eq!(n.tree("Photos/Recycle bin"), bin);
    assert_eq!(n.tree("Photos").len(), bin.len() + 1);
    let mut m = moved(&r);
    m.sort();
    assert_eq!(m.len(), 3, "folders that were not there are moved in one piece: {m:?}");

    // Undo, in the other direction
    for (now, before) in m.iter().rev() {
        n.back(now, before, false).unwrap();
    }
    assert_eq!(n.tree("Photos/2024"), ["Norway/", "Norway/Empty/", "Norway/a.jpg", "Norway/deep/", "Norway/deep/er/", "Norway/deep/er/b.jpg"]);
    assert_eq!(n.text("Photos/2024/Norway/a.jpg"), "5");
    // Back to a name that is taken again
    n.back("Recycle bin/2024/Norway/a.jpg", "2024/Norway/a.jpg", false).unwrap();
    assert!(n.has("Photos/2024/Norway/a (2).jpg"));
    // A folder of the bin back into the one that is still there, and nothing empty is left behind
    n.back("Recycle bin/2024/Norway", "2024/Norway", false).unwrap();
    assert_eq!(n.tree("Photos/Recycle bin"), [""; 0]);
    assert_eq!(n.tree("Photos/2024").len(), 10);

    // In the bin everything is for good
    n.delete("Photos", "", &["2024"], true).1.unwrap();
    n.delete("Photos", "Recycle bin/2024", &["Norway"], true).1.unwrap();
    assert_eq!(n.tree("Photos"), ["Recycle bin/"], "and leaves no empty folder");
    assert!(n.back("2024", "x", true).is_err() && n.back("Recycle bin/2024", "Recycle bin/x", true).is_err());

    // Without a bin, nothing is deleted by mistake
    n.put("Documents/a", "a");
    assert_eq!(n.delete("Papers", "", &["a"], true).1.unwrap_err(), "This folder has no recycle bin.");
    assert!(n.has("Documents/a"));
}

/// What the page shows of the bin: a folder that is not in the share any more is one thing, otherwise each file is
#[test]
fn what_was_deleted() {
    let n = Nas::new("deleted");
    let seen = |share: &str| -> Vec<(bool, String, u64, i64)> {
        let (v, r) = n.ask(&ask(Word::Deleted, share, ""));
        r.unwrap();
        let mut v: Vec<_> = v.into_iter().filter_map(|s| if let Say::Entry(e) = s { Some((e.dir, String::from_utf8(e.name).unwrap(), e.size, e.time)) } else { None }).collect();
        v.sort();
        v
    };
    let short = |v: Vec<(bool, String, u64, i64)>| v.into_iter().map(|x| (x.0, x.1, x.2)).collect::<Vec<_>>();
    let now = || feather_common::util::now() as i64;
    let old = |p: &str| {
        let t = std::time::UNIX_EPOCH + Duration::from_secs(1_000_000_000);
        fs::File::open(n.at(p)).unwrap().set_modified(t).unwrap();
    };
    assert!(seen("Photos").is_empty());
    let start = now();
    for f in ["a.jpg", "2024/Norway/b.jpg", "2024/Norway/c.jpg", "Trip/x/1", "Trip/2", "Gone/3", "Gone/sub/4"] {
        n.put(&format!("Photos/{f}"), "12345");
        old(&format!("Photos/{f}"));
    }
    n.delete("Photos", "", &["a.jpg"], true).1.unwrap();
    n.delete("Photos", "2024/Norway", &["b.jpg"], true).1.unwrap();
    // As one piece
    n.delete("Photos", "", &["Trip"], true).1.unwrap();
    // As Explorer does it: each file, and then the empty folders for good
    n.delete("Photos", "Gone", &["3"], true).1.unwrap();
    n.delete("Photos", "Gone/sub", &["4"], true).1.unwrap();
    n.delete("Photos", "", &["Gone"], false).1.unwrap();
    let all = seen("Photos");
    assert!(all.iter().all(|x| x.3 >= start && x.3 <= now()), "when it was deleted, not when it was made: {all:?}");
    let file = |p: &str| (false, p.to_string(), 5);
    let folder = |p: &str| (true, p.to_string(), 10);
    assert_eq!(short(all), [file("2024/Norway/b.jpg"), file("a.jpg"), folder("Gone"), folder("Trip")]);

    // Somebody makes a folder with this name again. Now there are two different things in the bin
    fs::create_dir(n.at("Photos/Trip")).unwrap();
    let all = seen("Photos");
    assert!(all.iter().all(|x| x.3 >= start), "{all:?}");
    assert_eq!(short(all), [file("2024/Norway/b.jpg"), file("Trip/2"), file("a.jpg"), folder("Gone"), (true, "Trip/x".into(), 5)]);
    // An empty one, a file where the folder was, a link, and names that are no text
    fs::create_dir(n.at("Photos/Recycle bin/Empty")).unwrap();
    fs::remove_dir(n.at("Photos/Trip")).unwrap();
    n.put("Photos/Trip", "a file");
    symlink("/etc", n.at("Photos/Recycle bin/link")).unwrap();
    fs::write(n.at("Photos/Recycle bin").join(OsStr::from_bytes(b"caf\xe9")), "").unwrap();
    let (v, r) = n.ask(&ask(Word::Deleted, "Photos", ""));
    assert!(r.is_ok());
    let names: BTreeSet<Name> = v.iter().filter_map(|s| if let Say::Entry(e) = s { Some(e.name.clone()) } else { None }).collect();
    assert_eq!(names, ["2024/Norway/b.jpg", "a.jpg", "Empty", "Gone", "Trip"].iter().map(|s| s.as_bytes().to_vec()).chain([b"caf\xe9".to_vec()]).collect());

    // No bin, or something else with this name
    assert!(seen("Papers").is_empty());
    symlink("/etc", n.at("Documents/Recycle bin")).unwrap();
    assert!(seen("Papers").is_empty());
    assert!(n.ask(&ask(Word::Deleted, "Nothing", "")).1.is_err());
}

/// A deep folder that was moved into another deep one, and then deleted. Its path is longer than the kernel takes
#[test]
fn a_very_deep_folder_among_what_was_deleted() {
    use feather_common::kernel::Dir;
    let n = Nas::new("deep");
    let deep = "d".repeat(200);
    let mut at = Dir::top(&n.at("Photos/Recycle bin")).unwrap();
    for _ in 0..30 {
        at.mkdir(deep.as_bytes(), 0o775).unwrap();
        at = at.dir(deep.as_bytes()).unwrap();
    }
    drop(at);
    for f in ["a", "m/a", "z/a"] {
        n.put(&format!("Photos/Recycle bin/{f}"), "a");
    }
    let (v, r) = n.ask(&ask(Word::Deleted, "Photos", ""));
    let names: BTreeSet<String> = v.iter().filter_map(|s| if let Say::Entry(e) = s { Some(String::from_utf8_lossy(&e.name).into_owned()) } else { None }).collect();
    assert_eq!((r, names), (Ok(vec![]), ["a", "m", "z", &deep].map(String::from).into()));
}

/// The same name in other letters is a folder like any other. Beside a recycle bin, nothing new can get it
#[test]
fn a_folder_that_only_looks_like_the_bin() {
    let n = Nas::new("looks");
    n.put("Photos/recycle bin/a", "a");
    n.put("Photos/x", "x");
    assert!(n.list("Photos", "").unwrap().contains("recycle bin") && n.list("Photos", "recycle bin").unwrap().contains("a"));
    for (from, to) in [("x", "recycle BIN"), ("Recycle bin", "y"), ("recycle bin", "Recycle bin")] {
        assert!(n.with_name(Word::Rename, "Photos", from, to).is_err(), "{from} to {to}");
    }
    assert!(n.ask(&ask(Word::Folder, "Photos", "RECYCLE bin")).1.is_err());
    n.upload("Photos", "recycle bin/b", b"b", how::NEW).unwrap();
    n.with_name(Word::Rename, "Photos", "recycle bin", "Old things").unwrap();
    assert_eq!((n.text("Photos/Old things/a"), n.text("Photos/Old things/b")), ("a".into(), "b".into()));
    fs::rename(n.at("Photos/Old things"), n.at("Photos/RECYCLE BIN")).unwrap();
    n.delete("Photos", "", &["RECYCLE BIN"], true).1.unwrap();
    assert_eq!(n.tree("Photos/Recycle bin"), ["RECYCLE BIN/", "RECYCLE BIN/a", "RECYCLE BIN/b"]);
    n.back("Recycle bin/RECYCLE BIN", "RECYCLE BIN", false).unwrap();
    assert!(n.has("Photos/RECYCLE BIN/a") && n.has("Photos/Recycle bin"));
}

/// Who it was: noted at the moment of the deletion, gone when it is back, and never a guess
#[test]
fn who_has_deleted_it() {
    use crate::marks::{self, Mark};
    if !is_root() {
        return;
    }
    let n = Nas::new("who");
    let dir = |p: &str| fs::File::open(n.at(p)).unwrap();
    let mark = |p: &str| marks::get(&dir(p.rsplit_once('/').unwrap().0), p.rsplit_once('/').unwrap().1.as_bytes());
    let del = |path: &str, names: &[&str], who: u64| {
        let r = n.ask(&Ask { flag: 1, number: who, names: names.iter().map(|n| n.as_bytes().to_vec()).collect(), ..ask(Word::Delete, "Photos", path) });
        assert!(r.1.is_ok() && left(&r).is_empty(), "{r:?}");
    };
    let seen = || -> Vec<(String, u32, i64)> {
        let (v, r) = n.ask(&ask(Word::Deleted, "Photos", ""));
        r.unwrap();
        let mut v: Vec<_> = v.into_iter().filter_map(|s| if let Say::Entry(e) = s { Some((String::from_utf8(e.name).unwrap(), e.who, e.time)) } else { None }).collect();
        v.sort();
        v
    };
    let who = || seen().into_iter().map(|x| (x.0, x.1)).collect::<Vec<_>>();
    let is = |v: &[(&str, u32)]| v.iter().map(|(n, w)| (n.to_string(), *w)).collect::<Vec<_>>();
    for f in ["a", "b", "Trip/1", "Trip/in/2", "Both/1", "Both/2", "plain"] {
        n.put(&format!("Photos/{f}"), "x");
    }
    del("", &["a"], 7);
    del("", &["b", "Trip"], 8);
    // As the file server does it when a folder goes file by file
    del("Both", &["1"], 7);
    del("Both", &["2"], 8);
    fs::remove_dir(n.at("Photos/Both")).unwrap();
    del("", &["plain"], 0);
    assert_eq!(who(), is(&[("Both", 0), ("Trip", 8), ("a", 7), ("b", 8), ("plain", 0)]), "two people: nobody is named");
    // Something else comes into the place of Trip later, without a mark or from somebody else
    n.put("Photos/Trip/3", "x");
    n.put("Photos/Trip/4", "x");
    del("Trip", &["3"], 9);
    std::thread::sleep(Duration::from_millis(1100));
    fs::rename(n.at("Photos/Trip/4"), n.at("Photos/Recycle bin/Trip/4")).unwrap();
    assert_eq!(who(), is(&[("Both", 0), ("Trip/1", 8), ("Trip/3", 9), ("Trip/4", 0), ("Trip/in", 8), ("a", 7), ("b", 8), ("plain", 0)]));

    // Back: no mark is left, on files and on folders
    n.back("Recycle bin/a", "a", false).unwrap();
    n.back("Recycle bin/Trip/in", "Trip/in", false).unwrap();
    assert_eq!((mark("Photos/a"), mark("Photos/Trip/in")), (None, None));
    // What was deleted one by one before, and comes back with its folder
    n.put("Photos/Again/deep/1", "x");
    del("Again/deep", &["1"], 7);
    fs::remove_dir_all(n.at("Photos/Again")).unwrap();
    assert!(mark("Photos/Recycle bin/Again/deep/1").is_some());
    n.back("Recycle bin/Again", "Again", false).unwrap();
    assert_eq!(mark("Photos/Again/deep/1"), None);
    // A file that is replaced by an upload
    let mut t = n.start(&ask(Word::New, "Photos", ""), None);
    all(&mut t).1.unwrap();
    let f = t.file().unwrap();
    let r = all(&mut n.start(&Ask { flag: how::REPLACE, number: 1_700_000_000, names: vec![vec![], b"9".to_vec()], ..ask(Word::Finish, "Photos", "a") }, Some(&f)));
    assert!(r.1.is_ok(), "{r:?}");
    assert_eq!((mark("Photos/a"), mark("Photos/Recycle bin/a").map(|m| m.who)), (None, Some(9)));

    // An older version has taken it out and has deleted it again: the mark is from another day
    let now = marks::seconds();
    marks::set(&dir("Photos/Recycle bin"), b"b", Some(Mark { who: 8, day: now - 9 * 86400, at: now - 9 * 86400 })).unwrap();
    assert!(seen().iter().any(|x| x.0 == "b" && x.1 == 0 && x.2 >= i64::from(now)), "{:?}", seen());
    // While the clock was wrong: who it was is right, the day is not known
    marks::set(&dir("Photos/Recycle bin"), b"b", Some(Mark { who: 8, day: 1000, at: now })).unwrap();
    assert!(seen().contains(&("b".into(), 8, 0)), "{:?}", seen());
    // Two names: nobody can say for which one the mark is
    n.put("Photos/one", "x");
    fs::hard_link(n.at("Photos/one"), n.at("Photos/two")).unwrap();
    del("", &["one"], 7);
    assert_eq!((mark("Photos/two"), mark("Photos/Recycle bin/one")), (None, None));
}

/// A folder in one piece: the first tidying gives all that is in it new times. The person and the day stay
#[test]
fn the_tidying_keeps_who_and_when() {
    use crate::marks::{self, Mark};
    if !is_root() {
        return;
    }
    let n = Nas::new("spread");
    let bin = |p: &str| n.at(&format!("Photos/Recycle bin/{p}"));
    let seen = |p: &str| {
        let (v, _) = n.ask(&ask(Word::Deleted, "Photos", ""));
        v.iter().find_map(|s| if let Say::Entry(e) = s { (e.name == p.as_bytes()).then_some((e.who, e.time)) } else { None })
    };
    for f in ["1", "in/2", "in/deep/3"] {
        n.put(&format!("Photos/Trip/{f}"), "x");
    }
    n.ask(&Ask { flag: 1, number: 7, names: vec![b"Trip".to_vec()], ..ask(Word::Delete, "Photos", "") }).1.unwrap();
    // Three days ago. The clock cannot be set here, so the mark says it
    let now = marks::seconds();
    let day = now - 3 * 86400;
    let set = |at| marks::set(&fs::File::open(bin("")).unwrap(), b"Trip", Some(Mark { who: 7, day, at })).unwrap();
    set(now);
    // Files in it are older than that
    let _ = fs::create_dir(n.at("Photos/Trip"));
    let tidy = || crate::ops::empty(&bin(""), Some(u64::from(now) - 30 * 86400), 100, &mut crate::ops::Emptied { account: 0, ..Default::default() }).unwrap();
    tidy();
    for f in ["1", "in/2", "in/deep/3"] {
        let (up, name) = f.rsplit_once('/').unwrap_or(("", f));
        let m = marks::get(&fs::File::open(bin(&format!("Trip/{up}"))).unwrap(), name.as_bytes());
        // They were made after this day here, so nobody may say that they were in the folder at that time
        assert_eq!(m.map(|m| m.who), Some(0), "{f}: {m:?}");
    }
    // The same with files that were there before
    n.put("Photos/Old/in/1", "x");
    n.ask(&Ask { flag: 1, number: 7, names: vec![b"Old".to_vec()], ..ask(Word::Delete, "Photos", "") }).1.unwrap();
    std::thread::sleep(Duration::from_millis(1100));
    tidy();
    let m = marks::get(&fs::File::open(bin("Old/in")).unwrap(), b"1").unwrap();
    assert!(m.who == 7 && i64::from(m.day) >= i64::from(now) && m.at > m.day, "{m:?}");
    assert_eq!(seen("Old"), Some((7, i64::from(m.day))));
    // Only once
    let before = fs::metadata(bin("Old/in/1")).unwrap().ctime_nsec();
    tidy();
    assert_eq!(fs::metadata(bin("Old/in/1")).unwrap().ctime_nsec(), before);
    // Many files need longer than a second, so the folder around them gets its note later than they do. That is no news about them
    n.put("Photos/Place/1", "x");
    n.ask(&Ask { flag: 1, number: 7, names: vec![b"1".to_vec()], ..ask(Word::Delete, "Photos", "Place") }).1.unwrap();
    tidy();
    let day = seen("Place/1").unwrap();
    assert_eq!(day.0, 7);
    let f = fs::File::open(bin("Place")).unwrap();
    marks::set(&f, b"", Some(Mark { who: 0, day: 0, at: marks::seconds() + 2 })).unwrap();
    assert_eq!(seen("Place/1"), Some(day));
    // A link and an empty folder wait as long as files do
    n.put("Photos/Mixed/1", "x");
    fs::create_dir(n.at("Photos/Mixed/empty")).unwrap();
    std::os::unix::fs::symlink("1", n.at("Photos/Mixed/link")).unwrap();
    n.ask(&Ask { flag: 1, number: 7, names: vec![b"Mixed".to_vec()], ..ask(Word::Delete, "Photos", "") }).1.unwrap();
    // One with rules of its own as well
    fs::create_dir(bin("Ruled")).unwrap();
    std::os::unix::fs::chown(bin("Ruled"), Some(1234), None).unwrap();
    for _ in 0..2 {
        tidy();
        assert!(bin("Mixed/empty").is_dir() && fs::symlink_metadata(bin("Mixed/link")).is_ok() && bin("Ruled").is_dir());
    }
    crate::ops::empty(&bin(""), Some(u64::from(marks::seconds()) + 9), 100, &mut crate::ops::Emptied { account: 0, ..Default::default() }).unwrap();
    assert!(!bin("Mixed").exists() && !bin("Ruled").exists(), "and then they go");
    // Something is put into a folder before the first tidying: what was in it still waits its 30 days
    n.put("Photos/New/1", "x");
    n.ask(&Ask { flag: 1, number: 7, names: vec![b"New".to_vec()], ..ask(Word::Delete, "Photos", "") }).1.unwrap();
    n.put("Photos/New/2", "x");
    n.ask(&Ask { flag: 1, number: 8, names: vec![b"2".to_vec()], ..ask(Word::Delete, "Photos", "New") }).1.unwrap();
    let ctime = fs::metadata(bin("New/1")).unwrap();
    std::thread::sleep(Duration::from_millis(1100));
    tidy();
    assert!(fs::metadata(bin("New/1")).unwrap().ctime() > ctime.ctime(), "its time counts from now on");
    fs::create_dir_all(n.at("Photos/New")).unwrap();
    assert_eq!((seen("New/1").unwrap().0, seen("New/2").unwrap().0), (7, 8));
}

/// Somebody deletes from a list that is not new any more
#[test]
fn only_what_was_in_the_list_goes() {
    let n = Nas::new("seen");
    let bin = |p: &str| n.at(&format!("Photos/Recycle bin/{p}"));
    let bin_it = |f: &str| {
        n.put(&format!("Photos/{f}"), "x");
        n.delete("Photos", "", &[f.split('/').next().unwrap()], true).1.unwrap();
    };
    let gone = |names: &[&str], seen| {
        let names = names.iter().map(|n| n.as_bytes().to_vec()).collect();
        let (all, r) = n.ask(&Ask { number: seen, names, ..ask(Word::Delete, "Photos", "Recycle bin") });
        r.unwrap();
        all.iter().filter(|s| matches!(s, Say::Left(_, why) if why.contains("since this list was read"))).count()
    };
    let now = || feather_common::util::now_nanos() / 1_000_000;
    let wait = || std::thread::sleep(Duration::from_millis(50));
    ["Trip/a", "Whole/a", "Deep/in/a", "file", "Same/in/a"].iter().for_each(|f| bin_it(f));
    wait();
    let seen = now();
    wait();
    // One more in the place of an old one, a whole folder with old files in another one, and one deep below
    fs::write(bin("Trip/new"), "x").unwrap();
    n.put("Photos/late/old", "x");
    fs::rename(n.at("Photos/late"), bin("Whole/late")).unwrap();
    fs::write(bin("Deep/in/new"), "x").unwrap();
    fs::remove_file(bin("file")).unwrap();
    fs::write(bin("file"), "another one").unwrap();
    assert_eq!(gone(&["Trip", "Whole", "Deep", "file", "Same"], seen), 4);
    for f in ["Trip/new", "Whole/late/old", "Deep/in/new", "file"] {
        assert!(bin(f).exists(), "{f}");
    }
    assert!(!bin("Same").exists(), "nothing has happened to this one");
    // The new list has all of it
    wait();
    // Nothing goes without the time of a list
    assert!(n.ask(&Ask { names: vec![b"Trip".to_vec()], ..ask(Word::Delete, "Photos", "Recycle bin") }).1.unwrap_err().contains("since this list was read"));
    assert!(bin("Trip/new").exists());
    assert_eq!(gone(&["Trip", "Whole", "Deep", "file"], now()), 0);
    // The disk writes down the time of the last tick, which may be before the list
    for i in 0..30 {
        let seen = now();
        fs::write(bin("tick"), "x").unwrap();
        assert_eq!(gone(&["tick"], seen), 1, "{i}");
        fs::remove_file(bin("tick")).unwrap();
    }
    // `A/b` is in the list. Then `A` goes back and is deleted again as a whole, so nothing in it has a new time. Also if something else in
    // it is deleted after that: then the note tells
    let from_a = |f: &str, seen| n.ask(&Ask { number: seen, names: vec![f.as_bytes().to_vec()], ..ask(Word::Delete, "Photos", "Recycle bin/A") }).1;
    for noted in [false, true] {
        fs::create_dir_all(bin("A")).unwrap();
        ["a", "b", "c"].iter().for_each(|f| fs::write(bin(&format!("A/{f}")), "x").unwrap());
        wait();
        let seen = now();
        wait();
        fs::rename(bin("A"), n.at("Photos/A")).unwrap();
        if noted {
            if !is_root() {
                break;
            }
            n.delete("Photos", "", &["A"], true).1.unwrap();
            fs::remove_file(bin("A/c")).unwrap();
        } else {
            fs::rename(n.at("Photos/A"), bin("A")).unwrap();
        }
        assert!(from_a("a", seen).is_err() && bin("A/a").exists(), "noted: {noted}");
        // One after the other from the same list, while the new one is on its way. The note has whole seconds, and in the one in which `A`
        // was deleted it is unsure what came first
        std::thread::sleep(Duration::from_millis(if noted { 1100 } else { 50 }));
        let seen = now();
        wait();
        from_a("a", seen).unwrap();
        from_a("b", seen).unwrap();
        assert!(!bin("A/a").exists() && !bin("A/b").exists());
        let _ = fs::remove_dir_all(bin("A"));
    }
    assert_eq!(n.tree("Photos/Recycle bin"), [""; 0]);
}

/// A file must not become visible to more people because it was deleted
#[test]
fn the_bin_keeps_private_things_private() {
    let n = Nas::new("private");
    n.put("Photos/Private/a", "a");
    fs::set_permissions(n.at("Photos/Private"), fs::Permissions::from_mode(0o700)).unwrap();
    // Somebody has put an open folder with this name there before
    fs::create_dir(n.at("Photos/Recycle bin/Private")).unwrap();
    fs::set_permissions(n.at("Photos/Recycle bin/Private"), fs::Permissions::from_mode(0o777)).unwrap();
    let r = n.delete("Photos", "Private", &["a"], true);
    assert_eq!(moved(&r)[0].0, "Recycle bin/Private (2)/a");
    assert_eq!(fs::metadata(n.at("Photos/Recycle bin/Private (2)")).unwrap().mode() & 0o777, 0o700);
    // As a whole it takes its rights along
    n.put("Photos/Private/b", "b");
    n.delete("Photos", "", &["Private"], true).1.unwrap();
    assert_eq!(n.tree("Photos/Recycle bin"), ["Private (2)/", "Private (2)/a", "Private (2)/b", "Private/"]);

    if !is_root() {
        return;
    }
    // Rules of its own: the folder belongs to somebody else. Root makes the same one in the bin, see `prepare_bin`
    n.put("Photos/Rules/a", "a");
    let give = |p: &str, uid| std::os::unix::fs::chown(n.at(p), Some(uid), None).unwrap();
    let owner = |p: &str| fs::metadata(n.at(p)).unwrap().uid();
    give("Photos/Rules", 1234);
    crate::files::prepare_bin(&n.0, "Photos", "Rules").unwrap();
    n.delete("Photos", "Rules", &["a"], true).1.unwrap();
    assert_eq!((owner("Photos/Recycle bin/Rules"), n.text("Photos/Recycle bin/Rules/a").as_str()), (1234, "a"));
    let steps = n.ask(&ask(Word::Steps, "Photos", "Rules/a")).1;
    assert!(steps.is_err(), "it is not there any more");
    n.back("Recycle bin/Rules/a", "Rules/a", false).unwrap();
    let steps = n.ask(&ask(Word::Steps, "Photos", "Rules/a")).0;
    assert!(matches!(&steps[..], [Say::Step(a), Say::Step(b)] if a.uid == 0 && b.uid == 1234), "{steps:?}");

    // Back to a place that is open to other people now: only after a question
    let rules_changed: [&dyn Fn(); 3] = [&|| give("Photos/Rules", 0), &|| give("Photos/Rules", 4321), &|| fs::remove_dir(n.at("Photos/Rules")).unwrap()];
    for change in rules_changed {
        let _ = fs::create_dir(n.at("Photos/Rules"));
        give("Photos/Rules", 1234);
        n.put("Photos/Rules/a", "a");
        n.delete("Photos", "Rules", &["a"], true).1.unwrap();
        change();
        assert!(n.back("Recycle bin/Rules/a", "Rules/a", false).unwrap_err().starts_with("?This comes from a folder with rules"));
        assert!(n.has("Photos/Recycle bin/Rules/a") && !n.has("Photos/Rules/a"));
        n.back("Recycle bin/Rules/a", "Rules/a", true).unwrap();
        assert!(n.has("Photos/Rules/a"));
        fs::remove_file(n.at("Photos/Rules/a")).unwrap();
    }
    // As a whole it takes its rules along. But not if there is another one now that would swallow it
    give("Photos/Rules", 1234);
    n.put("Photos/Rules/a", "a");
    n.delete("Photos", "", &["Rules"], true).1.unwrap();
    n.back("Recycle bin/Rules", "Rules", false).unwrap();
    assert_eq!(owner("Photos/Rules"), 1234);
    n.delete("Photos", "", &["Rules"], true).1.unwrap();
    n.put("Photos/Rules/b", "b");
    assert!(n.back("Recycle bin/Rules", "Rules", false).unwrap_err().starts_with('?'));
    assert_eq!(n.tree("Photos/Rules"), ["b"]);
    n.back("Recycle bin/Rules", "Rules", true).unwrap();
    assert_eq!(n.tree("Photos/Rules"), ["a", "b"]);
}

/// `Own` has other rules than before, so its place in the bin is `Own (2)`. That is not the place of a real `Own (2)`
#[test]
fn a_number_from_the_bin_goes_away_again() {
    if !is_root() {
        return;
    }
    let n = Nas::new("number");
    let give = |p: &str, uid| std::os::unix::fs::chown(n.at(p), Some(uid), None).unwrap();
    let delete = |dir: &str, f: &str, uid| {
        n.put(&format!("Photos/{dir}/{f}"), f);
        give(&format!("Photos/{dir}"), uid);
        crate::files::prepare_bin(&n.0, "Photos", dir).unwrap();
        n.delete("Photos", dir, &[f], true).1.unwrap();
    };
    let list = || {
        let (v, r) = n.ask(&ask(Word::Deleted, "Photos", ""));
        r.unwrap();
        let text = |b: &[u8]| String::from_utf8_lossy(b).into_owned();
        let mut v: Vec<_> = v.iter().filter_map(|s| if let Say::Entry(e) = s { Some((text(&e.name), text(&e.home))) } else { None }).collect();
        v.sort();
        v
    };
    let home = |path: &str, name: &str| {
        let (v, r) = n.ask(&Ask { names: vec![name.into()], ..ask(Word::Home, "Photos", path) });
        r.unwrap();
        let v: Vec<_> = v.iter().filter_map(|s| if let Say::Entry(e) = s { Some((e.dir, String::from_utf8_lossy(&e.name).into_owned())) } else { None }).collect();
        (v[0].1.clone(), v[1].1.clone(), !v[0].0)
    };
    let own = |a: &str, b: &str, certain| (a.to_string(), b.to_string(), certain);
    delete("Own", "a", 1234);
    delete("Own", "b", 0);
    delete("Own (2)", "c", 0);
    delete("Own", "d", 0);
    assert_eq!(n.tree("Photos/Recycle bin").into_iter().filter(|p| !p.ends_with('/')).collect::<Vec<_>>(), ["Own (2) (2)/c", "Own (2)/b", "Own (2)/d", "Own/a"]);
    let row = |a: &str, b: &str| (a.to_string(), b.to_string());
    assert_eq!(list(), [row("Own (2) (2)/c", "Own (2)/c"), row("Own (2)/b", "Own/b"), row("Own (2)/d", "Own/d"), row("Own/a", "")]);
    assert_eq!(home("Recycle bin/Own (2)", "b"), own("Own", "b", true));
    assert_eq!(home("Recycle bin/Own (2) (2)", "c"), own("Own (2)", "c", true));
    // Without the note, as from an older version
    let bin = feather_common::kernel::Dir::top(&n.at("Photos/Recycle bin")).unwrap();
    crate::marks::number(&bin, b"Own (2)", false);
    assert_eq!(home("Recycle bin/Own (2)", "b"), own("Own (2)", "b", true), "there is a folder with this name");
    fs::remove_dir(n.at("Photos/Own (2)")).unwrap();
    assert_eq!(home("Recycle bin/Own (2)", "b"), own("Own (2)", "b", false), "nobody knows it");
    assert_eq!(home("Recycle bin", "Own (2)"), own("", "Own (2)", false));
    // A name with a number that nothing else has
    n.put("Photos/Copy (2)/x", "x");
    n.delete("Photos", "", &["Copy (2)"], true).1.unwrap();
    assert_eq!(home("Recycle bin", "Copy (2)"), own("", "Copy (2)", true));

    // Whole folders. The note goes along, and is gone when the folder is back
    let n = Nas::new("number2");
    let give = |p: &str, uid| std::os::unix::fs::chown(n.at(p), Some(uid), None).unwrap();
    n.put("Photos/Trip/1", "1");
    give("Photos/Trip", 1234);
    n.delete("Photos", "", &["Trip"], true).1.unwrap();
    n.put("Photos/Trip/2", "2");
    n.delete("Photos", "", &["Trip"], true).1.unwrap();
    let bin = feather_common::kernel::Dir::top(&n.at("Photos/Recycle bin")).unwrap();
    assert_eq!((crate::marks::is_numbered(&bin, b"Trip"), crate::marks::is_numbered(&bin, b"Trip (2)")), (Some(false), Some(true)));
    n.back("Recycle bin/Trip (2)", "Trip", false).unwrap();
    let top = feather_common::kernel::Dir::top(&n.at("Photos")).unwrap();
    assert_eq!((n.text("Photos/Trip/2").as_str(), crate::marks::is_numbered(&top, b"Trip")), ("2", Some(false)));
    // The folder around two of them is gone, so it comes back as a whole, and they are one again
    let n = Nas::new("number3");
    let bin_it = |f: &str, mode| {
        n.put(&format!("Photos/Around/Own/{f}"), f);
        fs::set_permissions(n.at("Photos/Around/Own"), fs::Permissions::from_mode(mode)).unwrap();
        n.delete("Photos", "Around/Own", &[f], true).1.unwrap();
    };
    bin_it("a", 0o775);
    bin_it("b", 0o770);
    fs::remove_dir_all(n.at("Photos/Around")).unwrap();
    assert!(n.has("Photos/Recycle bin/Around/Own (2)/b"));
    n.back("Recycle bin/Around", "Around", false).unwrap();
    assert_eq!(n.tree("Photos/Around"), ["Own/", "Own/a", "Own/b"]);
}

/// Somebody has once decided who may use a folder. The page has to know it before that is gone
#[test]
fn finds_rules_inside() {
    let n = Nas::new("ask");
    if !is_root() {
        return;
    }
    let own = |p: &str, uid| std::os::unix::fs::chown(n.at("Photos").join(p), Some(uid), None).unwrap();
    for (d, uid) in [("Mine", 0), ("Films", 1000), ("Films/For dad", 0), ("Films/x", 1000), ("Films/x/Private", 1234), ("Plain", 1000), ("Plain/sub", 1000)] {
        n.put(&format!("Photos/{d}/a"), "a");
        own(d, uid);
    }
    let find = |path: &str, names: &[&str]| {
        let r = n.ask(&Ask { names: names.iter().map(|n| n.as_bytes().to_vec()).collect(), ..ask(Word::Rules, "Photos", path) });
        r.1.map(|_| {
            let mut v: Vec<_> = r.0.iter().filter_map(|s| if let Say::Entry(e) = s { Some((String::from_utf8(e.name.clone()).unwrap(), e.folder.as_ref().unwrap().uid)) } else { None }).collect();
            v.sort();
            v
        })
    };
    let owned = |v: &[(&str, u32)]| Ok(v.iter().map(|(n, u)| (n.to_string(), *u)).collect::<Vec<_>>());
    assert_eq!(find("", &["Mine", "Films", "Plain", "gone"]), owned(&[("Films/For dad", 0), ("Films/x/Private", 1234), ("Mine", 0)]));
    assert_eq!(find("Films", &["x"]), owned(&[("x/Private", 1234)]));
    assert_eq!(find("", &["Plain"]), owned(&[]));
    assert!(find("", &["../Photos"]).is_err() && find("..", &["Photos"]).is_err());
}

/// One thing that goes wrong does not stop the others
#[test]
fn goes_on_and_tells_what_is_left() {
    let n = Nas::new("left");
    for b in [true, false] {
        for f in ["a", "b", "c"] {
            n.put(&format!("Photos/{f}"), f);
        }
        let r = n.delete("Photos", "", &["a", "gone", "b", "gone too", "c"], b);
        assert_eq!(left(&r), [("gone".to_string(), GONE.to_string()), ("gone too".into(), GONE.into())]);
        assert_eq!((r.1.clone(), moved(&r).len()), (Ok(vec![]), if b { 3 } else { 0 }));
        assert!(["a", "b", "c"].iter().all(|f| !n.has(&format!("Photos/{f}"))));
    }
    assert_eq!(n.back("Recycle bin/nothing", "nothing", false).unwrap_err(), GONE);
}

/// Undo means what was deleted, not something else that has the same name in the bin by now
#[test]
fn undo_knows_what_it_was() {
    let n = Nas::new("ino");
    n.put("Photos/a", "one");
    let one = n.delete("Photos", "", &["a"], true);
    let ino = |a: &Answer| a.0.iter().find_map(|s| if let Say::Moved(_, _, i) = s { Some(i.to_string().into_bytes()) } else { None }).unwrap();
    // Somebody keeps the first one open, so that its number is not used again
    let _open = fs::File::open(n.at("Photos/Recycle bin/a")).unwrap();
    fs::remove_file(n.at("Photos/Recycle bin/a")).unwrap();
    n.put("Photos/a", "two");
    let two = n.delete("Photos", "", &["a"], true);
    let back = |ino| n.ask(&Ask { names: vec![vec![], b"a".into(), vec![], ino], ..ask(Word::Restore, "Photos", "Recycle bin") });
    assert_eq!(left(&back(ino(&one))), [("a".to_string(), GONE.to_string())]);
    assert!(!n.has("Photos/a"));
    assert_eq!((left(&back(ino(&two))), n.text("Photos/a").as_str()), (vec![], "two"));
    // A file system that does not know the time of birth: nobody can say that it is the same one
    n.delete("Photos", "", &["a"], true).1.unwrap();
    assert_eq!(left(&back(b"0".to_vec())), [("a".to_string(), GONE.to_string())]);
    let s = feather_common::kernel::stat_open(&fs::File::open(n.at("Photos/Recycle bin/a")).unwrap()).unwrap();
    assert!(is_it(&s, s.id().to_string().as_bytes()) && !is_it(&s, b"0"));
    let unknown = feather_common::kernel::Stat { born: (0, 0), ..s };
    assert!(unknown.id() == 0 && !is_it(&unknown, b"0"));

    // As soon as nobody has it open any more, the next new thing gets its number on the disk. That one is not what was moved
    for (folder, x) in [(false, "x"), (true, "y")] {
        let (here, bin) = (format!("Photos/{x}"), format!("Photos/Recycle bin/{x}"));
        let make = |p: &str| if folder { fs::create_dir(n.at(p)).unwrap() } else { fs::write(n.at(p), "of somebody else").unwrap() };
        let number = |p: &str| fs::metadata(n.at(p)).unwrap().ino();
        make(&here);
        let (old, moved) = (number(&here), ino(&n.delete("Photos", "", &[x], true)));
        if folder { fs::remove_dir(n.at(&bin)) } else { fs::remove_file(n.at(&bin)) }.unwrap();
        let Some(new) = (0..300).map(|i| format!("Photos/new {folder} {i}")).find(|p| {
            make(p);
            number(p) == old
        }) else {
            eprintln!("this file system does not give a number to somebody else so soon");
            continue;
        };
        fs::rename(n.at(&new), n.at(&bin)).unwrap();
        let r = n.ask(&Ask { names: vec![vec![], x.into(), vec![], moved], ..ask(Word::Restore, "Photos", "Recycle bin") });
        assert_eq!(left(&r), [(x.to_string(), GONE.to_string())], "folder {folder}");
        assert!(n.has(&bin) && !n.has(&here));
    }
}

/// Cancel in the middle: everything that was moved until then is told, so that it can be undone
#[test]
fn cancel_forgets_nothing() {
    let n = Nas::new("cancel");
    n.put("Photos/many/first", "x");
    n.delete("Photos", "", &["many"], true).1.unwrap();
    let all = 20_000;
    fs::create_dir(n.at("Photos/many")).unwrap();
    for i in 0..all {
        fs::File::create(n.at(&format!("Photos/many/{i}"))).unwrap();
    }
    let mut t = n.start(&Ask { flag: 1, names: vec![b"many".into()], ..ask(Word::Delete, "Photos", "") }, None);
    let Say::Moved(..) = t.said().unwrap() else { panic!("the first one was not moved") };
    // Nobody reads for a moment. What is told about 20,000 files does not fit into the socket, so however quick the computer
    // is, the helper has to wait in the middle of it, and then finds the stop
    t.stop();
    std::thread::sleep(Duration::from_millis(500));
    let mut told = 1;
    let end = loop {
        match t.said().unwrap() {
            Say::Moved(..) => told += 1,
            Say::Yes(_) => break "yes".to_string(),
            Say::No(m) => break m,
            _ => {}
        }
    };
    let (here, there) = (n.tree("Photos/many").len(), n.tree("Photos/Recycle bin/many").len() - 1);
    println!("{told} of {all} moved, then: {end}");
    assert_eq!((told, here + there), (there, all));
    assert!(end == "Stopped." && here > 0, "{end}, {here} left");
}

/// The page may have given up before the first one, if a disk was silent for long. Then nobody would hear what was moved
#[test]
fn nothing_is_moved_if_nobody_waits() {
    let n = Nas::new("nobody");
    n.put("Photos/a", "a");
    // The question is there, and whoever has asked is gone before the helper reads it
    let (mine, theirs) = UnixStream::pair().unwrap();
    let mut t = Talk::new(mine, Duration::from_secs(5)).unwrap();
    t.ask(&Ask { flag: 1, names: vec![b"a".into()], ..ask(Word::Delete, "Photos", "") }, None).unwrap();
    drop(t);
    answer(&n.0, theirs);
    assert_eq!(n.tree("Photos"), ["Recycle bin/", "a"]);

    // Nor does an upload get its name
    let mut t = n.start(&Ask { number: 3, ..ask(Word::New, "Photos", "") }, None);
    all(&mut t).1.unwrap();
    let mut f = t.file().unwrap();
    f.write_all(b"new").unwrap();
    let (mine, theirs) = UnixStream::pair().unwrap();
    let mut t = Talk::new(mine, Duration::from_secs(5)).unwrap();
    t.ask(&Ask { flag: how::REPLACE, ..ask(Word::Finish, "Photos", "a") }, Some(&f)).unwrap();
    drop(t);
    answer(&n.0, theirs);
    assert_eq!((n.tree("Photos"), n.text("Photos/a")), (vec!["Recycle bin/".to_string(), "a".into()], "a".to_string()));
}

#[test]
fn deletes_deep_and_wide_folders() {
    let n = Nas::new("deep");
    // As deep as a path can be
    let deep = ["d"; 1900].join("/");
    let mut at = n.at("Photos/top");
    fs::create_dir(&at).unwrap();
    let top = feather_common::kernel::Dir::top(&at).unwrap();
    for i in 0..1900 {
        let up = &deep.as_bytes()[..(i * 2usize).saturating_sub(1)];
        top.dir(up).unwrap().mkdir(b"d", 0o775).unwrap();
    }
    at.push("wide");
    for i in 0..3000 {
        fs::create_dir_all(at.join(format!("{i}"))).unwrap();
        fs::write(at.join(format!("{i}/x")), "x").unwrap();
    }
    let (v, r) = n.ask(&ask(Word::Count, "Photos", "top"));
    assert!(r.is_ok());
    assert!(matches!(v.last(), Some(Say::Sum(s)) if (s.files, s.folders, s.bytes) == (3000, 4901, 3000)), "{:?}", v.last());
    n.delete("Photos", "", &["top"], false).1.unwrap();
    assert_eq!(n.tree("Photos"), ["Recycle bin/"]);
}

/// More names of folders than the helper may keep in mind: a sentence, not the end of the program
#[test]
fn too_many_folders_for_the_memory() {
    let n = Nas::alone("mind");
    let long = "x".repeat(240);
    fs::create_dir(n.at("Photos/wide")).unwrap();
    for i in 0..70_000 {
        fs::create_dir(n.at(&format!("Photos/wide/{i:05}{long}"))).unwrap();
    }
    for w in [Word::Count, Word::Walk] {
        assert!(n.ask(&ask(w, "Photos", "wide")).1.unwrap_err().contains("too many folders"), "{w:?}");
    }
    assert!(left(&n.delete("Photos", "", &["wide"], false))[0].1.contains("too many folders"));
    // It lives on, and what was counted is given back
    assert_eq!(n.list("Photos", "").unwrap().len(), 1);
    n.put("Photos/few/a/b", "b");
    n.ask(&ask(Word::Count, "Photos", "few")).1.unwrap();
    // In one piece it still goes into the bin
    n.delete("Photos", "", &["wide"], true).1.unwrap();
    assert!(n.has("Photos/Recycle bin/wide"));
}

/// The folder gets large while things are moved into it
#[test]
fn many_files_into_one_folder() {
    let n = Nas::new("merge");
    n.put("Photos/many/first", "x");
    n.delete("Photos", "", &["many"], true).1.unwrap();
    let count = 60_000;
    fs::create_dir(n.at("Photos/many")).unwrap();
    for i in 0..count {
        fs::File::create(n.at(&format!("Photos/many/{i}"))).unwrap();
    }
    let start = Instant::now();
    let r = n.delete("Photos", "", &["many"], true);
    println!("{count} files moved one by one in {:?}", start.elapsed());
    assert_eq!((moved(&r).len(), left(&r).len(), n.has("Photos/many")), (count, 0, false));
    assert_eq!(n.tree("Photos/Recycle bin/many").len(), count + 1);
}

#[test]
fn ping_needs_no_disk() {
    use feather_common::files::SOCKET;
    let n = Nas::new("ping");
    fs::remove_dir_all(n.at("")).unwrap();
    fs::create_dir_all(n.0.root.join("run/feather")).unwrap();
    assert!(crate::files::ping(&n.0).is_err(), "nobody there");
    let l = std::os::unix::net::UnixListener::bind(n.0.root.join(SOCKET)).unwrap();
    let env = n.0.clone();
    std::thread::spawn(move || answer(&env, l.accept().unwrap().0));
    assert_eq!(crate::files::ping(&n.0), Ok(String::new()));
}

#[test]
fn stops_when_nobody_waits() {

    let n = Nas::new("stop");
    for i in 0..200 {
        n.put(&format!("Photos/many/{i}/x"), "x");
    }
    let (mine, theirs) = UnixStream::pair().unwrap();
    let mut t = Talk::new(mine, Duration::from_secs(5)).unwrap();
    t.ask(&ask(Word::Walk, "Photos", "many"), None).unwrap();
    let env = n.0.clone();
    let worker = std::thread::spawn(move || answer(&env, theirs));
    while !matches!(t.said().unwrap(), Say::Entry(e) if !e.dir) {}
    assert!(!worker.is_finished(), "waits until the file was sent");
    drop(t);
    worker.join().unwrap();
}

#[test]
fn walks_for_a_zip() {
    let n = Nas::new("walk");
    n.put("Photos/a/b/c.txt", "ccc");
    n.put("Photos/a/d.txt", "d");
    n.put("Photos/Recycle bin/old", "old");
    symlink("/etc/passwd", n.at("Photos/a/link")).unwrap();
    let walk = |p: &str| {
        let mut t = n.start(&ask(Word::Walk, "Photos", p), None);
        let mut v = vec![];
        loop {
            match t.said().unwrap() {
                Say::Entry(e) if e.dir => v.push(String::from_utf8(e.name).unwrap() + "/"),
                Say::Entry(e) => {
                    let mut s = String::new();
                    t.file().unwrap().read_to_string(&mut s).unwrap();
                    assert_eq!(s.len() as u64, e.size);
                    v.push(format!("{}={s}", String::from_utf8(e.name).unwrap()));
                    t.next().unwrap();
                }
                Say::Yes(_) => return v,
                s => panic!("{s:?}"),
            }
        }
    };
    assert_eq!(walk(""), ["/", "a/", "a/d.txt=d", "a/b/", "a/b/c.txt=ccc"]);
    assert_eq!(walk("a/d.txt"), ["=d"]);
    assert_eq!(walk("Recycle bin"), ["/", "old=old"]);
}

#[test]
fn uploads() {
    let n = Nas::new("upload");
    assert_eq!(n.upload("Photos", "a.jpg", b"one", how::NEW).unwrap(), "a.jpg");
    let m = fs::metadata(n.at("Photos/a.jpg")).unwrap();
    assert_eq!((m.mode() & 0o7777, m.mtime(), n.text("Photos/a.jpg").as_str()), (0o664, 1_700_000_000, "one"));
    for p in ["a.jpg", "A.JPG", "Recycle bin", "recycle bin"] {
        assert!(n.upload("Photos", p, b"two", how::NEW).is_err());
    }
    assert_eq!(n.upload("Photos", "a.jpg", b"two", how::BOTH).unwrap(), "a (2).jpg");
    assert_eq!(n.upload("Photos", "A.jpg", b"three", how::REPLACE).unwrap(), "a.jpg", "as Windows does it");
    assert_eq!((n.text("Photos/a.jpg").as_str(), n.text("Photos/Recycle bin/a.jpg").as_str()), ("three", "one"));
    assert_eq!(fs::metadata(n.at("Photos/Recycle bin/a.jpg")).unwrap().nlink(), 1);
    fs::create_dir(n.at("Photos/dir")).unwrap();
    assert!(n.upload("Photos", "dir", b"x", how::REPLACE).unwrap_err().contains("folder with that name"));
    n.upload("Photos", "dir/new", b"x", how::REPLACE).unwrap();
    n.upload("Papers", "p", b"1", how::NEW).unwrap();
    assert!(n.upload("Papers", "p", b"2", how::REPLACE).unwrap_err().contains("no recycle bin any more"));
    assert_eq!((n.tree("Documents").len(), n.text("Documents/p").as_str()), (1, "1"));
    n.upload("Papers", "p", b"2", how::GONE).unwrap();
    assert_eq!((n.tree("Documents").len(), n.text("Documents/p").as_str()), (1, "2"));
    assert_eq!(n.tree("Photos"), ["Recycle bin/", "Recycle bin/a.jpg", "a (2).jpg", "a.jpg", "dir/", "dir/new"], "nothing is left over");

    // Cut off: nothing is there
    let mut t = n.start(&ask(Word::New, "Photos", ""), None);
    all(&mut t).1.unwrap();
    t.file().unwrap().write_all(b"half").unwrap();
    assert_eq!(n.tree("Photos").len(), 6);

    // Only our own files without a name get one
    let give = |f: &fs::File| all(&mut n.start(&ask(Word::Finish, "Photos", "stolen"), Some(f))).1;
    for f in ["../../../secret", "a.jpg"] {
        assert!(give(&fs::File::open(n.at("Photos").join(f)).unwrap()).is_err());
    }
    assert!(give(&fs::File::open("/dev/null").unwrap()).is_err() && give(&fs::File::open(n.at("Photos")).unwrap()).is_err());
    assert!(n.ask(&ask(Word::Finish, "Photos", "stolen")).1.is_err(), "no file at all");
    assert!(!n.has("Photos/stolen"));
    // More than there is room for
    let r = n.ask(&Ask { number: 1 << 60, ..ask(Word::New, "Photos", "") });
    assert_eq!(r.1.unwrap_err(), "There is not enough space on the disk.");
}

/// Somebody saves a file at the very moment when it is replaced. Both versions must be somewhere afterwards
#[test]
fn replace_loses_no_version() {
    let n = Nas::new("swap");
    let (mut late, mut takes) = (0, 3000);
    for i in 0..400u64 {
        n.put("Photos/doc", "old");
        n.put("tmp", &format!("saved {i}"));
        let (from, to) = (n.at("tmp"), n.at("Photos/doc"));
        std::thread::scope(|s| {
            s.spawn(move || {
                // Spread over the time that an upload takes here, and a little more
                std::thread::sleep(Duration::from_micros(i * 7919 % (takes * 5 / 4)));
                fs::rename(from, to).unwrap();
            });
            let start = Instant::now();
            n.upload("Photos", "doc", format!("sent {i}").as_bytes(), how::REPLACE).unwrap();
            takes = (takes * 7 + start.elapsed().as_micros() as u64) / 8;
        });
        let bin: Vec<String> = n.tree("Photos/Recycle bin").iter().map(|f| n.text(&format!("Photos/Recycle bin/{f}"))).collect();
        let now = n.text("Photos/doc");
        assert!(now == format!("saved {i}") || (now == format!("sent {i}") && bin.contains(&format!("saved {i}"))), "{i}: {now}, {bin:?}");
        late += (now == format!("sent {i}")) as u32;
        for f in n.tree("Photos/Recycle bin") {
            fs::remove_file(n.at("Photos/Recycle bin").join(f)).unwrap();
        }
        assert_eq!(n.tree("Photos"), ["Recycle bin/", "doc"], "nothing is left over");
    }
    println!("{late} of 400 saved before the replacement");
    assert!(late > 0 && late < 400, "the two never met: {late}");
}

/// The power can go at any moment of a replacement. So every name that a file has on the way is one that people see and understand
#[test]
fn a_replacement_has_no_hidden_names() {
    use std::os::fd::{AsRawFd, FromRawFd};
    let n = Nas::new("names");
    n.put("Photos/sub/beach.jpg", "old");
    let dir = std::ffi::CString::new(n.at("Photos/sub").as_os_str().as_bytes()).unwrap();
    // SAFETY: `dir` ends with a zero byte, and nobody else has the new file.
    let mut news = unsafe { fs::File::from_raw_fd(libc::inotify_init1(libc::IN_CLOEXEC | libc::IN_NONBLOCK)) };
    // SAFETY: as above.
    assert!(unsafe { libc::inotify_add_watch(news.as_raw_fd(), dir.as_ptr(), libc::IN_CREATE | libc::IN_MOVED_TO) } >= 0);
    n.upload("Photos", "sub/beach.jpg", b"new", how::REPLACE).unwrap();
    let mut b = [0; 4096];
    let (size, mut at, mut names) = (news.read(&mut b).unwrap(), 0, vec![]);
    // Each: 12 bytes, how long the name is with its zeros, the name
    while at < size {
        let len = u32::from_ne_bytes(b[at + 12..at + 16].try_into().unwrap()) as usize;
        names.push(String::from_utf8_lossy(&b[at + 16..at + 16 + len]).trim_end_matches('\0').to_string());
        at += 16 + len;
    }
    assert!(names.len() > 1 && names.iter().all(|n| n == "beach.jpg" || (n.starts_with("beach (") && n.ends_with(").jpg"))), "{names:?}");
    assert_eq!(n.tree("Photos"), ["Recycle bin/", "Recycle bin/sub/", "Recycle bin/sub/beach.jpg", "sub/", "sub/beach.jpg"]);
}

/// The old one cannot go to the bin after all, and somebody has used its name meanwhile. Every version stays, with a name that people see
#[test]
fn a_replacement_that_ends_halfway_hides_nothing() {
    let n = Nas::new("halfway");
    let (doc, other, place) = (n.at("Photos/sub/doc"), n.at("Photos/sub/other"), n.at("Photos/Recycle bin/sub"));
    let start = Instant::now();
    let mut met = [0, 0];
    for i in 0.. {
        for p in ["Photos/sub", "Photos/Recycle bin"] {
            let _ = fs::remove_dir_all(n.at(p));
            fs::create_dir_all(n.at(p)).unwrap();
        }
        n.put("Photos/sub/doc", "old");
        n.put("Photos/sub/other", "saved");
        let (before, over, end) = (fs::metadata(&doc).unwrap().ino(), i % 2 == 1, AtomicBool::new(false));
        let r = std::thread::scope(|s| {
            s.spawn(|| {
                while !end.load(Relaxed) {
                    if fs::metadata(&doc).is_ok_and(|m| m.ino() != before) {
                        let _ = fs::remove_dir(&place);
                        // Another one comes to this name, or the new one goes away
                        let _ = if over { fs::rename(&other, &doc) } else { fs::rename(&doc, &other) };
                        return;
                    }
                }
            });
            let r = n.upload("Photos", "sub/doc", b"sent", how::REPLACE);
            end.store(true, Relaxed);
            r
        });
        let all = n.tree("Photos");
        let text: BTreeSet<String> = all.iter().filter(|f| !f.ends_with('/')).map(|f| n.text(&format!("Photos/{f}"))).collect();
        assert!(all.iter().all(|f| ["Recycle bin/", "sub/", "sub/doc", "sub/doc (2)", "sub/other", "Recycle bin/sub/", "Recycle bin/sub/doc"].contains(&&**f)), "round {i}: {r:?} {all:?}");
        assert!(text.contains("old") && (!over || text.contains("saved")) && (r.is_err() || over || text.contains("sent")), "round {i}: {r:?} {all:?} {text:?}");
        met[over as usize] += r.is_err() as u32;
        if met.iter().all(|m| *m >= 10) || start.elapsed() > Duration::from_secs(60) {
            println!("{i} rounds, met {met:?}");
            break;
        }
    }
    assert!(met.iter().all(|m| *m > 0), "the two never met: {met:?}");
}

/// Without a bin the old one is gone for good. So it must be the one that the person was asked about
#[test]
fn replaces_only_what_was_there() {
    let n = Nas::new("mark");
    n.put("Documents/a", "old");
    let begin = |name: &str| {
        let mut t = n.start(&Ask { flag: how::GONE, number: 3, names: vec![name.into()], ..ask(Word::New, "Papers", "") }, None);
        let mark = all(&mut t).1.unwrap();
        let mut f = t.file().unwrap();
        f.write_all(b"new").unwrap();
        (f, mark)
    };
    let end = |name: &str, (f, mark): &(fs::File, Name)| {
        all(&mut n.start(&Ask { flag: how::GONE, names: vec![mark.clone()], ..ask(Word::Finish, "Papers", name) }, Some(f))).1
    };
    let up = begin("a");
    n.put("Documents/a", "changed by somebody");
    assert!(end("a", &up).unwrap_err().starts_with("Somebody has changed this file"));
    assert_eq!((n.text("Documents/a").as_str(), n.tree("Documents").len()), ("changed by somebody", 1));
    // Some programs write into the file, and then give it the old time again
    let up = begin("a");
    let time = fs::metadata(n.at("Documents/a")).unwrap().modified().unwrap();
    std::thread::sleep(Duration::from_millis(50));
    n.put("Documents/a", "CHANGED by somebody");
    fs::File::options().write(true).open(n.at("Documents/a")).unwrap().set_modified(time).unwrap();
    assert!(end("a", &up).is_err_and(|e| e.starts_with("Somebody has changed this file")), "as long and as old as before: {}", n.text("Documents/a"));
    assert_eq!((n.text("Documents/a").as_str(), n.tree("Documents").len()), ("CHANGED by somebody", 1));
    let up = begin("b");
    assert_eq!(up.1.len(), 8, "only which folder it is");
    n.put("Documents/b", "was not there before");
    assert!(end("b", &up).is_err());
    assert_eq!(n.text("Documents/b"), "was not there before");
    end("A", &begin("A")).unwrap();
    assert_eq!((n.text("Documents/a").as_str(), n.tree("Documents")), ("new", vec!["a".to_string(), "b".into()]));
}

/// Windows shows both under one name and opens the same one for both
#[test]
fn capitals_in_a_large_folder() {
    let n = Nas::new("capitals");
    for i in 0..6000 {
        n.put(&format!("Photos/many/a rather long name for a photo {i:05}.jpg"), "old");
    }
    let (name, small) = ("Photos/many/a rather long name for a photo 00007.jpg", "many/A RATHER long name for a photo 00007.JPG");
    assert!(fs::metadata(n.at("Photos/many")).unwrap().len() > 128 * 1024 || !is_root(), "not large enough for this test");
    assert_eq!(n.upload("Photos", small, b"new", how::REPLACE).unwrap(), "a rather long name for a photo 00007.jpg");
    assert_eq!((n.text(name).as_str(), n.text(&name.replace("Photos", "Photos/Recycle bin")).as_str()), ("new", "old"));
    let both = |name: &str| n.upload("Photos", name, b"new", how::BOTH).unwrap();
    assert_eq!((both(small).as_str(), both(small).as_str()), ("A RATHER long name for a photo 00007 (2).JPG", "A RATHER long name for a photo 00007 (3).JPG"));
    let up = "many/a rather long name for a photo 00008.jpg";
    assert_eq!(n.with_name(Word::Rename, "Photos", up, small).unwrap_err(), TAKEN);
    assert_eq!(n.ask(&ask(Word::Folder, "Photos", small)).1.unwrap_err(), TAKEN);
    // Put back, and Undo
    n.put("Photos/Recycle bin/many/A RATHER long name for a photo 00009.JPG", "from the bin");
    n.back("Recycle bin/many/A RATHER long name for a photo 00009.JPG", "many/A RATHER long name for a photo 00009.JPG", false).unwrap();
    assert_eq!(n.text("Photos/many/A RATHER long name for a photo 00009 (2).JPG"), "from the bin");
    assert_eq!(n.tree("Photos/many").len(), 6003);
}

/// Without room for a folder in the bin, things go into the bin itself, but only if nobody can see more there
#[test]
fn who_may_wait_in_the_bin_itself() {
    let n = Nas::new("within");
    let access = |mode| {
        fs::set_permissions(n.at("Photos/Recycle bin"), fs::Permissions::from_mode(mode)).unwrap();
        feather_common::kernel::Dir::top(&n.at("Photos/Recycle bin")).unwrap().access().unwrap()
    };
    let bin = access(0o770);
    assert!(bin.within(&access(0o775)), "the bin of every share, and the folders inside it");
    assert!(bin.within(&bin) && !bin.within(&access(0o700)) && !bin.within(&access(0o705)));
    if is_root() {
        std::os::unix::fs::chown(n.at("Photos/Recycle bin"), Some(1), None).unwrap();
        assert!(!bin.within(&access(0o777)), "somebody else's");
    }
}

/// In the bin, some paths would get too long. Then the same counts as on a full disk, see `the_bin_on_a_full_disk`: the rights of
/// every folder on the way, also below the place where it gets too long
#[test]
fn the_bin_for_a_long_path() {
    use feather_common::kernel::Dir;
    use std::os::fd::AsRawFd;
    let n = Nas::new("long");
    fs::set_permissions(n.at("Photos/Recycle bin"), fs::Permissions::from_mode(0o770)).unwrap();
    // The last folder but one ends 5 bytes before the limit
    let mut names = vec!["d".repeat(200); 19];
    names.push("e".repeat(feather_common::rules::MAX_PATH - 5 - 19 * 201));
    names.push("x".into());
    let mut at = Dir::top(&n.at("Photos")).unwrap();
    for name in &names {
        at.mkdir(name.as_bytes(), 0o775).unwrap();
        at = at.dir(name.as_bytes()).unwrap();
    }
    let here = PathBuf::from(format!("/proc/self/fd/{}", at.as_raw_fd()));
    let path = names.join("/");
    for (mode, stays) in [(0o700, true), (0o775, false)] {
        fs::write(here.join("f"), "f").unwrap();
        fs::set_permissions(&here, fs::Permissions::from_mode(mode)).unwrap();
        let r = n.delete("Photos", &path, &["f"], true).1;
        assert_eq!((r.is_err(), here.join("f").exists(), n.has("Photos/Recycle bin/f")), (stays, stays, !stays), "{mode:o}: {r:?}");
        fs::remove_file(n.at("Photos/Recycle bin/f")).ok();
    }
    // A folder stays where it is, a file goes
    at.mkdir(b"d", 0o775).unwrap();
    fs::write(here.join("g"), "g").unwrap();
    let a = n.delete("Photos", &path, &["d", "g"], true);
    assert_eq!(left(&a), [("d".to_string(), "There is not enough space on the disk.".to_string())]);
    assert!(here.join("d").exists() && !n.has("Photos/Recycle bin/d") && n.text("Photos/Recycle bin/g") == "g");
    drop(at);
}

/// The same on an ext4 without a single free block, for Delete and for Replace: the rights of every folder on the way count. Needs root
#[test]
fn the_bin_on_a_full_disk() {
    let n = Nas::new("fullext4");
    let run = |args: &[&str], at: PathBuf| std::process::Command::new(args[0]).args(&args[1..]).arg(at).stdout(std::process::Stdio::null()).stderr(std::process::Stdio::null()).status().is_ok_and(|s| s.success());
    let disk = n.0.root.join("disk");
    fs::File::create(&disk).unwrap().set_len(8 << 20).unwrap();
    if !run(&["mkfs.ext4", "-q", "-m", "0", "-F"], disk.clone()) || !run(&["mount", "-o", "loop", disk.to_str().unwrap()], n.at("")) {
        return println!("SKIPPED: cannot mount");
    }
    let mut said = vec![];
    let tried = std::panic::catch_unwind(std::panic::AssertUnwindSafe(|| {
        for (p, mode) in [("Recycle bin", 0o770), ("open", 0o775), ("open/more", 0o775), ("open/closed", 0o700), ("open/closed/open", 0o775)] {
            fs::create_dir_all(n.at("Photos").join(p)).unwrap();
            fs::set_permissions(n.at("Photos").join(p), fs::Permissions::from_mode(mode)).unwrap();
        }
        for d in ["open/more", "open/closed", "open/closed/open"] {
            n.put(&format!("Photos/{d}/deleted"), d);
            n.put(&format!("Photos/{d}/replaced"), d);
        }
        for (f, text) in [("open/2019/1.jpg", "2019"), ("open/2020/1.jpg", "2020"), ("open/2020/2.jpg", "2020"), ("open/2020/RAW/a", "a"), ("top/a", "a")] {
            n.put(&format!("Photos/{f}"), text);
        }
        for d in ["2019", "2020", "2020/RAW"] {
            fs::set_permissions(n.at("Photos/open").join(d), fs::Permissions::from_mode(0o775)).unwrap();
        }
        let mut f = fs::File::create(n.at("filler")).unwrap();
        for size in [65536, 4096, 1] {
            while f.write_all(&vec![1; size]).is_ok() {}
        }
        let _ = f.sync_all();
        for d in ["open/closed", "open/closed/open"] {
            let e = n.delete("Photos", d, &["deleted"], true).1.unwrap_err();
            let r = n.upload("Photos", &format!("{d}/replaced"), b"", how::REPLACE).unwrap_err();
            said.extend([e, r]);
            assert_eq!((n.text(&format!("Photos/{d}/deleted")).as_str(), n.text(&format!("Photos/{d}/replaced")).as_str()), (d, d));
        }
        assert_eq!(n.tree("Photos/Recycle bin"), Vec::<String>::new());
        n.delete("Photos", "open/more", &["deleted"], true).1.unwrap();
        n.upload("Photos", "open/more/replaced", b"", how::REPLACE).unwrap();
        assert_eq!(n.tree("Photos/Recycle bin"), ["deleted", "replaced"]);
        assert_eq!((n.text("Photos/Recycle bin/replaced").as_str(), n.text("Photos/open/more/replaced").as_str()), ("open/more", ""));
        // Files with the same name stay two files, and a folder stays where it is
        n.delete("Photos", "open/2019", &["1.jpg"], true).1.unwrap();
        let a = n.delete("Photos", "open/2020", &["1.jpg", "RAW", "2.jpg"], true);
        a.1.as_ref().unwrap();
        assert_eq!(left(&a), [("RAW".to_string(), "There is not enough space on the disk.".to_string())]);
        assert_eq!(n.tree("Photos/Recycle bin"), ["1 (2).jpg", "1.jpg", "2.jpg", "deleted", "replaced"]);
        assert_eq!((n.text("Photos/Recycle bin/1.jpg").as_str(), n.text("Photos/Recycle bin/1 (2).jpg").as_str()), ("2019", "2020"));
        assert_eq!(n.tree("Photos/open/2020"), ["RAW/", "RAW/a"]);
        // In the first level of the share, a folder needs no other one in the bin
        n.delete("Photos", "", &["top"], true).1.unwrap();
        assert!(n.has("Photos/Recycle bin/top/a"));
    }));
    assert!(run(&["umount"], n.at("")));
    tried.unwrap();
    assert!(said.iter().all(|t| t == "There is not enough space on the disk."), "{said:?}");
}

/// The power goes as soon as the page has said that there is a new share. Its settings are on the disk then, so its folder has to be there as well.
/// Needs root
#[test]
fn a_new_share_after_a_power_cut() {
    let n = Nas::new("cut");
    let root = &n.0.root;
    let run = |args: &[&str]| std::process::Command::new(args[0]).args(&args[1..]).status().is_ok_and(|s| s.success());
    let [disk, copy, data, again] = ["disk", "copy", "srv/data", "again"].map(|p| root.join(p).into_os_string().into_string().unwrap());
    for d in ["again", "proc/self", "run/feather", "etc/feather"] {
        fs::create_dir_all(root.join(d)).unwrap();
    }
    fs::File::create(&disk).unwrap().set_len(16 << 20).unwrap();
    // By itself, the journal is written only after five minutes, so not while this runs
    if !run(&["mkfs.ext4", "-q", "-F", &disk]) || !run(&["mount", "-o", "loop,commit=300", &disk, &data]) {
        return println!("SKIPPED: cannot mount");
    }
    let synced = run(&["sync", "-f", &data]);
    // SAFETY: no preconditions.
    let (uid, gid) = unsafe { (libc::getuid(), libc::getgid()) };
    fs::write(root.join("etc/passwd"), format!("feather-files:x:{uid}:{gid}::/:/bin/false\n")).unwrap();
    fs::write(root.join("etc/group"), format!("feather-files:x:{gid}:\n")).unwrap();
    fs::write(root.join("proc/self/mountinfo"), "20 1 9:1 / /srv/data rw,noatime - ext4 /dev/md0 rw\n").unwrap();
    let said = Cmd::parse(&["share", "add", "New"]).and_then(|c| crate::ops::run(&n.0, &c, ""));
    fs::copy(&disk, &copy).unwrap();
    assert!(run(&["umount", &data]));
    assert!(synced && said.as_ref().is_ok_and(|t| t.is_empty()), "{said:?}");
    assert!(run(&["mount", "-o", "loop", &copy, &again]));
    let m = fs::metadata(root.join("again/New")).map(|m| (m.is_dir(), m.mode() & 0o7777));
    assert!(run(&["umount", &again]));
    assert!(matches!(m, Ok((true, 0o770))), "{m:?}");
}

/// A disk of its own with 2 MB. Needs root
#[test]
fn full_disk() {
    let n = Nas::new("full");
    let mount = |args: &[&str], at: PathBuf| std::process::Command::new(args[0]).args(&args[1..]).arg(at).status().is_ok_and(|s| s.success());
    if !mount(&["mount", "-t", "tmpfs", "-o", "size=2M", "tmpfs"], n.at("")) {
        return println!("SKIPPED: cannot mount");
    }
    fs::create_dir_all(n.at("Photos/sub")).unwrap();
    fs::create_dir(n.at("Photos/Recycle bin")).unwrap();
    n.put("Photos/sub/a", "a");
    let free = n.ask(&ask(Word::Free, "Photos", "")).1.unwrap();
    let num = |b: &[u8]| u64::from_be_bytes(b.try_into().unwrap());
    let (all_, mine) = (num(&free[..8]), num(&free[8..]));
    assert!(mine < all_ && mine > 1_000_000, "{all_} {mine}");
    let big = |size: u64| n.ask(&Ask { number: size, ..ask(Word::New, "Photos", "") }).1;
    assert!(big(mine).is_ok() && big(mine + 1).is_err());
    // Somebody else fills it meanwhile
    let mut t = n.start(&Ask { number: 1 << 20, ..ask(Word::New, "Photos", "") }, None);
    all(&mut t).1.unwrap();
    let mut f = t.file().unwrap();
    let filler = vec![0; 4 << 20];
    let _ = fs::write(n.at("filler"), filler);
    assert_eq!(f.write_all(&[1; 100_000]).unwrap_err().kind(), std::io::ErrorKind::StorageFull);
    drop(f);
    // Deleting still works
    n.delete("Photos", "sub", &["a"], true).1.unwrap();
    n.delete("Photos", "", &["Recycle bin/a"], false).1.unwrap_err();
    assert_eq!(n.tree("Photos").iter().filter(|p| p.ends_with("/a")).count(), 1);
    assert!(mount(&["umount"], n.at("")));
}

#[test]
fn a_very_large_folder() {
    let n = Nas::new("large");
    fs::create_dir(n.at("Photos/many")).unwrap();
    let count = 100_000;
    for i in 0..count {
        fs::File::create(n.at(&format!("Photos/many/IMG_{i}.jpg"))).unwrap();
    }
    let start = Instant::now();
    let mut t = n.start(&ask(Word::List, "Photos", "many"), None);
    let (mut seen, mut first) = (0, Duration::ZERO);
    while let Say::Entry(_) = t.said().unwrap() {
        seen += 1;
        if seen == 100 {
            first = start.elapsed();
        }
    }
    println!("{seen} entries in {:?}, the first 100 in {first:?}", start.elapsed());
    assert_eq!(seen, count);
    let start = Instant::now();
    n.delete("Photos", "", &["many"], true).1.unwrap();
    println!("into the bin in {:?}", start.elapsed());
    n.delete("Photos", "Recycle bin", &["many"], true).1.unwrap();
    assert_eq!(n.tree("Photos"), ["Recycle bin/"]);
}

// --- Downloads ----------------------------------------------------------------------------------

/// It ends when its time is over, and says so. "Not there" would be wrong
#[test]
fn looking_for_something_ends() {
    let n = Nas::new("seek");
    for i in 0..400 {
        n.put(&format!("Photos/{}/{i}/x", i % 20), "x");
    }
    n.put("Photos/7/7/deep/one", "x");
    let id = feather_common::kernel::stat_open(&fs::File::open(n.at("Photos/7/7/deep/one")).unwrap()).unwrap().id();
    let look = |id, ms| seek_for(&n.at("Photos"), id, Duration::from_millis(ms));
    assert_eq!(look(id, 20_000).unwrap().as_deref(), Some(&b"7/7/deep/one"[..]));
    assert_eq!(look(id ^ 1, 20_000).unwrap(), None);
    assert!(look(id ^ 1, 0).unwrap_err().contains("too large"));
}

/// The answer of `Word::Place`: what it is, which folder, its path, and the name
fn placed(b: &[u8]) -> (u64, u64, String, String) {
    let (n, rest) = b.split_at(16);
    let number = |b: &[u8]| u64::from_be_bytes(b.try_into().unwrap());
    let (path, name) = std::str::from_utf8(rest).unwrap().split_once('\0').unwrap();
    (number(&n[..8]), number(&n[8..]), path.into(), name.into())
}

/// Wherever it breaks off, and whatever the owner does before it goes on: once, complete, and never something of his. As a file and as a
/// folder. `copy`: it is a file of its own there, as on another disk, and not a second name of the same one
#[test]
fn a_download_is_handed_over_once() {
    for (copy, folder) in [(false, false), (false, true), (true, false), (true, true)] {
        let id = "0123456789abcdef0123456789abcdef01234567";
        let n = Nas::new(&format!("once{}{}", u8::from(copy), u8::from(folder)));
        fs::create_dir_all(n.0.root.join("etc/feather")).unwrap();
        fs::write(n.0.root.join("etc/feather/torrents.network"), "open").unwrap();
        let (from, name) = (format!(".feather/torrents/open/files/{id}"), "Album");
        let files: &[&str] = if folder { &["Album/1.mp3", "Album/cover/2.jpg"] } else { &["Album"] };
        let hidden = format!(".feather-{}", &id[..16]);
        let begin = || {
            let _ = (fs::remove_dir_all(n.at("Photos")), fs::remove_dir_all(n.at(&from)));
            for f in files {
                n.put(&format!("{from}/{f}"), "loaded");
                // One that others could still write to is copied
                fs::set_permissions(n.at(&format!("{from}/{f}")), fs::Permissions::from_mode(if copy { 0o666 } else { 0o664 })).unwrap();
            }
            for d in ["Photos/In", "Photos/Other", "Photos/Recycle bin"] {
                fs::create_dir_all(n.at(d)).unwrap();
            }
        };
        let go = |flag: u8, number: u64, dir: u64| placed(&n.ask(&Ask { flag, number, names: vec![id.into(), dir.to_string().into()], ..ask(Word::Place, "Photos", "In") }).1.unwrap());
        let mv = |a: &str, b: &str| fs::rename(n.at(&format!("Photos/{a}")), n.at(&format!("Photos/{b}"))).unwrap();
        let gone = |p: &str| if n.at(p).is_dir() { fs::remove_dir_all(n.at(p)).unwrap() } else { fs::remove_file(n.at(p)).unwrap() };
        // Where all of it is, and that there is no second one and no hidden rest
        let once = |at: &str| {
            let mut want: Vec<String> = files.iter().map(|f| f.replacen("Album", at, 1)).collect();
            want.sort();
            let mut have: Vec<String> = n.tree("Photos").into_iter().filter(|f| !f.ends_with('/')).collect();
            have.sort();
            assert_eq!(have, want, "copy {copy}, folder {folder}");
            assert!(want.iter().all(|f| n.text(&format!("Photos/{f}")) == "loaded"));
        };
        let start = || {
            begin();
            let dir = go(step::WHERE, 0, 0).1;
            (go(step::MAKE, 0, dir).0, dir)
        };

        // Hidden, and nobody has noted it. One time a part of it is missing
        for damage in [false, true] {
            let (_, dir) = start();
            if damage {
                gone(&format!("Photos/In/{hidden}{}", if folder { "/1.mp3" } else { "" }));
            }
            let what = go(step::MAKE, 0, dir).0;
            assert_eq!(go(step::NAME, what, dir), (what, dir, "In".into(), name.into()));
            once("In/Album");
        }
        // It has its name, and nobody has noted that. Renamed, and moved to another folder
        let (what, dir) = start();
        go(step::NAME, what, dir);
        assert_eq!(go(step::NAME, what, dir), (what, dir, "In".into(), name.into()));
        mv("In/Album", "In/Mine");
        assert_eq!(go(step::NAME, what, dir), (what, dir, "In".into(), "Mine".into()));
        mv("In/Mine", "Other/Mine");
        assert_eq!(go(step::NAME, what, dir), (what, dir, "Other".into(), "Mine".into()));
        assert_eq!((go(step::UNDO, what, dir).0, go(step::CHECK, what, dir).0), (what, 1));
        once("Other/Mine");
        // Thrown away by the owner: it is where he wants it
        mv("Other/Mine", "Recycle bin/Mine");
        assert_eq!(go(step::NAME, what, dir), (what, dir, "In".into(), name.into()));
        once("Recycle bin/Mine");
        // The folder has another name and place: hidden, and with its name
        let (what, dir) = start();
        mv("In", "Other/New");
        assert_eq!(go(step::NAME, what, dir), (what, dir, "Other/New".into(), name.into()));
        assert_eq!(go(step::NAME, what, dir).2, "Other/New");
        once("Other/New/Album");
        // The same, and the owner wants another folder: nothing hidden is left
        let (what, dir) = start();
        mv("In", "Other/New");
        assert_eq!(go(step::UNDO, what, dir).0, 0);
        assert_eq!(n.tree("Photos").iter().filter(|f| f.contains(".feather")).count(), 0);
        // The folder is in the recycle bin, or gone, or there is another one with its name
        for way in 0..3 {
            let (what, dir) = start();
            mv("In", "Recycle bin/In");
            if way > 0 {
                gone("Photos/Recycle bin/In");
            }
            if way > 1 {
                n.put("Photos/In/of the owner.txt", "x");
            }
            assert_eq!(go(step::NAME, what, dir).0, 0, "{way}");
            assert_eq!(go(step::MAKE, 0, dir).0, 0, "{way}");
            assert_eq!(n.tree("Photos").iter().filter(|f| f.contains(".feather") || f.contains("Album")).count(), 0);
        }
        // It is deleted for good, and something new of the owner gets its number
        let (what, dir) = start();
        go(step::NAME, what, dir);
        gone("Photos/In/Album");
        let number = |p: &str| fs::metadata(n.at(p)).unwrap().ino();
        let new = (0..300).map(|i| format!("Photos/In/new {i}")).find(|p| {
            if folder { fs::create_dir(n.at(p)).unwrap() } else { fs::write(n.at(p), "of the owner").unwrap() }
            number(p) & 0xffff_ffff == what >> 32
        });
        if new.is_none() {
            eprintln!("this file system does not give a number to somebody else so soon");
        }
        for (flag, want) in [(step::NAME, 0), (step::UNDO, 0), (step::CHECK, 0)] {
            assert_eq!(go(flag, what, dir).0, want, "copy {copy}, folder {folder}, step {flag}: {new:?}");
        }
        assert!(new.is_none_or(|p| n.at(&p).exists()));
        // Ready, and the folder has another name since then. Nobody has noted which one it was
        let (what, dir) = start();
        go(step::NAME, what, dir);
        mv("In", "Other/New");
        assert_eq!(go(step::CHECK, what, 0).0, 1);
        if folder || copy {
            mv(if folder { "Other/New/Album/1.mp3" } else { "Other/New/Album" }, "Recycle bin/away");
            gone("Photos/Recycle bin/away");
            assert_eq!(go(step::CHECK, what, 0).0, if folder { 2 } else { 0 });
        }
        // Before Transmission's own files go: is all of it there?
        let (what, dir) = start();
        go(step::NAME, what, dir);
        assert_eq!(go(step::CHECK, what, dir).0, 1);
        if folder {
            gone("Photos/In/Album/cover/2.jpg");
            assert_eq!(go(step::CHECK, what, dir).0, 2);
        }
        // They are gone already. Transmission leaves the empty folder
        fs::remove_dir_all(n.at(&from)).unwrap();
        fs::create_dir(n.at(&from)).unwrap();
        for _ in 0..2 {
            assert_eq!(go(step::CHECK, what, dir).0, 1);
            let _ = fs::remove_dir(n.at(&from));
        }
    }
}

const ALBUM: &str = "0123456789abcdef0123456789abcdef01234567";

/// A finished download of two songs, six bytes each and from some time ago, and the folder "In" for it. `copy`: they get files of their own
/// there, as on another disk
fn album(name: &str, copy: bool) -> Nas {
    let n = Nas::new(&format!("{name}{}", u8::from(copy)));
    fs::create_dir_all(n.0.root.join("etc/feather")).unwrap();
    fs::write(n.0.root.join("etc/feather/torrents.network"), "open").unwrap();
    for f in ["1.mp3", "2.mp3"] {
        let f = format!(".feather/torrents/open/files/{ALBUM}/Album/{f}");
        n.put(&f, "loaded");
        fs::set_permissions(n.at(&f), fs::Permissions::from_mode(if copy { 0o666 } else { 0o664 })).unwrap();
        fs::File::options().write(true).open(n.at(&f)).unwrap().set_modified(UNIX_EPOCH + Duration::from_secs(1_700_000_000)).unwrap();
    }
    fs::create_dir_all(n.at("Photos/In")).unwrap();
    n
}

/// One step for it. The answer: what it is
fn album_step(n: &Nas, flag: u8, number: u64) -> u64 {
    placed(&n.ask(&Ask { flag, number, names: vec![ALBUM.into()], ..ask(Word::Place, "Photos", "In") }).1.unwrap()).0
}

/// Before Transmission's own files go, the owner must have exactly these, and not others with the same names and sizes
#[test]
fn only_the_same_files_count() {
    for copy in [false, true] {
        let n = album("same", copy);
        let what = album_step(&n, step::MAKE, 0);
        album_step(&n, step::NAME, what);
        assert_eq!(album_step(&n, step::CHECK, what), 1, "copy {copy}");
        // Where it was put, and after somebody has moved all of it
        for at in ["Photos/In/Album", "Photos/Album"] {
            let _ = fs::rename(n.at("Photos/In/Album"), n.at(at));
            assert_eq!(n.tree(at), ["1.mp3", "2.mp3"]);
            fs::remove_file(n.at(at).join("1.mp3")).unwrap();
            n.put(&format!("{at}/1.mp3"), "others");
            assert_eq!(album_step(&n, step::CHECK, what), 2, "copy {copy}, {at}");
        }
    }
}

/// A torrent without a name has its files side by side. All of them are handed over, or Transmission's own ones must stay
#[test]
fn a_download_without_a_name() {
    for copy in [false, true] {
        let n = album("noname", copy);
        let from = format!(".feather/torrents/open/files/{ALBUM}");
        fs::remove_dir_all(n.at(&format!("{from}/Album"))).unwrap();
        for f in ["1.txt", "2.txt", "sub/3.txt"] {
            n.put(&format!("{from}/{f}"), "loaded");
            fs::set_permissions(n.at(&format!("{from}/{f}")), fs::Permissions::from_mode(if copy { 0o666 } else { 0o664 })).unwrap();
        }
        let what = album_step(&n, step::MAKE, 0);
        assert_eq!(album_step(&n, step::NAME, what), what);
        assert_eq!(n.tree(&format!("Photos/In/{ALBUM}")), ["1.txt", "2.txt", "sub/", "sub/3.txt"]);
        assert_eq!(album_step(&n, step::CHECK, what), 1);
        fs::remove_file(n.at(&format!("Photos/In/{ALBUM}/1.txt"))).unwrap();
        assert_eq!(album_step(&n, step::CHECK, what), 2);
    }
}

/// As after a start: the disk is there, and the album is on the list
fn on_the_list(n: &Nas, more: &str) {
    for (f, text) in [("proc/self/mountinfo", "1 2 3 / /srv/data rw\n"), ("run/feather/x", "")] {
        fs::create_dir_all(n.0.root.join(f).parent().unwrap()).unwrap();
        fs::write(n.0.root.join(f), text).unwrap();
    }
    n.put(".feather/torrents/open/list", &format!(r#"{{"list":[{{"id":"{ALBUM}","share":"Photos","path":"In",{more}}}]}}"#));
}

/// The power fails while Transmission deletes its own files, at each step of that. Before, it moves them into a closed folder. The next
/// start brings it to its end: nobody is asked, nothing is left, and the owner keeps all. Without a name, with one, and a single file
#[test]
fn deleted_by_half() {
    let dir = format!(".feather/torrents/open/files/{ALBUM}");
    let closed = format!("{dir}/Any__aB3xYz");
    for (copy, files) in [&["1.txt", "2.txt", "sub/3.txt"][..], &["Album/1.txt", "Album/sub/2.txt"], &["film.mkv"]].into_iter().flat_map(|f| [(false, f), (true, f)]) {
        let last = 2 * files.len() + 2;
        for cut in 0..=last {
            let n = album("half", copy);
            fs::remove_dir_all(n.at(&format!("{dir}/Album"))).unwrap();
            for f in files {
                n.put(&format!("{dir}/{f}"), f);
                fs::set_permissions(n.at(&format!("{dir}/{f}")), fs::Permissions::from_mode(if copy { 0o666 } else { 0o664 })).unwrap();
            }
            let what = album_step(&n, step::MAKE, 0);
            album_step(&n, step::NAME, what);
            let have = || n.tree("Photos/In").into_iter().map(|f| (n.text(&format!("Photos/In/{f}")), f)).collect::<Vec<_>>();
            let before = have();
            if cut > 0 {
                fs::create_dir(n.at(&closed)).unwrap();
                fs::set_permissions(n.at(&closed), fs::Permissions::from_mode(0o700)).unwrap();
            }
            for f in files.iter().take(cut.saturating_sub(1)) {
                fs::create_dir_all(n.at(&format!("{closed}/{f}")).parent().unwrap()).unwrap();
                fs::rename(n.at(&format!("{dir}/{f}")), n.at(&format!("{closed}/{f}"))).unwrap();
            }
            for f in files.iter().take(cut.saturating_sub(1 + files.len())) {
                fs::remove_file(n.at(&format!("{closed}/{f}"))).unwrap();
            }
            if cut == last {
                fs::remove_dir_all(n.at(&closed)).unwrap();
            }
            on_the_list(&n, &format!(r#""stage":"ready","ino":{what}"#));
            n.put(".feather/torrents/open/running", "yes\n");
            crate::torrents::prepare(&n.0, "open").unwrap();
            let why = format!("{files:?}, copy {copy}, step {cut}");
            assert_eq!(album_step(&n, step::CHECK, what), 1, "{why}");
            assert_eq!(n.has(&dir), cut == 0 || cut == last, "{why}");
            assert_eq!(have(), before, "{why}");
        }
    }
}

/// Whatever Transmission takes gets all the way into the folder, also with as many folders in each other as the patch for it allows
#[test]
fn the_deepest_download() {
    let patch = "../../parts/torrents/patches/transmission-feather/0006-not-too-many-folders-in-each-other.patch";
    let patch = fs::read_to_string(PathBuf::from(env!("CARGO_MANIFEST_DIR")).join(patch)).unwrap();
    let most = patch.lines().filter(|l| l.starts_with('+')).find_map(|l| l.split("'/') > ").nth(1)?.trim_end_matches(')').parse().ok()).unwrap();
    let n = album("deep", false);
    let file = format!("Album/{}3.mp3", "a/".repeat(most));
    n.put(&format!(".feather/torrents/open/files/{ALBUM}/{file}"), "deep");
    on_the_list(&n, r#""stage":"loading""#);
    let me = fs::metadata(&n.0.root).unwrap();
    for f in ["passwd", "group"] {
        fs::write(n.0.root.join("etc").join(f), format!("feather-files:x:{}:{}::/:/bin/false\n", if f == "group" { me.gid() } else { me.uid() }, me.gid())).unwrap();
    }
    crate::torrents::begin(&n.0).unwrap();
    crate::torrents::run(&n.0, &feather_common::torrents::Do::Take { id: ALBUM.into() }).unwrap();
    let list = n.text(".feather/torrents/open/list");
    assert!(list.contains("\"taken\""), "{most} folders: {list}");
    let what = album_step(&n, step::MAKE, 0);
    album_step(&n, step::NAME, what);
    assert_eq!((n.text(&format!("Photos/In/{file}")).as_str(), album_step(&n, step::CHECK, what)), ("deep", 1));
}

/// A large film goes to the other disk. Whoever asks hears in time that it goes on, or nobody would know how it has ended
#[test]
fn news_from_a_large_copy() {
    let n = album("large", true);
    let dir = n.at(&format!(".feather/torrents/open/files/{ALBUM}"));
    fs::remove_dir_all(dir.join("Album")).unwrap();
    // Nothing but a hole, which is copied as zeros
    let film = fs::File::create(dir.join("film.mkv")).unwrap();
    film.set_len(40 << 20).unwrap();
    film.set_permissions(fs::Permissions::from_mode(0o666)).unwrap();
    let (news, r) = n.ask(&Ask { flag: step::MAKE, number: 0, names: vec![ALBUM.into()], ..ask(Word::Place, "Photos", "In") });
    assert_eq!((news.len(), r.is_ok()), (3, true), "one for each 16 MB");
}

/// What a hand-over has left behind when it broke off can be opened by everybody. What they put in there is not ours
#[test]
fn a_hidden_rest_takes_nothing_with_it() {
    for (copy, flag) in [(false, step::MAKE), (true, step::MAKE), (false, step::UNDO), (true, step::UNDO)] {
        let n = album(if flag == step::MAKE { "rest" } else { "undone" }, copy);
        let hidden = format!("Photos/In/.feather-{}", &ALBUM[..16]);
        // Nobody has noted what this has made
        album_step(&n, step::MAKE, 0);
        n.put(&format!("{hidden}/deep/mine.txt"), "mine");
        fs::remove_file(n.at(&format!("{hidden}/1.mp3"))).unwrap();
        n.put(&format!("{hidden}/1.mp3"), "others");
        let what = album_step(&n, flag, 0);
        if flag == step::MAKE {
            album_step(&n, step::NAME, what);
            assert_eq!([n.text("Photos/In/Album/1.mp3"), n.text("Photos/In/Album/2.mp3")], ["loaded", "loaded"]);
        }
        let all = n.tree("Photos/In");
        let texts: Vec<String> = all.iter().filter(|f| !f.ends_with('/')).map(|f| n.text(&format!("Photos/In/{f}"))).collect();
        for want in ["mine", "others"] {
            assert!(texts.iter().any(|t| t == want), "\"{want}\" is gone. Copy {copy}, step {flag}: {all:?}");
        }
        assert!(all.iter().all(|f| !f.starts_with(".feather")), "somebody has to find it: {all:?}");
    }
}

#[test]
fn finished_downloads() {
    const ID: &str = "0123456789abcdef0123456789abcdef01234567";
    let n = Nas::new("place");
    let from = format!(".feather/torrents/open/files/{ID}");
    // The answer begins with the number on the disk
    let go = |to: &str, flag: u8, number: u64| {
        let b = n.ask(&Ask { flag, number, names: vec![ID.into()], ..ask(Word::Place, "Photos", to) }).1?;
        let (what, _, _, name) = placed(&b);
        Ok::<_, String>((what, name))
    };
    let place = |to: &str| {
        let made = go(to, step::MAKE, 0)?.0;
        let (ino, name) = go(to, step::NAME, made)?;
        assert_eq!((ino, ino >> 32), (made, fs::symlink_metadata(n.at("Photos").join(to).join(&name)).unwrap().ino() & 0xffff_ffff));
        Ok::<_, String>(name)
    };
    fs::create_dir_all(n.0.root.join("etc/feather")).unwrap();
    fs::write(n.0.root.join("etc/feather/torrents.network"), "open").unwrap();
    assert!(place("").is_err(), "there is nothing yet");

    // A folder with everything in it. The files are the same ones, so they need no space twice
    n.put(&format!("{from}/Song.Book/a/1.mp3"), "one");
    n.put(&format!("{from}/Song.Book/2.mp3"), "two");
    // As `torrents take` leaves them
    for f in ["a/1.mp3", "2.mp3"] {
        fs::set_permissions(n.at(&format!("{from}/Song.Book/{f}")), fs::Permissions::from_mode(0o664)).unwrap();
    }
    fs::create_dir_all(n.at("Photos/In")).unwrap();
    // As the service makes it: nobody but root can list what is in the folder of the downloads. (For root itself this says nothing)
    let home = n.at(".feather/torrents");
    let mode = |m| fs::set_permissions(&home, fs::Permissions::from_mode(m)).unwrap();
    mode(0o110);
    let r = place("In");
    mode(0o755);
    assert_eq!(r.unwrap(), "Song.Book");
    assert_eq!(n.tree("Photos/In"), ["Song.Book/", "Song.Book/2.mp3", "Song.Book/a/", "Song.Book/a/1.mp3"]);
    assert_eq!(fs::metadata(n.at("Photos/In/Song.Book/2.mp3")).unwrap().nlink(), 2);
    assert_eq!(fs::metadata(n.at("Photos/In/Song.Book/a")).unwrap().permissions().mode() & 0o777, 0o775);
    // The name is taken now, also in other letters. Something that a power cut has left behind is cleaned up
    n.put(&format!("Photos/In/.feather-{}/old", &ID[..16]), "half");
    fs::rename(n.at("Photos/In/Song.Book"), n.at("Photos/In/song.book")).unwrap();
    assert_ne!(place("In").unwrap().to_lowercase(), "song.book");
    assert!(n.tree("Photos/In").iter().all(|p| !p.starts_with(".feather")), "{:?}", n.tree("Photos/In"));

    // One single file
    fs::remove_dir_all(n.at(&from)).unwrap();
    n.put(&format!("{from}/film.mkv"), "film");
    n.put("Photos/film.mkv", "another");
    assert_eq!(place("").unwrap(), "film (2).mkv");
    assert_eq!((n.text("Photos/film (2).mkv").as_str(), n.text("Photos/film.mkv").as_str()), ("film", "another"));

    fs::set_permissions(n.at(&format!("{from}/film.mkv")), fs::Permissions::from_mode(0o664)).unwrap();
    // Whatever breaks off in between, it is there once. The first step has not come to the list: again from the beginning
    let hidden = n.at(&format!("Photos/In/.feather-{}", &ID[..16]));
    let films = || n.tree("Photos/In").into_iter().filter(|f| f.contains("film")).collect::<Vec<_>>();
    go("In", step::MAKE, 0).unwrap();
    assert!(films().is_empty() && hidden.exists(), "nobody sees it before");
    let (ino, _) = go("In", step::MAKE, 0).unwrap();
    // The name has not come to the list: what is there already is only named, also if somebody has renamed it
    assert_eq!(go("In", step::NAME, ino).unwrap(), (ino, "film.mkv".into()));
    assert_eq!(go("In", step::NAME, ino).unwrap(), (ino, "film.mkv".into()));
    fs::rename(n.at("Photos/In/film.mkv"), n.at("Photos/In/my film.mkv")).unwrap();
    assert_eq!(go("In", step::NAME, ino).unwrap(), (ino, "my film.mkv".into()));
    assert_eq!(go("In", step::UNDO, ino).unwrap().0, ino);
    assert_eq!(films(), ["my film.mkv"]);
    // Moved away since. And nothing of it anywhere: then the owner has to say what he wants
    fs::rename(n.at("Photos/In/my film.mkv"), n.at("Photos/mine.mkv")).unwrap();
    assert_eq!(go("In", step::NAME, ino).unwrap(), (ino, "mine.mkv".into()));
    fs::remove_file(n.at("Photos/mine.mkv")).unwrap();
    fs::remove_file(n.at("Photos/film (2).mkv")).unwrap();
    assert_eq!(go("In", step::NAME, ino).unwrap(), (0, String::new()));
    // Another folder was chosen before it had its name
    let (ino, _) = go("In", step::MAKE, 0).unwrap();
    assert_eq!(go("In", step::UNDO, ino).unwrap().0, 0);
    assert!(!hidden.exists() && films().is_empty());
    assert_eq!(place("").unwrap(), "film (2).mkv");

    // Something that is still open for writing gets a file of its own, which stays as it is
    let film = n.at(&format!("{from}/film.mkv"));
    fs::set_permissions(&film, fs::Permissions::from_mode(0o664)).unwrap();
    let mut late = fs::OpenOptions::new().append(true).open(&film).unwrap();
    let name = place("").unwrap();
    std::io::Write::write_all(&mut late, b" and more").unwrap();
    assert_eq!((name.as_str(), n.text("Photos/film (3).mkv").as_str()), ("film (3).mkv", "film"));
    assert_eq!(fs::metadata(n.at("Photos/film (3).mkv")).unwrap().nlink(), 1);
    drop(late);

    // Called like the recycle bin: at the top it would be taken for it, in a folder it is a name like any other
    fs::remove_file(n.at(&format!("{from}/film.mkv"))).unwrap();
    for name in ["Recycle bin", "recycle BIN"] {
        n.put(&format!("{from}/{name}/a.txt"), "a");
        let _ = fs::remove_dir_all(n.at("Photos/Recycle bin"));
        let got = place("").unwrap();
        assert!(got.to_lowercase() != "recycle bin" && !n.at("Photos/Recycle bin").exists(), "{got}");
        assert_eq!(n.text(&format!("Photos/{got}/a.txt")), "a");
        assert_eq!(place("In").unwrap(), if name == "Recycle bin" { "Recycle bin" } else { "recycle BIN (2)" });
        fs::remove_dir_all(n.at(&format!("{from}/{name}"))).unwrap();
    }
    n.put(&format!("{from}/film.mkv"), "film");

    // Not into the bin, not into folders that are not there, nothing that leads out, and no other numbers
    assert!(place("Recycle bin").is_err() && place("nope").is_err() && place("../Documents").is_err());
    for id in ["", "..", "../../../../Documents", &ID.to_uppercase()] {
        assert!(n.with_name(Word::Place, "Photos", "", id).is_err(), "{id:?}");
    }
    fs::remove_file(n.at(&format!("{from}/film.mkv"))).unwrap();
    symlink("/etc/passwd", n.at(&format!("{from}/film.mkv"))).unwrap();
    assert!(place("In").is_err());
    // Only what belongs to the way that is chosen
    fs::write(n.0.root.join("etc/feather/torrents.network"), "vpn").unwrap();
    assert!(place("In").is_err());
}

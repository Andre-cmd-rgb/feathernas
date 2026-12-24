//! Made-up files for `--demo` and for tests. They live in memory. Not part of the program for the NAS.

use crate::files::{good_name, Arriving, Content, Delete, Done, Entry, How, Name, Opened, Report, Rights, Spot, Store, Sum, Visit};
use crate::undo::{Moves, Portion};
use feather_common::shares::{Access, Level, BIN};
use feather_common::Res;
use std::io::{self, Cursor, Write};
use std::sync::{Mutex, MutexGuard};
use std::time::{Duration, Instant};

/// 24 December 2026, 11:00
const NOW: i64 = 1_798_110_000;
const DAY: i64 = 86_400;
/// A made-up film of 2 GB would only fill the disk of whoever tries the demo
const SENT_AT_MOST: u64 = 1 << 20;
const KEPT_AT_MOST: usize = 4 << 20;
/// An upload takes as long as it would on a network cable, so that one can see it
const BYTES_PER_SECOND: u64 = 60_000_000;

#[derive(Clone, Default)]
struct Node {
    e: Entry,
    kids: Vec<Node>,
    data: Vec<u8>,
    /// Rules of its own
    rules: Option<Access>,
}

impl Node {
    fn dir(name: &str, days: i64, kids: Vec<Node>) -> Node {
        Node { e: Entry { name: name.into(), dir: true, time: NOW - days * DAY, ..Default::default() }, kids, ..Default::default() }
    }

    fn file(name: impl Into<Name>, days: i64, size: u64) -> Node {
        let time = NOW - days * DAY - (size % 40_000) as i64;
        Node { e: Entry { name: name.into(), time, size, ..Default::default() }, ..Default::default() }
    }

    fn kid(&self, n: &[u8]) -> Option<usize> {
        self.kids.iter().position(|k| k.e.name == n)
    }

    fn sum(&self, me: &str, s: &mut Sum) {
        for k in &self.kids {
            if !k.e.dir {
                s.files += 1;
                s.bytes += k.e.size;
            } else if k.open_to(me) {
                s.folders += 1;
                k.sum(me, s);
            }
        }
    }

    /// Only what its own rules say. Those above were looked at before
    fn open_to(&self, me: &str) -> bool {
        self.rules.as_ref().is_none_or(|r| r.iter().any(|(u, l)| u == me && *l != Level::None))
    }
}

/// `IMG_0412.jpg` and so on
fn photos(first: u64, count: u64, days: i64) -> Vec<Node> {
    let size = |i: u64| 1_900_000 + (i * 2_654_435_761 % 4_100_000);
    (first..first + count).map(|i| Node::file(format!("IMG_{i:04}.jpg"), days + ((count - (i - first)) / 40) as i64, size(i))).collect()
}

fn first_files() -> Vec<(String, Node)> {
    let (dir, file) = (Node::dir, |n: &str, d, s| Node::file(n, d, s));
    let only_me = |mut n: Node| {
        n.rules = Some(vec![("dad".into(), Level::None), ("robin".into(), Level::Write), ("sam".into(), Level::None)]);
        n
    };
    let text = |n: &str, d, t: &str| {
        let mut n = Node::file(n, d, t.len() as u64);
        n.data = t.into();
        n
    };
    let odd = vec![
        text("<img src=x onerror=alert(1)>.txt", 3, "This name would be a problem if the page took it for HTML.\n"),
        text("two\nlines.txt", 3, "There is a line break in this name.\n"),
        text("photo\u{202e}gpj.exe", 3, "This name uses a mark that turns the direction of writing, to look like a photo.\n"),
        Node { data: b"This name is not UTF-8.\n".to_vec(), ..Node::file(&b"caf\xe9 1998.txt"[..], 3, 24) },
        text("שלום עולם.txt", 3, "Written from right to left.\n"),
        text("日本の写真 😀.txt", 3, "Names in any language.\n"),
        text("..\\..\\up.txt", 3, "Windows would take this name for a path.\n"),
        text(&"long name ".repeat(24), 3, "A very long name.\n"),
        dir("Empty", 3, vec![]),
    ];
    let photos_ = vec![
        dir("2024", 340, vec![dir("Norway", 480, photos(1, 312, 480)), dir("Birthday dad", 430, photos(320, 84, 430))]),
        dir("2025", 60, vec![dir("Garden", 210, photos(410, 41, 210)), dir("Lisbon", 95, photos(460, 268, 95)), file("Lisbon, best of.zip", 90, 412_000_000)]),
        dir("2026", 2, vec![dir("Christmas", 0, photos(900, 24, 0)), dir("New bike", 70, photos(740, 12, 70))]),
        dir("Old camera, 100,000 photos", 900, photos(10_000, 100_000, 900)),
        file("Wallpaper.png", 12, 8_400_000),
    ];
    let documents = vec![
        dir("House", 33, vec![file("Floor plan.pdf", 700, 2_300_000), file("Insurance 2026.pdf", 40, 640_000), file("Heating, manual.pdf", 800, 11_800_000)]),
        dir("Taxes", 20, vec![dir("2024", 420, vec![file("Tax return 2024.pdf", 420, 1_100_000)]), dir("2025", 50, vec![file("Tax return 2025.pdf", 50, 1_200_000), file("Receipts.zip", 51, 38_000_000)])]),
        dir("Strange names", 3, odd),
        file("Budget 2026.xlsx", 1, 48_200),
        file("Letter to the bank.docx", 9, 31_400),
        text("Shopping list.txt", 0, "Bread\nCheese\nTangerines\n"),
        file("Recipes.pdf", 260, 5_600_000),
    ];
    let mb = 1_000_000;
    let films = vec![
        dir("Christmas 2026", 0, (1..=24).map(|i| Node::file(format!("Day {i}.mp4"), (24 - i as i64).max(0), 96 * mb + i * 3_100_000)).collect()),
        dir("Holidays", 12, (1..=31).map(|i| Node::file(format!("Clip {i:02}.mp4"), 12 + i as i64, 640 * mb + i * 41_000_000)).collect()),
        only_me(dir("Private", 21, photos(7000, 18, 21))),
        dir("To sort", 26, (1..=57).map(|i| Node::file(format!("VID_{:04}.mov", i * 7), 26 + i as i64, 44 * mb + i * 2_700_000)).collect()),
        file("beach.mp4", 132, 1_800 * mb),
        file("birthday.mp4", 144, 940 * mb),
        text("notes.txt", 145, "Which films are still missing?\n"),
    ];
    vec![("Photos".into(), dir("", 0, photos_)), ("Documents".into(), dir("", 0, documents)), ("Films".into(), dir("", 0, films))]
}

/// Name, folder on the disk, access and recycle bin of a share, from the made-up settings
pub type DemoShare = (String, String, Access, bool);
/// By the last part of the path of a share, which stays when the share gets another name
type Tree = Vec<(String, Node)>;

pub struct DemoFiles {
    start: Instant,
    tree: Mutex<Tree>,
    shares: Box<dyn Fn() -> Vec<DemoShare> + Send + Sync>,
}

const GONE: &str = "It is not there any more. Somebody may have moved or deleted it.";
const TAKEN: &str = "There is already something with that name.";

fn walk_to<'a>(n: &'a mut Node, path: &[Name]) -> Option<&'a mut Node> {
    path.iter().try_fold(n, |n, p| {
        let i = n.kid(p)?;
        Some(&mut n.kids[i])
    })
}

/// `a.txt` becomes `a (2).txt`, or the next number that is free
fn free_name(dir: &Node, name: &[u8]) -> Name {
    let dot = name.iter().rposition(|b| *b == b'.').filter(|i| *i > 0 && name.len() - i <= 16).unwrap_or(name.len());
    let numbered = (2..).map(|i| [&name[..dot], format!(" ({i})").as_bytes(), &name[dot..]].concat());
    std::iter::once(name.to_vec()).chain(numbered).find(|n| dir.kid(n).is_none()).unwrap()
}

impl DemoFiles {
    pub fn new(shares: impl Fn() -> Vec<DemoShare> + Send + Sync + 'static) -> DemoFiles {
        DemoFiles { start: Instant::now(), tree: Mutex::new(first_files()), shares: Box::new(shares) }
    }

    fn now(&self) -> i64 {
        NOW + self.start.elapsed().as_secs() as i64
    }

    fn share(&self, at: &Spot) -> Res<(String, Access, bool)> {
        let s = (self.shares)().into_iter().find(|s| s.0 == at.share).ok_or("That folder does not exist any more.")?;
        Ok((s.1.rsplit('/').next().unwrap_or("").to_string(), s.2, s.3))
    }

    /// The tree with the folder of this share in it, and its place in the list
    fn root(&self, at: &Spot) -> Res<(MutexGuard<'_, Tree>, usize)> {
        let (folder, _, bin) = self.share(at)?;
        let mut t = self.tree.lock().unwrap();
        let i = t.iter().position(|(n, _)| *n == folder).unwrap_or_else(|| {
            t.push((folder, Node::dir("", 0, vec![])));
            t.len() - 1
        });
        let root = &mut t[i].1;
        match root.kid(BIN.as_bytes()) {
            None if bin => root.kids.push(Node::dir(BIN, 0, vec![])),
            Some(k) if !bin => drop(root.kids.remove(k)),
            _ => {}
        }
        Ok((t, i))
    }

    fn with<T>(&self, at: &Spot, f: impl FnOnce(&mut Node) -> Res<T>) -> Res<T> {
        let (mut t, i) = self.root(at)?;
        f(walk_to(&mut t[i].1, &at.path).ok_or(GONE)?)
    }

    /// `folder access` and `folder same`. `rules` are for this path in the share
    pub fn set_rules(&self, share: &str, path: &str, rules: Option<Access>) -> Res<()> {
        let at = Spot { share: share.into(), path: path.split('/').map(|p| p.as_bytes().to_vec()).collect() };
        self.with(&at, |n| {
            if !n.e.dir {
                return Err("Only folders have rules.".into());
            }
            n.rules = rules;
            Ok(())
        })
    }

    fn parent(at: &Spot) -> (Spot, &[u8]) {
        let (last, up) = at.path.split_last().expect("never the share itself");
        (Spot { share: at.share.clone(), path: up.to_vec() }, last)
    }

    /// Takes a node out and puts it into another folder, which is made if it is missing
    fn put(&self, from: &Spot, to: &Spot, number: bool) -> Res<Name> {
        let (up, name) = Self::parent(from);
        let node = self.with(&up, |d| d.kid(name).map(|i| d.kids.remove(i)).ok_or(GONE.into()))?;
        let back = node.clone();
        let (into, name) = Self::parent(to);
        let r = self.with(&Spot { share: to.share.clone(), path: vec![] }, |mut d| {
            for p in &into.path {
                let i = d.kid(p).unwrap_or_else(|| {
                    d.kids.push(Node { e: Entry { name: p.clone(), dir: true, time: NOW, ..Default::default() }, ..Default::default() });
                    d.kids.len() - 1
                });
                d = &mut d.kids[i];
            }
            if !number && d.kid(name).is_some() {
                return Err(TAKEN.into());
            }
            let mut node = node;
            node.e.name = free_name(d, name);
            let name = node.e.name.clone();
            d.kids.push(node);
            Ok(name)
        });
        if r.is_err() {
            self.with(&up, |d| {
                d.kids.push(back);
                Ok(())
            })?;
        }
        r
    }
}

impl Store for DemoFiles {
    fn rights(&self, at: &Spot) -> Res<Rights> {
        let mut r = Rights { access: self.share(at)?.1, ..Default::default() };
        let (t, i) = self.root(at)?;
        let mut n = &t[i].1;
        for (k, p) in at.path.iter().enumerate() {
            n = &n.kids[n.kid(p).ok_or(GONE)?];
            if !n.e.dir {
                break;
            }
            // Closed above is closed below
            for (u, l) in &r.access {
                if *l == Level::None && !r.shut.iter().any(|s| s.0 == *u) {
                    r.shut.push((u.clone(), at.path[..k].join(&b'/')));
                }
            }
            (r.own, r.rules, r.unknown) = (n.rules.is_some(), vec![], 0);
            if let Some(rules) = &n.rules {
                r.from = at.path[..=k].join(&b'/');
                let known = |u: &String| r.access.iter().any(|a| a.0 == *u);
                r.unknown = rules.iter().filter(|x| !known(&x.0)).count();
                let level = |u: &String| rules.iter().find(|x| x.0 == *u).map_or(Level::None, |x| x.1);
                let shut = |u: &String| r.shut.iter().any(|s| s.0 == *u);
                // Somebody who was added later is not in the list
                r.access = r.access.iter().map(|(u, _)| (u.clone(), if shut(u) { Level::None } else { level(u) })).collect();
                r.rules = r.access.iter().map(|(u, _)| (u.clone(), level(u))).collect();
            }
        }
        Ok(r)
    }

    fn free(&self, _: &Spot) -> Option<u64> {
        Some(727_400_000_000)
    }

    fn look(&self, at: &Spot) -> Res<Entry> {
        let sent = |n: &Node| Entry { size: content(n).len() as u64, ..n.e.clone() };
        self.with(at, |n| Ok(if n.e.dir { n.e.clone() } else { sent(n) }))
    }

    fn list(&self, at: &Spot, each: &mut dyn FnMut(&Entry) -> bool) -> Res<()> {
        let mut all = self.with(at, |n| Ok(n.kids.iter().map(|k| (k.rules.is_some(), k.e.clone())).collect::<Vec<_>>()))?;
        for (_, e) in all.iter_mut().filter(|a| a.0) {
            e.rights = Some(Box::new(self.rights(&at.with(&e.name))?));
        }
        let _ = all.iter().map(|a| &a.1).all(each);
        Ok(())
    }

    fn count(&self, me: &str, at: &Spot, tell: &mut dyn FnMut(Sum) -> bool) -> Res<Sum> {
        let mut all = Sum::default();
        self.with(at, |n| {
            n.sum(me, &mut all);
            Ok(())
        })?;
        // A disk needs a moment too
        for i in 1..=4 {
            if all.files < 1000 {
                break;
            }
            std::thread::sleep(Duration::from_millis(260));
            if !tell(Sum { files: all.files / 5 * i, folders: all.folders, bytes: all.bytes / 5 * i }) {
                return Err("Stopped.".into());
            }
        }
        Ok(all)
    }

    fn mkdir(&self, at: &Spot) -> Res<()> {
        let (up, name) = Self::parent(at);
        let time = self.now();
        self.with(&up, |d| {
            if d.kid(name).is_some() {
                return Err(TAKEN.into());
            }
            d.kids.push(Node { e: Entry { name: name.to_vec(), dir: true, time, ..Default::default() }, ..Default::default() });
            Ok(())
        })
    }

    fn rename(&self, from: &Spot, to: &Spot) -> Res<()> {
        self.put(from, to, false).map(|_| ())
    }

    fn delete(&self, _: &str, at: &Spot, names: &[Name], how: Delete, moves: &mut Moves, tell: &mut dyn FnMut(u64) -> bool) -> Res<Report> {
        if how.bin && !self.share(at)?.2 {
            return Err("This folder has no recycle bin.".into());
        }
        fn rules(n: &Node) -> bool {
            n.rules.is_some() || n.kids.iter().any(rules)
        }
        if !how.bin && !how.sure && self.with(at, |d| Ok(d.kids.iter().any(|k| names.contains(&k.e.name) && rules(k))))? {
            return Ok(Report { ask: Some("There are folders with rules of their own in this. Delete them for good as well?".into()), left: vec![] });
        }
        let mut report = Report::default();
        for (n, name) in names.iter().enumerate() {
            let mut into = at.clone();
            into.path.insert(0, BIN.into());
            let r = if how.bin {
                self.put(&at.with(name), &into.with(name), true).map(|now| moves.push(&at.share, &into.with(&now).inside(), &at.with(name).inside(), b""))
            } else {
                self.with(at, |d| d.kid(name).map(|i| drop(d.kids.remove(i))).ok_or(GONE.into()))
            };
            if let Err(e) = r {
                report.left.push((name.clone(), e.into_owned()));
            }
            if !tell(n as u64 + 1) {
                return Err("Stopped.".into());
            }
        }
        Ok(report)
    }

    fn restore(&self, _: &str, p: &Portion, _: bool) -> Res<Report> {
        let mut report = Report::default();
        for [now, before, _] in &p.names {
            let to = Spot::new(&p.share, &p.before).with(if before.is_empty() { now } else { before });
            if let Err(e) = self.put(&Spot::new(&p.share, &p.now).with(now), &to, true) {
                report.left.push((now.clone(), e.into_owned()));
            }
        }
        Ok(report)
    }

    fn open(&self, at: &Spot) -> Res<Opened> {
        self.with(at, |n| {
            let data = content(n);
            let entry = Entry { size: data.len() as u64, ..n.e.clone() };
            Ok(Opened { tag: format!("{:x}-{:x}", entry.size, entry.time), entry, content: Content::Memory(Cursor::new(data)) })
        })
    }

    fn walk(&self, me: &str, at: &Spot, visit: &mut Visit) -> io::Result<Vec<(Name, String)>> {
        fn go(me: &str, n: &Node, below: &mut Vec<Name>, visit: &mut Visit) -> io::Result<()> {
            if !n.e.dir {
                let data = content(n);
                let e = Entry { size: data.len() as u64, ..n.e.clone() };
                return visit(below, &e, Some(Content::Memory(Cursor::new(data))));
            }
            if !n.open_to(me) {
                return Ok(());
            }
            visit(below, &n.e, None)?;
            for k in &n.kids {
                below.push(k.e.name.clone());
                go(me, k, below, visit)?;
                below.pop();
            }
            Ok(())
        }
        let top = self.with(at, |n| Ok(n.clone())).map_err(io::Error::other)?;
        go(me, &top, &mut vec![], visit).map(|()| vec![])
    }

    fn create<'a>(&'a self, at: &Spot, _: u64) -> Res<Box<dyn Arriving + 'a>> {
        assert!(good_name(at.path.last().map_or(b"", |n| n)));
        Ok(Box::new(Arrives { files: self, at: at.clone(), size: 0, data: vec![], start: Instant::now() }))
    }
}

/// What the demo sends: the text that belongs to the file, or a made-up one
fn content(n: &Node) -> Vec<u8> {
    let line = b"This is a made-up file of the featherNAS demo.\n";
    if n.data.len() as u64 == n.e.size {
        return n.data.clone();
    }
    let len = n.e.size.min(SENT_AT_MOST) as usize;
    let mut v = line.repeat(len / line.len() + 1);
    v.truncate(len);
    v
}

struct Arrives<'a> {
    files: &'a DemoFiles,
    at: Spot,
    size: u64,
    data: Vec<u8>,
    start: Instant,
}

impl Write for Arrives<'_> {
    fn write(&mut self, b: &[u8]) -> io::Result<usize> {
        self.size += b.len() as u64;
        if self.data.len() + b.len() <= KEPT_AT_MOST {
            self.data.extend_from_slice(b);
        }
        let due = Duration::from_micros(self.size * 1_000_000 / BYTES_PER_SECOND);
        std::thread::sleep(due.saturating_sub(self.start.elapsed()));
        Ok(b.len())
    }

    fn flush(&mut self) -> io::Result<()> {
        Ok(())
    }
}

impl Arriving for Arrives<'_> {
    fn finish(self: Box<Self>, how: How, time: Option<i64>) -> Res<Done> {
        let (up, name) = DemoFiles::parent(&self.at);
        let name = name.to_vec();
        let taken = self.files.look(&self.at).is_ok();
        if taken && how == How::New {
            return Ok(Done::Taken);
        }
        if taken && how == How::Replace {
            let bin = self.files.share(&self.at)?.2 && !self.at.in_bin();
            self.files.delete("", &up, std::slice::from_ref(&name), Delete { bin, sure: true }, &mut Moves::default(), &mut |_| true)?;
        }
        let e = Entry { time: time.unwrap_or_else(|| self.files.now()), size: self.size, ..Default::default() };
        self.files.with(&up, |d| {
            let name = free_name(d, &name);
            d.kids.push(Node { e: Entry { name: name.clone(), ..e }, data: self.data, ..Default::default() });
            Ok(Done::Yes(name))
        })
    }
}

//! Made-up files for `--demo` and for tests. They live in memory. Not part of the program for the NAS.

use crate::files::{good_name, shown_as, Arriving, Content, Delete, Done, Entry, How, Name, Opened, Report, Rights, Spot, Store, Sum, Visit};
use crate::undo::{Moves, Portion};
use feather_common::files::{Found, Stick};
use feather_common::shares::{Access, Level, BIN};
use feather_common::Res;
use std::collections::{HashMap, HashSet};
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
    /// When it was moved into the recycle bin, and by whom
    deleted: i64,
    who: Option<String>,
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

    /// Windows takes `a.txt` and `A.TXT` for the same file, so the NAS does too. The demo knows only the letters A to Z
    fn like(&self, n: &[u8]) -> Option<usize> {
        self.kid(n).or_else(|| self.kids.iter().position(|k| k.e.name.eq_ignore_ascii_case(n)))
    }

    /// Two folders become one, everything else gets a number if its name is taken. Returns the name it has now
    fn take(&mut self, mut n: Node) -> Name {
        if let Some(i) = self.like(&n.e.name).filter(|i| n.e.dir && self.kids[*i].e.dir) {
            let old = &mut self.kids[i];
            n.kids.into_iter().for_each(|k| drop(old.take(k)));
            return old.e.name.clone();
        }
        n.e.name = free_name(self, &n.e.name);
        let name = n.e.name.clone();
        self.kids.push(n);
        name
    }

    /// A folder in here, or this one itself, that this person may not change
    fn not_mine(&self, me: &str) -> Option<&Node> {
        let mine = self.rules.as_ref().is_none_or(|r| r.iter().any(|(u, l)| u == me && *l == Level::Write));
        if mine { self.kids.iter().find_map(|k| k.not_mine(me)) } else { Some(self) }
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

/// Something to open that has a bit of everything the page can show
const PLAN: &str = "\
# Garden plan 2027

What we want to do in the garden **next year**. Add your ideas, *nothing* here is fixed.

## Before spring

- [x] Clean the tools
- [x] Order seeds
- [ ] Repair the fence
  - Three new posts
  - Paint, about 2 litres
- [ ] Ask the neighbours about the old pear tree

## What goes where

| Bed | Plants | Sow in | Sun |
|:---|:---|:---:|---:|
| 1 | Tomatoes, basil | March | 8 h |
| 2 | Carrots, onions | April | 6 h |
| 3 | Beans | May | 6 h |
| 4 | Strawberries | August | 4 h |

> A garden is never finished. That is the best part of it.

## Watering

1. Early in the morning, not at noon
2. Slowly, at the roots
3. Less often, but more at once

The timer in the shed takes one line for each bed:

```
bed 1   06:00   12 min
bed 2   06:15    8 min
```

---

More about sowing: [a calendar for vegetables](https://example.org/calendar). The timer is set with `mode 2`.
";

/// The stick that is plugged into the made-up NAS: its disk, the number of that, and what its shared folder is called
pub const STICK: (&str, &str, &str) = ("sdc", "3", ":usb-sdc1-3");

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
    let gone = |mut n: Node, days: i64, who: &str| {
        (n.deleted, n.who) = (NOW - days * DAY, Some(who.to_string()));
        n
    };
    let photos_ = vec![
        dir(BIN, 0, vec![gone(dir("Screenshots", 3, photos(3000, 9, 40)), 3, "dad"), gone(file("IMG_0903 (blurred).jpg", 200, 2_900_000), 5, "sam")]),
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
        text("Garden plan.md", 5, PLAN),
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
    let stick = vec![
        dir("DCIM", 6, vec![dir("100CANON", 6, photos(1200, 146, 6)), dir("101CANON", 2, photos(1346, 38, 2))]),
        dir("Films", 9, (1..=6).map(|i| Node::file(format!("Clip {i:02}.mp4"), 9, 380 * mb + i * 22_000_000)).collect()),
        file("Tickets.pdf", 30, 420_000),
        file("Wallpaper.png", 80, 6_100_000),
        text("notes.txt", 4, "Copy the photos of the last day as well.\n"),
    ];
    vec![("Photos".into(), dir("", 0, photos_)), ("Documents".into(), dir("", 0, documents)), ("Films".into(), dir("", 0, films)), (STICK.2.into(), dir("", 0, stick))]
}

/// Name, folder on the disk, access and recycle bin of a share, from the made-up settings
pub type DemoShare = (String, String, Access, bool);
/// By the last part of the path of a share, which stays when the share gets another name
type Tree = Vec<(String, Node)>;

pub struct DemoFiles {
    start: Instant,
    tree: Mutex<Tree>,
    shares: Box<dyn Fn() -> Vec<DemoShare> + Send + Sync>,
    /// Asks whether a copy from the stick can begin, and then lets it run and says this at the end
    pub job: Box<dyn Fn(Option<String>) -> Res<()> + Send + Sync>,
}

const GONE: &str = "It is not there any more. Somebody may have moved or deleted it.";
const TAKEN: &str = "There is already something with that name.";

fn walk_to<'a>(n: &'a mut Node, path: &[Name]) -> Option<&'a mut Node> {
    path.iter().try_fold(n, |n, p| {
        let i = n.kid(p)?;
        Some(&mut n.kids[i])
    })
}

/// From the stick into a folder. Counts the files, what was left out, and what got a number
fn bring(d: &mut Node, mut n: Node, both: bool, done: &mut [u64; 3]) {
    if let Some(i) = d.kid(&n.e.name).filter(|i| n.e.dir && d.kids[*i].e.dir) {
        return n.kids.into_iter().for_each(|k| bring(&mut d.kids[i], k, both, done));
    }
    if d.like(&n.e.name).is_some() {
        if !both && !n.e.dir {
            done[1] += 1;
            return;
        }
        done[2] += 1;
        n.e.name = free_name(d, &n.e.name);
    }
    fn files(n: &Node) -> u64 {
        if n.e.dir { n.kids.iter().map(files).sum() } else { 1 }
    }
    done[0] += files(&n);
    d.kids.push(n);
}

/// `a.txt` becomes `a (2).txt`, or the next number that is free
fn free_name(dir: &Node, name: &[u8]) -> Name {
    let dot = name.iter().rposition(|b| *b == b'.').filter(|i| *i > 0 && name.len() - i <= 16).unwrap_or(name.len());
    let numbered = (2..).map(|i| [&name[..dot], format!(" ({i})").as_bytes(), &name[dot..]].concat());
    std::iter::once(name.to_vec()).chain(numbered).find(|n| dir.like(n).is_none()).unwrap()
}

impl DemoFiles {
    pub fn new(shares: impl Fn() -> Vec<DemoShare> + Send + Sync + 'static) -> DemoFiles {
        DemoFiles { start: Instant::now(), tree: Mutex::new(first_files()), shares: Box::new(shares), job: Box::new(|_| Ok(())) }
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

    /// `share empty-bin`, and `bin empty` for each share. Returns how many files are gone, and which folders with rules of their own are still there
    pub fn empty_bin(&self, share: &str, sure: bool) -> Res<(u64, Vec<String>)> {
        // With a yes, only folders with rules go
        fn clean(n: &mut Node, sure: bool, done: &mut (u64, Vec<String>)) {
            n.kids.retain_mut(|k| {
                if sure && k.rules.is_none() {
                    if k.e.dir {
                        let before = done.0;
                        clean(k, true, done);
                        return !k.kids.is_empty() || done.0 == before;
                    }
                    return true;
                }
                if sure {
                    let mut s = Sum::default();
                    count(k, &mut s);
                    done.0 += s.files;
                    return false;
                }
                if !k.e.dir {
                    done.0 += 1;
                    return false;
                }
                if k.rules.is_some() {
                    done.1.push(String::from_utf8_lossy(&k.e.name).into_owned());
                    return true;
                }
                clean(k, false, done);
                !k.kids.is_empty()
            });
        }
        fn count(n: &Node, s: &mut Sum) {
            s.files += !n.e.dir as u64;
            n.kids.iter().for_each(|k| count(k, s));
        }
        let mut done = (0, vec![]);
        self.with(&Spot { share: share.into(), path: vec![BIN.into()] }, |n| {
            clean(n, sure, &mut done);
            Ok(())
        })?;
        Ok(done)
    }

    fn parent(at: &Spot) -> (Spot, &[u8]) {
        let (last, up) = at.path.split_last().expect("never the share itself");
        (Spot { share: at.share.clone(), path: up.to_vec() }, last)
    }

    /// Takes these things out of a folder, all at once: there may be 100,000 of them
    fn pull(&self, at: &Spot, names: &HashSet<&Name>) -> Res<Vec<Node>> {
        self.with(at, |d| {
            let (out, stay) = std::mem::take(&mut d.kids).into_iter().partition(|k| names.contains(&k.e.name));
            d.kids = stay;
            Ok(out)
        })
    }

    /// Puts things into a folder, which is made if it is missing. `join`: a folder that is there already gets what is in
    /// the new one. Returns the names they have now
    fn place(&self, into: &Spot, nodes: Vec<Node>, join: bool) -> Res<Vec<Name>> {
        self.with(&Spot { share: into.share.clone(), path: vec![] }, |mut d| {
            for p in &into.path {
                let i = d.like(p).unwrap_or_else(|| {
                    d.kids.push(Node { e: Entry { name: p.clone(), dir: true, time: NOW, ..Default::default() }, ..Default::default() });
                    d.kids.len() - 1
                });
                d = &mut d.kids[i];
            }
            let mut there: HashSet<Name> = d.kids.iter().map(|k| k.e.name.to_ascii_lowercase()).collect();
            let mut now = vec![];
            for mut n in nodes {
                let name = if there.contains(&n.e.name.to_ascii_lowercase()) {
                    if !join {
                        n.e.name = free_name(d, &n.e.name);
                    }
                    d.take(n)
                } else {
                    let name = n.e.name.clone();
                    d.kids.push(n);
                    name
                };
                there.insert(name.to_ascii_lowercase());
                now.push(name);
            }
            Ok(now)
        })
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

    fn taken(&self, at: &Spot, names: &[Name]) -> Res<(Vec<Found>, Vec<u8>)> {
        // Its folders have no numbers, so the page sends none
        self.with(at, |d| Ok((names.iter().filter_map(|n| Some(Found { name: n.clone(), dir: d.kids[d.like(n)?].e.dir, ..Default::default() })).collect(), vec![])))
    }

    fn shares(&self, me: &str) -> Vec<String> {
        (self.shares)().into_iter().filter(|s| !Stick::is(s.0.as_bytes()) && s.2.iter().any(|a| a.0 == me && a.1 != Level::None)).map(|s| s.0).collect()
    }

    fn deleted(&self, me: &str, share: &str, each: &mut dyn FnMut(Option<Entry>) -> bool) -> Res<()> {
        fn go(me: &str, d: &Node, home: Option<&Node>, path: &Name, out: &mut Vec<Entry>) {
            for k in d.kids.iter().filter(|k| k.open_to(me)) {
                let name = if path.is_empty() { k.e.name.clone() } else { [path, &k.e.name].map(|n| &n[..]).join(&b'/') };
                let there = home.and_then(|h| h.kid(&k.e.name).map(|i| &h.kids[i]));
                if k.e.dir && there.is_some_and(|t| t.e.dir) {
                    go(me, k, there, &name, out);
                    continue;
                }
                let mut s = Sum { bytes: k.e.size, ..Default::default() };
                k.sum(me, &mut s);
                out.push(Entry { name, time: k.deleted.max(k.kids.iter().map(|k| k.deleted).max().unwrap_or(0)), size: s.bytes, dir: k.e.dir, who: k.who.clone(), ..Entry::default() });
            }
        }
        let mut out = vec![];
        self.with(&Spot::new(share, b""), |n| {
            if let Some(bin) = n.kid(BIN.as_bytes()) {
                go(me, &n.kids[bin], Some(n), &vec![], &mut out);
            }
            Ok(())
        })?;
        let _ = out.into_iter().all(|e| each(Some(e)));
        Ok(())
    }

    fn list(&self, at: &Spot, each: &mut dyn FnMut(&Entry) -> bool) -> Res<()> {
        // The recycle bin has a page of its own
        let bin = |k: &&Node| at.path.is_empty() && k.e.name == BIN.as_bytes();
        let mut all = self.with(at, |n| Ok(n.kids.iter().filter(|k| !bin(k)).map(|k| (k.rules.is_some(), k.e.clone())).collect::<Vec<_>>()))?;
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

    fn mkdir(&self, at: &Spot) -> Res<Option<Name>> {
        let (up, name) = Self::parent(at);
        let time = self.now();
        self.with(&up, |d| {
            if let Some(k) = d.like(name).map(|i| &d.kids[i]) {
                return if k.e.dir { Ok(Some(k.e.name.clone())) } else { Err(TAKEN.into()) };
            }
            d.kids.push(Node { e: Entry { name: name.to_vec(), dir: true, time, ..Default::default() }, ..Default::default() });
            Ok(None)
        })
    }

    fn rename(&self, from: &Spot, to: &Spot) -> Res<()> {
        let ((up, old), new) = (Self::parent(from), Self::parent(to).1);
        self.with(&up, |d| {
            let i = d.kid(old).ok_or(GONE)?;
            // The same file with other capital letters is fine
            if d.like(new).is_some_and(|k| k != i) {
                return Err(TAKEN.into());
            }
            d.kids[i].e.name = new.to_vec();
            Ok(())
        })
    }

    fn delete(&self, me: &str, at: &Spot, names: &[Name], how: Delete, moves: &mut Moves, tell: &mut dyn FnMut(u64) -> bool) -> Res<Report> {
        if how.bin && !self.share(at)?.2 {
            return Err("This folder has no recycle bin.".into());
        }
        // Before the first thing is touched: a folder that this person may not change stays as it is, wherever it is in there
        let all: HashSet<&Name> = names.iter().collect();
        let not_mine = |d: &mut Node| Ok(d.kids.iter().filter(|k| all.contains(&k.e.name)).find_map(|k| k.not_mine(me)).map(|n| n.e.name.clone()));
        if let Some(n) = self.with(at, not_mine)? {
            return Err(format!("Nothing was deleted. You may not change {}.", String::from_utf8_lossy(&n)).into());
        }
        fn rules(n: &Node) -> bool {
            n.rules.is_some() || n.kids.iter().any(rules)
        }
        if !how.bin && !how.sure && self.with(at, |d| Ok(d.kids.iter().any(|k| all.contains(&k.e.name) && rules(k))))? {
            return Ok(Report { ask: Some("There are folders with rules of their own in this. Delete them for good as well?".into()), ..Report::default() });
        }
        let mut out = self.pull(at, &all)?;
        for n in &mut out {
            (n.deleted, n.who) = (self.now(), Some(me.to_string()));
        }
        let found: Vec<Name> = out.iter().map(|n| n.e.name.clone()).collect();
        let there: HashSet<&Name> = found.iter().collect();
        let left = names.iter().filter(|n| !there.contains(n)).map(|n| (n.clone(), GONE.to_string())).collect();
        if how.bin {
            let mut into = at.clone();
            into.path.insert(0, BIN.into());
            for (now, before) in self.place(&into, out, false)?.iter().zip(&found) {
                moves.push(&at.share, &into.with(now).inside(), &at.with(before).inside(), b"");
            }
        }
        if (1..=names.len() as u64).all(tell) { Ok(Report { left, ..Report::default() }) } else { Err("Stopped.".into()) }
    }

    fn restore(&self, me: &str, p: &Portion, _: bool) -> Res<Report> {
        let mut report = Report::default();
        let home = Spot::new(&p.share, &p.before);
        // The folder may be gone. Then the rules of the nearest one above count
        let mut near = home.clone();
        while !near.path.is_empty() && self.look(&near).is_err() {
            near.path.pop();
        }
        let mut leave = |why: &str, n: &Name| report.left.push((n.clone(), why.to_string()));
        if self.level(me, &near)? != Level::Write {
            p.names.iter().for_each(|[now, ..]| leave("You can only look at the folder it was in.", now));
            return Ok(report);
        }
        let mut names: HashMap<&Name, &Name> = p.names.iter().map(|[now, old, _]| (now, if old.is_empty() { now } else { old })).collect();
        let mut out = self.pull(&Spot::new(&p.share, &p.now), &names.keys().copied().collect()).unwrap_or_default();
        for n in &mut out {
            if let Some(old) = names.remove(&n.e.name) {
                n.e.name = old.clone();
            }
        }
        self.place(&home, out, true)?;
        p.names.iter().filter(|n| names.contains_key(&n[0])).for_each(|[now, ..]| leave(GONE, now));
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

    fn create<'a>(&'a self, me: &str, at: &Spot, _: u64, _: How, _: &[u8], _: &[u8]) -> Res<Box<dyn Arriving + 'a>> {
        assert!(good_name(at.path.last().map_or(b"", |n| n)));
        if at.path[0].eq_ignore_ascii_case(BIN.as_bytes()) {
            return Err("Nothing can be uploaded into the recycle bin.".into());
        }
        Ok(Box::new(Arrives { files: self, me: me.into(), at: at.clone(), size: 0, data: vec![], start: Instant::now() }))
    }

    fn pick(&self, me: &str, from: &Spot, names: &[Name], into: &Spot, both: bool, _: &mut dyn FnMut(u64) -> bool) -> Res<()> {
        (self.job)(None)?;
        let chosen = |k: &&Node| names.is_empty() || names.contains(&k.e.name);
        let all: Vec<Node> = self.with(from, |d| Ok(d.kids.iter().filter(chosen).cloned().collect()))?;
        let mut done = [0; 3];
        self.with(into, |d| {
            if all.iter().any(|n| d.kid(&n.e.name).is_some_and(|i| d.kids[i].not_mine(me).is_some())) {
                return Err("Nothing was copied, because you can only open a part of the folder there. Change who can use it first.".into());
            }
            all.into_iter().for_each(|n| bring(d, n, both, &mut done));
            Ok(())
        })?;
        let to = String::from_utf8_lossy(into.path.last().map_or(into.share.as_bytes(), |n| n)).into_owned();
        let mut said = match done {
            [0, _, _] => format!("Nothing was copied, because these names are taken in {to}."),
            [1, ..] => format!("Copied from HOLIDAYS to {to}: 1 file."),
            [n, ..] => format!("Copied from HOLIDAYS to {to}: {n} files."),
        };
        match (done[0], done[1], done[2]) {
            (1.., 1, _) => said += " One was left out because its name is taken.",
            (1.., n @ 2.., _) => said += &format!(" {n} were left out because their names are taken."),
            (_, _, 1) => said += " One got a number behind its name.",
            (_, _, n @ 2..) => said += &format!(" {n} got a number behind their names."),
            _ => {}
        }
        (self.job)(Some(said))
    }
}

/// Hills under a wide sky, drawn whenever somebody opens a made-up picture. The size of the file decides how it looks, so it stays
/// the same picture under another name. It is a BMP with 256 colours, which needs no library, whatever the name says: browsers
/// look into a picture to see how it is made
fn landscape(size: u64) -> Vec<u8> {
    const W: usize = 1200;
    const H: usize = 800;
    // Top and bottom of the sky, the sun, the hills far away and near
    const DAY_TIMES: [[[u8; 3]; 5]; 5] = [
        [[92, 146, 196], [214, 230, 240], [255, 251, 235], [134, 160, 182], [44, 78, 64]],
        [[58, 62, 108], [242, 172, 126], [255, 228, 178], [140, 98, 122], [36, 30, 50]],
        [[150, 180, 194], [244, 234, 218], [255, 255, 246], [166, 184, 186], [62, 90, 84]],
        [[118, 146, 176], [234, 238, 242], [255, 255, 255], [168, 186, 204], [74, 92, 114]],
        [[112, 150, 174], [240, 224, 196], [255, 246, 220], [170, 142, 114], [88, 54, 36]],
    ];
    let seed = size.wrapping_mul(0x9e37_79b9_7f4a_7c15) >> 8;
    // Up to eight numbers from 0 to 1
    let part = |i: usize| ((seed >> (6 * i)) % 1000) as f32 / 1000.0;
    let [top, bottom, sun, far, near] = DAY_TIMES[(seed % 5) as usize];
    let mix = |a: [u8; 3], b: [u8; 3], t: f32| [0, 1, 2].map(|i| (a[i] as f32 + (b[i] as f32 - a[i] as f32) * t) as u8);
    // Colours: 0 to 127 the sky from top to bottom, then four hills, then the sun
    let colour = |i: usize| match i {
        0..=127 => mix(top, bottom, i as f32 / 127.0),
        128..=131 => mix(far, near, (i - 128) as f32 / 3.0),
        _ => sun,
    };
    let hill = |k: usize| -> Vec<usize> {
        let (k, turn) = (k as f32, part(k) * 6.3);
        let wave = |x: f32| (x * (5.0 + k) + turn).sin() * 0.05 + (x * (13.0 + 3.0 * k) + turn * 2.0).sin() * 0.02 + (x * 41.0 + turn * 3.0).sin() * 0.006;
        (0..W).map(|x| ((0.5 + 0.13 * k + wave(x as f32 / W as f32)) * H as f32) as usize).collect()
    };
    let hills = [0, 1, 2, 3].map(hill);
    let (sun_x, sun_y) = ((W as f32 * (0.15 + 0.7 * part(4))) as usize, (H as f32 * (0.14 + 0.2 * part(5))) as usize);
    let mut v = b"BM".to_vec();
    let numbers = [1078 + W * H, 0, 1078, 40, W, H, 1 | (8 << 16), 0, W * H, 2835, 2835, 256, 0];
    numbers.iter().for_each(|n| v.extend((*n as u32).to_le_bytes()));
    for i in 0..256 {
        let [r, g, b] = colour(i);
        v.extend([b, g, r, 0]);
    }
    // A BMP begins with its lowest line
    for y in (0..H).rev() {
        v.extend((0..W).map(|x| match hills.iter().rposition(|h| y >= h[x]) {
            Some(k) => 128 + k as u8,
            None if x.abs_diff(sun_x).pow(2) + y.abs_diff(sun_y).pow(2) < 44 * 44 => 132,
            None => (y * 127 / (H * 5 / 8)).min(127) as u8,
        }));
    }
    v
}

/// What the demo sends: the text that belongs to the file, or a made-up one
fn content(n: &Node) -> Vec<u8> {
    let line = b"This is a made-up file of the featherNAS demo.\n";
    if n.data.len() as u64 == n.e.size {
        return n.data.clone();
    }
    if shown_as(&n.e.name).is_some_and(|k| k.starts_with("image/")) {
        return landscape(n.e.size);
    }
    let len = n.e.size.min(SENT_AT_MOST) as usize;
    let mut v = line.repeat(len / line.len() + 1);
    v.truncate(len);
    v
}

struct Arrives<'a> {
    files: &'a DemoFiles,
    me: String,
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
        let old = self.files.with(&up, |d| Ok(d.like(&name).map(|i| d.kids[i].e.clone())))?;
        match (old, how) {
            (Some(_), How::New) => return Ok(Done::Taken),
            (Some(e), How::Replace | How::Gone) if e.dir => return Err("There is a folder with that name. A file cannot replace it.".into()),
            (Some(e), How::Replace | How::Gone) => {
                let bin = self.files.share(&self.at)?.2;
                if !bin && how == How::Replace {
                    return Err("This folder has no recycle bin any more. Nothing was changed.".into());
                }
                self.files.delete(&self.me, &up, &[e.name], Delete { bin, sure: true, seen: 0 }, &mut Moves::default(), &mut |_| true)?;
            }
            _ => {}
        }
        let e = Entry { time: time.unwrap_or_else(|| self.files.now()), size: self.size, ..Default::default() };
        self.files.with(&up, |d| {
            let name = free_name(d, &name);
            d.kids.push(Node { e: Entry { name: name.clone(), ..e }, data: self.data, ..Default::default() });
            Ok(Done::Yes(name))
        })
    }
}

/// The demo keeps the same rules as the NAS, also those from the review of 24 December 2026
#[cfg(test)]
mod tests {
    use super::*;

    fn demo() -> DemoFiles {
        let all = |l| vec![("dad".to_string(), Level::None), ("robin".to_string(), l)];
        let share = move |n: &str, bin| (n.to_string(), format!("/srv/data/{n}"), all(Level::Write), bin);
        DemoFiles::new(move || vec![share("Photos", true), share("Films", true), share("Documents", false)])
    }

    fn at(p: &str) -> Spot {
        let (share, path) = p.split_once('/').unwrap_or((p, ""));
        Spot::new(share, path.as_bytes())
    }

    fn names(d: &DemoFiles, p: &str) -> Vec<String> {
        let mut v = vec![];
        d.list(&at(p), &mut |e| {
            v.push(String::from_utf8_lossy(&e.name).into_owned());
            true
        })
        .unwrap();
        v
    }

    fn put(d: &DemoFiles, p: &str, how: How) -> Res<Done> {
        let mut f = d.create("robin", &at(p), 3, how, b"", b"")?;
        f.write_all(b"new").unwrap();
        f.finish(how, None)
    }

    fn delete(d: &DemoFiles, p: &str, names: &[&str], bin: bool) -> (Res<Report>, Moves) {
        let (names, mut m) = (names.iter().map(|n| n.as_bytes().to_vec()).collect::<Vec<_>>(), Moves::default());
        (d.delete("robin", &at(p), &names, Delete { bin, sure: true, seen: 0 }, &mut m, &mut |_| true), m)
    }

    fn back(d: &DemoFiles, m: &Moves) -> Report {
        let mut all = Report::default();
        m.portions().for_each(|p| all.left.extend(d.restore("robin", &p, false).unwrap().left));
        all
    }

    #[test]
    fn a_file_never_replaces_a_folder_or_the_bin() {
        let d = demo();
        assert!(put(&d, "Documents/House", How::Replace).is_err() && names(&d, "Documents/House").len() == 3);
        assert!(put(&d, "Films/Recycle bin", How::Replace).is_err() && put(&d, "Films/Recycle bin/a", How::New).is_err());
        assert!(matches!(put(&d, "Documents/House", How::Both), Ok(Done::Yes(n)) if n == b"House (2)"));
        assert!(put(&d, "Films/notes.txt", How::Replace).is_ok() && names(&d, "Films/Recycle bin") == ["notes.txt"]);
    }

    #[test]
    fn nothing_is_deleted_if_one_may_not_change_a_part_of_it() {
        let d = demo();
        let read = |u: &str| Some(vec![(u.to_string(), Level::Read)]);
        d.set_rules("Films", "Holidays", read("robin")).unwrap();
        d.set_rules("Photos", "2025/Garden", read("dad")).unwrap();
        for bin in [true, false] {
            assert!(delete(&d, "Films", &["beach.mp4", "Holidays"], bin).0.is_err());
            assert!(delete(&d, "Photos", &["2025"], bin).0.is_err());
        }
        assert!(names(&d, "Films").contains(&"beach.mp4".into()) && names(&d, "Photos").contains(&"2025".into()));
        assert!(delete(&d, "Films", &["Private"], true).0.is_ok(), "own rules that let me change it are no reason");
    }

    #[test]
    fn back_to_where_it_was() {
        let d = demo();
        // One picture was deleted. Its folder is still there and gets it back
        let (r, m) = delete(&d, "Photos/2024/Norway", &["IMG_0001.jpg"], true);
        assert!(r.is_ok() && names(&d, "Photos/2024/Norway").len() == 311);
        let mut folder = Moves::default();
        folder.push("Photos", b"Recycle bin/2024", b"2024", b"");
        assert!(back(&d, &folder).left.is_empty());
        assert_eq!((names(&d, "Photos/2024").len(), names(&d, "Photos/2024/Norway").len()), (2, 312));
        assert!(!names(&d, "Photos").contains(&"2024 (2)".into()));
        assert_eq!(back(&d, &m).left.len(), 1, "it is there already");
        // A file whose name is taken gets a number
        let m = delete(&d, "Films", &["notes.txt"], true).1;
        assert!(put(&d, "Films/notes.txt", How::New).is_ok() && back(&d, &m).left.is_empty());
        assert!(names(&d, "Films").contains(&"notes (2).txt".into()));
        // Not into a folder that one may only look at, also if a folder in between is gone
        let m = delete(&d, "Photos/2025/Garden", &["IMG_0410.jpg"], true).1;
        d.set_rules("Photos", "2025", Some(vec![("robin".into(), Level::Read)])).unwrap();
        assert_eq!(back(&d, &m).left.len(), 1);
        assert_eq!(names(&d, "Photos/Recycle bin/2025/Garden").len(), 1, "it stays in the bin");
    }

    #[test]
    fn from_a_stick() {
        let robin = |l| vec![("robin".to_string(), l)];
        let share = move |n: &str, l| (n.to_string(), format!("/srv/data/{n}"), robin(l), false);
        let d = DemoFiles::new(move || vec![share("Photos", Level::Write), share("Films", Level::Write), share(STICK.2, Level::Read)]);
        let pick = |names: &[&str], into: &str, both| {
            let names: Vec<Name> = names.iter().map(|n| n.as_bytes().to_vec()).collect();
            d.pick("robin", &at(STICK.2), &names, &at(into), both, &mut |_| true)
        };
        assert_eq!((names(&d, STICK.2).len(), d.shares("robin").len()), (5, 2), "it has no recycle bin to look into");
        pick(&["DCIM", "notes.txt"], "Films/Holidays", false).unwrap();
        assert_eq!((names(&d, "Films/Holidays").len(), names(&d, "Films/Holidays/DCIM/100CANON").len()), (33, 146));
        // Once more: the folder is the same one, and what is in it stays as it is
        pick(&["DCIM", "notes.txt"], "Films/Holidays", false).unwrap();
        assert_eq!((names(&d, "Films/Holidays").len(), names(&d, "Films/Holidays/DCIM/100CANON").len()), (33, 146));
        pick(&["notes.txt"], "Films/Holidays", true).unwrap();
        assert!(names(&d, "Films/Holidays").contains(&"notes (2).txt".into()));
        d.set_rules("Films", "Holidays/DCIM/101CANON", Some(vec![("robin".into(), Level::Read)])).unwrap();
        assert!(pick(&["DCIM"], "Films/Holidays", true).is_err());
        pick(&[], "Photos", true).unwrap();
        assert!(names(&d, "Photos").contains(&"Wallpaper (2).png".into()));
        assert_eq!(names(&d, STICK.2).len(), 5);
    }

    #[test]
    fn emptying_the_bin_leaves_folders_with_rules() {
        let d = demo();
        assert!(delete(&d, "Films", &["Private", "notes.txt", "To sort"], true).0.is_ok());
        assert_eq!(d.empty_bin("Films", false).unwrap(), (58, vec!["Private".to_string()]));
        assert_eq!(names(&d, "Films/Recycle bin"), ["Private"]);
        assert_eq!(d.empty_bin("Films", true).unwrap(), (18, vec![]));
        assert!(names(&d, "Films/Recycle bin").is_empty());
    }

    /// The page can only show them if they really are pictures
    #[test]
    fn pictures_are_pictures() {
        let d = demo();
        let read = |p: &str| {
            let Opened { entry, content: Content::Memory(c), .. } = d.open(&at(p)).unwrap() else { panic!("not in memory: {p}") };
            assert_eq!(entry.size, c.get_ref().len() as u64);
            c.into_inner()
        };
        let one = read("Photos/2024/Norway/IMG_0001.jpg");
        let number = |i: usize| u32::from_le_bytes(one[i..i + 4].try_into().unwrap()) as usize;
        assert_eq!((&one[..2], number(2), number(10) + number(18) * number(22)), (&b"BM"[..], one.len(), one.len()));
        assert!(one.len() as u64 <= SENT_AT_MOST);
        assert!(one != read("Photos/2024/Norway/IMG_0002.jpg") && one != read("Photos/Wallpaper.png"));
        assert!(read("Documents/Garden plan.md").starts_with(b"# Garden plan"));
        assert!(read("Films/beach.mp4").starts_with(b"This is a made-up file"));
    }

    #[test]
    fn upper_and_lower_case_are_the_same() {
        let d = demo();
        assert!(d.mkdir(&at("Photos/wallpaper.PNG")).is_err());
        let asked = [b"WALLPAPER.png".to_vec(), b"2025".to_vec(), b"free".to_vec()];
        let taken: Vec<_> = d.taken(&at("Photos"), &asked).unwrap().0.into_iter().map(|f| (f.name, f.dir)).collect();
        assert_eq!(taken, [(asked[0].clone(), false), (asked[1].clone(), true)]);
        assert!(matches!(put(&d, "Photos/WALLPAPER.png", How::New), Ok(Done::Taken)));
        assert!(matches!(put(&d, "Photos/WALLPAPER.png", How::Both), Ok(Done::Yes(n)) if n == b"WALLPAPER (2).png"));
        d.rename(&at("Photos/Wallpaper.png"), &at("Photos/wallpaper.png")).unwrap();
        assert!(names(&d, "Photos").contains(&"wallpaper.png".into()), "the same file may get other letters");
    }
}

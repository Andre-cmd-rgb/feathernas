//! The files of a real NAS. This program cannot open any of them. It asks the file helper, `feather-ctl files`, for each
//! single thing and gets an open file, a list or a result. See `common/src/files.rs`.

use crate::files::{Arriving, Content, Delete, Done, Entry, Far, How, Name, Opened, Report, Rights, Spot, Store, Sum, Visit, NO_CHANGE, OLD_PAGE, ONLY_ALL};
use crate::undo::{Moves, Portion};
use feather_common::files::{how, Ask, Found, Say, Stick, Talk, Word, CHANGED, GONE, OWN_RULES, SOCKET, STICKS, TAKEN};
use feather_common::json::Json;
use feather_common::kernel::stat_open;
use feather_common::rules::{self, good_name, Folder, People};
use feather_common::shares::{inside_data, Access, Level, BIN};
use feather_common::util::{hex, read_small};
use feather_common::{log, Res};
use std::fs::File;
use std::io::{self, Read, Write};
use std::os::unix::net::UnixStream;
use std::path::{Path, PathBuf};
use std::time::Duration;

/// Disks that sleep need some seconds to wake up, one after the other
const SILENT: Duration = Duration::from_secs(90);
const AWAY: &str = "The files are not available right now. Restart the NAS if this stays.";
/// The same for a USB stick, which does not sleep. A damaged one can be silent for ever
const SILENT_STICK: Duration = Duration::from_secs(40);
/// Until a stick is open, or a copy from it has begun. A little longer than `feather-ctl` tries it
const OPENING: Duration = Duration::from_secs(100);
const NO_STICK: &str = "The USB stick does not answer. Pull it out and plug it in again.";
/// So many folders of a stick are looked at in one go
const SOME: usize = 500;
const STOPPED: &str = "Stopped.";

pub struct NasFiles {
    root: PathBuf,
}

/// What `feather-ctl` tells the page about people and shared folders
struct Known {
    owner: String,
    share: Option<Access>,
    people: People,
    can_rules: bool,
}

impl Known {
    /// The owner of the NAS sees everything on the page. To change something, they need the right to do so like everybody
    /// else, which they can give themselves at any time. That protects from mistakes
    fn level(&self, me: &str, r: &Rights) -> Level {
        match r.level(me) {
            Level::None if !me.is_empty() && self.owner == me => Level::Read,
            l => l,
        }
    }
}

impl Known {
    /// For the note who has deleted something. 0: not known
    fn number(&self, me: &str) -> u32 {
        self.people.iter().find(|p| p.0 == me).map_or(0, |p| p.1)
    }
}

type Each<'a> = &'a mut dyn FnMut(&mut Talk, Say) -> bool;

fn question(word: Word, at: &Spot) -> Ask {
    Ask { word, share: at.share.clone().into_bytes(), path: at.inside(), ..Default::default() }
}

fn flag(how: How) -> u8 {
    match how {
        How::New => how::NEW,
        How::Replace => how::REPLACE,
        How::Gone => how::GONE,
        How::Both => how::BOTH,
    }
}

fn entry(f: Found) -> Entry {
    Entry { name: f.name, dir: f.dir, time: f.time, size: f.size, ..Entry::default() }
}

/// The answer to one step of the hand-over of a download
pub struct Placed {
    pub what: u64,
    pub dir: u64,
    pub path: Vec<u8>,
    pub name: Vec<u8>,
}

impl NasFiles {
    pub fn new(root: &Path) -> NasFiles {
        NasFiles { root: root.into() }
    }

    /// Opens a USB stick or begins to copy from one, see `Word::Stick` and `Word::Pick`
    fn ask_sticks(&self, a: &Ask) -> Res<()> {
        let talk = || -> io::Result<Say> {
            let mut t = Talk::new(UnixStream::connect(self.root.join(STICKS))?, OPENING)?;
            t.ask(a, None)?;
            t.said()
        };
        match talk() {
            Ok(Say::Yes(_)) => Ok(()),
            Ok(Say::No(m)) => Err(m.into()),
            r => {
                log!("featherd: feather-ctl does not answer about a USB stick: {:?}", r.err());
                Err(NO_STICK.into())
            }
        }
    }

    /// Who reads this USB stick. If nobody does, somebody begins to
    fn stick(&self, share: &str) -> Res<Talk> {
        let stick = Stick::parse(share.as_bytes()).ok_or(GONE)?;
        let talk = || UnixStream::connect(self.root.join(stick.socket())).and_then(|s| Talk::new(s, SILENT_STICK));
        talk().or_else(|_| {
            self.ask_sticks(&question(Word::Stick, &Spot::new(share, b"")))?;
            talk().map_err(|_| NO_STICK.into())
        })
    }

    /// One question. `each` gets the pieces of the answer until it returns false.
    fn ask(&self, a: &Ask, file: Option<&File>, each: Each) -> Res<Vec<u8>> {
        let share = std::str::from_utf8(&a.share).ok().filter(|_| Stick::is(&a.share));
        let mut talk = || -> io::Result<Res<Vec<u8>>> {
            let mut t = match share.map(|s| self.stick(s)) {
                None => Talk::new(UnixStream::connect(self.root.join(SOCKET))?, SILENT)?,
                Some(Ok(t)) => t,
                Some(Err(m)) => return Ok(Err(m)),
            };
            t.ask(a, file)?;
            loop {
                match t.said()? {
                    Say::Yes(b) => return Ok(Ok(b)),
                    Say::No(m) => return Ok(Err(m.into())),
                    s => {
                        // Hanging up ends the work of the helper
                        if !each(&mut t, s) {
                            return Ok(Err(STOPPED.into()));
                        }
                    }
                }
            }
        };
        talk().unwrap_or_else(|e| {
            log!("featherd: feather-ctl {} does not answer: {e}", share.unwrap_or("files"));
            Err(if share.is_some() { NO_STICK } else { AWAY }.into())
        })
    }

    /// The same for work that must not be forgotten half way. If `tell` returns false, the helper is asked to stop, and
    /// `each` still gets what was done until then
    fn ask_to_the_end(&self, a: &Ask, each: &mut dyn FnMut(Say), tell: &mut dyn FnMut(u64) -> bool) -> Res<Vec<u8>> {
        let mut going = true;
        self.ask(a, None, &mut |t, s| {
            match s {
                Say::Sum(s) => {
                    if going && !tell(s.files) {
                        going = false;
                        t.stop();
                    }
                }
                s => each(s),
            }
            true
        })
    }

    /// One step of putting a finished download into its folder, see `step`
    pub fn place(&self, a: &Ask) -> Res<Placed> {
        let b = self.simple(a)?;
        let (what, rest) = b.split_first_chunk().ok_or(AWAY)?;
        let (dir, rest) = rest.split_first_chunk().ok_or(AWAY)?;
        let mut words = rest.splitn(2, |b| *b == 0).map(<[u8]>::to_vec);
        let (path, name) = (words.next().unwrap_or_default(), words.next().ok_or(AWAY)?);
        Ok(Placed { what: u64::from_be_bytes(*what), dir: u64::from_be_bytes(*dir), path, name })
    }

    /// Which one this is on its disk (`Stat::id`), `None` if it is not there. It stays the same with another name
    pub fn number(&self, at: &Spot) -> Option<u64> {
        self.simple(&question(Word::Look, at)).ok()?.try_into().ok().map(u64::from_be_bytes)
    }

    fn simple(&self, a: &Ask) -> Res<Vec<u8>> {
        self.ask(a, None, &mut |_, _| true)
    }

    fn state(&self) -> Json {
        read_small(&self.root.join("run/feather/state.json"), 256 * 1024).ok().and_then(|t| Json::parse(&t)).unwrap_or(Json::Null)
    }

    fn known(&self, share: &str) -> Known {
        let state = self.state();
        if Stick::parse(share.as_bytes()).is_some() {
            // Nobody has any rights there, so only the owner sees it, see `Known::level`
            return Known { owner: state.get("owner").as_str().unwrap_or("").to_string(), share: Some(vec![]), people: vec![], can_rules: false };
        }
        let of = |s: &Json| -> Access {
            let Json::Obj(o) = s.get("access") else { return vec![] };
            o.iter().map(|(u, l)| (u.clone(), l.as_str().and_then(Level::parse).unwrap_or(Level::None))).collect()
        };
        let share = state.get("shares").items().iter().find(|s| s.get("name").as_str() == Some(share));
        Known {
            owner: state.get("owner").as_str().unwrap_or("").to_string(),
            share: share.map(of),
            people: rules::people_from(&state),
            can_rules: state.get("can_rules").as_bool() == Some(true),
        }
    }

    fn rights_with(&self, at: &Spot, k: &Known) -> Res<Rights> {
        let access = k.share.as_ref().ok_or("That folder does not exist any more.")?;
        if !k.can_rules {
            return Ok(Rights { access: access.clone(), ..Default::default() });
        }
        let mut steps: Vec<Folder> = vec![];
        self.ask(&question(Word::Steps, at), None, &mut |_, s| {
            if let Say::Step(f) = s {
                steps.push(f);
            }
            true
        })?;
        let mut steps = steps.iter();
        let mut r = Rights::share(steps.next().ok_or(AWAY)?, access, &k.people);
        for (name, f) in at.path.iter().zip(steps) {
            r = r.enter(name, f, &k.people);
        }
        Ok(r)
    }

    /// Things from a folder with rules of its own need a folder in the recycle bin with the same rules. The helper cannot
    /// make one, so root does it, and then the helper gets the same question once more
    fn with_place(&self, up: &Spot, mut go: impl FnMut() -> Res<Vec<u8>>) -> Res<Vec<u8>> {
        match go() {
            Err(e) if e == OWN_RULES => {}
            r => return r,
        }
        let path = String::from_utf8(up.inside()).map_err(|_| OWN_RULES)?;
        let words = ["bin", "prepare", &up.share, &path].map(String::from);
        if let Err(e) = crate::os::ask_words(&self.root, &words, "") {
            log!("featherd: no place in the recycle bin: {e}");
            return Err(OWN_RULES.into());
        }
        go()
    }

    /// Folders with rules of their own among these things and below them, and what this person may do in each. Takes as
    /// long as reading all folders, so a system without such rules is not asked
    fn rules_inside(&self, me: &str, at: &Spot, names: &[Name], k: &Known, tell: &mut dyn FnMut(u64) -> bool) -> Res<Vec<(Name, Level)>> {
        if !k.can_rules {
            return Ok(vec![]);
        }
        let (here, mut v) = (self.rights_with(at, k)?, vec![]);
        self.ask(&Ask { names: names.to_vec(), ..question(Word::Rules, at) }, None, &mut |_, s| match s {
            Say::Entry(f) => {
                let folder = f.folder.unwrap_or_default();
                v.push((f.name.clone(), k.level(me, &here.enter(&f.name, &folder, &k.people))));
                true
            }
            _ => tell(0),
        })?;
        Ok(v)
    }

    /// Everything that the helper names, and its answer
    fn found(&self, a: &Ask) -> Res<(Vec<Found>, Vec<u8>)> {
        let mut all = vec![];
        let answer = self.ask(a, None, &mut |_, s| {
            if let Say::Entry(f) = s {
                all.push(f);
            }
            true
        })?;
        Ok((all, answer))
    }

    /// The same things with the places where they really were, and whether that is certain
    fn homes(&self, p: &Portion) -> Res<(Portion, bool)> {
        let ask = Ask { names: p.names.iter().map(|n| n[0].clone()).collect(), ..question(Word::Home, &Spot::new(&p.share, &p.now)) };
        let mut all = self.found(&ask)?.0.into_iter();
        let first = all.next().ok_or(AWAY)?;
        let names = p.names.iter().zip(all).map(|(n, f)| [n[0].clone(), f.name, vec![]]).collect();
        Ok((Portion { share: p.share.clone(), now: p.now.clone(), before: first.name, names }, !first.dir))
    }

    /// Whether one of these is a folder that is there already, and has a part that this person may not change
    fn any_closed(&self, me: &str, at: &Spot, names: Vec<Name>, k: &Known, tell: &mut dyn FnMut(u64) -> bool) -> Res<bool> {
        // At the top, these two get another name in any case, see `reserved` in `usb.c`
        let own = |n: &Name| at.path.is_empty() && [BIN, "lost+found"].iter().any(|o| n.eq_ignore_ascii_case(o.as_bytes()));
        // A name that is too long for the NAS cannot be there
        let names: Vec<Name> = names.into_iter().filter(|n| !own(n) && good_name(n)).collect();
        Ok(!names.is_empty() && self.rules_inside(me, at, &names, k, tell)?.iter().any(|o| o.1 != Level::Write))
    }

    fn space(&self, at: &Spot) -> Option<(u64, u64)> {
        if at.is_stick() {
            return None;
        }
        let b = self.simple(&question(Word::Free, at)).ok()?;
        let (free, room) = b.split_at_checked(8)?;
        Some((u64::from_be_bytes(free.try_into().ok()?), u64::from_be_bytes(room.try_into().ok()?)))
    }
}

impl Store for NasFiles {
    fn rights(&self, at: &Spot) -> Res<Rights> {
        self.rights_with(at, &self.known(&at.share))
    }

    fn level(&self, me: &str, at: &Spot) -> Res<Level> {
        let k = self.known(&at.share);
        Ok(k.level(me, &self.rights_with(at, &k)?))
    }

    fn free(&self, at: &Spot) -> Option<u64> {
        self.space(at).map(|s| s.0)
    }

    fn room(&self, at: &Spot) -> Option<u64> {
        self.space(at).map(|s| s.1)
    }

    fn look(&self, at: &Spot) -> Res<Entry> {
        self.found(&question(Word::Look, at))?.0.pop().map(entry).ok_or(AWAY.into())
    }

    fn taken(&self, at: &Spot, names: &[Name]) -> Res<(Vec<Found>, Vec<u8>)> {
        self.found(&Ask { names: names.to_vec(), ..question(Word::Taken, at) })
    }

    fn shares(&self, me: &str) -> Vec<String> {
        let state = self.state();
        // Only the owner can sign in on the page. For anybody else, it would first have to know what they may see in there
        if me.is_empty() || state.get("owner").as_str() != Some(me) {
            return vec![];
        }
        // One that was set up by hand outside of the data disks has no recycle bin for the page. Its people see it in Windows
        state.get("shares").items().iter().filter(|s| s.get("path").as_str().is_some_and(inside_data)).filter_map(|s| s.get("name").as_str().map(String::from)).collect()
    }

    fn deleted(&self, me: &str, share: &str, each: &mut dyn FnMut(Option<Entry>) -> bool) -> Res<()> {
        let k = self.known(share);
        if me.is_empty() || k.owner != me {
            return Ok(());
        }
        self.ask(&question(Word::Deleted, &Spot::new(share, b"")), None, &mut |_, s| match s {
            // Somebody who was removed has no name any more, and nobody else ever gets the number
            Say::Entry(mut f) => {
                let who = k.people.iter().find(|p| p.1 == f.who).map(|p| p.0.clone());
                each(Some(Entry { who, home: std::mem::take(&mut f.home), ..entry(f) }))
            }
            _ => each(None),
        })?;
        Ok(())
    }

    fn list(&self, at: &Spot, each: &mut dyn FnMut(&Entry) -> bool) -> Res<()> {
        let k = self.known(&at.share);
        let mut here: Option<Rights> = None;
        self.ask(&question(Word::List, at), None, &mut |_, s| {
            let Say::Entry(mut f) = s else { return true };
            let folder = f.folder.take().filter(|_| k.can_rules);
            let mut e = entry(f);
            if let Some(folder) = folder {
                let here = here.get_or_insert_with(|| self.rights_with(at, &k).unwrap_or_default());
                e.rights = Some(Box::new(here.enter(&e.name, &folder, &k.people)));
            }
            each(&e)
        })?;
        Ok(())
    }

    fn count(&self, _: &str, at: &Spot, tell: &mut dyn FnMut(Sum) -> bool) -> Res<Sum> {
        let mut last = Sum::default();
        self.ask(&question(Word::Count, at), None, &mut |_, s| {
            let Say::Sum(s) = s else { return true };
            last = Sum { files: s.files, folders: s.folders, bytes: s.bytes };
            tell(last)
        })?;
        Ok(last)
    }

    fn mkdir(&self, at: &Spot) -> Res<Option<Name>> {
        let mut there = None;
        let r = self.ask(&question(Word::Folder, at), None, &mut |_, s| {
            if let Say::Entry(f) = s {
                there = Some(f).filter(|f| f.dir).map(|f| f.name);
            }
            true
        });
        if there.is_some() { Ok(there) } else { r.map(|_| None) }
    }

    fn rename(&self, from: &Spot, to: &Spot) -> Res<()> {
        self.simple(&Ask { names: vec![to.inside()], ..question(Word::Rename, from) }).map(drop)
    }

    fn delete(&self, me: &str, at: &Spot, names: &[Name], how: Delete, moves: &mut Moves, tell: &mut dyn FnMut(u64) -> bool) -> Res<Report> {
        let mut report = Report::default();
        let k = self.known(&at.share);
        // Before the first thing is touched
        let own = self.rules_inside(me, at, names, &k, tell)?;
        if let Some((name, _)) = own.iter().find(|o| o.1 != Level::Write) {
            if at.in_bin() {
                return Err(ONLY_ALL.into());
            }
            return Err(format!("Nothing was deleted. You can only open {}. Change who can use it first.", String::from_utf8_lossy(name)).into());
        }
        if !how.bin && !how.sure && !own.is_empty() {
            report.ask = Some(question_for(&own));
            return Ok(report);
        }
        let ask = Ask { flag: how.bin as u8, number: if how.bin { k.number(me).into() } else { how.seen }, names: names.to_vec(), ..question(Word::Delete, at) };
        self.with_place(at, || {
            let mut each = |s| match s {
                Say::Moved(now, before, ino) => moves.push(&at.share, &now, &before, ino.to_string().as_bytes()),
                s => report.take(s),
            };
            self.ask_to_the_end(&ask, &mut each, tell)
        })?;
        Ok(report)
    }

    fn restore(&self, me: &str, p: &Portion, sure: bool) -> Res<Report> {
        // Undo knows where everything was, and has its number on the disk
        let found = if p.names.iter().all(|n| n[2].is_empty()) { Some(self.homes(p)?) } else { None };
        let (p, certain) = found.as_ref().map_or((p, true), |f| (&f.0, f.1));
        let (k, home) = (self.known(&p.share), Spot::new(&p.share, &p.before));
        if !certain && !sure {
            let place = String::from_utf8_lossy(&[p.share.as_bytes(), &p.before].join(&b'/')).trim_end_matches('/').to_string();
            let ask = format!("It is not certain where this was. The number may have come from the recycle bin, because the folder without it had other rules. It would go to {place}, and other people may be able to open it there. Put it there?");
            return Ok(Report { left: p.names.iter().map(|n| (n[0].clone(), "It is still in the recycle bin.".into())).collect(), ask: Some(ask), ..Report::default() });
        }
        // The folder may be gone. Then the rules of the nearest one above count
        let mut near = home.clone();
        while !near.path.is_empty() && self.look(&near).is_err() {
            near.path.pop();
        }
        let mut closed = self.level(me, &near)? != Level::Write;
        if !closed && near == home {
            // A folder that is there already gets what is in the one from the bin, on every level
            let there: Vec<Name> = p.names.iter().map(|[now, before, _]| if before.is_empty() { now } else { before }.clone()).collect();
            closed = self.rules_inside(me, &home, &there, &k, &mut |_| true)?.iter().any(|o| o.1 != Level::Write);
        }
        if closed {
            return Err(NO_CHANGE.into());
        }
        let names = std::iter::once(&p.before).chain(p.names.iter().flatten()).cloned().collect();
        let ask = Ask { flag: sure as u8, names, ..question(Word::Restore, &Spot::new(&p.share, &p.now)) };
        let mut report = Report { place: [p.share.as_bytes(), &p.before].join(&b'/'), ..Report::default() };
        while report.place.last() == Some(&b'/') {
            report.place.pop();
        }
        self.ask_to_the_end(&ask, &mut |s| report.take(s), &mut |_| true)?;
        Ok(report)
    }

    fn open(&self, at: &Spot) -> Res<Opened> {
        if at.is_stick() {
            let (mut all, mark) = self.found(&question(Word::Open, at))?;
            let entry = entry(all.pop().ok_or(NO_STICK)?);
            return Ok(Opened { tag: hex(&mark), entry, content: Content::Far(Box::new(FromStick::new(self, at.clone(), Some(mark)))) });
        }
        let mut got = None;
        let mark = self.ask(&question(Word::Open, at), None, &mut |t, s| {
            if let (Say::Entry(f), Some(file)) = (s, t.file()) {
                got = Some((entry(f), file));
            }
            true
        })?;
        let (entry, file) = got.ok_or(AWAY)?;
        Ok(Opened { tag: hex(&mark), entry, content: Content::File(file, mark) })
    }

    fn walk(&self, _: &str, at: &Spot, visit: &mut Visit) -> io::Result<Vec<(Name, String)>> {
        let (mut bad, mut missing) = (None, vec![]);
        let r = self.ask(&question(Word::Walk, at), None, &mut |t, s| {
            let f = match s {
                Say::Entry(f) => f,
                Say::Left(name, why) => {
                    missing.push((name, why));
                    return true;
                }
                _ => return true,
            };
            let e = entry(f);
            let below: Vec<Name> = e.name.split(|b| *b == b'/').filter(|n| !n.is_empty()).map(<[u8]>::to_vec).collect();
            if at.is_stick() && !e.dir {
                let file = Spot { share: at.share.clone(), path: at.path.iter().chain(&below).cloned().collect() };
                let mut from = FromStick::new(self, file, None);
                // One that cannot be read is no reason to end all the others
                let done = match from.begin(0) {
                    Ok(()) => visit(&below, &e, Some(Content::Far(Box::new(from)))),
                    Err(why) => {
                        missing.push((e.name, why.into_owned()));
                        Ok(())
                    }
                };
                bad = done.and_then(|()| t.next()).err();
                return bad.is_none();
            }
            let content = if e.dir { None } else { t.file().and_then(|f| Some((stat_open(&f).ok()?, f))).map(|(s, f)| Content::File(f, s.mark())) };
            let file = content.is_some();
            let done = if file || e.dir { visit(&below, &e, content) } else { Err(io::ErrorKind::InvalidData.into()) };
            // The next file is opened only now
            bad = done.and_then(|()| if file { t.next() } else { Ok(()) }).err();
            bad.is_none()
        });
        match (bad, r) {
            (Some(e), _) => Err(e),
            (None, r) => r.map(|_| missing).map_err(|e| {
                log!("featherd: a download was not complete: {e}");
                io::Error::other(e)
            }),
        }
    }

    fn create<'a>(&'a self, me: &str, at: &Spot, size: u64, how: How, seen: &[u8], into: &[u8]) -> Res<Box<dyn Arriving + 'a>> {
        let up = Spot { share: at.share.clone(), path: at.path[..at.path.len().saturating_sub(1)].to_vec() };
        let mut file = None;
        let name = at.path.last().cloned().unwrap_or_default();
        let old = self.ask(&Ask { flag: flag(how), number: size, names: vec![name], ..question(Word::New, &up) }, None, &mut |t, _| {
            file = t.file();
            true
        })?;
        // It may have waited behind others for a long time. By now another folder can have this name
        if !hex(&old).as_bytes().starts_with(into) {
            return Err(GONE.into());
        }
        // Gone for good is only what the question was about, and not what somebody has saved since then
        if how == How::Gone && hex(&old).as_bytes() != seen {
            return Err(if seen.is_empty() { OLD_PAGE } else { CHANGED }.into());
        }
        Ok(Box::new(Arrives { files: self, at: at.clone(), who: self.known(&at.share).number(me), old, file: file.ok_or(AWAY)? }))
    }

    fn pick(&self, me: &str, from: &Spot, names: &[Name], into: &Spot, both: bool, tell: &mut dyn FnMut(u64) -> bool) -> Res<()> {
        // A folder that is there already gets what is in the one of the stick, on every level
        let k = self.known(&into.share);
        let mut closed = Ok(false);
        if !names.is_empty() {
            closed = self.any_closed(me, into, names.to_vec(), &k, tell);
        } else if k.can_rules {
            let mut some = vec![];
            let r = self.list(from, &mut |e| {
                if e.dir {
                    some.push(e.name.clone());
                }
                if some.len() == SOME {
                    closed = self.any_closed(me, into, std::mem::take(&mut some), &k, tell);
                }
                matches!(closed, Ok(false))
            });
            if matches!(closed, Ok(false)) {
                closed = r.and_then(|()| self.any_closed(me, into, some, &k, tell));
            }
        }
        if closed? {
            return Err("Nothing was copied, because you can only open a part of the folder there. Change who can use it first.".into());
        }
        let names = [into.share.clone().into_bytes(), into.inside()].into_iter().chain(names.iter().cloned()).collect();
        self.ask_sticks(&Ask { flag: both as u8, names, ..question(Word::Pick, from) })
    }
}

/// A file on a USB stick. Nobody gives us the open file, so its content comes over a connection
struct FromStick {
    files: NasFiles,
    at: Spot,
    /// From the moment when we were told how large it is
    mark: Option<Vec<u8>>,
    talk: Option<Talk>,
}

impl FromStick {
    fn new(files: &NasFiles, at: Spot, mark: Option<Vec<u8>>) -> FromStick {
        FromStick { files: NasFiles::new(&files.root), at, mark, talk: None }
    }

    fn begin(&mut self, from: u64) -> Res<()> {
        let mut t = self.files.stick(&self.at.share)?;
        let silent = |e: io::Error| {
            log!("featherd: a USB stick does not answer: {e}");
            NO_STICK
        };
        t.ask(&Ask { number: from, ..question(Word::Read, &self.at) }, None).map_err(silent)?;
        loop {
            match t.said().map_err(silent)? {
                Say::Yes(mark) if self.mark.as_ref().is_none_or(|m| *m == mark) => break,
                Say::Yes(_) => return Err(GONE.into()),
                Say::No(why) => return Err(why.into()),
                _ => {}
            }
        }
        self.talk = Some(t);
        Ok(())
    }
}

impl std::fmt::Debug for FromStick {
    fn fmt(&self, f: &mut std::fmt::Formatter) -> std::fmt::Result {
        f.write_str("a file on a USB stick")
    }
}

impl Read for FromStick {
    fn read(&mut self, to: &mut [u8]) -> io::Result<usize> {
        self.talk.as_mut().map_or(Ok(0), |t| t.read(to))
    }
}

impl Far for FromStick {
    fn at(&mut self, from: u64) -> io::Result<()> {
        self.begin(from).map_err(|why| {
            log!("featherd: a file on a USB stick cannot be sent: {why}");
            io::Error::other(why)
        })
    }
}

fn question_for(own: &[(Name, Level)]) -> String {
    let names = own.iter().take(5).map(|o| String::from_utf8_lossy(o.0.rsplit(|b| *b == b'/').next().unwrap_or(b"")).into_owned()).collect::<Vec<_>>();
    let more = if own.len() > names.len() { format!(" and {} more", own.len() - names.len()) } else { String::new() };
    match own.len() {
        1 => format!("{} has rules of its own for who can use it. Delete it for good as well?", names[0]),
        _ => format!("These folders have rules of their own for who can use them: {}{more}. Delete them for good as well?", names.join(", ")),
    }
}

impl Report {
    fn take(&mut self, s: Say) {
        match s {
            Say::Left(name, why) => self.left.push((name, why)),
            Say::Ask(q) => self.ask = Some(q),
            _ => {}
        }
    }
}

/// A file without a name. If this is dropped, nobody has it open any more and it is gone
struct Arrives<'a> {
    files: &'a NasFiles,
    at: Spot,
    who: u32,
    /// The mark of the file that had this name when the upload began
    old: Vec<u8>,
    file: File,
}

impl Write for Arrives<'_> {
    fn write(&mut self, b: &[u8]) -> io::Result<usize> {
        self.file.write(b)
    }

    fn flush(&mut self) -> io::Result<()> {
        Ok(())
    }
}

impl Arriving for Arrives<'_> {
    fn finish(self: Box<Self>, how: How, time: Option<i64>) -> Res<Done> {
        // -1 is not a time for the helper
        let ask = Ask { flag: flag(how), number: time.unwrap_or(-1) as u64, names: vec![self.old.clone(), self.who.to_string().into()], ..question(Word::Finish, &self.at) };
        let up = Spot { share: self.at.share.clone(), path: self.at.path[..self.at.path.len() - 1].to_vec() };
        match self.files.with_place(&up, || self.files.ask(&ask, Some(&self.file), &mut |_, _| true)) {
            Err(e) if e == TAKEN => Ok(Done::Taken),
            r => Ok(Done::Yes(r?)),
        }
    }
}

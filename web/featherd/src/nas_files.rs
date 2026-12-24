//! The files of a real NAS. This program cannot open any of them. It asks the file helper, `feather-ctl files`, for each
//! single thing and gets an open file, a list or a result. See `common/src/files.rs`.

use crate::files::{Arriving, Content, Delete, Done, Entry, How, Name, Opened, Report, Rights, Spot, Store, Sum, Visit};
use crate::undo::{Moves, Portion};
use feather_common::files::{delete, how, Ask, Say, Talk, Word, OWN_RULES, SOCKET, TAKEN};
use feather_common::json::Json;
use feather_common::kernel::stat_open;
use feather_common::rules::{self, Folder, People};
use feather_common::shares::{Access, Level};
use feather_common::util::{hex, read_small};
use feather_common::{log, Res};
use std::fs::File;
use std::io::{self, Write};
use std::os::unix::net::UnixStream;
use std::path::{Path, PathBuf};
use std::time::Duration;

/// Disks that sleep need some seconds to wake up, one after the other
const SILENT: Duration = Duration::from_secs(90);
const AWAY: &str = "The files are not available right now. Restart the NAS if this stays.";
const STOPPED: &str = "Stopped.";

pub struct NasFiles {
    root: PathBuf,
}

/// What `feather-ctl` tells the page about people and shared folders
struct Known {
    owner: String,
    share: Option<Access>,
    /// The shared folder is open to everybody without a password
    guest: bool,
    people: People,
    can_rules: bool,
}

type Each<'a> = &'a mut dyn FnMut(&mut Talk, Say) -> bool;

fn question(word: Word, at: &Spot) -> Ask {
    Ask { word, share: at.share.clone().into_bytes(), path: at.inside(), ..Default::default() }
}

fn entry(f: feather_common::files::Found) -> Entry {
    Entry { name: f.name, dir: f.dir, time: f.time, size: f.size, rights: None }
}

impl NasFiles {
    pub fn new(root: &Path) -> NasFiles {
        NasFiles { root: root.into() }
    }

    /// One question. `each` gets the pieces of the answer until it returns false.
    fn ask(&self, a: &Ask, file: Option<&File>, each: Each) -> Res<Vec<u8>> {
        let mut talk = || -> io::Result<Res<Vec<u8>>> {
            let mut t = Talk::new(UnixStream::connect(self.root.join(SOCKET))?, SILENT)?;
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
            log!("featherd: feather-ctl files does not answer: {e}");
            Err(AWAY.into())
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

    fn simple(&self, a: &Ask) -> Res<Vec<u8>> {
        self.ask(a, None, &mut |_, _| true)
    }

    fn known(&self, share: &str) -> Known {
        let state = read_small(&self.root.join("run/feather/state.json"), 256 * 1024).ok().and_then(|t| Json::parse(&t)).unwrap_or(Json::Null);
        let of = |s: &Json| -> Access {
            let Json::Obj(o) = s.get("access") else { return vec![] };
            o.iter().map(|(u, l)| (u.clone(), l.as_str().and_then(Level::parse).unwrap_or(Level::None))).collect()
        };
        let share = state.get("shares").items().iter().find(|s| s.get("name").as_str() == Some(share));
        Known {
            owner: state.get("owner").as_str().unwrap_or("").to_string(),
            guest: share.is_some_and(|s| s.get("guest").as_bool() == Some(true)),
            share: share.map(of),
            people: rules::people_from(&state),
            can_rules: state.get("can_rules").as_bool() == Some(true),
        }
    }

    fn rights_with(&self, at: &Spot, k: &Known) -> Res<Rights> {
        let access = k.share.as_ref().ok_or("That folder does not exist any more.")?;
        if !k.can_rules {
            return Ok(Rights { access: access.clone(), guest: k.guest, ..Default::default() });
        }
        let mut steps: Vec<Folder> = vec![];
        self.ask(&question(Word::Steps, at), None, &mut |_, s| {
            if let Say::Step(f) = s {
                steps.push(f);
            }
            true
        })?;
        let mut steps = steps.iter();
        let mut r = Rights { guest: k.guest, ..Rights::share(steps.next().ok_or(AWAY)?, access, &k.people) };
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

    fn space(&self, at: &Spot) -> Option<(u64, u64)> {

        let b = self.simple(&question(Word::Free, at)).ok()?;
        let (free, room) = b.split_at_checked(8)?;
        Some((u64::from_be_bytes(free.try_into().ok()?), u64::from_be_bytes(room.try_into().ok()?)))
    }
}

impl Store for NasFiles {
    fn rights(&self, at: &Spot) -> Res<Rights> {
        self.rights_with(at, &self.known(&at.share))
    }

    /// The owner of the NAS sees and changes everything on the page, whatever the rules for Windows say
    fn level(&self, me: &str, at: &Spot) -> Res<Level> {
        let k = self.known(&at.share);
        if k.share.is_some() && !me.is_empty() && k.owner == me {
            return Ok(Level::Write);
        }
        Ok(self.rights_with(at, &k)?.level(me))
    }

    fn free(&self, at: &Spot) -> Option<u64> {
        self.space(at).map(|s| s.0)
    }

    fn room(&self, at: &Spot) -> Option<u64> {
        self.space(at).map(|s| s.1)
    }

    fn look(&self, at: &Spot) -> Res<Entry> {
        let mut found = None;
        self.ask(&question(Word::Look, at), None, &mut |_, s| {
            if let Say::Entry(f) = s {
                found = Some(entry(f));
            }
            true
        })?;
        found.ok_or(AWAY.into())
    }

    fn taken(&self, at: &Spot, names: &[Name]) -> Res<Vec<(Name, bool)>> {
        let mut v = vec![];
        self.ask(&Ask { names: names.to_vec(), ..question(Word::Taken, at) }, None, &mut |_, s| {
            if let Say::Entry(f) = s {
                v.push((f.name, f.dir));
            }
            true
        })?;
        Ok(v)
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

    fn mkdir(&self, at: &Spot) -> Res<()> {
        self.simple(&question(Word::Folder, at)).map(drop)
    }

    fn rename(&self, from: &Spot, to: &Spot) -> Res<()> {
        self.simple(&Ask { names: vec![to.inside()], ..question(Word::Rename, from) }).map(drop)
    }

    fn delete(&self, _: &str, at: &Spot, names: &[Name], how: Delete, moves: &mut Moves, tell: &mut dyn FnMut(u64) -> bool) -> Res<Report> {
        let flag = if how.bin { delete::BIN } else { 0 } | if how.sure { delete::SURE } else { 0 };
        let ask = Ask { flag, names: names.to_vec(), ..question(Word::Delete, at) };
        let mut report = Report::default();
        self.with_place(at, || {
            let mut each = |s| match s {
                Say::Moved(now, before, ino) => moves.push(&at.share, &now, &before, ino.to_string().as_bytes()),
                s => report.take(s),
            };
            self.ask_to_the_end(&ask, &mut each, tell)
        })?;
        Ok(report)
    }

    fn restore(&self, _: &str, p: &Portion, sure: bool) -> Res<Report> {
        let names = std::iter::once(&p.before).chain(p.names.iter().flatten()).cloned().collect();
        let flag = if sure { delete::SURE } else { 0 };
        let ask = Ask { flag, names, ..question(Word::Restore, &Spot::new(&p.share, &p.now)) };
        let mut report = Report::default();
        self.ask_to_the_end(&ask, &mut |s| report.take(s), &mut |_| true)?;
        Ok(report)
    }

    fn open(&self, at: &Spot) -> Res<Opened> {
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

    fn create<'a>(&'a self, at: &Spot, size: u64) -> Res<Box<dyn Arriving + 'a>> {
        let up = Spot { share: at.share.clone(), path: at.path[..at.path.len().saturating_sub(1)].to_vec() };
        let mut file = None;
        let name = at.path.last().cloned().unwrap_or_default();
        let old = self.ask(&Ask { number: size, names: vec![name], ..question(Word::New, &up) }, None, &mut |t, _| {
            file = t.file();
            true
        })?;
        Ok(Box::new(Arrives { files: self, at: at.clone(), old, file: file.ok_or(AWAY)? }))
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
        let flag = match how {
            How::New => how::NEW,
            How::Replace => how::REPLACE,
            How::Both => how::BOTH,
        };
        // -1 is not a time for the helper
        let ask = Ask { flag, number: time.unwrap_or(-1) as u64, names: vec![self.old.clone()], ..question(Word::Finish, &self.at) };
        let up = Spot { share: self.at.share.clone(), path: self.at.path[..self.at.path.len() - 1].to_vec() };
        match self.files.with_place(&up, || self.files.ask(&ask, Some(&self.file), &mut |_, _| true)) {
            Err(e) if e == TAKEN => Ok(Done::Taken),
            r => Ok(Done::Yes(r?)),
        }
    }
}

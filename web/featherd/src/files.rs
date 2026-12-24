//! Files in the shared folders: what the page may ask, and how the answers leave.
//!
//! | Request | Does |
//! |---|---|
//! | `POST /api/files` | one of the words below in the field `do` |
//! | `POST /api/put` | an upload. Where it goes is in the header `X-Feather-File` |
//! | `GET /get/ID` | a download that `do=get` has prepared |
//!
//! | `do=` | With | Does |
//! |---|---|---|
//! | `list` | `path` | all entries, one per line, while they are read |
//! | `count` | `path` | how much is inside. Stops when the page hangs up |
//! | `new` | `path` `name` | makes a folder |
//! | `name` | `path` `name` `to` | gives another name |
//! | `check` | `path` `name`... | which of these names are taken, and how much space is free |
//! | `del` | `path` `name`... `how` | `bin`: to the recycle bin, `gone`: for good |
//! | `undo` | `id` | takes back what `del` did |
//! | `back` | `path` `name`... | from the recycle bin to where it was |
//! | `get` | `path` `name`... | prepares a download: one file as it is, anything else as a zip |
//!
//! Who can use a folder is changed with `POST /api/do`: `folder access` and `folder same`.
//!
//! Names of files are bytes. They travel in percent signs to us, and as JSON back: a byte that is not part of
//! UTF-8 becomes `\udc80` to `\udcff`, so nothing gets lost and the page can send the same name again.

use crate::api::App;
use crate::http::{raw_form, Conn, Out, Request, Response};
use crate::zip::Zip;
use feather_common::json::{quote, Json};
use feather_common::shares::{Access, Level, BIN};
use feather_common::util::{hex, random};
use feather_common::{log, obj, Res};
use std::collections::VecDeque;
use std::io::{self, Read, Write};
use std::sync::{Mutex, MutexGuard};
use std::time::{Duration, Instant};

pub type Name = Vec<u8>;
/// Linux takes no longer path in one piece
const MAX_PATH: usize = 4000;
const MAX_NAMES: usize = 4096;
/// Downloads that were prepared, and deletions that can be taken back
const MAX_KEPT: usize = 16;
/// Counting stops here. More than this many seconds nobody waits for a number
const COUNT_FOR: Duration = Duration::from_secs(60);
/// How often there is news about work that takes longer
const NEWS: Duration = Duration::from_millis(250);

/// A place in a shared folder. Every part has passed `good_name`, so it can only lead down.
#[derive(Debug, Clone, PartialEq, Default)]
pub struct Spot {
    pub share: String,
    pub path: Vec<Name>,
}

impl Spot {
    pub fn with(&self, name: &[u8]) -> Spot {
        let mut s = self.clone();
        s.path.push(name.to_vec());
        s
    }

    /// The recycle bin itself or something in it
    pub fn in_bin(&self) -> bool {
        self.path.first().is_some_and(|n| n == BIN.as_bytes())
    }
}

/// One step down, and nothing else. The kernel checks this again when a path is opened.
pub fn good_name(n: &[u8]) -> bool {
    !n.is_empty() && n.len() <= 255 && n != b"." && n != b".." && !n.contains(&b'/') && !n.contains(&0)
}

fn spot(path: &[u8]) -> Option<Spot> {
    let mut parts = path.split(|b| *b == b'/');
    let share = String::from_utf8(parts.next()?.to_vec()).ok()?;
    let path: Vec<Name> = parts.map(<[u8]>::to_vec).collect();
    let short = path.iter().map(|p| p.len() + 1).sum::<usize>() < MAX_PATH;
    (good_name(share.as_bytes()) && short && path.iter().all(|p| good_name(p))).then_some(Spot { share, path })
}

#[derive(Debug, Clone, PartialEq, Default)]
pub struct Entry {
    pub name: Name,
    pub dir: bool,
    pub time: i64,
    pub size: u64,
    /// Only for a folder with rules of its own. The others have those of the folder they are in
    pub rights: Option<Box<Rights>>,
}

/// Who can use a folder, and why. The page shows exactly this, see "Files" in web/README.md
#[derive(Debug, Clone, PartialEq, Default)]
pub struct Rights {
    /// The folder has rules of its own
    pub own: bool,
    /// The folder whose rules count here, as a path in the share. Empty: the shared folder itself
    pub from: Vec<Name>,
    /// What each person really can do here
    pub access: Access,
    /// For whom a folder above is closed, and which one
    pub shut: Vec<(String, Vec<Name>)>,
    /// Only with `own`: what is stored, also for people in `shut`
    pub rules: Option<Access>,
    /// Entries for people who do not exist any more
    pub unknown: u32,
}

impl Rights {
    pub fn level(&self, me: &str) -> Level {
        self.access.iter().find(|(u, _)| u == me).map_or(Level::None, |(_, l)| *l)
    }

    fn write(&self, o: &mut String) {
        o.push_str(&format!("{{\"own\":{},\"from\":", self.own));
        quote_name(&self.from.join(&b'/'), o);
        o.push_str(",\"access\":");
        rules_json(&self.access).write(o);
        o.push_str(",\"shut\":{");
        for (i, (u, p)) in self.shut.iter().enumerate() {
            o.push_str(if i > 0 { "," } else { "" });
            quote(u, o);
            o.push(':');
            quote_name(&p.join(&b'/'), o);
        }
        o.push('}');
        o.push_str(",\"rules\":");
        self.rules.as_ref().map_or(Json::Null, rules_json).write(o);
        o.push_str(&format!(",\"unknown\":{}}}", self.unknown));
    }
}

#[derive(Debug, Clone, Copy, PartialEq, Default)]
pub struct Sum {
    pub files: u64,
    pub folders: u64,
    pub bytes: u64,
}

#[derive(Debug, Clone, Copy, PartialEq)]
pub enum How {
    New,
    /// The old file goes to the recycle bin, if there is one
    Replace,
    /// The new one gets a number
    Both,
}

pub enum Done {
    Yes(Name),
    Taken,
}

/// A file that arrives. Dropped before `finish`, nothing of it is left.
pub trait Arriving: Write {
    fn finish(self: Box<Self>, how: How, time: Option<i64>) -> Res<Done>;
}

pub type Reader = Box<dyn Read + Send>;
/// Path below the place where a walk began, the entry, and its content if it is a file
pub type Visit<'a> = dyn FnMut(&[Name], &Entry, Option<Reader>) -> io::Result<()> + 'a;

/// Where the files are. `me` is the person who is signed in: folders they may not open are left out.
pub trait Store {
    /// Who can use a folder. For a file: the folder it is in
    fn rights(&self, at: &Spot) -> Res<Rights>;
    fn free(&self, at: &Spot) -> Option<u64>;
    fn look(&self, at: &Spot) -> Res<Entry>;
    /// In any order, until `each` returns false
    fn list(&self, at: &Spot, each: &mut dyn FnMut(&Entry) -> bool) -> Res<()>;
    fn count(&self, me: &str, at: &Spot, tell: &mut dyn FnMut(Sum) -> bool) -> Res<Sum>;
    fn mkdir(&self, at: &Spot) -> Res<()>;
    /// Never replaces anything
    fn rename(&self, from: &Spot, to: &Spot) -> Res<()>;
    /// `moved` gets where things are now and where they were
    fn delete(&self, me: &str, at: &Spot, bin: bool, moved: &mut Vec<(Spot, Spot)>, tell: &mut dyn FnMut() -> bool) -> Res<()>;
    /// Back to where it was, or beside it if the name is taken again
    fn restore(&self, from: &Spot, to: &Spot) -> Res<()>;
    fn open(&self, at: &Spot, from: u64) -> Res<Reader>;
    fn walk(&self, me: &str, at: &Spot, visit: &mut Visit) -> io::Result<()>;
    fn create<'a>(&'a self, at: &Spot, size: u64) -> Res<Box<dyn Arriving + 'a>>;
}

/// Work whose result is sent while it is done
#[derive(Debug, Clone, PartialEq)]
pub enum Job {
    List { at: Spot },
    Count { at: Spot },
    Delete { at: Spot, names: Vec<Name>, bin: bool },
    Undo { moved: Vec<(Spot, Spot)> },
    File { at: Spot, from: u64, len: u64 },
    Zip { at: Spot, names: Vec<Name> },
}

#[derive(Debug, Clone, PartialEq)]
struct Ticket {
    id: String,
    at: Spot,
    names: Vec<Name>,
}

#[derive(Default)]
pub struct Kept {
    tickets: Mutex<VecDeque<Ticket>>,
    undo: Mutex<VecDeque<(String, Vec<(Spot, Spot)>)>>,
}

fn lock<T>(m: &Mutex<T>) -> MutexGuard<'_, T> {
    m.lock().unwrap_or_else(|e| e.into_inner())
}

fn new_id() -> Res<String> {
    let mut b = [0; 16];
    random(&mut b).map_err(|_| "The NAS has a problem. Restart it.")?;
    Ok(hex(&b))
}

fn keep<T>(m: &Mutex<VecDeque<T>>, t: T) {
    let mut q = lock(m);
    if q.len() >= MAX_KEPT {
        q.pop_front();
    }
    q.push_back(t);
}

/// A name as JSON, whatever bytes are in it
pub fn quote_name(n: &[u8], o: &mut String) {
    let mut part = String::new();
    o.push('"');
    for c in n.utf8_chunks() {
        part.clear();
        quote(c.valid(), &mut part);
        o.push_str(&part[1..part.len() - 1]);
        for b in c.invalid() {
            o.push_str(&format!("\\udc{b:02x}"));
        }
    }
    o.push('"');
}

fn rules_json(a: &Access) -> Json {
    Json::Obj(a.iter().map(|(u, l)| (u.clone(), Json::str(l.name()))).collect())
}

/// `["d","Name",time,size,rights]`
fn line(e: &Entry, o: &mut String) {
    o.push_str(if e.dir { "[\"d\"," } else { "[\"f\"," });
    quote_name(&e.name, o);
    o.push_str(&format!(",{},{}", e.time, e.size));
    if let Some(r) = &e.rights {
        o.push(',');
        r.write(o);
    }
    o.push_str("]\n");
}


fn yes(j: Json) -> Response {
    Response::json(200, j.text())
}

fn no(status: u16, text: &str) -> Response {
    Response::json(status, obj! { "ok": Json::Bool(false), "text": Json::str(text) }.text())
}

const OLD_PAGE: &str = "Load the page again.";
const NO_CHANGE: &str = "You can only look at this folder.";
const NO_LOOK: &str = "You have no access to this folder.";

/// What `POST /api/files` asks for, taken apart
struct Asked {
    word: String,
    at: Spot,
    names: Vec<Name>,
    to: Name,
    how: String,
    id: String,
}

fn asked(body: &[u8]) -> Option<Asked> {
    let mut a = Asked {
        word: String::new(), at: Spot::default(), names: vec![], to: vec![], how: String::new(), id: String::new(),
    };
    for (k, v) in raw_form(body, MAX_NAMES + 8)? {
        let text = |v: Vec<u8>| String::from_utf8(v).ok();
        match k.as_str() {
            "do" => a.word = text(v)?,
            "path" => a.at = spot(&v)?,
            "name" => a.names.push(Some(v).filter(|v| good_name(v))?),
            "to" => a.to = Some(v).filter(|v| good_name(v))?,
            "how" => a.how = text(v)?,
            "id" => a.id = text(v)?,

            _ => return None,
        }
    }
    Some(a)
}

impl App {
    fn can(&self, me: &str, at: &Spot, need: Level) -> Res<&dyn Store> {
        let store = self.store().ok_or("The files are not available.")?;
        let have = store.rights(at)?.level(me);
        match (need, have) {
            (_, Level::None) => Err(NO_LOOK.into()),
            (Level::Write, Level::Read) => Err(NO_CHANGE.into()),
            _ => Ok(store),
        }
    }

    pub fn files(&self, me: &str, body: &[u8]) -> Response {
        let Some(a) = asked(body) else { return no(400, OLD_PAGE) };
        match self.files_do(me, a) {
            Ok(r) => r,
            Err(t) => no(400, &t),
        }
    }

    fn files_do(&self, me: &str, a: Asked) -> Res<Response> {
        let job = |j| Ok(Response { job: Some(Box::new(j)), ..Response::json(200, String::new()) });
        let ok = || yes(obj! { "ok": Json::Bool(true) });
        let one = || a.names.first().filter(|_| a.names.len() == 1).ok_or(OLD_PAGE);
        if a.word == "undo" {
            let mut q = lock(&self.kept.undo);
            let i = q.iter().position(|(id, _)| *id == a.id).ok_or("It is too late to undo this.")?;
            let moved = q.remove(i).map(|u| u.1).unwrap_or_default();
            return job(Job::Undo { moved });
        }
        // The page never changes the bin itself, only what is in it
        let bin = |names: &[Name]| a.at.path.is_empty() && names.iter().any(|n| n == BIN.as_bytes());
        match a.word.as_str() {
            "list" => {
                self.can(me, &a.at, Level::Read)?;
                job(Job::List { at: a.at })
            }
            "count" => {
                self.can(me, &a.at, Level::Read)?;
                job(Job::Count { at: a.at })
            }
            "new" => {
                let name = one()?;
                let to = a.at.with(name);
                self.can(me, &a.at, Level::Write)?.mkdir(&to)?;
                Ok(ok())
            }
            "name" => {
                let (from, to) = (a.at.with(one()?), a.at.with(&a.to));
                if a.to.is_empty() || bin(&a.names) || bin(std::slice::from_ref(&a.to)) {
                    return Err("The recycle bin keeps its name.".into());
                }
                self.can(me, &from, Level::Write)?;
                self.can(me, &a.at, Level::Write)?.rename(&from, &to)?;
                Ok(ok())
            }
            "check" => {
                let store = self.can(me, &a.at, Level::Write)?;
                let mut o = String::from("{\"ok\":true,\"taken\":[");
                for (i, n) in a.names.iter().filter(|n| store.look(&a.at.with(n)).is_ok()).enumerate() {
                    if i > 0 {
                        o.push(',');
                    }
                    quote_name(n, &mut o);
                }
                o.push_str(&format!("],\"free\":{}}}", Json::opt(store.free(&a.at)).text()));
                Ok(Response::json(200, o))
            }
            "del" => {
                self.can(me, &a.at, Level::Write)?;
                if bin(&a.names) {
                    return Err("The recycle bin can be switched off in the properties of the folder.".into());
                }
                job(Job::Delete { at: a.at, names: a.names, bin: a.how != "gone" })
            }
            "back" => {
                self.can(me, &a.at, Level::Write)?;
                if !a.at.in_bin() {
                    return Err(OLD_PAGE.into());
                }
                let home = Spot { share: a.at.share.clone(), path: a.at.path[1..].to_vec() };
                job(Job::Undo { moved: a.names.iter().map(|n| (a.at.with(n), home.with(n))).collect() })
            }
            "get" => {
                self.can(me, &a.at, Level::Read)?;
                let id = new_id()?;
                keep(&self.kept.tickets, Ticket { id: id.clone(), at: a.at, names: a.names });
                Ok(yes(obj! { "ok": Json::Bool(true), "id": Json::Str(id) }))
            }

            _ => Err(OLD_PAGE.into()),
        }
    }

    /// `GET /get/ID`
    pub fn download(&self, me: &str, id: &str, r: &Request) -> Response {
        let gone = "This download is over. Start it again on the page of the NAS.\n";
        let Some(t) = lock(&self.kept.tickets).iter().find(|t| t.id == id).cloned() else {
            return Response::text(404, gone);
        };
        let look = || -> Res<Option<Entry>> {
            let store = self.can(me, &t.at, Level::Read)?;
            Ok(if let [n] = &t.names[..] { Some(store.look(&t.at.with(n))?).filter(|e| !e.dir) } else { None })
        };
        let one = match look() {
            Ok(e) => e,
            Err(e) => return Response::text(404, format!("{e}\n")),
        };
        // Nothing in a file may ever run as a part of this page, so a browser gets it as something to store
        let safe = "Content-Security-Policy: sandbox; default-src 'none'\r\nCache-Control: no-store\r\n";
        let kind = "application/octet-stream";
        let Some(e) = one else {
            let first = t.names.first().filter(|_| t.names.len() == 1).or(t.at.path.last());
            let mut name = first.cloned().unwrap_or_else(|| t.at.share.clone().into_bytes());
            name.extend(b".zip");
            let headers = format!("{safe}{}", disposition(&name));
            return Response { status: 200, kind, headers, job: Some(Box::new(Job::Zip { at: t.at, names: t.names })), ..Default::default() };
        };
        let tag = format!("\"{:x}-{:x}\"", e.size, e.time);
        let mut headers = format!("{safe}{}Accept-Ranges: bytes\r\nETag: {tag}\r\n", disposition(&e.name));
        // Going on with a file that has changed would glue two different ones together
        let same = r.if_range.as_ref().is_none_or(|t| *t == tag);
        let (status, from, len) = match r.range.as_deref().filter(|_| same).map(|t| range(t, e.size)) {
            None | Some(Range::All) => (200, 0, e.size),
            Some(Range::Part(from, len)) => {
                headers += &format!("Content-Range: bytes {from}-{}/{}\r\n", from + len - 1, e.size);
                (206, from, len)
            }
            Some(Range::Bad) => {
                let headers = format!("Content-Range: bytes */{}\r\n", e.size);
                return Response { headers, ..Response::text(416, "") };
            }
        };
        headers += &format!("Content-Length: {len}\r\n");
        let at = t.at.with(&e.name);
        Response { status, kind, headers, job: Some(Box::new(Job::File { at, from, len })), ..Default::default() }
    }

    /// `POST /api/put`. What of the body was not read is seen by `Conn::is_stuck`
    pub fn upload(&self, me: &str, r: &Request, c: &mut Conn) -> Response {
        let (mut at, mut how, mut time) = (None, How::New, None);
        for (k, v) in r.file.as_ref().and_then(|f| raw_form(f.as_bytes(), 3)).unwrap_or_default() {
            match (k.as_str(), &v[..]) {
                ("path", p) => at = spot(p),
                ("how", b"replace") => how = How::Replace,
                ("how", b"both") => how = How::Both,
                ("time", t) => time = std::str::from_utf8(t).ok().and_then(|t| t.parse().ok()),
                _ => {}
            }
        }
        let Some(at) = at.filter(|a| !a.path.is_empty()) else { return no(400, OLD_PAGE) };
        let into = Spot { share: at.share.clone(), path: at.path[..at.path.len() - 1].to_vec() };
        let mut go = || -> Res<Done> {
            let store = self.can(me, &into, Level::Write)?;
            if how == How::New && store.look(&at).is_ok() {
                return Ok(Done::Taken);
            }
            if store.free(&into).is_some_and(|f| f < r.length) {
                return Err("There is not enough space on the disk.".into());
            }
            let mut file = store.create(&at, r.length)?;
            let mut buf = vec![0; 64 * 1024];
            loop {
                let n = c.piece(&mut buf).map_err(|_| "The upload was cut off.")?;
                if n == 0 {
                    return file.finish(how, time);
                }
                file.write_all(&buf[..n]).map_err(|e| match e.kind() {
                    io::ErrorKind::StorageFull | io::ErrorKind::QuotaExceeded => "There is not enough space on the disk.",
                    _ => "The file could not be stored.",
                })?;
            }
        };
        match go() {
            Ok(Done::Taken) => no(409, "There is already something with that name."),
            Ok(Done::Yes(name)) => {
                let mut o = String::from("{\"ok\":true,\"name\":");
                quote_name(&name, &mut o);
                Response::json(200, o + "}")
            }
            Err(e) => no(400, &e),
        }
    }

    /// Does the work and sends the answer. An error ends the connection: the other side sees that it is not complete
    pub fn work(&self, me: &str, job: &Job, o: &mut Out) -> io::Result<()> {
        let Some(store) = self.store() else { return Err(io::ErrorKind::NotFound.into()) };
        let mut news = Instant::now();
        let mut due = move || {
            let now = news.elapsed() >= NEWS;
            if now {
                news = Instant::now();
            }
            now
        };
        let said = |r: Res<()>| match r {
            Ok(()) => "{\"ok\":true}\n".to_string(),
            Err(t) => obj! { "ok": Json::Bool(false), "text": Json::str(t) }.text() + "\n",
        };
        match job {
            Job::List { at } => {
                let rights = store.rights(at).unwrap_or_default();
                let head = obj! {
                    "can": Json::str(rights.level(me).name()),
                    "bin": Json::Bool(store.look(&Spot { share: at.share.clone(), path: vec![BIN.into()] }).is_ok_and(|e| e.dir)),
                    "free": Json::opt(store.free(at)),
                };
                let mut head = head.text();
                head.truncate(head.len() - 1);
                head.push_str(",\"rights\":");
                rights.write(&mut head);
                writeln!(o, "{head}}}")?;
                let (mut n, mut s, mut bad) = (0u32, String::new(), None);
                let r = store.list(at, &mut |e| {
                    s.clear();
                    line(e, &mut s);
                    n += 1;
                    // The first page of a large folder is there at once
                    let sent = o.write_all(s.as_bytes()).and_then(|()| if n == 100 || due() { o.flush() } else { Ok(()) });
                    bad = sent.err();
                    bad.is_none()
                });
                if let Some(e) = bad {
                    return Err(e);
                }
                o.write_all(said(r).as_bytes())
            }
            Job::Count { at } => {
                let start = Instant::now();
                let show = |s: Sum| format!("{{\"files\":{},\"folders\":{},\"bytes\":{}", s.files, s.folders, s.bytes);
                let mut late = false;
                let mut last = Sum::default();
                let r = store.count(me, at, &mut |s| {
                    last = s;
                    if !due() {
                        return true;
                    }
                    late = start.elapsed() > COUNT_FOR;
                    !late && !o.is_gone() && writeln!(o, "{}}}", show(s)).and_then(|()| o.flush()).is_ok()
                });
                match r {
                    Ok(s) => writeln!(o, "{},\"ok\":true}}", show(s)),
                    Err(_) if late => writeln!(o, "{},\"ok\":true,\"more\":true}}", show(last)),
                    r => o.write_all(said(r.map(|_| ())).as_bytes()),
                }
            }
            Job::Delete { at, names, bin } => {
                let (mut n, mut moved) = (0u64, vec![]);
                let mut r = Ok(());
                for name in names {
                    r = store.delete(me, &at.with(name), *bin && !at.in_bin(), &mut moved, &mut || {
                        n += 1;
                        !due() || (!o.is_gone() && writeln!(o, "{{\"n\":{n}}}").and_then(|()| o.flush()).is_ok())
                    });
                    if r.is_err() {
                        break;
                    }
                }
                let mut end = said(r);
                if !moved.is_empty() {
                    if let Ok(id) = new_id() {
                        end = end.replacen('{', &format!("{{\"undo\":\"{id}\","), 1);
                        keep(&self.kept.undo, (id, moved));
                    }
                }
                o.write_all(end.as_bytes())
            }
            Job::Undo { moved } => {
                let mut r = Ok(());
                for (n, (now, before)) in moved.iter().rev().enumerate() {
                    if let Err(e) = store.restore(now, before) {
                        r = Err(e);
                    }
                    if due() {
                        writeln!(o, "{{\"n\":{n}}}")?;
                        o.flush()?;
                    }
                }
                o.write_all(said(r).as_bytes())
            }
            Job::File { at, from, len } => {
                let mut f = store.open(at, *from).map_err(io::Error::other)?;
                copy(&mut f, o, *len, |_| ())
            }
            Job::Zip { at, names } => {
                let mut z = Zip::new(o);
                let all = [None];
                let tops: Vec<Option<&Name>> = if names.is_empty() { all.to_vec() } else { names.iter().map(Some).collect() };
                for name in tops {
                    let top = name.map_or(at.clone(), |n| at.with(n));
                    let base = name.or(at.path.last()).cloned().unwrap_or_else(|| at.share.clone().into_bytes());
                    store.walk(me, &top, &mut |below, e, content| {
                        // Deleted files are not part of the folder
                        if top.path.is_empty() && below.first().is_some_and(|n| n == BIN.as_bytes()) {
                            return Ok(());
                        }
                        let path = std::iter::once(&base).chain(below).cloned().collect::<Vec<_>>();
                        match content {
                            Some(mut c) => z.file(&path, e.time, e.size, &mut c),
                            None => z.folder(&path, e.time),
                        }
                    })?;
                }
                z.end()
            }
        }
    }
}

/// Exactly `len` bytes. Less is an error, because the other side was told how much comes
pub fn copy(from: &mut dyn Read, to: &mut dyn Write, mut len: u64, mut each: impl FnMut(&[u8])) -> io::Result<()> {
    let mut buf = vec![0; 16 * 1024];
    while len > 0 {
        let most = len.min(buf.len() as u64) as usize;
        let n = match from.read(&mut buf[..most]) {
            Err(e) if e.kind() == io::ErrorKind::Interrupted => continue,
            r => r?,
        };
        if n == 0 {
            log!("featherd: a file got shorter while it was sent");
            return Err(io::ErrorKind::UnexpectedEof.into());
        }
        each(&buf[..n]);
        to.write_all(&buf[..n])?;
        len -= n as u64;
    }
    Ok(())
}

#[derive(Debug, PartialEq)]
enum Range {
    All,
    Part(u64, u64),
    Bad,
}

/// One range, as browsers send it to go on with a download. Several at once are answered with the whole file.
fn range(text: &str, size: u64) -> Range {
    let Some((a, b)) = text.strip_prefix("bytes=").filter(|t| !t.contains(',')).and_then(|t| t.split_once('-')) else {
        return Range::All;
    };
    let num = |s: &str| Some(s).filter(|s| s.len() < 19 && s.bytes().all(|b| b.is_ascii_digit())).and_then(|s| s.parse::<u64>().ok());
    match (num(a), num(b)) {
        (Some(a), _) if a >= size => Range::Bad,
        (Some(a), None) if b.is_empty() => Range::Part(a, size - a),
        (Some(a), Some(b)) if b >= a => Range::Part(a, (b + 1).min(size) - a),
        // The last bytes
        (None, Some(n)) if a.is_empty() && n > 0 && size > 0 => Range::Part(size - n.min(size), n.min(size)),
        (None, Some(_)) if a.is_empty() => Range::Bad,
        _ => Range::All,
    }
}

/// Letters that make a name look like another one: marks for the direction of writing, and invisible ones
fn tricky(c: char) -> bool {
    c.is_control() || matches!(c, '\u{200b}' | '\u{200e}' | '\u{200f}' | '\u{202a}'..='\u{202e}' | '\u{2028}' | '\u{2029}' | '\u{2060}'..='\u{2069}' | '\u{61c}' | '\u{feff}')
}

/// Always stored, never shown. The name in both spellings of the standard, without anything that could end the header.
fn disposition(name: &[u8]) -> String {
    let name: String = String::from_utf8_lossy(name).chars().map(|c| if tricky(c) || c == '/' || c == '\\' { '_' } else { c }).collect();
    let plain: String = name.chars().map(|c| if c.is_ascii() && !matches!(c, '"' | '%' | ';') { c } else { '_' }).collect();
    let mut o = format!("Content-Disposition: attachment; filename=\"{plain}\"; filename*=UTF-8''");
    for b in name.bytes() {
        if b.is_ascii_alphanumeric() || matches!(b, b'.' | b'-' | b'_') {
            o.push(b as char);
        } else {
            o.push_str(&format!("%{b:02X}"));
        }
    }
    o + "\r\n"
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn paths_only_lead_down() {
        let s = spot(b"Photos/2024/a b").unwrap();
        assert_eq!((s.share.as_str(), s.path.len()), ("Photos", 2));
        assert!(spot(b"Photos").unwrap().path.is_empty());
        assert!(spot(b"Photos/\xff\n<b>").is_some(), "a file may have any name");
        for bad in [&b""[..], b"/", b"Photos/", b"/etc", b"Photos//a", b"Photos/..", b"Photos/../x", b"Photos/./x", b"..", b"Photos/a\0b", b"\xff/a"] {
            assert_eq!(spot(bad), None, "{bad:?}");
        }
        assert!(spot(format!("A/{}", "x".repeat(256)).as_bytes()).is_none());
        assert!(spot(format!("A{}", "/x".repeat(2000)).as_bytes()).is_none());
    }

    #[test]
    fn names_survive() {
        let q = |n: &[u8]| {
            let mut o = String::new();
            quote_name(n, &mut o);
            o
        };
        assert_eq!(q(b"a\"b"), "\"a\\\"b\"");
        assert_eq!(q(b"\xff<b>\n\xc3"), "\"\\udcff\\u003cb\\u003e\\n\\udcc3\"");
        assert_eq!(q("ä😀".as_bytes()), "\"ä😀\"");
        // A lone surrogate written as UTF-8 is not UTF-8, so it cannot be mixed up with a strange byte
        assert_eq!(q(b"\xed\xb2\x80"), "\"\\udced\\udcb2\\udc80\"");
    }

    #[test]
    fn rights_as_the_page_reads_them() {
        let all = |l| vec![("anna".to_string(), l), ("tv".to_string(), Level::None)];
        let r = Rights {
            own: true, from: vec![b"A\"b".to_vec(), b"\xff".to_vec()], access: all(Level::Write), shut: vec![("tv".into(), vec![])], rules: Some(all(Level::Read)), unknown: 1,
        };
        let mut o = String::new();
        r.write(&mut o);
        assert_eq!(o, "{\"own\":true,\"from\":\"A\\\"b/\\udcff\",\"access\":{\"anna\":\"write\",\"tv\":\"none\"},\"shut\":{\"tv\":\"\"},\"rules\":{\"anna\":\"read\",\"tv\":\"none\"},\"unknown\":1}");
        assert_eq!((r.level("anna"), r.level("tv"), r.level("nobody")), (Level::Write, Level::None, Level::None));
    }

    #[test]
    fn ranges() {
        for (t, want) in [
            ("bytes=0-", Range::Part(0, 100)),
            ("bytes=10-19", Range::Part(10, 10)),
            ("bytes=90-500", Range::Part(90, 10)),
            ("bytes=99-", Range::Part(99, 1)),
            ("bytes=-5", Range::Part(95, 5)),
            ("bytes=-500", Range::Part(0, 100)),
            ("bytes=100-", Range::Bad),
            ("bytes=-0", Range::Bad),
            ("bytes=5-4", Range::All),
            ("bytes=0-1,5-6", Range::All),
            ("bytes=+1-2", Range::All),
            ("bytes=99999999999999999999-", Range::All),
            ("items=0-1", Range::All),
            ("bytes", Range::All),
        ] {
            assert_eq!(range(t, 100), want, "{t}");
        }
        assert_eq!(range("bytes=0-", 0), Range::Bad);
        assert_eq!(range("bytes=-1", 0), Range::Bad);
    }

    #[test]
    fn a_name_cannot_leave_its_header() {
        let d = disposition("a\"; x=\r\nSet-Cookie: b;ü%\u{202e}gpj.exe".as_bytes());
        assert_eq!(d.matches("\r\n").count(), 1);
        assert!(d.starts_with("Content-Disposition: attachment; filename=\"a__ x=__Set-Cookie: b____gpj.exe\"; filename*=UTF-8''a%22%3B%20"), "{d}");
        assert!(!d.contains("%E2%80%AE"));
        assert!(disposition(b"\xff").contains("%EF%BF%BD"));
    }
}

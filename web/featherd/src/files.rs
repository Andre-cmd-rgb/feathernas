//! Files in the shared folders: what the page may ask, and how the answers leave.
//!
//! | Request | Does |
//! |---|---|
//! | `POST /api/files` | one of the words below in the field `do` |
//! | `POST /api/put` | an upload. Where it goes is in the header `X-Feather-File` |
//! | `GET /get/ID` | a download that `do=get` has prepared, or a file to look at from `do=see` |
//!
//! | `do=` | With | Does |
//! |---|---|---|
//! | `list` | `path` | all entries, one per line, while they are read |
//! | `count` | `path` | how much is inside. Stops when the page hangs up |
//! | `new` | `path` `name` | makes a folder |
//! | `name` | `path` `name` `to` | gives another name |
//! | `check` | `path` `name`... | which of these names are taken, and how much space is free |
//! | `del` | `path` `name`... `how` `id` | `bin`: to the recycle bin, `gone`: for good. The same `id`: one Undo |
//! | `undo` | `id` | takes back what `del` did |
//! | `bin` | `who` | what is in the recycle bins of all shared folders, the newest first |
//! | `back` | `thing`... | from the recycle bin to where it was |
//! | `gone` | `thing`... | out of the recycle bin, for good |
//! | `get` | `path` `name`... | prepares a download: one file as it is, anything else as a zip |
//! | `see` | `path` `name` | the same for one picture, video or text that the page shows. Only names that end like in `SHOWN` |
//! | `pick` | `path` `name`... `into` `how` | copies from a USB stick into the folder `into`, all of `path` without a name. `how`, if a name is taken there: `skip` or `both` |
//!
//! A `path` can also lead to a USB stick: then its shared folder is `:usb-`, the part, `-` and the number of the disk, such as `:usb-sdc1-12`.
//! `list`, `count`, `get`, `see` and `pick` work there, nothing else does.
//!
//! A `thing` is the shared folder and the path in its recycle bin, as `bin` gives it. No other word leads into one.
//!
//! Who can use a folder is changed with `POST /api/do`: `folder access` and `folder same`.
//!
//! Names of files are bytes. They travel in percent signs to us, and as JSON back: a byte that is not part of
//! UTF-8 becomes `\udc80` to `\udcff`, so nothing gets lost and the page can send the same name again.

use crate::api::App;
use crate::http::{raw_form, Conn, Out, Request, Response};
use crate::os::StepBack;
use crate::undo::{Again, Moves, Portion, Running, Undo, WAIT};
use crate::zip::Zip;
use feather_common::files::{Found, Stick};
use feather_common::json::{quote_name, Json};
pub use feather_common::rules::{good_name, Rights};
use feather_common::rules::{good_path, stick_name, stick_path};
use feather_common::shares::{Level, BIN};
use feather_common::util::{hex, now_nanos, random};
use feather_common::{log, obj, Res};
use std::collections::VecDeque;
use std::io::{self, Read, Write};
use std::net::IpAddr;
use std::sync::{Arc, Mutex, MutexGuard, OnceLock};
use std::time::{Duration, Instant};

pub type Name = Vec<u8>;
const MAX_NAMES: usize = 4096;
/// Downloads that were prepared, and as many pictures, videos and texts
const MAX_KEPT: usize = 16;
/// What the page may show, and what we call it. The ending of the name decides, never what is in the file and never the browser.
/// Nothing that a browser could run is in here: HTML and SVG can only be downloaded. The page has the same list, `SEEN`
const SHOWN: &[(&str, &str)] = &[
    ("jpg jpeg jfif", "image/jpeg"),
    ("png", "image/png"),
    ("gif", "image/gif"),
    ("webp", "image/webp"),
    ("avif", "image/avif"),
    ("bmp", "image/bmp"),
    ("heic", "image/heic"),
    ("heif", "image/heif"),
    ("mp4 m4v", "video/mp4"),
    ("mov", "video/quicktime"),
    ("webm", "video/webm"),
    ("mkv", "video/x-matroska"),
    ("txt text md markdown log csv tsv json xml yaml yml toml ini cfg conf nfo srt vtt cue m3u", "text/plain; charset=utf-8"),
];
/// So many deleted things are shown. There can be 100,000 of them, and nobody looks through more than this
const MAX_DELETED: usize = 1000;
/// So many names of things that were not done are told
const MAX_LEFT: usize = 20;
/// How often a file on its way renews the session
const STILL_HERE: Duration = Duration::from_secs(300);
/// Counting stops here. More than this many seconds nobody waits for a number
const COUNT_FOR: Duration = Duration::from_secs(60);
/// So long a place in line is waited for
const WAIT_FOR: Duration = Duration::from_secs(3);
/// How often there is news about work that takes longer
const NEWS: Duration = Duration::from_millis(250);

/// A place in a shared folder. Every part has passed `good_name`, so it can only lead down.
#[derive(Debug, Clone, PartialEq, Default)]
pub struct Spot {
    pub share: String,
    pub path: Vec<Name>,
}

impl Spot {
    /// `path` in the share. Empty: the shared folder itself
    pub fn new(share: &str, path: &[u8]) -> Spot {
        Spot { share: share.into(), path: path.split(|b| *b == b'/').filter(|n| !n.is_empty()).map(<[u8]>::to_vec).collect() }
    }

    /// As the helper wants it: names with `/` between them
    pub fn inside(&self) -> Name {
        self.path.join(&b'/')
    }

    pub fn with(&self, name: &[u8]) -> Spot {
        let mut s = self.clone();
        s.path.push(name.to_vec());
        s
    }

    /// Where this is after it was deleted
    fn deleted(&self) -> Spot {
        Spot { share: self.share.clone(), path: std::iter::once(BIN.into()).chain(self.path.iter().cloned()).collect() }
    }

    /// On a USB stick, where everything can only be read
    pub fn is_stick(&self) -> bool {
        Stick::is(self.share.as_bytes())
    }

    /// What a zip of this is called
    fn title(&self) -> Name {
        self.path.last().cloned().unwrap_or_else(|| if self.is_stick() { b"USB stick".to_vec() } else { self.share.clone().into_bytes() })
    }

    /// The recycle bin itself or something in it
    pub fn in_bin(&self) -> bool {
        !self.is_stick() && self.path.first().is_some_and(|n| n == BIN.as_bytes())
    }
}

pub fn spot(path: &[u8]) -> Option<Spot> {
    let end = path.iter().position(|b| *b == b'/').unwrap_or(path.len());
    let share = std::str::from_utf8(&path[..end]).ok().filter(|s| good_name(s.as_bytes()))?;
    let rest = path.get(end + 1..);
    rest.is_none_or(if Stick::is(share.as_bytes()) { stick_path } else { good_path }).then(|| Spot::new(share, rest.unwrap_or(b"")))
}

#[derive(Debug, Clone, PartialEq, Default)]
pub struct Entry {
    pub name: Name,
    pub dir: bool,
    pub time: i64,
    pub size: u64,
    /// Only in the recycle bin: where it was, if that is not the same place as in there
    pub home: Name,
    /// Only in the recycle bin: who has deleted it, if that is known
    pub who: Option<String>,
    /// Only for a folder with rules of its own. The others have those of the folder they are in
    pub rights: Option<Box<Rights>>,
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
    /// The old file goes to the recycle bin. Refused if there is none
    Replace,
    /// The old file is gone for good
    Gone,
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

/// A file that we cannot have open ourselves. Its content comes from somebody else, piece by piece
pub trait Far: Read + std::fmt::Debug + Send {
    /// Goes on from this byte
    fn at(&mut self, from: u64) -> io::Result<()>;
}

/// What is in a file. A real one can be sent without going through our memory
#[derive(Debug)]
pub enum Content {
    /// Together with its mark from the moment when it was opened
    #[cfg_attr(not(target_os = "linux"), allow(dead_code))]
    File(std::fs::File, Vec<u8>),
    /// On a USB stick
    #[cfg_attr(not(target_os = "linux"), allow(dead_code))]
    Far(Box<dyn Far>),
    #[cfg_attr(target_arch = "arm", allow(dead_code))]
    Memory(io::Cursor<Vec<u8>>),
}

impl Read for Content {
    fn read(&mut self, to: &mut [u8]) -> io::Result<usize> {
        match self {
            Content::File(f, _) => f.read(to),
            Content::Far(f) => f.read(to),
            Content::Memory(c) => c.read(to),
        }
    }
}

impl Content {
    /// Somebody has written to the file since it was opened, so what was read may be half old and half new. Then a
    /// download of it alone must not look complete, and in a zip a note names it
    pub fn check(&self) -> io::Result<()> {
        #[cfg(target_os = "linux")]
        if let Content::File(f, mark) = self {
            if feather_common::kernel::stat_open(f)?.mark() != *mark {
                log!("featherd: a file was changed while it was sent");
                return Err(io::ErrorKind::InvalidData.into());
            }
        }
        Ok(())
    }
}

pub struct Opened {
    pub entry: Entry,
    /// Changes when the file does
    pub tag: String,
    pub content: Content,
}

#[derive(Debug, Clone, Copy, PartialEq)]
pub struct Delete {
    /// Into the recycle bin. Else for good
    pub bin: bool,
    /// Also folders with rules of their own
    pub sure: bool,
    /// Out of the recycle bin: only what was there at that time, in milliseconds since 1970. Else 0
    pub seen: u64,
}

/// What came of a deletion or of its opposite
#[derive(Debug, Default)]
pub struct Report {
    /// What was not done, and why
    pub left: Vec<(Name, String)>,
    /// Some of them wait for a yes to this question
    pub ask: Option<String>,
    /// Put back: the folder where they are now, with its shared folder
    pub place: Name,
}

/// Path below the place where a walk began, the entry, and its content if it is a file
pub type Visit<'a> = dyn FnMut(&[Name], &Entry, Option<Content>) -> io::Result<()> + 'a;

/// Where the files are. `me` is the person who is signed in: folders they may not open are left out.
pub trait Store {
    /// Who can use a folder. For a file: the folder it is in
    fn rights(&self, at: &Spot) -> Res<Rights>;
    /// What this person may do on the page
    fn level(&self, me: &str, at: &Spot) -> Res<Level> {
        Ok(self.rights(at)?.level(me))
    }
    fn free(&self, at: &Spot) -> Option<u64>;
    /// How much of it an upload may use
    fn room(&self, at: &Spot) -> Option<u64> {
        self.free(at)
    }
    fn look(&self, at: &Spot) -> Res<Entry>;
    /// Which of these names exist in a folder, and whether each is a folder. In `home` is what `create` wants to see before that one
    /// is gone for good. And which folder this is, or nothing if the store does not know
    fn taken(&self, at: &Spot, names: &[Name]) -> Res<(Vec<Found>, Vec<u8>)>;
    /// All shared folders that this person may open, by name
    fn shares(&self, me: &str) -> Vec<String>;
    /// What this person may see in the recycle bin of a shared folder, in any order. The name is the path in there, the time is when
    /// it was deleted, 0 if nobody knows it. `None` now and then. Until `each` returns false
    fn deleted(&self, me: &str, share: &str, each: &mut dyn FnMut(Option<Entry>) -> bool) -> Res<()>;
    /// In any order, until `each` returns false
    fn list(&self, at: &Spot, each: &mut dyn FnMut(&Entry) -> bool) -> Res<()>;
    fn count(&self, me: &str, at: &Spot, tell: &mut dyn FnMut(Sum) -> bool) -> Res<Sum>;
    /// `Some`: there is a folder with this name already, and this is how it is written
    fn mkdir(&self, at: &Spot) -> Res<Option<Name>>;
    /// Never replaces anything
    fn rename(&self, from: &Spot, to: &Spot) -> Res<()>;
    /// Deletes these things in a folder. `moves` gets what is in the recycle bin now, also if it ends with an error.
    /// `tell` gets how many are done, and stops the work if it returns false
    fn delete(&self, me: &str, at: &Spot, names: &[Name], how: Delete, moves: &mut Moves, tell: &mut dyn FnMut(u64) -> bool) -> Res<Report>;
    /// Deletes these things in a folder of the recycle bin for good. `tell` as above
    fn empty(&self, me: &str, at: &Spot, names: &[Name], sure: bool, seen: u64, tell: &mut dyn FnMut(u64) -> bool) -> Res<Report> {
        if self.level(me, at)? != Level::Write {
            return Err(ONLY_ALL.into());
        }
        self.delete(me, at, names, Delete { bin: false, sure, seen }, &mut Moves::default(), tell)
    }
    /// Back to where they were, or beside it if a name is taken again
    fn restore(&self, me: &str, what: &Portion, sure: bool) -> Res<Report>;
    fn open(&self, at: &Spot) -> Res<Opened>;
    /// Returns what could not be read, and why
    fn walk(&self, me: &str, at: &Spot, visit: &mut Visit) -> io::Result<Vec<(Name, String)>>;
    /// `me` puts the old one into the recycle bin, if one is replaced. `seen`: what `taken` has said about it, in hex.
    /// `into`: the same for the folder. If it is empty, any folder with this path will do
    fn create<'a>(&'a self, me: &str, at: &Spot, size: u64, how: How, seen: &[u8], into: &[u8]) -> Res<Box<dyn Arriving + 'a>>;
    /// Copies these things in a folder of a USB stick, or everything in it, into a folder of the NAS. If a name is taken there, a file gets a
    /// number with `both`, and is left out without. Comes back when that has begun: it goes on as the job `pick`. `tell` as above
    fn pick(&self, me: &str, from: &Spot, names: &[Name], into: &Spot, both: bool, tell: &mut dyn FnMut(u64) -> bool) -> Res<()>;
}

/// Work whose result is sent while it is done
#[derive(Debug)]
pub enum Work {
    List { at: Spot },
    Count { at: Spot },
    Delete { at: Spot, names: Vec<Name>, how: Delete, id: Running },
    Undo { id: Running, sure: bool },
    Back { moves: Moves, sure: bool },
    /// `who`: only what this person has deleted
    Bin { who: String },
    Gone { moves: Moves, sure: bool, seen: u64 },
    Pick { from: Spot, names: Vec<Name>, into: Spot, both: bool },
    File { content: Content, from: u64, len: u64 },
    Zip { at: Spot, names: Vec<Name> },
}

/// The work together with its place in line, which is free again when this is dropped
#[derive(Debug)]
pub struct Job(Work, #[allow(dead_code)] Turn);

/// Places for long work. One browser can never take all of them, so the page stays usable for everybody
struct Turns {
    taken: Arc<Mutex<Vec<IpAddr>>>,
    all: usize,
    each: usize,
}

#[derive(Debug)]
struct Turn(Arc<Mutex<Vec<IpAddr>>>, IpAddr);

impl Turns {
    fn new(all: usize, each: usize) -> Turns {
        Turns { taken: Arc::default(), all, each }
    }

    fn take(&self, ip: IpAddr) -> Option<Turn> {
        let mut t = lock(&self.taken);
        if t.len() >= self.all || t.iter().filter(|x| **x == ip).count() >= self.each {
            return None;
        }
        t.push(ip);
        Some(Turn(self.taken.clone(), ip))
    }

    /// Nobody hears "busy" because of a place that is about to be free. A video player that jumps cuts its connection and asks for another
    /// part at once, and we see the cut a moment later than the question. And the thread of a download lets everything else go first, so
    /// it can take a while until it runs once more after the last byte, when the browser has long been asking for the next file
    fn wait(&self, ip: IpAddr) -> Option<Turn> {
        let start = Instant::now();
        loop {
            let turn = self.take(ip);
            if turn.is_some() || start.elapsed() > WAIT_FOR {
                return turn;
            }
            std::thread::sleep(Duration::from_millis(50));
        }
    }
}

impl Drop for Turn {
    fn drop(&mut self) {
        let mut t = lock(&self.0);
        if let Some(i) = t.iter().position(|x| *x == self.1) {
            t.swap_remove(i);
        }
    }
}

#[derive(Debug, Clone, PartialEq)]
struct Ticket {
    id: String,
    at: Spot,
    names: Vec<Name>,
    /// One of `SHOWN` for a file that the page shows, `None` for a download
    kind: Option<&'static str>,
}

impl Ticket {
    /// `image`, `video` or `text`, and nothing for a download
    fn sort(&self) -> &str {
        self.kind.and_then(|k| k.split('/').next()).unwrap_or("")
    }
}

pub struct Kept {
    tickets: Mutex<VecDeque<Ticket>>,
    undo: Undo,
    /// Files on their way, in both directions. A browser has six connections, so two are left for the page
    sending: Turns,
    /// Pictures, videos and texts that somebody looks at. They have places of their own, so a film ends no download and no
    /// download ends a film. A film that is paused keeps its place until its connection is closed, after a minute
    looking: Turns,
    /// Lists, counting and deleting. The file helper can do a few more things than all of these together
    working: Turns,
    /// Everything on USB sticks. One that does not answer takes no place from the shared folders, and leaves two connections for the page
    sticks: Turns,
}

impl Default for Kept {
    fn default() -> Kept {
        Kept {
            tickets: Mutex::default(),
            undo: Undo::default(),
            sending: Turns::new(6, 4),
            looking: Turns::new(10, 4),
            working: Turns::new(8, 5),
            sticks: Turns::new(6, 4),
        }
    }
}

fn lock<T>(m: &Mutex<T>) -> MutexGuard<'_, T> {
    m.lock().unwrap_or_else(|e| e.into_inner())
}

/// Made by us, or by the page, which has to know it before the first answer
fn good_id(id: &str) -> bool {
    id.len() == 32 && id.bytes().all(|b| matches!(b, b'0'..=b'9' | b'a'..=b'f'))
}

fn new_id() -> Res<String> {
    let mut b = [0; 16];
    random(&mut b).map_err(|_| "The NAS has a problem. Restart it.")?;
    Ok(hex(&b))
}

/// If there are too many, the oldest one of the same sort goes. So whoever looks through a hundred pictures ends neither the film
/// nor the download of another tab, which come back to their ticket for each part of the file
fn keep(m: &Mutex<VecDeque<Ticket>>, t: Ticket) {
    let mut q = lock(m);
    let same = |o: &Ticket| o.sort() == t.sort();
    if q.iter().filter(|o| same(o)).count() >= MAX_KEPT {
        if let Some(i) = q.iter().position(same) {
            q.remove(i);
        }
    }
    q.push_back(t);
}

/// The type from `SHOWN` for the ending of this name. `.txt` alone is a name without an ending
pub fn shown_as(name: &[u8]) -> Option<&'static str> {
    let dot = name.iter().rposition(|b| *b == b'.').filter(|i| *i > 0)?;
    let ending = std::str::from_utf8(&name[dot + 1..]).ok()?.to_ascii_lowercase();
    SHOWN.iter().find(|(all, _)| all.split(' ').any(|e| e == ending)).map(|(_, kind)| *kind)
}

/// `["d","Name",time,size,rights]`, or in the recycle bin `["d","Share/Name",time,size,"who"]`
fn line(e: &Entry, o: &mut String) {
    o.push_str(if e.dir { "[\"d\"," } else { "[\"f\"," });
    quote_name(&e.name, o);
    o.push_str(&format!(",{},{}", e.time, e.size));
    if let Some(w) = &e.who {
        o.push(',');
        quote_name(w.as_bytes(), o);
    }
    if !e.home.is_empty() {
        o.push_str(if e.who.is_none() { ",null," } else { "," });
        quote_name(&e.home, o);
    }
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

pub const TAKEN: &str = "There is already something with that name.";
pub const OLD_PAGE: &str = "Load the page again.";
/// Also for the owner, who can change the rules at any time: it protects from mistakes
pub const NO_CHANGE: &str = "You can only open this folder. Change who can use it first.";
/// Folders in the recycle bin have the rules of the place that things came from, and nobody can change them there
pub const ONLY_ALL: &str = "It comes from a folder that you can only open. Put it back, or empty the recycle bin.";
const NO_LOOK: &str = "You have no access to this folder.";
const ONLY_READ: &str = "The NAS only reads USB sticks. It never changes anything on them.";
const NOT_SHOWN: &str = "The page cannot show this. Download it instead.";
const TOO_LATE: &str = "It is too late to undo this.";
const BUSY: &str = "The NAS is still busy with other files. Try again when that is done.";

/// The last line for a deletion or its opposite
fn end(r: Res<Report>, undo: Option<&str>, what: &str) -> String {
    let undo = undo.map_or(String::new(), |id| format!(",\"undo\":\"{id}\""));
    let r = match r {
        Ok(r) if r.left.is_empty() && r.ask.is_none() => {
            let mut place = String::new();
            if !r.place.is_empty() {
                place.push_str(",\"place\":");
                quote_name(&r.place, &mut place);
            }
            return format!("{{\"ok\":true{undo}{place}}}\n");
        }
        Ok(r) => r,
        Err(t) => return format!("{{\"ok\":false{undo},\"text\":{}}}\n", Json::str(t).text()),
    };
    let mut o = format!("{{\"ok\":false{undo}");
    if let Some(q) = r.ask {
        o.push_str(&format!(",\"ask\":{}", Json::Str(q).text()));
    } else if let Some((name, why)) = r.left.first() {
        let text = match r.left.len() {
            1 => [name, format!(" could not be {what}. {why}").as_bytes()].concat(),
            n => [format!("{n} things could not be {what}. ").as_bytes(), name, b": ", why.as_bytes()].concat(),
        };
        o.push_str(",\"text\":");
        quote_name(&text, &mut o);
    }
    let mut left = String::new();
    for l in r.left.iter().take(MAX_LEFT) {
        add(&mut left, &l.0);
    }
    o + ",\"left\":[" + &left + "]}\n"
}

/// One more name for a list
fn add(list: &mut String, name: &[u8]) {
    if !list.is_empty() {
        list.push(',');
    }
    quote_name(name, list);
}

/// What `POST /api/files` asks for, taken apart
struct Asked {
    word: String,
    at: Spot,
    names: Vec<Name>,
    /// Where they are in the recycle bins, and where they were
    things: Moves,
    to: Name,
    how: String,
    id: String,
    who: String,
    sure: bool,
    seen: String,
    into: Option<Spot>,
}

/// `clock`: `now_nanos()`. When a list is read, for `now`: milliseconds since 1970, and how long before that this program has begun by the same clock. If the
/// second one is another number later, somebody has set the clock, and no time on the disk can be compared with the list any more
fn list_time(clock: u64) -> (u64, u64) {
    static BEGAN: OnceLock<Instant> = OnceLock::new();
    let runs = BEGAN.get_or_init(Instant::now).elapsed().as_millis() as u64;
    let now = clock / 1_000_000;
    (now, now.saturating_sub(runs))
}

/// The time of the list that somebody has chosen from. Without one nothing goes for good
fn seen_at(text: &str, clock: u64) -> Res<u64> {
    let (now, began) = list_time(clock);
    text.split_once('-')
        .and_then(|(at, then)| Some((at.parse::<u64>().ok()?, then.parse::<u64>().ok()?)))
        .filter(|(at, then)| *at > 0 && *at <= now && then.abs_diff(began) <= 100)
        .map(|(at, _)| at)
        .ok_or("Nothing was deleted, because this list is not the newest one. Look at the new list.".into())
}

fn asked(body: &[u8]) -> Option<Asked> {
    let mut a = Asked {
        word: String::new(), at: Spot::default(), names: vec![], things: Moves::default(), to: vec![], how: String::new(), id: String::new(), who: String::new(),
        sure: false, seen: String::new(), into: None,
    };
    for (k, v) in raw_form(body, MAX_NAMES + 8)? {
        let text = |v: Vec<u8>| String::from_utf8(v).ok();
        match k.as_str() {
            "do" => a.word = text(v)?,
            "path" => a.at = spot(&v)?,
            "name" => a.names.push(Some(v).filter(|v| stick_name(v))?),
            "thing" => {
                let was = spot(&v).filter(|s| !s.path.is_empty())?;
                a.things.push(&was.share, &was.deleted().inside(), &was.inside(), b"");
            }
            "to" => a.to = Some(v).filter(|v| good_name(v))?,
            "how" => a.how = text(v)?,
            "id" => a.id = text(v).filter(|i| good_id(i))?,
            "who" => a.who = text(v)?,
            "sure" => a.sure = v == b"1",
            "seen" => a.seen = text(v)?,
            "into" => a.into = Some(spot(&v)?),
            _ => return None,
        }
    }
    if a.word == "check" {
        // Whether these are taken. Nothing on the NAS can have a name that is longer
        a.names.retain(|n| good_name(n));
    }
    (a.at.is_stick() || a.names.iter().all(|n| good_name(n))).then_some(a)
}

impl App {
    pub fn can(&self, me: &str, at: &Spot, need: Level) -> Res<&dyn Store> {
        let store = self.store().ok_or("The files are not available.")?;
        // It has words of its own
        if at.in_bin() {
            return Err(NO_LOOK.into());
        }
        match (need, store.level(me, at)?) {
            (_, Level::None) => Err(NO_LOOK.into()),
            (Level::Write, Level::Read) if at.is_stick() => Err(ONLY_READ.into()),
            (Level::Write, Level::Read) => Err(NO_CHANGE.into()),
            _ => Ok(store),
        }
    }

    pub fn files(&self, me: &str, ip: IpAddr, body: &[u8]) -> Response {
        let Some(a) = asked(body) else { return no(400, OLD_PAGE) };
        match self.files_do(me, ip, a) {
            Ok(r) => r,
            Err(t) => no(400, &t),
        }
    }

    fn files_do(&self, me: &str, ip: IpAddr, a: Asked) -> Res<Response> {
        let turns = if a.at.is_stick() { &self.kept.sticks } else { &self.kept.working };
        let job = |w| {
            let turn = turns.wait(ip).ok_or(BUSY)?;
            Ok(Response { job: Some(Box::new(Job(w, turn))), ..Response::json(200, String::new()) })
        };
        let ok = || yes(obj! { "ok": Json::Bool(true) });
        let one = || a.names.first().filter(|_| a.names.len() == 1).ok_or(OLD_PAGE);
        if a.word == "undo" {
            // With the number, so that the page offers it again
            let busy = || Response::json(400, end(Err(BUSY.into()), Some(&a.id), ""));
            return match self.kept.undo.again(&a.id, WAIT) {
                Again::Yours(id) => Ok(job(Work::Undo { id, sure: a.sure }).unwrap_or_else(|_| busy())),
                Again::Back => Ok(ok()),
                Again::Busy => Ok(busy()),
                Again::Late => Err(TOO_LATE.into()),
            };
        }
        // The page never changes the bin itself, only what is in it
        let bin = |names: &[Name]| a.at.path.is_empty() && names.iter().any(|n| n == BIN.as_bytes());
        match a.word.as_str() {
            "list" => {
                self.can(me, &a.at, Level::Read)?;
                job(Work::List { at: a.at })
            }
            "count" => {
                self.can(me, &a.at, Level::Read)?;
                job(Work::Count { at: a.at })
            }
            "new" => {
                let name = one()?;
                let to = a.at.with(name);
                let Some(there) = self.can(me, &a.at, Level::Write)?.mkdir(&to)? else { return Ok(ok()) };
                let mut o = format!("{{\"ok\":false,\"text\":{},\"folder\":", Json::str(TAKEN).text());
                quote_name(&there, &mut o);
                Ok(Response::json(400, o + "}"))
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
                let (mut taken, mut folders, mut marks) = (String::new(), String::new(), String::new());
                let (there, into) = store.taken(&a.at, &a.names)?;
                for f in there {
                    add(&mut taken, &f.name);
                    add(&mut marks, hex(&f.home).as_bytes());
                    if f.dir {
                        add(&mut folders, &f.name);
                    }
                }
                let free = Json::opt(store.room(&a.at)).text();
                Ok(Response::json(200, format!("{{\"ok\":true,\"taken\":[{taken}],\"folders\":[{folders}],\"marks\":[{marks}],\"into\":\"{}\",\"free\":{free}}}", hex(&into))))
            }
            "del" => {
                self.can(me, &a.at, Level::Write)?;
                if bin(&a.names) {
                    return Err("The recycle bin can be switched off in the properties of the folder.".into());
                }
                let bin = match a.how.as_str() {
                    "bin" => true,
                    "gone" => false,
                    _ => return Err(OLD_PAGE.into()),
                };
                let id = self.kept.undo.start(if a.id.is_empty() { new_id()? } else { a.id });
                job(Work::Delete { at: a.at, names: a.names, how: Delete { bin, sure: a.sure, seen: 0 }, id })
            }
            "back" => {
                if a.things.is_empty() {
                    return Err(OLD_PAGE.into());
                }
                job(Work::Back { moves: a.things, sure: a.sure })
            }
            "gone" => {
                if a.things.is_empty() {
                    return Err(OLD_PAGE.into());
                }
                job(Work::Gone { moves: a.things, sure: a.sure, seen: seen_at(&a.seen, now_nanos())? })
            }
            "bin" => job(Work::Bin { who: a.who }),
            "get" => {
                self.can(me, &a.at, Level::Read)?;
                // The page can say this. A browser would only say that the file is not there
                if !a.at.is_stick() {
                    self.kept.sending.wait(ip).ok_or(BUSY)?;
                }
                let id = new_id()?;
                keep(&self.kept.tickets, Ticket { id: id.clone(), at: a.at, names: a.names, kind: None });
                Ok(yes(obj! { "ok": Json::Bool(true), "id": Json::Str(id) }))
            }
            "see" => {
                let name = one()?;
                let kind = Some(shown_as(name).ok_or(NOT_SHOWN)?);
                // This asks the stick as well
                let _turn = if a.at.is_stick() { Some(self.kept.sticks.wait(ip).ok_or(BUSY)?) } else { None };
                // A folder can have the name of a picture
                if self.can(me, &a.at, Level::Read)?.look(&a.at.with(name))?.dir {
                    return Err(NOT_SHOWN.into());
                }
                let id = new_id()?;
                keep(&self.kept.tickets, Ticket { id: id.clone(), at: a.at, names: a.names, kind });
                Ok(yes(obj! { "ok": Json::Bool(true), "id": Json::Str(id) }))
            }
            "pick" => {
                let into = a.into.filter(|_| a.at.is_stick()).ok_or(OLD_PAGE)?;
                let both = match a.how.as_str() {
                    "both" => true,
                    "skip" => false,
                    _ => return Err(OLD_PAGE.into()),
                };
                self.can(me, &a.at, Level::Read)?;
                self.can(me, &into, Level::Write)?;
                job(Work::Pick { from: a.at, names: a.names, into, both })
            }
            _ => Err(OLD_PAGE.into()),
        }
    }

    /// `GET /get/ID`
    pub fn download(&self, me: &str, ip: IpAddr, id: &str, r: &Request) -> Response {
        let gone = "This download is over. Start it again on the page of the NAS.\n";
        let Some(t) = lock(&self.kept.tickets).iter().find(|t| t.id == id).cloned() else {
            return Response::text(404, gone);
        };
        let turn = match t.kind {
            _ if t.at.is_stick() => self.kept.sticks.wait(ip),
            Some(_) => self.kept.looking.wait(ip),
            None => self.kept.sending.wait(ip),
        };
        let Some(turn) = turn else {
            return Response { headers: "Retry-After: 30\r\n".into(), ..Response::text(503, format!("{BUSY}\n")) };
        };
        // The file is opened here and not again, so its size is the size of what will be sent
        let look = || -> Res<Option<Opened>> {
            let store = self.can(me, &t.at, Level::Read)?;
            let [n] = &t.names[..] else { return Ok(None) };
            let at = t.at.with(n);
            if !store.look(&at)?.dir {
                return Ok(Some(store.open(&at)?));
            }
            // It was a file when the ticket was made, and nobody could look at a zip
            if t.kind.is_some() { Err(NOT_SHOWN.into()) } else { Ok(None) }
        };
        let one = match look() {
            Ok(e) => e,
            Err(e) => return Response::text(404, format!("{e}\n")),
        };
        // Nothing in a file may ever run as a part of this page, so a browser gets it as something to store. What the page
        // shows has a type that runs nothing, and the same policy, which counts when somebody opens its address alone
        let safe = "Content-Security-Policy: sandbox; default-src 'none'\r\nCache-Control: no-store\r\n";
        let (kind, how) = t.kind.map_or(("application/octet-stream", "attachment"), |k| (k, "inline"));
        let Some(Opened { entry: e, tag, content }) = one else {
            let mut name = t.names.first().filter(|_| t.names.len() == 1).cloned().unwrap_or_else(|| t.at.title());
            name.extend(b".zip");
            let headers = format!("{safe}{}", disposition(how, &name));
            return Response { status: 200, kind, headers, job: Some(Box::new(Job(Work::Zip { at: t.at, names: t.names }, turn))), ..Default::default() };
        };
        let tag = format!("\"{tag}\"");
        let mut headers = format!("{safe}{}Accept-Ranges: bytes\r\nETag: {tag}\r\n", disposition(how, &e.name));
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
        Response { status, kind, headers, length: Some(len), job: Some(Box::new(Job(Work::File { content, from, len }, turn))), ..Default::default() }
    }

    /// `POST /api/put`. What of the body was not read is seen by `Conn::is_stuck`
    pub fn upload(&self, me: &str, ip: IpAddr, r: &Request, c: &mut Conn) -> Response {
        let (mut at, mut how, mut time, mut seen, mut folder) = (None, How::New, None, vec![], vec![]);
        for (k, v) in r.file.as_ref().and_then(|f| raw_form(f.as_bytes(), 5)).unwrap_or_default() {
            match (k.as_str(), &v[..]) {
                ("path", p) => at = spot(p),
                ("how", b"new") => {}
                ("how", b"replace") => how = How::Replace,
                ("how", b"gone") => how = How::Gone,
                ("how", b"both") => how = How::Both,
                ("how", _) => return no(400, OLD_PAGE),
                ("time", t) => time = std::str::from_utf8(t).ok().and_then(|t| t.parse().ok()),
                ("mark", m) => seen = m.to_vec(),
                ("into", i) => folder = i.to_vec(),
                _ => {}
            }
        }
        let Some(at) = at.filter(|a| !a.path.is_empty()) else { return no(400, OLD_PAGE) };
        let Some(_turn) = self.kept.sending.wait(ip) else { return no(503, BUSY) };
        let into = Spot { share: at.share.clone(), path: at.path[..at.path.len() - 1].to_vec() };
        let _slow = StepBack::new();
        let mut go = || -> Res<Done> {
            let store = self.can(me, &into, Level::Write)?;
            if how == How::New && store.look(&at).is_ok() {
                return Ok(Done::Taken);
            }
            if store.room(&into).is_some_and(|f| f < r.length) {
                return Err("There is not enough space on the disk.".into());
            }
            let mut file = store.create(me, &at, r.length, how, &seen, &folder)?;
            let (mut buf, mut last) = (vec![0; 64 * 1024], Instant::now());
            loop {
                // A film can take longer than a session lives without a request
                if last.elapsed() > STILL_HERE {
                    self.is_signed_in(r);
                    last = Instant::now();
                }
                let n = c.piece(&mut buf).map_err(|_| "The upload was cut off.")?;
                if n == 0 {
                    // The rules may be others by now
                    self.can(me, &into, Level::Write)?;
                    return file.finish(how, time);
                }
                file.write_all(&buf[..n]).map_err(|e| match e.kind() {
                    io::ErrorKind::StorageFull | io::ErrorKind::QuotaExceeded => "There is not enough space on the disk.",
                    _ => "The file could not be stored.",
                })?;
            }
        };
        match go() {
            Ok(Done::Taken) => no(409, TAKEN),
            Ok(Done::Yes(name)) => {
                let mut o = String::from("{\"ok\":true,\"name\":");
                quote_name(&name, &mut o);
                Response::json(200, o + "}")
            }
            Err(e) => no(400, &e),
        }
    }

    /// Does the work and sends the answer. An error ends the connection: the other side sees that it is not complete
    pub fn work(&self, me: &str, Job(work, _turn): Job, o: &mut Out) -> io::Result<()> {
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
        match work {
            Work::List { at } => {
                let at = &at;
                let rights = store.rights(at).unwrap_or_default();
                let head = obj! {
                    "can": Json::str(store.level(me, at).unwrap_or(Level::None).name()),
                    "bin": Json::Bool(!at.is_stick() && store.look(&Spot { share: at.share.clone(), path: vec![BIN.into()] }).is_ok_and(|e| e.dir)),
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
            Work::Count { at } => {
                let start = Instant::now();
                let show = |s: Sum| format!("{{\"files\":{},\"folders\":{},\"bytes\":{}", s.files, s.folders, s.bytes);
                let mut late = false;
                let mut last = Sum::default();
                let r = store.count(me, &at, &mut |s| {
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
            Work::Delete { at, names, how, id } => {
                let mut moves = Moves::default();
                let r = store.delete(me, &at, &names, how, &mut moves, &mut |n| {
                    !due() || (!o.is_gone() && writeln!(o, "{{\"n\":{n}}}").and_then(|()| o.flush()).is_ok())
                });
                // Also if nobody waits any more: the page knows the ID and can ask for it later
                let undo = self.kept.undo.add(&id.1, moves).then_some(&id.1[..]);
                o.write_all(end(r, undo, "deleted").as_bytes())
            }
            Work::Undo { id, sure } => {
                let moves = self.kept.undo.take(&id.1);
                if moves.is_empty() {
                    // Other deletions have needed its place since the question
                    return o.write_all(end(Err(TOO_LATE.into()), None, "").as_bytes());
                }
                let (r, rest) = put_back(store, me, &moves, sure, o, &mut due);
                let whole = rest.is_empty();
                let undo = self.kept.undo.add(&id.1, rest).then_some(&id.1[..]);
                // Who lost the connection and asks again waits for this one, and hears that it is done
                if whole {
                    self.kept.undo.all_back(&id.1);
                }
                o.write_all(end(Ok(r), undo, "put back").as_bytes())
            }
            Work::Back { moves, sure } => {
                let r = put_back(store, me, &moves, sure, o, &mut due).0;
                o.write_all(end(Ok(r), None, "put back").as_bytes())
            }
            Work::Bin { who } => {
                let (mut newest, mut n, mut wrong, mut stopped) = (vec![], 0u64, None, false);
                // Before the first thing is read: what comes while this goes on may not be in the list
                let now = list_time(now_nanos());
                for share in store.shares(me) {
                    let r = store.deleted(me, &share, &mut |e| {
                        if let Some(e) = e.filter(|e| who.is_empty() || e.who.as_ref() == Some(&who)) {
                            n += 1;
                            newest.push((e.time, share.clone(), e));
                            if newest.len() >= 2 * MAX_DELETED {
                                keep_newest(&mut newest);
                            }
                        }
                        stopped = due() && (o.is_gone() || writeln!(o, "{{\"n\":{n}}}").and_then(|()| o.flush()).is_err());
                        !stopped
                    });
                    if stopped {
                        return Err(io::ErrorKind::BrokenPipe.into());
                    }
                    // One disk that is away does not hide what is on the other one
                    wrong = wrong.or(r.err());
                }
                keep_newest(&mut newest);
                let mut s = String::new();
                for (_, share, mut e) in newest {
                    s.clear();
                    e.name = [share.as_bytes(), &e.name].join(&b'/');
                    if !e.home.is_empty() {
                        e.home = [share.as_bytes(), &e.home].join(&b'/');
                    }
                    line(&e, &mut s);
                    o.write_all(s.as_bytes())?;
                }
                writeln!(o, "{{\"all\":{n},\"now\":\"{}-{}\"}}", now.0, now.1)?;
                o.write_all(said(wrong.map_or(Ok(()), Err)).as_bytes())
            }
            Work::Gone { moves, sure, seen } => {
                let (mut all, mut n, mut stopped) = (Report::default(), 0, false);
                for p in moves.portions() {
                    let names: Vec<Name> = p.names.into_iter().map(|[now, ..]| now).collect();
                    let r = if stopped { Err("Stopped.".into()) } else { store.empty(me, &Spot::new(&p.share, &p.now), &names, sure, seen, &mut |k| {
                        stopped = due() && (o.is_gone() || writeln!(o, "{{\"n\":{}}}", n + k).and_then(|()| o.flush()).is_err());
                        !stopped
                    }) };
                    let r = r.unwrap_or_else(|t| Report { left: names.iter().map(|x| (x.clone(), t.to_string())).collect(), ..Report::default() });
                    n += names.len() as u64;
                    all.left.extend(r.left);
                    all.ask = all.ask.or(r.ask);
                }
                o.write_all(end(Ok(all), None, "deleted").as_bytes())
            }
            Work::Pick { from, names, into, both } => {
                let r = store.pick(me, &from, &names, &into, both, &mut |n| {
                    !due() || (!o.is_gone() && writeln!(o, "{{\"n\":{n}}}").and_then(|()| o.flush()).is_ok())
                });
                o.write_all(said(r).as_bytes())
            }
            Work::File { mut content, from, len } => {
                let _slow = StepBack::new();
                o.content(&mut content, from, len)
            }
            Work::Zip { at, names } => {
                let (at, _slow) = (&at, StepBack::new());
                let mut z = Zip::new(o);
                let all = [None];
                let tops: Vec<Option<&Name>> = if names.is_empty() { all.to_vec() } else { names.iter().map(Some).collect() };
                let (mut missing, mut changed, mut over) = (vec![], vec![], 0u64);
                for name in tops {
                    let top = name.map_or(at.clone(), |n| at.with(n));
                    let base = name.cloned().unwrap_or_else(|| at.title());
                    let left = store.walk(me, &top, &mut |below, e, content| {
                        // Deleted files are not part of the folder
                        if top.path.is_empty() && !top.is_stick() && below.first().is_some_and(|n| n == BIN.as_bytes()) {
                            return Ok(());
                        }
                        // One that breaks off after hours would be worth nothing, and nobody would know why
                        if z.is_full() {
                            over += 1;
                            // Nothing is sent meanwhile, so nobody else would notice that the browser has hung up
                            return if over % 500 == 0 && z.to().is_gone() { Err(io::ErrorKind::BrokenPipe.into()) } else { Ok(()) };
                        }
                        let path = std::iter::once(&base).chain(below).cloned().collect::<Vec<_>>();
                        match content {
                            // A file that grows all the time, such as a log, is no reason to do without all the others
                            Some(mut c) => z.file(&path, e.time, e.size, &mut c).map(|()| {
                                if c.check().is_err() {
                                    changed.extend([&path.join(&b'/')[..], b"\r\n"].concat());
                                }
                            }),
                            None => z.folder(&path, e.time),
                        }
                    })?;
                    missing.extend(left.into_iter().map(|(n, why)| [&base, &b"/"[..], &n, b": ", why.as_bytes(), b"\r\n"].concat()));
                }
                if over > 0 {
                    missing.push(format!("{over} more, because one zip has no room for so many. Load the folders in it one by one.\r\n").into_bytes());
                }
                let now = feather_common::util::now() as i64;
                for (name, why, list) in [
                    (&b"NOT IN THIS ZIP.txt"[..], &b"These files could not be read, so they are not in this zip:\r\n\r\n"[..], missing.concat()),
                    (b"CHANGED MEANWHILE.txt", b"Somebody has written to these files while they were read, so they may be damaged in this zip:\r\n\r\n", changed),
                ] {
                    if !list.is_empty() {
                        let text = [why, &list].concat();
                        z.file(&[name.to_vec()], now, text.len() as u64, &mut &text[..])?;
                    }
                }
                z.end()
            }
        }
    }
}

/// Sorted, the newest first, and with the rest left out
fn keep_newest(v: &mut Vec<(i64, String, Entry)>) {
    v.sort_by(|a, b| b.0.cmp(&a.0).then_with(|| (&a.1, &a.2.name).cmp(&(&b.1, &b.2.name))));
    v.truncate(MAX_DELETED);
}

/// Also returns what is still in the recycle bin
fn put_back(store: &dyn Store, me: &str, moves: &Moves, sure: bool, o: &mut Out, due: &mut dyn FnMut() -> bool) -> (Report, Moves) {
    let (mut all, mut rest, mut n, mut stopped) = (Report::default(), Moves::default(), 0, false);
    for p in moves.portions() {
        let r = if stopped { Err("Stopped.".into()) } else { store.restore(me, &p, sure) };
        let r = r.unwrap_or_else(|t| Report { left: p.names.iter().map(|x| (x[0].clone(), t.to_string())).collect(), ..Report::default() });
        n += p.names.len().saturating_sub(r.left.len());
        let path = |up: &[u8], n: &[u8]| if up.is_empty() { n.to_vec() } else { [up, n].join(&b'/') };
        // They come in the same order
        let mut left = r.left.iter().peekable();
        for [now, before, ino] in &p.names {
            if left.next_if(|l| l.0 == *now).is_some() {
                rest.push(&p.share, &path(&p.now, now), &path(&p.before, if before.is_empty() { now } else { before }), ino);
            }
        }
        all.left.extend(r.left);
        all.ask = all.ask.or(r.ask);
        all.place = r.place;
        if !stopped && due() {
            stopped = o.is_gone() || writeln!(o, "{{\"n\":{n}}}").and_then(|()| o.flush()).is_err();
        }
    }
    (all, rest)
}

/// Exactly `len` bytes. Less is an error, because the other side was told how much comes
pub fn copy(from: &mut dyn Read, to: &mut dyn Write, mut len: u64, mut each: impl FnMut(&[u8])) -> io::Result<()> {
    let mut buf = vec![0; len.min(64 * 1024) as usize];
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

/// `how`: a download is an `attachment`, which is always stored and never shown. What the page shows is `inline`.
/// The name in both spellings of the standard, without anything that could end the header.
fn disposition(how: &str, name: &[u8]) -> String {
    let name: String = String::from_utf8_lossy(name).chars().map(|c| if tricky(c) || c == '/' || c == '\\' { '_' } else { c }).collect();
    // Only signs that mean nothing in a header. Every newer browser takes the other spelling
    let plain: String = name.chars().map(|c| if c.is_ascii_alphanumeric() || " .-_()+,'!".contains(c) { c } else { '_' }).collect();
    let mut o = format!("Content-Disposition: {how}; filename=\"{plain}\"; filename*=UTF-8''");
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
    fn a_list_is_as_old_as_it_says() {
        let t = now_nanos();
        let say = |(at, began): (u64, u64)| format!("{at}-{began}");
        let (list, hour) = (say(list_time(t)), 3_600_000_000_000);
        assert_eq!(seen_at(&list, t).unwrap(), list_time(t).0);
        // Somebody has set the clock since then
        assert!(seen_at(&list, t - hour).is_err() && seen_at(&list, t + hour).is_err());
        // Set back an hour, and that hour has passed: only the second number tells
        let (at, began) = list_time(t);
        assert!(seen_at(&say((at, began + 3_600_000)), t).is_err());
        for none in ["", "0", "0-0", &at.to_string(), &format!("0-{began}"), "x-y"] {
            assert!(seen_at(none, t).unwrap_err().contains("Look at the new list"), "{none}");
        }
    }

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
    fn names_that_are_too_long_for_the_nas() {
        let (long, stick) = ("x".repeat(256), ":usb-sdc1-12");
        assert_eq!(spot(format!("{stick}/{long}").as_bytes()).unwrap().path.len(), 1);
        for bad in ["..", "a/../b", "a//b", ".", &"x".repeat(766)] {
            assert_eq!(spot(format!("{stick}/{bad}").as_bytes()), None, "{bad}");
        }
        let names = |word: &str, path: &str| asked(format!("do={word}&path={path}&name={long}&name=a").as_bytes()).map(|a| a.names.len());
        assert_eq!((names("get", stick), names("pick", stick)), (Some(2), Some(2)));
        assert_eq!((names("get", "Photos"), names("new", "Photos"), names("del", "Photos")), (None, None, None));
        assert_eq!(names("check", "Photos"), Some(1), "that one cannot be taken");
    }

    #[test]
    fn last_lines() {
        let left = |n: usize| (0..n).map(|i| (format!("{i}").into_bytes(), "Why.".to_string())).collect::<Vec<_>>();
        let r = |left, ask: Option<&str>| Ok(Report { left, ask: ask.map(str::to_string), ..Report::default() });
        assert_eq!(end(r(vec![], None), None, "deleted"), "{\"ok\":true}\n");
        assert_eq!(end(r(vec![], None), Some("ab"), "deleted"), "{\"ok\":true,\"undo\":\"ab\"}\n");
        assert_eq!(end(Err("No.".into()), Some("ab"), "deleted"), "{\"ok\":false,\"undo\":\"ab\",\"text\":\"No.\"}\n");
        let one = vec![(b"\xff".to_vec(), "Why.".to_string())];
        assert_eq!(end(r(one, None), None, "deleted"), "{\"ok\":false,\"text\":\"\\udcff could not be deleted. Why.\",\"left\":[\"\\udcff\"]}\n");
        assert_eq!(end(r(left(2), None), None, "put back"), "{\"ok\":false,\"text\":\"2 things could not be put back. 0: Why.\",\"left\":[\"0\",\"1\"]}\n");
        let t = end(r(left(500), Some("Really?")), None, "put back");
        assert!(t.starts_with("{\"ok\":false,\"ask\":\"Really?\",\"left\":[\"0\",") && t.ends_with(",\"19\"]}\n"), "{t}");
    }

    #[test]
    fn nobody_takes_all_places() {
        let t = Turns::new(3, 2);
        let ip = |n| IpAddr::from([10, 0, 0, n]);
        let (a, _b) = (t.take(ip(1)).unwrap(), t.take(ip(1)).unwrap());
        assert!(t.take(ip(1)).is_none());
        let _c = t.take(ip(2)).unwrap();
        assert!(t.take(ip(2)).is_none() && t.take(ip(3)).is_none(), "all are taken");
        drop(a);
        assert!(t.take(ip(3)).is_some());
        assert!(t.take(ip(1)).is_some(), "was given back");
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
        let d = disposition("attachment", "a\"; x=\r\nSet-Cookie: b;ü%\u{202e}gpj.exe".as_bytes());
        assert_eq!(d.matches("\r\n").count(), 1);
        assert!(d.starts_with("Content-Disposition: attachment; filename=\"a__ x___Set-Cookie_ b____gpj.exe\"; filename*=UTF-8''a%22%3B%20"), "{d}");
        assert!(!d.contains("%E2%80%AE"));
        assert!(disposition("attachment", b"\xff").contains("%EF%BF%BD"));
    }

    const HERE: IpAddr = IpAddr::V4(std::net::Ipv4Addr::new(192, 168, 1, 7));

    fn demo() -> App {
        App::new(crate::api::Source::Demo(crate::demo::Demo::new("").into()), feather_common::settings::Settings::default())
    }

    /// Asks for a ticket. Its ID, or the sentence that says why there is none
    fn ticket(app: &App, me: &str, body: &str) -> Result<String, String> {
        let a = app.files(me, HERE, body.replace(' ', "+").as_bytes());
        let j = Json::parse(std::str::from_utf8(&a.body).unwrap()).unwrap();
        let text = |k: &str| j.get(k).as_str().unwrap_or_default().to_string();
        if a.status == 200 { Ok(text("id")) } else { Err(text("text")) }
    }

    /// Nobody can take a deletion back whose number the page has forgotten, and it forgets it without one in the answer
    #[test]
    fn undo_while_the_nas_is_busy() {
        let (app, id) = (demo(), "ab".repeat(16));
        let mut m = Moves::default();
        m.push("Photos", b"Recycle bin/a", b"a", b"");
        app.kept.undo.add(&id, m);
        let all: Vec<Turn> = std::iter::from_fn(|| app.kept.working.take(HERE)).collect();
        let ask = || { let a = app.files("robin", HERE, format!("do=undo&id={id}").as_bytes()); (a.status, String::from_utf8(a.body.to_vec()).unwrap(), a.job.is_some()) };
        let a = ask();
        assert!(a.1.contains(BUSY) && a.1.contains(&format!("\"undo\":\"{id}\"")), "{a:?}");
        drop(all);
        assert!(ask().2, "and then it works");
    }

    fn part(range: Option<&str>) -> Request {
        Request { range: range.map(str::to_string), ..Default::default() }
    }

    #[test]
    fn only_harmless_files_are_shown() {
        for (name, want) in [
            ("a.jpg", Some("image/jpeg")),
            ("Photo of us.JPEG", Some("image/jpeg")),
            ("a.html.png", Some("image/png")),
            ("a.MKV", Some("video/x-matroska")),
            ("read me.md", Some("text/plain; charset=utf-8")),
            ("a.svg", None),
            ("a.html", None),
            ("a.txt.htm", None),
            ("a.xhtml", None),
            ("a.pdf", None),
            ("a.js", None),
            ("a.mp3", None),
            ("a.txt ", None),
            ("a.txt text", None),
            ("a.", None),
            (".txt", None),
            ("txt", None),
        ] {
            assert_eq!(shown_as(name.as_bytes()), want, "{name}");
        }
        assert_eq!(shown_as(b"caf\xe9.txt"), Some("text/plain; charset=utf-8"));
        assert_eq!(shown_as(b"a.\xff"), None);
        for (_, kind) in SHOWN {
            assert!(["image/", "video/", "text/plain;"].iter().any(|k| kind.starts_with(k)) && !kind.contains("svg"), "{kind}");
        }
        let all = SHOWN.iter().map(|s| s.0).collect::<Vec<_>>().join(" ");
        assert!(include_str!("../ui/app.js").contains(&format!("const SEEN = '{all}'.split(' ');")), "app.js needs the same list: {all}");
    }

    #[test]
    fn a_picture_to_look_at() {
        let app = demo();
        let id = ticket(&app, "robin", "do=see&path=Photos/2024/Norway&name=IMG_0001.jpg").unwrap();
        let a = app.download("robin", HERE, &id, &part(None));
        assert_eq!((a.status, a.kind), (200, "image/jpeg"));
        for h in [
            "Content-Security-Policy: sandbox; default-src 'none'\r\n",
            "Cache-Control: no-store\r\n",
            "Content-Disposition: inline; filename=\"IMG_0001.jpg\"",
            "Accept-Ranges: bytes\r\n",
            "ETag: \"",
        ] {
            assert!(a.headers.contains(h), "{h}: {}", a.headers);
        }
        let all = a.length.unwrap();
        let a = app.download("robin", HERE, &id, &part(Some("bytes=10-19")));
        assert_eq!((a.status, a.kind, a.length), (206, "image/jpeg", Some(10)));
        assert!(a.headers.contains(&format!("Content-Range: bytes 10-19/{all}\r\n")));
        assert_eq!(app.download("robin", HERE, &id, &part(Some(&format!("bytes={all}-")))).status, 416);
        // A file that has changed starts again from its beginning
        let other = Request { if_range: Some("\"0-0\"".into()), ..part(Some("bytes=10-19")) };
        assert_eq!(app.download("robin", HERE, &id, &other).status, 200);
        // The same file as a download is what it always was
        let id = ticket(&app, "robin", "do=get&path=Photos/2024/Norway&name=IMG_0001.jpg").unwrap();
        let a = app.download("robin", HERE, &id, &part(None));
        assert_eq!((a.status, a.kind), (200, "application/octet-stream"));
        assert!(a.headers.contains("Content-Disposition: attachment; ") && a.headers.contains("sandbox"));
    }

    #[test]
    fn what_cannot_be_looked_at() {
        let app = demo();
        let see = |rest: &str| ticket(&app, "robin", &format!("do=see&path={rest}"));
        assert_eq!(app.files("robin", HERE, b"do=new&path=Photos&name=Summer.jpg").status, 200);
        for (rest, why) in [
            ("Photos&name=2024", NOT_SHOWN),
            ("Photos&name=Summer.jpg", NOT_SHOWN),
            ("Documents&name=Recipes.pdf", NOT_SHOWN),
            ("Documents&name=x.svg", NOT_SHOWN),
            ("Documents&name=x.html", NOT_SHOWN),
            ("Photos", OLD_PAGE),
            ("Films&name=beach.mp4&name=birthday.mp4", OLD_PAGE),
            ("Photos/Recycle bin&name=IMG_0903 (blurred).jpg", NO_LOOK),
        ] {
            assert_eq!(see(rest).unwrap_err(), why, "{rest}");
        }
        assert!(see("Films&name=no such film.mp4").is_err());
        assert!(see("Documents&name=Shopping list.txt").is_ok());
        // A file whose name belongs to a folder since then
        let id = see("Photos&name=Wallpaper.png").unwrap();
        assert_eq!(app.files("robin", HERE, b"do=name&path=Photos&name=Wallpaper.png&to=old.png").status, 200);
        assert_eq!(app.files("robin", HERE, b"do=new&path=Photos&name=Wallpaper.png").status, 200);
        let a = app.download("robin", HERE, &id, &part(None));
        assert_eq!((a.status, a.kind), (404, "text/plain; charset=utf-8"));
    }

    /// The right to read counts when the ticket is made, and again whenever it is used
    #[test]
    fn nobody_looks_into_closed_folders() {
        let app = demo();
        let ask = "do=see&path=Films/Private&name=IMG_7000.jpg";
        for who in ["dad", "sam"] {
            assert!(ticket(&app, who, ask).is_err(), "{who}");
        }
        let id = ticket(&app, "robin", ask).unwrap();
        assert_eq!(app.download("robin", HERE, &id, &part(None)).status, 200);
        for who in ["dad", "sam"] {
            assert_eq!(app.download(who, HERE, &id, &part(None)).status, 404, "{who}");
        }
    }

    #[test]
    fn many_pictures_end_no_film_and_no_download() {
        let app = demo();
        let film = ticket(&app, "robin", "do=see&path=Films&name=beach.mp4").unwrap();
        let load = ticket(&app, "robin", "do=get&path=Films&name=birthday.mp4").unwrap();
        let one = |i: usize| ticket(&app, "robin", &format!("do=see&path=Photos/2024/Norway&name=IMG_{i:04}.jpg")).unwrap();
        let photos: Vec<String> = (1..=40).map(one).collect();
        let status = |id: &str| app.download("robin", HERE, id, &part(None)).status;
        assert_eq!((status(&film), status(&load)), (200, 200));
        assert_eq!((status(&photos[0]), status(&photos[40 - MAX_KEPT]), status(&photos[39])), (404, 200, 200));
        assert_eq!(lock(&app.kept.tickets).len(), MAX_KEPT + 2);
    }

    /// A download gives its place back a moment after its last byte. Nobody hears "busy" in between
    #[test]
    fn a_place_that_is_about_to_be_free() {
        let app = demo();
        let id = ticket(&app, "robin", "do=get&path=Films&name=beach.mp4").unwrap();
        let soon = |turns: &Turns, ask: &dyn Fn() -> u16| {
            let mut taken: Vec<Turn> = std::iter::from_fn(|| turns.take(HERE)).collect();
            let last = taken.pop();
            std::thread::scope(|s| {
                s.spawn(move || {
                    std::thread::sleep(Duration::from_millis(120));
                    drop(last);
                });
                ask()
            })
        };
        let files = |body: &str| app.files("robin", HERE, body.as_bytes()).status;
        let got = [
            soon(&app.kept.sending, &|| files("do=get&path=Films&name=beach.mp4")),
            soon(&app.kept.sending, &|| app.download("robin", HERE, &id, &part(None)).status),
            soon(&app.kept.working, &|| files("do=list&path=Films")),
            soon(&app.kept.sticks, &|| files("do=list&path=:usb-sdc1-3")),
        ];
        assert_eq!(got, [200; 4]);
    }

    /// Looking has places of its own, and waits for the one that a player is about to give back
    #[test]
    fn a_place_to_look() {
        let app = demo();
        let id = ticket(&app, "robin", "do=see&path=Films&name=beach.mp4").unwrap();
        let _sending: Vec<Turn> = (0..4).map(|_| app.kept.sending.take(HERE).unwrap()).collect();
        let mut taken: Vec<Turn> = (0..4).map(|_| app.kept.looking.take(HERE).unwrap()).collect();
        let last = taken.pop();
        std::thread::scope(|s| {
            s.spawn(move || {
                std::thread::sleep(Duration::from_millis(120));
                drop(last);
            });
            assert_eq!(app.download("robin", HERE, &id, &part(None)).status, 200);
        });
        assert_eq!(app.download("robin", IpAddr::from([192, 168, 1, 8]), &id, &part(None)).status, 200);
    }
}

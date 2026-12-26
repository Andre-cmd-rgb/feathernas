//! How `featherd` talks to the file helper, `feather-ctl files`, over a Unix socket. One question per connection.
//!
//! Question: `FTHF1` length(u32) word(u8) flag(u8) number(u64) share path count(u16) names. Texts have their length (u16) in
//!           front. A path is what the page has sent, without the share: names with `/` between them, or empty.
//! Answer:   any number of pieces, each kind(u8) length(u16) content. The last one is `Yes` or `No`.
//!
//! Names are bytes. An open file travels beside the first byte of a question or piece.
//!
//! The same protocol leads to a USB stick that is open on the page: at `Stick::socket`, `feather-ctl stick` answers `Look`, `List`, `Count`,
//! `Walk`, `Open` and `Read`. No open file of a stick ever leaves that process. At `STICKS`, `feather-ctl serve` answers `Stick` and `Pick`.

use crate::kernel::{is_over, receive, send_with};
use crate::rules::Folder;
use std::fs::File;
use std::io::{self, Read, Write};
use std::os::unix::net::UnixStream;
use std::time::Duration;

pub const SOCKET: &str = "run/feather/files.sock";
pub type Name = Vec<u8>;

/// Where `feather-ctl serve` opens sticks and begins to copy from them, apart from everything else: a stick can keep it waiting for minutes
pub const STICKS: &str = "run/feather/sticks.sock";

/// One file system on a USB stick. For the page it is a shared folder with a name that no real one can have, `:usb-sdc1-12`
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Stick {
    /// `sdc1`, or `sdc` for one without partitions
    pub part: String,
    /// The kernel gives every disk that is plugged in a new number, so this never means another one
    pub seq: String,
}

impl Stick {
    pub const PREFIX: &str = ":usb-";

    pub fn parse(share: &[u8]) -> Option<Stick> {
        let (part, seq) = std::str::from_utf8(share).ok()?.strip_prefix(Stick::PREFIX)?.split_once('-')?;
        let number = |s: &str| s.len() <= 9 && s.bytes().all(|b| b.is_ascii_digit()) && !s.starts_with('0');
        let disk = part.trim_end_matches(|c: char| c.is_ascii_digit());
        let good = crate::names::disk(disk).is_ok() && number(&part[disk.len()..]) && !seq.is_empty() && number(seq);
        good.then(|| Stick { part: part.into(), seq: seq.into() })
    }

    pub fn is(share: &[u8]) -> bool {
        share.starts_with(Stick::PREFIX.as_bytes())
    }

    pub fn id(&self) -> String {
        format!("{}-{}", self.part, self.seq)
    }

    pub fn socket(&self) -> String {
        format!("run/feather/stick/{}.sock", self.id())
    }
}

/// Sentences for the page that both sides know
pub const GONE: &str = "It is not there any more. Somebody may have moved or deleted it.";
pub const TAKEN: &str = "There is already something with that name.";
/// The page knows it by its first words, and asks once more
pub const CHANGED: &str = "Somebody has changed this file while the new one was on its way. Look at it before you replace it.";
/// Only root can make a folder in the recycle bin that is open to exactly these people. `featherd` asks for it then
pub const OWN_RULES: &str = "This folder has rules of its own. Delete the whole folder, or delete this for good.";

const MAGIC: &[u8; 5] = b"FTHF1";
/// The page sends at most 128 KB, and a name does not get longer on the way
const MAX_ASK: usize = 256 * 1024;
const PIECE: usize = 16 * 1024;

#[derive(Debug, Clone, Copy, PartialEq, Eq, Default)]
#[repr(u8)]
pub enum Word {
    /// One entry. The answer is its number on the disk, 8 bytes
    #[default]
    Look,
    /// Every entry of a folder
    List,
    /// How much is in it: `Sum` now and then, the whole at the end
    Count,
    /// Which of the names exist, also in other letters: `Entry` for each. The answer is which folder this is, as in the mark from `New`
    Taken,
    /// Free bytes, and how many of them an upload may use
    Free,
    /// Makes a folder. `Entry`: there is something with this name, and this is how it is written
    Folder,
    /// Gives something the path in the first name. Never replaces anything
    Rename,
    /// Deletes the names in this folder, with the flag into the recycle bin. The number is that of the person, see `rules.rs`. `Moved` for each thing that is in the recycle bin now,
    /// `Left` for each one that could not be deleted, `Sum` now and then
    Delete,
    /// From this folder in the recycle bin to the one in the first name. Then three for each thing: how it is called here,
    /// and there, empty if that is the same, and its number on the disk in decimal, empty if nobody knows it. `Left` for each one that could not be moved, `Ask` if some wait for the flag:
    /// then they may become visible to other people
    Restore,
    /// The entry, together with the open file
    Open,
    /// Everything below, files with their open file. One byte back asks for the next file. `Left`: cannot be read
    Walk,
    /// A new file without a name in this folder, for an upload with so many bytes. The answer is a mark: which folder this is
    /// (`Stat::id`), and then the mark of what has the first name now, if there is something. The flag is a `How`
    New,
    /// Gives such a file its name. The flag is a `How`, the number its time, the first name the mark, the second one in decimal
    /// the person who replaces something. The answer is the name
    Finish,
    /// Owner and access list of each folder on the way, the shared folder first: `Step`
    Steps,
    /// Folders with rules of their own among the names in this folder and everything below them: `Entry` with the path.
    /// `Sum` now and then
    Rules,
    /// What was deleted in this share: `Entry` for each thing in its recycle bin, with the path there, the time when it was deleted (0: nobody knows it), who it was,
    /// and, also for a folder, all of its size. `Sum` now and then. A folder that is not in the share any more is one thing, of
    /// the others each file. Nothing if there is no recycle bin
    Deleted,
    /// Where these things in a folder of the recycle bin were: `Entry` with the path of the folder, then one for each name. `dir` of the
    /// first one: that is not certain
    Home,
    /// Puts a finished download into this folder, see `torrents.rs` and `step`. The number of the question is what `MAKE` has answered
    /// (`Stat::id`), the names are the number of the torrent, and what `WHERE` has answered. The answer: 8 bytes with what it is, 8 with
    /// which folder it is in, and then the path of that folder, a zero byte and its name
    Place,
    /// Only for a stick: the entry, the mark as from `Open`, and behind the answer the content itself from the byte `number` on. It ends when
    /// one side hangs up, so whoever reads it has to know how much there is
    Read,
    /// Opens the stick that is the shared folder of this question. The answer comes when it can be asked
    Stick,
    /// Copies the names in this folder of a stick, or everything without any. The first two are the shared folder and the path in it where they
    /// go. With the flag, a file whose name is taken gets a number, else it is left out. The answer comes when the job has begun
    Pick,
}

const WORDS: [Word; 21] = [
    Word::Look, Word::List, Word::Count, Word::Taken, Word::Free, Word::Folder, Word::Rename, Word::Delete, Word::Restore, Word::Open,
    Word::Walk, Word::New, Word::Finish, Word::Steps, Word::Rules,
    Word::Deleted, Word::Home, Word::Place, Word::Read, Word::Stick, Word::Pick,
];

/// What `Finish` does if the name is taken
pub mod how {
    pub const NEW: u8 = 0;
    /// The old one goes into the recycle bin. Without one, nothing is done
    pub const REPLACE: u8 = 1;
    pub const BOTH: u8 = 2;
    /// The old one is gone for good, unless there is a recycle bin after all
    pub const GONE: u8 = 3;
}

/// The steps of `Word::Place`. After `WHERE` and `MAKE`, somebody notes the answer. So it never gets there twice, whatever breaks off, and
/// also if the owner renames or moves it or its folder in the meantime. If the folder is gone, the answer is only zeros
pub mod step {
    /// Which folder this is
    pub const WHERE: u8 = 3;
    /// Whether Transmission can throw its own files away: 1 = all of them are there, 2 = some are missing, 0 = nothing of it is there
    pub const CHECK: u8 = 4;
    /// All of it is in the folder, under a hidden name
    pub const MAKE: u8 = 0;
    /// It gets its real name, if it has not got it already. 0: it is not in this shared folder any more
    pub const NAME: u8 = 1;
    /// What still has the hidden name is deleted. 0, or what it is if it has its real name already
    pub const UNDO: u8 = 2;
}

#[derive(Debug, Clone, PartialEq, Default)]
pub struct Ask {
    pub word: Word,
    pub flag: u8,
    pub number: u64,
    pub share: Name,
    pub path: Name,
    pub names: Vec<Name>,
}

/// The disk writes down the time of the last tick of the clock, up to 10 ms ago. So a time that is compared with those on a disk
/// goes back by this, in milliseconds
pub const TICK: u64 = 20;

#[derive(Debug, Clone, PartialEq, Default)]
pub struct Found {
    pub dir: bool,
    pub time: i64,
    pub size: u64,
    /// `Walk`: the path below the place where it began
    pub name: Name,
    /// `Deleted`: where it was, if that is not its path in the bin. `Taken`: the mark of what has the name now, as from `New`
    pub home: Name,
    /// `Deleted`: the number of the person who did it, 0 if nobody knows
    pub who: u32,
    /// Only if the folder does not belong to the account of all shared files, so it may have rules of its own
    pub folder: Option<Box<Folder>>,
}

#[derive(Debug, Clone, Copy, PartialEq, Default)]
pub struct Sum {
    pub files: u64,
    pub folders: u64,
    pub bytes: u64,
}

#[derive(Debug, Clone, PartialEq)]
pub enum Say {
    Entry(Found),
    Sum(Sum),
    /// Where something is now, where it was, and its number on the disk
    Moved(Name, Name, u64),
    Step(Folder),
    /// What was not done, and why
    Left(Name, String),
    /// A question for the page. With a yes, the same thing is asked again with a flag
    Ask(String),
    Yes(Vec<u8>),
    No(String),
}

fn bad(m: &str) -> io::Error {
    io::Error::new(io::ErrorKind::InvalidData, m)
}

/// Takes numbers and texts from the front of a slice
struct Take<'a>(&'a [u8]);

impl<'a> Take<'a> {
    fn some(&mut self, n: usize) -> io::Result<&'a [u8]> {
        let (a, b) = self.0.split_at_checked(n).ok_or_else(|| bad("too short"))?;
        self.0 = b;
        Ok(a)
    }

    fn array<const N: usize>(&mut self) -> io::Result<[u8; N]> {
        let mut a = [0; N];
        a.copy_from_slice(self.some(N)?);
        Ok(a)
    }

    fn u32(&mut self) -> io::Result<u32> {
        Ok(u32::from_be_bytes(self.array()?))
    }

    fn u64(&mut self) -> io::Result<u64> {
        Ok(u64::from_be_bytes(self.array()?))
    }

    fn text(&mut self) -> io::Result<Name> {
        let n = u16::from_be_bytes(self.array()?);
        Ok(self.some(n as usize)?.to_vec())
    }
}

fn put(o: &mut Vec<u8>, t: &[u8]) -> io::Result<()> {
    o.extend(u16::try_from(t.len()).map_err(|_| bad("too long"))?.to_be_bytes());
    o.extend(t);
    Ok(())
}

fn put_folder(o: &mut Vec<u8>, f: &Folder) {
    for n in [f.uid, f.gid, f.mode] {
        o.extend(n.to_be_bytes());
    }
    o.extend(&f.acl);
}

fn take_folder(t: &mut Take) -> io::Result<Folder> {
    let f = Folder { uid: t.u32()?, gid: t.u32()?, mode: t.u32()?, acl: t.0.to_vec() };
    t.0 = &[];
    Ok(f)
}

/// One side of a connection
pub struct Talk {
    s: UnixStream,
    buf: Vec<u8>,
    at: usize,
    out: Vec<u8>,
    /// The last open file that has arrived
    file: Option<File>,
}

impl Talk {
    /// `limit`: how long the other side may be silent
    pub fn new(s: UnixStream, limit: Duration) -> io::Result<Talk> {
        s.set_read_timeout(Some(limit))?;
        s.set_write_timeout(Some(limit))?;
        Ok(Talk { s, buf: vec![], at: 0, out: vec![], file: None })
    }

    pub fn file(&mut self) -> Option<File> {
        self.file.take()
    }

    pub fn ask(&mut self, a: &Ask, file: Option<&File>) -> io::Result<()> {
        let mut o = MAGIC.to_vec();
        o.extend([0; 4]);
        o.extend([a.word as u8, a.flag]);
        o.extend(a.number.to_be_bytes());
        put(&mut o, &a.share)?;
        put(&mut o, &a.path)?;
        o.extend(u16::try_from(a.names.len()).map_err(|_| bad("too many"))?.to_be_bytes());
        for n in &a.names {
            put(&mut o, n)?;
        }
        let len = o.len() - 9;
        if len > MAX_ASK {
            return Err(bad("too long"));
        }
        o[5..9].copy_from_slice(&(len as u32).to_be_bytes());
        self.send(&o, file)
    }

    pub fn asked(&mut self) -> io::Result<Ask> {
        let mut head = [0; 9];
        self.read_exact(&mut head)?;
        let len = u32::from_be_bytes([head[5], head[6], head[7], head[8]]) as usize;
        if &head[..5] != MAGIC || len > MAX_ASK {
            return Err(bad("not a question"));
        }
        let mut b = vec![0; len];
        self.read_exact(&mut b)?;
        let mut t = Take(&b);
        let [word, flag] = t.array()?;
        let word = *WORDS.get(word as usize).ok_or_else(|| bad("not a word"))?;
        let mut a = Ask { word, flag, number: t.u64()?, share: t.text()?, path: t.text()?, names: vec![] };
        for _ in 0..u16::from_be_bytes(t.array()?) {
            a.names.push(t.text()?);
        }
        if !t.0.is_empty() {
            return Err(bad("too long"));
        }
        Ok(a)
    }

    fn send(&mut self, mut b: &[u8], file: Option<&File>) -> io::Result<()> {
        if let Some(f) = file {
            let n = loop {
                match send_with(&self.s, b, f) {
                    Err(e) if e.kind() == io::ErrorKind::Interrupted => {}
                    r => break r?,
                }
            };
            b = &b[n..];
        }
        (&self.s).write_all(b)
    }

    pub fn flush(&mut self) -> io::Result<()> {
        let b = std::mem::take(&mut self.out);
        let r = (&self.s).write_all(&b);
        self.out = b;
        self.out.clear();
        r
    }

    /// Small pieces are collected. `flush`, a file and the last piece send them
    pub fn say(&mut self, s: &Say, file: Option<&File>) -> io::Result<()> {
        if self.out.len() > PIECE || file.is_some() {
            self.flush()?;
        }
        let start = self.out.len();
        let o = &mut self.out;
        o.extend([0; 3]);
        let kind = match s {
            Say::Entry(e) => {
                o.push(e.dir as u8);
                o.extend(e.time.to_be_bytes());
                o.extend(e.size.to_be_bytes());
                o.extend(e.who.to_be_bytes());
                put(o, &e.name)?;
                put(o, &e.home)?;
                if let Some(f) = &e.folder {
                    put_folder(o, f);
                }
                b'e'
            }
            Say::Sum(s) => {
                for n in [s.files, s.folders, s.bytes] {
                    o.extend(n.to_be_bytes());
                }
                b's'
            }
            Say::Moved(now, before, ino) => {
                put(o, now)?;
                put(o, before)?;
                o.extend(ino.to_be_bytes());
                b'm'
            }
            Say::Step(f) => {
                put_folder(o, f);
                b'f'
            }
            Say::Left(name, why) => {
                put(o, name)?;
                put(o, why.as_bytes())?;
                b'l'
            }
            Say::Ask(t) => {
                o.extend(t.as_bytes());
                b'a'
            }
            Say::Yes(b) => {
                o.extend(b);
                b'Y'
            }
            Say::No(t) => {
                o.extend(t.as_bytes());
                b'N'
            }
        };
        let len = u16::try_from(o.len() - start - 3).map_err(|_| bad("too long"))?.to_be_bytes();
        o[start..start + 3].copy_from_slice(&[kind, len[0], len[1]]);
        if file.is_some() {
            let b = std::mem::take(&mut self.out);
            return self.send(&b, file);
        }
        if matches!(s, Say::Yes(_) | Say::No(_)) { self.flush() } else { Ok(()) }
    }

    pub fn said(&mut self) -> io::Result<Say> {
        let mut head = [0; 3];
        self.read_exact(&mut head)?;
        let mut b = vec![0; u16::from_be_bytes([head[1], head[2]]) as usize];
        self.read_exact(&mut b)?;
        let mut t = Take(&b);
        Ok(match head[0] {
            b'e' => {
                let [dir] = t.array()?;
                let mut e = Found { dir: dir == 1, time: t.u64()? as i64, size: t.u64()?, who: t.u32()?, name: t.text()?, home: t.text()?, folder: None };
                if !t.0.is_empty() {
                    e.folder = Some(Box::new(take_folder(&mut t)?));
                }
                Say::Entry(e)
            }
            b's' => Say::Sum(Sum { files: t.u64()?, folders: t.u64()?, bytes: t.u64()? }),
            b'm' => Say::Moved(t.text()?, t.text()?, t.u64()?),
            b'f' => Say::Step(take_folder(&mut t)?),
            b'l' => Say::Left(t.text()?, String::from_utf8_lossy(&t.text()?).into_owned()),
            b'Y' => Say::Yes(b),
            b'a' => Say::Ask(String::from_utf8_lossy(&b).into_owned()),
            b'N' => Say::No(String::from_utf8_lossy(&b).into_owned()),
            _ => return Err(bad("not an answer")),
        })
    }

    /// Asks the other side to stop. It still says what it has done until then
    pub fn stop(&self) {
        let _ = self.s.shutdown(std::net::Shutdown::Write);
    }

    pub fn is_stopped(&self) -> bool {
        self.at == self.buf.len() && is_over(&self.s)
    }

    /// `Read`: how long the other side may be silent from now on
    pub fn patience(&mut self, limit: Duration) -> io::Result<()> {
        self.s.set_read_timeout(Some(limit))
    }

    /// `Read`: the content behind the answer. Nothing goes through `say` any more
    pub fn raw(&mut self) -> &UnixStream {
        &self.s
    }

    /// `Walk`: asks for the next file, or waits until the other side does
    pub fn next(&mut self) -> io::Result<()> {
        (&self.s).write_all(&[1])
    }

    /// As long as it takes: this file may be on its way for hours. If the other side gives up, it hangs up
    pub fn wait_for_next(&mut self) -> io::Result<()> {
        self.s.set_read_timeout(None)?;
        self.read_exact(&mut [0])
    }
}

impl Read for Talk {
    fn read(&mut self, to: &mut [u8]) -> io::Result<usize> {
        if self.at == self.buf.len() {
            self.at = 0;
            self.buf.resize(PIECE, 0);
            let r = receive(&self.s, &mut self.buf);
            self.buf.truncate(r.as_ref().map_or(0, |r| r.0));
            if let Some(f) = r?.1 {
                self.file = Some(f);
            }
        }
        let n = to.len().min(self.buf.len() - self.at);
        to[..n].copy_from_slice(&self.buf[self.at..self.at + n]);
        self.at += n;
        Ok(n)
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn pair() -> (Talk, Talk) {
        let (a, b) = UnixStream::pair().unwrap();
        let t = |s| Talk::new(s, Duration::from_secs(5)).unwrap();
        (t(a), t(b))
    }

    #[test]
    fn round_trip() {
        let (mut a, mut b) = pair();
        for (i, w) in WORDS.iter().enumerate() {
            assert_eq!(*w as usize, i);
        }
        let q = Ask { word: Word::Delete, flag: 1, number: u64::MAX - 1, share: b"A".into(), path: b"x/\xff".into(), names: vec![b"\n".into(), vec![0xc3; 255]] };
        a.ask(&q, None).unwrap();
        assert_eq!(b.asked().unwrap(), q);
        let f = Folder { uid: 1, gid: 2, mode: 0o40770, acl: vec![1, 2, 3] };
        let all = [
            Say::Entry(Found { dir: true, time: -5, size: 7, who: 9, name: b"\xff\0".into(), home: b"\xfe".into(), folder: Some(Box::new(f.clone())) }),
            Say::Entry(Found::default()),
            Say::Sum(Sum { files: 1, folders: 2, bytes: u64::MAX }),
            Say::Moved(b"now".into(), b"".into(), u64::MAX),
            Say::Step(f),
            Say::Left(b"\xff".into(), "Why.".into()),
            Say::Ask("Really?".into()),
            Say::No("No.".into()),
        ];
        for s in &all {
            b.say(s, None).unwrap();
        }
        for s in &all {
            assert_eq!(a.said().unwrap(), *s);
        }
        assert!(!b.is_stopped());
        a.stop();
        assert!(b.is_stopped() && b.say(&Say::Yes(vec![]), None).is_ok() && a.said().is_ok(), "can still answer");
    }

    #[test]
    fn a_file_comes_with_its_piece() {
        let (mut a, mut b) = pair();
        let f = File::open("/dev/null").unwrap();
        b.say(&Say::Sum(Sum::default()), None).unwrap();
        b.say(&Say::Entry(Found::default()), Some(&f)).unwrap();
        b.say(&Say::Yes(vec![]), None).unwrap();
        assert_eq!(a.said().unwrap(), Say::Sum(Sum::default()));
        a.said().unwrap();
        assert!(a.file().is_some() && a.file().is_none());
        assert_eq!(a.said().unwrap(), Say::Yes(vec![]));
        a.ask(&Ask::default(), Some(&f)).unwrap();
        b.asked().unwrap();
        assert!(b.file().is_some());
    }

    #[test]
    fn sticks() {
        let ok = |s: &str| Stick::parse(s.as_bytes()).map(|s| s.id());
        assert_eq!(ok(":usb-sdc1-12").as_deref(), Some("sdc1-12"));
        assert_eq!(ok(":usb-sdc-9").as_deref(), Some("sdc-9"));
        assert_eq!(Stick::parse(b":usb-sdc15-3").unwrap().socket(), "run/feather/stick/sdc15-3.sock");
        for s in ["", "usb-sdc1-12", ":usb-", ":usb-sdc1", ":usb-sdc1-", ":usb-sdc1-x", ":usb-sdc1-1-2", ":usb-sdc01-1", ":usb-sdc1-01", ":usb-md0-1", ":usb-sdaa1-1", ":usb-sdc1/../sda1-1", ":usb-../x-1",
                  ":usb-sdc1p1-1", ":usb--1", ":usb-1-1", ":usb-SDC1-1", ":usb-sdc1-1 ", ":usb-sdc1-1234567890", ":usb-sdc\u{661}-1"] {
            assert_eq!(ok(s), None, "{s}");
        }
        assert!(Stick::is(b":usb-../x") && !Stick::is(b"usb") && crate::names::share(":usb-sdc1-12").is_err(), "no shared folder can have such a name");
    }

    /// What comes behind an answer is not lost, also if both were read in one go
    #[test]
    fn content_behind_an_answer() {
        let (mut a, mut b) = pair();
        b.say(&Say::Entry(Found::default()), None).unwrap();
        b.say(&Say::Yes(b"mark".into()), None).unwrap();
        b.raw().write_all(b"content").unwrap();
        drop(b);
        a.said().unwrap();
        assert_eq!(a.said().unwrap(), Say::Yes(b"mark".into()));
        let mut all = String::new();
        a.read_to_string(&mut all).unwrap();
        assert_eq!(all, "content");
    }

    /// A film can be on its way for hours, and the next file still has to come after it
    #[test]
    fn waits_for_a_slow_browser() {
        let (a, b) = UnixStream::pair().unwrap();
        let (mut a, mut b) = (Talk::new(a, Duration::from_millis(200)).unwrap(), Talk::new(b, Duration::from_millis(200)).unwrap());
        let t = std::thread::spawn(move || {
            b.wait_for_next()?;
            b.wait_for_next()
        });
        std::thread::sleep(Duration::from_millis(700));
        a.next().unwrap();
        std::thread::sleep(Duration::from_millis(100));
        assert!(!t.is_finished());
        drop(a);
        assert!(t.join().unwrap().is_err(), "ends when the other side is gone");
    }

    #[test]
    fn malformed() {
        let ask = |b: &[u8]| {
            let (mut a, mut t) = pair();
            (&a.s).write_all(b).unwrap();
            a.out.clear();
            drop(a);
            t.asked()
        };
        let head = |n: u32| [&MAGIC[..], &n.to_be_bytes()].concat();
        for b in [
            &b""[..],
            b"FTHR1\0\0\0\0",
            &head(0),
            &head(u32::MAX),
            &head(20),
            &[&head(16)[..], &[99, 0], &[0; 14]].concat(),
            // More names than there are, a text longer than the rest, something behind the end
            &[&head(16)[..], &[0; 14], &[0xff, 0xff]].concat(),
            &[&head(16)[..], &[0; 10], &[0xff, 0xff], &[0; 4]].concat(),
            &[&head(17)[..], &[0; 17]].concat(),
        ] {
            assert!(ask(b).is_err(), "{b:?}");
        }
        assert!(ask(&[&head(16)[..], &[0; 16]].concat()).is_ok());
        let (mut a, _b) = pair();
        assert!(a.ask(&Ask { path: vec![b'x'; 70_000], ..Default::default() }, None).is_err());
        assert!(a.ask(&Ask { names: vec![vec![b'x'; 60_000]; 5], ..Default::default() }, None).is_err());
    }
}

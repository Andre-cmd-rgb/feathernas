//! Rules of a single folder: who may change it, open it, or not see into it.
//!
//! The rules are on the folder itself and nowhere else. Such a folder belongs to root instead of the account of all
//! shared files, and has an access list (POSIX ACL) with the number of each person. The nearest folder of that kind
//! decides for everything below it, and who is shut out above is shut out below. The kernel enforces this, see
//! `kernel/patches/shares`. This file only writes such lists and works out what the kernel will say.

use crate::json::{quote, quote_name, Json};
use crate::shares::{Access, Level};
use crate::{names, Msg, Res};

/// User and group `feather-files`, the owner of all shared files
pub const FILES: u32 = 1000;
/// Group `feather-owner`: may do everything in every folder with rules. Only the page's file helper has it
pub const HELPER: u32 = 1001;

/// Name and number. The number is a group of Linux, chosen at random and never used again
pub type People = Vec<(String, u32)>;

/// Far away from the numbers of accounts that belong to the system
pub const FIRST_NUMBER: u32 = 1 << 20;
pub const LAST_NUMBER: u32 = i32::MAX as u32;

/// Reads `/etc/feather/people`, one line `name number` for each person. A line that is not right does not count,
/// and neither does a number that two people have: nobody may get somebody else's folders.
pub fn people(text: &str) -> People {
    let all: People = text
        .lines()
        .filter_map(|l| l.split_once(' '))
        .filter_map(|(name, n)| Some((names::user(name).ok()?.to_string(), n.trim().parse().ok()?)))
        .filter(|(_, n)| (FIRST_NUMBER..=LAST_NUMBER).contains(n))
        .collect();
    let twice = |i: usize| all.iter().enumerate().any(|(k, (name, n))| k != i && (*name == all[i].0 || *n == all[i].1));
    (0..all.len()).filter(|i| !twice(*i)).map(|i| all[i].clone()).collect()
}

/// The same from the field `people` of `/run/feather/state.json`
pub fn people_from(state: &Json) -> People {
    let Json::Obj(o) = state.get("people") else { return vec![] };
    let text: Vec<String> = o.iter().filter_map(|(name, n)| Some(format!("{name} {}", n.as_u64()?))).collect();
    people(&text.join("\n"))
}

const VERSION: u32 = 2;
const USER_OBJ: u16 = 1;
const USER: u16 = 2;
const GROUP_OBJ: u16 = 4;
const GROUP: u16 = 8;
const MASK: u16 = 16;
const OTHER: u16 = 32;
const NO_ID: u32 = u32::MAX;

const ALL: u16 = 7;
const LOOK: u16 = 5;

/// The access list for these rules, as the attribute `system.posix_acl_access` wants it.
pub fn encode(access: &[(String, Level)], people: &[(String, u32)]) -> Res<Vec<u8>> {
    let mut groups = vec![(HELPER, ALL)];
    for (name, level) in access {
        if *level == Level::None {
            continue;
        }
        let Some((_, n)) = people.iter().find(|(p, _)| p == name) else {
            return Err(format!("{name} does not exist any more.").into());
        };
        groups.push((*n, if *level == Level::Write { ALL } else { LOOK }));
    }
    groups.sort_unstable();
    let mut v = VERSION.to_le_bytes().to_vec();
    let mut put = |tag: u16, perm: u16, id: u32| {
        v.extend(tag.to_le_bytes());
        v.extend(perm.to_le_bytes());
        v.extend(id.to_le_bytes());
    };
    put(USER_OBJ, ALL, NO_ID);
    put(GROUP_OBJ, 0, NO_ID);
    for (id, perm) in groups {
        put(GROUP, perm, id);
    }
    put(MASK, ALL, NO_ID);
    put(OTHER, 0, NO_ID);
    Ok(v)
}

/// Tag, rights and number of each entry. `None` if the list is damaged.
fn entries(acl: &[u8]) -> Option<Vec<(u16, u16, u32)>> {
    let (head, rest) = acl.split_at_checked(4)?;
    if head != VERSION.to_le_bytes() || rest.is_empty() || rest.len() % 8 != 0 {
        return None;
    }
    let half = |b: &[u8]| u16::from_le_bytes([b[0], b[1]]);
    Some(rest.chunks(8).map(|e| (half(e), half(&e[2..]), u32::from_le_bytes([e[4], e[5], e[6], e[7]]))).collect())
}

/// What the file system says about a folder
#[derive(Debug, Clone, Default, PartialEq)]
pub struct Folder {
    pub uid: u32,
    pub gid: u32,
    pub mode: u32,
    /// The access list, empty if there is none
    pub acl: Vec<u8>,
}

impl Folder {
    /// The folder decides for itself. A folder that somebody has made by hand as root does so, too
    pub fn has_rules(&self) -> bool {
        self.uid != FILES
    }

    /// The same decision as `acl_permission_check()` and `posix_acl_permission()` in the kernel, for a request that
    /// has the account of all shared files and the number of one person
    fn allows(&self, person: Option<u32>, want: u16) -> bool {
        let mine = |id: u32| id == FILES || Some(id) == person;
        let has = |perm: u16| perm & want == want;
        let bits = |shift: u32| (self.mode >> shift) as u16 & 7;
        if self.uid == FILES {
            return has(bits(6));
        }
        // The kernel looks at the list only if the mode leaves something for groups
        if self.acl.is_empty() || bits(3) == 0 {
            return has(bits(if mine(self.gid) { 3 } else { 0 }));
        }
        let Some(list) = entries(&self.acl) else { return false };
        let of = |tag: u16| list.iter().find(|e| e.0 == tag).map(|e| e.1);
        let mask = of(MASK).unwrap_or(ALL);
        if let Some((_, perm, _)) = list.iter().find(|e| e.0 == USER && e.2 == FILES) {
            return has(perm & mask);
        }
        let mut member = list.iter().filter(|e| (e.0 == GROUP && mine(e.2)) || (e.0 == GROUP_OBJ && mine(self.gid))).peekable();
        if member.peek().is_some() {
            return member.any(|e| has(e.1)) && has(mask);
        }
        of(OTHER).is_some_and(has)
    }

    pub fn level(&self, person: Option<u32>) -> Level {
        if self.allows(person, ALL) {
            Level::Write
        } else if self.allows(person, LOOK) {
            Level::Read
        } else {
            Level::None
        }
    }

    /// Entries for people who do not exist any more
    fn unknown(&self, people: &[(String, u32)]) -> usize {
        let known = |id: u32| id == HELPER || id == FILES || people.iter().any(|(_, n)| *n == id);
        entries(&self.acl).map_or(0, |l| l.iter().filter(|e| e.0 == GROUP && !known(e.2)).count())
    }
}

/// What everybody can do in one folder of a share. Start with `share` and go down with `enter`. Paths are bytes, as names
/// of files need not be text.
#[derive(Debug, Clone, PartialEq, Default)]
pub struct Rights {
    /// This folder, as a path in the share. Empty for the shared folder itself
    pub path: Vec<u8>,
    /// It has rules of its own
    pub own: bool,
    /// The folder whose rules count here
    pub from: Vec<u8>,
    /// What each person really can do
    pub access: Access,
    /// Who is shut out by a folder above, and by which one
    pub shut: Vec<(String, Vec<u8>)>,
    /// What the folder itself says, also for people who do not get this far
    pub rules: Access,
    pub unknown: usize,
}

impl Rights {
    /// `access`: from the settings of the share
    pub fn share(folder: &Folder, access: &[(String, Level)], people: &[(String, u32)]) -> Rights {
        let access = access.iter().map(|(name, level)| {
            // Not made by us, but the kernel would listen to it
            let level = if *level != Level::None && folder.has_rules() { folder.level(number(people, name)) } else { *level };
            (name.clone(), level)
        });
        Rights { access: access.collect(), ..Rights::default() }
    }

    /// The folder `name` in this one
    pub fn enter(&self, name: &[u8], folder: &Folder, people: &[(String, u32)]) -> Rights {
        let path = if self.path.is_empty() { name.to_vec() } else { [&self.path, name].join(&b'/') };
        let mut shut = self.shut.clone();
        for (p, level) in &self.access {
            if *level == Level::None && !shut.iter().any(|(s, _)| s == p) {
                shut.push((p.clone(), self.from.clone()));
            }
        }
        if !folder.has_rules() {
            return Rights { path, own: false, shut, rules: vec![], unknown: 0, ..self.clone() };
        }
        let rules: Access = self.access.iter().map(|(p, _)| (p.clone(), folder.level(number(people, p)))).collect();
        let access = rules.iter().map(|(p, level)| {
            let out = shut.iter().any(|(s, _)| s == p);
            (p.clone(), if out { Level::None } else { *level })
        });
        Rights { own: true, from: path.clone(), access: access.collect(), shut, unknown: folder.unknown(people), rules, path }
    }

    pub fn level(&self, person: &str) -> Level {
        self.access.iter().find(|(p, _)| p == person).map_or(Level::None, |(_, l)| *l)
    }

    /// As the page reads it, see "Who can use a folder" in web/README.md
    pub fn write(&self, o: &mut String) {
        let levels = |a: &Access| Json::Obj(a.iter().map(|(p, l)| (p.clone(), Json::str(l.name()))).collect());
        o.push_str(&format!("{{\"own\":{},\"from\":", self.own));
        quote_name(&self.from, o);
        o.push_str(",\"access\":");
        levels(&self.access).write(o);
        o.push_str(",\"shut\":{");
        for (i, (p, by)) in self.shut.iter().enumerate() {
            o.push_str(if i > 0 { "," } else { "" });
            quote(p, o);
            o.push(':');
            quote_name(by, o);
        }
        o.push_str("},\"rules\":");
        if self.own { levels(&self.rules) } else { Json::Null }.write(o);
        o.push_str(&format!(",\"unknown\":{}}}", self.unknown));
    }
}

fn number(people: &[(String, u32)], name: &str) -> Option<u32> {
    people.iter().find(|(p, _)| p == name).map(|(_, n)| *n)
}

/// The longest path that the kernel takes is 4096 bytes, and the shared folder needs some of it
pub const MAX_PATH: usize = 3900;

/// One step down, and nothing else. Names of files are bytes, not always text
pub fn good_name(n: &[u8]) -> bool {
    !n.is_empty() && n.len() <= 255 && n != b"." && n != b".." && !n.contains(&b'/') && !n.contains(&0)
}

/// The one check for every path in a share, whoever sends it. The kernel checks it again when it is opened
pub fn good_path(p: &[u8]) -> bool {
    p.len() <= MAX_PATH && p.split(|b| *b == b'/').all(good_name)
}

/// FAT, exFAT and NTFS allow 255 characters. In UTF-8, one takes up to three bytes there (those with four count as two)
const LONG: usize = 3 * 255;

/// The same for something on a USB stick. The NAS itself cannot store the longest of these names
pub fn stick_name(n: &[u8]) -> bool {
    good_name(n) || ((256..=LONG).contains(&n.len()) && !n.contains(&b'/') && !n.contains(&0))
}

pub fn stick_path(p: &[u8]) -> bool {
    p.len() <= MAX_PATH && p.split(|b| *b == b'/').all(stick_name)
}

/// A path in a share, as the page names it: `Holidays/2026`
pub fn path(s: &str) -> Res<&str> {
    const BAD: Msg = Msg::Borrowed("That folder does not exist.");
    if good_path(s.as_bytes()) { Ok(s) } else { Err(BAD) }
}

#[cfg(target_os = "linux")]
pub use linux::*;

#[cfg(target_os = "linux")]
mod linux {
    use super::*;
    use std::ffi::{CStr, CString, OsStr};
    use std::io;
    use std::os::unix::ffi::OsStrExt;
    use std::os::fd::{AsRawFd, FromRawFd, OwnedFd, RawFd};
    use std::path::Path;

    const LIST: &CStr = c"system.posix_acl_access";
    /// Only names the folder. Works also for one that cannot be opened
    const NAME_ONLY: i32 = libc::O_PATH | libc::O_DIRECTORY | libc::O_NOFOLLOW | libc::O_CLOEXEC;

    fn text(s: &[u8]) -> io::Result<CString> {
        CString::new(s).map_err(|_| io::ErrorKind::InvalidInput.into())
    }

    fn done(r: i32) -> io::Result<()> {
        if r < 0 { Err(io::Error::last_os_error()) } else { Ok(()) }
    }

    fn open_at(dir: RawFd, name: &CStr, flags: i32) -> io::Result<OwnedFd> {
        // SAFETY: `name` ends with a zero byte.
        let fd = unsafe { libc::openat(dir, name.as_ptr(), flags) };
        done(fd)?;
        // SAFETY: the kernel has just given us this descriptor.
        Ok(unsafe { OwnedFd::from_raw_fd(fd) })
    }

    /// Owner, mode and access list of an open folder.
    pub fn look(dir: &impl AsRawFd) -> io::Result<Folder> {
        let fd = dir.as_raw_fd();
        // SAFETY: all zero is a valid `stat`, and the pointer is to it.
        let st = unsafe {
            let mut st: libc::stat = std::mem::zeroed();
            done(libc::fstat(fd, &mut st))?;
            st
        };
        // The call for descriptors does not work with one that only names a folder
        let path = text(format!("/proc/self/fd/{fd}").as_bytes())?;
        let mut acl = vec![0u8; 4096];
        // SAFETY: pointer and length describe `acl`.
        let n = unsafe { libc::getxattr(path.as_ptr(), LIST.as_ptr(), acl.as_mut_ptr().cast(), acl.len()) };
        if n >= 0 {
            acl.truncate(n as usize);
        } else {
            let e = io::Error::last_os_error();
            match e.raw_os_error() {
                Some(libc::ENODATA | libc::EOPNOTSUPP) => acl.clear(),
                // Too long or damaged. The kernel cannot use it either and lets nobody in
                Some(libc::ERANGE | libc::EINVAL | libc::EIO) => acl = vec![0],
                _ => return Err(e),
            }
        }
        Ok(Folder { uid: st.st_uid, gid: st.st_gid, mode: st.st_mode as u32, acl })
    }

    /// The folder `name` in an open one. Not a link to one, and nothing that has a `/` in it.
    pub fn child(dir: &impl AsRawFd, name: &OsStr) -> io::Result<(OwnedFd, Folder)> {
        let b = name.as_bytes();
        if b.is_empty() || b == b"." || b == b".." || b.contains(&b'/') {
            return Err(io::ErrorKind::InvalidInput.into());
        }
        let fd = open_at(dir.as_raw_fd(), &text(b)?, NAME_ONLY)?;
        let f = look(&fd)?;
        Ok((fd, f))
    }

    /// The shared folder `top` and each folder on the way to `rel`, the wanted one last. An empty `rel` gives only
    /// `top`. Goes one step at a time and does not follow links, so it cannot lead out of the share.
    pub fn walk(top: &Path, rel: &str) -> io::Result<Vec<(OwnedFd, Folder)>> {
        let fd = open_at(libc::AT_FDCWD, &text(top.as_os_str().as_bytes())?, NAME_ONLY)?;
        let f = look(&fd)?;
        let mut v = vec![(fd, f)];
        if rel.is_empty() {
            return Ok(v);
        }
        path(rel).map_err(|_| io::Error::from(io::ErrorKind::InvalidInput))?;
        for name in rel.split('/') {
            let next = child(&v[v.len() - 1].0, OsStr::new(name))?;
            v.push(next);
        }
        Ok(v)
    }

    /// The rights in the folder `rel` of the share at `top`.
    pub fn rights(top: &Path, rel: &str, access: &[(String, Level)], people: &[(String, u32)]) -> io::Result<Rights> {
        let steps = walk(top, rel)?;
        let mut r = Rights::share(&steps[0].1, access, people);
        for (name, (_, f)) in rel.split('/').zip(&steps[1..]) {
            r = r.enter(name.as_bytes(), f, people);
        }
        Ok(r)
    }

    /// Gives a folder that `walk` has found the access list of `encode`. Only root can do this.
    ///
    /// Until the owner changes, the list has no effect, and the owner changes in one step. If the folder has rules
    /// already, the new list replaces the old one in one step. So a power cut never leaves something in between.
    pub fn set(dir: &impl AsRawFd, acl: &[u8]) -> io::Result<()> {
        let f = open_at(dir.as_raw_fd(), c".", libc::O_RDONLY | libc::O_DIRECTORY | libc::O_CLOEXEC)?;
        let fd = f.as_raw_fd();
        // SAFETY: pointer and length describe `acl`, the descriptor is open.
        unsafe {
            done(libc::fsetxattr(fd, LIST.as_ptr(), acl.as_ptr().cast(), acl.len(), 0))?;
            done(libc::fchown(fd, 0, 0))?;
            done(libc::fsync(fd))
        }
    }

    /// Takes the rules away. The folder belongs to the account of all shared files again.
    pub fn unset(dir: &impl AsRawFd) -> io::Result<()> {
        let f = open_at(dir.as_raw_fd(), c".", libc::O_RDONLY | libc::O_DIRECTORY | libc::O_CLOEXEC)?;
        let fd = f.as_raw_fd();
        // SAFETY: the descriptor is open.
        unsafe {
            done(libc::fchown(fd, FILES, FILES))?;
            // From here on the owner counts, not the list. It only has to go because it means nothing any more
            if libc::fremovexattr(fd, LIST.as_ptr()) < 0 {
                let e = io::Error::last_os_error();
                if e.raw_os_error() != Some(libc::ENODATA) {
                    return Err(e);
                }
            }
            done(libc::fchmod(fd, 0o775))?;
            done(libc::fsync(fd))
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use Level::*;

    fn folk() -> People {
        people("anna 1500000001\nmarc 1600000002\ntv 1700000003\n")
    }

    fn access(a: &[(&str, Level)]) -> Access {
        a.iter().map(|(p, l)| (p.to_string(), *l)).collect()
    }

    fn plain() -> Folder {
        Folder { uid: FILES, gid: FILES, mode: 0o40775, acl: vec![] }
    }

    fn with(a: &[(&str, Level)]) -> Folder {
        Folder { uid: 0, gid: 0, mode: 0o40770, acl: encode(&access(a), &folk()).unwrap() }
    }

    fn levels(r: &Rights) -> Vec<Level> {
        r.access.iter().map(|(_, l)| *l).collect()
    }

    #[test]
    fn list_of_people() {
        assert_eq!(people("anna 1500000001\n"), [("anna".to_string(), 1_500_000_001)]);
        // Numbers of the system, damaged lines, names that cannot be
        assert!(people("anna 1000\nmarc 0\ntv x\nroot 1500000001\nq\n\n a 1500000001\nz 4294967295\n").is_empty());
        // A number that two people have belongs to nobody
        assert_eq!(people("anna 1500000001\nmarc 1500000001\ntv 1700000003\n").len(), 1);
        assert_eq!(people("anna 1500000001\nanna 1500000002\n").len(), 0);
        let state = Json::parse(r#"{"people":{"anna":1500000001,"marc":1600000002,"tv":1700000003}}"#).unwrap();
        assert_eq!(people_from(&state), folk());
        assert!(people_from(&Json::Null).is_empty());
    }

    #[test]
    fn what_is_written_is_what_is_read() {
        let f = with(&[("anna", Write), ("marc", Read), ("tv", None)]);
        let n = |p| number(&folk(), p);
        assert_eq!((f.level(n("anna")), f.level(n("marc")), f.level(n("tv"))), (Write, Read, None));
        // Somebody without a number, or with the number of nobody
        assert_eq!((f.level(Option::None), f.level(Some(42))), (None, None));
        assert_eq!(f.level(Some(HELPER)), Write);
        assert_eq!(f.unknown(&folk()), 0);
        assert_eq!(f.unknown(&folk()[1..]), 1);
        assert!(encode(&access(&[("ghost", Read)]), &folk()).is_err());
        assert!(encode(&access(&[("ghost", None)]), &folk()).is_ok());
        // The very bytes that `getfattr` shows for: setfacl --set u::rwx,g::---,g:1001:rwx,m::rwx,o::---
        assert_eq!(
            encode(&[], &[]).unwrap(),
            b"\x02\0\0\0\x01\0\x07\0\xff\xff\xff\xff\x04\0\0\0\xff\xff\xff\xff\x08\0\x07\0\xe9\x03\0\0\x10\0\x07\0\xff\xff\xff\xff\x20\0\0\0\xff\xff\xff\xff"
        );
    }

    #[test]
    fn damaged_or_missing_means_closed() {
        let good = with(&[("anna", Write)]);
        let anna = number(&folk(), "anna");
        for acl in [vec![0], vec![2, 0, 0, 0], good.acl[..good.acl.len() - 1].to_vec(), vec![9; 28]] {
            assert_eq!(Folder { acl, ..good.clone() }.level(anna), None);
        }
        // The list is gone, the mode says 0770
        assert_eq!(Folder { acl: vec![], ..good.clone() }.level(anna), None);
        // Made by hand as root: everybody can open it, nobody can change it
        assert_eq!(Folder { uid: 0, gid: 0, mode: 0o40755, acl: vec![] }.level(anna), Read);
    }

    #[test]
    fn nearest_folder_decides() {
        let p = folk();
        let top = Rights::share(&plain(), &access(&[("anna", Write), ("marc", Read), ("tv", None)]), &p);
        assert!(!top.own && top.from.is_empty());
        let a = top.enter(b"Videos", &plain(), &p);
        assert_eq!((&a.path[..], a.own, &a.from[..], levels(&a)), (&b"Videos"[..], false, &b""[..], vec![Write, Read, None]));
        assert_eq!(a.shut, [("tv".to_string(), vec![])]);

        // More for marc, nothing for anna. tv does not get into the share, whatever is said here
        let b = a.enter(b"Inbox", &with(&[("marc", Write), ("tv", Write)]), &p);
        assert_eq!((b.own, &b.from[..], levels(&b)), (true, &b"Videos/Inbox"[..], vec![None, Write, None]));
        assert_eq!(b.rules, access(&[("anna", None), ("marc", Write), ("tv", Write)]));
        assert_eq!(b.shut, [("tv".to_string(), vec![])], "anna is shut out here, not above");

        // Closed above is closed below
        let c = b.enter(b"deep", &plain(), &p);
        assert_eq!((c.own, &c.from[..], levels(&c)), (false, &b"Videos/Inbox"[..], vec![None, Write, None]));
        assert!(c.shut.contains(&("anna".to_string(), b"Videos/Inbox".to_vec())));
        let d = c.enter(b"For anna", &with(&[("anna", Write), ("marc", Read)]), &p);
        assert_eq!(levels(&d), [None, Read, None]);
        assert_eq!(d.rules[0].1, Write);
    }

    #[test]
    fn as_the_page_reads_it() {
        let text = |r: &Rights| {
            let mut o = String::new();
            r.write(&mut o);
            o
        };
        let top = Rights::share(&plain(), &access(&[("anna", Write), ("tv", None)]), &folk());
        assert_eq!(text(&top), r#"{"own":false,"from":"","access":{"anna":"write","tv":"none"},"shut":{},"rules":null,"unknown":0}"#);
        // Names of folders need not be text
        let r = top.enter(b"A\"b", &plain(), &folk()).enter(b"\xff", &with(&[("anna", Write)]), &folk()[1..]);
        assert_eq!(
            text(&r),
            r#"{"own":true,"from":"A\"b/\udcff","access":{"anna":"none","tv":"none"},"shut":{"tv":""},"rules":{"anna":"none","tv":"none"},"unknown":1}"#
        );
        assert_eq!((top.level("anna"), top.level("tv"), top.level("nobody")), (Write, None, None));
    }

    #[test]
    fn paths() {
        for s in ["a", "Holidays/2026", "é/ß (2)", "...", "a b/.x"] {
            assert_eq!(path(s), Ok(s));
        }
        for s in ["", "/", "/a", "a/", "a//b", ".", "..", "a/..", "../a", "a/./b", "a\0", &"x".repeat(256), &"x/".repeat(2000)] {
            assert!(path(s).is_err(), "{s:?}");
        }
        // Windows allows 255 characters
        let long = "\u{5199}".repeat(255);
        assert!(stick_name(long.as_bytes()) && stick_path(format!("a/{long}/b").as_bytes()) && !good_name(long.as_bytes()) && !good_path(format!("a/{long}").as_bytes()));
        for s in ["", "/", "/a", "a/", "a//b", ".", "..", "a/..", "../a", "a/./b", "a\0", &format!("{long}x"), &format!("{long}\0"), &"x/".repeat(2000)] {
            assert!(!stick_path(s.as_bytes()), "{s:?}");
        }
        assert!(!stick_name(format!("{}/x", "x".repeat(300)).as_bytes()));
    }

    /// On a real file system, against the kernel's own decision. Needs root
    #[cfg(target_os = "linux")]
    #[test]
    fn on_the_disk() {
        use std::fs;
        use std::os::unix::fs::{symlink, MetadataExt};
        // SAFETY: no preconditions.
        if unsafe { libc::getuid() } != 0 {
            println!("SKIPPED: needs root");
            return;
        }
        let dir = std::env::temp_dir().join(format!("feather-rules-{}", std::process::id()));
        let _ = fs::remove_dir_all(&dir);
        fs::create_dir_all(dir.join("a/b/c")).unwrap();
        symlink("b", dir.join("a/link")).unwrap();
        for d in ["", "a", "a/b", "a/b/c"] {
            std::os::unix::fs::chown(dir.join(d), Some(FILES), Some(FILES)).unwrap();
        }
        let share = access(&[("anna", Write), ("marc", Write), ("tv", Read)]);
        let get = |rel: &str| rights(&dir, rel, &share, &folk()).unwrap();
        assert_eq!(levels(&get("a/b/c")), [Write, Write, Read]);

        let b = walk(&dir, "a/b").unwrap().pop().unwrap().0;
        set(&b, &encode(&access(&[("anna", Read), ("tv", Write)]), &folk()).unwrap()).unwrap();
        let r = get("a/b/c");
        assert_eq!((levels(&r), &r.from[..]), (vec![Read, None, Write], &b"a/b"[..]));
        assert!(get("a/b").own && !get("a").own);

        // What the kernel says to a process like that of ksmbd
        let may = |person: u32, mode: i32| {
            let (p, mut status) = (std::ffi::CString::new(dir.join("a/b").to_str().unwrap()).unwrap(), 0);
            // SAFETY: the child only makes system calls and ends.
            unsafe {
                let pid = libc::fork();
                if pid == 0 {
                    let groups = [person];
                    let ok = libc::setgroups(1, groups.as_ptr()) == 0
                        && libc::setresgid(FILES, FILES, FILES) == 0
                        && libc::setresuid(FILES, FILES, FILES) == 0;
                    libc::_exit(if !ok { 9 } else if libc::access(p.as_ptr(), mode) == 0 { 1 } else { 2 });
                }
                libc::waitpid(pid, &mut status, 0);
            }
            assert!(libc::WEXITSTATUS(status) < 9);
            libc::WEXITSTATUS(status) == 1
        };
        fs::set_permissions(&dir, std::os::unix::fs::PermissionsExt::from_mode(0o755)).unwrap();
        for (name, n) in folk().iter().chain(&[("nobody".to_string(), 42), ("helper".to_string(), HELPER)]) {
            let f = look(&b).unwrap();
            assert_eq!(may(*n, libc::W_OK | libc::R_OK | libc::X_OK), f.level(Some(*n)) == Write, "{name} write");
            assert_eq!(may(*n, libc::R_OK | libc::X_OK), f.level(Some(*n)) != None, "{name} read");
        }

        unset(&b).unwrap();
        let m = fs::metadata(dir.join("a/b")).unwrap();
        assert_eq!((m.uid(), m.gid(), m.mode() & 0o7777), (FILES, FILES, 0o775));
        assert_eq!(look(&b).unwrap().acl, []);
        assert_eq!(levels(&get("a/b/c")), [Write, Write, Read]);

        assert!(walk(&dir, "a/link").is_err() && walk(&dir, "a/link/c").is_err(), "links are not followed");
        assert!(walk(&dir, "../etc").is_err() && walk(&dir, "gone").is_err());
        fs::remove_dir_all(&dir).unwrap();
    }
}

//! System calls for files that the standard library does not offer. All unsafe code of the file helper is here.
//!
//! What is below a shared folder is opened with `openat2`: the kernel itself goes down from an open folder, and no
//! link, no `..` and no other disk can lead out of it, whatever somebody else changes at the same moment. The other
//! calls take one single name in an open folder, so they have no way to go anywhere else.

use crate::rules::stick_name;
use crate::util::read_small;
use std::ffi::{CStr, CString};
use std::fs::File;
use std::io::{self, Read};
use std::os::fd::{AsRawFd, FromRawFd, OwnedFd, RawFd};
use std::os::unix::net::UnixStream;
use std::path::Path;

fn ret(r: libc::c_long) -> io::Result<libc::c_long> {
    if r < 0 { Err(io::Error::last_os_error()) } else { Ok(r) }
}

fn text(s: &[u8]) -> io::Result<CString> {
    CString::new(s).map_err(|_| io::ErrorKind::InvalidInput.into())
}

/// One name, never a path. If it is too long for this file system, the kernel says so
fn one(name: &[u8]) -> io::Result<CString> {
    if stick_name(name) { text(name) } else { Err(io::ErrorKind::InvalidInput.into()) }
}

/// What the kernel has answered: number(u64) place(i64) length(u16) kind(u8) name, zero bytes
fn items(mut rest: &[u8]) -> Vec<Item<'_>> {
    let mut v = vec![];
    while let (Some(ino), Some(len), Some(kind)) = (rest.first_chunk(), rest.get(16..18), rest.get(18)) {
        let len = u16::from_ne_bytes([len[0], len[1]]) as usize;
        let Some(name) = rest.get(19..len).and_then(|n| n.split(|b| *b == 0).next()) else { break };
        // On a disk that somebody has prepared, a name can begin with a zero byte. An empty one would lead to the folder itself, again and again
        if !name.is_empty() && name != b"." && name != b".." {
            v.push((u64::from_ne_bytes(*ino), *kind, name));
        }
        rest = &rest[len..];
    }
    v.sort_unstable_by_key(|i| i.0);
    v
}

/// What the kernel knows about a file or folder. Links are not followed
#[derive(Debug, Clone, Copy, PartialEq, Default)]
pub struct Stat {
    pub mode: u32,
    pub uid: u32,
    pub gid: u32,
    pub links: u32,
    pub size: u64,
    pub ino: u64,
    pub dev: (u32, u32),
    /// Time of the last change of the content, seconds and nanoseconds
    pub time: (i64, u32),
    /// The same for the last change of anything, also of the name or the place
    pub changed: (i64, u32),
    /// When it was made. Nobody can change that, and it stays with it wherever it goes on its disk
    pub born: (i64, u32),
    /// What it really takes on the disk, in bytes
    pub taken: u64,
}

impl Stat {
    /// Which file or folder this is, on its disk. Not the number alone: as soon as something is deleted, the next new thing gets its
    /// number. The upper half is that number, for looking quickly, and the lower one comes from the time of birth. 0: the file system
    /// does not know it, and then it is never the one that is looked for
    pub fn id(&self) -> u64 {
        if self.born == (0, 0) {
            return 0;
        }
        let all = [&self.ino.to_be_bytes()[..], &self.born.0.to_be_bytes(), &self.born.1.to_be_bytes()].concat();
        let low = all.iter().fold(0x811c_9dc5_u32, |h, b| (h ^ u32::from(*b)).wrapping_mul(0x0100_0193));
        self.ino << 32 | u64::from(low)
    }

    /// Different as soon as somebody has written to the file, or put another one in its place
    pub fn mark(&self) -> Vec<u8> {
        let (sec, nsec) = self.time;
        [&self.id().to_be_bytes()[..], &self.ino.to_be_bytes(), &self.size.to_be_bytes(), &sec.to_be_bytes(), &nsec.to_be_bytes()].concat()
    }

    pub fn is_dir(&self) -> bool {
        self.mode & 0o170_000 == 0o040_000
    }

    pub fn is_file(&self) -> bool {
        self.mode & 0o170_000 == 0o100_000
    }
}

fn stat(dir: RawFd, name: &CStr, flags: i32) -> io::Result<Stat> {
    let flags = flags | libc::AT_SYMLINK_NOFOLLOW | libc::AT_NO_AUTOMOUNT;
    // SAFETY: all zero is a valid `statx`, `name` ends with a zero byte, and the pointer is to `s`.
    let s = unsafe {
        let mut s: libc::statx = std::mem::zeroed();
        ret(libc::syscall(libc::SYS_statx, dir, name.as_ptr(), flags, libc::STATX_BASIC_STATS | libc::STATX_BTIME, &mut s))?;
        s
    };
    Ok(Stat {
        mode: s.stx_mode as u32,
        uid: s.stx_uid,
        gid: s.stx_gid,
        links: s.stx_nlink,
        size: s.stx_size,
        ino: s.stx_ino,
        dev: (s.stx_dev_major, s.stx_dev_minor),
        time: (s.stx_mtime.tv_sec, s.stx_mtime.tv_nsec),
        changed: (s.stx_ctime.tv_sec, s.stx_ctime.tv_nsec),
        born: if s.stx_mask & libc::STATX_BTIME == 0 { (0, 0) } else { (s.stx_btime.tv_sec, s.stx_btime.tv_nsec) },
        taken: s.stx_blocks * 512,
    })
}

pub fn stat_open(f: &impl AsRawFd) -> io::Result<Stat> {
    stat(f.as_raw_fd(), c"", libc::AT_EMPTY_PATH)
}

/// The same by its path. If it is a link, the link itself
pub fn stat_path(path: &Path) -> io::Result<Stat> {
    stat(libc::AT_FDCWD, &text(path.as_os_str().as_encoded_bytes())?, 0)
}

/// Gives an open file or folder this time as the one of the last change of its content, in seconds and nanoseconds. Not `File::set_times`, and
/// no times from `Metadata`: on the NAS, the standard library has 32 bits for them, and January 2038 is the end
pub fn set_time(f: &impl AsRawFd, time: (i64, u32)) -> io::Result<()> {
    /// `utimensat_time64`, the same number on every processor with 32 bits
    #[cfg(target_pointer_width = "32")]
    const UTIMENSAT: libc::c_long = 412;
    #[cfg(not(target_pointer_width = "32"))]
    const UTIMENSAT: libc::c_long = libc::SYS_utimensat;
    // The time of the last look stays
    let times = [0, libc::UTIME_OMIT as i64, time.0, time.1.into()];
    // SAFETY: the kernel reads seconds and nanoseconds twice, 64 bits each. Without a path it is the open file itself.
    ret(unsafe { libc::syscall(UTIMENSAT, f.as_raw_fd(), std::ptr::null::<libc::c_char>(), times.as_ptr(), 0) }).map(drop)
}

/// Something in a folder: number, kind (`DT_DIR` and so on) and name
pub type Item<'a> = (u64, u8, &'a [u8]);

/// An open folder
#[derive(Debug)]
pub struct Dir(OwnedFd);

impl AsRawFd for Dir {
    fn as_raw_fd(&self) -> RawFd {
        self.0.as_raw_fd()
    }
}

impl Dir {
    /// For the places where the disks are mounted. Nobody but the system can change what is on the way there.
    pub fn top(path: &Path) -> io::Result<Dir> {
        let mut f = std::fs::OpenOptions::new();
        f.read(true);
        std::os::unix::fs::OpenOptionsExt::custom_flags(&mut f, libc::O_DIRECTORY | libc::O_NOFOLLOW);
        Ok(Dir(f.open(path)?.into()))
    }

    /// Opens something below this folder. An empty path is the folder itself.
    fn open(&self, path: &[u8], flags: i32, mode: u32) -> io::Result<OwnedFd> {
        let path = text(if path.is_empty() { b"." } else { path })?;
        // SAFETY: all zero is a valid `open_how`. The pointers are to `path`, which ends with a zero byte, and to `how`.
        unsafe {
            let mut how: libc::open_how = std::mem::zeroed();
            // Without the third one, a processor with 32 bits refuses files of 2 GB and more
            how.flags = (flags | libc::O_CLOEXEC | libc::O_NOFOLLOW | libc::O_LARGEFILE) as u32 as u64;
            how.mode = mode as u64;
            how.resolve =
                libc::RESOLVE_BENEATH | libc::RESOLVE_NO_SYMLINKS | libc::RESOLVE_NO_MAGICLINKS | libc::RESOLVE_NO_XDEV;
            let size = std::mem::size_of::<libc::open_how>();
            let fd = ret(libc::syscall(libc::SYS_openat2, self.as_raw_fd(), path.as_ptr(), &how, size))?;
            // SAFETY: the kernel has just given us this descriptor.
            Ok(OwnedFd::from_raw_fd(fd as RawFd))
        }
    }

    pub fn dir(&self, path: &[u8]) -> io::Result<Dir> {
        Ok(Dir(self.open(path, libc::O_RDONLY | libc::O_DIRECTORY, 0)?))
    }

    /// A file to read. Whether it is one has to be checked afterwards; opening a pipe does not hang.
    pub fn file(&self, path: &[u8]) -> io::Result<File> {
        Ok(self.open(path, libc::O_RDONLY | libc::O_NONBLOCK | libc::O_NOCTTY, 0)?.into())
    }

    /// A new file without a name. If nobody gives it one, it is gone with its last descriptor.
    pub fn unnamed(&self, mode: u32) -> io::Result<File> {
        Ok(self.open(b"", libc::O_WRONLY | libc::O_TMPFILE, mode)?.into())
    }

    pub fn stat(&self, name: &[u8]) -> io::Result<Stat> {
        stat(self.as_raw_fd(), &one(name)?, 0)
    }

    pub fn mkdir(&self, name: &[u8], mode: u32) -> io::Result<()> {
        let name = one(name)?;
        // SAFETY: `name` ends with a zero byte.
        ret(unsafe { libc::mkdirat(self.as_raw_fd(), name.as_ptr(), mode as libc::mode_t) }.into()).map(drop)
    }

    /// Removes a file or link, or an empty folder.
    pub fn remove(&self, name: &[u8], folder: bool) -> io::Result<()> {
        let name = one(name)?;
        // SAFETY: `name` ends with a zero byte.
        ret(unsafe { libc::unlinkat(self.as_raw_fd(), name.as_ptr(), if folder { libc::AT_REMOVEDIR } else { 0 }) }.into()).map(drop)
    }

    /// Gives something another name, also in another folder. Never replaces anything.
    pub fn rename(&self, name: &[u8], to: &Dir, new: &[u8]) -> io::Result<()> {
        self.move_to(name, to, new, libc::RENAME_NOREPLACE)
    }

    /// Swaps two things in this folder in one step.
    pub fn swap(&self, a: &[u8], b: &[u8]) -> io::Result<()> {
        self.move_to(a, self, b, libc::RENAME_EXCHANGE)
    }

    fn move_to(&self, name: &[u8], to: &Dir, new: &[u8], flags: libc::c_uint) -> io::Result<()> {
        let (name, new) = (one(name)?, one(new)?);
        // SAFETY: both names end with a zero byte.
        let r = unsafe { libc::syscall(libc::SYS_renameat2, self.as_raw_fd(), name.as_ptr(), to.as_raw_fd(), new.as_ptr(), flags) };
        ret(r).map(drop)
    }

    /// Gives a file a second name, also in another folder of the same disk. Never replaces anything.
    pub fn link(&self, name: &[u8], to: &Dir, new: &[u8]) -> io::Result<()> {
        let (name, new) = (one(name)?, one(new)?);
        // SAFETY: both names end with a zero byte.
        ret(unsafe { libc::linkat(self.as_raw_fd(), name.as_ptr(), to.as_raw_fd(), new.as_ptr(), 0) }.into()).map(drop)
    }

    /// Gives a file from `unnamed` its name. Never replaces anything.
    pub fn name(&self, f: &File, name: &[u8]) -> io::Result<()> {
        let (from, name) = (text(format!("/proc/self/fd/{}", f.as_raw_fd()).as_bytes())?, one(name)?);
        // SAFETY: both names end with a zero byte.
        ret(unsafe { libc::linkat(libc::AT_FDCWD, from.as_ptr(), self.as_raw_fd(), name.as_ptr(), libc::AT_SYMLINK_FOLLOW) }.into()).map(drop)
    }

    /// The next portion of what is in the folder, `None` at the end. In the order of their numbers, so that a disk
    /// can read what it knows about them in one go. `buf` decides how large a portion is.
    pub fn next<'a>(&self, buf: &'a mut [u8]) -> io::Result<Option<Vec<Item<'a>>>> {
        // SAFETY: pointer and length describe `buf`.
        let n = ret(unsafe { libc::syscall(libc::SYS_getdents64, self.as_raw_fd(), buf.as_mut_ptr(), buf.len()) })? as usize;
        if n == 0 {
            return Ok(None);
        }
        Ok(Some(items(&buf[..n])))
    }

    /// Starts again with the first portion.
    pub fn rewind(&self) -> io::Result<()> {
        // SAFETY: no pointers.
        ret(unsafe { libc::lseek(self.as_raw_fd(), 0, libc::SEEK_SET) } as libc::c_long).map(drop)
    }

    /// Returns when the names in this folder are on the disk
    pub fn sync(&self) -> io::Result<()> {
        // SAFETY: no pointers.
        ret(unsafe { libc::fsync(self.as_raw_fd()) }.into()).map(drop)
    }

    /// Bytes that are free for everybody, and size of the disk
    pub fn space(&self) -> io::Result<(u64, u64)> {
        // SAFETY: all zero is a valid `statvfs`, and the pointer is to it.
        let s = unsafe {
            let mut s: libc::statvfs = std::mem::zeroed();
            ret(libc::fstatvfs(self.as_raw_fd(), &mut s).into())?;
            s
        };
        #[allow(clippy::unnecessary_cast)]
        let of = |n| n as u64 * s.f_frsize as u64;
        Ok((of(s.f_bavail), of(s.f_blocks)))
    }

    fn list(&self, name: &CStr) -> io::Result<Vec<u8>> {
        let mut v = vec![0u8; 4096];
        // SAFETY: `name` ends with a zero byte, pointer and length describe `v`.
        let r = ret(unsafe { libc::fgetxattr(self.as_raw_fd(), name.as_ptr(), v.as_mut_ptr().cast(), v.len()) } as libc::c_long);
        match r {
            Ok(n) => v.truncate(n as usize),
            Err(e) if matches!(e.raw_os_error(), Some(libc::ENODATA | libc::EOPNOTSUPP)) => v.clear(),
            Err(e) => return Err(e),
        }
        Ok(v)
    }

    /// Owner, group, mode and both access lists: who can do something here
    pub fn access(&self) -> io::Result<Access> {
        let s = stat_open(self)?;
        Ok(Access { uid: s.uid, gid: s.gid, mode: s.mode & 0o7777, lists: [self.list(LISTS[0])?, self.list(LISTS[1])?] })
    }

    /// Gives a folder that we have just made the mode and the access lists of another one.
    pub fn set_access(&self, a: &Access) -> io::Result<()> {
        for (name, l) in LISTS.iter().zip(&a.lists) {
            // SAFETY: `name` ends with a zero byte, pointer and length describe `l`.
            let r = ret(unsafe {
                if l.is_empty() {
                    // A new folder gets lists from the one it is in
                    libc::fremovexattr(self.as_raw_fd(), name.as_ptr())
                } else {
                    libc::fsetxattr(self.as_raw_fd(), name.as_ptr(), l.as_ptr().cast(), l.len(), 0)
                }
            }.into());
            match r {
                Err(e) if l.is_empty() && matches!(e.raw_os_error(), Some(libc::ENODATA | libc::EOPNOTSUPP)) => {}
                r => drop(r?),
            }
        }
        // SAFETY: no pointers.
        ret(unsafe { libc::fchmod(self.as_raw_fd(), a.mode as libc::mode_t) }.into()).map(drop)
    }

    /// Gives a folder the owner of another one. Only root can do this.
    pub fn give(&self, a: &Access) -> io::Result<()> {
        // SAFETY: no pointers.
        ret(unsafe { libc::fchown(self.as_raw_fd(), a.uid, a.gid) }.into()).map(drop)
    }
}

const LISTS: [&CStr; 2] = [c"system.posix_acl_access", c"system.posix_acl_default"];

#[derive(Debug, Clone, PartialEq)]
pub struct Access {
    pub uid: u32,
    pub gid: u32,
    pub mode: u32,
    lists: [Vec<u8>; 2],
}

impl Access {
    /// Nobody can do more here than there. In doubt no: lists have to be the same, and so has the owner
    pub fn within(&self, there: &Access) -> bool {
        (self.uid, self.gid, &self.lists) == (there.uid, there.gid, &there.lists) && self.mode & 0o777 & !there.mode == 0
    }
}

/// The marks that Windows has put on a file or folder of NTFS. Nothing on other file systems
pub fn windows_marks(f: &impl AsRawFd) -> Option<u32> {
    let mut b = [0u8; 4];
    // SAFETY: the name ends with a zero byte, pointer and length describe `b`.
    let n = unsafe { libc::fgetxattr(f.as_raw_fd(), c"system.ntfs_attrib".as_ptr(), b.as_mut_ptr().cast(), b.len()) };
    (n == 4).then(|| u32::from_ne_bytes(b))
}

/// Sends part of a file without copying it through our memory. Returns how much, 0 at the end of the file.
pub fn send_file(to: &impl AsRawFd, from: &File, at: &mut u64, most: u64) -> io::Result<u64> {
    let mut place = *at as libc::off_t;
    // SAFETY: the pointer is to `place`.
    let n = ret(unsafe { libc::sendfile(to.as_raw_fd(), from.as_raw_fd(), &mut place, most.min(1 << 20) as usize) } as libc::c_long)?;
    *at += n as u64;
    Ok(n as u64)
}

/// Connects to exactly this socket, and never to what a link with its name leads to
pub fn connect(path: &Path) -> io::Result<UnixStream> {
    let name = text(path.as_os_str().as_encoded_bytes())?;
    // Not with the standard library: with musl, its mask takes O_PATH away.
    // SAFETY: `name` ends with a zero byte, and nobody else has the new descriptor.
    let f = unsafe { OwnedFd::from_raw_fd(ret(libc::open(name.as_ptr(), libc::O_PATH | libc::O_NOFOLLOW | libc::O_CLOEXEC).into())? as RawFd) };
    if stat_open(&f)?.mode & 0o170_000 != 0o140_000 {
        return Err(io::ErrorKind::InvalidInput.into());
    }
    UnixStream::connect(format!("/proc/self/fd/{}", f.as_raw_fd()))
}

/// Whether somebody has this file open for writing. The kernel only gives a lease for reading if nobody has. Works for the owner of
/// the file and for root
pub fn is_written(f: &File) -> io::Result<bool> {
    // SAFETY: no pointers. The signal comes if somebody wants to write in this short moment, and would end us.
    let lease = |kind: libc::c_int| unsafe {
        libc::signal(libc::SIGIO, libc::SIG_IGN);
        ret(libc::fcntl(f.as_raw_fd(), libc::F_SETLEASE, kind).into())
    };
    match lease(libc::F_RDLCK as libc::c_int) {
        Ok(_) => lease(libc::F_UNLCK as libc::c_int).map(|_| false),
        Err(e) if e.raw_os_error() == Some(libc::EAGAIN) => Ok(true),
        Err(e) => Err(e),
    }
}

/// Everything on this disk is written. An error if anything, whoever wrote it, was lost since `f` was opened: the kernel remembers that
/// for each open file by itself, so nobody else can have heard of it in our place
pub fn sync_disk(f: &File) -> io::Result<()> {
    // SAFETY: no pointers.
    ret(unsafe { libc::syncfs(f.as_raw_fd()) }.into()).map(drop)
}

/// Whoever reads this file next gets what is on the disk, and not what is still in memory. Only for what is written already
pub fn forget(f: &File) {
    // SAFETY: no pointers.
    unsafe { libc::posix_fadvise(f.as_raw_fd(), 0, 0, libc::POSIX_FADV_DONTNEED) };
}

/// Says that this thread will read a file from here to its end, so the disk can read further ahead.
pub fn reads_on(f: &File) {
    // SAFETY: no pointers.
    unsafe { libc::posix_fadvise(f.as_raw_fd(), 0, 0, libc::POSIX_FADV_SEQUENTIAL) };
}

/// Work of this thread that nobody has to wait for: programs and file sharing go first, on the processor and on the
/// disk. Going back needs the limit that `become_user` sets.
pub fn step_back(on: bool) {
    const THIS_THREAD: libc::c_int = 1;
    let class = if on { 3 } else { 0 };
    // SAFETY: no pointers.
    unsafe {
        libc::setpriority(libc::PRIO_PROCESS as _, 0, if on { 19 } else { 0 });
        libc::syscall(libc::SYS_ioprio_set, THIS_THREAD, 0, class << 13);
    }
}

/// Room for the head and one descriptor
type Extra = [u64; 3];

/// Sends bytes, together with an open file.
pub fn send_with(s: &UnixStream, data: &[u8], file: &impl AsRawFd) -> io::Result<usize> {
    let mut part = libc::iovec { iov_base: data.as_ptr() as *mut _, iov_len: data.len() };
    let mut extra: Extra = [0; 3];
    // SAFETY: all zero is a valid `msghdr`. `extra` is aligned and large enough for one descriptor on every platform,
    // so the first head lies in it, and everything it points to lives until the call is over.
    unsafe {
        let mut m: libc::msghdr = std::mem::zeroed();
        m.msg_iov = &mut part;
        m.msg_iovlen = 1;
        m.msg_control = extra.as_mut_ptr().cast();
        m.msg_controllen = libc::CMSG_SPACE(4) as _;
        let c = libc::CMSG_FIRSTHDR(&m);
        (*c).cmsg_level = libc::SOL_SOCKET;
        (*c).cmsg_type = libc::SCM_RIGHTS;
        (*c).cmsg_len = libc::CMSG_LEN(4) as _;
        libc::CMSG_DATA(c).cast::<RawFd>().write_unaligned(file.as_raw_fd());
        ret(libc::sendmsg(s.as_raw_fd(), &m, libc::MSG_NOSIGNAL) as libc::c_long).map(|n| n as usize)
    }
}

/// Receives bytes, and the file that came with them.
pub fn receive(s: &UnixStream, buf: &mut [u8]) -> io::Result<(usize, Option<File>)> {
    let mut part = libc::iovec { iov_base: buf.as_mut_ptr().cast(), iov_len: buf.len() };
    let mut extra: Extra = [0; 3];
    // SAFETY: as above. The kernel says in `cmsg_len` how many descriptors it has written. All of them are ours now.
    unsafe {
        let mut m: libc::msghdr = std::mem::zeroed();
        m.msg_iov = &mut part;
        m.msg_iovlen = 1;
        m.msg_control = extra.as_mut_ptr().cast();
        m.msg_controllen = libc::CMSG_SPACE(4) as _;
        let n = ret(libc::recvmsg(s.as_raw_fd(), &mut m, libc::MSG_CMSG_CLOEXEC) as libc::c_long)?;
        let mut file = None;
        let c = libc::CMSG_FIRSTHDR(&m);
        if !c.is_null() && (*c).cmsg_level == libc::SOL_SOCKET && (*c).cmsg_type == libc::SCM_RIGHTS {
            let count = ((*c).cmsg_len as usize - libc::CMSG_LEN(0) as usize) / 4;
            for i in 0..count {
                let fd = libc::CMSG_DATA(c).cast::<RawFd>().add(i).read_unaligned();
                // More than one closes the ones before
                file = Some(File::from(OwnedFd::from_raw_fd(fd)));
            }
        }
        Ok((n as usize, file))
    }
}

/// The other side has said that it will not ask for anything more, or is gone.
pub fn is_over(s: &UnixStream) -> bool {
    let mut b = [0u8];
    // SAFETY: pointer and length describe `b`.
    unsafe { libc::recv(s.as_raw_fd(), b.as_mut_ptr().cast(), 1, libc::MSG_PEEK | libc::MSG_DONTWAIT) == 0 }
}

/// Waits until somebody connects. False: nobody did
pub fn somebody_comes(l: &impl AsRawFd, limit: std::time::Duration) -> bool {
    let mut p = libc::pollfd { fd: l.as_raw_fd(), events: libc::POLLIN, revents: 0 };
    // SAFETY: one valid pollfd.
    unsafe { libc::poll(&mut p, 1, limit.as_millis() as libc::c_int) > 0 }
}

/// Whoever reads what this program prints hears that it was all
pub fn close_the_output(null: &File) {
    // SAFETY: both descriptors are open.
    unsafe { libc::dup2(null.as_raw_fd(), 1) };
}

/// Ends a program that was started in a process group of its own, and everything that it has started
pub fn kill_group(leader: u32) {
    // 0 would mean ourselves, and 1 everybody
    if leader > 1 {
        // SAFETY: no pointers.
        unsafe { libc::kill(-(leader as libc::pid_t), libc::SIGKILL) };
    }
}

/// Something has arrived, or the other side is gone
pub fn has_news(s: &UnixStream) -> bool {
    let mut b = [0u8];
    // SAFETY: pointer and length describe `b`.
    unsafe { libc::recv(s.as_raw_fd(), b.as_mut_ptr().cast(), 1, libc::MSG_PEEK | libc::MSG_DONTWAIT) >= 0 }
}

/// The user at the other end of a connection
pub fn peer(s: &UnixStream) -> Option<u32> {
    let mut p = libc::ucred { pid: 0, uid: u32::MAX, gid: u32::MAX };
    let mut len = std::mem::size_of_val(&p) as libc::socklen_t;
    // SAFETY: pointer and length describe `p`.
    let r = unsafe {
        let ptr = std::ptr::addr_of_mut!(p).cast();
        libc::getsockopt(s.as_raw_fd(), libc::SOL_SOCKET, libc::SO_PEERCRED, ptr, &mut len)
    };
    (r == 0).then_some(p.uid)
}

pub fn my_uid() -> u32 {
    // SAFETY: no preconditions.
    unsafe { libc::getuid() }
}

/// `name:x:ID:...` in passwd or group
pub fn id(root: &Path, file: &str, name: &str) -> Option<u32> {
    let t = read_small(&root.join(file), 256 * 1024).ok()?;
    let id = t.lines().find_map(|l| {
        let mut f = l.split(':');
        (f.next() == Some(name)).then(|| f.nth(1)?.parse().ok())?
    });
    id
}

/// Limits for a process that serves requests. `None`: as it was
#[derive(Default)]
pub struct Limits {
    pub files: Option<u32>,
    pub memory: Option<u32>,
}

/// Started as root to open a port or a socket: becomes another user, for good. `also` is a group that it gets as well,
/// if the system has it. Not started as root, only the limits are set.
pub fn become_user(root: &Path, user: &str, also: &str, limits: &Limits) -> Result<(), String> {
    become_number(user, number(root, user), id(root, "etc/group", also).filter(|g| *g != 0), limits)
}

type Numbers = (Option<u32>, Option<u32>);

fn number(root: &Path, user: &str) -> Numbers {
    (id(root, "etc/passwd", user), id(root, "etc/group", user))
}

fn become_number(user: &str, ids: Numbers, more: Option<u32>, limits: &Limits) -> Result<(), String> {
    let fail = |what: &str| format!("{what}: {}", io::Error::last_os_error());
    let set = |what, most: Option<u32>| {
        if let Some(n) = most {
            let l = libc::rlimit { rlim_cur: n.into(), rlim_max: n.into() };
            // SAFETY: the pointer is to `l`.
            unsafe { libc::setrlimit(what, &l) };
        }
    };
    // No memory dumps, they could contain a password
    set(libc::RLIMIT_CORE, Some(0));
    // A thread that has stepped back may come back to normal, but not further
    set(libc::RLIMIT_NICE, Some(20));
    set(libc::RLIMIT_NOFILE, limits.files);
    set(libc::RLIMIT_AS, limits.memory);
    // SAFETY: plain system calls without pointers, except for the valid one to `groups`.
    unsafe {
        libc::prctl(libc::PR_SET_NO_NEW_PRIVS, 1, 0, 0, 0);
        if libc::getuid() != 0 {
            return Ok(());
        }
        let (Some(uid @ 1..), Some(gid @ 1..)) = ids else {
            return Err(format!("the user `{user}` is missing, not running as root"));
        };
        let groups = [gid, more.unwrap_or(gid)];
        if libc::setgroups(2, groups.as_ptr()) != 0 || libc::setgid(gid) != 0 || libc::setuid(uid) != 0 {
            return Err(fail(&format!("cannot become `{user}`")));
        }
        // If this works, something above did not
        if libc::setuid(0) == 0 || libc::getuid() == 0 {
            return Err("still has the rights of root".into());
        }
    }
    Ok(())
}

/// Calls that a program for files never needs. Who takes it over cannot start another program, reach the network or look
/// into other processes, and has less of the kernel to attack
const REFUSED: [libc::c_long; 22] = [
    libc::SYS_execve, libc::SYS_execveat, libc::SYS_socket, libc::SYS_connect, libc::SYS_ptrace, libc::SYS_process_vm_readv,
    libc::SYS_process_vm_writev, libc::SYS_pidfd_open, libc::SYS_pidfd_getfd, libc::SYS_mount, libc::SYS_umount2, libc::SYS_fsopen,
    libc::SYS_chroot, libc::SYS_unshare, libc::SYS_bpf, libc::SYS_perf_event_open, libc::SYS_userfaultfd, libc::SYS_io_uring_setup,
    libc::SYS_keyctl, libc::SYS_add_key, libc::SYS_init_module, libc::SYS_finit_module,
];

/// The only calls of the process that writes who has deleted something: talk to the file helper, attributes of files, memory, the end
const MARKS_ONLY: [libc::c_long; 26] = [
    libc::SYS_recvmsg, libc::SYS_recvfrom, libc::SYS_read, libc::SYS_write, libc::SYS_sendto, libc::SYS_close, libc::SYS_lgetxattr,
    libc::SYS_lsetxattr, libc::SYS_lremovexattr, libc::SYS_brk, libc::SYS_munmap, libc::SYS_mremap, libc::SYS_mprotect, libc::SYS_madvise,
    #[cfg(target_arch = "arm")]
    libc::SYS_mmap2,
    #[cfg(not(target_arch = "arm"))]
    libc::SYS_mmap,
    libc::SYS_futex, libc::SYS_rt_sigreturn, libc::SYS_rt_sigaction, libc::SYS_rt_sigprocmask, libc::SYS_sigaltstack, libc::SYS_restart_syscall,
    libc::SYS_clock_gettime, libc::SYS_fcntl, libc::SYS_exit, libc::SYS_exit_group, libc::SYS_gettid,
];

/// Becomes a user like `become_user`, but keeps one right of root, and can do nothing with it but write attributes.
pub fn become_user_who_marks(root: &Path, user: &str, also: &str) -> Result<(), String> {
    const CAP_SYS_ADMIN: u32 = 21;
    // SAFETY: no preconditions.
    unsafe { libc::prctl(libc::PR_SET_KEEPCAPS, 1, 0, 0, 0) };
    become_user(root, user, also, &Limits { files: Some(16), memory: None })?;
    // Version 3 has two halves: effective, permitted, inherited, each for 32 rights
    let head = [0x2008_0522u32, 0];
    let mine = [1 << CAP_SYS_ADMIN, 1 << CAP_SYS_ADMIN, 0u32, 0, 0, 0];
    // SAFETY: both pointers are to what this version of the call expects.
    if unsafe { libc::syscall(libc::SYS_capset, head.as_ptr(), mine.as_ptr()) } != 0 {
        return Err(format!("cannot keep the right to write attributes: {}", io::Error::last_os_error()));
    }
    // Without this it would be a program with nearly all rights of root
    filter(&MARKS_ONLY, false, false).map_err(|e| format!("no seccomp: {e}"))
}

/// For the program that shows what is on a USB stick: from here on it sees nothing but what is in `place`, is this user, and keeps one right of
/// root, to read what belongs to other accounts there. Returns the open folder `place`. Not started as root, only the limits are set
pub fn become_user_on_a_stick(root: &Path, user: &str, place: &Path, limits: &Limits) -> Result<Dir, String> {
    const CAP_DAC_READ_SEARCH: u32 = 2;
    let fail = |what: &str| format!("{what}: {}", io::Error::last_os_error());
    let top = Dir::top(place).map_err(|e| format!("cannot open the stick: {e}"))?;
    let ids = number(root, user);
    let was_root = my_uid() == 0;
    if was_root {
        // SAFETY: plain system calls, both texts end with a zero byte.
        let shut = unsafe { libc::prctl(libc::PR_SET_KEEPCAPS, 1, 0, 0, 0) == 0 && libc::fchdir(top.as_raw_fd()) == 0 && libc::chroot(c".".as_ptr()) == 0 && libc::chdir(c"/".as_ptr()) == 0 };
        if !shut {
            return Err(fail("cannot shut itself in"));
        }
    }
    become_number(user, ids, None, limits)?;
    if was_root {
        let head = [0x2008_0522u32, 0];
        let mine = [1 << CAP_DAC_READ_SEARCH, 1 << CAP_DAC_READ_SEARCH, 0u32, 0, 0, 0];
        // SAFETY: both pointers are to what this version of the call expects.
        if unsafe { libc::syscall(libc::SYS_capset, head.as_ptr(), mine.as_ptr()) } != 0 {
            return Err(fail("cannot keep the right to read"));
        }
    }
    Ok(top)
}

/// From here on the kernel refuses these calls, for this program and all of its threads.
pub fn refuse_the_rest() -> io::Result<()> {
    filter(&REFUSED, true, false)
}

/// The same for the program of a USB stick. Its one right would also open files by their number, wherever they are
pub fn refuse_the_rest_on_a_stick() -> io::Result<()> {
    filter(&[&REFUSED[..], &[libc::SYS_open_by_handle_at, libc::SYS_name_to_handle_at, libc::SYS_setns, libc::SYS_kill]].concat(), true, false)
}

/// `refuse`: these calls and no others. Else only these. `network`, together with `refuse`: only sockets of the usual kinds, nothing that
/// speaks with the kernel or below IP
fn filter(calls: &[libc::c_long], refuse: bool, network: bool) -> io::Result<()> {
    let step = |code: u32, jt: u8, k: u32| libc::sock_filter { code: code as u16, jt, jf: 0, k };
    // Reads the number of the call and compares it with one after the other. The last two lines are the answers
    let mut p = vec![step(libc::BPF_LD | libc::BPF_W | libc::BPF_ABS, 0, 0)];
    // With `network`, six more lines at the end look at what kind of socket it is: jump over them, or go on
    for (i, n) in calls.iter().enumerate() {
        p.push(step(libc::BPF_JMP | libc::BPF_JEQ | libc::BPF_K, (calls.len() - i + if network { 6 } else { 0 }) as u8, *n as u32));
    }
    if network {
        let not = |k: u32, jt: u8, jf: u8| libc::sock_filter { code: (libc::BPF_JMP | libc::BPF_JEQ | libc::BPF_K) as u16, jt, jf, k };
        p.push(not(libc::SYS_socket as u32, 0, 5));
        // The low half of the first argument. All our processors keep it in front
        p.push(step(libc::BPF_LD | libc::BPF_W | libc::BPF_ABS, 0, 16));
        p.push(not(libc::AF_INET as u32, 3, 0));
        p.push(not(libc::AF_UNIX as u32, 2, 0));
        p.push(not(libc::AF_INET6 as u32, 1, 0));
        p.push(step(libc::BPF_RET | libc::BPF_K, 0, libc::SECCOMP_RET_ERRNO | libc::EAFNOSUPPORT as u32));
    }
    let (yes, no) = (libc::SECCOMP_RET_ALLOW, libc::SECCOMP_RET_ERRNO | libc::EPERM as u32);
    p.push(step(libc::BPF_RET | libc::BPF_K, 0, if refuse { yes } else { no }));
    p.push(step(libc::BPF_RET | libc::BPF_K, 0, if refuse { no } else { yes }));
    obey(&mut p)
}

fn obey(p: &mut [libc::sock_filter]) -> io::Result<()> {
    let all = libc::sock_fprog { len: p.len() as u16, filter: p.as_mut_ptr() };
    // SAFETY: `all` describes `p`, and the kernel makes a copy of both.
    ret(unsafe { libc::prctl(libc::PR_SET_SECCOMP, libc::SECCOMP_MODE_FILTER as libc::c_ulong, &all, 0, 0) }.into()).map(drop)
}

/// RLIMIT_DATA does not count what two programs could share, so there is none of it. What the kernel keeps for connections is not counted either
fn only_own_memory() -> io::Result<()> {
    #[cfg(target_arch = "arm")]
    let mmap = libc::SYS_mmap2;
    #[cfg(not(target_arch = "arm"))]
    let mmap = libc::SYS_mmap;
    let step = |code: u32, jt: u8, jf: u8, k: u32| libc::sock_filter { code: code as u16, jt, jf, k };
    obey(&mut [
        step(libc::BPF_LD | libc::BPF_W | libc::BPF_ABS, 0, 0, 0),
        step(libc::BPF_JMP | libc::BPF_JEQ | libc::BPF_K, 4, 0, libc::SYS_memfd_create as u32),
        step(libc::BPF_JMP | libc::BPF_JEQ | libc::BPF_K, 0, 2, mmap as u32),
        // The low half of the fourth argument
        step(libc::BPF_LD | libc::BPF_W | libc::BPF_ABS, 0, 0, 40),
        step(libc::BPF_JMP | libc::BPF_JSET | libc::BPF_K, 1, 0, libc::MAP_SHARED as u32),
        step(libc::BPF_RET | libc::BPF_K, 0, 0, libc::SECCOMP_RET_ALLOW),
        step(libc::BPF_RET | libc::BPF_K, 0, 0, libc::SECCOMP_RET_ERRNO | libc::EPERM as u32),
    ])
}

/// How much memory of its own a program may take. If it wants more, it ends, and nothing else on the NAS has to. What the kernel keeps for its
/// connections comes on top: if that gets too much, the program is the first that the kernel ends, see `oom_score_adj`
#[derive(Clone, Copy)]
pub enum Memory {
    /// Bytes of addresses
    Addresses(u32),
    /// Bytes that it can write to. For a program in Go: that takes half a gigabyte of addresses when it starts, and never uses most of them
    Writable(u32),
}

/// Everything that a foreign program gets to see and may do. For Transmission and Tailscale, which speak with strangers
pub struct World<'a> {
    /// For the log
    pub name: &'a str,
    /// The folder that becomes `/`
    pub root: std::path::PathBuf,
    pub uid: u32,
    pub gid: u32,
    /// From 0 to 19: how much it steps back behind everything else
    pub nice: u8,
    pub files: u32,
    pub threads: u32,
    pub memory: Memory,
    /// It ends at the same moment as the program that has started this process, whatever that one dies of
    pub with_parent: bool,
    /// Files in this world that it writes itself before it becomes the program, with the rights of the program
    pub own: &'a [(&'a str, &'a str)],
}

/// The calls that it never needs. Starting programs is not among them, because it is one that has to be started, but in its
/// world there is no other
const REFUSED_WORLD: [libc::c_long; 24] = [
    libc::SYS_ptrace, libc::SYS_process_vm_readv, libc::SYS_process_vm_writev, libc::SYS_pidfd_open, libc::SYS_pidfd_getfd,
    libc::SYS_mount, libc::SYS_umount2, libc::SYS_fsopen, libc::SYS_move_mount, libc::SYS_open_tree, libc::SYS_chroot, libc::SYS_unshare,
    libc::SYS_setns, libc::SYS_bpf, libc::SYS_perf_event_open, libc::SYS_userfaultfd, libc::SYS_io_uring_setup, libc::SYS_keyctl,
    libc::SYS_add_key, libc::SYS_request_key, libc::SYS_init_module, libc::SYS_finit_module, libc::SYS_kexec_load, libc::SYS_personality,
];

impl World<'_> {
    /// This process becomes the program. Only returns if something does not work, and then nothing has started
    pub fn become_program(&self, program: &CStr, args: &[&CStr], vars: &[&CStr]) -> io::Error {
        match self.go(program, args, vars) {
            Err(e) => e,
            Ok(()) => io::ErrorKind::Other.into(),
        }
    }

    fn go(&self, program: &CStr, args: &[&CStr], vars: &[&CStr]) -> io::Result<()> {
        let c = |r: libc::c_int| ret(r.into()).map(drop);
        // SAFETY: no pointers.
        let parent = unsafe { libc::getppid() };
        step_back(true);
        // SAFETY: no pointers.
        c(unsafe { libc::setpriority(libc::PRIO_PROCESS as _, 0, self.nice.into()) })?;
        let root = text(self.root.as_os_str().as_encoded_bytes())?;
        let limit = |what, n: u32| {
            let l = libc::rlimit { rlim_cur: n.into(), rlim_max: n.into() };
            // SAFETY: the pointer is to `l`.
            c(unsafe { libc::setrlimit(what, &l) })
        };
        limit(libc::RLIMIT_CORE, 0)?;
        limit(libc::RLIMIT_NOFILE, self.files)?;
        match self.memory {
            Memory::Addresses(n) => limit(libc::RLIMIT_AS, n)?,
            Memory::Writable(n) => limit(libc::RLIMIT_DATA, n)?,
        }
        let groups = [self.gid];
        // SAFETY: all texts end with a zero byte, `groups` has one entry.
        unsafe {
            c(libc::chroot(root.as_ptr()))?;
            c(libc::chdir(c"/".as_ptr()))?;
            c(libc::setgroups(1, groups.as_ptr()))?;
            c(libc::setgid(self.gid))?;
            c(libc::setuid(self.uid))?;
            if libc::setuid(0) == 0 || libc::getuid() == 0 {
                return Err(io::Error::other("still has the rights of root"));
            }
            libc::umask(0o022);
            c(libc::prctl(libc::PR_SET_NO_NEW_PRIVS, 1, 0, 0, 0))?;
            // Another user makes the kernel forget this, so not earlier
            if self.with_parent {
                c(libc::prctl(libc::PR_SET_PDEATHSIG, libc::SIGKILL as libc::c_ulong, 0, 0, 0))?;
                if libc::getppid() != parent {
                    return Err(io::Error::other("whoever has started it is gone"));
                }
            }
        }
        for (path, text) in self.own {
            match std::fs::remove_file(path) {
                Err(e) if e.kind() != io::ErrorKind::NotFound => return Err(e),
                _ => {}
            }
            let mut f = std::fs::OpenOptions::new();
            std::os::unix::fs::OpenOptionsExt::mode(f.write(true).create_new(true), 0o600);
            io::Write::write_all(&mut f.open(path)?, text.as_bytes())?;
        }
        limit(libc::RLIMIT_NPROC, self.threads)?;
        // Without it, this is the only barrier that is missing. The emulator for single programs has none
        let own = if matches!(self.memory, Memory::Writable(_)) { only_own_memory() } else { Ok(()) };
        for r in [own, filter(&REFUSED_WORLD, true, true)] {
            if let Err(e) = r {
                crate::log!("{}: runs without seccomp: {e}", self.name);
            }
        }
        let list = |l: &[&CStr]| l.iter().map(|a| a.as_ptr()).chain(std::iter::once(std::ptr::null())).collect::<Vec<_>>();
        let (args, vars) = (list(args), list(vars));
        // SAFETY: both lists end with a null pointer, and their texts live longer than this call.
        c(unsafe { libc::execve(program.as_ptr(), args.as_ptr(), vars.as_ptr()) })
    }
}

/// Before this process becomes a program that gets two open files: what it has as 1 and 0 becomes 3 and 4. 0 and 1 lead nowhere then, 2 stays,
/// and everything else is closed
pub fn hand_over_as_3_and_4() -> io::Result<()> {
    let c = |r: libc::c_int| ret(r.into()).map(drop);
    // SAFETY: the text ends with a zero byte. Nobody else in this process has these descriptors.
    unsafe {
        let high = |fd| ret(libc::fcntl(fd, libc::F_DUPFD_CLOEXEC, 10).into()).map(|n| n as libc::c_int);
        let (one, two) = (high(1)?, high(0)?);
        let none = high(ret(libc::open(c"/dev/null".as_ptr(), libc::O_RDWR | libc::O_CLOEXEC).into())? as libc::c_int)?;
        for (from, to) in [(none, 0), (none, 1), (one, 3), (two, 4)] {
            c(libc::dup2(from, to))?;
        }
        // All of them would be closed by the start of the program as well, see `O_CLOEXEC`. Only an old kernel does not know this
        libc::syscall(libc::SYS_close_range, 5 as libc::c_uint, libc::c_uint::MAX, 0 as libc::c_uint);
    }
    Ok(())
}

/// Files get exactly the mode that is asked for, however the process was started.
pub fn no_umask() {
    // SAFETY: no preconditions.
    unsafe { libc::umask(0) };
}

pub fn only_for_us() {
    // SAFETY: no preconditions.
    unsafe { libc::umask(0o077) };
}

/// Reads exactly one byte
pub fn one_byte(r: &mut impl Read) -> io::Result<u8> {
    let mut b = [0];
    r.read_exact(&mut b)?;
    Ok(b[0])
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::fs;
    use std::io::Write;
    use std::os::unix::fs::{symlink, PermissionsExt};
    use std::path::PathBuf;

    struct Temp(PathBuf);

    impl Temp {
        fn new(name: &str) -> Temp {
            let p = std::env::temp_dir().join(format!("feather-kernel-{name}-{}", std::process::id()));
            let _ = fs::remove_dir_all(&p);
            fs::create_dir_all(&p).unwrap();
            Temp(p)
        }
    }

    impl Drop for Temp {
        fn drop(&mut self) {
            let _ = fs::remove_dir_all(&self.0);
        }
    }

    #[test]
    fn names_in_a_folder() {
        let one = |number: u64, kind: u8, name: &[u8]| {
            let len = (19 + name.len() + 1).next_multiple_of(8);
            let mut b = [&number.to_ne_bytes()[..], &[0; 8], &(len as u16).to_ne_bytes(), &[kind], name].concat();
            b.resize(len, 0);
            b
        };
        let long = "\u{5199}".repeat(255);
        let all = [one(9, 4, b"."), one(8, 4, b".."), one(7, 8, b"b"), one(3, 4, b"\0hidden"), one(2, 8, long.as_bytes()), one(1, 4, b"")].concat();
        assert_eq!(items(&all), [(2, 8, long.as_bytes()), (7, 8, &b"b"[..])], "a folder without a name would be the folder itself, again and again");
        assert!(items(&all[..20]).is_empty() && items(&[]).is_empty());
    }

    #[test]
    fn connects_to_a_socket_only() {
        let t = Temp::new("connect");
        let _s = std::os::unix::net::UnixListener::bind(t.0.join("s")).unwrap();
        connect(&t.0.join("s")).unwrap();
        symlink(t.0.join("s"), t.0.join("link")).unwrap();
        fs::write(t.0.join("file"), "x").unwrap();
        for n in ["link", "file", "nothing"] {
            assert!(connect(&t.0.join(n)).is_err(), "{n}");
        }
    }

    #[test]
    fn open_for_writing() {
        let t = Temp::new("written");
        fs::write(t.0.join("f"), "x").unwrap();
        let f = File::open(t.0.join("f")).unwrap();
        assert!(!is_written(&f).unwrap());
        let w = fs::OpenOptions::new().append(true).open(t.0.join("f")).unwrap();
        assert!(is_written(&f).unwrap());
        drop(w);
        assert!(!is_written(&f).unwrap());
    }

    #[test]
    fn times_after_2038() {
        let t = Temp::new("times");
        let (p, link) = (t.0.join("f"), t.0.join("link"));
        fs::write(&p, "x").unwrap();
        symlink("f", &link).unwrap();
        let before = stat_path(&link).unwrap();
        set_time(&File::open(&p).unwrap(), (2_190_542_400, 7)).unwrap();
        assert_eq!(stat_path(&p).unwrap().time, (2_190_542_400, 7));
        assert_eq!(stat_path(&link).unwrap(), before, "a link was followed");
        set_time(&File::open(&t.0).unwrap(), (1_000_000_000, 0)).unwrap();
        assert_eq!(stat_path(&t.0.join(".")).unwrap().time, (1_000_000_000, 0), "a folder");
    }

    #[test]
    fn nothing_leads_out() {
        let t = Temp::new("out");
        fs::create_dir_all(t.0.join("share/a/b")).unwrap();
        fs::write(t.0.join("secret"), "x").unwrap();
        fs::write(t.0.join("share/a/file"), "x").unwrap();
        symlink("..", t.0.join("share/up")).unwrap();
        symlink("/etc", t.0.join("share/etc")).unwrap();
        symlink("file", t.0.join("share/a/link")).unwrap();
        let top = Dir::top(&t.0.join("share")).unwrap();
        assert!(top.dir(b"").is_ok() && top.dir(b"a/b").is_ok() && top.file(b"a/file").is_ok());
        for p in [&b".."[..], b"a/../..", b"/", b"/etc", b"up", b"up/secret", b"etc", b"etc/passwd", b"a/b/../../../secret"] {
            assert!(top.dir(p).is_err() && top.file(p).is_err(), "{:?}", String::from_utf8_lossy(p));
        }
        assert!(top.file(b"a/link").is_err(), "not even inside the share");
        assert!(top.file(b"/proc/self/exe").is_err());
        for n in [&b".."[..], b"a/file", b"", b".", b"a\0"] {
            assert!(top.stat(n).is_err() && top.mkdir(n, 0o775).is_err() && top.remove(n, true).is_err());
            assert!(top.rename(b"a", &top, n).is_err() && top.rename(n, &top, b"x").is_err() && top.swap(b"a", n).is_err());
        }
        assert!(!top.stat(b"up").unwrap().is_dir(), "a link is a link");
        assert!(Dir::top(&t.0.join("share/up")).is_err());
    }

    #[test]
    fn files_get_their_name_when_they_are_complete() {
        let t = Temp::new("name");
        let d = Dir::top(&t.0).unwrap();
        no_umask();
        let mut f = d.unnamed(0o664).unwrap();
        f.write_all(b"abc").unwrap();
        assert_eq!(fs::read_dir(&t.0).unwrap().count(), 0);
        assert_eq!(stat_open(&f).unwrap().links, 0);
        d.name(&f, b"x\xff").unwrap();
        assert_eq!(d.name(&f, b"x\xff").unwrap_err().kind(), io::ErrorKind::AlreadyExists);
        let s = d.stat(b"x\xff").unwrap();
        assert_eq!((s.size, s.mode & 0o7777, s.links, s.is_file()), (3, 0o664, 1, true));
        let mut f = d.unnamed(0o664).unwrap();
        f.write_all(b"other").unwrap();
        d.name(&f, b"y").unwrap();
        d.swap(b"x\xff", b"y").unwrap();
        assert_eq!((d.stat(b"y").unwrap().size, d.stat(b"x\xff").unwrap().size), (3, 5));
        assert_ne!(d.stat(b"y").unwrap().mark(), s.mark().iter().map(|b| b ^ 1).collect::<Vec<_>>());
        assert_eq!(d.stat(b"y").unwrap().mark(), s.mark());
        // The number is in the upper half, and without a time of birth it is nothing at all
        assert_eq!(s.id() >> 32, s.ino & 0xffff_ffff);
        assert_ne!(Stat { born: (s.born.0, s.born.1 ^ 1), ..s }.id(), s.id());
        assert_eq!(Stat { born: (0, 0), ..s }.id(), 0);
        // Without a time of birth the number still counts, or two files of the same size and time would look alike
        let unknown = Stat { born: (0, 0), ..s };
        assert_ne!(Stat { ino: s.ino + 1, ..unknown }.mark(), unknown.mark());
        d.mkdir(b"dir", 0o775).unwrap();
        assert_eq!(d.rename(b"y", &d, b"dir").unwrap_err().kind(), io::ErrorKind::AlreadyExists);
        assert_eq!(d.rename(b"y", &d, b"x\xff").unwrap_err().kind(), io::ErrorKind::AlreadyExists);
        d.rename(b"y", &d.dir(b"dir").unwrap(), b"z").unwrap();
        assert!(d.remove(b"dir", true).is_err(), "not empty");
        assert!(d.space().unwrap().1 > 0);
    }

    #[test]
    fn reads_a_folder_in_portions() {
        let t = Temp::new("list");
        for i in 0..3000 {
            fs::write(t.0.join(format!("file number {i}")), "").unwrap();
        }
        fs::create_dir(t.0.join("sub")).unwrap();
        let d = Dir::top(&t.0).unwrap();
        let mut buf = vec![0; 8192];
        for _ in 0..2 {
            let (mut all, mut portions, mut dirs) = (std::collections::BTreeSet::new(), 0, 0);
            while let Some(v) = d.next(&mut buf).unwrap() {
                portions += 1;
                assert!(v.windows(2).all(|w| w[0].0 <= w[1].0));
                dirs += v.iter().filter(|i| i.1 == libc::DT_DIR).count();
                all.extend(v.iter().map(|i| i.2.to_vec()));
            }
            assert_eq!((all.len(), dirs, portions > 5), (3001, 1, true));
            d.rewind().unwrap();
        }
    }

    #[test]
    fn hands_over_an_open_file() {
        let t = Temp::new("fd");
        fs::write(t.0.join("x"), "content").unwrap();
        let (a, b) = UnixStream::pair().unwrap();
        (&a).write_all(b"before").unwrap();
        assert_eq!(send_with(&a, b"with", &File::open(t.0.join("x")).unwrap()).unwrap(), 4);
        (&a).write_all(b"after").unwrap();
        drop(a);
        let (mut got, mut files, mut buf) = (vec![], 0, [0; 64]);
        loop {
            let (n, f) = receive(&b, &mut buf).unwrap();
            if let Some(mut f) = f {
                let mut s = String::new();
                f.read_to_string(&mut s).unwrap();
                assert_eq!(s, "content");
                files += 1;
            }
            if n == 0 {
                break;
            }
            got.extend(&buf[..n]);
        }
        assert_eq!((got, files), (b"beforewithafter".to_vec(), 1));
        assert_eq!(peer(&b), Some(my_uid()));
    }

    #[test]
    fn sends_a_file_in_parts() {
        let t = Temp::new("send");
        let data: Vec<u8> = (0..100_000u32).flat_map(|i| i.to_le_bytes()).collect();
        fs::write(t.0.join("x"), &data).unwrap();
        let (a, mut b) = UnixStream::pair().unwrap();
        let reader = std::thread::spawn(move || {
            let mut v = vec![];
            b.read_to_end(&mut v).unwrap();
            v
        });
        let f = File::open(t.0.join("x")).unwrap();
        let mut at = 5;
        while send_file(&a, &f, &mut at, 300_000).unwrap() > 0 {}
        assert_eq!(at, 400_000);
        drop(a);
        assert_eq!(reader.join().unwrap(), &data[5..]);
    }

    /// In a process of its own, because nothing can take this back
    #[test]
    fn the_kernel_refuses_the_rest() {
        let mut status = 0;
        // SAFETY: the child only makes system calls and ends. It has no other threads.
        unsafe {
            let pid = libc::fork();
            if pid == 0 {
                libc::prctl(libc::PR_SET_NO_NEW_PRIVS, 1, 0, 0, 0);
                if refuse_the_rest().is_err() {
                    libc::_exit(3);
                }
                let refused = |r: i64| r == -1 && io::Error::last_os_error().raw_os_error() == Some(libc::EPERM);
                let a = refused(libc::socket(libc::AF_INET, libc::SOCK_STREAM, 0).into());
                let b = refused(libc::execve(c"/bin/true".as_ptr(), [std::ptr::null()].as_ptr(), [std::ptr::null()].as_ptr()).into());
                let c = refused(libc::syscall(libc::SYS_finit_module, -1, c"".as_ptr(), 0) as i64);
                let d = libc::getpid() > 0 && libc::access(c"/".as_ptr(), 0) == 0;
                libc::_exit(if a && b && c && d { 0 } else { 1 });
            }
            libc::waitpid(pid, &mut status, 0);
        }
        match libc::WEXITSTATUS(status) {
            3 => println!("SKIPPED: this kernel or emulator has no seccomp"),
            s => assert_eq!(s, 0),
        }
    }

    #[test]
    fn copies_who_can_use_a_folder() {

        let t = Temp::new("access");
        for d in ["a", "b"] {
            fs::create_dir(t.0.join(d)).unwrap();
        }
        fs::set_permissions(t.0.join("a"), fs::Permissions::from_mode(0o2750)).unwrap();
        let top = Dir::top(&t.0).unwrap();
        let (a, b) = (top.dir(b"a").unwrap(), top.dir(b"b").unwrap());
        // An access list as ksmbd writes it on every new folder, where the file system knows such lists
        let mut l = 2u32.to_le_bytes().to_vec();
        for (tag, perm, id) in [(1u16, 7u16, u32::MAX), (2, 7, 4321), (4, 5, u32::MAX), (16, 7, u32::MAX), (32, 0, u32::MAX)] {
            l.extend(tag.to_le_bytes());
            l.extend(perm.to_le_bytes());
            l.extend(id.to_le_bytes());
        }
        let with = Access { lists: [l.clone(), l], ..a.access().unwrap() };
        if let Err(e) = a.set_access(&with) {
            assert_eq!(e.raw_os_error(), Some(libc::EOPNOTSUPP), "{e}");
            println!("SKIPPED: no access lists on this file system");
        }
        assert_ne!(a.access().unwrap(), b.access().unwrap());
        b.set_access(&a.access().unwrap()).unwrap();
        assert_eq!(a.access().unwrap(), b.access().unwrap());
        // And the other way round: a folder without lists, copied into one that gives its lists to everything new
        fs::create_dir(t.0.join("plain")).unwrap();
        fs::create_dir(t.0.join("a/new")).unwrap();
        let (plain, new) = (top.dir(b"plain").unwrap(), a.dir(b"new").unwrap());
        new.set_access(&plain.access().unwrap()).unwrap();
        assert_eq!(Access { mode: 0, ..plain.access().unwrap() }, Access { mode: 0, ..new.access().unwrap() });
    }
}

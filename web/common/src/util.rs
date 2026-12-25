use std::fs::{self, File, OpenOptions};
use std::io::{self, Read, Write};
use std::path::Path;
use std::sync::atomic::{AtomicU32, Ordering::Relaxed};

/// Like `eprintln!`, but in one single write. The log of the NAS is `/dev/kmsg`, which makes an entry
/// of its own out of every write.
#[macro_export]
macro_rules! log {
    ($($t:tt)*) => { $crate::util::log_line(format!($($t)*)) };
}

pub fn log_line(mut s: String) {
    s.push('\n');
    let _ = io::stderr().write_all(s.as_bytes());
}

/// Seconds and nanoseconds since 1970. On the NAS, `SystemTime::now` ends the program if the clock is past 19 January 2038: its C library
/// is asked with 32 bits. A clock can be wrong by years, and then the page has to work all the same. So `clippy.toml` refuses it
/// everywhere else.
#[allow(clippy::disallowed_methods)]
fn clock() -> (u64, u64) {
    #[cfg(all(target_os = "linux", target_pointer_width = "32"))]
    {
        /// `clock_gettime64`, the same number on every processor with 32 bits
        const CLOCK_GETTIME64: libc::c_long = 403;
        let mut t = [0i64; 2];
        // SAFETY: the kernel writes seconds and nanoseconds, 64 bits each.
        let r = unsafe { libc::syscall(CLOCK_GETTIME64, libc::CLOCK_REALTIME, t.as_mut_ptr()) };
        if r == 0 { (t[0].max(0) as u64, t[1].max(0) as u64) } else { (0, 0) }
    }
    #[cfg(not(all(target_os = "linux", target_pointer_width = "32")))]
    std::time::SystemTime::now().duration_since(std::time::UNIX_EPOCH).map_or((0, 0), |d| (d.as_secs(), d.subsec_nanos().into()))
}

/// Seconds since 1970
pub fn now() -> u64 {
    clock().0
}

/// Nanoseconds since 1970, enough for 500 years
pub fn now_nanos() -> u64 {
    let (s, n) = clock();
    s.saturating_mul(1_000_000_000).saturating_add(n)
}

/// Random bytes from the kernel.
#[cfg(unix)]
pub fn random(buf: &mut [u8]) -> io::Result<()> {
    File::open("/dev/urandom")?.read_exact(buf)
}

/// Only for `--demo` and tests on a PC without `/dev/urandom`. Not for real secrets.
#[cfg(not(unix))]
pub fn random(buf: &mut [u8]) -> io::Result<()> {
    use std::hash::{BuildHasher, Hasher};
    for chunk in buf.chunks_mut(8) {
        let r = std::collections::hash_map::RandomState::new().build_hasher().finish();
        chunk.copy_from_slice(&r.to_le_bytes()[..chunk.len()]);
    }
    Ok(())
}

pub fn hex(b: &[u8]) -> String {
    b.iter().flat_map(|x| [x >> 4, x & 15]).map(|n| b"0123456789abcdef"[n as usize] as char).collect()
}

pub fn unhex(s: &str) -> Option<Vec<u8>> {
    let d = |c: u8| (c as char).to_digit(16).map(|v| v as u8);
    if s.len() % 2 != 0 {
        return None;
    }
    s.as_bytes().chunks(2).map(|p| Some(d(p[0])? << 4 | d(p[1])?)).collect()
}

/// Compares without telling, through the time it takes, where the first difference is.
pub fn same(a: &[u8], b: &[u8]) -> bool {
    if a.len() != b.len() {
        return false;
    }
    let diff = a.iter().zip(b).fold(0u8, |d, (x, y)| d | std::hint::black_box(x ^ y));
    std::hint::black_box(diff) == 0
}

/// Overwrites a secret before its memory is given back.
pub fn wipe(mut s: String) {
    // SAFETY: zero bytes are valid UTF-8 and the length does not change.
    for b in unsafe { s.as_bytes_mut() } {
        // SAFETY: `b` is a valid, exclusive reference.
        unsafe { std::ptr::write_volatile(b, 0) };
    }
}

/// Reads a small text file. Fails if it is larger than `max` or not UTF-8.
/// Files in `/proc` do not tell their size, and the standard library then feels its way with many
/// small reads. The page reads some twenty of them per second, so this asks for 4 KB at once.
pub fn read_small(path: &Path, max: u64) -> io::Result<String> {
    let mut f = File::open(path)?;
    let mut part = [0; 4096];
    let mut all = vec![];
    loop {
        match f.read(&mut part) {
            Ok(0) => break,
            Ok(n) => all.extend_from_slice(&part[..n]),
            Err(e) if e.kind() == io::ErrorKind::Interrupted => {}
            Err(e) => return Err(e),
        }
        if all.len() as u64 > max {
            return Err(io::Error::new(io::ErrorKind::InvalidData, "file is too large"));
        }
    }
    String::from_utf8(all).map_err(|_| io::Error::new(io::ErrorKind::InvalidData, "not text"))
}

/// Writes a file so that a reader, or a power cut, sees either the old or the new one, never half.
/// Owner and mode are always set, so a wrong mode from earlier does not stay.
pub fn write_atomic(path: &Path, data: &[u8], mode: u32, group: Option<u32>) -> io::Result<()> {
    let dir = path.parent().ok_or_else(|| io::Error::other("no folder"))?;
    let name = path.file_name().and_then(|n| n.to_str()).ok_or_else(|| io::Error::other("no name"))?;
    // A name of its own for every write, as a job of the service may write the same file right now
    static COUNT: AtomicU32 = AtomicU32::new(0);
    let tmp = dir.join(format!(".{name}.{}-{}.new", std::process::id(), COUNT.fetch_add(1, Relaxed)));
    let res = (|| {
        let mut o = OpenOptions::new();
        o.write(true).create_new(true);
        #[cfg(unix)]
        std::os::unix::fs::OpenOptionsExt::mode(&mut o, 0o600);
        let mut f = o.open(&tmp)?;
        f.write_all(data)?;
        #[cfg(unix)]
        {
            use std::os::unix::fs::{fchown, PermissionsExt};
            if group.is_some() {
                // Only root may give files away. In tests this fails and does not matter
                let _ = fchown(&f, None, group);
            }
            f.set_permissions(fs::Permissions::from_mode(mode))?;
        }
        #[cfg(not(unix))]
        let _ = (mode, group);
        f.sync_all()?;
        drop(f);
        fs::rename(&tmp, path)?;
        #[cfg(unix)]
        File::open(dir)?.sync_all()?;
        Ok(())
    })();
    if res.is_err() {
        let _ = fs::remove_file(&tmp);
    }
    res
}

/// `1 file`, `2 files`
pub fn files(n: u64) -> String {
    if n == 1 { "1 file".into() } else { format!("{n} files") }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn hex_round_trip() {
        assert_eq!(hex(&[0, 0xab, 255]), "00abff");
        assert_eq!(unhex("00abff"), Some(vec![0, 0xab, 255]));
        assert_eq!(unhex("0"), None);
        assert_eq!(unhex("zz"), None);
        assert_eq!(unhex("é"), None);
    }

    #[test]
    fn compare() {
        assert!(same(b"abc", b"abc"));
        assert!(!same(b"abc", b"abd"));
        assert!(!same(b"abc", b"ab"));
    }

    #[test]
    fn atomic_write() {
        let dir = std::env::temp_dir().join(format!("feather-util-{}", std::process::id()));
        fs::create_dir_all(&dir).unwrap();
        let f = dir.join("x");
        write_atomic(&f, b"one", 0o640, None).unwrap();
        write_atomic(&f, b"two", 0o640, None).unwrap();
        assert_eq!(read_small(&f, 3).unwrap(), "two");
        assert!(read_small(&f, 2).is_err());
        assert_eq!(fs::read_dir(&dir).unwrap().count(), 1);
        #[cfg(unix)]
        {
            use std::os::unix::fs::PermissionsExt;
            assert_eq!(fs::metadata(&f).unwrap().permissions().mode() & 0o777, 0o640);
        }
        fs::remove_dir_all(&dir).unwrap();
    }

    /// The service and its jobs may write the same file at the same time
    #[cfg(unix)]
    #[test]
    fn two_writers() {
        let dir = std::env::temp_dir().join(format!("feather-writers-{}", std::process::id()));
        fs::create_dir_all(&dir).unwrap();
        let f = dir.join("x");
        write_atomic(&f, &[b'0'; 50_000], 0o640, None).unwrap();
        std::thread::scope(|s| {
            for c in *b"ab" {
                let f = &f;
                s.spawn(move || (0..100).for_each(|_| write_atomic(f, &[c; 50_000], 0o640, None).unwrap()));
            }
            for _ in 0..300 {
                let t = read_small(&f, 60_000).unwrap();
                assert!(t.len() == 50_000 && t.bytes().all(|b| b == t.as_bytes()[0]), "half a file");
            }
        });
        assert_eq!(fs::read_dir(&dir).unwrap().count(), 1);
        fs::remove_dir_all(&dir).unwrap();
    }
}

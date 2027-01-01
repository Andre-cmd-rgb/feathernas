//! Writes a zip file while it is sent. Nothing is compressed: photos and films would not get smaller, and the
//! processor is slow. Only a short entry per file stays in memory, for the list at the end.

use crate::files::{copy, Name};
use std::io::{self, Read, Write};

/// The list at the end needs every name once more. This is enough for some 200,000 files, and little enough for the NAS
const MAX_LIST: usize = 24 * 1024 * 1024;
const BIG: u64 = 0xffff_ffff;

pub struct Zip<'a, W: Write> {
    to: &'a mut W,
    at: u64,
    list: Vec<u8>,
    count: u64,
    table: [u32; 256],
}

/// Days since 1970 to year, month and day (Howard Hinnant's method)
fn date(days: i64) -> (i64, u32, u32) {
    let z = days + 719_468;
    let era = z.div_euclid(146_097);
    let doe = z.rem_euclid(146_097);
    let yoe = (doe - doe / 1460 + doe / 36_524 - doe / 146_096) / 365;
    let doy = doe - (365 * yoe + yoe / 4 - yoe / 100);
    let mp = (5 * doy + 2) / 153;
    let m = if mp < 10 { mp + 3 } else { mp - 9 };
    (yoe + era * 400 + (m <= 2) as i64, m as u32, (doy - (153 * mp + 2) / 5 + 1) as u32)
}

/// The old format of MS-DOS, from 1980 on and in steps of two seconds. Other programs use the exact time beside it
fn dos(time: i64) -> [u8; 4] {
    let (y, m, d) = date(time.div_euclid(86_400));
    let s = time.rem_euclid(86_400) as u32;
    let v = if (1980..2108).contains(&y) {
        ((y - 1980) as u32) << 25 | m << 21 | d << 16 | (s / 3600) << 11 | (s / 60 % 60) << 5 | (s % 60 / 2)
    } else {
        1 << 21 | 1 << 16
    };
    v.to_le_bytes()
}

/// Folders with `/` between them. What Windows takes for a separator, or cannot store, must not lead anywhere
fn path(parts: &[Name], folder: bool) -> Vec<u8> {
    let clean = |n: &Name| n.iter().map(|b| if *b == b'\\' || *b < 0x20 { b'_' } else { *b }).collect::<Vec<u8>>();
    let mut p = parts.iter().map(clean).collect::<Vec<_>>().join(&b'/');
    if folder {
        p.push(b'/');
    }
    p
}

impl<'a, W: Write> Zip<'a, W> {
    pub fn new(to: &'a mut W) -> Self {
        let mut table = [0; 256];
        for (i, t) in table.iter_mut().enumerate() {
            *t = (0..8).fold(i as u32, |c, _| (c >> 1) ^ (0xedb8_8320 & (c & 1).wrapping_neg()));
        }
        Zip { to, at: 0, list: vec![], count: 0, table }
    }

    fn put(&mut self, b: &[u8]) -> io::Result<()> {
        self.at += b.len() as u64;
        self.to.write_all(b)
    }

    pub fn folder(&mut self, parts: &[Name], time: i64) -> io::Result<()> {
        self.add(&path(parts, true), time, 0, None)
    }

    pub fn file(&mut self, parts: &[Name], time: i64, size: u64, content: &mut dyn Read) -> io::Result<()> {
        self.add(&path(parts, false), time, size, Some(content))
    }

    pub fn to(&self) -> &W {
        self.to
    }

    /// The list has no room for one more with the longest name
    pub fn is_full(&self) -> bool {
        self.list.len() + 70_000 > MAX_LIST
    }

    fn add(&mut self, name: &[u8], time: i64, size: u64, content: Option<&mut dyn Read>) -> io::Result<()> {
        if self.list.len() + name.len() + 100 > MAX_LIST {
            return Err(io::Error::other("too many files for one zip"));
        }
        let start = self.at;
        let big = size >= BIG;
        // The checksum is known only after the content, so it follows it (bit 3). Bit 11: the name is UTF-8
        let flags = (content.is_some() as u16) << 3 | (std::str::from_utf8(name).is_ok() as u16) << 11;
        let version: u16 = if big { 45 } else { 20 };
        let when = dos(time);
        let unix = |o: &mut Vec<u8>| {
            o.extend([0x55, 0x54, 5, 0, 1]);
            o.extend((time.clamp(0, u32::MAX as i64) as u32).to_le_bytes());
        };

        let mut h = b"PK\x03\x04".to_vec();
        for v in [version, flags, 0] {
            h.extend(v.to_le_bytes());
        }
        h.extend(when);
        h.extend([0; 4]);
        let short = if big { u32::MAX } else { size as u32 };
        h.extend(short.to_le_bytes());
        h.extend(short.to_le_bytes());
        h.extend((name.len() as u16).to_le_bytes());
        h.extend((9 + if big { 20u16 } else { 0 }).to_le_bytes());
        h.extend(name);
        unix(&mut h);
        if big {
            h.extend([1, 0, 16, 0]);
            h.extend(size.to_le_bytes());
            h.extend(size.to_le_bytes());
        }
        self.put(&h)?;

        let mut crc = !0u32;
        if let Some(c) = content {
            let table = &self.table;
            copy(c, self.to, size, |b| {
                crc = b.iter().fold(crc, |c, b| (c >> 8) ^ table[((c ^ *b as u32) & 255) as usize]);
            })?;
            self.at += size;
            let mut d = b"PK\x07\x08".to_vec();
            d.extend((!crc).to_le_bytes());
            if big {
                d.extend(size.to_le_bytes());
                d.extend(size.to_le_bytes());
            } else {
                d.extend(short.to_le_bytes());
                d.extend(short.to_le_bytes());
            }
            self.put(&d)?;
        }

        let far = start >= BIG;
        let mut extra = vec![];
        unix(&mut extra);
        if big || far {
            let mut e = vec![];
            if big {
                e.extend(size.to_le_bytes());
                e.extend(size.to_le_bytes());
            }
            if far {
                e.extend(start.to_le_bytes());
            }
            extra.extend([1, 0]);
            extra.extend((e.len() as u16).to_le_bytes());
            extra.extend(e);
        }
        let folder = name.ends_with(b"/");
        let l = &mut self.list;
        l.extend(b"PK\x01\x02");
        // Made on Unix, so that the rights below count
        l.extend((3 << 8 | 45u16).to_le_bytes());
        for v in [if far { 45 } else { version }, flags, 0] {
            l.extend(v.to_le_bytes());
        }
        l.extend(when);
        l.extend((!crc).to_le_bytes());
        l.extend(short.to_le_bytes());
        l.extend(short.to_le_bytes());
        l.extend((name.len() as u16).to_le_bytes());
        l.extend((extra.len() as u16).to_le_bytes());
        l.extend([0; 6]);
        let mode: u32 = if folder { 0o40755 << 16 | 0x10 } else { 0o100_644 << 16 };
        l.extend(mode.to_le_bytes());
        l.extend((if far { u32::MAX } else { start as u32 }).to_le_bytes());
        l.extend(name);
        l.extend(extra);
        self.count += 1;
        Ok(())
    }

    pub fn end(mut self) -> io::Result<()> {
        let (start, list) = (self.at, std::mem::take(&mut self.list));
        self.put(&list)?;
        let (size, n) = (list.len() as u64, self.count);
        let mut e = vec![];
        if start >= BIG || n >= 0xffff {
            let here = self.at;
            e.extend(b"PK\x06\x06");
            e.extend(44u64.to_le_bytes());
            e.extend([45, 3, 45, 0]);
            e.extend([0; 8]);
            for v in [n, n, size, start] {
                e.extend(v.to_le_bytes());
            }
            e.extend(b"PK\x06\x07\0\0\0\0");
            e.extend(here.to_le_bytes());
            e.extend(1u32.to_le_bytes());
        }
        e.extend(b"PK\x05\x06\0\0\0\0");
        let n16 = n.min(0xffff) as u16;
        e.extend(n16.to_le_bytes());
        e.extend(n16.to_le_bytes());
        e.extend((size as u32).to_le_bytes());
        e.extend((start.min(BIG) as u32).to_le_bytes());
        e.extend([0, 0]);
        self.put(&e)
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn dates() {
        assert_eq!(date(0), (1970, 1, 1));
        assert_eq!(date(20_811), (2026, 12, 24));
        assert_eq!(date(-1), (1969, 12, 31));
        assert_eq!(date(11_016), (2000, 2, 29));
        // 24 December 2026, 11:23:42
        let d = u32::from_le_bytes(dos(20_811 * 86_400 + 11 * 3600 + 23 * 60 + 42));
        assert_eq!((d >> 25, d >> 21 & 15, d >> 16 & 31, d >> 11 & 31, d >> 5 & 63, d & 31), (46, 12, 24, 11, 23, 21));
        assert_eq!(dos(-5), dos(i64::MAX / 2), "outside of what the format can say");
    }

    fn p(s: &str) -> Vec<Name> {
        s.split('/').map(|x| x.as_bytes().to_vec()).collect()
    }

    #[test]
    fn small() {
        let mut o = vec![];
        let mut z = Zip::new(&mut o);
        z.folder(&p("A"), 0).unwrap();
        z.file(&p("A/hello.txt"), 1_798_110_000, 9, &mut &b"123456789"[..]).unwrap();
        z.end().unwrap();
        let find = |w: &[u8]| o.windows(w.len()).position(|x| x == w);
        // The well-known checksum of "123456789"
        assert!(find(&[b"PK\x07\x08", &0xcbf4_3926u32.to_le_bytes()[..], &[9, 0, 0, 0, 9, 0, 0, 0]].concat()).is_some());
        assert_eq!(&o[o.len() - 22..][..12], b"PK\x05\x06\0\0\0\0\x02\0\x02\0");
        let list = u32::from_le_bytes(o[o.len() - 6..o.len() - 2].try_into().unwrap()) as usize;
        assert_eq!(&o[list..list + 4], b"PK\x01\x02");
        assert!(find(b"PK\x06\x06").is_none());
    }

    /// A writer that only counts
    struct Count(u64);
    impl Write for Count {
        fn write(&mut self, b: &[u8]) -> io::Result<usize> {
            self.0 += b.len() as u64;
            Ok(b.len())
        }
        fn flush(&mut self) -> io::Result<()> {
            Ok(())
        }
    }

    #[test]
    fn many_and_far() {
        let mut o = vec![];
        let mut z = Zip::new(&mut o);
        for i in 0..70_000 {
            z.folder(&p(&format!("{i}")), 0).unwrap();
        }
        z.end().unwrap();
        let end = o.len() - 22;
        assert_eq!(&o[end + 8..end + 12], &[0xff; 4]);
        assert_eq!(&o[end - 20..end - 16], b"PK\x06\x07");
        let at = u64::from_le_bytes(o[end - 12..end - 4].try_into().unwrap()) as usize;
        assert_eq!(&o[at..at + 4], b"PK\x06\x06");
        assert_eq!(u64::from_le_bytes(o[at + 32..at + 40].try_into().unwrap()), 70_000);

        // As if 5 GB had been sent before
        let mut c = Count(0);
        let mut z = Zip::new(&mut c);
        z.at = 5_000_000_000;
        z.file(&p("late.txt"), 0, 1, &mut &b"x"[..]).unwrap();
        let l = &z.list;
        assert_eq!(&l[42..46], &[0xff; 4]);
        assert_eq!(&l[l.len() - 12..], &[&[1, 0, 8, 0][..], &5_000_000_000u64.to_le_bytes()].concat()[..]);
    }

    #[test]
    fn a_name_cannot_lead_out() {
        assert_eq!(path(&p("A/..\\..\\evil.exe"), false), b"A/.._.._evil.exe");
        assert_eq!(path(&[b"A".to_vec(), b"x\ny\xff".to_vec()], true), b"A/x_y\xff/");
    }

    #[test]
    fn a_file_that_gets_shorter_breaks_the_zip() {
        let mut o = vec![];
        let mut z = Zip::new(&mut o);
        assert!(z.file(&p("a"), 0, 10, &mut &b"short"[..]).is_err());
        assert!(z.file(&p("b"), 0, 3, &mut &b"longer"[..]).is_ok(), "one that grows is cut");
    }
}

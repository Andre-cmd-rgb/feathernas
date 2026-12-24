//! One question to a name server: which IPv4 addresses does this name have? The C library would ask whoever is in
//! `/etc/resolv.conf`; here the caller decides which server is asked, and in which network.

use std::io;
use std::net::{Ipv4Addr, UdpSocket};
use std::time::{Duration, Instant};

fn question(id: u16, name: &str) -> Vec<u8> {
    let mut q = id.to_be_bytes().to_vec();
    q.extend([1, 0, 0, 1, 0, 0, 0, 0, 0, 0]); // please look it up, one question
    for p in name.split('.') {
        q.push(p.len() as u8);
        q.extend(p.as_bytes());
    }
    q.extend([0, 0, 1, 0, 1]); // end, A, internet
    q
}

/// Jumps over a name in an answer
fn skip(b: &[u8], mut at: usize) -> Option<usize> {
    loop {
        match *b.get(at)? {
            0 => return Some(at + 1),
            192.. => return Some(at + 2),
            n => at += n as usize + 1,
        }
    }
}

/// Only an answer to exactly this question counts.
fn answer(b: &[u8], q: &[u8]) -> Option<Vec<Ipv4Addr>> {
    let two = |at: usize| Some(u16::from_be_bytes([*b.get(at)?, *b.get(at + 1)?]));
    if b.get(..2)? != &q[..2] || b.get(2)? & 0x80 == 0 || b.get(3)? & 15 != 0 || !b.get(12..)?.starts_with(&q[12..]) {
        return None;
    }
    let (mut at, mut v) = (q.len(), vec![]);
    for _ in 0..two(6)?.min(32) {
        at = skip(b, at)?;
        let (kind, len) = (two(at)?, two(at + 8)? as usize);
        let data = b.get(at + 10..at + 10 + len)?;
        if let (1, Ok(a)) = (kind, <[u8; 4]>::try_from(data)) {
            v.push(a.into());
        }
        at += 10 + len;
    }
    Some(v)
}

/// Asks up to `tries` times, 3 seconds each.
pub fn ask(server: Ipv4Addr, name: &str, tries: u32) -> io::Result<Vec<Ipv4Addr>> {
    let s = UdpSocket::bind((Ipv4Addr::UNSPECIFIED, 0))?;
    s.connect((server, 53))?;
    let mut id = [0; 2];
    feather_common::util::random(&mut id)?;
    let q = question(u16::from_be_bytes(id), name);
    let mut buf = [0; 1500];
    for _ in 0..tries {
        s.send(&q)?;
        let end = Instant::now() + Duration::from_secs(3);
        while let Some(left) = end.checked_duration_since(Instant::now()).filter(|d| !d.is_zero()) {
            s.set_read_timeout(Some(left))?;
            let Ok(n) = s.recv(&mut buf) else { break };
            if let Some(v) = answer(&buf[..n], &q) {
                return Ok(v);
            }
        }
    }
    Err(io::ErrorKind::TimedOut.into())
}

/// The name servers in the text of a `resolv.conf`
pub fn servers(text: &str) -> Vec<Ipv4Addr> {
    text.lines().filter_map(|l| l.strip_prefix("nameserver ")?.trim().parse().ok()).collect()
}

#[cfg(test)]
mod tests {
    use super::*;

    fn reply(q: &[u8], items: &[(u16, &[u8])]) -> Vec<u8> {
        let mut b = q.to_vec();
        b[2] = 0x81;
        b[7] = items.len() as u8;
        for (kind, data) in items {
            b.extend([0xc0, 12]);
            b.extend(kind.to_be_bytes());
            b.extend([0, 1, 0, 0, 0, 60]);
            b.extend((data.len() as u16).to_be_bytes());
            b.extend(*data);
        }
        b
    }

    #[test]
    fn answers() {
        let q = question(0x1234, "am.i.example.net");
        assert_eq!(&q[12..], b"\x02am\x01i\x07example\x03net\0\0\x01\0\x01");
        let b = reply(&q, &[(5, b"\x01x\xc0\x0c"), (1, &[193, 32, 127, 70]), (28, &[0; 16]), (1, &[1, 2, 3, 4])]);
        assert_eq!(answer(&b, &q).unwrap(), ["193.32.127.70".parse::<Ipv4Addr>().unwrap(), "1.2.3.4".parse().unwrap()]);
        for n in 0..b.len() {
            let _ = answer(&b[..n], &q); // half an answer: no crash
        }
        for (at, x) in [(0, 9), (2, 1), (3, 3), (13, b'x')] {
            let mut c = b.clone();
            c[at] = x;
            assert!(answer(&c, &q).is_none(), "{at}");
        }
        assert_eq!(answer(&reply(&q, &[]), &q), Some(vec![]));
    }

    #[test]
    fn from_the_file() {
        assert_eq!(servers("# x\nnameserver 192.168.1.1\nnameserver fe80::1\nsearch home\n"), ["192.168.1.1".parse::<Ipv4Addr>().unwrap()]);
    }
}

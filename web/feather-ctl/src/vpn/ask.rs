//! Asks a server over https, through the tunnel. The connection is made here, in the room. Everything that has to do with
//! encryption and certificates happens in a small program of its own, `ask`, which comes with the torrents part: it gets one open
//! connection and one question, and has no rights to open anything else. See `parts/torrents/ask/`.

use super::room::Room;
use super::PART;
use crate::env::Env;
use std::io::{Read, Write};
use std::net::{Ipv4Addr, Shutdown, TcpStream};
use std::os::fd::OwnedFd;
use std::os::unix::net::UnixStream;
use std::process::{Command, Stdio};
use std::time::{Duration, Instant};

/// Nobody needs more from an answer
const MOST: usize = 64 * 1024;
const LIMIT: Duration = Duration::from_secs(40);

#[derive(Debug, PartialEq)]
pub enum Fail {
    /// The torrents part is not there
    Missing,
    /// Nobody answers, or the answer ends in the middle
    Away,
    /// Somebody answers who is not who they should be. Or our clock is wrong
    Stranger,
}

#[derive(Debug, PartialEq)]
pub struct Answer {
    pub status: u16,
    pub body: Vec<u8>,
}

impl Answer {
    pub fn text(&self) -> &str {
        std::str::from_utf8(&self.body).unwrap_or("")
    }
}

/// The parts of a "chunked" answer in one piece
fn joined(mut b: &[u8]) -> Option<Vec<u8>> {
    let mut all = vec![];
    loop {
        let end = b.windows(2).position(|w| w == b"\r\n")?;
        let size = std::str::from_utf8(&b[..end]).ok()?.split(';').next()?.trim();
        let size = usize::from_str_radix(size, 16).ok()?;
        b = &b[end + 2..];
        if size == 0 {
            return Some(all);
        }
        all.extend(b.get(..size)?);
        b = b.get(size..)?.strip_prefix(b"\r\n")?;
    }
}

/// An answer that is not complete is none.
fn parse(b: &[u8]) -> Option<Answer> {
    let end = b.windows(4).position(|w| w == b"\r\n\r\n")?;
    let head = std::str::from_utf8(&b[..end]).ok()?;
    let mut lines = head.split("\r\n");
    let status = lines.next()?.strip_prefix("HTTP/1.1 ")?.get(..3)?.parse().ok()?;
    let (mut length, mut chunked) = (None, false);
    for l in lines {
        let (k, v) = l.split_once(':')?;
        match k.to_ascii_lowercase().as_str() {
            "content-length" => length = Some(v.trim().parse::<usize>().ok()?),
            "transfer-encoding" => chunked = v.trim().eq_ignore_ascii_case("chunked"),
            _ => {}
        }
    }
    let body = &b[end + 4..];
    let body = match length {
        _ if chunked => joined(body)?,
        Some(n) => body.get(..n)?.to_vec(),
        None if status == 204 => vec![],
        None => return None,
    };
    Some(Answer { status, body })
}

/// One question and its answer, over a connection that is there already. `name` has to be in the certificate.
fn talk(env: &Env, line: TcpStream, name: &str, question: &str) -> Result<Vec<u8>, Fail> {
    let dir = env.path(PART);
    let (mut ours, theirs) = UnixStream::pair().map_err(|_| Fail::Away)?;
    let theirs: OwnedFd = theirs.into();
    let child = Command::new(dir.join("ask"))
        .arg(name)
        .arg(dir.join("roots.crt"))
        .env_clear()
        .current_dir("/")
        .stdin(Stdio::from(theirs))
        .stdout(Stdio::from(OwnedFd::from(line)))
        .stderr(Stdio::inherit())
        .spawn();
    let mut child = child.map_err(|e| {
        feather_common::log!("feather-ctl: ask: {e}");
        Fail::Missing
    })?;
    let end = Instant::now() + LIMIT;
    let mut all = vec![];
    let done = (|| {
        ours.set_write_timeout(Some(Duration::from_secs(5)))?;
        ours.write_all(question.as_bytes())?;
        ours.shutdown(Shutdown::Write)?;
        let mut buf = [0; 16 * 1024];
        loop {
            let left = end.checked_duration_since(Instant::now()).filter(|d| !d.is_zero()).ok_or(std::io::ErrorKind::TimedOut)?;
            ours.set_read_timeout(Some(left))?;
            match ours.read(&mut buf)? {
                0 => return Ok(()),
                n if all.len() + n > MOST => return Err(std::io::Error::from(std::io::ErrorKind::FileTooLarge)),
                n => all.extend_from_slice(&buf[..n]),
            }
        }
    })();
    if done.is_err() {
        let _ = child.kill();
    }
    let code = child.wait().ok().and_then(|s| s.code());
    match (done, code) {
        (Ok(()), Some(0)) => Ok(all),
        (_, Some(3)) => Err(Fail::Stranger),
        _ => Err(Fail::Away),
    }
}

/// Asks `name` at the address `at` from inside of the room: `GET path`.
pub fn https(env: &Env, room: &Room, at: Ipv4Addr, name: &str, path: &str) -> Result<Answer, Fail> {
    if !env.path(PART).join("ask").is_file() {
        return Err(Fail::Missing);
    }
    let dial = move || TcpStream::connect_timeout(&(at, 443).into(), Duration::from_secs(10));
    let line = room.inside(dial).map_err(|_| Fail::Away)?;
    let question = format!("GET {path} HTTP/1.1\r\nHost: {name}\r\nAccept: */*\r\nConnection: close\r\n\r\n");
    parse(&talk(env, line, name, &question)?).ok_or(Fail::Away)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn answers() {
        let a = parse(b"HTTP/1.1 200 OK\r\nContent-Length: 5\r\nX: y\r\n\r\nhello more").unwrap();
        assert_eq!((a.status, a.text()), (200, "hello"));
        let a = parse(b"HTTP/1.1 201 Created\r\ntransfer-encoding: chunked\r\n\r\n3\r\nabc\r\n0a;x=y\r\n0123456789\r\n0\r\n\r\n").unwrap();
        assert_eq!((a.status, a.text()), (201, "abc0123456789"));
        assert_eq!(parse(b"HTTP/1.1 204 No Content\r\nServer: nginx\r\n\r\n").unwrap().body, b"");
    }

    #[test]
    fn half_an_answer_is_none() {
        for b in [
            &b""[..],
            b"HTTP/1.1 200 OK\r\n",
            b"HTTP/1.1 200 OK\r\n\r\nno length",
            b"HTTP/1.1 200 OK\r\nContent-Length: 6\r\n\r\nhello",
            b"HTTP/1.1 200 OK\r\nContent-Length: x\r\n\r\nhello",
            b"HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\n5\r\nhel",
            b"HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\n5\r\nhello\r\n",
            b"HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\nffffffffffffffff\r\nx",
            b"SSH-2.0-dropbear\r\n\r\n",
            b"HTTP/1.1 2\r\n\r\n",
        ] {
            assert!(parse(b).is_none(), "{:?}", String::from_utf8_lossy(b));
        }
    }
}

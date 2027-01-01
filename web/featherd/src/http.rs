//! A small, strict HTTP/1.1 reader and writer. Anything unusual is refused, not guessed at.

use crate::files::{copy, Content};
use std::io::{self, IoSlice, Read, Seek, SeekFrom, Write};
use std::net::TcpStream;
use std::time::{Duration, Instant};

pub const MAX_HEAD: usize = 8 * 1024;
pub const MAX_HEADERS: usize = 40;
pub const MAX_BODY: usize = 8 * 1024;
/// The one path whose body is a whole file. It is not kept in memory: whoever answers it reads it piece by piece
pub const PUT: &str = "/api/put";
/// The same for a .torrent file, which has a limit of its own
pub const TORRENT: &str = "/api/torrent";
/// Lists of files that were selected
pub const FILES: &str = "/api/files";
const MAX_LIST: usize = 128 * 1024;
const MAX_PATH: usize = 100;

/// How long a kept connection may stay silent
const IDLE: Duration = Duration::from_secs(20);
/// Head and body must each arrive completely in this time, however slowly the bytes drip
const ARRIVE: Duration = Duration::from_secs(5);
const LEAVE: Duration = Duration::from_secs(15);
/// A file on its way may stop for this long, for example while a laptop looks for its Wi-Fi
const STALL: Duration = Duration::from_secs(60);
const PIECE: usize = 16 * 1024;

fn is_upload(path: &str) -> bool {
    path == PUT || path == TORRENT
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Method {
    Get,
    Head,
    Post,
}

#[derive(Debug, Default)]
pub struct Request {
    pub method: Option<Method>,
    /// Without the part after `?`
    pub path: String,
    pub host: String,
    pub origin: Option<String>,
    pub cookie: Option<String>,
    /// `X-Feather-Token`
    pub token: Option<String>,
    pub fetch_site: Option<String>,
    pub known: Option<String>,
    pub range: Option<String>,
    pub if_range: Option<String>,
    /// `X-Feather-File`: where an upload goes, and how
    pub file: Option<String>,
    pub close: bool,
    pub length: u64,
    /// Empty for `PUT`
    pub body: Vec<u8>,
}

/// The status code to answer with. The connection ends after it.
#[derive(Debug, PartialEq, Eq, Clone, Copy)]
pub struct Refuse(pub u16);

/// Reads the head. `Ok(None)`: not complete yet. Else the request and the length of the head.
pub fn parse(buf: &[u8]) -> Result<Option<(Request, usize)>, Refuse> {
    let Some(end) = buf.windows(4).position(|w| w == b"\r\n\r\n") else {
        return if buf.len() >= MAX_HEAD { Err(Refuse(431)) } else { Ok(None) };
    };
    if end + 4 > MAX_HEAD {
        return Err(Refuse(431));
    }
    let mut lines = buf[..end].split(|b| *b == b'\n').map(|l| l.strip_suffix(b"\r").unwrap_or(l));
    // A lone \r or \n inside the head never comes from a browser
    let breaks = |c: u8| buf[..end].iter().filter(|b| **b == c).count();
    let pairs = buf[..end].windows(2).filter(|w| w == b"\r\n").count();
    if breaks(b'\r') != pairs || breaks(b'\n') != pairs {
        return Err(Refuse(400));
    }
    let mut r = Request::default();

    let line = std::str::from_utf8(lines.next().unwrap_or(b"")).map_err(|_| Refuse(400))?;
    let parts: Vec<&str> = line.split(' ').collect();
    let [method, target, version] = parts[..] else { return Err(Refuse(400)) };
    match version {
        "HTTP/1.1" => {}
        "HTTP/1.0" => r.close = true,
        _ => return Err(Refuse(505)),
    }
    r.method = Some(match method {
        "GET" => Method::Get,
        "HEAD" => Method::Head,
        "POST" => Method::Post,
        _ => return Err(Refuse(405)),
    });
    if !target.starts_with('/') || !target.bytes().all(|b| b.is_ascii_graphic()) {
        return Err(Refuse(400));
    }
    r.path = target.split('?').next().unwrap_or("").to_string();
    if r.path.len() > MAX_PATH {
        return Err(Refuse(414));
    }

    let mut length = None;
    let mut host = None;
    let mut count = 0;
    for l in lines {
        count += 1;
        if count > MAX_HEADERS {
            return Err(Refuse(431));
        }
        let colon = l.iter().position(|b| *b == b':').ok_or(Refuse(400))?;
        let (name, value) = (&l[..colon], &l[colon + 1..]);
        // Also refuses "Name :" and folded lines, which start with a space
        if name.is_empty() || !name.iter().all(|b| b.is_ascii_alphanumeric() || b"!#$%&'*+-.^_`|~".contains(b)) {
            return Err(Refuse(400));
        }
        if value.iter().any(|b| (*b < 0x20 && *b != b'\t') || *b == 0x7f) {
            return Err(Refuse(400));
        }
        let text = || -> Result<String, Refuse> {
            let s = std::str::from_utf8(value).map_err(|_| Refuse(400))?;
            Ok(s.trim_matches([' ', '\t']).to_string())
        };
        // Each of these may come only once, else two programs could read two different values
        let once = |slot: &mut Option<String>| match slot.replace(text()?) {
            None => Ok(()),
            Some(_) => Err(Refuse(400)),
        };
        match name.to_ascii_lowercase().as_slice() {
            b"host" => once(&mut host)?,
            b"origin" => once(&mut r.origin)?,
            b"cookie" => once(&mut r.cookie)?,
            b"x-feather-token" => once(&mut r.token)?,
            b"sec-fetch-site" => once(&mut r.fetch_site)?,
            b"if-none-match" => once(&mut r.known)?,
            b"range" => once(&mut r.range)?,
            b"if-range" => once(&mut r.if_range)?,
            b"x-feather-file" => once(&mut r.file)?,
            b"content-length" => once(&mut length)?,
            b"connection" => r.close |= text()?.to_ascii_lowercase().split(',').any(|t| t.trim() == "close"),
            // We do not read chunks, so we must not pretend to know where the body ends
            b"transfer-encoding" => return Err(Refuse(501)),
            _ => {}
        }
    }
    r.host = host.filter(|h| !h.is_empty()).ok_or(Refuse(400))?;
    if let Some(l) = &length {
        // 15 digits are 900 TB
        if l.is_empty() || l.len() > 15 || !l.bytes().all(|b| b.is_ascii_digit()) {
            return Err(Refuse(if l.len() > 15 { 413 } else { 400 }));
        }
        r.length = l.parse().map_err(|_| Refuse(400))?;
    }
    // Without a length we would take it for an empty file, and an empty file could replace another one
    if is_upload(&r.path) && r.method == Some(Method::Post) && length.is_none() {
        return Err(Refuse(411));
    }
    // A magnet link can name dozens of trackers
    let most = if r.path == FILES || r.path == crate::downloads::GET { MAX_LIST } else { MAX_BODY };
    if r.length > most as u64 && !is_upload(&r.path) {
        return Err(Refuse(413));
    }
    if r.length > 0 && r.method != Some(Method::Post) {
        return Err(Refuse(400));
    }
    Ok(Some((r, end + 4)))
}

/// One connection with its unread bytes.
pub struct Conn<'a> {
    stream: &'a TcpStream,
    buf: Vec<u8>,
    /// Bytes of an upload that nobody has read yet
    rest: u64,
}

pub enum Next {
    Request(Box<Request>),
    Refuse(Refuse),
    /// Closed, silent or too slow
    Gone,
}

impl<'a> Conn<'a> {
    pub fn new(stream: &'a TcpStream) -> Conn<'a> {
        Conn { stream, buf: Vec::with_capacity(1024), rest: 0 }
    }

    /// The next piece of an upload. 0: complete. An error if the sender is gone or silent
    pub fn piece(&mut self, to: &mut [u8]) -> io::Result<usize> {
        let want = self.rest.min(to.len() as u64) as usize;
        if want == 0 {
            return Ok(0);
        }
        let n = if self.buf.is_empty() {
            self.stream.set_read_timeout(Some(STALL))?;
            loop {
                match self.stream.read(&mut to[..want]) {
                    Err(e) if e.kind() == io::ErrorKind::Interrupted => {}
                    r => break r?,
                }
            }
        } else {
            let n = want.min(self.buf.len());
            to[..n].copy_from_slice(&self.buf[..n]);
            self.buf.drain(..n);
            n
        };
        if n == 0 {
            return Err(io::ErrorKind::UnexpectedEof.into());
        }
        self.rest -= n as u64;
        Ok(n)
    }

    /// Part of an upload was not read, so the next request cannot be found
    pub fn is_stuck(&self) -> bool {
        self.rest > 0
    }

    /// After an answer that came before the end of an upload. If we closed the connection now, the browser would say that
    /// it was cut off, instead of showing the answer. So the rest is read and thrown away for a moment
    pub fn linger(&self) {
        let _ = self.stream.shutdown(std::net::Shutdown::Write);
        let (until, mut b, mut s) = (Instant::now() + ARRIVE, vec![0; PIECE], self.stream);
        loop {
            let left = until.saturating_duration_since(Instant::now());
            if left.is_zero() || s.set_read_timeout(Some(left)).is_err() || !matches!(s.read(&mut b), Ok(1..)) {
                return;
            }
        }
    }

    /// The other side has closed the connection or sent something we did not ask for
    pub fn is_gone(&self) -> bool {
        let _ = self.stream.set_nonblocking(true);
        let gone = !matches!(self.stream.peek(&mut [0]), Err(e) if e.kind() == io::ErrorKind::WouldBlock);
        let _ = self.stream.set_nonblocking(false);
        gone
    }

    fn more(&mut self, until: Instant) -> bool {
        let left = until.saturating_duration_since(Instant::now());
        if left.is_zero() || self.stream.set_read_timeout(Some(left)).is_err() {
            return false;
        }
        let mut b = [0; 2048];
        loop {
            match self.stream.read(&mut b) {
                Ok(0) => return false,
                Ok(n) => {
                    self.buf.extend(&b[..n]);
                    return true;
                }
                Err(e) if e.kind() == io::ErrorKind::Interrupted => {}
                Err(_) => return false,
            }
        }
    }

    /// `known` is asked as soon as the head is there, before much is read for a stranger
    pub fn next(&mut self, known: &dyn Fn(&Request) -> bool) -> Next {
        if self.buf.is_empty() && !self.more(Instant::now() + IDLE) {
            return Next::Gone;
        }
        let until = Instant::now() + ARRIVE;
        let (mut r, head) = loop {
            match parse(&self.buf) {
                Ok(Some(x)) => break x,
                Ok(None) => {
                    if !self.more(until) {
                        return Next::Gone;
                    }
                }
                Err(e) => return Next::Refuse(e),
            }
        };
        if !known(&r) && r.length > MAX_BODY as u64 && !is_upload(&r.path) {
            return Next::Refuse(Refuse(401));
        }
        if is_upload(&r.path) {
            self.buf.drain(..head);
            self.rest = r.length;
            return Next::Request(Box::new(r));
        }
        let until = Instant::now() + ARRIVE;
        let length = r.length as usize;
        while self.buf.len() < head + length {
            if !self.more(until) {
                return Next::Gone;
            }
        }
        r.body = self.buf[head..head + length].to_vec();
        // Overwrite what may be a password before the buffer is used again
        self.buf[head..head + length].fill(0);
        self.buf.drain(..head + length);
        Next::Request(Box::new(r))
    }

    pub fn send(&mut self, bytes: &[u8]) -> bool {
        let until = Instant::now() + LEAVE;
        let mut rest = bytes;
        while !rest.is_empty() {
            let left = until.saturating_duration_since(Instant::now());
            if left.is_zero() || self.stream.set_write_timeout(Some(left)).is_err() {
                return false;
            }
            match self.stream.write(rest) {
                Ok(0) => return false,
                Ok(n) => rest = &rest[n..],
                Err(e) if e.kind() == io::ErrorKind::Interrupted => {}
                Err(_) => return false,
            }
        }
        true
    }
}

#[derive(Default)]
pub struct Response {
    pub status: u16,
    pub kind: &'static str,
    /// Complete lines, each with `\r\n`
    pub headers: String,
    pub body: std::borrow::Cow<'static, [u8]>,
    /// How long the result of `job` will be, if that is known
    pub length: Option<u64>,
    /// Work whose result is sent while it is done. Then `body` is empty
    pub job: Option<Box<crate::files::Job>>,
}

/// The body of an answer that is sent while it is made. If its length is not known, it goes out in chunks, so that
/// the other side can tell a complete answer from one that was cut off.
pub struct Out<'a, 'b> {
    conn: &'b mut Conn<'a>,
    buf: Vec<u8>,
    chunks: bool,
}

impl<'a, 'b> Out<'a, 'b> {
    pub fn new(conn: &'b mut Conn<'a>, chunks: bool) -> Self {
        Out { conn, buf: Vec::with_capacity(PIECE + 16), chunks }
    }

    pub fn is_gone(&self) -> bool {
        self.conn.is_gone()
    }

    fn all(&mut self, mut parts: &mut [IoSlice]) -> io::Result<()> {
        self.conn.stream.set_write_timeout(Some(STALL))?;
        while !parts.is_empty() {
            match (&*self.conn.stream).write_vectored(parts) {
                Ok(0) => return Err(io::ErrorKind::WriteZero.into()),
                Ok(n) => IoSlice::advance_slices(&mut parts, n),
                Err(e) if e.kind() == io::ErrorKind::Interrupted => {}
                Err(e) => return Err(e),
            }
        }
        Ok(())
    }

    fn send(&mut self, b: &[u8]) -> io::Result<()> {
        if b.is_empty() || !self.chunks {
            return self.all(&mut [IoSlice::new(b)][..!b.is_empty() as usize]);
        }
        // Head, data and end in one piece, so that small news leave in one packet
        let head = format!("{:x}\r\n", b.len());
        self.all(&mut [IoSlice::new(head.as_bytes()), IoSlice::new(b), IoSlice::new(b"\r\n")])
    }

    /// A part of a file. Where the system can do it, it does not go through our memory
    pub fn content(&mut self, c: &mut Content, from: u64, len: u64) -> io::Result<()> {
        match c {
            #[cfg(target_os = "linux")]
            Content::File(f, _) if !self.chunks => {
                use feather_common::kernel::{reads_on, send_file};
                self.flush()?;
                self.conn.stream.set_write_timeout(Some(STALL))?;
                reads_on(f);
                let (mut at, end) = (from, from + len);
                while at < end {
                    // The last piece leaves only if everything before it belongs together
                    let last = end - at <= PIECE as u64;
                    let left = if last { end - at } else { end - at - PIECE as u64 };
                    if last {
                        c.check()?;
                    }
                    let Content::File(f, _) = c else { break };
                    match send_file(self.conn.stream, f, &mut at, left) {
                        Ok(0) => {
                            feather_common::log!("featherd: a file got shorter while it was sent");
                            return Err(io::ErrorKind::UnexpectedEof.into());
                        }
                        Err(e) if e.kind() != io::ErrorKind::Interrupted => return Err(e),
                        _ => {}
                    }
                }
                Ok(())
            }
            Content::File(f, _) => {
                f.seek(SeekFrom::Start(from))?;
                copy(f, self, len, |_| ())?;
                c.check()
            }
            Content::Far(f) => {
                f.at(from)?;
                copy(f, self, len, |_| ())
            }
            Content::Memory(c) => {
                c.set_position(from);
                copy(c, self, len, |_| ())
            }
        }
    }

    /// The end of a complete answer. Without it, the other side knows that something is missing
    pub fn end(mut self) -> io::Result<()> {
        self.flush()?;
        if self.chunks { self.all(&mut [IoSlice::new(b"0\r\n\r\n")]) } else { Ok(()) }
    }
}

impl Write for Out<'_, '_> {
    fn write(&mut self, b: &[u8]) -> io::Result<usize> {
        if self.buf.len() + b.len() > PIECE {
            self.flush()?;
        }
        if b.len() >= PIECE {
            self.send(b)?;
        } else {
            self.buf.extend_from_slice(b);
        }
        Ok(b.len())
    }

    fn flush(&mut self) -> io::Result<()> {
        let mut b = std::mem::take(&mut self.buf);
        let r = self.send(&b);
        b.clear();
        self.buf = b;
        r
    }
}

fn reason(status: u16) -> &'static str {
    match status {
        200 => "OK",
        206 => "Partial Content",
        304 => "Not Modified",
        400 => "Bad Request",
        401 => "Unauthorized",
        403 => "Forbidden",
        404 => "Not Found",
        405 => "Method Not Allowed",
        409 => "Conflict",
        411 => "Length Required",
        413 => "Content Too Large",
        414 => "URI Too Long",
        416 => "Range Not Satisfiable",
        421 => "Misdirected Request",
        429 => "Too Many Requests",
        431 => "Request Header Fields Too Large",
        501 => "Not Implemented",
        503 => "Service Unavailable",
        505 => "HTTP Version Not Supported",
        _ => "Error",
    }
}

impl Response {
    pub fn text(status: u16, body: impl Into<String>) -> Response {
        Response {
            status,
            kind: "text/plain; charset=utf-8",
            body: body.into().into_bytes().into(),
            ..Default::default()
        }
    }

    pub fn json(status: u16, body: String) -> Response {
        Response { kind: "application/json", ..Response::text(status, body) }
    }

    /// Head and body in one piece, so that a small answer fits into one packet.
    pub fn bytes(&self, head_only: bool, close: bool) -> Vec<u8> {
        let mut h = format!("HTTP/1.1 {} {}\r\n", self.status, reason(self.status));
        match (&self.job, self.length) {
            (None, _) => h += &format!("Content-Length: {}\r\n", self.body.len()),
            (_, Some(n)) => h += &format!("Content-Length: {n}\r\n"),
            _ => h += "Transfer-Encoding: chunked\r\n",
        }
        if self.status != 304 {
            h += &format!("Content-Type: {}\r\n", self.kind);
        }
        h += "X-Content-Type-Options: nosniff\r\nX-Frame-Options: DENY\r\nReferrer-Policy: no-referrer\r\n\
              Cross-Origin-Resource-Policy: same-origin\r\n";
        // Only at the beginning of a line, because the name of a file can be anything
        let has = |name: &str| self.headers.lines().any(|l| l.starts_with(name));
        if !has("Cache-Control:") {
            h += "Cache-Control: no-store\r\n";
        }
        if !has("Content-Security-Policy:") {
            h += "Content-Security-Policy: default-src 'none'; frame-ancestors 'none'\r\n";
        }
        if close {
            h += "Connection: close\r\n";
        }
        h += &self.headers;
        h += "\r\n";
        let mut v = h.into_bytes();
        if !head_only && self.status != 304 {
            v.extend(self.body.iter());
        }
        v
    }
}

/// Reads an `application/x-www-form-urlencoded` body. `None` if anything about it is wrong.
pub fn form(body: &[u8]) -> Option<Vec<(String, String)>> {
    let v = raw_form(body, 100)?;
    v.into_iter().map(|(k, v)| Some((k, String::from_utf8(v).ok()?))).collect()
}

/// The same for names of files, which can be any bytes.
pub fn raw_form(body: &[u8], most: usize) -> Option<Vec<(String, Vec<u8>)>> {
    let mut v = vec![];
    if body.is_empty() {
        return Some(v);
    }
    for pair in body.split(|b| *b == b'&') {
        if v.len() >= most {
            return None;
        }
        let eq = pair.iter().position(|b| *b == b'=')?;
        v.push((String::from_utf8(decode(&pair[..eq])?).ok()?, decode(&pair[eq + 1..])?));
    }
    Some(v)
}

fn decode(s: &[u8]) -> Option<Vec<u8>> {
    let mut o = Vec::with_capacity(s.len());
    let mut i = 0;
    while i < s.len() {
        match s[i] {
            b'+' => o.push(b' '),
            b'%' => {
                let h = |b: Option<&u8>| (*b? as char).to_digit(16);
                o.push((h(s.get(i + 1))? * 16 + h(s.get(i + 2))?) as u8);
                i += 2;
            }
            b if b.is_ascii_graphic() => o.push(b),
            _ => return None,
        }
        i += 1;
    }
    Some(o)
}

#[cfg(test)]
mod tests {
    use super::*;

    fn refused(head: &str) -> u16 {
        match parse(format!("{head}\r\n\r\n").as_bytes()) {
            Err(Refuse(c)) => c,
            r => panic!("{head:?} was not refused: {r:?}"),
        }
    }

    #[test]
    fn normal_request() {
        let raw = "POST /api/do?x=1 HTTP/1.1\r\nHost: nas.local\r\norigin:http://nas.local\r\nCookie: feather=ab; x=y\r\nX-Feather-Token: t\r\nContent-Length: 3\r\nConnection: keep-alive, Close\r\nAccept-Language: d\u{e9}\r\n\r\nabcGET";
        let (r, n) = parse(raw.as_bytes()).unwrap().unwrap();
        assert_eq!(&raw.as_bytes()[n..], b"abcGET");
        assert_eq!((r.method, r.path.as_str(), r.length), (Some(Method::Post), "/api/do", 3));
        assert_eq!((r.host.as_str(), r.origin.as_deref()), ("nas.local", Some("http://nas.local")));
        assert_eq!((r.cookie.as_deref(), r.token.as_deref(), r.close), (Some("feather=ab; x=y"), Some("t"), true));
    }

    #[test]
    fn incomplete() {
        for s in ["", "G", "GET / HTTP/1.1\r\nHost: a", "GET / HTTP/1.1\r\nHost: a\r\n\r"] {
            assert!(parse(s.as_bytes()).unwrap().is_none(), "{s:?}");
        }
    }

    #[test]
    fn malformed() {
        for (h, code) in [
            ("GET /  HTTP/1.1\r\nHost: a", 400),
            ("GET HTTP/1.1\r\nHost: a", 400),
            ("GET / HTTP/2\r\nHost: a", 505),
            ("get / HTTP/1.1\r\nHost: a", 405),
            ("PUT / HTTP/1.1\r\nHost: a", 405),
            ("GET http://a/ HTTP/1.1\r\nHost: a", 400),
            ("GET /\u{e9} HTTP/1.1\r\nHost: a", 400),
            ("GET / HTTP/1.1", 400),
            ("GET / HTTP/1.1\r\nHost:", 400),
            ("GET / HTTP/1.1\r\nHost: a\r\nHost: b", 400),
            ("GET / HTTP/1.1\r\nHost : a", 400),
            ("GET / HTTP/1.1\r\nHost: a\r\n folded", 400),
            ("GET / HTTP/1.1\r\nHost: a\r\nno colon", 400),
            ("GET / HTTP/1.1\r\nHost: a\r\nX: a\nY: b", 400),
            ("GET / HTTP/1.1\r\nHost: a\r\nX: a\rb", 400),
            ("GET / HTTP/1.1\r\nHost: a\r\nX: a\0b", 400),
            ("POST / HTTP/1.1\r\nHost: a\r\nContent-Length: 1\r\nContent-Length: 2", 400),
            ("POST / HTTP/1.1\r\nHost: a\r\nContent-Length: +1", 400),
            ("POST / HTTP/1.1\r\nHost: a\r\nContent-Length: -1", 400),
            ("POST / HTTP/1.1\r\nHost: a\r\nContent-Length: 1, 1", 400),
            ("POST / HTTP/1.1\r\nHost: a\r\nContent-Length: 8193", 413),
            ("POST / HTTP/1.1\r\nHost: a\r\nContent-Length: 99999999999999999999", 413),
            ("POST / HTTP/1.1\r\nHost: a\r\nTransfer-Encoding: chunked", 501),
            ("POST / HTTP/1.1\r\nHost: a\r\nTransfer-Encoding: identity\r\nContent-Length: 1", 501),
            ("GET / HTTP/1.1\r\nHost: a\r\nContent-Length: 1", 400),
            ("GET / HTTP/1.1\r\nHost: a\r\nCookie: a\r\nCookie: b", 400),
        ] {
            assert_eq!(refused(h), code, "{h:?}");
        }
        assert_eq!(refused("POST /api/putt HTTP/1.1\r\nHost: a\r\nContent-Length: 8193"), 413);
        assert_eq!(refused("POST /api/files HTTP/1.1\r\nHost: a\r\nContent-Length: 131073"), 413);
        assert_eq!(refused("POST /api/put HTTP/1.1\r\nHost: a\r\nContent-Length: 1000000000000000"), 413);
        assert_eq!(refused("POST /api/put HTTP/1.1\r\nHost: a"), 411);
        assert!(parse(b"POST /api/put HTTP/1.1\r\nHost: a\r\nContent-Length: 0\r\n\r\n").is_ok());
        let big = parse(b"POST /api/put HTTP/1.1\r\nHost: a\r\nContent-Length: 5000000000\r\n\r\n").unwrap().unwrap();
        assert_eq!(big.0.length, 5_000_000_000);
        assert_eq!(refused(&format!("GET /{} HTTP/1.1\r\nHost: a", "a".repeat(100))), 414);
        assert_eq!(refused(&format!("GET / HTTP/1.1\r\nHost: a{}", "\r\nA: b".repeat(40))), 431);
        assert_eq!(refused(&format!("GET / HTTP/1.1\r\nHost: a\r\nA: {}", "b".repeat(MAX_HEAD))), 431);
        assert_eq!(parse(&vec![b'a'; MAX_HEAD]).unwrap_err(), Refuse(431));
    }

    #[test]
    fn forms() {
        let f = form(b"a=share&a=Family+videos&s=%C3%A4%26%3D").unwrap();
        assert_eq!(f[1], ("a".to_string(), "Family videos".to_string()));
        assert_eq!(f[2].1, "\u{e4}&=");
        assert_eq!(form(b"").unwrap().len(), 0);
        for b in [&b"a"[..], b"a=%", b"a=%4", b"a=%zz", b"a=%ff", b"a=\n", b"a=b&", b"a=\xc3\xa4"] {
            assert!(form(b).is_none(), "{b:?}");
        }
        assert!(form("a=b&".repeat(101).trim_end_matches('&').as_bytes()).is_none());
    }

    /// A panic would end the program, so nothing that comes in may cause one
    #[test]
    fn random_damage() {
        let good: [&[u8]; 3] = [
            b"POST /api/do?x HTTP/1.1\r\nHost: nas.local:80\r\nOrigin: http://nas.local\r\nCookie: feather=00112233445566778899aabbccddeeff; a=b\r\nContent-Length: 12\r\nConnection: close\r\n\r\na=b&s=%C3%A4",
            b"GET / HTTP/1.1\r\nHost: [::1]:80\r\n\r\n",
            b"a=share&a=add&a=x%20y&s=%C3%A4+1",
        ];
        let odd = b"\r\n\0 :;=%&/[].\xff\x80-+0a";
        let mut seed = 1u32;
        let mut next = |n: usize| {
            seed ^= seed << 13;
            seed ^= seed >> 17;
            seed ^= seed << 5;
            seed as usize % n
        };
        let set = feather_common::settings::Settings::default();
        for i in 0..60_000 {
            let mut b = good[i % 3].to_vec();
            for _ in 0..=next(4) {
                if b.is_empty() {
                    break;
                }
                let at = next(b.len());
                match next(4) {
                    0 => b[at] = odd[next(odd.len())],
                    1 => b.insert(at, odd[next(odd.len())]),
                    2 => drop(b.remove(at)),
                    _ => b.truncate(at + 1),
                }
            }
            if let Ok(Some((r, n))) = parse(&b) {
                assert!(n <= b.len() && (r.length <= MAX_BODY as u64 || r.path == PUT || r.path == FILES));
                crate::auth::good_host(&r.host, "nas", "nas.tail1234.ts.net", &set);
                crate::auth::Sessions::default().find(r.cookie.as_deref(), Instant::now());
            }
            let _ = form(&b);
        }
    }

    #[test]
    fn answers() {
        let b = Response::json(200, "{}".into()).bytes(false, true);
        let s = String::from_utf8(b).unwrap();
        assert!(s.starts_with("HTTP/1.1 200 OK\r\nContent-Length: 2\r\n") && s.ends_with("\r\n\r\n{}"));
        for h in ["nosniff", "X-Frame-Options: DENY", "no-store", "default-src 'none'", "Connection: close"] {
            assert!(s.contains(h), "{h}");
        }
        let headers = "Content-Disposition: attachment; filename=\"Content-Length: 5 Cache-Control: x Content-Security-Policy:\"\r\n".into();
        let s = String::from_utf8(Response { headers, ..Response::text(200, "abc") }.bytes(false, false)).unwrap();
        for h in ["\r\nContent-Length: 3\r\n", "\r\nCache-Control: no-store\r\n", "\r\nContent-Security-Policy: default-src 'none'"] {
            assert!(s.contains(h), "the name of a file hides {h}");
        }
        let s = String::from_utf8(Response::text(200, "abc").bytes(true, false)).unwrap();
        assert!(s.contains("Content-Length: 3") && s.ends_with("\r\n\r\n"));
    }
}

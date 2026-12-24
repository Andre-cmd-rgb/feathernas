//! A small, strict HTTP/1.1 reader and writer. Anything unusual is refused, not guessed at.

use std::io::{self, Read, Write};
use std::net::TcpStream;
use std::time::{Duration, Instant};

pub const MAX_HEAD: usize = 8 * 1024;
pub const MAX_HEADERS: usize = 40;
pub const MAX_BODY: usize = 8 * 1024;
const MAX_PATH: usize = 100;

/// How long a kept connection may stay silent
const IDLE: Duration = Duration::from_secs(20);
/// Head and body must each arrive completely in this time, however slowly the bytes drip
const ARRIVE: Duration = Duration::from_secs(5);
const LEAVE: Duration = Duration::from_secs(15);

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
    pub close: bool,
    pub length: usize,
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
            b"content-length" => once(&mut length)?,
            b"connection" => r.close |= text()?.to_ascii_lowercase().split(',').any(|t| t.trim() == "close"),
            // We do not read chunks, so we must not pretend to know where the body ends
            b"transfer-encoding" => return Err(Refuse(501)),
            _ => {}
        }
    }
    r.host = host.filter(|h| !h.is_empty()).ok_or(Refuse(400))?;
    if let Some(l) = length {
        if l.is_empty() || l.len() > 9 || !l.bytes().all(|b| b.is_ascii_digit()) {
            return Err(Refuse(if l.len() > 9 { 413 } else { 400 }));
        }
        r.length = l.parse().map_err(|_| Refuse(400))?;
    }
    if r.length > MAX_BODY {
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
}

pub enum Next {
    Request(Box<Request>),
    Refuse(Refuse),
    /// Closed, silent or too slow
    Gone,
}

impl<'a> Conn<'a> {
    pub fn new(stream: &'a TcpStream) -> Conn<'a> {
        Conn { stream, buf: Vec::with_capacity(1024) }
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

    pub fn next(&mut self) -> Next {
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
        let until = Instant::now() + ARRIVE;
        while self.buf.len() < head + r.length {
            if !self.more(until) {
                return Next::Gone;
            }
        }
        r.body = self.buf[head..head + r.length].to_vec();
        // Overwrite what may be a password before the buffer is used again
        self.buf[head..head + r.length].fill(0);
        self.buf.drain(..head + r.length);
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

pub struct Response {
    pub status: u16,
    pub kind: &'static str,
    /// Complete lines, each with `\r\n`
    pub headers: String,
    pub body: std::borrow::Cow<'static, [u8]>,
}

fn reason(status: u16) -> &'static str {
    match status {
        200 => "OK",
        304 => "Not Modified",
        400 => "Bad Request",
        401 => "Unauthorized",
        403 => "Forbidden",
        404 => "Not Found",
        405 => "Method Not Allowed",
        413 => "Content Too Large",
        414 => "URI Too Long",
        421 => "Misdirected Request",
        429 => "Too Many Requests",
        431 => "Request Header Fields Too Large",
        501 => "Not Implemented",
        505 => "HTTP Version Not Supported",
        _ => "Error",
    }
}

impl Response {
    pub fn text(status: u16, body: impl Into<String>) -> Response {
        Response {
            status,
            kind: "text/plain; charset=utf-8",
            headers: String::new(),
            body: body.into().into_bytes().into(),
        }
    }

    pub fn json(status: u16, body: String) -> Response {
        Response { kind: "application/json", ..Response::text(status, body) }
    }

    /// Head and body in one piece, so that a small answer fits into one packet.
    pub fn bytes(&self, head_only: bool, close: bool) -> Vec<u8> {
        let mut h = format!("HTTP/1.1 {} {}\r\nContent-Length: {}\r\n", self.status, reason(self.status), self.body.len());
        if self.status != 304 {
            h += &format!("Content-Type: {}\r\n", self.kind);
        }
        h += "X-Content-Type-Options: nosniff\r\nX-Frame-Options: DENY\r\nReferrer-Policy: no-referrer\r\n\
              Cross-Origin-Resource-Policy: same-origin\r\n";
        if !self.headers.contains("Cache-Control:") {
            h += "Cache-Control: no-store\r\n";
        }
        if !self.headers.contains("Content-Security-Policy:") {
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
    let mut v = vec![];
    if body.is_empty() {
        return Some(v);
    }
    for pair in body.split(|b| *b == b'&') {
        if v.len() >= 100 {
            return None;
        }
        let eq = pair.iter().position(|b| *b == b'=')?;
        v.push((decode(&pair[..eq])?, decode(&pair[eq + 1..])?));
    }
    Some(v)
}

fn decode(s: &[u8]) -> Option<String> {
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
    String::from_utf8(o).ok()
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
                assert!(n <= b.len() && r.length <= MAX_BODY);
                crate::auth::good_host(&r.host, "nas", &set);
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
        let s = String::from_utf8(Response::text(200, "abc").bytes(true, false)).unwrap();
        assert!(s.contains("Content-Length: 3") && s.ends_with("\r\n\r\n"));
    }
}

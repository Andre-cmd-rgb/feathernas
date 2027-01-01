//! What Tailscale's program and we say to each other: JSON, one object in each line. The program speaks with strangers, so nothing that it
//! says is believed: every field is looked at, and what does not fit is left out or ends the program.

use feather_common::json::Json;
use feather_common::tailscale::{in_tailnet, Server};
use feather_common::{obj, Res};
use std::io::{self, Read, Write};
use std::net::Ipv4Addr;
use std::os::unix::net::UnixStream;
use std::time::{Duration, Instant};

/// One line
const MOST: usize = 64 * 1024;
/// Everything by which the server knows this NAS again. It is a few KB, and has to fit into the settings together with all others
const MOST_STATE: usize = 32 * 1024;
/// Where people sign in, if there is no other server
const LOGIN: &str = "login.tailscale.com";

/// So many at once, and then one more each time `every` has gone by
pub struct Budget {
    left: u32,
    most: u32,
    every: Duration,
    since: Instant,
}

impl Budget {
    pub fn new(most: u32, every: Duration) -> Budget {
        Budget { left: most, most, every, since: Instant::now() }
    }

    pub fn take(&mut self) -> bool {
        while self.left < self.most && self.since.elapsed() >= self.every {
            self.left += 1;
            self.since += self.every;
        }
        if self.left == self.most {
            self.since = Instant::now();
        }
        let yes = self.left > 0;
        self.left -= yes as u32;
        yes
    }
}

#[derive(Debug, Clone, Default, PartialEq)]
pub struct Status {
    /// A word of the page: `starting`, `login`, `approval`, `connected`, `expired`
    pub state: &'static str,
    /// It has ended its work, and does not say that it will begin again
    pub stopped: bool,
    pub url: String,
    pub address: Option<Ipv4Addr>,
    pub name: String,
    pub account: String,
    pub expires: u64,
    pub online: bool,
    pub problem: String,
}

#[derive(Debug, PartialEq)]
pub enum Said {
    Store(u64, Json),
    Status(Box<Status>),
    /// `Some`: why the server does not know about it
    Out(Option<String>),
}

/// A link that the page may offer. Everything else could send the owner to a page that only looks like the right one
fn link(url: &str, server: Option<&Server>) -> bool {
    let (tls, rest) = match url.split_once("://") {
        Some(("https", r)) => (true, r),
        Some(("http", r)) => (false, r),
        _ => return false,
    };
    let end = rest.find(['/', '?', '#']).unwrap_or(rest.len());
    let (host, port) = rest[..end].split_once(':').unwrap_or((&rest[..end], ""));
    url.len() <= 1000
        && url.bytes().all(|b| b.is_ascii_alphanumeric() || b"-._~:/?#&=+%,;!*".contains(&b))
        && port.bytes().all(|b| b.is_ascii_digit())
        && ((tls && port.is_empty() && host == LOGIN) || server.is_some_and(|s| host.eq_ignore_ascii_case(&s.host) && (tls || !s.tls)))
}

/// One line for people, without anything that is not a plain letter or sign
fn plain(s: &str, most: usize) -> String {
    s.chars().filter(|c| !c.is_control() && !('\u{200b}'..='\u{206f}').contains(c)).take(most).collect::<String>().trim().to_string()
}

fn status(j: &Json, server: Option<&Server>) -> Option<Status> {
    let text = |k: &str| j.get(k).as_str().unwrap_or("");
    let (state, stopped) = match j.get("state").as_str()? {
        "starting" => ("starting", false),
        "login" => ("login", false),
        "approval" => ("approval", false),
        "connected" => ("connected", false),
        "expired" => ("expired", false),
        "stopped" => ("starting", true),
        _ => return None,
    };
    let mut s = Status { state, stopped, online: j.get("online").as_bool() == Some(true), problem: plain(text("problem"), 200), ..Default::default() };
    if link(text("url"), server) {
        s.url = text("url").into();
    } else if !text("url").is_empty() {
        s.problem = "Tailscale has sent a link that leads somewhere else, so it is not shown.".into();
    }
    s.address = text("address").parse().ok().filter(|a| in_tailnet(*a) && *a != Ipv4Addr::new(100, 100, 100, 100));
    if state == "connected" && s.address.is_none() {
        s.state = "starting";
        s.problem = "Tailscale has given the NAS an address that cannot be used.".into();
    }
    let name = text("name");
    if name.len() <= 253 && name.bytes().all(|b| b.is_ascii_lowercase() || b.is_ascii_digit() || b"-.".contains(&b)) {
        s.name = name.into();
    }
    s.account = plain(text("account"), 128);
    // Nobody makes a login for a thousand years
    s.expires = j.get("expires").as_u64().filter(|n| *n < 32_503_680_000).unwrap_or(0);
    Some(s)
}

/// Names, and what belongs to them in Base64
pub fn is_state(j: &Json) -> bool {
    let Json::Obj(all) = j else { return false };
    let value = |v: &Json| v.as_str().is_some_and(|v| v.bytes().all(|b| b.is_ascii_alphanumeric() || b"+/=".contains(&b)));
    let key = |k: &str| (1..=200).contains(&k.len()) && k.bytes().all(|b| b.is_ascii_graphic());
    all.len() <= 100 && all.iter().all(|(k, v)| key(k) && value(v)) && j.text().len() <= MOST_STATE
}

/// `None`: nothing that we know. Then the program is not ours, or somebody else has taken it over
pub fn read(line: &[u8], server: Option<&Server>) -> Option<Said> {
    let j = Json::parse(std::str::from_utf8(line).ok()?)?;
    if let Some(n) = j.get("store").as_u64() {
        return is_state(j.get("state")).then(|| Said::Store(n, j.get("state").clone()));
    }
    if let Some(done) = j.get("out").as_bool() {
        return Some(Said::Out((!done).then(|| plain(j.get("problem").as_str().unwrap_or(""), 200))));
    }
    status(j.get("status"), server).map(|s| Said::Status(Box::new(s)))
}

/// Our end of the connection
pub struct Line {
    s: UnixStream,
    buf: Vec<u8>,
    budget: Budget,
}

impl Line {
    pub fn new(s: UnixStream) -> io::Result<Line> {
        // A program that does not listen must not hold us up
        s.set_write_timeout(Some(Duration::from_secs(5)))?;
        s.set_read_timeout(Some(Duration::from_secs(1)))?;
        Ok(Line { s, buf: vec![], budget: Budget::new(120, Duration::from_secs(1)) })
    }

    pub fn socket(&self) -> &UnixStream {
        &self.s
    }

    fn send(&mut self, j: &Json) -> Res<()> {
        let r = self.s.write_all(format!("{}\n", j.text()).as_bytes());
        r.map_err(|_| "The program for Tailscale does not listen any more.".into())
    }

    pub fn start(&mut self, name: &str, server: Option<&Server>, port: u16, state: Json) -> Res<()> {
        let server = server.map_or(String::new(), Server::text);
        self.send(&obj! { "start": obj! { "name": Json::str(name), "server": Json::Str(server), "port": Json::num(port), "state": state } })
    }

    pub fn stored(&mut self, n: u64, error: Option<&str>) -> Res<()> {
        self.send(&match error {
            None => obj! { "stored": Json::num(n) },
            Some(e) => obj! { "stored": Json::num(n), "error": Json::str(e) },
        })
    }

    pub fn ask(&mut self, what: &str) -> Res<()> {
        self.send(&obj! { "do": Json::str(what) })
    }

    /// After `poll` has said that there is something. Returns what is complete
    pub fn read(&mut self, server: Option<&Server>) -> Res<Vec<Said>> {
        let mut b = [0; 16 * 1024];
        let n = match self.s.read(&mut b) {
            Ok(0) => return Err("The program for Tailscale has ended.".into()),
            Ok(n) => n,
            Err(e) if matches!(e.kind(), io::ErrorKind::WouldBlock | io::ErrorKind::Interrupted) => return Ok(vec![]),
            Err(_) => return Err("The program for Tailscale has ended.".into()),
        };
        self.buf.extend(&b[..n]);
        let mut said = vec![];
        while let Some(end) = self.buf.iter().position(|b| *b == b'\n') {
            let line: Vec<u8> = self.buf.drain(..=end).collect();
            if !self.budget.take() {
                return Err("The program for Tailscale does not stop talking.".into());
            }
            said.push(read(&line[..end], server).filter(|_| end <= MOST).ok_or("The program for Tailscale says something that nobody understands.")?);
        }
        if self.buf.len() > MOST {
            return Err("The program for Tailscale says something that nobody understands.".into());
        }
        Ok(said)
    }
}

/// What the program writes as messages gets into the log of the system, but not without an end, and nothing that says who or where somebody is
pub struct Notes {
    buf: Vec<u8>,
    budget: Budget,
    /// It has crashed and said why. What comes now is only where it was
    over: bool,
}

impl Notes {
    pub fn new() -> Notes {
        Notes { buf: vec![], budget: Budget::new(40, Duration::from_secs(60)), over: false }
    }

    /// False: nothing will come any more
    pub fn read(&mut self, from: &mut impl Read) -> bool {
        let mut b = [0; 4096];
        let n = match from.read(&mut b) {
            Ok(0) => return false,
            Ok(n) => n,
            Err(e) => return e.kind() == io::ErrorKind::Interrupted,
        };
        self.buf.extend(&b[..n]);
        while let Some(end) = self.buf.iter().position(|b| *b == b'\n') {
            let line: Vec<u8> = self.buf.drain(..=end).collect();
            if let Some(text) = self.line(&line[..end.min(1000)]) {
                feather_common::log!("tailscale: {text}");
            }
        }
        // Somebody writes without an end of the line: it is thrown away
        if self.buf.len() > 4096 {
            self.buf.clear();
        }
        true
    }

    fn line(&mut self, line: &[u8]) -> Option<String> {
        self.over |= line.starts_with(b"goroutine ") || line.starts_with(b"runtime stack:");
        let text = harmless(&String::from_utf8_lossy(line));
        (!text.is_empty() && !self.over && self.budget.take()).then(|| text.trim_start_matches("tailscale: ").to_string())
    }
}

fn harmless(line: &str) -> String {
    let secret = |w: &str| {
        w.contains(['@', '[']) && !w.contains('(') || w.contains("://") || w.contains(".ts.net") || w.contains("key:")
            || w.matches(':').count() >= 3 || (w.matches('.').count() >= 3 && w.contains(|c: char| c.is_ascii_digit()))
    };
    let words: Vec<&str> = line.split_whitespace().map(|w| if secret(w) { "..." } else { w }).collect();
    words.join(" ").chars().filter(|c| (' '..='~').contains(c)).take(200).collect()
}

#[cfg(test)]
mod tests {
    use super::*;

    fn own() -> Server {
        Server::parse("http://192.168.1.5:8080").unwrap()
    }

    fn st(text: &str) -> Option<Status> {
        match read(format!("{{\"status\":{text}}}").as_bytes(), None) {
            Some(Said::Status(s)) => Some(*s),
            _ => None,
        }
    }

    #[test]
    fn links() {
        let (tls, own) = (Server::parse("https://head.example.org:8443").unwrap(), own());
        assert!(link("https://login.tailscale.com/a/0123abcd", None) && link("https://login.tailscale.com/a/0123abcd", Some(&own)));
        assert!(link("http://192.168.1.5:8080/register/x?a=b", Some(&own)) && link("https://Head.example.org:8443/register/x", Some(&tls)));
        for bad in [
            "", "/a", "http://login.tailscale.com/a", "https://login.tailscale.com.example.org/a", "https://login.tailscale.com@example.org/",
            "https://example.org/https://login.tailscale.com", "https://login.tailscale.com:444/a", "https://login.tailscale.com/a b", "javascript:alert(1)",
            "https://login.tailscale.com/\"><script>", "https://login.tailscale.com\\@example.org/", "https://login.tailscale.com/a\n", "https://LOGIN.tailscale.com/a",
            "http://192.168.1.5:8080/x", "https://login.tailscale.com/\u{202e}", "https:///a", "https://example.org?login.tailscale.com",
        ] {
            assert!(!link(bad, None), "{bad}");
        }
        assert!(!link("http://head.example.org:8443/x", Some(&tls)), "the server itself has encryption");
        assert!(!link("http://192.168.1.50:8080/x", Some(&own)) && !link("http://192.168.1.5:80a/x", Some(&own)));
        assert!(!link(&format!("https://login.tailscale.com/{}", "a".repeat(1000)), None));
    }

    #[test]
    fn what_is_believed() {
        let s = st(r#"{"state":"connected","url":"","address":"100.101.102.103","name":"nas.tail1234.ts.net","account":"anna@example.org","expires":1900000000,"online":true,"problem":""}"#).unwrap();
        assert_eq!((s.state, s.address, s.name.as_str(), s.account.as_str()), ("connected", Some(Ipv4Addr::new(100, 101, 102, 103)), "nas.tail1234.ts.net", "anna@example.org"));
        assert!(s.online && s.expires == 1_900_000_000 && s.problem.is_empty());
        for a in ["192.168.1.5", "100.100.100.100", "100.128.0.1", "100.63.0.1", "127.0.0.1", "8.8.8.8", "", "100.64.0.1/10", "fd7a::1", "100.064.0.1"] {
            let s = st(&format!(r#"{{"state":"connected","address":"{a}"}}"#)).unwrap();
            assert!(s.state == "starting" && s.address.is_none() && !s.problem.is_empty(), "{a}");
        }
        for (name, good) in [("nas", true), ("NAS", false), ("a b", false), ("a/b", false), ("<b>", false), ("", true)] {
            assert_eq!(st(&format!(r#"{{"state":"login","name":"{name}"}}"#)).unwrap().name == name, good, "{name}");
        }
        assert_eq!(st(&format!(r#"{{"state":"login","name":"{}"}}"#, "a".repeat(254))).unwrap().name, "");
        let s = st(&format!(r#"{{"state":"login","account":"a\u0007\u202eb{}","problem":"x\ny","expires":1e30,"url":"https://example.org/"}}"#, "c".repeat(900))).unwrap();
        assert!(s.account.starts_with("abc") && s.account.len() == 128 && s.expires == 0 && s.url.is_empty() && s.problem.contains("somewhere else"));
        let s = st(r#"{"state":"stopped"}"#).unwrap();
        assert!(s.stopped && s.state == "starting");
        assert!(st(r#"{"state":"failed"}"#).is_none() && st("{}").is_none() && st("[]").is_none());
    }

    #[test]
    fn lines_that_end_it() {
        let ok = |t: &str| read(t.as_bytes(), None);
        assert_eq!(ok(r#"{"out":true}"#), Some(Said::Out(None)));
        assert_eq!(ok(r#"{"out":false,"problem":"No answer."}"#), Some(Said::Out(Some("No answer.".into()))));
        assert!(matches!(ok(r#"{"store":7,"state":{"_machinekey":"AAAA/+=="}}"#), Some(Said::Store(7, _))));
        for bad in [
            "", "x", "[]", "{}", "7", r#"{"store":7}"#, r#"{"store":7,"state":[]}"#, r#"{"store":7,"state":{"a":1}}"#, r#"{"store":7,"state":{"a":"b c"}}"#,
            r#"{"store":7,"state":{"":"AA"}}"#, r#"{"store":7,"state":{"a\n":"AA"}}"#, r#"{"store":-1,"state":{}}"#, r#"{"hello":1}"#, r#"{"status":7}"#, r#"{"out":1}"#,
        ] {
            assert_eq!(ok(bad), None, "{bad}");
        }
        assert_eq!(read(b"{\"out\":true,\"x\":\"\xff\"}", None), None);
        let big = |n: usize| format!(r#"{{"store":1,"state":{{"a":"{}"}}}}"#, "A".repeat(n));
        assert!(ok(&big(MOST_STATE - 10)).is_some() && ok(&big(MOST_STATE)).is_none());
    }

    #[test]
    fn a_line_in_pieces_and_one_without_end() {
        let pair = || {
            let (a, b) = UnixStream::pair().unwrap();
            (Line::new(a).unwrap(), b)
        };
        let (mut l, mut them) = pair();
        them.write_all(b"{\"out\":").unwrap();
        assert!(l.read(None).unwrap().is_empty());
        them.write_all(b"true}\n{\"out\":false}\n{\"o").unwrap();
        assert_eq!(l.read(None).unwrap(), [Said::Out(None), Said::Out(Some(String::new()))]);
        drop(them);
        assert!(l.read(None).unwrap_err().contains("ended"));
        let (mut l, mut them) = pair();
        let t = std::thread::spawn(move || _ = them.write_all(&vec![b'x'; 200_000]));
        let e = (0..20).find_map(|_| l.read(None).err()).expect("it has to end");
        assert!(e.contains("nobody understands"));
        drop(l);
        t.join().unwrap();
        let (mut l, mut them) = pair();
        let t = std::thread::spawn(move || (0..500).for_each(|_| _ = them.write_all(b"{\"out\":true}\n")));
        let e = (0..500).find_map(|_| l.read(None).err()).expect("it has to end");
        assert!(e.contains("does not stop"), "{e}");
        drop(l);
        t.join().unwrap();
    }

    #[test]
    fn what_gets_into_the_log() {
        assert_eq!(harmless("dial tcp 203.0.113.9:443: connect: refused"), "dial tcp ... connect: refused");
        assert_eq!(harmless("open https://login.tailscale.com/a/12 for anna@example.org on nas.tail1.ts.net nodekey:12ab"), "open ... for ... on ... ...");
        assert_eq!(harmless("no way to fd7a:115c:a1e0::1 from 02:00:00:00:00:01"), "no way to ... from ...");
        assert_eq!(harmless("main.main() /src/main.go:12 \u{1b}[31m +0x1d"), "main.main() /src/main.go:12 ... +0x1d");
        let mut n = Notes::new();
        assert!(n.read(&mut &vec![b'x'; 4096][..]) && n.read(&mut &vec![b'x'; 4096][..]));
        assert!(n.buf.len() <= 4096 && !n.read(&mut &b""[..]));
        // Go has ended the program
        let said: Vec<_> = ["tailscale: The tunnel is gone", "panic: no answer from 192.168.1.5:443", "", "goroutine 76 [running]:", "main.main()", "panic: another"].iter().filter_map(|l| n.line(l.as_bytes())).collect();
        assert_eq!(said, ["The tunnel is gone", "panic: no answer from ..."]);
    }

    #[test]
    fn a_budget() {
        let mut b = Budget::new(3, Duration::from_secs(1000));
        assert_eq!([b.take(), b.take(), b.take(), b.take()], [true, true, true, false]);
        b.since = Instant::now().checked_sub(Duration::from_secs(2500)).unwrap();
        assert_eq!([b.take(), b.take(), b.take()], [true, true, false]);
    }
}

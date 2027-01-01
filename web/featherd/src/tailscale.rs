//! What the page learns about Tailscale. `feather-ctl tailscale run` writes it to `/run/feather/tailscale.json`. Much of it comes from a
//! program that talks to the internet all day, and a browser opens the link in it. So every field is looked at here once more, and
//! nothing else gets to the page.

use feather_common::json::Json;
use feather_common::util::read_small;
use feather_common::obj;
use std::io::ErrorKind::NotFound;
use std::net::Ipv4Addr;
use std::path::Path;

/// The real one has less than 2 KB
const MOST: u64 = 8192;
const STATES: [&str; 8] = ["loading", "waiting", "starting", "login", "approval", "connected", "expired", "failed"];
/// This many seconds before the key ends, the page begins to say so
const SOON: u64 = 14 * 86400;
const DAMAGED: &str = "The NAS cannot say how it is. Switch it off and on again.";
const STRANGE_LINK: &str = "The link to sign in leads to a strange place, so it is not shown here. Switch it off and on again.";

#[derive(Debug, Default, Clone, PartialEq)]
pub struct Tailnet {
    pub on: bool,
    state: &'static str,
    text: String,
    url: String,
    /// Where the NAS is in the tailnet. Only there are visitors from it let in
    pub address: Option<Ipv4Addr>,
    /// Its name there, or empty
    pub name: String,
    account: String,
    expires: u64,
    online: bool,
    server: String,
}

/// 100.64.0.0/10. Some internet providers use the same addresses, so one of them alone says nothing about who it is
pub fn in_tailnet(a: Ipv4Addr) -> bool {
    a.octets()[0] == 100 && a.octets()[1] & 0xc0 == 64
}

/// Whether it is `https`, and the host of an address. What a browser could take for another host than we do is none at all
fn host_of(url: &str) -> Option<(bool, String)> {
    let safe = url.starts_with("https://");
    let rest = url.strip_prefix(if safe { "https://" } else { "http://" })?;
    let good = |b: u8| b.is_ascii_alphanumeric() || b"-._~:/?#[]@!$&'()*+,;=%".contains(&b);
    if url.len() > 1000 || !url.bytes().all(good) {
        return None;
    }
    let place = rest.split(['/', '?', '#']).next()?;
    let (host, port) = place.split_once(':').unwrap_or((place, "1"));
    let fine = !host.is_empty() && host.bytes().all(|b| b.is_ascii_alphanumeric() || b".-".contains(&b)) && port.parse::<u16>().is_ok();
    fine.then(|| (safe, host.to_ascii_lowercase()))
}

/// Somebody signs in there. So it has to be Tailscale itself or the server that the owner has chosen, and without `https` only if
/// that one has none
fn good_link(url: &str, server: &str) -> bool {
    let Some((safe, host)) = host_of(url) else { return false };
    let ours = host_of(server);
    (safe && host == "login.tailscale.com") || ours.is_some_and(|(tls, h)| h == host && (safe || !tls))
}

/// A text for people, or nothing: also no signs that turn the direction of writing or that nobody sees
fn words(j: &Json, most: usize) -> String {
    let hidden = |c: char| c.is_control() || matches!(c, '\u{ad}' | '\u{200b}'..='\u{200f}' | '\u{2028}'..='\u{202e}' | '\u{2060}'..='\u{206f}' | '\u{feff}');
    j.as_str().map(str::trim).filter(|s| s.chars().count() <= most && !s.contains(hidden)).unwrap_or("").to_string()
}

fn good_name(s: &str) -> bool {
    let part = |p: &str| (1..=63).contains(&p.len()) && p.bytes().all(|b| b.is_ascii_lowercase() || b.is_ascii_digit() || b == b'-');
    s.len() <= 253 && s.split('.').all(part) && s.parse::<Ipv4Addr>().is_err()
}

impl Tailnet {
    /// `None`: a system without it, or it has never run since the start
    pub fn read(file: &Path) -> Option<Tailnet> {
        match read_small(file, MOST) {
            Err(e) if e.kind() == NotFound => None,
            t => Some(t.ok().and_then(|t| Tailnet::parse(&t)).unwrap_or_else(|| Tailnet::failed(DAMAGED))),
        }
    }

    fn failed(text: &str) -> Tailnet {
        Tailnet { on: true, state: "failed", text: text.into(), ..Default::default() }
    }

    pub fn parse(text: &str) -> Option<Tailnet> {
        let j = Json::parse(text)?;
        if !j.get("on").as_bool()? {
            return Some(Tailnet::default());
        }
        let state = *STATES.iter().find(|s| j.get("state").as_str() == Some(s))?;
        let server = j.get("server").as_str().filter(|s| host_of(s).is_some()).unwrap_or("");
        let address = j.get("address").as_str().and_then(|a| a.parse().ok());
        let mut t = Tailnet {
            on: true,
            state,
            text: words(j.get("text"), 500),
            url: j.get("url").as_str().unwrap_or("").into(),
            // That one belongs to Tailscale's own name server
            address: address.filter(|a| in_tailnet(*a) && a.octets() != [100, 100, 100, 100]),
            name: j.get("name").as_str().filter(|n| good_name(n)).unwrap_or("").into(),
            account: words(j.get("account"), 128),
            expires: j.get("expires").as_u64().filter(|e| *e < 100_000_000_000).unwrap_or(0),
            online: j.get("online").as_bool() == Some(true),
            server: server.into(),
        };
        if state == "connected" && t.address.is_none() {
            return Some(Tailnet::failed("It says that it is connected, but not at which address."));
        }
        if !t.url.is_empty() && !good_link(&t.url, server) {
            t.url.clear();
            t.text = STRANGE_LINK.into();
            if state != "connected" {
                t.state = "failed";
            }
        }
        // It is worth as much as a password until somebody has used it, so it is only there while somebody needs it
        if !["login", "expired", "connected"].contains(&t.state) {
            t.url.clear();
        }
        if t.state == "failed" && t.text.is_empty() {
            t.text = DAMAGED.into();
        }
        Some(t)
    }

    /// What needs attention, as a whole sentence and what to do. Else nothing
    fn worry(&self, now: u64) -> String {
        let left = self.expires.saturating_sub(now);
        match self.state {
            "failed" => format!("Tailscale does not work. {}", self.text),
            "expired" => "The key of the NAS for Tailscale has ended. Nobody reaches it from outside until you sign in again.".into(),
            "connected" if self.expires > 0 && left < SOON => {
                let when = match left / 86400 {
                    0 => "within a day".to_string(),
                    1 => "in 1 day".to_string(),
                    n => format!("in {n} days"),
                };
                format!("The key of the NAS for Tailscale ends {when}. Renew it, or nobody reaches the NAS from outside after that.")
            }
            _ => String::new(),
        }
    }

    /// `here`: this visitor has come through it, with a number instead of a name, and what the address at home is
    pub fn json(&self, now: u64, here: Option<(bool, String)>) -> Json {
        let worry = self.worry(now);
        let says = match self.state {
            _ if !self.on => "Off",
            "loading" | "waiting" | "starting" => "Loading",
            "login" => "Sign in",
            "connected" if worry.is_empty() => "Connected",
            _ => "Needs attention",
        };
        let address = self.address.map_or(String::new(), |a| a.to_string());
        let (number, home) = here.clone().unwrap_or_default();
        let way = if number || self.name.is_empty() { &address } else { &self.name };
        obj! {
            "on": Json::Bool(self.on),
            "state": Json::str(self.state),
            "text": Json::str(&self.text),
            "url": Json::str(&self.url),
            "name": Json::str(&self.name),
            "account": Json::str(&self.account),
            "expires": Json::num(self.expires),
            "online": Json::Bool(self.online),
            "server": Json::str(&self.server),
            // In words, because the page has no room left
            "says": Json::str(says),
            "worry": Json::Str(worry),
            "here": Json::str(if here.is_some() { way } else { "" }),
            "home": Json::Str(home),
            "address": Json::Str(address),
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::fs;

    const LINK: &str = "https://login.tailscale.com/a/1de0de0de0de0";

    /// A good one, with these fields instead
    fn with(more: &[(&str, Json)]) -> String {
        let mut j = obj! {
            "on": Json::Bool(true), "state": Json::str("connected"), "text": Json::str(""), "url": Json::str(""), "address": Json::str("100.100.1.2"),
            "name": Json::str("nas.tail1234.ts.net"), "account": Json::str("you@example.com"), "expires": Json::num(0u64), "online": Json::Bool(true),
            "server": Json::str(""),
        };
        let Json::Obj(o) = &mut j else { unreachable!() };
        for (k, v) in more {
            o.retain(|(n, _)| n != k);
            o.push((k.to_string(), v.clone()));
        }
        j.text()
    }

    fn get(more: &[(&str, Json)]) -> Tailnet {
        Tailnet::parse(&with(more)).unwrap()
    }

    #[test]
    fn a_good_one() {
        let t = get(&[]);
        assert_eq!((t.state, t.address, t.name.as_str(), t.account.as_str()), ("connected", Some([100, 100, 1, 2].into()), "nas.tail1234.ts.net", "you@example.com"));
        let j = t.json(1000, None);
        for (k, v) in [("says", "Connected"), ("worry", ""), ("here", ""), ("home", ""), ("address", "100.100.1.2"), ("state", "connected")] {
            assert_eq!(j.get(k).as_str(), Some(v), "{k}");
        }
        // Somebody who has come through it goes on with what they have opened: with its name, or with a number if they have no names
        let here = |number| t.json(1000, Some((number, "192.168.1.20".into()))).get("here").as_str().map(str::to_string);
        assert_eq!((here(false).as_deref(), here(true).as_deref()), (Some("nas.tail1234.ts.net"), Some("100.100.1.2")));
        assert_eq!(Tailnet::parse(r#"{"on":false}"#), Some(Tailnet::default()));
        assert_eq!(Tailnet::default().json(1000, None).get("says").as_str(), Some("Off"));
    }

    #[test]
    fn damaged() {
        let good = with(&[]);
        for t in ["", "{", "[]", "null", "7", "{}", r#"{"on":1}"#, r#"{"on":"true"}"#, r#"{"on":true}"#, r#"{"on":true,"state":"hacked"}"#, r#"{"on":true,"state":7}"#, &good[..good.len() / 2]] {
            assert_eq!(Tailnet::parse(t), None, "{t}");
        }
        // Everything else may be missing or of another kind
        for state in STATES {
            for v in [Json::Null, Json::num(7u64), Json::Bool(true), Json::Arr(vec![]), obj! { "a": Json::Null }, Json::str("\u{0}\u{202e}<script>\"'")] {
                let all: Vec<_> = ["text", "url", "address", "name", "account", "expires", "online", "server"].map(|k| (k, v.clone())).into();
                let mut all = all;
                all.push(("state", Json::str(state)));
                let t = get(&all);
                assert_eq!((t.url.as_str(), t.address, t.name.as_str(), t.account.as_str(), t.server.as_str()), ("", None, "", "", ""), "{state} {v:?}");
                assert!(t.state != "connected" && (t.state != "failed" || !t.text.is_empty()), "{state} {v:?}");
            }
        }
    }

    #[test]
    fn files() {
        let dir = std::env::temp_dir().join(format!("featherd-tailscale-{}", std::process::id()));
        fs::create_dir_all(&dir).unwrap();
        let file = dir.join("tailscale.json");
        assert_eq!(Tailnet::read(&file), None, "a system without it");
        fs::write(&file, with(&[])).unwrap();
        assert_eq!(Tailnet::read(&file).unwrap().state, "connected");
        // Neither too much nor nonsense is taken for "off", and nobody is let in because of it
        let huge = with(&[("more", Json::str("x".repeat(MOST as usize)))]);
        for bad in [huge.as_bytes(), b"", b"\xff\xfe{}", "[".repeat(8000).as_bytes(), &vec![b' '; 5_000_000]] {
            fs::write(&file, bad).unwrap();
            let t = Tailnet::read(&file).unwrap();
            assert_eq!((t.on, t.state, t.text.as_str(), t.address), (true, "failed", DAMAGED, None));
        }
        fs::remove_file(&file).unwrap();
        fs::create_dir(&file).unwrap();
        assert_eq!(Tailnet::read(&file).unwrap().state, "failed");
        fs::remove_dir_all(&dir).unwrap();
    }

    #[test]
    fn links() {
        let (own, plain) = ("https://vpn.example.com", "http://192.168.1.9:8080");
        for (url, server) in [(LINK, ""), (LINK, own), ("https://vpn.example.com/register/x?y=1", own), ("https://192.168.1.9/a", plain), ("http://192.168.1.9:8080/register/x", plain)] {
            assert!(good_link(url, server), "{url} {server}");
            let t = get(&[("state", Json::str("login")), ("url", Json::str(url)), ("server", Json::str(server))]);
            assert_eq!((t.state, t.url.as_str()), ("login", url));
        }
        for (url, server) in [
            ("http://login.tailscale.com/a/1", ""), ("http://login.tailscale.com/a/1", own), ("http://login.tailscale.com/a/1", plain), ("https://evil.com/a", ""),
            ("https://login.tailscale.com.evil.com/a", ""), ("https://login.tailscale.com@evil.com/a", ""), ("https://evil.com#login.tailscale.com", ""),
            ("https://evil.com/login.tailscale.com", ""), ("https://evil.com\\@login.tailscale.com/", ""), ("https://login.tailscale.com\\.evil.com/", ""),
            ("https://x:y@login.tailscale.com/", ""), ("https://login.tailscale.com:x/", ""), ("https://login.tailscale.com:99999/", ""), ("https:///login.tailscale.com", ""),
            ("https:login.tailscale.com", ""), ("//login.tailscale.com", ""), ("javascript:alert(1)//https://login.tailscale.com", ""), (" https://login.tailscale.com/", ""),
            ("https://login.tailscale.com/a\n", ""), ("https://login.tailscale.com/a b", ""), ("https://login.tailscale.com/\u{202e}", ""), ("https://logın.tailscale.com/", ""),
            ("HTTPS://login.tailscale.com/", ""), ("http://vpn.example.com/a", own), ("https://vpn.example.com/a", ""), ("https://other.example.com/a", own), ("http://192.168.1.10/a", plain),
        ] {
            assert!(!good_link(url, server), "{url} {server}");
            let t = get(&[("state", Json::str("login")), ("url", Json::str(url)), ("server", Json::str(server))]);
            assert_eq!((t.state, t.url.as_str(), t.text.as_str()), ("failed", "", STRANGE_LINK));
        }
        assert!(!good_link(&format!("{LINK}{}", "a".repeat(1000)), ""));
        // While the NAS is connected, a strange link does not make more of it than that
        let t = get(&[("url", Json::str("https://evil.com/"))]);
        assert_eq!((t.state, t.url.as_str(), t.text.as_str()), ("connected", "", STRANGE_LINK));
        // Where nobody needs it, it is not shown
        for (state, there) in [("loading", false), ("starting", false), ("approval", false), ("failed", false), ("login", true), ("expired", true), ("connected", true)] {
            assert_eq!(get(&[("state", Json::str(state)), ("url", Json::str(LINK))]).url.is_empty(), !there, "{state}");
        }
    }

    #[test]
    fn names_and_addresses() {
        for a in ["100.63.255.255", "100.128.0.0", "100.100.100.100", "192.168.1.5", "8.8.8.8", "fd7a:115c:a1e0::1", "::ffff:100.100.1.2", "100.100.1.2/32", "100.100.1", " 100.100.1.2", ""] {
            let t = get(&[("address", Json::str(a))]);
            assert_eq!((t.address, t.state), (None, "failed"), "{a}");
        }
        for a in ["100.64.0.0", "100.64.0.1", "100.127.255.255", "100.100.100.101"] {
            assert_eq!(get(&[("address", Json::str(a))]).address, a.parse().ok(), "{a}");
        }
        let long = format!("{}.ts.net", ["a"; 130].join("."));
        for n in ["NAS.ts.net", "nas.ts.net.", ".nas", "na s", "nas/..", "nas:80", "nas\n", "näs", "", "nas..net", "10.0.0.1", "a_b", &long, &"a".repeat(64)] {
            assert_eq!(get(&[("name", Json::str(n))]).name, "", "{n}");
        }
        for n in ["nas", "nas-1.tail1234.ts.net", "a.b"] {
            assert_eq!(get(&[("name", Json::str(n))]).name, n);
        }
        for a in ["a\u{202e}b", "a\u{200b}b", "a\nb", "a\tb", "\u{7f}", "\u{2066}x", &"x".repeat(129)] {
            assert_eq!(get(&[("account", Json::str(a))]).account, "", "{a:?}");
        }
        for a in ["you@example.com", "Jürgen Ö", "github: you", &"ü".repeat(128)] {
            assert_eq!(get(&[("account", Json::str(a))]).account, a);
        }
    }

    #[test]
    fn worries() {
        const NOW: u64 = 1_800_000_000;
        let worry = |more: &[(&str, Json)]| {
            let j = get(more).json(NOW, None);
            (j.get("says").as_str().unwrap().to_string(), j.get("worry").as_str().unwrap().to_string())
        };
        let ends = |left: i64| worry(&[("expires", Json::num((NOW as i64 + left) as u64))]);
        assert_eq!(ends(SOON as i64), ("Connected".into(), String::new()));
        for (left, when) in [(SOON as i64 - 1, "ends in 13 days."), (2 * 86400, "ends in 2 days."), (86400, "ends in 1 day."), (86399, "ends within a day."), (0, "ends within a day."), (-100, "ends within a day.")] {
            let (says, text) = ends(left);
            assert!(says == "Needs attention" && text.contains(when), "{left} {text}");
        }
        assert_eq!(worry(&[]).1, "", "a key that never ends");
        let (says, text) = worry(&[("state", Json::str("failed")), ("text", Json::str("The NAS has no internet."))]);
        assert_eq!((says.as_str(), text.as_str()), ("Needs attention", "Tailscale does not work. The NAS has no internet."));
        assert!(worry(&[("state", Json::str("expired"))]).1.contains("has ended"));
        // To sign in is something to do, but nothing to worry about
        assert_eq!(worry(&[("state", Json::str("login"))]), ("Sign in".into(), String::new()));
        assert_eq!(worry(&[("state", Json::str("approval"))]), ("Needs attention".into(), String::new()));
    }
}

//! Tailscale: its one settings file, and the server that somebody may run himself instead of Tailscale's own. The service is in
//! `feather-ctl/src/tailscale`.

use crate::{Msg, Res};
use std::net::Ipv4Addr;

/// Exists if this image knows the part
pub const KIND: &str = "/usr/lib/feather/parts/tailscale";
pub const CONF: &str = "/etc/feather/tailscale.conf";
/// Who the NAS is in the tailnet. Whoever has this is the NAS there
pub const IDENTITY: &str = "/etc/feather/tailscale.state";
/// For the page: how it is. Whoever knows the link in it can take the NAS into a tailnet, so only root and featherd read it
pub const STATUS: &str = "/run/feather/tailscale.json";

const BAD: Msg = Msg::Borrowed("Write the server as https://NAME, or as http://ADDRESS if it is in your home, for example http://192.168.1.5:8080.");

/// The addresses that Tailscale gives to devices: 100.64.0.0/10. Some internet providers use the same ones, so one of them alone says
/// nothing about who it is
pub fn in_tailnet(a: Ipv4Addr) -> bool {
    let [a, b, ..] = a.octets();
    a == 100 && b & 0xc0 == 64
}

/// A control server, such as Headscale
#[derive(Debug, Clone, PartialEq)]
pub struct Server {
    pub tls: bool,
    /// A name or an address, in small letters
    pub host: String,
    pub port: u16,
}

impl Server {
    /// Without a path, a user or anything else behind it: the program adds its own. Only an address at home may go without encryption.
    pub fn parse(url: &str) -> Res<Server> {
        let (tls, rest) = match url.split_once("://") {
            Some(("https", r)) => (true, r),
            Some(("http", r)) => (false, r),
            _ => return Err(BAD),
        };
        let rest = rest.strip_suffix('/').unwrap_or(rest);
        let (host, port) = match rest.split_once(':') {
            Some((h, p)) if !p.starts_with(['+', '0']) => (h, p.parse().map_err(|_| BAD)?),
            Some(_) => return Err(BAD),
            None => (rest, if tls { 443 } else { 80 }),
        };
        let label = |l: &str| {
            (1..=63).contains(&l.len()) && l.bytes().all(|b| b.is_ascii_alphanumeric() || b == b'-') && !l.starts_with('-') && !l.ends_with('-')
        };
        let host = host.to_ascii_lowercase();
        if host.len() > 253 || !host.split('.').all(label) {
            return Err(BAD);
        }
        let s = Server { tls, host, port };
        // Something like 1.2.3 or 10.0.0.300 would be read as an address by one program and as a name by another
        let digits = s.host.rsplit('.').next().is_some_and(|l| l.bytes().all(|b| b.is_ascii_digit()));
        match s.address() {
            Some(a) if a.is_loopback() || a.is_unspecified() || a.is_multicast() || a.is_broadcast() || in_tailnet(a) => Err(BAD),
            Some(a) if !tls && !(a.is_private() || a.is_link_local()) => Err(BAD),
            None if !tls || digits => Err(BAD),
            _ => Ok(s),
        }
    }

    /// If it is an address and not a name
    pub fn address(&self) -> Option<Ipv4Addr> {
        self.host.parse().ok()
    }

    pub fn text(&self) -> String {
        let (scheme, usual) = if self.tls { ("https", 443) } else { ("http", 80) };
        if self.port == usual { format!("{scheme}://{}", self.host) } else { format!("{scheme}://{}:{}", self.host, self.port) }
    }
}

#[derive(Debug, Clone, Default, PartialEq)]
pub struct Conf {
    pub on: bool,
    /// As it stands in the file, or empty. See `server`
    pub url: String,
}

impl Conf {
    pub fn parse(text: &str) -> Conf {
        let mut c = Conf::default();
        for (k, v) in text.lines().filter_map(|l| l.split_once('=')) {
            match k.trim() {
                "on" => c.on = v.trim() == "yes",
                "server" => c.url = v.trim().to_string(),
                _ => {}
            }
        }
        c
    }

    pub fn text(&self) -> String {
        let server = if self.url.is_empty() { String::new() } else { format!("server = {}\n", self.url) };
        format!("# Tailscale. Changed on the page\non = {}\n{server}", if self.on { "yes" } else { "no" })
    }

    /// `None`: Tailscale's own. One that cannot be read is an error, and not Tailscale's: the owner has chosen to keep away from that one
    pub fn server(&self) -> Res<Option<Server>> {
        if self.url.is_empty() { Ok(None) } else { Server::parse(&self.url).map(Some) }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn servers() {
        for (url, text) in [
            ("https://head.example.org", "https://head.example.org"),
            ("https://Head.Example.org:443/", "https://head.example.org"),
            ("https://head.example.org:8443", "https://head.example.org:8443"),
            ("https://headscale", "https://headscale"),
            ("https://203.0.113.9", "https://203.0.113.9"),
            ("http://192.168.1.5:8080", "http://192.168.1.5:8080"),
            ("http://10.1.2.3/", "http://10.1.2.3"),
        ] {
            let s = Server::parse(url).unwrap();
            assert_eq!(s.text(), text);
            assert_eq!(Server::parse(text).unwrap(), s);
        }
        for bad in [
            "", "-", "head.example.org", "ftp://x.org", "https://", "https:///", "https://a/b", "https://a?x", "https://a#x", "https://u@a",
            "https://u:p@a", "https://a:0", "https://a:+1", "https://a:65536", "https://a:", "https://a b", "https://-a", "https://a-", "https://a..b",
            "https://.", "https://[::1]", "https://a\n", "https://a\"b", "https://ä.org", "https://a//", "HTTPS://a", "https://127.0.0.1", "https://0.0.0.0",
            "https://100.64.0.1", "https://100.100.100.100", "https://10.0.0.300", "https://1.2.3", "https://2130706433", "http://head.example.org",
            "http://203.0.113.9", "http://192.168.1.5.example.org", "http://127.0.0.1:8080", "http://100.64.0.1", "https://a\\b",
        ] {
            assert!(Server::parse(bad).is_err(), "{bad:?}");
        }
        assert!(Server::parse(&format!("https://{}", "a.".repeat(127))).is_err());
    }

    #[test]
    fn settings_there_and_back() {
        for url in ["", "http://192.168.1.5:8080"] {
            for on in [true, false] {
                let c = Conf { on, url: url.into() };
                assert_eq!(Conf::parse(&c.text()), c);
                assert_eq!(c.server().unwrap().map(|s| s.text()).unwrap_or_default(), url);
            }
        }
        assert_eq!(Conf::parse(""), Conf::default());
        for half in ["on", "on =", "on = ye", "on = YES", "# on = yes"] {
            assert!(!Conf::parse(half).on, "{half}");
        }
        // Damaged by hand: it can be switched off, and is never taken for Tailscale's own server
        let c = Conf::parse("on = yes\nserver = http://head.example.org\n");
        assert!(c.on && c.server().is_err());
    }

    #[test]
    fn addresses() {
        for (a, yes) in [("100.64.0.0", true), ("100.127.255.255", true), ("100.63.255.255", false), ("100.128.0.0", false), ("10.64.0.1", false)] {
            assert_eq!(in_tailnet(a.parse().unwrap()), yes, "{a}");
        }
    }
}

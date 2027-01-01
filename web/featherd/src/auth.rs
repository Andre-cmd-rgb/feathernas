//! Who may talk to us: host names, sessions, slow-down after wrong passwords, and the button on the
//! front of the NAS during setup. All of it lives in memory only.

use feather_common::settings::Settings;
use feather_common::tailscale::in_tailnet;
use feather_common::util::{hex, random, same, unhex};
use std::io;
use std::net::{IpAddr, Ipv4Addr};
use std::time::{Duration, Instant};

pub const COOKIE: &str = "feather";
/// Stays in a browser that has signed in before, see `password::mark`
pub const KNOWN: &str = "feather-known";
const MAX_SESSIONS: usize = 8;
const MAX_AGE: Duration = Duration::from_secs(12 * 3600);
const MAX_IDLE: Duration = Duration::from_secs(3600);

/// A malicious page can point its own name at our address ("DNS rebinding"). The browser then takes
/// that page for ours. But it still sends the page's name as `Host`, so only our own names pass.
/// Names with other endings can be allowed in feather.conf. `far` is the name in the tailnet, for somebody who has come through it:
/// whole, or only its beginning. Empty for everybody else, so it opens nothing at home.
pub fn good_host(host: &str, name: &str, far: &str, set: &Settings) -> bool {
    let bare = if let Some(rest) = host.strip_prefix('[') {
        // IPv6: "[::1]:80"
        let Some((ip, port)) = rest.split_once(']') else { return false };
        return ip.parse::<std::net::Ipv6Addr>().is_ok() && (port.is_empty() || is_port(port));
    } else {
        match host.split_once(':') {
            Some((h, p)) if p.bytes().all(|b| b.is_ascii_digit()) && !p.is_empty() && p.len() <= 5 => h,
            Some(_) => return false,
            None => host,
        }
    };
    let bare = bare.to_ascii_lowercase();
    // An address cannot be pointed somewhere else
    if bare.parse::<std::net::Ipv4Addr>().is_ok() || bare == "localhost" {
        return true;
    }
    if set.hosts.contains(&bare) {
        return true;
    }
    if !far.is_empty() && (bare == far || far.split('.').next() == Some(&bare)) {
        return true;
    }
    // Endings that nobody can register on the internet
    if name.is_empty() {
        return false;
    }
    match bare.strip_prefix(name) {
        Some("") => true,
        Some(end) => [".local", ".lan", ".home", ".internal", ".home.arpa"].contains(&end),
        None => false,
    }
}

fn is_port(s: &str) -> bool {
    s.strip_prefix(':').is_some_and(|p| (1..=5).contains(&p.len()) && p.bytes().all(|b| b.is_ascii_digit()))
}

/// Who gets an answer at all. `ours` is the address of the NAS in the tailnet, nothing while Tailscale is off. Somebody from there is let
/// in only at exactly that address: at some homes the internet provider has strangers with such addresses at the other end of the cable
pub fn let_in(ip: IpAddr, local: IpAddr, ours: impl FnOnce() -> Option<Ipv4Addr>) -> bool {
    match (through_tailnet(ip), through_tailnet(local)) {
        (true, true) => ours().is_some_and(|a| local.to_canonical() == IpAddr::V4(a)),
        (false, false) => from_home(ip),
        // Nobody from home gets there without Tailscale, and nobody else comes from there
        _ => false,
    }
}

/// Of the address of a visitor, or the one of ours that they have opened
pub fn through_tailnet(ip: IpAddr) -> bool {
    matches!(ip.to_canonical(), IpAddr::V4(a) if in_tailnet(a))
}

/// The page is for the home network. This also holds if a router forwards the port by mistake.
pub fn from_home(ip: IpAddr) -> bool {
    match ip.to_canonical() {
        IpAddr::V4(a) => a.is_private() || a.is_loopback() || a.is_link_local(),
        IpAddr::V6(a) => a.is_loopback() || a.is_unique_local() || a.is_unicast_link_local(),
    }
}

// --- Sessions ------------------------------------------------------------------------------------

struct Session {
    id: [u8; 16],
    token: [u8; 16],
    since: Instant,
    used: Instant,
}

#[derive(Default)]
pub struct Sessions(Vec<Session>);

fn new_id() -> io::Result<[u8; 16]> {
    let mut b = [0; 16];
    random(&mut b)?;
    Ok(b)
}

fn read_id(s: &str) -> Option<[u8; 16]> {
    unhex(s)?.try_into().ok()
}

impl Sessions {
    /// Returns the cookie value and the token that every change must carry.
    pub fn open(&mut self, now: Instant) -> io::Result<(String, String)> {
        self.tidy(now);
        if self.0.len() >= MAX_SESSIONS {
            if let Some(i) = (0..self.0.len()).min_by_key(|i| self.0[*i].used) {
                self.0.remove(i);
            }
        }
        let s = Session { id: new_id()?, token: new_id()?, since: now, used: now };
        let r = (hex(&s.id), hex(&s.token));
        self.0.push(s);
        Ok(r)
    }

    fn tidy(&mut self, now: Instant) {
        self.0.retain(|s| now.duration_since(s.since) < MAX_AGE && now.duration_since(s.used) < MAX_IDLE);
    }

    /// The token of the session named in the `Cookie` header.
    pub fn find(&mut self, cookie: Option<&str>, now: Instant) -> Option<String> {
        self.tidy(now);
        let id = cookie_id(cookie?)?;
        let s = self.0.iter_mut().find(|s| same(&s.id, &id))?;
        s.used = now;
        Some(hex(&s.token))
    }

    pub fn close(&mut self, cookie: Option<&str>) {
        if let Some(id) = cookie.and_then(cookie_id) {
            self.0.retain(|s| !same(&s.id, &id));
        }
    }

    /// After a password change
    pub fn close_others(&mut self, cookie: Option<&str>) {
        let id = cookie.and_then(cookie_id).unwrap_or([0; 16]);
        self.0.retain(|s| same(&s.id, &id));
    }
}

fn cookie_id(header: &str) -> Option<[u8; 16]> {
    let mut hits = header.split(';').filter_map(|p| p.trim().strip_prefix(COOKIE)?.strip_prefix('='));
    let id = read_id(hits.next()?)?;
    // Another program on this address may have set a second one with the same name
    hits.next().is_none().then_some(id)
}

/// Whether the browser brings the mark of an earlier login.
pub fn is_known(header: Option<&str>, mark: Option<&str>) -> bool {
    let Some((header, mark)) = header.zip(mark) else { return false };
    let mut all = header.split(';').filter_map(|p| p.trim().strip_prefix(KNOWN)?.strip_prefix('='));
    all.any(|m| same(m.as_bytes(), mark.as_bytes()))
}

pub fn good_token(sent: Option<&str>, want: &str) -> bool {
    sent.is_some_and(|t| same(t.as_bytes(), want.as_bytes()))
}

// --- Wrong passwords --------------------------------------------------------------------------------

struct Guess {
    ip: IpAddr,
    wrong: u32,
    until: Instant,
    last: Instant,
}

/// Three free tries, then every wrong one doubles the wait. A flood from many addresses is slowed
/// down as a whole, but never for a `known` browser that has signed in before, so an attacker cannot
/// lock the owner out.
#[derive(Default)]
pub struct Throttle {
    list: Vec<Guess>,
    strangers: Vec<Instant>,
}

const FREE_TRIES: u32 = 3;
const FORGET: Duration = Duration::from_secs(3600);
const MAX_GUESSES: usize = 64;

impl Throttle {
    /// Seconds to wait, or `Ok` if a try is allowed now.
    pub fn check(&self, ip: IpAddr, known: bool, now: Instant) -> Result<(), u64> {
        let wait = |until: Instant| until.saturating_duration_since(now).as_millis().div_ceil(1000) as u64;
        if let Some(g) = self.list.iter().find(|g| g.ip == ip) {
            if g.until > now {
                return Err(wait(g.until));
            }
        }
        if !known && self.strangers.len() >= 20 {
            let last = self.strangers[self.strangers.len() - 1];
            if now.duration_since(last) < Duration::from_secs(5) {
                return Err(wait(last + Duration::from_secs(5)));
            }
        }
        Ok(())
    }

    pub fn wrong(&mut self, ip: IpAddr, known: bool, now: Instant) {
        self.list.retain(|g| now.duration_since(g.last) < FORGET);
        if !known {
            self.strangers.retain(|t| now.duration_since(*t) < Duration::from_secs(600));
            if self.strangers.len() >= 40 {
                self.strangers.remove(0);
            }
            self.strangers.push(now);
        }
        let i = match self.list.iter().position(|g| g.ip == ip) {
            Some(i) => i,
            None => {
                if self.list.len() >= MAX_GUESSES {
                    if let Some(i) = (0..self.list.len()).min_by_key(|i| self.list[*i].last) {
                        self.list.remove(i);
                    }
                }
                self.list.push(Guess { ip, wrong: 0, until: now, last: now });
                self.list.len() - 1
            }
        };
        let g = &mut self.list[i];
        g.wrong += 1;
        g.last = now;
        if g.wrong >= FREE_TRIES {
            let secs = 2u64 << (g.wrong - FREE_TRIES).min(8);
            g.until = now + Duration::from_secs(secs.min(300));
        }
    }

    pub fn right(&mut self, ip: IpAddr) {
        self.list.retain(|g| g.ip != ip);
    }
}

// --- First start ------------------------------------------------------------------------------------

struct Waiting {
    id: [u8; 16],
    ip: IpAddr,
    seen: Instant,
}

/// Pressing the button proves that somebody stands at the NAS, but not which browser is theirs. So
/// the press counts only if exactly one device has had the setup page open during the last minutes. If
/// that was not the owner's, five quick presses take the login back, see `button` in feather-ctl.
#[derive(Default)]
pub struct Claim {
    waiting: Vec<Waiting>,
    /// Set while more devices ask than we keep track of. Then nobody can win
    overrun: Option<Instant>,
    /// Time stamp of the last press we have judged, and who it belongs to
    press: Option<(u64, Option<IpAddr>)>,
}

#[derive(Debug, PartialEq, Eq, Clone, Copy)]
pub enum Button {
    Waiting,
    Yours,
    /// More than one device was waiting
    Crowded,
}

/// How long we remember a device that has gone quiet. A phone locks itself while its owner walks to the
/// NAS. If we forgot it, a stranger would be the only one waiting when the button is pressed
const REMEMBER: Duration = Duration::from_secs(300);
const MAX_WAITING: usize = 16;
/// Tabs of one device
const MAX_TABS: usize = 3;

impl Claim {
    /// `press`: time stamp of a press that is still valid.
    pub fn poll(&mut self, id: Option<&str>, ip: IpAddr, press: Option<u64>, now: Instant) -> io::Result<(String, Button)> {
        self.waiting.retain(|w| now.duration_since(w.seen) < REMEMBER);
        // Judge a new press before the caller is added: who comes after the press has no part in it
        if let Some(p) = press.filter(|p| self.press.is_none_or(|(old, _)| old != *p)) {
            let first = self.waiting.first().map(|w| w.ip);
            let quiet = self.overrun.is_none_or(|t| now.duration_since(t) >= REMEMBER);
            let alone = first.is_some() && quiet && self.waiting.iter().all(|w| Some(w.ip) == first);
            self.press = Some((p, first.filter(|_| alone)));
        }
        let known = id.and_then(read_id).and_then(|id| self.waiting.iter_mut().find(|w| w.id == id && w.ip == ip));
        let (id, button) = match known {
            Some(w) => {
                w.seen = now;
                let b = match (press, self.press) {
                    (Some(_), Some((_, Some(winner)))) if winner == ip => Button::Yours,
                    (Some(_), Some((_, None))) => Button::Crowded,
                    _ => Button::Waiting,
                };
                (w.id, b)
            }
            None => {
                let id = new_id()?;
                // One device can only replace itself. If it could push others out of the list, it
                // would be alone when the button is pressed
                if self.waiting.iter().filter(|w| w.ip == ip).count() >= MAX_TABS {
                    if let Some(i) = self.waiting.iter().position(|w| w.ip == ip) {
                        self.waiting.remove(i);
                    }
                }
                if self.waiting.len() < MAX_WAITING {
                    self.waiting.push(Waiting { id, ip, seen: now });
                } else {
                    self.overrun = Some(now);
                }
                (id, Button::Waiting)
            }
        };
        Ok((hex(&id), button))
    }

    /// The page says that it is being closed
    pub fn leave(&mut self, id: &str, ip: IpAddr) {
        if let Some(id) = read_id(id) {
            self.waiting.retain(|w| w.id != id || w.ip != ip);
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn ip(n: u8) -> IpAddr {
        IpAddr::from([192, 168, 1, n])
    }

    #[test]
    fn hosts() {
        let set = Settings { hosts: vec!["nas.example.org".into()], ..Default::default() };
        for h in [
            "nas", "NAS", "nas:8080", "nas.local", "Nas.Local:80", "nas.lan", "nas.home.arpa", "192.168.1.5",
            "192.168.1.5:80", "127.0.0.1:8080", "localhost:8080", "[fe80::1]", "[::1]:80", "nas.example.org",
        ] {
            assert!(good_host(h, "nas", "", &set), "{h}");
        }
        for h in [
            "", "evil.com", "nas.evil.com", "nas.fritz.box", "nas.com", "xnas", "nas.", "nas.local.", "nas.local.evil.com",
            "192.168.1.5.evil.com", "192.168.1", "nas:", "nas:x", "nas:80:80", "nas:123456", "[::1", "[::1]x", "[evil.com]",
            "nas@evil.com", "nas local", "0x7f.1", "localhost.evil.com",
        ] {
            assert!(!good_host(h, "nas", "", &set) && !good_host(h, "nas", "box.tail1234.ts.net", &set), "{h}");
        }
        assert!(!good_host("", "", "", &set) && !good_host(".local", "", "", &Settings::default()));
    }

    #[test]
    fn hosts_in_the_tailnet() {
        let (set, far) = (Settings::default(), "box.tail1234.ts.net");
        for h in ["box", "BOX", "box:80", "box.tail1234.ts.net", "Box.Tail1234.ts.net:80", "nas", "nas.local", "100.100.1.2"] {
            assert!(good_host(h, "nas", far, &set), "{h}");
        }
        for h in [
            "", "box.", "box.local", "box.tail1234", "box.tail1234.ts.net.", "box.tail1235.ts.net", "x.box.tail1234.ts.net", "box.tail1234.ts.net.evil.com",
            "tail1234.ts.net", "nas.tail1234.ts.net", "xbox", "box.evil.com", "box.tail1234.ts.net:x",
        ] {
            assert!(!good_host(h, "nas", far, &set), "{h}");
        }
        // At home it is no name of the NAS, and without one nothing matches by being empty as well
        assert!(!good_host("box", "nas", "", &set) && !good_host(far, "nas", "", &set) && !good_host("", "", "", &set));
        assert!(good_host("box", "", "box", &set) && !good_host("", "nas", "box", &set));
    }

    /// Every visitor at every address of the NAS, also as IPv6 writes them
    #[test]
    fn who_is_let_in() {
        let homes = ["192.168.1.2", "10.1.1.1", "172.16.0.9", "169.254.7.7", "127.0.0.1", "::1", "fe80::1", "fd00::1"];
        let ours = ["100.64.0.0", "100.100.1.2", "100.127.255.255"];
        let strangers = ["8.8.8.8", "100.63.255.255", "100.128.0.0", "101.64.0.1", "172.32.0.1", "2001:db8::1", "fd7a:115c:a1e0::1:2"];
        let far: Ipv4Addr = "100.100.1.2".parse().unwrap();
        let forms = |a: &str| -> Vec<IpAddr> {
            let ip: IpAddr = a.parse().unwrap();
            match ip {
                IpAddr::V4(v4) => vec![ip, v4.to_ipv6_mapped().into()],
                _ => vec![ip],
            }
        };
        let kind = |a: &str| if homes.contains(&a) { 'h' } else if ours.contains(&a) { 't' } else { 's' };
        let all: Vec<&str> = homes.iter().chain(&ours).chain(&strangers).copied().collect();
        for visitor in &all {
            for local in &all {
                for (v, l) in forms(visitor).into_iter().flat_map(|v| forms(local).into_iter().map(move |l| (v, l))) {
                    let on = match (kind(visitor), kind(local)) {
                        ('t', 't') => *local == "100.100.1.2",
                        ('h', 'h' | 's') => true,
                        // Its own network in our IPv6 is one of a home, as before
                        ('s', 'h' | 's') => visitor.starts_with("fd7a"),
                        _ => false,
                    };
                    assert_eq!(let_in(v, l, || Some(far)), on, "{v} at {l} with Tailscale");
                    let off = on && kind(visitor) != 't';
                    assert_eq!(let_in(v, l, || None), off, "{v} at {l} without");
                }
            }
        }
        // At home nobody looks into the file about Tailscale
        assert!(let_in("192.168.1.2".parse().unwrap(), "192.168.1.5".parse().unwrap(), || panic!()));
    }

    #[test]
    fn home_only() {
        for a in ["192.168.1.2", "10.1.1.1", "169.254.7.7", "127.0.0.1", "::1", "fe80::1", "fd00::1", "::ffff:192.168.1.2"] {
            assert!(from_home(a.parse().unwrap()), "{a}");
        }
        for a in ["8.8.8.8", "172.32.0.1", "2001:db8::1", "::ffff:8.8.8.8"] {
            assert!(!from_home(a.parse().unwrap()), "{a}");
        }
    }

    #[test]
    fn sessions() {
        let t0 = Instant::now();
        let mut s = Sessions::default();
        let (id, token) = s.open(t0).unwrap();
        let cookie = format!("a=b; feather={id}");
        assert_eq!(s.find(Some(&cookie), t0), Some(token.clone()));
        assert!(good_token(Some(&token), &token) && !good_token(None, &token) && !good_token(Some(""), &token));
        for c in [format!("feather={id}0"), format!("feather={id}; feather={id}"), format!("xfeather={id}"), "feather=".into(), "feather=zz".into()] {
            assert_eq!(s.find(Some(&c), t0), None, "{c}");
        }
        assert_eq!(s.find(None, t0), None);
        assert_eq!(s.find(Some(&cookie), t0 + MAX_IDLE), None, "too long unused");

        let (id, _) = s.open(t0).unwrap();
        let cookie = format!("feather={id}");
        let mut t = t0;
        for _ in 0..13 {
            t += Duration::from_secs(3500);
            s.find(Some(&cookie), t);
        }
        assert_eq!(s.find(Some(&cookie), t), None, "12 hours are the limit even in use");

        let ids: Vec<String> = (0..9).map(|i| s.open(t + Duration::from_secs(i)).unwrap().0).collect();
        let at = t + Duration::from_secs(10);
        assert_eq!(s.find(Some(&format!("feather={}", ids[0])), at), None, "at most 8, the oldest goes");
        let mine = format!("feather={}", ids[8]);
        s.close_others(Some(&mine));
        assert_eq!(s.find(Some(&format!("feather={}", ids[7])), at), None);
        assert!(s.find(Some(&mine), at).is_some());
        s.close(Some(&mine));
        assert_eq!(s.find(Some(&mine), at), None);
    }

    #[test]
    fn slow_down() {
        let t = Instant::now();
        let s = Duration::from_secs;
        let mut h = Throttle::default();
        h.wrong(ip(1), false, t);
        h.wrong(ip(1), false, t);
        assert_eq!(h.check(ip(1), false, t), Ok(()));
        h.wrong(ip(1), false, t);
        assert_eq!(h.check(ip(1), false, t), Err(2));
        assert_eq!(h.check(ip(2), false, t), Ok(()), "others are not affected");
        assert_eq!(h.check(ip(1), false, t + s(2)), Ok(()));
        h.wrong(ip(1), false, t + s(2));
        assert_eq!(h.check(ip(1), false, t + s(2)), Err(4));
        for _ in 0..40 {
            h.wrong(ip(1), false, t + s(2));
        }
        assert_eq!(h.check(ip(1), false, t + s(2)), Err(300));
        h.right(ip(1));
        assert_eq!(h.check(ip(1), true, t + s(2)), Ok(()));
    }

    #[test]
    fn a_flood_does_not_lock_the_owner_out() {
        let t = Instant::now();
        let mut h = Throttle::default();
        for n in 0..200u16 {
            h.wrong(IpAddr::from([10, 0, 0, n as u8]), false, t);
        }
        assert!(h.list.len() <= MAX_GUESSES && h.strangers.len() <= 40);
        assert!(h.check(ip(1), false, t).is_err(), "a new browser has to wait");
        assert!(h.check(ip(1), false, t + Duration::from_secs(5)).is_ok());
        assert_eq!(h.check(ip(1), true, t), Ok(()), "a known one does not");
        for _ in 0..3 {
            h.wrong(ip(1), true, t);
        }
        assert_eq!(h.check(ip(1), true, t), Err(2), "but it cannot guess for ever");

        assert!(is_known(Some("feather=ab; feather-known=cd"), Some("cd")));
        for c in [None, Some(""), Some("feather=cd"), Some("feather-known="), Some("feather-known=c"), Some("xfeather-known=cd")] {
            assert!(!is_known(c, Some("cd")), "{c:?}");
        }
        assert!(!is_known(Some("feather-known="), None));
    }

    #[test]
    fn button_for_one() {
        let t = Instant::now();
        let s = Duration::from_secs;
        let mut c = Claim::default();
        let (id, b) = c.poll(None, ip(1), None, t).unwrap();
        assert_eq!(b, Button::Waiting);
        // A stranger who shows up right after the press gets nothing, even if we hear from them first
        let (evil, b) = c.poll(None, ip(66), Some(100), t + s(1)).unwrap();
        assert_eq!(b, Button::Waiting);
        assert_eq!(c.poll(Some(&evil), ip(66), Some(100), t + s(2)).unwrap().1, Button::Waiting);
        assert_eq!(c.poll(Some(&id), ip(1), Some(100), t + s(2)).unwrap().1, Button::Yours);
        assert_eq!(c.poll(Some(&id), ip(66), Some(100), t + s(2)).unwrap().1, Button::Waiting, "stolen id");
        assert_eq!(c.poll(Some(&id), ip(1), None, t + s(3)).unwrap().1, Button::Waiting, "press is too old");
    }

    /// The phone locks itself on the way to the NAS, so the page goes quiet before the button is pressed
    #[test]
    fn a_stranger_does_not_win_while_the_owner_walks() {
        let t = Instant::now();
        let s = Duration::from_secs;
        let mut c = Claim::default();
        let (id, _) = c.poll(None, ip(1), None, t).unwrap();
        let (evil, _) = c.poll(None, ip(66), None, t).unwrap();
        for n in 1..60 {
            c.poll(Some(&evil), ip(66), None, t + s(2 * n)).unwrap();
        }
        assert_ne!(c.poll(Some(&evil), ip(66), Some(120), t + s(121)).unwrap().1, Button::Yours);
        assert_eq!(c.poll(Some(&id), ip(1), Some(120), t + s(130)).unwrap().1, Button::Crowded);
        // Without the stranger, the press counts once the phone wakes up again
        let mut c = Claim::default();
        let (id, _) = c.poll(None, ip(1), None, t).unwrap();
        assert_eq!(c.poll(Some(&id), ip(1), Some(120), t + s(130)).unwrap().1, Button::Yours);
    }

    #[test]
    fn nobody_can_push_the_owner_out() {
        let t = Instant::now();
        // Many requests from one device
        let mut c = Claim::default();
        let (id, _) = c.poll(None, ip(1), None, t).unwrap();
        for _ in 0..100 {
            c.poll(None, ip(66), None, t).unwrap();
        }
        assert_eq!(c.poll(None, ip(66), Some(5), t).unwrap().1, Button::Waiting);
        assert_eq!(c.poll(Some(&id), ip(1), Some(5), t).unwrap().1, Button::Crowded);
        // Requests from many addresses, all of them before the owner comes
        let mut c = Claim::default();
        for n in 100..200 {
            c.poll(None, ip(n), None, t).unwrap();
        }
        let (id, _) = c.poll(None, ip(1), None, t).unwrap();
        let late = t + REMEMBER - Duration::from_secs(1);
        let (evil, _) = c.poll(None, ip(100), None, late).unwrap();
        // All but one stranger have gone quiet, but the owner was never on the list
        let after = t + REMEMBER + Duration::from_secs(1);
        let (_, b) = c.poll(Some(&evil), ip(100), Some(5), after).unwrap();
        assert_ne!(b, Button::Yours);
        assert_ne!(c.poll(Some(&id), ip(1), Some(5), after).unwrap().1, Button::Yours);
    }

    #[test]
    fn button_with_a_crowd() {
        let t = Instant::now();
        let s = Duration::from_secs;
        let mut c = Claim::default();
        let (a, _) = c.poll(None, ip(1), None, t).unwrap();
        let (b, _) = c.poll(None, ip(2), None, t).unwrap();
        assert_eq!(c.poll(Some(&a), ip(1), Some(5), t).unwrap().1, Button::Crowded);
        assert_eq!(c.poll(Some(&b), ip(2), Some(5), t).unwrap().1, Button::Crowded);
        // Nobody can send somebody else away
        c.leave(&b, ip(1));
        c.leave(&a, ip(2));
        assert_eq!(c.poll(Some(&a), ip(1), Some(6), t + s(1)).unwrap().1, Button::Crowded);
        // The other one closes the page, the button is pressed again
        c.leave(&b, ip(2));
        assert_eq!(c.poll(Some(&a), ip(1), Some(12), t + s(12)).unwrap().1, Button::Yours);
        // The other one is gone without a word
        let mut c = Claim::default();
        c.poll(None, ip(2), None, t).unwrap();
        let (a, _) = c.poll(None, ip(1), None, t + s(100)).unwrap();
        assert_eq!(c.poll(Some(&a), ip(1), Some(5), t + s(200)).unwrap().1, Button::Crowded);
        assert_eq!(c.poll(Some(&a), ip(1), Some(300), t + s(301)).unwrap().1, Button::Yours);
        // Two tabs of one device are one person. A press while nobody waits belongs to nobody
        let mut c = Claim::default();
        let (a, _) = c.poll(None, ip(1), None, t).unwrap();
        c.poll(None, ip(1), None, t).unwrap();
        assert_eq!(c.poll(Some(&a), ip(1), Some(5), t).unwrap().1, Button::Yours);
        let mut c = Claim::default();
        let (a, _) = c.poll(None, ip(66), Some(5), t).unwrap();
        assert_ne!(c.poll(Some(&a), ip(66), Some(5), t).unwrap().1, Button::Yours);
    }
}

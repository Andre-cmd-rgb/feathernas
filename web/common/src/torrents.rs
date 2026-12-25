//! Downloads (torrents): places, settings and the list, as the page, the helper and the service know them.
//!
//! Transmission lives in a small RAM disk that is its whole world. What it loads is in `HOME/files/ID`, a folder for
//! each torrent. When one is complete, `feather-ctl` gives its files to the account of all shared files, and the file
//! helper puts them into the shared folder as a second name of the same file. So others can still get them from
//! Transmission, which may only read them now, and nothing is on the disk twice.

use crate::json::Json;
use crate::{names, obj, Msg, Res};

/// Runs Transmission, and has no other rights
pub const USER: &str = "feather-torrents";
/// On the disks, in no shared folder. The file helper gets in with the group of all shared files. Each way that torrents can go
/// (`Way`) has a folder of its own in it, with `state`, `files` and `list`
pub const HOME: &str = "/srv/data/.feather/torrents";
/// All that Transmission ever sees, in the RAM disk of its part
pub const WORLD: &str = "/run/feather/part/torrents/world";
/// In there: where it listens for `featherd`, and only for it
pub const SOCKET: &str = "run/rpc.sock";
pub const CONF: &str = "/etc/feather/torrents.conf";
/// One word: which way torrents go. Written by `feather-ctl vpn` only. Without it nothing starts
pub const NETWORK: &str = "/etc/feather/torrents.network";
/// The shared folder that is made for downloads if the owner chooses none
pub const STANDARD: &str = "Downloads";
/// More nobody needs, and the list stays small enough to be sent every two seconds
pub const MOST: usize = 200;

/// What happens with something that is ready
#[derive(Debug, Clone, Copy, PartialEq, Eq, Default)]
pub enum After {
    /// It is no longer shared with others
    None,
    /// Until as much was given back as loaded, 3 days at most
    #[default]
    Fair,
    /// The same, 30 days at most
    Long,
}

const AFTER: [(&str, After); 3] = [("none", After::None), ("fair", After::Fair), ("long", After::Long)];

impl After {
    pub fn parse(s: &str) -> Option<After> {
        AFTER.iter().find(|(n, _)| *n == s).map(|(_, a)| *a)
    }

    pub fn name(self) -> &'static str {
        AFTER.iter().find(|(_, a)| *a == self).map_or("", |(n, _)| n)
    }

    pub fn seconds(self) -> u64 {
        match self {
            After::None => 0,
            After::Fair => 3 * 86400,
            After::Long => 30 * 86400,
        }
    }
}

/// `/etc/feather/torrents.conf`, `key = value` in each line
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Set {
    pub on: bool,
    /// Where new ones go
    pub share: String,
    pub path: String,
    /// KB per second, 0 = as fast as possible
    pub speed: u32,
    pub up: u32,
    pub after: After,
}

impl Default for Set {
    fn default() -> Set {
        // More than this going out makes everything else at home slow with many connections
        Set { on: false, share: String::new(), path: String::new(), speed: 0, up: 500, after: After::Fair }
    }
}

/// Which way torrents go. Each has a list and a folder of its own: what began in one never goes on in the other by itself, or
/// the others in a torrent could see that both belong together
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Way {
    Vpn,
    /// Without a VPN
    Open,
}

impl Way {
    /// Anything but exactly `open` means the VPN. `None`: the owner has not chosen yet
    pub fn parse(text: Option<&str>) -> Option<Way> {
        text.map(|t| if matches!(t, "open" | "open\n") { Way::Open } else { Way::Vpn })
    }

    pub fn name(self) -> &'static str {
        if self == Way::Open { "open" } else { "vpn" }
    }
}

const BAD: Msg = Msg::Borrowed("The NAS did not understand that request.");

/// A path in a shared folder that only leads down, or nothing for the shared folder itself
pub fn below(path: &str) -> Res<&str> {
    let good = |p: &str| (1..=255).contains(&p.len()) && p != "." && p != "..";
    if path.is_empty() {
        return Ok(path);
    }
    if path.len() > 3000 || !path.split('/').all(good) {
        return Err(BAD);
    }
    if path.contains(char::is_control) {
        return Err("Give this folder a name without strange signs first.".into());
    }
    if path.split('/').next().is_some_and(|p| p.eq_ignore_ascii_case(crate::shares::BIN)) {
        return Err("Nothing can be loaded into the recycle bin.".into());
    }
    Ok(path)
}

impl Set {
    pub fn parse(text: &str) -> Set {
        let mut s = Set::default();
        for l in text.lines() {
            if let Some((k, v)) = l.split_once('=') {
                // A line that somebody has damaged by hand counts as missing
                let _ = s.change(k.trim(), v.trim());
            }
        }
        s
    }

    pub fn text(&self) -> String {
        let yes = |b: bool| if b { "yes" } else { "no" };
        format!(
            "# Downloads (torrents). Changed on the page\non = {}\nshare = {}\npath = {}\nspeed = {}\nup = {}\nafter = {}\n",
            yes(self.on), self.share, self.path, self.speed, self.up, self.after.name()
        )
    }

    pub fn change(&mut self, key: &str, value: &str) -> Res<()> {
        let yes = |v: &str| match v {
            "yes" => Ok(true),
            "no" => Ok(false),
            _ => Err(BAD),
        };
        // 100 MB/s are more than the cable
        let speed = |v: &str| v.parse().ok().filter(|n| *n <= 100_000).ok_or(BAD);
        match key {
            "on" => self.on = yes(value)?,
            "share" if value.is_empty() => self.share.clear(),
            "share" => self.share = names::share(value)?.to_string(),
            "path" => self.path = below(value)?.to_string(),
            "speed" => self.speed = speed(value)?,
            "up" => self.up = speed(value)?,
            "after" => self.after = After::parse(value).ok_or(BAD)?,
            _ => return Err(BAD),
        }
        Ok(())
    }

    pub fn json(&self) -> Json {
        obj! {
            "share": Json::str(&self.share),
            "path": Json::str(&self.path),
            "speed": Json::num(self.speed),
            "up": Json::num(self.up),
            "after": Json::str(self.after.name()),
        }
    }
}

/// How far something is, apart from what Transmission knows itself
#[derive(Debug, Clone, Copy, PartialEq, Eq, Default)]
pub enum Stage {
    #[default]
    Loading,
    /// Complete as far as Transmission knows, and `feather-ctl` waits until all of it is on the disk. If that does not come to a good
    /// end, whatever the reason is, this word is still here, and it means that a check is due
    Taking,
    /// Complete, and its files belong to the account of all shared files. They are not in their folder yet
    Taken,
    /// In its folder
    Ready,
}

const STAGES: [(&str, Stage); 4] = [("loading", Stage::Loading), ("taking", Stage::Taking), ("taken", Stage::Taken), ("ready", Stage::Ready)];

/// One line of our own list
#[derive(Debug, Clone, PartialEq, Eq, Default)]
pub struct Entry {
    /// 40 small hex digits, the number under which everybody knows the torrent
    pub id: String,
    pub share: String,
    pub path: String,
    pub added: u64,
    pub stage: Stage,
    /// The name in the folder
    pub place: String,
    pub size: u64,
    pub finished: u64,
    /// The magnet link, until it is ready. It waits here while Transmission is not there, or has forgotten it
    pub link: String,
    /// Which file or folder on its disk `place` is (`Stat::id`). Something else with this name is not ours. While it is `Taken`: it lies
    /// in the folder already, under a hidden name or its own, and must not get there a second time
    pub ino: u64,
    /// The same for the folder that it goes into, as long as it is `Taken`
    pub dir: u64,
    /// `Taken`, and the owner has moved or deleted it, or the folder. Nothing gets there again before he has chosen
    pub gone: bool,
    /// `Ready`, but not all of its files are where they were, so Transmission's own ones stay until the owner lets them go
    pub kept: bool,
    /// What is on the disk still has to be compared with its checksums, before it counts as complete. It stands here and not in
    /// memory, so that a check that did not come to its end is due again after the next start
    pub check: bool,
    /// So many times in a row the disk did not take it
    pub fault: u64,
}

impl Entry {
    pub fn json(&self) -> Json {
        obj! {
            "id": Json::str(&self.id),
            "share": Json::str(&self.share),
            "path": Json::str(&self.path),
            "added": Json::num(self.added),
            "stage": Json::str(STAGES.iter().find(|(_, s)| *s == self.stage).map_or("", |(n, _)| n)),
            "place": Json::str(&self.place),
            "size": Json::num(self.size),
            "finished": Json::num(self.finished),
            "link": Json::str(&self.link),
            "ino": Json::num(self.ino),
            "dir": Json::num(self.dir),
            "gone": Json::Bool(self.gone),
            "kept": Json::Bool(self.kept),
            "check": Json::Bool(self.check),
            "fault": Json::num(self.fault),
        }
    }

    pub fn read(j: &Json) -> Option<Entry> {
        let text = |k: &str| j.get(k).as_str().unwrap_or("").to_string();
        let number = |k: &str| j.get(k).as_u64().unwrap_or(0);
        Some(Entry {
            id: Some(text("id")).filter(|i| good_id(i))?,
            share: text("share"),
            path: text("path"),
            added: number("added"),
            stage: STAGES.iter().find(|(n, _)| Some(*n) == j.get("stage").as_str())?.1,
            place: text("place"),
            size: number("size"),
            finished: number("finished"),
            link: text("link"),
            ino: number("ino"),
            dir: number("dir"),
            gone: j.get("gone").as_bool() == Some(true),
            kept: j.get("kept").as_bool() == Some(true),
            check: j.get("check").as_bool() == Some(true),
            fault: number("fault"),
        })
    }

    /// Its link waits for Transmission
    pub fn can_wait(&self) -> bool {
        self.stage == Stage::Loading && !self.link.is_empty()
    }
}

/// What `feather-ctl` does for downloads, `feather-ctl torrents ...`
#[derive(Debug, Clone, PartialEq, Eq)]
pub enum Do {
    On,
    Off,
    Set(Vec<(String, String)>),
    // The rest belongs to `featherd` itself, the page cannot ask for it
    /// Where something goes that Transmission is about to load, or goes now instead. `link` is empty for a .torrent file
    Add { id: String, share: String, path: String, link: String },
    /// It is complete: gives the files to the account of all shared files, when all of them are on the disk
    Take { id: String },
    /// They lie in the folder `dir`, and get their name next. `ino` 0: they do not yet
    Staged { id: String, ino: u64, dir: u64 },
    /// The owner has moved or deleted them, or the folder
    Gone { id: String },
    /// `Entry::kept`
    Kept { id: String, on: bool },
    /// They have got this name in this folder. `ino`: which one it is on that disk
    Placed { id: String, size: u64, ino: u64, name: String, share: String, path: String },
    /// Its check is due, or has come to its end
    Check { id: String, due: bool },
    /// Off the list. What is left of it on our side is deleted
    Forget { id: String },
}

impl Do {
    pub fn parse(args: &[&str]) -> Res<Do> {
        let id = |s: &str| if good_id(s) { Ok(s.to_string()) } else { Err(BAD) };
        Ok(match args {
            ["on"] => Do::On,
            ["off"] => Do::Off,
            ["set", all @ ..] if (1..=5).contains(&all.len()) => {
                let (mut v, mut try_) = (vec![], Set::default());
                for a in all {
                    let (k, x) = a.split_once('=').ok_or(BAD)?;
                    if k == "on" {
                        return Err(BAD);
                    }
                    try_.change(k, x)?;
                    v.push((k.to_string(), x.to_string()));
                }
                Do::Set(v)
            }
            ["add", i, share, path, link @ ..] if link.len() < 2 => {
                let link = match link.first().map(|l| magnet(l)).transpose()? {
                    Some(m) if m.id == *i => m.link,
                    None => String::new(),
                    _ => return Err(BAD),
                };
                Do::Add { id: id(i)?, share: names::share(share)?.to_string(), path: below(path)?.to_string(), link }
            }
            ["take", i] => Do::Take { id: id(i)? },
            ["staged", i, ino, dir] => Do::Staged { id: id(i)?, ino: ino.parse().map_err(|_| BAD)?, dir: dir.parse().map_err(|_| BAD)? },
            ["gone", i] => Do::Gone { id: id(i)? },
            ["kept", i, on @ ("on" | "off")] => Do::Kept { id: id(i)?, on: *on == "on" },
            ["placed", i, size, ino, name, share, path] if (1..=255).contains(&name.len()) && !name.contains('/') => {
                let number = |n: &str| n.parse().map_err(|_| BAD);
                Do::Placed { id: id(i)?, size: number(size)?, ino: number(ino)?, name: name.to_string(), share: names::share(share)?.to_string(), path: below(path)?.to_string() }
            }
            ["check", i, "due"] => Do::Check { id: id(i)?, due: true },
            ["check", i, "done"] => Do::Check { id: id(i)?, due: false },
            ["forget", i] => Do::Forget { id: id(i)? },
            _ => return Err(BAD),
        })
    }

    pub fn args(&self) -> Vec<String> {
        let own = |v: &[&str]| -> Vec<String> { v.iter().map(|s| s.to_string()).collect() };
        match self {
            Do::On => own(&["on"]),
            Do::Off => own(&["off"]),
            Do::Set(v) => std::iter::once("set".to_string()).chain(v.iter().map(|(k, x)| format!("{k}={x}"))).collect(),
            Do::Add { id, share, path, link } if link.is_empty() => own(&["add", id, share, path]),
            Do::Add { id, share, path, link } => own(&["add", id, share, path, link]),
            Do::Take { id } => own(&["take", id]),
            Do::Staged { id, ino, dir } => own(&["staged", id, &ino.to_string(), &dir.to_string()]),
            Do::Gone { id } => own(&["gone", id]),
            Do::Kept { id, on } => own(&["kept", id, if *on { "on" } else { "off" }]),
            Do::Placed { id, size, ino, name, share, path } => own(&["placed", id, &size.to_string(), &ino.to_string(), name, share, path]),
            Do::Check { id, due } => own(&["check", id, if *due { "due" } else { "done" }]),
            Do::Forget { id } => own(&["forget", id]),
        }
    }

    /// Whether the owner may ask for it with `POST /api/do`
    pub fn for_the_page(&self) -> bool {
        matches!(self, Do::On | Do::Off | Do::Set(_))
    }
}

pub fn list(j: &Json) -> Vec<Entry> {
    j.get("list").items().iter().filter_map(Entry::read).collect()
}

pub fn good_id(s: &str) -> bool {
    s.len() == 40 && s.bytes().all(|b| matches!(b, b'0'..=b'9' | b'a'..=b'f'))
}

/// A magnet link, reduced to what is needed: the number, the name and the trackers. Everything else could make the NAS
/// ask other addresses that somebody has written into the link. What does not fit is left out, one tracker is enough.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Magnet {
    pub id: String,
    pub link: String,
}

/// Up to 200 of them are in our list, and one has to fit into a request to `feather-ctl`
const LONGEST: usize = 2000;

pub fn magnet(link: &str) -> Res<Magnet> {
    const NO: Msg = Msg::Borrowed("This is not a magnet link. It begins with magnet:?xt=");
    let link = link.trim();
    let head = link.get(..8).filter(|h| h.eq_ignore_ascii_case("magnet:?")).ok_or(NO)?;
    if link.len() > 7000 || !link.bytes().all(|b| b.is_ascii_graphic()) {
        return Err(NO);
    }
    let (mut id, mut newer) = (None, false);
    let mut rest = String::new();
    // Some pages write &amp; into the link
    for part in link[head.len()..].replace("&amp;", "&").split('&') {
        let Some((k, v)) = part.split_once('=') else { continue };
        let key = k.split('.').next().unwrap_or("").to_ascii_lowercase();
        match key.as_str() {
            "xt" => {
                let v = v.replace("%3A", ":").replace("%3a", ":");
                let low = v.to_ascii_lowercase();
                if let Some(h) = low.strip_prefix("urn:btih:") {
                    id = id.or(number(h));
                }
                newer |= low.starts_with("urn:btmh:");
            }
            "dn" | "tr" if rest.len() + v.len() < LONGEST => rest.push_str(&format!("&{key}={v}")),
            _ => {}
        }
    }
    match id {
        Some(id) => Ok(Magnet { link: format!("magnet:?xt=urn:btih:{id}{rest}"), id }),
        None if newer => Err("This link is only for the newer kind of torrents (v2), which the NAS cannot load yet.".into()),
        None => Err(NO),
    }
}

/// 40 hex digits, or the same in 32 letters and digits
fn number(h: &str) -> Option<String> {
    if good_id(h) {
        return Some(h.to_string());
    }
    if h.len() != 32 {
        return None;
    }
    let (mut out, mut bits, mut n) = (String::new(), 0u32, 0);
    for c in h.bytes() {
        let v = match c {
            b'a'..=b'z' => c - b'a',
            b'2'..=b'7' => c - b'2' + 26,
            _ => return None,
        };
        bits = bits << 5 | v as u32;
        n += 5;
        while n >= 4 {
            n -= 4;
            out.push(char::from_digit(bits >> n & 15, 16)?);
        }
        bits &= (1 << n) - 1;
    }
    Some(out)
}

#[cfg(test)]
mod tests {
    use super::*;

    const ID: &str = "3b245504cf5f11bbdbe1201cea6a6bf45aee1bc0";

    #[test]
    fn commands_round_trip() {
        for a in ["on", "off", "set|speed=2000|up=0", "set|share=Family videos|path=", "take|ID", "add|ID|Films|", "add|ID|Films|a b/c", "add|ID|Films||magnet:?xt=urn:btih:ID&dn=A+b&tr=http%3A%2F%2Ft", "placed|ID|5|77|x \"y\"|Films|a b", "staged|ID|77|18446744073709551615", "gone|ID", "kept|ID|on", "kept|ID|off", "check|ID|due", "check|ID|done", "forget|ID"] {
            let a = a.replace("ID", ID);
            let v: Vec<&str> = a.split('|').collect();
            assert_eq!(Do::parse(&v).unwrap().args(), v);
        }
        let other = "add|ID|x||magnet:?xt=urn:btih:aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa";
        for a in ["", "on|yes", "set", "set|on=yes", "set|speed=x", "take", "take|../x", "add|ID|../x|", "add|ID|x|..", "add|ID|x||", other, "add|ID|x||magnet:?xt=urn:btih:ID|x", "placed|ID|5|7|a/b|x|", "placed|ID|-1|7|a|x|", "placed|ID|1|7||x|", "placed|ID|1|7|a|x|..", "placed|ID|1|a", "staged|ID", "staged|ID|7", "staged|ID|x|7", "gone", "kept|ID", "check|ID", "check|ID|x"] {
            let a = a.replace("ID", ID);
            assert!(Do::parse(&a.split('|').collect::<Vec<_>>()).is_err(), "{a:?} must be refused");
        }
    }

    #[test]
    fn settings_round_trip() {
        let mut s = Set::default();
        for (k, v) in [("on", "yes"), ("share", "Family videos"), ("path", "2026/In"), ("speed", "2000"), ("up", "0"), ("after", "long")] {
            s.change(k, v).unwrap();
        }
        assert_eq!(Set::parse(&s.text()), s);
        assert_eq!(Set::parse("on = maybe\nup = 9999999\nx\n = \nafter = never\nshare = ../etc\npath = a/../b"), Set::default());
        assert!(s.change("path", "@Recycle bin/x").is_ok());
        assert!(s.change("path", &format!("{}/x", crate::shares::BIN)).is_err());
        for p in ["/a", "a/", "a//b", ".", "a/..", "a\nb"] {
            assert!(s.change("path", p).is_err(), "{p:?}");
        }
    }

    #[test]
    fn entries_round_trip() {
        let e = Entry { id: ID.into(), share: "Films".into(), path: "a/b".into(), added: 5, stage: Stage::Ready, place: "x \"y\"".into(), size: 1 << 40, finished: 7, link: "magnet:?x".into(), ino: 1 << 33, check: true, fault: 2, dir: u64::MAX, gone: true, kept: true };
        let j = obj! { "list": Json::Arr(vec![e.json(), obj! { "id": Json::str("../x"), "stage": Json::str("ready") }, Json::Null]) };
        assert_eq!(list(&Json::parse(&j.text()).unwrap()), [e]);
    }

    #[test]
    fn magnet_links() {
        let m = magnet(&format!(" MAGNET:?xt=urn:btih:{}&dn=A+b&tr=udp%3A%2F%2Ft%3A80&x.pe=1.2.3.4:5&ws=http://evil/&xs=http://evil/ ", ID.to_uppercase())).unwrap();
        assert_eq!(m, Magnet { id: ID.into(), link: format!("magnet:?xt=urn:btih:{ID}&dn=A+b&tr=udp%3A%2F%2Ft%3A80") });
        // The same number in the short form, and as some pages write it
        let short = magnet("magnet:?dn=x&amp;xt.1=urn%3Abtih%3AHMSFKBGPL4I3XW7BEAOOU2TL6RNO4G6A").unwrap();
        assert_eq!(short.id, ID);
        for bad in ["", "magnet:?", "magnet:?xt=urn:btih:123", "http://x/a.torrent", "magnet:?xt=urn:sha1:HMSFKBGPL4I3XW7BEAOOU2TL6RNO4G6A", "magnet:?xt=urn:btih:HMSFKBGPL4I3XW7BEAOOU2TL6RNO4G61", "é"] {
            assert!(magnet(bad).is_err(), "{bad:?}");
        }
        // Many trackers: as many as fit, and what is left is a link that passes again
        let many = magnet(&format!("magnet:?xt=urn:btih:{ID}&dn=x{}", "&tr=udp%3A%2F%2Ftracker.example%3A1337".repeat(150))).unwrap();
        assert!(many.link.len() < LONGEST + 100 && many.link.matches("&tr=").count() > 40, "{}", many.link);
        assert_eq!(magnet(&many.link).unwrap(), many);
        assert!(magnet("magnet:?xt=urn:btmh:1220caf1").unwrap_err().contains("v2"));
    }
}

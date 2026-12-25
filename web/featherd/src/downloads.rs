//! Downloads (torrents): what the page may ask, and how the answer is put together. The page's side is described in
//! `web/README.md`, the whole in `common/src/torrents.rs`.
//!
//! | Request | Does |
//! |---|---|
//! | `GET /api/downloads` | everything the page shows, asked every two seconds while it is open |
//! | `POST /api/downloads` | one change, the word is in the field `do` |
//! | `POST /api/torrent` | a .torrent file as it is. Where it goes may be in the header `X-Feather-File` |

use crate::api::App;
use crate::files::{Entry as FileEntry, Spot};
use crate::http::{raw_form, Conn, Request, Response};
use feather_common::json::Json;
use feather_common::shares::Level;
use feather_common::torrents::{self, good_id, After, Entry, Stage};
use feather_common::{obj, Res};

pub const GET: &str = "/api/downloads";
/// The largest real ones have about 2 MB. In the memory of the NAS it needs several times its size for a moment
const MAX_FILE: u64 = 4 << 20;
/// With less than this nothing is loaded any more, so that other people can still save their files
pub const RESERVE: u64 = 5_000_000_000;
const OLD_PAGE: &str = "Load the page again.";
/// A system without downloads, or one where nobody can choose a way for them yet
const NOTHING: &str = "There is nothing here.";
const OFFLINE: &str = "If its cable goes to a PC, plug it into your router instead.";
const FULL: &str = "It goes on by itself when there is room.";
pub const NO_ROOM: &str = "There is no room for it on the disk. It goes on by itself when there is.";
pub const OFF: &str = "Switch the downloads on first.";
/// Only links wait in our list. A file can have 4 MB
pub const NOT_NOW: &str = "The program for the downloads is not running yet, and a file cannot wait for it. Add it again later, or use a magnet link.";

/// What the page can do
#[derive(Debug, PartialEq)]
pub enum Act {
    On,
    Off,
    Add { link: String, to: Option<Spot> },
    File { data: Vec<u8>, to: Option<Spot> },
    /// `None`: all that are not ready
    Pause(Option<String>),
    Go(Option<String>),
    /// `sure`: also if its files are not all there, and what the NAS still has of it is the last copy
    Remove { id: String, files: bool, sure: bool },
    /// Deletes the copy of the NAS, because the owner has all that he wants
    Free(String),
    /// Takes all that are ready off the list
    Clear,
    Folder { id: String, to: Spot },
    /// A new standard folder, and settings for `feather-ctl torrents set`
    Set { to: Option<Spot>, rest: Vec<(String, String)> },
}

/// A sentence, and the number of what was added
pub type Done = (String, Option<String>);

pub trait Loads {
    /// `None`: this system knows nothing about downloads
    fn view(&self, app: &App) -> Option<Json>;
    /// Whether `view` has something to say. For the page, so that it does not have to ask for it
    fn there(&self) -> bool;
    /// How many are loading right now, for the menu. `None`: switched off
    fn loading(&self) -> Option<u64>;
    /// Every folder in it was checked: it exists, and the owner may write there
    fn act(&self, app: &App, me: &str, a: Act) -> Res<Done>;
}

fn act(body: &[u8]) -> Option<Act> {
    let (mut word, mut link, mut id, mut files, mut sure, mut share, mut path) = (String::new(), None, None, None, None, None, None);
    let mut rest = vec![];
    for (k, v) in raw_form(body, 12)? {
        let v = String::from_utf8(v).ok()?;
        let slot = match k.as_str() {
            "do" if word.is_empty() => {
                word = v;
                continue;
            }
            "link" => &mut link,
            "id" => &mut id,
            "files" => &mut files,
            "sure" => &mut sure,
            "share" => &mut share,
            "path" => &mut path,
            "speed" | "up" | "after" => {
                rest.push((k, v));
                continue;
            }
            _ => return None,
        };
        // Each at most once
        if slot.replace(v).is_some() {
            return None;
        }
    }
    let to = match (share, path) {
        (None, None) => None,
        (Some(s), p) => {
            let p = p.unwrap_or_default();
            feather_common::names::share(&s).ok()?;
            torrents::below(&p).ok()?;
            Some(Spot::new(&s, p.as_bytes()))
        }
        _ => return None,
    };
    let one = |id: Option<String>| id.filter(|i| good_id(i));
    let one_or_all = |id: Option<String>| match id {
        Some(i) if i == "all" => Some(None),
        i => one(i).map(Some),
    };
    Some(match word.as_str() {
        "on" => Act::On,
        "off" => Act::Off,
        "add" => Act::Add { link: link?, to },
        "pause" => Act::Pause(one_or_all(id)?),
        "go" => Act::Go(one_or_all(id)?),
        "remove" => Act::Remove { id: one(id)?, files: matches!(files?.as_str(), "yes"), sure: sure.as_deref() == Some("yes") },
        "free" => Act::Free(one(id)?),
        "clear" => Act::Clear,
        "folder" => Act::Folder { id: one(id)?, to: to? },
        "set" if to.is_some() || !rest.is_empty() => Act::Set { to, rest },
        _ => return None,
    })
}

fn no(status: u16, text: &str) -> Response {
    Response::json(status, obj! { "ok": Json::Bool(false), "text": Json::str(text) }.text())
}

/// A path as `feather-ctl` wants it. It has passed `torrents::below`, or comes from a header
pub fn words(at: &Spot) -> Res<(String, String)> {
    let path = String::from_utf8(at.inside()).map_err(|_| "Give this folder a name without strange signs first.")?;
    torrents::below(&path)?;
    Ok((at.share.clone(), path))
}

impl App {
    fn see_downloads(&self) -> Res<Json> {
        self.loads().and_then(|l| l.view(self)).ok_or(NOTHING.into())
    }

    pub fn downloads(&self) -> Response {
        match self.see_downloads() {
            Ok(j) => Response::json(200, j.text()),
            Err(t) => no(404, &t),
        }
    }

    pub fn change_downloads(&self, me: &str, body: &[u8]) -> Response {
        match (self.see_downloads(), act(body)) {
            (Err(t), _) => no(404, &t),
            (_, Some(a)) => self.do_download(me, a),
            (_, None) => no(400, OLD_PAGE),
        }
    }

    pub fn torrent_file(&self, me: &str, r: &Request, c: &mut Conn) -> Response {
        if let Err(t) = self.see_downloads() {
            return no(404, &t);
        }
        if r.length > MAX_FILE {
            return no(413, "This file is too large for a .torrent file.");
        }
        let mut to = None;
        for (k, v) in r.file.as_ref().and_then(|f| raw_form(f.as_bytes(), 3)).unwrap_or_default() {
            if k == "path" {
                match crate::files::spot(&v) {
                    Some(s) => to = Some(s),
                    None => return no(400, OLD_PAGE),
                }
            }
        }
        let (mut data, mut buf) = (Vec::with_capacity(r.length as usize), vec![0; 16 * 1024]);
        loop {
            match c.piece(&mut buf) {
                Ok(0) => break,
                Ok(n) => data.extend(&buf[..n]),
                Err(_) => return no(400, "The upload was cut off."),
            }
        }
        // Whether the rest is right, Transmission finds out. This is only for people who take the wrong file
        if !(data.starts_with(b"d") && data.ends_with(b"e") && data.windows(6).any(|w| w == b"4:info")) {
            return no(400, "This is not a .torrent file.");
        }
        self.do_download(me, Act::File { data, to })
    }

    fn do_download(&self, me: &str, a: Act) -> Response {
        let go = || -> Res<Done> {
            let to = match &a {
                Act::Add { to, .. } | Act::File { to, .. } | Act::Set { to, .. } => to.as_ref(),
                Act::Folder { to, .. } => Some(to),
                _ => None,
            };
            if let Some(at) = to {
                words(at)?;
                let store = self.can(me, at, Level::Write)?;
                if !at.path.is_empty() && !matches!(store.look(at), Ok(FileEntry { dir: true, .. })) {
                    return Err("That folder does not exist any more.".into());
                }
            }
            self.loads().ok_or(NOTHING)?.act(self, me, a)
        };
        let r = go();
        // A question: the page may ask for the same once more, with `sure`
        if let Some(q) = r.as_ref().err().and_then(|e| e.strip_prefix('?')) {
            return Response::json(400, obj! { "ok": Json::Bool(false), "ask": Json::Bool(true), "text": Json::str(q) }.text());
        }
        match r {
            Ok((text, id)) => {
                let mut j = obj! { "ok": Json::Bool(true), "text": Json::str(text) };
                if let (Json::Obj(o), Some(id)) = (&mut j, id) {
                    o.push(("id".into(), Json::Str(id)));
                }
                Response::json(200, j.text())
            }
            Err(t) => no(400, &t),
        }
    }
}

/// What everything looks like at one moment
#[derive(Default)]
pub struct Moment {
    /// `/run/feather/downloads.json`, from `feather-ctl`
    pub ours: Json,
    /// `/run/feather/torrents.json`, from the service
    pub service: Json,
    pub vpn: Json,
    /// What Transmission says. `None`: it does not answer
    pub torrents: Option<Vec<Json>>,
    /// Why something could not be put into its folder
    pub trouble: Vec<(String, String)>,
    pub free: Option<u64>,
    /// There is a way out of the home
    pub route: bool,
}

/// A number between 0 and 1 in thousandths. Read as text: the processor has no floating point unit, and the program would grow by
/// everything that belongs to it
fn thousandths(j: &Json) -> u64 {
    let Json::Num(n) = j else { return 0 };
    match n.split_once('.') {
        // 5e-05 and the like are as good as nothing
        _ if n.contains(['e', 'E', '-']) => 0,
        Some(("0", part)) => (0..3).fold(0, |all, i| all * 10 + part.as_bytes().get(i).map_or(0, |d| (d - b'0') as u64)),
        _ if n == "0" => 0,
        _ => 1000,
    }
}

pub fn number(t: &Json, key: &str) -> u64 {
    // Sizes and counts are never below zero. What is, means "not known"
    t.get(key).as_i64().map_or(0, |n| n.max(0) as u64)
}

pub fn is_complete(t: &Json) -> bool {
    number(t, "size_when_done") > 0 && number(t, "left_until_done") == 0 && !matches!(number(t, "status"), 1 | 2)
}

const KEPT: &str = "Some of its files were moved, renamed or deleted. So the NAS keeps its own copy.";
const MOVED: &str = "It was moved or deleted. The NAS still has all that it has loaded: choose a folder, and it gets there once more. Or remove it.";
const REFUSED: &str = "The disk did not take it. Look at the page Disks.";

/// Why Transmission has stopped one, for the log. It says "Couldn't get 'NAME': REASON (NUMBER)" or only REASON, and names of
/// torrents never get into the log
pub fn reason(t: &Json) -> String {
    let all = t.get("error_string").as_str().unwrap_or("");
    let Some((what, rest)) = all.split_once(" '") else { return all.into() };
    let n = rest.rsplit_once('(').and_then(|(_, n)| n.strip_suffix(')')).and_then(|n| n.parse::<u32>().ok());
    n.map_or(what.into(), |n| format!("{what}: error {n}"))
}

/// The same for people, with what they can do about it
pub fn fault(t: &Json) -> &'static str {
    let why = t.get("error_string").as_str().and_then(|w| w.rsplit("': ").next()).unwrap_or("");
    let one_of = |all: &[&str]| all.iter().any(|w| why.contains(w));
    if one_of(&["No space", "Quota"]) {
        NO_ROOM
    } else if one_of(&["I/O error", "Input/output", "Read-only"]) {
        REFUSED
    } else if one_of(&["name too long"]) {
        "One of its files has a name that is too long for the NAS."
    } else if one_of(&["No data", "no data", "No such file"]) {
        "What it had loaded already is gone from the disk. Try again, and the NAS loads it once more."
    } else {
        "Something went wrong with it on the NAS. Try again, and it goes on from there."
    }
}

/// How it is called as long as Transmission does not say it
pub fn name(e: &Entry) -> String {
    if !e.place.is_empty() {
        return e.place.clone();
    }
    let Some((_, form)) = e.link.split_once('?') else { return "From a .torrent file".into() };
    let dn = raw_form(form.as_bytes(), 1000).into_iter().flatten().find(|(k, _)| k == "dn");
    let dn: String = dn.map_or(String::new(), |(_, v)| String::from_utf8_lossy(&v).trim().chars().take(200).collect());
    if dn.is_empty() { "From a magnet link".into() } else { dn }
}

/// When it is no longer shared: as much was given back, or the time is over
pub fn has_given(t: &Json, e: &Entry, after: After, now: u64) -> bool {
    after == After::None || number(t, "uploaded_ever") >= number(t, "size_when_done") || now > e.finished + after.seconds()
}

impl Moment {
    /// The word for everything, and a sentence
    fn state(&self) -> (&'static str, String) {
        let text = |j: &Json| j.get("text").as_str().unwrap_or("").to_string();
        if self.ours.get("on").as_bool() != Some(true) {
            return ("off", String::new());
        }
        // Before anything about the tunnel: without the cable to the router nobody has to look at the VPN
        if !self.route && !matches!(self.service.get("state").as_str(), Some("nodisk")) {
            return ("offline", OFFLINE.into());
        }
        match self.service.get("state").as_str() {
            Some("failed") => return ("failed", text(&self.service)),
            Some("nodisk") => return ("nodisk", text(&self.service)),
            Some("waiting") => return ("waiting", text(&self.service)),
            Some("starting") if self.torrents.is_some() => {}
            _ => return ("getting", String::new()),
        }
        let vpn = self.ours.get("network").as_str() != Some("open");
        if vpn && self.vpn.get("state").as_str() != Some("up") {
            return ("waiting", text(&self.vpn));
        }
        if self.is_full() {
            return ("full", FULL.into());
        }
        ("on", String::new())
    }

    pub fn is_full(&self) -> bool {
        self.free.is_some_and(|f| f < RESERVE)
    }

    fn line(&self, e: &Entry, after: After) -> Json {
        let none = Json::Null;
        let t = self.torrents.iter().flatten().find(|t| t.get("hash_string").as_str() == Some(&e.id));
        let v = t.unwrap_or(&none);
        let status = number(v, "status");
        let (size, down, partners) = (number(v, "size_when_done"), number(v, "rate_download"), number(v, "peers_connected"));
        let have = size.saturating_sub(number(v, "left_until_done"));
        let ready = e.stage == Stage::Ready;
        let mut error = self.trouble.iter().find(|t| t.0 == e.id).map_or(String::new(), |t| t.1.clone());
        // 3: something on this NAS. The others are about trackers, and there are other ways to find partners
        if error.is_empty() && number(v, "error") == 3 && !ready {
            error = fault(v).into();
        }
        // It is checked, and what is missing is loaded again. Until the disk has taken all of it, that is the thing to know
        if error.is_empty() && e.fault > 0 && !ready {
            error = format!("{REFUSED} The NAS checks what is there, and loads the rest again.");
        }
        if e.kept && ready {
            error = KEPT.into();
        }
        if e.gone && !ready {
            error = MOVED.into();
        }
        // With a link, the NAS adds it again by itself
        if t.is_none() && !ready && !e.can_wait() && self.torrents.is_some() && error.is_empty() {
            error = "The NAS does not have this download any more. Remove it, and add it again.".into();
        }
        let state = match e.stage {
            Stage::Ready if t.is_some() && status != 0 => "shared",
            Stage::Ready => "ready",
            _ if !error.is_empty() => "problem",
            Stage::Taking | Stage::Taken => "moving",
            Stage::Loading if t.is_none() => "waiting",
            Stage::Loading => match status {
                1 | 2 => "checking",
                // Not checked yet, whatever Transmission does with it until then. A link has nothing to check, and may be stopped as well
                _ if e.check && size > 0 => "checking",
                0 if e.check => "waiting",
                _ if is_complete(v) => "moving",
                0 => "paused",
                3 => "waiting",
                _ if size == 0 || (partners == 0 && down == 0) => "looking",
                _ => "loading",
            },
        };
        let size = if ready && size == 0 { e.size } else { size };
        let part = match state {
            "checking" => thousandths(v.get("recheck_progress")),
            _ if ready => 1000,
            // Never "100 %" for something that is not complete
            _ => (have * 1000).checked_div(size).unwrap_or(0),
        };
        let left = v.get("eta").as_u64().filter(|_| state == "loading");
        let time = |n: u64| if n == 0 { Json::Null } else { Json::num(n) };
        obj! {
            "id": Json::str(&e.id),
            "name": v.get("name").as_str().map_or_else(|| Json::Str(name(e)), Json::str),
            "state": Json::str(state),
            "percent": Json::Num(format!("{}.{}", part / 10, part % 10)),
            "size": Json::num(size),
            "have": Json::num(if ready { size } else { have }),
            "down": Json::num(down),
            "up": Json::num(number(v, "rate_upload")),
            "left": Json::opt(left),
            "partners": Json::num(partners),
            "given": Json::num(number(v, "uploaded_ever")),
            "files": Json::num(number(v, "file_count")),
            "share": Json::str(&e.share),
            "path": Json::str(&e.path),
            "place": if ready { Json::str(&e.place) } else { Json::Null },
            "added": time(e.added),
            "finished": time(e.finished),
            "until": if state == "shared" { Json::num(e.finished + after.seconds()) } else { Json::Null },
            "error": Json::str(if state == "problem" || e.kept && ready { &error } else { "" }),
        }
    }

    /// How many of them really load right now: what the page calls "loading". `None`: switched off, or nobody knows yet
    pub fn loading(&self) -> Option<u64> {
        let all = self.torrents.as_ref()?;
        match self.state().0 {
            "off" => return None,
            "on" => {}
            _ => return Some(0),
        }
        // Mostly nothing loads, and then the list does not matter
        if !all.iter().any(|t| number(t, "status") == 4) {
            return Some(0);
        }
        let after = After::default();
        Some(torrents::list(&self.ours).iter().filter(|e| self.line(e, after).get("state").as_str() == Some("loading")).count() as u64)
    }

    pub fn json(&self) -> Option<Json> {
        if self.ours == Json::Null {
            return None;
        }
        let (state, text) = self.state();
        let after = self.ours.get("set").get("after").as_str().and_then(After::parse).unwrap_or_default();
        let mut all = if state == "off" { vec![] } else { torrents::list(&self.ours) };
        // The newest first. They are added at the end
        all.reverse();
        all.sort_by_key(|e| std::cmp::Reverse(e.added));
        let sum = |key: &str| self.torrents.iter().flatten().map(|t| number(t, key)).sum::<u64>();
        Some(obj! {
            "state": Json::str(state),
            "text": Json::str(text),
            "network": self.ours.get("network").clone(),
            "vpn": self.vpn.clone(),
            "down": Json::num(sum("rate_download")),
            "up": Json::num(sum("rate_upload")),
            "free": Json::opt(self.free),
            "set": self.ours.get("set").clone(),
            "list": Json::Arr(all.iter().map(|e| self.line(e, after)).collect()),
        })
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    const A: &str = "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa";
    const B: &str = "bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb";

    #[test]
    fn what_the_page_may_ask() {
        let films = || Spot::new("Films", b"2026/In");
        for (body, want) in [
            ("do=on", Some(Act::On)),
            ("do=add&link=magnet%3A%3Fxt%3Dx%26dn%3Dy", Some(Act::Add { link: "magnet:?xt=x&dn=y".into(), to: None })),
            ("do=add&link=x&share=Films&path=2026/In", Some(Act::Add { link: "x".into(), to: Some(films()) })),
            ("do=pause&id=all", Some(Act::Pause(None))),
            (&format!("do=go&id={A}")[..], Some(Act::Go(Some(A.into())))),
            (&format!("do=remove&id={A}&files=yes")[..], Some(Act::Remove { id: A.into(), files: true, sure: false })),
            (&format!("do=remove&id={A}&files=no&sure=yes")[..], Some(Act::Remove { id: A.into(), files: false, sure: true })),
            (&format!("do=free&id={A}")[..], Some(Act::Free(A.into()))),
            (&format!("do=folder&id={A}&share=Films&path=2026/In")[..], Some(Act::Folder { id: A.into(), to: films() })),
            ("do=set&share=Films&path=2026/In&up=5", Some(Act::Set { to: Some(films()), rest: vec![("up".into(), "5".into())] })),
            ("", None),
            ("do=add", None),
            ("do=on&do=off", None),
            ("do=set", None),
            ("do=set&on=no", None),
            ("do=add&link=x&path=a", None),
            ("do=add&link=x&share=Films&path=../..", None),
            ("do=add&link=x&share=..", None),
            ("do=remove&id=all&files=yes", None),
            (&format!("do=remove&id={A}")[..], None),
            (&format!("do=pause&id={}", A.to_uppercase())[..], None),
        ] {
            assert_eq!(act(body.as_bytes()), want, "{body}");
        }
    }

    fn moment(service: &str, list: &str, torrents: &str) -> Moment {
        let j = |t: &str| Json::parse(t).unwrap();
        Moment {
            ours: j(&format!(r#"{{"on":true,"network":"open","set":{{"after":"fair"}},"list":{list}}}"#)),
            service: j(&format!(r#"{{"state":"{service}","text":""}}"#)),
            torrents: Some(j(torrents).items().to_vec()),
            free: Some(RESERVE * 2),
            route: true,
            ..Default::default()
        }
    }

    fn states(m: &Moment) -> Vec<(String, String)> {
        let of = |l: &Json, k: &str| l.get(k).as_str().unwrap_or("").to_string();
        m.json().unwrap().get("list").items().iter().map(|l| (of(l, "state"), of(l, "error"))).collect()
    }

    #[test]
    fn the_word_for_everything() {
        let word = |m: &Moment| m.json().unwrap().get("state").as_str().unwrap().to_string();
        assert_eq!(Moment::default().json(), None, "a system without downloads");
        let mut m = moment("starting", "[]", "[]");
        assert_eq!(word(&m), "on");
        m.free = Some(1);
        assert_eq!(word(&m), "full");
        m.route = false;
        assert_eq!(word(&m), "offline");
        m.ours = Json::parse(r#"{"on":true,"network":"vpn"}"#).unwrap();
        assert_eq!(word(&m), "offline", "no way out counts more than no tunnel");
        m.route = true;
        assert_eq!(word(&m), "waiting", "no tunnel, so no word about anything else");
        m.vpn = Json::parse(r#"{"state":"up"}"#).unwrap();
        assert_eq!(word(&m), "full");
        m.torrents = None;
        assert_eq!(word(&m), "getting");
        m.ours = Json::parse(r#"{"on":false}"#).unwrap();
        assert_eq!(word(&m), "off");
    }

    #[test]
    fn only_what_loads_is_counted() {
        let list = |n: &str| format!(r#"{{"id":"{n}","share":"Films","path":"","added":5,"stage":"loading"}}"#);
        let c = &A.replace('a', "c");
        let t = |n: &str, more: &str| format!(r#"{{"hash_string":"{n}","size_when_done":10,"left_until_done":5,{more}}}"#);
        // One loads, one looks for somebody who has it, one is next in line
        let all = [t(A, r#""status":4,"peers_connected":2"#), t(B, r#""status":4,"peers_connected":0"#), t(c, r#""status":3"#)];
        let mut m = moment("starting", &format!("[{},{},{}]", list(A), list(B), list(c)), &format!("[{}]", all.join(",")));
        assert_eq!(m.loading(), Some(1));
        // Transmission goes on saying the same without a tunnel, without the internet and with a full disk
        m.free = Some(1);
        assert_eq!(m.loading(), Some(0), "full");
        m.free = Some(RESERVE * 2);
        m.route = false;
        assert_eq!(m.loading(), Some(0), "offline");
        m.route = true;
        if let Json::Obj(o) = &mut m.ours {
            o.iter_mut().find(|(k, _)| k == "network").unwrap().1 = Json::str("vpn");
        }
        m.vpn = Json::parse(r#"{"state":"connecting"}"#).unwrap();
        assert_eq!(m.loading(), Some(0), "no tunnel");
        m.vpn = Json::parse(r#"{"state":"up"}"#).unwrap();
        assert_eq!(m.loading(), Some(1));
        m.torrents = None;
        assert_eq!(m.loading(), None);
    }

    #[test]
    fn words_for_each_one() {
        let ours = |id: &str, stage: &str| format!(r#"{{"id":"{id}","share":"Films","path":"","added":5,"stage":"{stage}","place":"Name","size":9,"finished":7}}"#);
        let t = |id: &str, more: &str| format!(r#"{{"hash_string":"{id}","name":"X",{more}}}"#);
        let one = |stage: &str, more: &str| {
            let m = moment("starting", &format!("[{}]", ours(A, stage)), &format!("[{}]", t(A, more)));
            states(&m).remove(0).0
        };
        for (stage, more, want) in [
            ("loading", r#""status":4,"size_when_done":0,"left_until_done":0"#, "looking"),
            ("loading", r#""status":4,"size_when_done":10,"left_until_done":5,"peers_connected":1"#, "loading"),
            ("loading", r#""status":3,"size_when_done":10,"left_until_done":5"#, "waiting"),
            ("loading", r#""status":0,"size_when_done":10,"left_until_done":5"#, "paused"),
            ("loading", r#""status":2,"size_when_done":10,"left_until_done":0"#, "checking"),
            ("loading", r#""status":6,"size_when_done":10,"left_until_done":0"#, "moving"),
            ("loading", r#""status":0,"size_when_done":10,"left_until_done":5,"error":3,"error_string":"No space left on device""#, "problem"),
            ("loading", r#""status":4,"size_when_done":10,"left_until_done":5,"peers_connected":1,"error":2"#, "loading"),
            ("taken", r#""status":6,"size_when_done":10,"left_until_done":0"#, "moving"),
            ("ready", r#""status":6,"size_when_done":10,"left_until_done":0"#, "shared"),
            ("ready", r#""status":0,"size_when_done":10,"left_until_done":0"#, "ready"),
        ] {
            assert_eq!(one(stage, more), want, "{stage} {more}");
        }
        // Gone from Transmission: a ready one is ready, the other one is lost. The newest comes first
        let m = moment("starting", &format!("[{},{}]", ours(A, "ready"), ours(B, "loading")), "[]");
        let s = states(&m);
        assert_eq!((s[1].0.as_str(), s[0].0.as_str()), ("ready", "problem"));
        assert!(s[0].1.contains("add it again"));
        let l = m.json().unwrap().get("list").items()[1].clone();
        assert_eq!((l.get("percent"), l.get("size").as_u64(), l.get("name").as_str()), (&Json::Num("100.0".into()), Some(9), Some("Name")));
    }

    #[test]
    fn a_check_comes_before_ready() {
        // What Transmission says from its start to the check: stopped, waits, loads, has everything
        for (status, size, left, due, done) in [(0, 10, 5, "checking", "paused"), (3, 10, 5, "checking", "waiting"), (4, 10, 5, "checking", "looking"), (6, 10, 0, "checking", "moving"), (0, 0, 0, "waiting", "paused"), (4, 0, 0, "looking", "looking")] {
            for (check, want) in [(true, due), (false, done)] {
                let m = moment("starting", &format!(r#"[{{"id":"{A}","stage":"loading","check":{check}}}]"#), &format!(r#"[{{"hash_string":"{A}","status":{status},"size_when_done":{size},"left_until_done":{left}}}]"#));
                assert_eq!(states(&m), [(want.into(), String::new())], "status {status}, {left} of {size}, check {check}");
            }
        }
    }

    /// Until the disk has taken all of it, the page says so, whatever goes on
    #[test]
    fn a_disk_that_did_not_take_it() {
        let m = moment("starting", &format!(r#"[{{"id":"{A}","stage":"taken","gone":true}}]"#), &format!(r#"[{{"hash_string":"{A}","status":0,"size_when_done":10}}]"#));
        assert!(matches!(&states(&m)[0], (s, e) if s == "problem" && e.starts_with("It was moved or deleted.")));
        for (stage, status, left, fault, want) in [("loading", 2, 0, 1, "problem"), ("loading", 4, 5, 1, "problem"), ("taking", 6, 0, 1, "problem"), ("taking", 6, 0, 0, "moving"), ("ready", 6, 0, 0, "shared")] {
            let m = moment("starting", &format!(r#"[{{"id":"{A}","stage":"{stage}","check":{},"fault":{fault}}}]"#, status == 2), &format!(r#"[{{"hash_string":"{A}","status":{status},"size_when_done":10,"left_until_done":{left}}}]"#));
            let (state, error) = states(&m).remove(0);
            assert_eq!((state.as_str(), error.starts_with("The disk did not take it.")), (want, fault > 0), "{stage} {status} {fault}");
        }
    }

    #[test]
    fn a_link_waits() {
        // Transmission has nothing, or is not there at all: with a link it is no problem, and it has its name already
        for (end, want) in [("&dn=Big+Buck%20Bunny&tr=x", "Big Buck Bunny"), ("&dn=100%", "From a magnet link"), ("", "From a magnet link")] {
            for there in [true, false] {
                let mut m = moment("getting", &format!(r#"[{{"id":"{A}","stage":"loading","link":"magnet:?xt=urn:btih:{A}{end}"}}]"#), "[]");
                m.torrents = m.torrents.filter(|_| there);
                assert_eq!(states(&m), [("waiting".into(), String::new())]);
                assert_eq!(m.json().unwrap().get("list").items()[0].get("name").as_str(), Some(want));
            }
        }
    }

    #[test]
    fn words_of_transmission() {
        for (text, log, page) in [
            ("No space left on device", "No space left on device", "no room"),
            ("Couldn't get 'It's a [film] (2026)/a.mkv': No space left on device (28)", "Couldn't get: error 28", "no room"),
            ("Couldn't get 'I/O error/x': Permission denied (13)", "Couldn't get: error 13", "Try again, and it goes on"),
            ("Couldn't use metainfo from '/x' for 'magnet:?x': duplicate path [a': b] (22)", "Couldn't use metainfo from: error 22", "Try again, and it goes on"),
            ("Couldn't get 'a film (5)", "Couldn't get: error 5", "Try again, and it goes on"),
            ("Couldn't get 'a film", "Couldn't get", "Try again, and it goes on"),
            ("I/O error", "I/O error", "page Disks"),
            ("Couldn't get 'x': Filename too long (36)", "Couldn't get: error 36", "too long"),
            ("No data found! Ensure your drives", "No data found! Ensure your drives", "loads it once more"),
            ("Paused torrent as no data was found! Ensure", "Paused torrent as no data was found! Ensure", "loads it once more"),
            ("", "", "Try again, and it goes on"),
        ] {
            let t = obj! { "error_string": Json::str(text) };
            assert_eq!(reason(&t), log);
            assert!(fault(&t).contains(page), "{text}: {}", fault(&t));
        }
    }

    #[test]
    fn parts_of_one() {
        for (n, want) in [("0", 0), ("1", 1000), ("1.0", 1000), ("0.4532", 453), ("0.5", 500), ("0.07", 70), ("0.0009", 0), ("5e-05", 0), ("-1", 0), ("2.5", 1000)] {
            assert_eq!(thousandths(&Json::parse(n).unwrap()), want, "{n}");
        }
        assert_eq!(thousandths(&Json::Null), 0);
    }

    #[test]
    fn never_complete_too_early() {
        let m = moment("starting", &format!(r#"[{{"id":"{A}","stage":"loading"}}]"#), &format!(r#"[{{"hash_string":"{A}","status":4,"size_when_done":1000000,"left_until_done":1,"peers_connected":3,"eta":-1,"rate_download":7}}]"#));
        let j = m.json().unwrap();
        let l = &j.get("list").items()[0];
        assert_eq!((l.get("percent"), l.get("left")), (&Json::Num("99.9".into()), &Json::Null));
        assert_eq!(j.get("down").as_u64(), Some(7));
    }
}

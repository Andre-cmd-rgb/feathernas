//! What a share is and who may use it, on top of the config file.

use crate::conf::Conf;
use crate::json::Json;
use crate::rules::good_path;
use crate::{names, obj, Res};

/// Stands in `valid users` when nobody may use a share. An empty list would let everybody in.
/// The dot makes sure that no real user can ever have this name.
pub const NO_ONE: &str = ".no-one";

/// System account that owns every shared file.
pub const FILE_OWNER: &str = "feather-files";

/// Folders for shares. The second one exists only when both disks are used separately.
pub const DATA: [&str; 2] = ["/srv/data", "/srv/data2"];

/// The kernel moves deleted files here if this folder exists in a share.
pub const BIN: &str = "Recycle bin";

/// Only these shares are ours to show and to change. Others were set up by hand somewhere else
pub fn inside_data(path: &str) -> bool {
    let rest = DATA.iter().find_map(|d| path.strip_prefix(d)?.strip_prefix('/'));
    // The same check as in the file helper, or one of the two would promise what the other one refuses
    rest.is_some_and(|p| good_path(p.trim_end_matches('/').as_bytes()))
}

/// Also keeps every message to the helper small.
pub const MAX_USERS: usize = 32;
pub const MAX_SHARES: usize = 64;

/// From the least to the most
#[derive(Debug, Clone, Copy, PartialEq, Eq, PartialOrd, Ord)]
pub enum Level {
    None,
    Read,
    Write,
}

impl Level {
    pub fn parse(s: &str) -> Option<Level> {
        match s {
            "none" => Some(Level::None),
            "read" => Some(Level::Read),
            "write" => Some(Level::Write),
            _ => None,
        }
    }

    pub fn name(self) -> &'static str {
        match self {
            Level::None => "none",
            Level::Read => "read",
            Level::Write => "write",
        }
    }
}

pub type Access = Vec<(String, Level)>;

#[derive(Debug, Clone, PartialEq)]
pub struct Share {
    pub name: String,
    pub path: String,
    pub access: Access,
    /// Has rules this page cannot show, such as groups
    pub custom: bool,
    /// The name follows our rules, so the page can change it
    pub editable: bool,
}

impl Share {
    pub fn json(&self) -> Json {
        obj! {
            "name": Json::str(&self.name),
            "path": Json::str(&self.path),
            "custom": Json::Bool(self.custom),
            "editable": Json::Bool(self.editable),
            "access": Json::Obj(self.access.iter().map(|(u, l)| (u.clone(), Json::str(l.name()))).collect()),
        }
    }
}

fn is_share(section: &str) -> bool {
    !section.eq_ignore_ascii_case("global") && !section.eq_ignore_ascii_case("ipc$")
}

fn split(list: &str) -> impl Iterator<Item = &str> {
    list.split(['\t', ' ', ',']).filter(|s| !s.is_empty())
}

fn yes(v: &str) -> bool {
    ["yes", "1", "true", "enable"].iter().any(|y| v.to_ascii_lowercase().starts_with(y))
}

/// Reads all shares and works out each user's access the way ksmbd.mountd does.
pub fn list(c: &Conf, users: &[String]) -> Vec<Share> {
    c.sections()
        .into_iter()
        .filter(|s| is_share(s))
        .map(|s| {
            let get = |k: &str| c.get(s, k).or_else(|| c.get("global", k));
            // Each `get` reads the whole file, so not once more for every person
            let lists = LISTS.map(|k| (k, get(k).map(|l| split(l).collect::<Vec<_>>())));
            let has = |k: &str, u: &str| lists.iter().find(|(n, _)| *n == k)?.1.as_ref().map(|l| l.contains(&u));
            let writable = match get("read only") {
                Some(v) => !yes(v),
                None => ["writable", "writeable", "write ok"].iter().find_map(|k| get(k)).is_some_and(yes),
            };
            let access = users
                .iter()
                .map(|u| {
                    let l = if has("admin users", u) == Some(true) {
                        Level::Write
                    } else if has("invalid users", u) == Some(true) {
                        Level::None
                    } else if has("read list", u) == Some(true) {
                        Level::Read
                    } else if has("write list", u) == Some(true) {
                        Level::Write
                    } else if has("valid users", u) == Some(false) {
                        Level::None
                    } else if writable {
                        Level::Write
                    } else {
                        Level::Read
                    };
                    (u.clone(), l)
                })
                .collect();
            Share {
                name: s.to_string(),
                path: c.get(s, "path").unwrap_or("").to_string(),
                access,
                custom: LISTS.iter().any(|k| get(k).is_some_and(|v| v.contains('@'))),
                editable: names::share(s).is_ok(),
            }
        })
        .collect()
}

/// Who can do less now in any folder. One that only has another name is still the same.
///
/// Groups in lists that somebody has written by hand are not known here. If such a list is gone, it may have been anybody's
pub fn lost(before: &[Share], after: &[Share]) -> Vec<String> {
    let mut who: Vec<String> = vec![];
    for b in before {
        let a = after.iter().find(|a| a.name == b.name).or(after.iter().find(|a| a.path == b.path));
        for (u, had) in &b.access {
            let has = a.and_then(|a| a.access.iter().find(|(n, _)| n == u)).map_or(Level::None, |(_, l)| *l);
            let by_group = b.custom && !a.is_some_and(|a| a.custom);
            if (has < *had || by_group) && !who.contains(u) {
                who.push(u.clone());
            }
        }
    }
    who
}

const LISTS: [&str; 5] = ["valid users", "write list", "read list", "admin users", "invalid users"];

/// The settings that give exactly this access: `(valid users, write list)`.
fn rules(access: &[(String, Level)]) -> Res<(String, String)> {
    let mut all = vec![];
    let mut write = vec![];
    for (u, l) in access {
        names::user(u)?;
        if *l != Level::None {
            all.push(u.as_str());
        }
        if *l == Level::Write {
            write.push(u.as_str());
        }
    }
    if all.is_empty() {
        all.push(NO_ONE);
    }
    Ok((all.join(" "), write.join(" ")))
}

pub fn add(c: &mut Conf, name: &str, path: &str, access: &[(String, Level)]) -> Res<()> {
    names::share(name)?;
    if c.has(name) {
        return Err("There is already a folder with that name.".into());
    }
    let shares = list(c, &[]);
    if shares.len() >= MAX_SHARES {
        return Err("There are too many folders.".into());
    }
    if let Some(s) = shares.iter().find(|s| s.path.trim_end_matches('/') == path) {
        return Err(format!("The folder {name} is already shared as {}.", s.name).into());
    }
    let (valid, write) = rules(access)?;
    let mut v = vec![("path", path), ("read only", "yes"), ("valid users", valid.as_str())];
    if !write.is_empty() {
        v.push(("write list", &write));
    }
    if c.get("global", "guest ok").is_some() {
        v.push(("guest ok", "no"));
    }
    if c.get("global", "force user") != Some(FILE_OWNER) {
        v.extend([("force user", FILE_OWNER), ("force group", FILE_OWNER)]);
    }
    c.add(name, &v)
}

pub fn find(c: &Conf, name: &str) -> Res<()> {
    names::share(name)?;
    if !c.has(name) {
        return Err("That folder does not exist any more.".into());
    }
    Ok(())
}

pub fn rename(c: &mut Conf, old: &str, new: &str) -> Res<()> {
    find(c, old)?;
    names::share(new)?;
    if c.has(new) && !old.eq_ignore_ascii_case(new) {
        return Err("There is already a folder with that name.".into());
    }
    c.rename(old, new)
}

pub fn remove(c: &mut Conf, name: &str) -> Res<()> {
    find(c, name)?;
    c.remove(name);
    Ok(())
}

pub fn set_access(c: &mut Conf, name: &str, access: &[(String, Level)]) -> Res<()> {
    find(c, name)?;
    let (valid, write) = rules(access)?;
    for k in ["read list", "admin users", "invalid users"] {
        clear(c, name, k)?;
    }
    for k in ["writable", "writeable", "write ok"] {
        c.unset(name, k);
    }
    c.set(name, "read only", "yes")?;
    c.set(name, "valid users", &valid)?;
    if write.is_empty() {
        clear(c, name, "write list")?;
    } else {
        c.set(name, "write list", &write)?;
    }
    if c.get(name, "guest ok").or(c.get("global", "guest ok")).is_some() {
        c.set(name, "guest ok", "no")?;
    }
    Ok(())
}

/// Changes what one user may do in the given shares. Everybody else keeps their access.
pub fn set_user_access(c: &mut Conf, user: &str, wanted: &[(String, Level)], users: &[String]) -> Res<()> {
    names::user(user)?;
    for (name, level) in wanted {
        find(c, name)?;
        let share = list(c, users).into_iter().find(|s| s.name.eq_ignore_ascii_case(name));
        let mut access = share.map_or(vec![], |s| s.access);
        match access.iter_mut().find(|(u, _)| u == user) {
            Some((_, l)) => *l = *level,
            None => access.push((user.to_string(), *level)),
        }
        set_access(c, name, &access)?;
    }
    Ok(())
}

/// Empties a list of a share. Without the stand-in, a list in `[global]` would apply instead.
fn clear(c: &mut Conf, section: &str, key: &str) -> Res<()> {
    c.unset(section, key);
    if !section.eq_ignore_ascii_case("global") && c.get("global", key).is_some() {
        c.set(section, key, NO_ONE)?;
    }
    Ok(())
}

/// Takes a user out of every list in the file, so that a later user with the same name does not
/// get the old access back.
pub fn forget_user(c: &mut Conf, user: &str) -> Res<()> {
    names::user(user)?;
    let sections: Vec<String> = c.sections().into_iter().map(str::to_string).collect();
    for s in &sections {
        for key in LISTS {
            let Some(old) = c.get(s, key) else { continue };
            if !split(old).any(|u| u == user) {
                continue;
            }
            let left = split(old).filter(|u| *u != user).collect::<Vec<_>>().join(" ");
            if !left.is_empty() {
                c.set(s, key, &left)?;
            } else if key == "valid users" {
                c.set(s, key, NO_ONE)?;
            } else {
                clear(c, s, key)?;
            }
        }
    }
    Ok(())
}

/// User names from `ksmbdpwd.db` (`name:password` per line).
pub fn users(db: &str) -> Vec<String> {
    let mut v: Vec<String> = db
        .lines()
        .filter_map(|l| l.split_once(':'))
        .map(|(n, _)| n.to_string())
        .filter(|n| names::user(n).is_ok())
        .collect();
    v.sort();
    v.dedup();
    v
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn ours_or_by_hand() {
        assert!(["/srv/data/A", "/srv/data2/A/b", "/srv/data/A/"].iter().all(|p| inside_data(p)));
        assert!(["", "/srv/data", "/srv/data/", "/srv/database/A", "/srv/data/../etc", "/srv/data//Two", "/srv/data/A/./b", "/mnt/usb", "srv/data/A"].iter().all(|p| !inside_data(p)));
    }

    fn access(a: &[(&str, Level)]) -> Access {
        a.iter().map(|(u, l)| (u.to_string(), *l)).collect()
    }

    fn users_of(a: &[&str]) -> Vec<String> {
        a.iter().map(|s| s.to_string()).collect()
    }

    #[test]
    fn what_is_written_is_what_is_read() {
        let users = users_of(&["anna", "marc", "tv"]);
        let a = access(&[("anna", Level::Write), ("marc", Level::Read), ("tv", Level::None)]);
        let mut c = Conf::parse("[global]\n\tworkgroup = WORKGROUP\n");
        add(&mut c, "Photos", "/srv/data/Photos", &a).unwrap();
        assert_eq!(c.bad_line(), None);
        let s = &list(&Conf::parse(&c.text()), &users)[0];
        assert_eq!((s.name.as_str(), s.path.as_str(), &s.access), ("Photos", "/srv/data/Photos", &a));
        assert!(!s.custom && s.editable);

        let b = access(&[("anna", Level::Read), ("marc", Level::Write), ("tv", Level::Read)]);
        set_access(&mut c, "photos", &b).unwrap();
        assert_eq!(list(&c, &users)[0].access, b);
    }

    #[test]
    fn nobody_never_means_everybody() {
        let users = users_of(&["anna", "marc"]);
        let closed = access(&[("anna", Level::None), ("marc", Level::None)]);
        let mut c = Conf::parse("[global]\n");
        add(&mut c, "A", "/srv/data/A", &[]).unwrap();
        assert_eq!(c.get("A", "valid users"), Some(NO_ONE));
        assert_eq!(list(&c, &users)[0].access, closed);

        set_access(&mut c, "A", &access(&[("anna", Level::Write)])).unwrap();
        assert_eq!(list(&c, &users)[0].access[0].1, Level::Write);
        set_access(&mut c, "A", &closed).unwrap();
        assert_eq!(list(&c, &users)[0].access, closed);

        // Removing the only user of a share must not open it to the others
        set_access(&mut c, "A", &access(&[("anna", Level::Write)])).unwrap();
        forget_user(&mut c, "anna").unwrap();
        assert_eq!(list(&c, &users)[0].access, closed);
        assert_eq!(c.get("A", "write list"), None);
        assert!(names::user(NO_ONE).is_err());
    }

    #[test]
    fn forget_touches_every_list_but_not_similar_names() {
        let mut c = Conf::parse(
            "[global]\ninvalid users = ann\n[A]\nvalid users = ann, anna\tmarc\nread list = ann\nadmin users = ann\n[B]\npath = /b\n",
        );
        forget_user(&mut c, "ann").unwrap();
        assert_eq!(c.text(), "[global]\n[A]\n\tvalid users = anna marc\n[B]\npath = /b\n");
    }

    #[test]
    fn reads_hand_made_shares_like_ksmbd() {
        let users = users_of(&["anna", "marc"]);
        let level = |t: &str| {
            let l = list(&Conf::parse(t), &users);
            (l[0].access[0].1, l[0].access[1].1)
        };
        use Level::*;
        assert_eq!(level("[A]\npath = /a\n"), (Read, Read));
        assert_eq!(level("[A]\nread only = no\n"), (Write, Write));
        assert_eq!(level("[A]\nread only = yes\nwritable = yes\n"), (Read, Read));
        assert_eq!(level("[A]\nwritable = yes\n"), (Write, Write));
        // The lists win over `valid users`
        assert_eq!(level("[A]\nvalid users = anna\nwrite list = marc\n"), (Read, Write));
        assert_eq!(level("[A]\nread only = no\nread list = marc\ninvalid users = anna\n"), (None, Read));
        assert_eq!(level("[global]\nvalid users = marc\n[A]\npath = /a\n"), (None, Read));
        let l = list(&Conf::parse("[A]\nvalid users = @family\nguest ok = yes\n[Ünï]\n[ipc$]\n"), &users);
        assert_eq!(l.len(), 2);
        assert!(l[0].custom && l[0].editable && !l[1].editable);
    }

    #[test]
    fn lists_in_global_do_not_leak_into_a_share() {
        let users = users_of(&["anna", "marc"]);
        let mut c = Conf::parse("[global]\nwrite list = marc\nadmin users = anna\n[A]\npath = /a\nwrite list = anna\n");
        let want = access(&[("anna", Level::Read), ("marc", Level::None)]);
        set_access(&mut c, "A", &want).unwrap();
        assert_eq!(list(&c, &users)[0].access, want);
        assert_eq!(c.bad_line(), None);
    }

    #[test]
    fn one_user_many_shares() {
        let users = users_of(&["anna", "marc"]);
        let mut c = Conf::parse("[global]\nforce user = feather-files\n");
        add(&mut c, "A", "/srv/data/A", &access(&[("anna", Level::Write)])).unwrap();
        add(&mut c, "B", "/srv/data/B", &access(&[("anna", Level::Read), ("marc", Level::Write)])).unwrap();
        assert_eq!(c.get("A", "force user"), None, "already set for all shares");
        set_user_access(&mut c, "marc", &access(&[("a", Level::Read), ("B", Level::None)]), &users).unwrap();
        let l = list(&c, &users);
        assert_eq!(l[0].access, access(&[("anna", Level::Write), ("marc", Level::Read)]));
        assert_eq!(l[1].access, access(&[("anna", Level::Read), ("marc", Level::None)]));
        assert!(set_user_access(&mut c, "marc", &access(&[("gone", Level::Read)]), &users).is_err());
    }

    #[test]
    fn conflicts() {
        let mut c = Conf::parse("[global]\n");
        add(&mut c, "Photos", "/srv/data/Photos", &[]).unwrap();
        assert!(add(&mut c, "PHOTOS", "/srv/data/x", &[]).is_err());
        rename(&mut c, "Photos", "Pictures").unwrap();
        // The folder keeps its name, so a new share must not take it silently
        let e = add(&mut c, "Photos", "/srv/data/Photos", &[]).unwrap_err();
        assert!(e.contains("already shared as Pictures"), "{e}");
        add(&mut c, "Music", "/srv/data/Music", &[]).unwrap();
        assert!(rename(&mut c, "Music", "pictures").is_err());
        assert!(rename(&mut c, "Music", "music").is_ok());
        assert!(rename(&mut c, "gone", "x").is_err());
        assert!(remove(&mut c, "gone").is_err());
        assert!(remove(&mut c, "global").is_err());
        assert!(set_access(&mut c, "Global", &[]).is_err());
        assert!(add(&mut c, "x", "/srv/data/x", &access(&[("a b", Level::Read)])).is_err());
    }

    /// As many people and folders as there may be. The emulated NAS needed 45 s for one change with half of them, when the file was
    /// read once more for each
    #[test]
    fn a_full_house_is_quick() {
        let users: Vec<String> = (0..MAX_USERS).map(|i| format!("p{i:02}{}", "x".repeat(28))).collect();
        let level = |s: usize, u: usize| [Level::None, Level::Read, Level::Write][(s + u) % 3];
        let mut text = "[global]\n".to_string();
        for s in 0..MAX_SHARES {
            let (valid, write) = rules(&users.iter().enumerate().map(|(u, n)| (n.clone(), level(s, u))).collect::<Vec<_>>()).unwrap();
            text += &format!("[Folder {s}]\n\tpath = /srv/data/{s}\n\tread only = yes\n\tvalid users = {valid}\n\twrite list = {write}\n");
        }
        let c = Conf::parse(&text);
        let began = std::time::Instant::now();
        let l = list(&c, &users);
        let took = began.elapsed();
        assert!(l.iter().enumerate().all(|(s, x)| x.access.iter().enumerate().all(|(u, a)| a.1 == level(s, u))));
        // 0.3 s without optimization on a PC, more than two minutes as it was
        assert!(took.as_secs() < 10, "{took:?}");
    }

    #[test]
    fn reads_the_user_list() {
        assert_eq!(users("marc:AAAA==\nanna:BBBB==\n\nbad name:x\nnobody:y\n"), ["anna", "marc"]);
        assert!(users("").is_empty());
    }

    #[test]
    fn who_loses_something() {
        let users = ["anna".to_string(), "marc".to_string()];
        let of = |text: &str| list(&Conf::parse(text), &users);
        let before = of("[A]\npath = /srv/data/A\nvalid users = anna marc\nwrite list = anna\n[B]\npath = /srv/data/B\n");
        assert!(lost(&before, &before).is_empty());
        for (after, who) in [
            // B has another name, and anna only gets something
            ("[A]\npath = /srv/data/A\nvalid users = anna marc\nwrite list = anna\n[C]\npath = /srv/data/B\nwrite list = anna\n", &[][..]),
            ("[A]\npath = /srv/data/A\nvalid users = anna marc\n[B]\npath = /srv/data/B\n", &["anna"]),
            ("[A]\npath = /srv/data/A\nvalid users = anna\nwrite list = anna\n[B]\npath = /srv/data/B\n", &["marc"]),
            ("[A]\npath = /srv/data/A\nvalid users = anna marc\nwrite list = anna\n", &["anna", "marc"]),
            ("", &["anna", "marc"]),
        ] {
            assert_eq!(lost(&before, &of(after)), who, "{after}");
        }
        // By hand: nobody here knows who is in the group. Only if its folder changes
        let group = "[A]\npath = /srv/data/A\nvalid users = @family\nwrite list = @family\n";
        let before = of(&format!("{group}[B]\npath = /srv/data/B\nvalid users = anna\n"));
        for (after, who) in [
            ("[A]\npath = /srv/data/A\nvalid users = anna\nwrite list = anna\n[B]\npath = /srv/data/B\nvalid users = anna\n", &["anna", "marc"][..]),
            ("[B]\npath = /srv/data/B\nvalid users = anna\n", &["anna", "marc"]),
            (&format!("{group}[C]\npath = /srv/data/B\nvalid users = anna\n"), &[]),
            (&format!("{group}[B]\npath = /srv/data/B\nvalid users = marc\n"), &["anna"]),
        ] {
            assert_eq!(lost(&before, &of(after)), who, "{after}");
        }
    }
}

//! Rules of single folders, and the numbers of the people in them. How it works: `common/src/rules.rs`.

use crate::env::{failed, Env};
use crate::ops;
use feather_common::rules::{self, People, FIRST_NUMBER, LAST_NUMBER};
use feather_common::shares::Access;
#[cfg(target_os = "linux")]
use feather_common::shares::Level;
use feather_common::util::random;
use feather_common::Res;
use std::path::PathBuf;

pub const PEOPLE: &str = "/etc/feather/people";
/// Exists if the kernel's file server listens to rules of single folders
const KERNEL: &str = "/sys/module/ksmbd/parameters/folder_rules";
/// Stands in the comment field of the accounts that we make
const MARK: &str = "featherNAS person";

pub fn known(env: &Env) -> bool {
    env.has(KERNEL)
}

pub fn people(env: &Env) -> People {
    rules::people(&env.read(PEOPLE).unwrap_or_default())
}

// --- Numbers ----------------------------------------------------------------------------------

/// Gives everybody who has an account a number, and forgets the numbers of the others. So somebody who gets the name
/// of a person who was removed does not get their folders. True if the file server has to read the accounts again.
pub fn sync_people(env: &Env, users: &[String]) -> Res<bool> {
    let old = people(env);
    let mut new: People = vec![];
    for u in users {
        let n = match old.iter().find(|(name, _)| name == u) {
            Some((_, n)) => *n,
            None => fresh_number(old.iter().chain(&new).map(|(_, n)| *n).collect())?,
        };
        new.push((u.clone(), n));
    }
    if new != old {
        let text: String = new.iter().map(|(name, n)| format!("{name} {n}\n")).collect();
        env.write(PEOPLE, &text, 0o644, None)?;
    }
    let passwd = accounts(env, &new)?;
    Ok(new != old || passwd)
}

fn fresh_number(taken: Vec<u32>) -> Res<u32> {
    loop {
        let mut b = [0; 4];
        random(&mut b).map_err(|e| failed(PEOPLE, &e))?;
        let n = u32::from_le_bytes(b);
        if (FIRST_NUMBER..=LAST_NUMBER).contains(&n) && !taken.contains(&n) {
            return Ok(n);
        }
    }
}

/// The file server takes the groups of a person from the usual files. They come from the image at every start, so ours
/// are added again. A kernel that does not know the rules gets no numbers: then such folders stay closed.
fn accounts(env: &Env, people: &People) -> Res<bool> {
    let people: &[(String, u32)] = if known(env) { people } else { &[] };
    let (Some(passwd), Some(group)) = (env.read("/etc/passwd"), env.read("/etc/group")) else { return Ok(false) };
    let not_ours = |text: &str, ours: fn(&str) -> bool| -> String {
        text.lines().filter(|l| !l.is_empty() && !ours(l)).flat_map(|l| [l, "\n"]).collect()
    };
    let mut p = not_ours(&passwd, |l| l.split(':').nth(4) == Some(MARK));
    let mut g = not_ours(&group, |l| l.starts_with("p-"));
    for (name, n) in people {
        // Somebody with the name of an account of the system, such as "mail": the first line counts, and any will do
        p += &format!("{name}:x:65534:65534:{MARK}:/:/bin/false\n");
        g += &format!("p-{name}:x:{n}:{name}\n");
    }
    let mut changed = false;
    // The groups first: an account without its group only means less
    for (file, old, new) in [("/etc/group", group, g), ("/etc/passwd", passwd, p)] {
        if new != old {
            env.write(file, &new, 0o644, None)?;
            changed = true;
        }
    }
    Ok(changed)
}
// --- Folders ----------------------------------------------------------------------------------

/// A share, and who may do what in all of it
#[cfg_attr(not(target_os = "linux"), allow(dead_code))]
struct Place {
    top: PathBuf,
    share: Access,
    people: People,
}

/// `None` takes the rules away: from now on the same as the folder above.
pub fn set(env: &Env, share: &str, path: &str, access: Option<&Access>) -> Res<String> {
    if !known(env) {
        return Err("This system has no rules for single folders yet.".into());
    }
    let top = ops::share_folder(env, share)?;
    if let Some(a) = access {
        ops::known_users(env, a)?;
    }
    let mut lost = vec![];
    let done = apply(&Place { top, share: ops::share_access(env, share)?, people: people(env) }, path, access, &mut lost);
    // Also after a failure: a part of it may count already. The kernel looks at open files again by itself, but only after a second
    let ended = ops::disconnect(env, &lost, false);
    ops::both(done, ended)
}

#[cfg(target_os = "linux")]
fn apply(at: &Place, path: &str, access: Option<&Access>, lost: &mut Vec<String>) -> Res<String> {
    let why = |e: std::io::Error| match e.raw_os_error() {
        Some(libc::ENOENT) => "That folder does not exist any more.".into(),
        Some(libc::ENOTDIR | libc::ELOOP) => "Only a folder can have rules of its own.".into(),
        _ => failed("rules", &e),
    };
    let (dir, now) = rules::walk(&at.top, path).map_err(why)?.pop().ok_or("That folder does not exist any more.")?;
    let rights = || rules::rights(&at.top, path, &at.share, &at.people).map(|r| r.access);
    let had = rights().map_err(why)?;
    let Some(access) = access else {
        if now.has_rules() {
            let done = rules::unset(&dir);
            less(&had, &rights().unwrap_or_default(), lost);
            done.map_err(why)?;
        }
        return Ok(String::new());
    };
    let list = rules::encode(access, &at.people)?;
    // The bin first. After a power cut in between, the folder has its old rules, and that is what the page shows. The other
    // way round, it would look closed while its deleted files are still open
    let before = close_in_bin(at, path, access, lost);
    let done = rules::set(&dir, &list);
    // If somebody has moved it away just now, everybody who had something counts as shut out
    less(&had, &rights().unwrap_or_default(), lost);
    done.map_err(why)?;
    // Once more, for what was deleted in the meantime
    if let Err(e) = before.and(close_in_bin(at, path, access, lost)) {
        feather_common::log!("feather-ctl: rules in the recycle bin: {e}");
        return Err("The folder has its new rules, but its deleted files in the recycle bin still have the old ones. Empty the recycle bin.".into());
    }
    Ok(String::new())
}

#[cfg(not(target_os = "linux"))]
fn apply(_: &Place, _: &str, _: Option<&Access>, _: &mut Vec<String>) -> Res<String> {
    Err("This system has no rules for single folders yet.".into())
}

/// Adds everybody who had more than they have now.
#[cfg(target_os = "linux")]
fn less(had: &Access, has: &Access, lost: &mut Vec<String>) {
    for (p, l) in had {
        if has.iter().find(|(n, _)| n == p).map_or(Level::None, |(_, l)| *l) < *l && !lost.contains(p) {
            lost.push(p.clone());
        }
    }
}

/// What was deleted from this folder before has the old rules, or none. This closes it for those who are shut out now.
///
/// It never opens anything. The names in the bin do not say for certain where something comes from: the kernel adds " (2)"
/// if the rules were different at that time, and `Docs (2)` may as well be the place of a folder that really has this name.
/// So who could not get at something in there before cannot do it now either, whatever the new rules say.
#[cfg(target_os = "linux")]
fn close_in_bin(at: &Place, path: &str, new: &Access, lost: &mut Vec<String>) -> std::io::Result<()> {
    use crate::marks;
    use feather_common::kernel::stat_open;
    use feather_common::rules::Rights;
    use feather_common::shares::BIN;
    use std::io::{Error, ErrorKind};
    use std::os::{fd::AsRawFd, unix::ffi::OsStrExt};
    let mut steps = match rules::walk(&at.top, BIN) {
        // No bin, or a link in its place, which the kernel does not use either
        Err(e) if matches!(e.raw_os_error(), Some(libc::ENOENT | libc::ENOTDIR | libc::ELOOP)) => return Ok(()),
        s => s?,
    };
    let (Some((bin, b)), Some((_, top))) = (steps.pop(), steps.pop()) else { return Ok(()) };
    let r = Rights::share(&top, &at.share, &at.people).enter(BIN.as_bytes(), &b, &at.people);
    let mut found = vec![(bin, b, r)];
    for name in path.split('/') {
        let mut next = vec![];
        for (dir, _, r) in &found {
            for e in std::fs::read_dir(format!("/proc/self/fd/{}", dir.as_raw_fd()))? {
                let e = e?.file_name();
                if !e.to_str().is_some_and(|e| stands_for(e, name)) {
                    continue;
                }
                let (fd, f) = match rules::child(dir, &e) {
                    // A file or a link, or somebody has just moved it
                    Err(e) if matches!(e.raw_os_error(), Some(libc::ENOENT | libc::ENOTDIR | libc::ELOOP)) => continue,
                    c => c?,
                };
                let r = r.enter(e.as_bytes(), &f, &at.people);
                next.push((fd, f, r));
            }
        }
        found = next;
    }
    for (dir, f, r) in found {
        // With rules of its own, what they say. Without, what everybody can do there now
        let had = if r.own { &r.rules } else { &r.access };
        let new = |p: &str| new.iter().find(|(n, _)| n == p).map_or(Level::None, |(_, l)| *l);
        let left: Access = had.iter().map(|(p, l)| (p.clone(), new(p).min(*l))).collect();
        less(had, &left, lost);
        let list = rules::encode(&left, &at.people).map_err(|m| Error::new(ErrorKind::InvalidData, m.into_owned()))?;
        if !f.has_rules() || f.acl != list {
            let event = marks::event(marks::get(&dir, b""), &stat_open(&dir)?, None);
            rules::set(&dir, &list)?;
            // This has changed the time of the folder. It must not look as if somebody had deleted all of it just now
            let _ = match event {
                Some(e) => marks::set(&dir, b"", Some(e.mark())),
                None => std::fs::File::open(format!("/proc/self/fd/{}/.", dir.as_raw_fd()))
                    .and_then(|d| d.set_modified(std::time::UNIX_EPOCH + std::time::Duration::from_secs(crate::env::now() + 5))),
            };
        }
    }
    Ok(())
}

/// The file helper of the page can move files into the recycle bin, but it cannot make a folder there that is closed to
/// the same people as the one they come from.
#[cfg(target_os = "linux")]
pub fn prepare_bin(env: &Env, share: &str, path: &str) -> Res<String> {
    crate::files::prepare_bin(env, share, path).map(|()| String::new())
}

#[cfg(not(target_os = "linux"))]
pub fn prepare_bin(_: &Env, _: &str, _: &str) -> Res<String> {
    Err("This system has no recycle bin yet.".into())
}

#[cfg(any(target_os = "linux", test))]
fn stands_for(in_bin: &str, name: &str) -> bool {
    let (a, b) = (in_bin.to_lowercase(), name.to_lowercase());
    let numbered = || {
        let (stem, n) = a.strip_suffix(')')?.rsplit_once(" (")?;
        let number = !n.is_empty() && n.bytes().all(|c| c.is_ascii_digit());
        // A long name is cut to make room for the number
        Some(number && (stem == b || (in_bin.len() > 250 && b.starts_with(stem))))
    };
    a == b || numbered().unwrap_or(false)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn names_in_the_bin() {
        for s in ["Docs", "docs", "Docs (2)", "DOCS (17)"] {
            assert!(stands_for(s, "Docs"), "{s}");
        }
        for s in ["Doc", "Docs2", "Docs (x)", "Docs ()", "Docs(2)", "Docs (2) ", "Docs (2) (3)"] {
            assert!(!stands_for(s, "Docs"), "{s}");
        }
        assert!(stands_for("Docs (2) (3)", "Docs (2)"));
        let long = "x".repeat(255);
        assert!(stands_for(&format!("{} (2)", &long[..251]), &long));
    }
}

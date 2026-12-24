//! Rules of single folders, and the numbers of the people in them. How it works: `common/src/rules.rs`.

use crate::env::{failed, Env};
use crate::ops;
use feather_common::rules::{self, People, FIRST_NUMBER, LAST_NUMBER};
use feather_common::shares::Access;
use feather_common::util::random;
use feather_common::Res;
use std::path::Path;

const PEOPLE: &str = "/etc/feather/people";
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

/// `None` takes the rules away: from now on the same as the folder above.
pub fn set(env: &Env, share: &str, path: &str, access: Option<&Access>) -> Res<String> {
    if !known(env) {
        return Err("This system has no rules for single folders yet.".into());
    }
    let top = ops::share_folder(env, share)?;
    let list = match access {
        Some(a) => {
            ops::known_users(env, a)?;
            Some(rules::encode(a, &people(env))?)
        }
        None => None,
    };
    apply(&top, path, list.as_deref())
}

#[cfg(target_os = "linux")]
fn apply(top: &Path, path: &str, list: Option<&[u8]>) -> Res<String> {
    let why = |e: std::io::Error| match e.raw_os_error() {
        Some(libc::ENOENT) => "That folder does not exist any more.".into(),
        Some(libc::ENOTDIR | libc::ELOOP) => "Only a folder can have rules of its own.".into(),
        _ => failed("rules", &e),
    };
    let (dir, now) = rules::walk(top, path).map_err(why)?.pop().ok_or("That folder does not exist any more.")?;
    let Some(list) = list else {
        if now.has_rules() {
            rules::unset(&dir).map_err(why)?;
        }
        return Ok(String::new());
    };
    rules::set(&dir, list).map_err(why)?;
    // What was deleted from this folder before has the old rules, or none
    let mut open = false;
    for d in in_bin(top, path) {
        if let Err(e) = rules::set(&d, list) {
            feather_common::log!("feather-ctl: rules in the recycle bin: {e}");
            open = true;
        }
    }
    if open {
        return Err("The folder has its new rules, but its deleted files in the recycle bin still have the old ones. Empty the recycle bin.".into());
    }
    Ok(String::new())
}

#[cfg(not(target_os = "linux"))]
fn apply(_: &Path, _: &str, _: Option<&[u8]>) -> Res<String> {
    Err("This system has no rules for single folders yet.".into())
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

/// The folders in the recycle bin that stand for this one. The kernel adds " (2)" to a name if the rules were
/// different at that time, and takes "Docs" and "docs" for the same.
#[cfg(target_os = "linux")]
fn in_bin(top: &Path, path: &str) -> Vec<std::os::fd::OwnedFd> {
    use feather_common::shares::BIN;
    use std::os::fd::AsRawFd;
    let Some((bin, _)) = rules::walk(top, BIN).ok().and_then(|mut v| v.pop()) else { return vec![] };
    let mut found = vec![bin];
    for name in path.split('/') {
        let mut next = vec![];
        for dir in &found {
            let Ok(all) = std::fs::read_dir(format!("/proc/self/fd/{}", dir.as_raw_fd())) else { continue };
            for e in all.flatten() {
                let e = e.file_name();
                if e.to_str().is_some_and(|e| stands_for(e, name)) {
                    next.extend(rules::child(dir, &e).ok().map(|(fd, _)| fd));
                }
            }
        }
        found = next;
    }
    found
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

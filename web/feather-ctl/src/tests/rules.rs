//! Rules of single folders and the numbers of people.

use super::*;
use feather_common::rules;

const KNOWS: &str = "/sys/module/ksmbd/parameters/folder_rules";
const PEOPLE: &str = "/etc/feather/people";

fn number(t: &Tree, name: &str) -> Option<u32> {
    rules::people(&t.read(PEOPLE)).iter().find(|(p, _)| p == name).map(|(_, n)| *n)
}

#[test]
fn numbers_of_people() {
    let t = Tree::new("numbers");
    // Before the update to this version nobody had one
    ops::start_people(&t.0).unwrap();
    let (anna, marc) = (number(&t, "anna").unwrap(), number(&t, "marc").unwrap());
    assert!(anna != marc && anna >= rules::FIRST_NUMBER);
    assert!(!t.read("/etc/group").contains("anna"), "this kernel does not know rules, so it gets no numbers");
    ops::publish(&t.0).unwrap();
    assert_eq!(t.json("state").get("can_rules").as_bool(), Some(false));

    t.put(KNOWS, "Y\n");
    let system = t.read("/etc/passwd");
    t.put("/etc/group", &(t.read("/etc/group") + "mail:x:8:\np-old:x:5000000:old\n"));
    for _ in 0..2 {
        ops::start_people(&t.0).unwrap();
        assert_eq!((number(&t, "anna"), number(&t, "marc")), (Some(anna), Some(marc)), "they stay the same");
        assert!(t.read("/etc/passwd").starts_with(&system));
        assert_eq!(t.read("/etc/passwd").matches("anna:x:65534:65534:").count(), 1);
        let g = t.read("/etc/group");
        assert_eq!(g.matches(&format!("p-anna:x:{anna}:anna\n")).count(), 1, "{g}");
        assert!(g.contains("mail:x:8:\n") && !g.contains("p-old"), "{g}");
    }
    ops::publish(&t.0).unwrap();
    let state = t.json("state");
    assert_eq!(state.get("can_rules").as_bool(), Some(true));
    assert_eq!(rules::people_from(&state), rules::people(&t.read(PEOPLE)));

    // A damaged file: everybody gets a new number. Their folders are closed then, not open to somebody else
    t.put(PEOPLE, &format!("anna {marc}\nmarc {marc}\n"));
    ops::start_people(&t.0).unwrap();
    assert!(number(&t, "anna").unwrap() != marc && number(&t, "marc").unwrap() != marc);
}

#[test]
fn refusals() {
    let t = Tree::new("norules");
    t.run("share|add|A|anna=write", "").unwrap();
    fs::create_dir_all(t.0.path("/srv/data/A/x")).unwrap();
    assert!(t.run("folder|access|A|x|anna=write", "").unwrap_err().contains("no rules for single folders"));
    assert!(t.run("folder|same|A|x", "").unwrap_err().contains("no rules for single folders"));
    t.put(KNOWS, "Y\n");
    assert!(t.run("folder|access|B|x|anna=write", "").is_err(), "no such share");
    assert!(t.run("folder|access|A|x|ghost=write", "").unwrap_err().contains("ghost"));
    for p in ["", "/x", "x/", "../A/x", "x/..", "Recycle bin", "recycle BIN/x"] {
        assert!(t.run(&format!("folder|access|A|{p}|anna=write"), "").is_err(), "{p:?}");
    }
    t.put(CONF, "[global]\n[E]\npath = /etc\n[D]\npath = /srv/data/../../etc\n");
    for s in ["E", "D"] {
        assert!(t.run(&format!("folder|access|{s}|feather|anna=write"), "").unwrap_err().contains("by hand"), "{s}");
    }
}

#[cfg(unix)]
#[test]
fn a_name_that_comes_back() {
    let t = Tree::new("again");
    t.tool("/usr/sbin/ksmbd.adduser", with_programs::FAKE_ADDUSER);
    t.tool("/usr/bin/sv", "echo sv $@ >> $R/calls");
    t.tool("/usr/sbin/ksmbd.control", "echo control $@ >> $R/calls; grep -c ^p-tom: $R/etc/group >> $R/calls");
    t.put("/run/ksmbd.lock", "1");
    t.put(KNOWS, "Y\n");
    t.run("user|add|tom", "12345678\n").unwrap();
    let first = number(&t, "tom").unwrap();
    assert_eq!(t.calls().last().unwrap(), "1", "the file server has to look again after the number is there");
    let _ = fs::remove_file(t.0.path("/calls"));
    t.run("user|remove|tom", "").unwrap();
    assert!(number(&t, "tom").is_none() && !t.read("/etc/group").contains("tom") && !t.read("/etc/passwd").contains("tom"));
    assert_eq!(t.calls().last().unwrap(), "sv -w 45 restart ksmbd", "nobody stays connected under a name that is gone");
    t.run("user|add|tom", "12345678\n").unwrap();
    assert_ne!(number(&t, "tom").unwrap(), first);
    // The owner of the page is one of them
    ops::button(&t.0, t.0.uptime(), &|| ()).unwrap();
    t.run("admin|setup|robin", "button\n1234567890\n").unwrap();
    assert!(number(&t, "robin").is_some());
}

/// The message says that the NAS should be restarted. The person must not be back after that
#[cfg(unix)]
#[test]
fn removed_for_good_before_the_connections_end() {
    let t = Tree::new("gone");
    t.tool("/usr/sbin/ksmbd.adduser", with_programs::FAKE_ADDUSER);
    t.tool("/usr/lib/feather/settings", "cat $R/etc/ksmbd/ksmbdpwd.db $R/etc/ksmbd/ksmbd.conf $R/etc/feather/people > $R/stored");
    t.put("/run/ksmbd.lock", "1");
    t.put(KNOWS, "Y\n");
    t.put(CONF, "[global]\n[A]\npath = /srv/data/A\nvalid users = anna\nwrite list = anna\n");
    t.run("user|add|tom|A=write", "12345678\n").unwrap();
    assert_eq!(t.read("/stored").matches("tom").count(), 4, "account, two lists, number: {}", t.read("/stored"));
    t.tool("/usr/bin/sv", "grep -c tom $R/stored > $R/when; exit 1");
    assert!(t.run("user|remove|tom", "").unwrap_err().contains("may still be connected"));
    assert_eq!(t.read("/when"), "0\n");
    assert!(!t.read("/stored").contains("tom"));
}

/// On a real file system. Only root can give folders away
#[cfg(target_os = "linux")]
#[test]
fn folders_on_the_disk() {
    use feather_common::rules::FILES;
    use feather_common::shares::Level::{self, *};
    use std::os::unix::fs::{chown, symlink, MetadataExt};
    // SAFETY: no preconditions.
    if unsafe { libc::getuid() } != 0 {
        println!("SKIPPED: needs root");
        return;
    }
    let t = Tree::new("folders");
    t.put("/etc/passwd", "feather-files:x:1000:1000::/:/bin/false\n");
    t.put("/etc/group", "feather-files:x:1000:\n");
    t.put(KNOWS, "Y\n");
    t.run("share|add|A|anna=write|marc=write", "").unwrap();
    let top = t.0.path("/srv/data/A");
    let bin = "Recycle bin";
    for d in ["Private", "Private/in", "Open", bin, "Recycle bin/Private", "Recycle bin/private (2)", "Recycle bin/Private (2)/in", "Recycle bin/Private (x)"] {
        fs::create_dir_all(top.join(d)).unwrap();
        chown(top.join(d), Some(FILES), Some(FILES)).unwrap();
    }
    fs::write(top.join("Private/f.txt"), "x").unwrap();
    symlink("Private", top.join("link")).unwrap();
    let access = [("anna".to_string(), Level::Write), ("marc".to_string(), Level::Write)];
    let get = |rel: &str| {
        let r = rules::rights(&top, rel, &access, &rules::people(&t.read(PEOPLE))).unwrap();
        (r.own, r.access[0].1, r.access[1].1)
    };
    assert_eq!(get("Private/in"), (false, Write, Write));

    t.run("folder|access|A|Private|anna=write|marc=none", "").unwrap();
    assert_eq!((get("Private"), get("Private/in"), get("Open")), ((true, Write, None), (false, Write, None), (false, Write, Write)));
    let m = fs::metadata(top.join("Private")).unwrap();
    assert_eq!((m.uid(), m.gid(), m.mode() & 0o7777), (0, 0, 0o770));
    // Deleted files of this folder get the same rules, other folders in the bin do not
    for (d, own) in [("Private", true), ("private (2)", true), ("Private (2)", true), ("Private (x)", false)] {
        assert_eq!(get(&format!("{bin}/{d}")).0, own, "{d}");
    }
    // Other rules in place of the first ones. Who is not named gets nothing, and nobody gets back what was closed before
    t.run("folder|access|A|Private|marc=read", "").unwrap();
    assert_eq!((get("Private/in"), get("Recycle bin/Private (2)/in")), ((false, None, Read), (false, None, None)));
    // Rules in a folder that has some
    t.run("folder|access|A|Private/in|anna=write|marc=write", "").unwrap();
    assert_eq!(get("Private/in"), (true, None, Write));
    // Damaged: the page can write them again
    for cmd in ["setfacl -b", "chmod 0"] {
        let d = top.join("Private");
        if std::process::Command::new("sh").arg("-c").arg(format!("{cmd} '{}'", d.display())).status().is_ok_and(|s| s.success()) {
            assert_eq!((get("Private").1, get("Private").2), (None, None), "{cmd}");
        }
        t.run("folder|access|A|Private|anna=read", "").unwrap();
        assert_eq!(get("Private"), (true, Read, None));
    }

    for p in ["link", "link/in", "Private/f.txt", "gone"] {
        assert!(t.run(&format!("folder|access|A|{p}|anna=write"), "").is_err(), "{p}");
    }
    assert!(t.run("folder|access|A|gone|anna=write", "").unwrap_err().contains("does not exist"));

    t.run("folder|same|A|Private/in", "").unwrap();
    t.run("folder|same|A|Private", "").unwrap();
    t.run("folder|same|A|Private", "").unwrap();
    assert_eq!((get("Private"), get("Private/in")), ((false, Write, Write), (false, Write, Write)));
    let m = fs::metadata(top.join("Private")).unwrap();
    assert_eq!((m.uid(), m.gid(), m.mode() & 0o7777), (FILES, FILES, 0o775));
    assert!(get("Recycle bin/Private").0, "what was deleted while it was private stays private");
    // Emptying the bin and its daily tidying work in there, too
    fs::write(top.join("Recycle bin/Private/old"), "x").unwrap();
    fs::write(top.join("Recycle bin/old"), "x").unwrap();
    let said = t.run("share|empty-bin|A", "").unwrap();
    assert!(said.starts_with("1 file deleted from the recycle bin. These folders have rules of their own and are still there: "), "{said}");
    assert!(top.join("Recycle bin/Private/old").exists() && !top.join("Recycle bin/old").exists());
    assert!(t.json("job").get("result").get("ask").as_str().unwrap().ends_with("Delete them for good as well?"));
    assert_eq!(t.run("share|empty-bin|A|sure", "").unwrap(), "The recycle bin is empty. 1 file deleted.");
    assert_eq!(fs::read_dir(top.join(bin)).unwrap().count(), 0);
}

/// Rules of a folder count at once, but a file that is open already is looked at only once per second
#[cfg(target_os = "linux")]
#[test]
fn who_is_shut_out_of_a_folder_is_disconnected() {
    use feather_common::rules::FILES;
    use std::os::unix::fs::chown;
    // SAFETY: no preconditions.
    if unsafe { libc::getuid() } != 0 {
        println!("SKIPPED: needs root");
        return;
    }
    const END: &str = "/sys/class/ksmbd-control/end_sessions";
    let t = Tree::new("shutout");
    t.put("/etc/passwd", "feather-files:x:1000:1000::/:/bin/false\n");
    t.put("/etc/group", "feather-files:x:1000:\n");
    t.put(KNOWS, "Y\n");
    t.run("share|add|A|anna=write|marc=write", "").unwrap();
    for d in ["Private", "Recycle bin", "Recycle bin/Private"] {
        let d = t.0.path("/srv/data/A").join(d);
        fs::create_dir_all(&d).unwrap();
        chown(d, Some(FILES), Some(FILES)).unwrap();
    }
    t.put("/run/ksmbd.lock", "1");
    t.tool("/usr/bin/sv", "echo \"$@\" >> $R/calls");
    let who = |args: &str| {
        t.put(END, "");
        t.run(args, "").unwrap();
        t.read(END)
    };
    assert_eq!(who("folder|access|A|Private|anna=write|marc=read"), "marc");
    assert_eq!(who("folder|access|A|Private|anna=write|marc=read"), "", "nothing new");
    assert_eq!(who("folder|access|A|Private|anna=write|marc=none"), "marc");
    assert_eq!(who("folder|same|A|Private"), "", "marc gets more");
    assert_eq!(who("folder|access|A|Private|marc=write"), "anna");
    assert!(t.calls().is_empty(), "nobody else notices");
    // Without rules of its own, a folder is what the one above it is
    assert_eq!(who("folder|same|A|Private"), "");
    t.run("share|access|A|anna=read|marc=write", "").unwrap();
    assert_eq!(who("folder|access|A|Private|anna=write|marc=write"), "");
    assert_eq!(who("folder|same|A|Private"), "anna");
}

/// Somebody who is shut out moves the folder around a closed one into the bin. It must not be deleted because of that
#[cfg(target_os = "linux")]
#[test]
fn a_closed_folder_in_the_bin_waits_for_the_owner() {
    use feather_common::rules::FILES;
    use std::os::unix::fs::{chown, MetadataExt, PermissionsExt};
    // SAFETY: no preconditions.
    if unsafe { libc::getuid() } != 0 {
        println!("SKIPPED: needs root");
        return;
    }
    let t = Tree::new("waits");
    t.put("/etc/passwd", "feather-files:x:1000:1000::/:/bin/false\n");
    t.put("/etc/group", "feather-files:x:1000:\n");
    t.put(KNOWS, "Y\n");
    t.run("share|add|A|anna=write|marc=write", "").unwrap();
    let top = t.0.path("/srv/data/A");
    let file = |p: &str, year: &str| {
        let p = top.join(p);
        fs::create_dir_all(p.parent().unwrap()).unwrap();
        fs::write(&p, "x").unwrap();
        for d in p.ancestors().take_while(|d| **d != top) {
            chown(d, Some(FILES), Some(FILES)).unwrap();
        }
        // Only the time of change can be set by hand, not when something has got into the bin. So the limit is in the future
        assert!(std::process::Command::new("touch").arg("-d").arg(year).arg(&p).status().unwrap().success());
    };
    for p in ["P/Secret/s.txt", "P/Secret/in/t.txt", "P/open.txt", "P/sub/u.txt", "Recycle bin/old.txt"] {
        file(p, "2026-01-02");
    }
    t.run("folder|access|A|P/Secret|anna=write", "").unwrap();
    let secret = |p: &str| (top.join(p).join("s.txt").exists(), top.join(p).join("in/t.txt").exists(), fs::metadata(top.join(p)).unwrap().ctime());
    fs::rename(top.join("P"), top.join("Recycle bin/P")).unwrap();
    let was = secret("Recycle bin/P/Secret");
    let tidy = || {
        let mut done = ops::Emptied { account: FILES, ..Default::default() };
        ops::empty(&top.join("Recycle bin"), Some(ops_now() + 1000), ops::MAX_DEPTH, &mut done).unwrap();
        done
    };
    // Also with the trick that makes the folder look as if it had always been there
    for trick in [false, true] {
        if trick {
            fs::write(top.join("Recycle bin/P/new"), "").unwrap();
            fs::set_permissions(top.join("Recycle bin/P"), fs::Permissions::from_mode(0o775)).unwrap();
            fs::remove_file(top.join("Recycle bin/P/new")).unwrap();
        }
        let done = tidy();
        assert_eq!(done.with_rules, ["Secret"]);
        assert_eq!(secret("Recycle bin/P/Secret"), was, "trick: {trick}");
    }
    assert!(!top.join("Recycle bin/P/sub").exists() && !top.join("Recycle bin/P/open.txt").exists(), "the rest goes as always");
    ops::tidy_bins(&t.0);
    assert_eq!(secret("Recycle bin/P/Secret"), was);

    let said = t.run("share|empty-bin|A", "").unwrap();
    assert_eq!(said, "0 files deleted from the recycle bin. Secret has rules of its own and is still there.");
    let ask = "Secret has rules of its own for who can use it. Delete it for good as well?";
    assert_eq!(t.json("job").get("result").get("ask").as_str(), Some(ask));
    assert_eq!(secret("Recycle bin/P/Secret"), was);
    // The way back
    fs::rename(top.join("Recycle bin/P"), top.join("P")).unwrap();
    assert_eq!(secret("P/Secret"), was);
    fs::rename(top.join("P"), top.join("Recycle bin/P")).unwrap();
    assert_eq!(t.run("share|empty-bin|A|sure", "").unwrap(), "The recycle bin is empty. 2 files deleted.");
}

fn ops_now() -> u64 {
    crate::env::now()
}

/// What the page's file helper needs before it can delete a file in a folder with rules
#[cfg(target_os = "linux")]
#[test]
fn a_place_in_the_bin() {
    use feather_common::rules::FILES;
    use std::os::unix::fs::{chown, symlink, MetadataExt};
    // SAFETY: no preconditions.
    if unsafe { libc::getuid() } != 0 {
        println!("SKIPPED: needs root");
        return;
    }
    let t = Tree::new("place");
    t.put("/etc/passwd", "feather-files:x:1000:1000::/:/bin/false\n");
    t.put("/etc/group", "feather-files:x:1000:\n");
    t.put(KNOWS, "Y\n");
    t.run("share|add|A|anna=write|marc=write", "").unwrap();
    let top = t.0.path("/srv/data/A");
    for d in ["Open", "Open/Private", "Open/Private/in", "Open/Private/other"] {
        fs::create_dir(top.join(d)).unwrap();
        chown(top.join(d), Some(FILES), Some(FILES)).unwrap();
        // Whatever other tests do to the umask of this process
        fs::set_permissions(top.join(d), std::os::unix::fs::PermissionsExt::from_mode(0o755)).unwrap();
    }
    t.run("folder|access|A|Open/Private|anna=write", "").unwrap();
    assert!(t.run("bin|prepare|A|Open/Private/in", "").is_err(), "no recycle bin yet");
    fs::create_dir(top.join("Recycle bin")).unwrap();
    chown(top.join("Recycle bin"), Some(FILES), Some(FILES)).unwrap();
    // Somebody has put a folder there that is open to more people. It is not used
    fs::create_dir_all(top.join("Recycle bin/open/Private")).unwrap();
    for d in ["Recycle bin/open", "Recycle bin/open/Private"] {
        chown(top.join(d), Some(FILES), Some(FILES)).unwrap();
        fs::set_permissions(top.join(d), std::os::unix::fs::PermissionsExt::from_mode(0o755)).unwrap();
    }
    for _ in 0..2 {
        t.run("bin|prepare|A|Open/Private/in", "").unwrap();
    }
    let all = |d: &str| {
        let mut v: Vec<String> = fs::read_dir(top.join(d)).unwrap().map(|e| e.unwrap().file_name().into_string().unwrap()).collect();
        v.sort();
        v
    };
    assert_eq!((all("Recycle bin"), all("Recycle bin/open")), (vec!["open".into()], vec!["Private".into(), "Private (2)".into()]));
    assert_eq!((all("Recycle bin/open/Private (2)"), all("Recycle bin/open/Private")), (vec!["in".to_string()], vec![]));
    let look = |d: &str| {
        let f = rules::walk(&top, d).unwrap().pop().unwrap().1;
        (f.uid, f.gid, f.mode, f.acl)
    };
    assert_eq!(look("Recycle bin/open/Private (2)"), look("Open/Private"));
    assert_eq!(look("Recycle bin/open/Private (2)/in"), look("Open/Private/in"));
    assert_eq!(fs::metadata(top.join("Recycle bin/open/Private (2)/in")).unwrap().uid(), FILES);

    // Links are not followed, neither here nor there
    symlink("/etc", top.join("out")).unwrap();
    assert!(t.run("bin|prepare|A|out", "").is_err() && t.run("bin|prepare|A|gone", "").is_err());
    assert!(t.run("bin|prepare|A|Recycle bin/open", "").is_err() && t.run("bin|prepare|A|../A", "").is_err());
    fs::rename(top.join("Recycle bin"), top.join("old")).unwrap();
    symlink("old", top.join("Recycle bin")).unwrap();
    assert!(t.run("bin|prepare|A|Open/Private/other", "").is_err());
    assert_eq!(all("old/open/Private (2)"), ["in"]);
}

/// Rules for `Docs` must never open what was deleted from a folder that is really called `Docs (2)`
#[cfg(target_os = "linux")]
#[test]
fn the_bin_is_only_closed_never_opened() {
    use feather_common::rules::FILES;
    use feather_common::shares::Level::{self, *};
    use std::os::unix::fs::{chown, PermissionsExt};
    // SAFETY: no preconditions.
    if unsafe { libc::getuid() } != 0 {
        println!("SKIPPED: needs root");
        return;
    }
    let t = Tree::new("twins");
    t.put("/etc/passwd", "feather-files:x:1000:1000::/:/bin/false\n");
    t.put("/etc/group", "feather-files:x:1000:\n");
    t.put(USERS, "anna:AAAA==\nmarc:BBBB==\ntv:CCCC==\n");
    t.put(KNOWS, "Y\n");
    t.run("share|add|A|anna=write|marc=write|tv=read", "").unwrap();
    let top = t.0.path("/srv/data/A");
    let make = |d: &str| {
        fs::create_dir(top.join(d)).unwrap();
        fs::set_permissions(top.join(d), fs::Permissions::from_mode(0o775)).unwrap();
        chown(top.join(d), Some(FILES), Some(FILES)).unwrap();
    };
    for d in ["Docs", "Docs (2)", "Docs (2)/in", "docs (3)", "Other", "Recycle bin", "Recycle bin/Docs", "Recycle bin/Docs (4)"] {
        make(d);
    }
    let access = [("anna".to_string(), Write), ("marc".to_string(), Write), ("tv".to_string(), Read)];
    let get = |rel: &str| {
        let r = rules::rights(&top, rel, &access, &rules::people(&t.read(PEOPLE))).unwrap();
        (r.access[0].1, r.access[1].1, r.access[2].1)
    };
    // A real folder with a number in its name, only for anna, and what was deleted from it
    t.run("folder|access|A|Docs (2)|anna=write", "").unwrap();
    t.run("bin|prepare|A|Docs (2)/in", "").unwrap();
    let only_anna: (Level, Level, Level) = (Write, None, None);
    assert_eq!((get("Docs (2)"), get("Recycle bin/Docs (2)/in")), (only_anna, only_anna));

    // Docs is for everybody. That says nothing about the other one, however often it is said
    for rules in ["anna=write|marc=write|tv=write", "marc=write|tv=read", "tv=write", "anna=write|marc=write|tv=write"] {
        t.run(&format!("folder|access|A|Docs|{rules}"), "").unwrap();
        for d in ["Docs (2)", "Docs (2)/in"] {
            let (anna, marc, tv) = get(&format!("Recycle bin/{d}"));
            assert!(anna <= Write && marc == None && tv == None, "{rules} has opened {d}");
            assert_eq!(get(d), only_anna, "the living folder");
        }
    }
    // Who may only open the share does not get more in the bin, whatever the folder allows
    assert_eq!(get("Docs"), (Write, Write, Write));
    assert!(get("Recycle bin/Docs (4)").2 <= Read && get("Recycle bin/Docs").2 <= Read);

    // Files that were deleted under the same rules lie in one place, also those of another folder with that name
    make("Twin");
    make("Twin (2)");
    for d in ["Twin", "Twin (2)"] {
        t.run(&format!("folder|access|A|{d}|marc=write"), "").unwrap();
        t.run(&format!("bin|prepare|A|{d}"), "").unwrap();
    }
    t.run("folder|access|A|Twin (2)|marc=write|tv=write", "").unwrap();
    t.run("folder|access|A|Twin|marc=write|tv=read", "").unwrap();
    for d in ["Twin", "Twin (2)"] {
        assert_eq!(get(&format!("Recycle bin/{d}")), (None, Write, None), "{d}");
    }
    // Closing goes on through several changes: marc is out now, so he is out of everything that may come from there
    t.run("folder|access|A|Twin|tv=write", "").unwrap();
    assert_eq!((get("Recycle bin/Twin"), get("Recycle bin/Twin (2)")), ((None, None, None), (None, None, None)));
    // The files that are deleted now get a place with the new rules, and the page can look into all of them
    t.run("bin|prepare|A|Twin", "").unwrap();
    assert_eq!(get("Recycle bin/Twin (3)"), (None, None, Write));
    assert!(rules::walk(&top, "Recycle bin/Twin").unwrap().pop().unwrap().1.level(Some(rules::HELPER)) == Write);
}
/// A yes to the question about folders with rules is about nothing else, however late it comes
#[test]
fn a_yes_is_only_for_what_was_asked() {
    use feather_common::rules::FILES;
    use std::os::unix::fs::chown;
    // SAFETY: no preconditions.
    if unsafe { libc::getuid() } != 0 {
        println!("SKIPPED: needs root");
        return;
    }
    let t = Tree::new("yes");
    t.put("/etc/passwd", "feather-files:x:1000:1000::/:/bin/false\n");
    t.put("/etc/group", "feather-files:x:1000:\n");
    t.put(KNOWS, "Y\n");
    for s in ["Films", "Photos", "Docs"] {
        t.run(&format!("share|add|{s}|anna=write"), "").unwrap();
    }
    let at = |p: &str| t.0.path("/srv/data").join(p.replacen('/', "/Recycle bin/", 1));
    let put = |p: &str, rules: bool| {
        fs::create_dir_all(at(p).parent().unwrap()).unwrap();
        fs::write(at(p), "x").unwrap();
        for d in at(p).ancestors().take_while(|d| !d.ends_with("data")) {
            chown(d, Some(FILES), Some(FILES)).unwrap();
        }
        chown(at(p).parent().unwrap(), Some(if rules { 0 } else { FILES }), None).unwrap();
    };
    put("Films/Private/a", true);
    put("Films/Around/Closed/b", true);
    put("Photos/Screenshots/c", false);
    put("Docs/Secret/d", true);
    let bins = || t.json("job").get("result").get("bins").items().iter().map(|b| b.as_str().unwrap().to_string()).collect::<Vec<_>>();
    // The time since the start goes on, as it does on a NAS
    let uptime = t.0.path("/proc/uptime");
    let run = |words: &str| {
        fs::remove_file(&uptime).unwrap();
        std::os::unix::fs::symlink("/proc/uptime", &uptime).unwrap();
        t.run(words, "").unwrap()
    };
    // The yes of a page, to the question that this job has asked
    let question = || t.json("job").get("result").get("question").as_str().unwrap_or("1").to_string();
    let yes = |names: &str| run(&format!("bin|empty|sure|{}|{names}", question()));
    // Only one of them, by its own window
    run("share|empty-bin|Films");
    assert_eq!(bins(), ["Films"]);
    // Somebody else deletes things before the yes comes
    put("Films/new.txt", false);
    put("Films/Trip/new.txt", false);
    fs::create_dir(at("Films/Empty")).unwrap();
    chown(at("Films/Empty"), Some(FILES), Some(FILES)).unwrap();
    // Also a folder with rules of its own: nobody has read its name in the question
    put("Films/Taxes/t", true);
    assert_eq!(yes("Films"), "2 files deleted from the recycle bin. Something has come or changed since the question. Taxes has rules of its own and is still there.");
    assert_eq!(bins(), ["Films"], "so there is another question");
    assert!(at("Films/Taxes/t").exists());
    // One that has changed since the question, too
    fs::write(at("Films/Taxes/more"), "x").unwrap();
    assert!(yes("Films").starts_with("0 files deleted") && at("Films/Taxes/t").exists());
    // The clock was set since the question, also by a single second: no time tells any more what came later
    let up: f64 = fs::read_to_string("/proc/uptime").unwrap().split(' ').next().unwrap().parse().unwrap();
    for up in [5.0, up - 1.0] {
        fs::remove_file(&uptime).unwrap();
        t.put("/proc/uptime", &format!("{up:.2} 1.00\n"));
        assert!(t.run(&format!("bin|empty|sure|{}|Films", question()), "").unwrap().starts_with("0 files deleted") && at("Films/Taxes/t").exists());
        yes("Films");
    }
    assert_eq!(yes("Films"), "2 files deleted from the recycle bin.");
    // Nobody has asked: an old yes from another tab
    put("Films/Late/l", true);
    assert!(yes("Films").starts_with("0 files deleted") && at("Films/Late/l").exists());
    assert_eq!(yes("Films"), "1 file deleted from the recycle bin.");
    assert!(!at("Films/Private").exists() && !at("Films/Around").exists());
    assert!(at("Films/new.txt").exists() && at("Films/Trip/new.txt").exists() && at("Films/Empty").exists(), "nobody was asked about these");
    assert!(at("Photos/Screenshots/c").exists() && at("Docs/Secret/d").exists(), "nor about the other folders");
    // A new folder gets the number of one that was deleted after the question. Even if no time tells that, it is another one. The disk
    // gives a number away again only after a while, so the test writes the new one down, and a time that is a day later
    put("Films/Old/o", true);
    run("share|empty-bin|Films");
    let number = |p: &str| std::os::unix::fs::MetadataExt::ino(&fs::metadata(at(p)).unwrap()).to_string();
    let (old, asked) = (number("Films/Old"), t.read("/run/feather/bin-asked"));
    put("Films/New/n", true);
    let new = number("Films/New");
    fs::remove_dir_all(at("Films/Old")).unwrap();
    let (head, line) = asked.trim().split_once('\n').unwrap();
    let (w, h): (Vec<&str>, Vec<&str>) = (line.split(' ').collect(), head.split(' ').collect());
    assert!(w.len() == 3 && w[1] == old && w[2] != "0" && h[0] == question(), "{asked}");
    let later = h[0].parse::<u64>().unwrap() + 86_400_000_000_000;
    t.put("/run/feather/bin-asked", &format!("{later} {}\n{} {new} {}\n", h[1], w[0], w[2]));
    assert!(run(&format!("bin|empty|sure|{later}|Films")).starts_with("0 files deleted"), "nobody was asked about this one");
    assert_eq!(yes("Films"), "1 file deleted from the recycle bin.");
    // An older question on another page, and a newer one that nobody has answered
    put("Films/Private/a", true);
    run("share|empty-bin|Films");
    let first = question();
    put("Films/Private/later", true);
    put("Films/Taxes/t", true);
    run("share|empty-bin|Films");
    assert!(run(&format!("bin|empty|sure|{first}|Films")).starts_with("0 files deleted"), "that page has never named Taxes");
    assert!(yes("Films").starts_with("3 files"));
    // The folder around it goes back and is deleted once more, each time as a whole. Only its own time tells
    put("Films/Around/Private/a", true);
    chown(at("Films/Around"), Some(FILES), None).unwrap();
    run("share|empty-bin|Films");
    let out = t.0.path("/srv/data/Films/Around");
    fs::rename(at("Films/Around"), &out).unwrap();
    fs::rename(&out, at("Films/Around")).unwrap();
    assert!(yes("Films").starts_with("0 files deleted") && at("Films/Around/Private/a").exists(), "deleted after the question");
    assert_eq!(yes("Films"), "1 file deleted from the recycle bin.");
    // What goes in the same job on the way to it is no reason to ask again
    put("Films/Around/Private/a", true);
    chown(at("Films/Around"), Some(FILES), None).unwrap();
    fs::write(at("Films/Around/plain"), "x").unwrap();
    run("share|empty-bin|Films");
    assert_eq!(yes("Films"), "1 file deleted from the recycle bin.");
    // The disk writes down the time of the last tick, which may be before the question
    for i in 0..30 {
        put("Films/Private/a", true);
        run("share|empty-bin|Films");
        let q = question();
        fs::write(at("Films/Private/new"), "x").unwrap();
        assert!(run(&format!("bin|empty|sure|{q}|Films")).starts_with("0 files deleted"), "{i}");
        yes("Films");
    }
    // The clock is set while the bin is emptied: nobody can say what comes after that question
    put("Films/Private/a", true);
    fs::remove_file(&uptime).unwrap();
    t.put("/proc/uptime", &fs::read_to_string("/proc/uptime").unwrap());
    let set = std::sync::atomic::AtomicBool::new(false);
    std::thread::scope(|s| {
        s.spawn(|| {
            // The job has noted its start before it says that it runs
            while t.json("job").get("state").as_str() != Some("run") {
                std::thread::yield_now();
            }
            t.put("/proc/uptime", "5.0 1.0\n");
            set.store(true, std::sync::atomic::Ordering::Relaxed);
        });
        t.run("share|empty-bin|Films", "").unwrap();
    });
    assert!(set.into_inner());
    assert!(t.run(&format!("bin|empty|sure|{}|Films", question()), "").unwrap().starts_with("0 files deleted"), "the clock was set meanwhile");
    yes("Films");
    yes("Films");
    // All of them: only those that have such a folder are named
    put("Films/Private/a", true);
    run("bin|empty");
    let mut b = bins();
    b.sort();
    assert_eq!(b, ["Docs", "Films"]);
    assert!(!at("Photos/Screenshots").exists() && !at("Films/new.txt").exists());
    // One that is not there: nothing is touched
    assert!(t.run(&format!("bin|empty|sure|{}|Films|Gone", question()), "").is_err() && at("Films/Private/a").exists());
    assert_eq!(yes("Films|Docs"), "2 files deleted from the recycle bin.");
    assert!(!at("Films/Private").exists() && !at("Docs/Secret").exists());
}

/// Without a clock that has run evenly for 30 days nothing goes. But what nobody has noted gets its note at once, so its days begin
#[test]
fn notes_are_written_before_the_clock_can_be_trusted() {
    use crate::{clock, marks};
    // SAFETY: no preconditions.
    if unsafe { libc::getuid() } != 0 {
        println!("SKIPPED: needs root");
        return;
    }
    let t = Tree::new("notes");
    t.put("/etc/passwd", "feather-files:x:0:0::/:/bin/false\n");
    t.put("/etc/group", "feather-files:x:0:\n");
    t.put(KNOWS, "Y\n");
    t.run("share|add|A|anna=write", "").unwrap();
    t.put("/srv/data/A/Recycle bin/old", "x");
    t.put("/srv/data/A/Recycle bin/Trip/old", "x");
    let noted = |d: &str| marks::get(&fs::File::open(t.0.path("/srv/data/A/Recycle bin").join(d)).unwrap(), b"old");
    assert!(noted("").is_none() && noted("Trip").is_none());
    crate::ops::tidy_bins(&t.0);
    assert!(clock::limit(&t.0, crate::env::now()).is_none(), "the test is about this case");
    let (a, b) = (noted("").unwrap(), noted("Trip").unwrap());
    assert!(a.who == 0 && b.who == 0 && a.at > 0 && b.at > 0);
    crate::ops::tidy_bins(&t.0);
    assert_eq!((noted(""), noted("Trip")), (Some(a), Some(b)), "only once");
}

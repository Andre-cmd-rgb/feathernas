//! Downloads: the switch, our list and the hand-over of finished files.

use super::*;
use feather_common::torrents::{self, Stage};

const A: &str = "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa";
const B: &str = "bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb";
const HOME: &str = "/srv/data/.feather/torrents";

fn tree(name: &str, way: &str) -> Tree {
    let t = Tree::new(name);
    for w in ["vpn", "open"] {
        fs::create_dir_all(t.0.path(&format!("{HOME}/{w}/files"))).unwrap();
    }
    if !way.is_empty() {
        t.put(torrents::NETWORK, way);
    }
    t
}

fn list(t: &Tree) -> Vec<(String, String, String, Stage)> {
    torrents::list(&t.json("downloads")).into_iter().map(|e| (e.id, e.share, e.path, e.stage)).collect()
}

#[test]
fn nothing_without_a_choice() {
    let t = tree("tor-choice", "");
    t.run("share|add|Films|anna=write", "").unwrap();
    assert!(t.run("torrents|on", "").unwrap_err().contains("Choose first"));
    assert!(t.run(&format!("torrents|add|{A}|Films|"), "").is_err());
    assert!(!t.read(torrents::CONF).contains("on = yes"));
    // The page shows that nobody has chosen yet, and then the way
    for (word, shown) in [(None, "none"), (Some("open"), "open"), (Some("vpn"), "vpn")] {
        if let Some(w) = word {
            t.put(torrents::NETWORK, w);
        }
        crate::torrents::publish(&t.0).unwrap();
        assert_eq!((t.json("downloads").get("on").as_bool(), t.json("downloads").get("network").as_str()), (Some(false), Some(shown)));
    }
}

#[test]
fn on_makes_a_folder_for_the_owner() {
    let t = tree("tor-on", "vpn\n");
    t.put("/etc/feather/admin", "anna:scrypt$x\n");
    t.run("torrents|on", "").unwrap();
    let j = t.json("downloads");
    assert_eq!((j.get("on").as_bool(), j.get("network").as_str(), j.get("set").get("share").as_str()), (Some(true), Some("vpn"), Some("Downloads")));
    assert!(t.0.path("/srv/data/Downloads").is_dir());
    assert!(t.conf().contains("[Downloads]") && t.conf().contains("valid users = anna\n"), "{}", t.conf());
    // Another folder stays, also after switching off and on
    t.run("share|add|Films|anna=write", "").unwrap();
    t.run("torrents|set|share=Films|path=2026|speed=100", "").unwrap();
    t.run("torrents|off", "").unwrap();
    assert_eq!(t.json("downloads").get("on").as_bool(), Some(false));
    t.run("torrents|on", "").unwrap();
    let set = t.json("downloads").get("set").clone();
    assert_eq!((set.get("share").as_str(), set.get("path").as_str(), set.get("speed").as_u64()), (Some("Films"), Some("2026"), Some(100)));
    // Without the disks it would all be in memory
    t.put("/proc/self/mountinfo", "");
    assert!(t.run("torrents|on", "").unwrap_err().contains("not ready"));
}

/// The service gives up after too many starts in a few minutes. Those that the owner wants do not count, also after "Try again"
#[test]
fn the_owner_begins_anew() {
    let t = tree("tor-anew", "vpn");
    for _ in 0..2 {
        t.put("/run/feather/torrents.starts", "990\n995\n");
        t.run("torrents|on", "").unwrap();
        assert!(!t.0.path("/run/feather/torrents.starts").exists());
    }
}

#[test]
fn each_way_has_its_own_list() {
    let t = tree("tor-ways", "vpn");
    t.run(&format!("torrents|add|{A}|Films|2026"), "").unwrap();
    assert_eq!(list(&t), [(A.into(), "Films".into(), "2026".into(), Stage::Loading)]);
    t.put(torrents::NETWORK, "open");
    t.run(&format!("torrents|add|{B}|Films|"), "").unwrap();
    assert_eq!(list(&t).len(), 1, "what began in one way is not in the other");
    // Whatever stands there, only this one word is the open way
    t.put(torrents::NETWORK, "open\n\n");
    crate::torrents::publish(&t.0).unwrap();
    assert_eq!(list(&t)[0].0, A);
}

#[test]
fn another_folder_until_it_is_ready() {
    let t = tree("tor-folder", "vpn");
    let link = format!("magnet:?xt=urn:btih:{A}&dn=Name");
    t.run(&format!("torrents|add|{A}|Films||{link}"), "").unwrap();
    t.run(&format!("torrents|add|{A}|Photos|x"), "").unwrap();
    assert_eq!(torrents::list(&t.json("downloads"))[0].link, link, "the link waits until it is ready");
    assert_eq!(list(&t), [(A.into(), "Photos".into(), "x".into(), Stage::Loading)]);
    // It says itself where it is. Somebody may have chosen another folder while it was on its way
    t.run(&format!("torrents|placed|{A}|77|4711|Name (2)|Films|y"), "").unwrap();
    assert_eq!(list(&t), [(A.into(), "Films".into(), "y".into(), Stage::Ready)]);
    let e = torrents::list(&t.json("downloads")).remove(0);
    assert_eq!((e.size, e.ino, e.place.as_str(), e.link.as_str()), (77, 4711, "Name (2)", ""));
    assert!(e.finished > 0);
    assert!(t.run(&format!("torrents|add|{A}|Films|"), "").is_err(), "it is in its folder already");
    t.run(&format!("torrents|forget|{A}"), "").unwrap();
    assert_eq!(list(&t), []);
    assert!(t.run(&format!("torrents|take|{A}"), "").is_err());
}

#[cfg(target_os = "linux")]
#[test]
fn hand_over() {
    use std::os::unix::fs::{symlink, PermissionsExt};
    let t = tree("tor-take", "open");
    let dir = format!("{HOME}/open/files/{A}");
    t.put(&format!("{dir}/Songs/a/1.mp3"), "one");
    t.put(&format!("{dir}/Songs/2.mp3"), "two");
    fs::set_permissions(t.0.path(&format!("{dir}/Songs/2.mp3")), fs::Permissions::from_mode(0o6600)).unwrap();
    crate::torrents::begin(&t.0).unwrap();
    t.run(&format!("torrents|add|{A}|Films|"), "").unwrap();
    t.run(&format!("torrents|take|{A}"), "").unwrap();
    assert_eq!(list(&t)[0].3, Stage::Taken);
    for f in ["a/1.mp3", "2.mp3"] {
        let m = fs::metadata(t.0.path(&format!("{dir}/Songs/{f}"))).unwrap();
        assert_eq!(m.permissions().mode() & 0o7777, 0o664, "{f}");
    }
    // Something that is not a file could lead anywhere. Nothing of it is touched, and it is never called complete
    t.put("/secret", "secret");
    fs::set_permissions(t.0.path("/secret"), fs::Permissions::from_mode(0o600)).unwrap();
    let dir = format!("{HOME}/open/files/{B}");
    t.put(&format!("{dir}/x"), "x");
    symlink(t.0.path("/secret"), t.0.path(&format!("{dir}/link"))).unwrap();
    t.run(&format!("torrents|add|{B}|Films|"), "").unwrap();
    t.run(&format!("torrents|take|{B}"), "").unwrap();
    assert_eq!(list(&t)[1].3, Stage::Loading);
    assert_eq!(fs::metadata(t.0.path("/secret")).unwrap().permissions().mode() & 0o777, 0o600);
    // Taking it off the list deletes the rest, but not what a link points to
    let notes = |id: &str| ["torrents/ID.torrent", "torrents/ID.magnet", "resume/ID.resume"].map(|n| format!("{HOME}/open/state/{}", n.replace("ID", id)));
    for n in notes(A).iter().chain(&notes(B)) {
        t.put(n, "x");
    }
    t.run(&format!("torrents|forget|{B}"), "").unwrap();
    assert!(!t.0.path(&dir).exists() && t.read("/secret") == "secret");
    assert!(notes(A).iter().all(|n| t.0.path(n).exists()) && !notes(B).iter().any(|n| t.0.path(n).exists()), "Transmission would begin again with it");
    assert!(t.0.path(&format!("{HOME}/open/files/{A}")).exists());
}

/// What is due stands in the list, on the disk, until somebody says that it is done. No clean end in between makes it go away
#[cfg(target_os = "linux")]
#[test]
fn a_check_stays_due() {
    use crate::torrents::prepare;
    let t = tree("tor-check", "open");
    let home = format!("{HOME}/open");
    let due = || torrents::list(&t.json("downloads")).iter().map(|e| e.check).collect::<Vec<_>>();
    for id in [A, B] {
        t.run(&format!("torrents|add|{id}|Films|"), "").unwrap();
    }
    t.run(&format!("torrents|placed|{B}|5|7|x|Films|"), "").unwrap();
    prepare(&t.0, "open").unwrap();
    assert_eq!((due(), t.read(&format!("{home}/running")).trim()), (vec![false, false], "yes"), "the first start");
    // It did not end. What is ready has been on the disk before anybody said so
    prepare(&t.0, "open").unwrap();
    assert_eq!(due(), [true, false]);
    // A clean end, but the check was not over
    t.put(&format!("{home}/running"), "no\n");
    prepare(&t.0, "open").unwrap();
    assert_eq!(due(), [true, false]);
    t.run(&format!("torrents|take|{A}"), "").unwrap();
    assert_eq!(list(&t)[0].3, Stage::Loading, "nothing is given on before");
    t.run(&format!("torrents|check|{A}|done"), "").unwrap();
    t.put(&format!("{home}/running"), "no\n");
    prepare(&t.0, "open").unwrap();
    assert_eq!(due(), [false, false]);
    // What cannot be read counts as "not clean"
    fs::remove_file(t.0.path(&format!("{home}/running"))).unwrap();
    fs::create_dir(t.0.path(&format!("{home}/running"))).unwrap();
    assert!(prepare(&t.0, "open").is_err());
    assert_eq!(due(), [true, false]);
}

/// The power fails while Transmission deletes one that was not ready. A part of it is missing then, so it is never handed over like this
#[cfg(target_os = "linux")]
#[test]
fn half_of_it_is_not_complete() {
    use crate::torrents::prepare;
    use std::os::unix::fs::PermissionsExt;
    let t = tree("tor-half", "open");
    let (home, one) = (format!("{HOME}/open"), || torrents::list(&t.json("downloads")).remove(0));
    for (clean, mode) in [(true, 0o700), (false, 0o755), (false, 0o700)] {
        t.put(&format!("{home}/files/{A}/Songs/1.mp3"), "x");
        t.put(&format!("{home}/files/{A}/Songs__aB3xYz/Songs/2.mp3"), "x");
        fs::set_permissions(t.0.path(&format!("{home}/files/{A}/Songs__aB3xYz")), fs::Permissions::from_mode(mode)).unwrap();
        t.put(&format!("{home}/list"), &format!(r#"{{"list":[{{"id":"{A}","share":"Films","stage":"taken","ino":5,"dir":6}}]}}"#));
        t.put(&format!("{home}/running"), if clean { "no" } else { "yes" });
        prepare(&t.0, "open").unwrap();
        // Strangers can call a folder like that as well, but not close it
        let deleted = !clean && mode == 0o700;
        assert_eq!((one().stage, one().check, one().ino), if deleted { (Stage::Loading, true, 0) } else { (Stage::Taken, false, 5) }, "{clean} {mode:o}");
        assert!(t.0.path(&format!("{home}/files/{A}/Songs/1.mp3")).exists());
        assert_eq!(t.0.path(&format!("{home}/files/{A}/Songs__aB3xYz")).exists(), !deleted, "{clean} {mode:o}");
    }
}

/// What was not taken, whatever the reason was, is not complete before a check. That stands on the disk first
#[cfg(target_os = "linux")]
#[test]
fn a_disk_that_did_not_take_it() {
    use crate::torrents::{begin, end, prepare};
    use std::os::unix::fs::{MetadataExt, PermissionsExt};
    let t = tree("tor-refused", "open");
    let home = format!("{HOME}/open");
    let file = |id: &str| format!("{home}/files/{id}/x");
    let mode = |id: &str| fs::metadata(t.0.path(&file(id))).unwrap().permissions().mode() & 0o777;
    let all = || torrents::list(&t.json("downloads")).iter().map(|e| (e.stage, e.check, e.fault)).collect::<Vec<_>>();
    for id in [A, B] {
        t.put(&file(id), "x");
        t.run(&format!("torrents|add|{id}|Films|"), "").unwrap();
    }
    t.put("/etc/passwd", &format!("{}\nfeather-torrents:x:{}:0::/:/bin/false\n", t.read("/etc/passwd").trim(), fs::metadata(&t.0.root).unwrap().uid()));
    let take = |id: &str| t.run(&format!("torrents|take|{id}"), "").unwrap();
    let checked = |id: &str| t.run(&format!("torrents|check|{id}|done"), "").unwrap();
    // Nobody has looked at the disk since the start, so nobody can say that it has lost nothing. Not of the others either
    take(A);
    assert_eq!(all(), [(Stage::Loading, true, 1), (Stage::Loading, true, 0)]);
    assert_eq!(mode(A), 0o644, "Transmission can load again what is missing");
    take(A);
    assert_eq!(all()[0], (Stage::Loading, true, 1), "not again before the check");
    // From here on somebody looks
    checked(A);
    checked(B);
    take(A);
    assert_eq!((all(), mode(A)), (vec![(Stage::Taken, false, 0), (Stage::Loading, false, 0)], 0o664));
    // Broken off in the middle, and not even noted: by the next try, and by the next start after a clean end
    let text = t.read(&format!("{home}/list")).replacen("loading", "taking", 1);
    t.put(&format!("{home}/list"), &text);
    take(B);
    assert_eq!(all()[1], (Stage::Loading, true, 1));
    end(&t.0).unwrap();
    t.put(&format!("{home}/list"), &text);
    t.put(&format!("{home}/running"), "no\n");
    fs::set_permissions(t.0.path(&file(B)), fs::Permissions::from_mode(0o664)).unwrap();
    prepare(&t.0, "open").unwrap();
    assert_eq!((all()[1], mode(B), mode(A)), ((Stage::Loading, true, 0), 0o644, 0o664));
    // What has a second name belongs to somebody
    fs::hard_link(t.0.path(&file(B)), t.0.path(&format!("{home}/files/y"))).unwrap();
    fs::set_permissions(t.0.path(&file(B)), fs::Permissions::from_mode(0o664)).unwrap();
    prepare(&t.0, "open").unwrap();
    assert_eq!(mode(B), 0o664);
    // An end that everybody can believe, and one of which nobody knows
    checked(B);
    begin(&t.0).unwrap();
    end(&t.0).unwrap();
    assert!(!all()[1].1);
    end(&t.0).unwrap();
    assert!(all()[1].1);
}

/// What was moved or deleted by the owner gets nowhere before he has chosen. And a shared folder with another name is the same one
#[test]
fn moved_by_the_owner() {
    let t = tree("tor-gone", "open");
    t.run("share|add|Films|anna=write", "").unwrap();
    t.run("torrents|set|share=Films", "").unwrap();
    let one = || torrents::list(&t.json("downloads")).remove(0);
    let go = |c: &str| t.run(&format!("torrents|{}", c.replace("ID", A)), "").unwrap();
    go("add|ID|Films|In");
    t.put(&format!("{HOME}/open/list"), &t.read(&format!("{HOME}/open/list")).replace("loading", "taken"));
    go("staged|ID|5|6");
    assert_eq!((one().ino, one().dir, one().gone), (5, 6, false));
    t.run("share|rename|Films|Cinema", "").unwrap();
    assert_eq!((one().share.as_str(), t.json("downloads").get("set").get("share").as_str()), ("Cinema", Some("Cinema")));
    go("gone|ID");
    assert_eq!((one().stage, one().ino, one().dir, one().gone), (Stage::Taken, 0, 0, true));
    go("add|ID|Cinema|Other");
    assert_eq!((one().path.as_str(), one().gone), ("Other", false));
    go("staged|ID|5|6");
    go("placed|ID|9|5|Name|Cinema|Other/New");
    assert_eq!((one().stage, one().path.as_str(), one().ino, one().dir), (Stage::Ready, "Other/New", 5, 0));
    // Found out when it was no longer shared
    go("gone|ID");
    assert_eq!((one().stage, one().gone), (Stage::Taken, true));
}

#[cfg(target_os = "linux")]
#[test]
fn before_a_start() {
    use crate::torrents::prepare;
    let t = tree("tor-before", "vpn");
    let home = format!("{HOME}/vpn");
    let there = |f: &str| t.0.path(&format!("{home}/{f}")).exists();
    let start = || {
        for f in ["state/dht.dat", "files/new/a/b", "files/new/c"] {
            t.put(&format!("{home}/{f}"), "x");
        }
        prepare(&t.0, "vpn").unwrap();
        assert!(!there("files/new/a") && !there("files/new/c"));
        there("state/dht.dat")
    };
    t.put("/run/feather/vpn/identity", "one\n");
    assert!(!start() && !start(), "nobody has seen the program through a server yet");
    t.put("/run/feather/vpn/server", "first");
    assert!(!start(), "another account must not have the number of the old one");
    assert!(start(), "the same account and server keep it");
    t.put("/run/feather/vpn/server", "second");
    assert!(!start(), "another server");
    t.put("/run/feather/vpn/identity", "two\n");
    assert!(!start(), "another key");
    // The way has to be the one that the service has begun with. Each folder says whose it is
    assert!(prepare(&t.0, "open").is_err() && prepare(&t.0, "").is_err());
    assert_eq!(t.read(&format!("{home}/way")), "vpn");
}

/// An empty one written over it would be worse than no change
#[test]
fn a_damaged_list_stays_as_it_is() {
    let t = tree("tor-damaged", "open");
    let file = format!("{HOME}/open/list");
    t.put(&file, "{\"list\":[{\"id\":");
    for c in [format!("torrents|add|{A}|Films|"), format!("torrents|forget|{A}"), format!("torrents|take|{A}"), format!("torrents|check|{A}|done")] {
        assert!(t.run(&c, "").unwrap_err().contains("cannot be read"), "{c}");
    }
    assert_eq!(t.read(&file), "{\"list\":[{\"id\":");
}

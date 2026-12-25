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
    // And the page does not even show it, until there is a way
    crate::torrents::publish(&t.0).unwrap();
    assert_eq!(t.json("downloads"), Json::Null);
    t.put(torrents::NETWORK, "open");
    crate::torrents::publish(&t.0).unwrap();
    assert_eq!((t.json("downloads").get("on").as_bool(), t.json("downloads").get("network").as_str()), (Some(false), Some("open")));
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
    t.run(&format!("torrents|placed|{A}|77|Name (2)"), "").unwrap();
    let e = torrents::list(&t.json("downloads")).remove(0);
    assert_eq!((e.stage, e.size, e.place.as_str(), e.link.as_str()), (Stage::Ready, 77, "Name (2)", ""));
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

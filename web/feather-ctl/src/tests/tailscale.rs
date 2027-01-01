//! Tailscale: what the commands do with the files and with the service. The service itself, with real packets: `tests/test_tailscale.py`.

use super::*;
use feather_common::tailscale::{CONF, IDENTITY, KIND, STATUS};
use feather_common::wire;
use std::os::unix::fs::PermissionsExt;
use std::os::unix::net::UnixListener;

const SOCKET: &str = "/run/feather/tailscale.sock";
const MARK: &str = "0123456789abcdef0123456789abcdef";

/// `sv` is the service here: it says that it is off when it is
fn tree(name: &str) -> Tree {
    let t = Tree::new(name);
    t.put(KIND, "tailscale-1\n");
    t.put("/run/feather/settings.mark", MARK);
    t.tool("/usr/sbin/sv", "echo \"sv $*\" >> $R/calls; grep -q '^on = yes' $R/etc/feather/tailscale.conf || echo '{\"on\":false}' > $R/run/feather/tailscale.json");
    t.tool("/usr/lib/feather/settings", "echo \"$1\" >> $R/calls; [ ! -e $R/full ]");
    t
}

fn login(t: &Tree, of: &str, server: &str) {
    t.put(IDENTITY, &format!(r#"{{"of":"{of}","server":"{server}","state":{{"a":"AAAA"}}}}"#));
}

fn is_on(t: &Tree) -> bool {
    let text = t.read(CONF);
    let (yes, no) = (text.contains("\non = yes\n"), text.contains("\non = no\n"));
    assert!(yes != no, "{text}");
    yes
}

/// The service answers the next question so, and says what it was asked
fn service(t: &Tree, ok: bool, text: &'static str) -> std::thread::JoinHandle<Vec<String>> {
    let _ = fs::remove_file(t.0.path(SOCKET));
    let l = UnixListener::bind(t.0.path(SOCKET)).unwrap();
    std::thread::spawn(move || {
        let (mut s, _) = l.accept().unwrap();
        let (args, _) = wire::read_request(&mut s).unwrap();
        wire::send_answer(&mut s, ok, text).unwrap();
        args
    })
}

#[test]
fn a_system_without_it() {
    let t = Tree::new("ts-none");
    for c in ["on", "off", "login", "out", "server|-"] {
        assert!(t.run(&format!("tailscale|{c}"), "").unwrap_err().contains("has no Tailscale"), "{c}");
    }
    ops::publish(&t.0).unwrap();
    assert_eq!(t.json("state").get("can_tailscale").as_bool(), Some(false));
    t.put(KIND, "tailscale-1\n");
    ops::publish(&t.0).unwrap();
    assert_eq!(t.json("state").get("can_tailscale").as_bool(), Some(true));
}

#[test]
fn on_and_off() {
    let t = tree("ts-on");
    login(&t, MARK, "");
    let who = t.read(IDENTITY);
    assert_eq!(t.run("tailscale|on", "").unwrap(), "");
    assert!(is_on(&t));
    assert_eq!((t.json("tailscale").get("on").as_bool(), t.json("tailscale").get("state").as_str()), (Some(true), Some("waiting")));
    assert_eq!(t.calls(), ["sv -w 7 force-restart tailscale", "save"]);
    let mode = |f: &str| fs::metadata(t.0.path(f)).unwrap().permissions().mode() & 0o777;
    assert_eq!((mode(CONF), mode(STATUS)), (0o600, 0o640));
    // Once more: a connection that works is not cut
    let asked = service(&t, true, "");
    t.run("tailscale|on", "").unwrap();
    assert_eq!(asked.join().unwrap(), ["again"]);
    assert_eq!(t.calls().iter().filter(|c| c.starts_with("sv")).count(), 1);
    t.run("tailscale|off", "").unwrap();
    assert_eq!((is_on(&t), t.read(IDENTITY)), (false, who));
    assert_eq!(t.calls().last().unwrap(), "save");
    // It works now, but not after a power cut
    t.put("/full", "");
    assert_eq!(t.run("tailscale|on", "").unwrap(), ops::NOT_KEPT);
}

#[test]
fn a_new_link() {
    let t = tree("ts-login");
    assert!(t.run("tailscale|login", "").unwrap_err().contains("on first"));
    t.put(CONF, "on = yes\n");
    // It still loads its program. The link comes by itself
    assert_eq!(t.run("tailscale|login", "").unwrap(), "");
    let asked = service(&t, true, "");
    t.run("tailscale|login", "").unwrap();
    assert_eq!(asked.join().unwrap(), ["login"]);
    let asked = service(&t, false, "Something is wrong.");
    assert_eq!(t.run("tailscale|login", "").unwrap_err(), "Something is wrong.");
    asked.join().unwrap();
}

#[test]
fn signed_out_in_any_case() {
    let t = tree("ts-out");
    for (answer, told) in [(Some(true), true), (Some(false), false), (None, false)] {
        t.put(CONF, "on = yes\n");
        login(&t, MARK, "");
        let asked = answer.map(|ok| service(&t, ok, ""));
        let text = t.run("tailscale|out", "").unwrap();
        assert_eq!(text.is_empty(), told, "{text}");
        assert!(told || text.contains("remove the NAS from the list"), "{text}");
        assert!(asked.is_none_or(|a| a.join().unwrap() == ["out"]));
        assert!(!t.0.has(IDENTITY) && !is_on(&t));
        let _ = fs::remove_file(t.0.path(SOCKET));
    }
    assert_eq!(t.run("tailscale|out", "").unwrap(), "", "nobody knows it, so there is nothing to say");
}

#[test]
fn another_server() {
    let t = tree("ts-server");
    login(&t, MARK, "");
    t.run("tailscale|server|-", "").unwrap();
    assert!(t.0.has(IDENTITY), "it is the same as before");
    t.run("tailscale|server|https://head.example.org", "").unwrap();
    assert!(!t.0.has(IDENTITY) && t.read(CONF).contains("server = https://head.example.org\n"), "{}", t.read(CONF));
    t.run("tailscale|on", "").unwrap();
    assert!(t.read(CONF).contains("server = https://head.example.org\n"));
    assert!(t.run("tailscale|server|-", "").unwrap_err().contains("off first"));
    assert!(t.run("tailscale|server|http://head.example.org", "").is_err() && t.run("tailscale|server|http://192.168.1.5:8080", "").unwrap_err().contains("off first"));
}

/// The settings have come with a disk from another NAS
#[test]
fn the_login_of_another_nas() {
    let t = tree("ts-foreign");
    for (here, stays) in [(MARK, true), ("ffffffffffffffffffffffffffffffff", false), ("unknown", true)] {
        t.put("/run/feather/settings.mark", here);
        t.put(CONF, "on = no\n");
        login(&t, MARK, "");
        t.run("tailscale|on", "").unwrap();
        assert_eq!(t.0.has(IDENTITY), stays, "{here}");
        // Nobody may be told to remove the other one: it may still be in use
        login(&t, MARK, "");
        assert_eq!(t.run("tailscale|out", "").unwrap().is_empty(), !stays, "{here}");
    }
}

//! Torrents and the VPN. The design and its reasons: `docs/vpn.md`.
//!
//! | File | What |
//! |---|---|
//! | `room.rs` | the network of its own, with nothing in it but the tunnel |
//! | `world.rs` | the one door: puts the torrent program where it may be |
//! | `watch.rs` | the service `vpn`: finds a server, stays with it, says how it is |
//! | `wall.rs` | what the firewall lets through |
//! | `conf.rs`, `key.rs` | settings, files of providers, keys |
//! | `ask.rs`, `names.rs` | questions over https and to name servers |
//! | `seal.rs` | secrets on their way from the page |
//! | `netlink.rs` | the language of the kernel |

mod ask;
mod conf;
mod key;
pub mod names;
pub mod netlink;
mod room;
mod seal;
mod wall;
mod watch;
pub mod world;

use crate::env::{now, Env};
pub use crate::torrents::way;
use conf::Tunnel;
use feather_common::cmd::Vpn;
pub use feather_common::torrents::Way;
use feather_common::util::{hex, wipe};
use feather_common::{log, Res};
use sha2::{Digest, Sha256};
use std::net::Ipv4Addr;
use std::time::Duration;
pub use watch::{clock_is_right, programs_of, run as service};

pub const DIR: &str = "/run/feather/vpn";
pub const ROOM: &str = "/run/feather/vpn/net";
const NAMES: &str = "/run/feather/vpn/resolv.conf";
const STATE: &str = "/run/feather/vpn.json";
/// `vpn` or `open`. Only this decides, and only the owner changes it
const WAY: &str = feather_common::torrents::NETWORK;
pub const CONF: &str = "/etc/feather/vpn.conf";
/// Changes when partners could no longer know us again: another key, account or provider. The torrents throw away what would
/// connect the two
const IDENTITY: &str = "/run/feather/vpn/identity";
/// The same for the tunnel that is in the room now
const TUNNEL_OF: &str = "/run/feather/vpn/tunnel-of";
/// Behind which key and server the numbers of the torrent program can be seen, see `mark` in watch.rs. Written before the tunnel leads
/// there. Before that, a program that somebody else has seen ends, and the next one has new numbers
const SERVER: &str = "/run/feather/vpn/server";
/// Our files in the torrents part: `ask`, `roots.crt`
const PART: &str = "/run/feather/part/torrents/ask";
/// The user of the torrent program, and of nobody else
pub const USER: u32 = 902;
const SHORT: Duration = Duration::from_secs(20);

fn load(env: &Env) -> Option<Tunnel> {
    let text = env.read(CONF)?;
    let t = Tunnel::parse(&text);
    wipe(text);
    t
}

/// Name servers of the normal network
pub fn names_outside(env: &Env) -> Vec<Ipv4Addr> {
    let t = env.read("/run/feather/resolv.conf").unwrap_or_default();
    names::servers(&t).into_iter().filter(|a| !a.is_loopback() && !a.is_unspecified()).collect()
}

/// For the torrent program. There before the room is
fn write_names(env: &Env, names: &[Ipv4Addr]) -> Res<()> {
    let _ = std::fs::create_dir_all(env.path(DIR));
    let t: String = names.iter().map(|n| format!("nameserver {n}\n")).collect();
    if env.read(NAMES).as_deref() != Some(&t) {
        env.write(NAMES, &t, 0o644, None)?;
        // The program has a copy in its own world
        let _ = env.run("torrents", &["names"], SHORT);
    }
    Ok(())
}

/// Tells the torrents who they are now and whom they may ask for names. This has to be there before they start again, so whoever
/// changes something calls it as well, and not only the service.
fn announce(env: &Env) -> Res<()> {
    let t = if way(env) == Some(Way::Vpn) { load(env) } else { None };
    match way(env) {
        Some(Way::Vpn) => write_names(env, t.as_ref().map(|t| t.dns).as_slice())?,
        Some(Way::Open) => write_names(env, &names_outside(env))?,
        None => return Ok(()),
    }
    env.write(IDENTITY, &who(t.as_ref()), 0o600, None)
}

/// One line that says which key this is, without saying anything about it
fn who(t: Option<&Tunnel>) -> String {
    t.map_or(String::new(), |t| hex(&Sha256::digest(format!("{} {}", t.made, t.address))[..8])) + "\n"
}

fn store(env: &Env, t: &Tunnel) -> Res<()> {
    let text = t.text();
    let r = env.write(CONF, &text, 0o600, None);
    wipe(text);
    r
}

/// Something has changed. The service reads everything anew, the room stays. With another key the torrent program begins anew as
/// well, but only if it goes through the VPN.
fn restart(env: &Env, new_key: bool) {
    // The page hears of it as well: each way has a list of its own
    if let Err(e) = announce(env).and_then(|()| crate::torrents::publish(env)) {
        log!("feather-ctl: {e}");
    }
    let _ = env.run("sv", &["restart", "vpn"], SHORT);
    if new_key && way(env) == Some(Way::Vpn) && env.has("/etc/sv/torrents") {
        let _ = env.run("sv", &["restart", "torrents"], SHORT);
    }
}

fn wish(env: &Env, what: &str) -> Res<String> {
    if load(env).is_none() || !env.has(DIR) {
        return Err("No VPN is set up yet.".into());
    }
    env.write(&format!("{DIR}/{what}"), "", 0o600, None).map(|()| String::new())
}

/// For tests and by hand: starts a program as the torrent user, with `dir` as its whole world, and only where torrents may be.
pub fn enter(env: &Env, dir: &str, program: &str, args: &[&str]) -> Res<String> {
    use std::os::unix::process::CommandExt;
    world::enter(env, way(env).ok_or("Choose first how torrents go out: through a VPN or through your normal network.")?)?;
    std::os::unix::fs::chroot(dir).and_then(|()| std::env::set_current_dir("/")).map_err(|e| format!("{dir}: {e}"))?;
    let e = std::process::Command::new(program).args(args).uid(USER).gid(USER).exec();
    Err(format!("{program}: {e}").into())
}

/// One command of the page or the shell. `secret`: see `seal.rs`, empty if there is none
pub fn run(env: &Env, cmd: &Vpn, secret: &str) -> Res<String> {
    match cmd {
        Vpn::Key => seal::key(env),
        Vpn::File => file(env, secret),
        Vpn::Next => wish(env, "next"),
        Vpn::Check => wish(env, "check"),
        Vpn::Forget => {
            // The way stays `vpn`, so torrents are silent afterwards and do not go out differently
            let device = load(env).map_or(String::new(), |t| t.device);
            let _ = std::fs::remove_file(env.path(CONF));
            restart(env, true);
            Ok(match device.as_str() {
                "" => "The NAS has forgotten the key. If you do not need it any more, remove it at your provider as well.".into(),
                d => format!("The NAS has forgotten the key. At your provider it is called \"{d}\": remove it there as well, if you do not need it any more."),
            })
        }
        Vpn::Way { open } => set_way(env, *open),
    }
}

/// The lock of the service of the torrents. A program that another thread is just starting has it open for a moment as well, even if it was
/// given back already. So one second passes before it counts as taken
fn lock_of_torrents(env: &Env) -> Option<std::fs::File> {
    for _ in 0..20 {
        if let Ok(Some(f)) = env.try_lock("torrents") {
            return Some(f);
        }
        std::thread::sleep(Duration::from_millis(50));
    }
    None
}

/// The way can be changed only while Downloads is off: switched off, no program of it there, and its service not at work. The answer
/// is the lock of that service, so that none begins before the change is over.
fn off(env: &Env) -> Res<Option<std::fs::File>> {
    let lock = lock_of_torrents(env);
    if lock.is_none() || crate::torrents::set(env).on || !watch::programs(env).is_empty() {
        return Err("Switch Downloads off first.".into());
    }
    Ok(lock)
}

/// What the torrent program could be known by belongs to this key and this server. `None`: nobody has seen it yet
pub fn seen_as(env: &Env, way: Way) -> Option<String> {
    let id = env.read(IDENTITY).unwrap_or_default();
    let server = if way == Way::Vpn { env.read(SERVER)?.split_whitespace().next()?.to_string() } else { String::new() };
    Some(format!("{} {}", id.trim(), server.trim()))
}

/// For the service of the torrents: it reads the way once, and each later step says with which one it has begun.
pub fn same(env: &Env, begun: &str) -> Res<Way> {
    way(env).filter(|w| w.name() == begun).ok_or("The way out is another one now, so torrents begin anew.".into())
}

fn set_way(env: &Env, open: bool) -> Res<String> {
    let new = if open { Way::Open } else { Way::Vpn };
    let word = format!("{}\n", new.name());
    if way(env) == Some(new) {
        // The same way. But a file that nobody can read shall say so
        return if whole(env) { Ok(String::new()) } else { env.write(WAY, &word, 0o644, None).map(|()| String::new()) };
    }
    let _off = off(env)?;
    env.write(WAY, &word, 0o644, None)?;
    if !open {
        // The rules of the other way. Only here and with the lock, so nobody can still need them
        if let Err(e) = wall::close(env) {
            log!("feather-ctl: {e}");
        }
    }
    log!("feather-ctl: torrents now go {}", if open { "through the normal network" } else { "only through the VPN" });
    restart(env, false);
    Ok(String::new())
}

/// Is there one of the two words in the file, and nothing else?
fn whole(env: &Env) -> bool {
    std::fs::read(env.path(WAY)).is_ok_and(|t| [&b"open\n"[..], b"open", b"vpn\n", b"vpn"].contains(&&t[..]))
}

/// A VPN was just set up. If nothing was chosen before, this was the choice. The other way round it needs `vpn way`
fn chosen(env: &Env) -> Res<()> {
    // A file that nobody can read counts as "vpn". Then it shall say so
    if whole(env) { Ok(()) } else { env.write(WAY, "vpn\n", 0o644, None) }
}

fn file(env: &Env, secret: &str) -> Res<String> {
    let text = seal::open(env, secret)?;
    let r = conf::read(&text, now());
    wipe(text);
    let (t, note) = r?;
    store(env, &t)?;
    chosen(env)?;
    restart(env, true);
    log!("feather-ctl: a new VPN file with {} servers", t.servers.len());
    Ok(note)
}

#[cfg(test)]
mod tests {
    use super::*;

    fn tree(name: &str) -> Env {
        let root = std::env::temp_dir().join(format!("feather-vpn-{name}-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&root);
        for d in ["etc/feather", "run/feather/vpn", "proc"] {
            std::fs::create_dir_all(root.join(d)).unwrap();
        }
        Env { root }
    }

    #[test]
    fn only_one_word_opens_the_other_way() {
        let env = tree("way");
        assert_eq!(way(&env), None);
        for (t, w) in [("open\n", Way::Open), ("vpn\n", Way::Vpn), ("", Way::Vpn), ("open", Way::Open), ("open\n\n", Way::Vpn), ("OPEN\n", Way::Vpn), ("\u{fffd}", Way::Vpn)] {
            std::fs::write(env.path(WAY), t).unwrap();
            assert_eq!(way(&env), Some(w), "{t:?}");
        }
        std::fs::remove_file(env.path(WAY)).unwrap();
        std::fs::create_dir(env.path(WAY)).unwrap();
        assert_eq!(way(&env), Some(Way::Vpn), "something that cannot be read");
        std::fs::remove_dir(env.path(WAY)).unwrap();
        // What counts as "vpn" is written down as such with the next choice. A whole word stays
        for (t, after) in [("", "vpn\n"), ("op", "vpn\n"), ("open", "open")] {
            for choose in [chosen, |e: &Env| set_way(e, false).map(drop)] {
                std::fs::write(env.path(WAY), t).unwrap();
                if t != "open" {
                    choose(&env).unwrap();
                    assert_eq!(env.read(WAY).unwrap(), after, "{t:?}");
                }
            }
            chosen(&env).unwrap();
        }
        assert_eq!(env.read(WAY).unwrap(), "open");
        std::fs::remove_dir_all(&env.root).unwrap();
    }

    /// The torrents start right after a change, and read both files then
    #[test]
    fn the_torrents_hear_of_a_change_before_they_start() {
        let env = tree("announce");
        let file = |k: u8, dns: &str| {
            let (k, p) = (key::Key([k; 32]).text(), key::Key([9; 32]).text());
            format!("[Interface]\nPrivateKey={k}\nAddress=10.66.1.2/32\nDNS={dns}\n[Peer]\nPublicKey={p}\nAllowedIPs=0.0.0.0/0\nEndpoint=193.32.127.66:51820\n")
        };
        let set = |t: &str, now| {
            store(&env, &conf::read(t, now).unwrap().0).unwrap();
            chosen(&env).unwrap();
            restart(&env, true);
            (env.read(IDENTITY).unwrap(), env.read(NAMES).unwrap())
        };
        std::fs::write(env.path("/run/feather/resolv.conf"), "nameserver 192.168.1.1\n").unwrap();
        let a = set(&file(1, "10.64.0.1"), 100);
        assert_eq!((a.0.len(), a.1.as_str()), (17, "nameserver 10.64.0.1\n"));
        let b = set(&file(2, "10.64.0.9"), 200);
        assert!(a.0 != b.0 && b.1 == "nameserver 10.64.0.9\n");
        set_way(&env, true).unwrap();
        assert_eq!((env.read(IDENTITY).unwrap().as_str(), env.read(NAMES).unwrap().as_str()), ("\n", "nameserver 192.168.1.1\n"));
        let page = || feather_common::json::Json::parse(&env.read("/run/feather/downloads.json").unwrap()).unwrap().get("network").as_str().map(str::to_string);
        assert_eq!(page().as_deref(), Some("open"));
        set_way(&env, false).unwrap();
        assert_eq!((env.read(IDENTITY).unwrap(), env.read(NAMES).unwrap()), b);
        assert_eq!(page().as_deref(), Some("vpn"));
        // The key is gone: nobody to ask, and no identity
        std::fs::remove_file(env.path(CONF)).unwrap();
        restart(&env, true);
        assert_eq!((env.read(IDENTITY).unwrap().as_str(), env.read(NAMES).unwrap().as_str()), ("\n", ""));
        std::fs::remove_dir_all(&env.root).unwrap();
    }

    #[test]
    fn changing_the_way_needs_silence() {
        let env = tree("change");
        std::fs::create_dir(env.path("/proc/77")).unwrap();
        std::fs::write(env.path("/proc/77/status"), "Name:\ttransmission\nUid:\t902\t902\t902\t902\n").unwrap();
        assert!(set_way(&env, true).unwrap_err().contains("Switch Downloads off"));
        assert_eq!(way(&env), None);
        std::fs::write(env.path("/proc/77/status"), "Name:\tother\nUid:\t1902\t9020\t0\t0\n").unwrap();
        set_way(&env, true).unwrap();
        assert_eq!(way(&env), Some(Way::Open));
        set_way(&env, false).unwrap();
        assert_eq!(way(&env), Some(Way::Vpn));
        // Nothing of it runs yet, but it is switched on, or its service has begun
        std::fs::write(env.path(feather_common::torrents::CONF), "on = yes\n").unwrap();
        assert!(set_way(&env, true).unwrap_err().contains("Switch Downloads off"));
        std::fs::write(env.path(feather_common::torrents::CONF), "on = no\n").unwrap();
        let begun = env.try_lock("torrents").unwrap().unwrap();
        assert!(set_way(&env, true).unwrap_err().contains("Switch Downloads off"));
        assert_eq!(way(&env), Some(Way::Vpn));
        drop(begun);
        // Setting a VPN up changes nothing that was chosen before
        set_way(&env, true).unwrap();
        chosen(&env).unwrap();
        assert_eq!(way(&env), Some(Way::Open));
        std::fs::remove_dir_all(&env.root).unwrap();
    }

    /// Without the choice, and with any fault, nothing starts
    #[test]
    fn the_door_stays_shut() {
        let env = tree("door");
        assert!(same(&env, "vpn").is_err() && same(&env, "open").is_err());
        for w in ["vpn\n", "open\n", "x"] {
            std::fs::write(env.path(WAY), w).unwrap();
            let there = way(&env).unwrap();
            assert!(world::enter(&env, there).is_err(), "{w}: no room, and no firewall to change");
            // Only with the way that the service has begun with
            assert!(same(&env, there.name()) == Ok(there) && same(&env, if there == Way::Vpn { "open" } else { "vpn" }).is_err());
        }
        std::fs::remove_dir_all(&env.root).unwrap();
    }
}

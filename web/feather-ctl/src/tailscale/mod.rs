//! Tailscale: the owner reaches the page and the folders from anywhere.
//!
//! | File | What |
//! |---|---|
//! | `watch.rs` | the service `tailscale`: gets what is needed, starts the program, stays with it, says how it is |
//! | `talk.rs` | what the two say to each other, and what of it is believed |
//! | `wall.rs` | what the firewall lets through |
//!
//! The program itself comes with the part "tailscale". It speaks with strangers, so it is a user without rights in a world that has
//! nothing but itself (`World` in `common/src/kernel.rs`). It gets two open files: the device `tailscale0`, whose packets pass our
//! firewall, and a connection to the service. Interface, address, route, firewall and what is stored are our work.

mod talk;
mod wall;
mod watch;

use crate::env::{failed, Env};
use crate::{ops, vpn};
use feather_common::cmd::Tailscale;
use feather_common::json::Json;
use feather_common::kernel::{hand_over_as_3_and_4, Memory, World};
use feather_common::tailscale::{Conf, Server, CONF, IDENTITY, KIND, STATUS};
use feather_common::{obj, wire, Res};
use std::fs;
use std::io::ErrorKind;
use std::os::unix::net::UnixStream;
use std::time::{Duration, Instant};
pub use watch::run as service;

/// The user of its program, and of nobody else. Firewall rules go by this number
const USER: u32 = 905;
const NAME: &str = "feather-tailscale";
/// The interface. The same name is in `/etc/nftables.conf`
const LINK: &str = "tailscale0";
/// Where the encrypted packets of other devices arrive, over UDP. Tailscale's usual number
const PORT: u16 = 41641;
const WORLD: &str = "/run/feather/part/tailscale/world";
/// Where the service can be asked for something, only for root
const SOCKET: &str = "/run/feather/tailscale.sock";
const SHORT: Duration = Duration::from_secs(20);

pub fn conf(env: &Env) -> Conf {
    Conf::parse(&env.read(CONF).unwrap_or_default())
}

/// What is stored about the NAS
enum Identity {
    None,
    Ours(Json),
    /// It was made on another NAS. Two that say they are the same would take the connection away from each other, and nobody has allowed
    /// this one to be reached from outside
    Foreign,
}

/// Which NAS this is, as the script `settings` knows it. Empty if nobody can tell, because its network port is broken
fn mark(env: &Env) -> String {
    let m = env.read("/run/feather/settings.mark").unwrap_or_default().trim().to_string();
    if m.len() == 32 && m.bytes().all(|b| b.is_ascii_hexdigit()) { m } else { String::new() }
}

/// `server`: an identity belongs to one server, and no other ever gets to see it
fn identity(env: &Env, server: Option<&Server>) -> Identity {
    let Some(j) = env.read(IDENTITY).and_then(|t| Json::parse(&t)) else { return Identity::None };
    let (of, here) = (j.get("of").as_str().unwrap_or(""), mark(env));
    if !of.is_empty() && !here.is_empty() && of != here {
        return Identity::Foreign;
    }
    if j.get("server").as_str() != Some(&server.map_or(String::new(), Server::text)) || !talk::is_state(j.get("state")) {
        return Identity::None;
    }
    Identity::Ours(j.get("state").clone())
}

fn forget(env: &Env) -> Res<()> {
    match fs::remove_file(env.path(IDENTITY)) {
        Err(e) if e.kind() != ErrorKind::NotFound => Err(failed(IDENTITY, &e)),
        _ => Ok(()),
    }
}

/// Something for the running service: `login`, `again` or `out`. `None` if it does not answer. It may be busy with loading
fn ask(env: &Env, what: &str, limit: Duration) -> Option<Res<String>> {
    let mut s = UnixStream::connect(env.path(SOCKET)).ok()?;
    let _ = s.set_read_timeout(Some(limit));
    wire::send_request(&mut s, &[what.to_string()], "").ok()?;
    let (ok, text) = wire::read_answer(&mut s).ok()?;
    Some(if ok { Ok(text) } else { Err(text.into()) })
}

/// The service reads everything anew. Its program ends together with it
fn restart(env: &Env) {
    env.run("sv", &["-w", "7", "force-restart", "tailscale"], SHORT);
}

fn store(env: &Env, c: &Conf) -> Res<()> {
    env.write(CONF, &c.text(), 0o600, None)
}

fn kept(env: &Env, text: &str) -> Res<String> {
    Ok(if ops::keep(env) { text.into() } else { ops::NOT_KEPT.into() })
}

/// Switches it off, and returns only when nothing of it is there any more.
fn off(env: &Env, c: Conf) -> Res<()> {
    store(env, &Conf { on: false, ..c })?;
    restart(env);
    let end = Instant::now() + Duration::from_secs(15);
    let gone = || env.read(STATUS).and_then(|t| Json::parse(&t)).is_some_and(|j| j.get("on").as_bool() == Some(false));
    while env.tool("sv").is_some() && !gone() {
        if Instant::now() > end {
            return Err("Tailscale does not end. Restart the NAS to be sure.".into());
        }
        std::thread::sleep(Duration::from_millis(100));
    }
    Ok(())
}

/// One command of the page or the shell
pub fn run(env: &Env, cmd: &Tailscale) -> Res<String> {
    if !env.has(KIND) {
        return Err("This system has no Tailscale.".into());
    }
    match cmd {
        Tailscale::On => {
            let _lock = env.lock()?;
            let c = conf(env);
            if c.on {
                // Pressed twice, or "try again": a connection that works stays
                let _ = ask(env, "again", Duration::from_secs(3));
                return kept(env, "");
            }
            if matches!(identity(env, c.server()?.as_ref()), Identity::Foreign) {
                forget(env)?;
            }
            store(env, &Conf { on: true, ..c })?;
            watch::publish(env, "waiting")?;
            restart(env);
            kept(env, "")
        }
        Tailscale::Off => {
            let _lock = env.lock()?;
            off(env, conf(env))?;
            kept(env, "")
        }
        Tailscale::Login => {
            if !conf(env).on {
                return Err("Switch Tailscale on first.".into());
            }
            // No answer: it is loading something. The link comes by itself then
            ask(env, "login", Duration::from_secs(5)).unwrap_or_else(|| Ok(String::new()))
        }
        Tailscale::Out => {
            let told = ask(env, "out", Duration::from_secs(20)).is_some_and(|r| r.is_ok());
            let _lock = env.lock()?;
            // What belongs to another NAS stays in the list there: that one may still use it
            let known = env.has(IDENTITY) && !matches!(conf(env).server().map(|s| identity(env, s.as_ref())), Ok(Identity::Foreign));
            // First the end of the program, or it could still store something
            let ended = off(env, conf(env));
            let gone = forget(env);
            let all = if told || !known {
                ""
            } else {
                "The NAS has forgotten its login. The server of Tailscale does not know that yet, so remove the NAS from the list of your devices there."
            };
            let said = kept(env, all);
            ended.and(gone).and(said)
        }
        Tailscale::Server(server) => {
            let _lock = env.lock()?;
            let c = conf(env);
            if c.on {
                return Err("Switch Tailscale off first.".into());
            }
            let url = server.as_ref().map_or(String::new(), Server::text);
            if c.url != url {
                forget(env)?;
                store(env, &Conf { url, ..c })?;
            }
            kept(env, "")
        }
    }
}

/// The last step before the program: this process becomes it, in a world that has nothing but itself. The service gives us the device as
/// stdout, the connection as stdin, and reads what comes out of stderr. Never returns if it works.
pub fn enter(env: &Env) -> Res<String> {
    let id = |file: &str| env.id(file, NAME) == Some(USER);
    if !id("/etc/passwd") || !id("/etc/group") {
        return Err(format!("The account {NAME} is missing.").into());
    }
    // If the NAS runs out of memory, this one goes before everything but the torrents, and comes back later
    let _ = fs::write("/proc/self/oom_score_adj", "700");
    let world = World {
        name: "tailscale",
        root: env.path(WORLD),
        uid: USER,
        gid: USER,
        // File copies at home go first. But with nothing left, the connections from outside would break while somebody copies
        nice: 10,
        files: 256,
        // One in Go has more of them than it has work: each call that takes long gets its own
        threads: 64,
        memory: Memory::Writable(128 << 20),
        with_parent: true,
        own: &[],
    };
    let e = match hand_over_as_3_and_4() {
        // Long before the limit above it tidies up more often
        Ok(()) => world.become_program(c"/bin/tailscale", &[c"tailscale"], &[c"GOMEMLIMIT=64MiB", c"SSL_CERT_FILE=/etc/ssl/cert.pem"]),
        Err(e) => e,
    };
    Err(format!("The program for Tailscale could not be started: {e}").into())
}

/// For the page, if there is no program that says more
fn words(state: &str, text: &str, server: &str) -> Json {
    obj! {
        "on": Json::Bool(true), "state": Json::str(state), "text": Json::str(text), "url": Json::str(""), "address": Json::str(""), "name": Json::str(""),
        "account": Json::str(""), "expires": Json::num(0), "online": Json::Bool(false), "server": Json::str(server),
    }
}

/// Another way for the packets of these addresses would cut off something that the NAS needs
fn clash(env: &Env, r: &vpn::netlink::Route) -> Option<&'static str> {
    let home = r.links().ok()?.into_iter().find(|l| l.name == "eth0").and_then(|l| r.addresses(l.index).ok()).unwrap_or_default();
    if home.into_iter().any(feather_common::tailscale::in_tailnet) {
        return Some("Your network gives the NAS an address between 100.64.0.0 and 100.127.255.255. Tailscale needs these for itself, so it cannot be used in this network.");
    }
    vpn::names_outside(env).into_iter().any(feather_common::tailscale::in_tailnet).then_some(
        "The name server of your network has an address between 100.64.0.0 and 100.127.255.255. Tailscale needs these for itself. Give the NAS a fixed address with another name server in Settings, for example that of your router.",
    )
}

//! What the firewall lets through for the torrents. Each change is one text for `nft`, so it counts as a whole or not at all.
//!
//! With a VPN there is only one hole: answers to the tunnel, from its server to its own port. The room itself needs no rules.
//! Without a VPN the torrent program lives in the normal network. Then the rules keep it away from everything at home and from
//! the NAS itself.

use super::USER;
use crate::env::Env;
use feather_common::Res;
use std::fmt::Write;
use std::net::{Ipv4Addr, SocketAddrV4};
use std::time::Duration;

/// Where partners call. The same number as in Transmission's settings
pub const PARTNERS: u16 = 51413;

fn load(env: &Env, rules: &str) -> Res<()> {
    match env.feed("nft", &["-f", "-"], rules, Duration::from_secs(20)) {
        Some(r) if r.ok() => Ok(()),
        _ => Err("The firewall could not be changed, so torrents stay off.".into()),
    }
}

/// Lets answers of this server in, to this port. `None`: of nobody.
pub fn answers(env: &Env, from: Option<(SocketAddrV4, u16)>) -> Res<()> {
    let mut t = "flush set ip feather tunnel\n".to_string();
    if let Some((s, port)) = from {
        let _ = writeln!(t, "add element ip feather tunnel {{ {} . {} . {port} }}", s.ip(), s.port());
    }
    load(env, &t)
}

fn list(names: &[Ipv4Addr]) -> String {
    names.iter().map(Ipv4Addr::to_string).collect::<Vec<_>>().join(", ")
}

/// The rules for the way without VPN.
///
/// "If it is the user of the torrents, then ..." and never "if it is not, let it through": packets of the kernel's own sockets, so
/// of the file server, have no user, and such a rule would not see them.
fn rules(names: &[Ipv4Addr]) -> String {
    let names = if names.is_empty() { String::new() } else { format!("elements = {{ {} }}; ", list(names)) };
    format!(
        "table ip torrents
delete table ip torrents
table ip torrents {{
	set names {{ type ipv4_addr; {names}}}
	chain output {{
		type filter hook output priority filter; policy accept;
		meta skuid {USER} goto torrents
	}}
	chain torrents {{
		oif lo drop
		ip daddr @names udp dport 53 accept
		ip daddr @names tcp dport 53 accept
		ip daddr {{ 0.0.0.0/8, 10.0.0.0/8, 100.64.0.0/10, 127.0.0.0/8, 169.254.0.0/16, 172.16.0.0/12, 192.0.0.0/24, 192.168.0.0/16, 224.0.0.0/3 }} drop
		meta l4proto {{ tcp, udp }} accept
		drop
	}}
}}
flush set ip feather partners
add element ip feather partners {{ {PARTNERS} }}
"
    )
}

/// Before the torrent program starts without a VPN. Only if this works, it may start.
pub fn open(env: &Env, names: &[Ipv4Addr]) -> Res<()> {
    load(env, &rules(names))
}

/// Are the rules of `open` still there?
pub fn holds(env: &Env) -> bool {
    let r = env.run("nft", &["-n", "list", "table", "ip", "torrents"], Duration::from_secs(20));
    r.is_some_and(|r| r.ok() && r.out.contains(&format!("skuid {USER} goto torrents")) && r.out.contains("192.168.0.0/16"))
}

/// The router has named other name servers
pub fn names(env: &Env, names: &[Ipv4Addr]) -> Res<()> {
    let mut t = "flush set ip torrents names\n".to_string();
    if !names.is_empty() {
        let _ = writeln!(t, "add element ip torrents names {{ {} }}", list(names));
    }
    load(env, &t)
}

/// Takes the way without VPN away again
pub fn close(env: &Env) -> Res<()> {
    load(env, "flush set ip feather partners\ntable ip torrents\ndelete table ip torrents\n")
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn rules_are_for_one_user() {
        let r = rules(&["192.168.1.1".parse().unwrap(), "9.9.9.9".parse().unwrap()]);
        assert!(r.contains("elements = { 192.168.1.1, 9.9.9.9 };"));
        assert!(r.contains(&format!("meta skuid {USER} goto torrents")) && !r.contains("!="));
        // First the exception for names, then everything at home
        assert!(r.find("@names udp").unwrap() < r.find("192.168.0.0/16").unwrap());
        assert!(rules(&[]).contains("type ipv4_addr; }"));
    }
}

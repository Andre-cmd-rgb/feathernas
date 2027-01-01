//! What the firewall lets through for Tailscale. Each change is one text for `nft`, so it counts as a whole or not at all.
//!
//! These rules come on top of those in `/etc/nftables.conf`, and a packet has to get through both. They exist only while Tailscale is on.
//! As in `vpn/wall.rs`: "if it is its user, then ...", because packets of the file server have no user.

use super::{LINK, PORT, USER};
use crate::env::Env;
use feather_common::Res;
use std::net::{Ipv4Addr, SocketAddrV4};
use std::time::Duration;

const LIMIT: Duration = Duration::from_secs(20);

fn load(env: &Env, rules: &str) -> Res<()> {
    match env.feed("nft", &["-f", "-"], rules, LIMIT) {
        Some(r) if r.ok() => Ok(()),
        _ => Err("The firewall could not be changed, so Tailscale stays off.".into()),
    }
}

fn list<T: ToString>(all: &[T]) -> String {
    all.iter().map(T::to_string).collect::<Vec<_>>().join(", ")
}

fn places(at: &[SocketAddrV4]) -> Vec<String> {
    at.iter().map(|a| format!("{} . {}", a.ip(), a.port())).collect()
}

fn rules(names: &[Ipv4Addr], server: &[SocketAddrV4]) -> String {
    let set = |v: String| if v.is_empty() { v } else { format!(" elements = {{ {v} }};") };
    let (names, server) = (set(list(names)), set(list(&places(server))));
    format!(
        "table ip tailscale
delete table ip tailscale
table ip tailscale {{
	set us {{ type ipv4_addr; }}
	set names {{ type ipv4_addr;{names} }}
	set server {{ type ipv4_addr . inet_service;{server} }}
	chain input {{
		type filter hook input priority filter; policy accept;
		iifname \"{LINK}\" goto come
		ip saddr 100.64.0.0/10 drop
	}}
	chain come {{
		ip saddr != 100.64.0.0/10 drop
		ip daddr != @us drop
		tcp dport {{ 22, 80, 445 }} accept
		icmp type echo-request accept
		drop
	}}
	chain output {{
		type filter hook output priority filter; policy accept;
		oifname \"{LINK}\" goto answer
		tcp sport 445 accept
		meta skuid {USER} goto program
	}}
	chain answer {{
		tcp sport {{ 22, 80, 445 }} tcp flags & (syn | ack) != syn accept
		icmp type echo-reply accept
		drop
	}}
	chain program {{
		oif lo drop
		ip daddr {{ 0.0.0.0/8, 127.0.0.0/8, 224.0.0.0/3 }} drop
		ip daddr {{ 10.0.0.0/8, 100.64.0.0/10, 169.254.0.0/16, 172.16.0.0/12, 192.0.0.0/24, 192.168.0.0/16 }} udp dport {{ 0-1023, 1900, 3702, 5350, 5351, 5353, 5355 }} udp sport {PORT} drop
		udp sport {PORT} accept
		ip daddr @names udp dport 53 accept
		ip daddr @names tcp dport 53 accept
		ip daddr . tcp dport @server accept
		ip daddr {{ 10.0.0.0/8, 100.64.0.0/10, 169.254.0.0/16, 172.16.0.0/12, 192.0.0.0/24, 192.168.0.0/16 }} drop
		meta l4proto {{ tcp, udp }} accept
		drop
	}}
}}
flush set ip feather tailscale
add element ip feather tailscale {{ {PORT} }}
"
    )
}

/// Before the program starts. Only if this works, it may start. Nobody gets in before `us`.
/// `names`: the name servers. `server`: where the control server is, if it is at home
pub fn open(env: &Env, names: &[Ipv4Addr], server: &[SocketAddrV4]) -> Res<()> {
    load(env, &rules(names, server))
}

fn fill(env: &Env, set: &str, with: &str) -> Res<()> {
    let add = if with.is_empty() { String::new() } else { format!("add element ip tailscale {set} {{ {with} }}\n") };
    load(env, &format!("flush set ip tailscale {set}\n{add}"))
}

/// Our own address in the tailnet
pub fn us(env: &Env, a: Ipv4Addr) -> Res<()> {
    fill(env, "us", &a.to_string())
}

/// The router has named other name servers
pub fn names(env: &Env, names: &[Ipv4Addr]) -> Res<()> {
    fill(env, "names", &list(names))
}

pub fn server(env: &Env, at: &[SocketAddrV4]) -> Res<()> {
    fill(env, "server", &list(&places(at)))
}

/// Are the rules still there?
pub fn holds(env: &Env) -> bool {
    let r = env.run("nft", &["-n", "list", "table", "ip", "tailscale"], LIMIT);
    r.is_some_and(|r| r.ok() && r.out.contains(&format!("skuid {USER} goto program")) && r.out.contains(&format!("iifname \"{LINK}\" goto come")))
}

/// Only after the program and its interface are gone
pub fn close(env: &Env) -> Res<()> {
    load(env, "table ip tailscale\ndelete table ip tailscale\nflush set ip feather tailscale\n")
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn rules_in_their_order() {
        let r = rules(&["192.168.1.1".parse().unwrap(), "9.9.9.9".parse().unwrap()], &["192.168.1.5:8080".parse().unwrap()]);
        assert!(r.contains("elements = { 192.168.1.1, 9.9.9.9 };") && r.contains("elements = { 192.168.1.5 . 8080 };"));
        assert!(!r.contains("skuid !=") && r.contains(&format!("meta skuid {USER} goto program")));
        // First the exceptions, then everything at home
        let at = |what: &str| r.find(what).unwrap_or_else(|| panic!("{what}"));
        assert!(at("oif lo drop") < at("udp sport") && at("@server accept") < at("192.168.0.0/16 } drop"));
        let none = rules(&[], &[]);
        assert!(none.contains("set names { type ipv4_addr; }") && none.contains("set server { type ipv4_addr . inet_service; }"));
    }
}

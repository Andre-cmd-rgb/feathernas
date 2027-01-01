//! Speaks to the kernel about network interfaces and WireGuard (rtnetlink and generic netlink). So the image needs neither
//! `wg` nor a new `ip`, and a key never lies in a file or an argument.
//!
//! A socket belongs for ever to the network in which it was opened. The room's sockets are opened inside of it, by a thread
//! that never comes back; see `room.rs`.

use super::key::Key;
use std::io;
use std::net::{Ipv4Addr, SocketAddrV4};
use std::os::fd::{AsRawFd, FromRawFd, OwnedFd, RawFd};

// Numbers from the kernel: linux/{netlink,rtnetlink,if_link,if_addr,genetlink,wireguard}.h
const REQUEST: u16 = 1;
const ACK: u16 = 4;
const DUMP: u16 = 0x300;
const CREATE: u16 = 0x400;
const EXCL: u16 = 0x200;
const REPLACE: u16 = 0x100;
const NESTED: u16 = 0x8000;
const ERROR: u16 = 2;
const DONE: u16 = 3;
const NEWLINK: u16 = 16;
const DELLINK: u16 = 17;
const GETLINK: u16 = 18;
const NEWADDR: u16 = 20;
const DELADDR: u16 = 21;
const GETADDR: u16 = 22;
const NEWROUTE: u16 = 24;

/// A message that is being written: head, then a fixed part, then attributes, each filled up to 4 bytes.
struct Msg(Vec<u8>);

impl Msg {
    fn new(kind: u16, flags: u16, fixed: &[u8]) -> Msg {
        let mut m = Msg(vec![0; 16]);
        m.0[4..6].copy_from_slice(&kind.to_ne_bytes());
        m.0[6..8].copy_from_slice(&(flags | REQUEST).to_ne_bytes());
        m.0.extend(fixed);
        m
    }

    fn attr(&mut self, kind: u16, data: &[u8]) -> &mut Msg {
        self.0.extend((data.len() as u16 + 4).to_ne_bytes());
        self.0.extend(kind.to_ne_bytes());
        self.0.extend(data);
        self.0.resize(self.0.len().next_multiple_of(4), 0);
        self
    }

    /// An attribute that holds others
    fn nest(&mut self, kind: u16, fill: impl FnOnce(&mut Msg)) -> &mut Msg {
        let at = self.0.len();
        self.attr(kind | NESTED, &[]);
        fill(self);
        let len = (self.0.len() - at) as u16;
        self.0[at..at + 2].copy_from_slice(&len.to_ne_bytes());
        self
    }
}

impl Drop for Msg {
    /// There may be a key in it
    fn drop(&mut self) {
        for b in &mut self.0 {
            // SAFETY: `b` is a valid, exclusive reference.
            unsafe { std::ptr::write_volatile(b, 0) };
        }
    }
}

/// The attributes in an answer: kind and content
struct Attrs<'a>(&'a [u8]);

impl<'a> Iterator for Attrs<'a> {
    type Item = (u16, &'a [u8]);

    fn next(&mut self) -> Option<Self::Item> {
        let len = u16::from_ne_bytes(*self.0.first_chunk()?) as usize;
        let kind = u16::from_ne_bytes(self.0.get(2..4)?.try_into().ok()?) & 0x3fff;
        let data = self.0.get(4..len)?;
        self.0 = self.0.get(len.next_multiple_of(4)..).unwrap_or(&[]);
        Some((kind, data))
    }
}

fn number<const N: usize>(d: &[u8]) -> [u8; N] {
    d.first_chunk().copied().unwrap_or([0; N])
}

fn word(d: &[u8]) -> String {
    String::from_utf8_lossy(d.split(|b| *b == 0).next().unwrap_or(&[])).into_owned()
}

struct Socket(OwnedFd);

impl Socket {
    fn new(family: i32) -> io::Result<Socket> {
        // SAFETY: no pointers but those to `t`. The descriptor is new, so it is ours.
        unsafe {
            let fd = libc::socket(libc::AF_NETLINK, libc::SOCK_RAW | libc::SOCK_CLOEXEC, family);
            if fd < 0 {
                return Err(io::Error::last_os_error());
            }
            let s = Socket(OwnedFd::from_raw_fd(fd));
            let t = libc::timeval { tv_sec: 10, tv_usec: 0 };
            let len = std::mem::size_of_val(&t) as libc::socklen_t;
            libc::setsockopt(fd, libc::SOL_SOCKET, libc::SO_RCVTIMEO, std::ptr::addr_of!(t).cast(), len);
            Ok(s)
        }
    }

    /// Sends one message and returns the parts of the answer, without their heads. Ends with what the kernel says about it.
    fn talk(&self, mut m: Msg) -> io::Result<Vec<Vec<u8>>> {
        let len = m.0.len() as u32;
        m.0[..4].copy_from_slice(&len.to_ne_bytes());
        // SAFETY: pointer and length describe the message.
        let n = unsafe { libc::send(self.0.as_raw_fd(), m.0.as_ptr().cast(), m.0.len(), 0) };
        if n != m.0.len() as isize {
            return Err(io::Error::last_os_error());
        }
        let (mut all, mut buf) = (vec![], vec![0u8; 32 * 1024]);
        loop {
            // SAFETY: pointer and length describe `buf`.
            let n = unsafe { libc::recv(self.0.as_raw_fd(), buf.as_mut_ptr().cast(), buf.len(), 0) };
            if n < 0 {
                let e = io::Error::last_os_error();
                if e.kind() == io::ErrorKind::Interrupted {
                    continue;
                }
                return Err(e);
            }
            let mut rest = &buf[..n as usize];
            while rest.len() >= 16 {
                let len = u32::from_ne_bytes(number(rest)) as usize;
                let kind = u16::from_ne_bytes(number(&rest[4..]));
                let body = rest.get(16..len).ok_or(io::ErrorKind::InvalidData)?;
                match kind {
                    ERROR | DONE => match i32::from_ne_bytes(number(body)) {
                        0 => return Ok(all),
                        e => return Err(io::Error::from_raw_os_error(-e)),
                    },
                    _ => all.push(body.to_vec()),
                }
                rest = rest.get(len.next_multiple_of(4)..).unwrap_or(&[]);
            }
        }
    }
}

/// `ifinfomsg`
fn link(index: u32, flags: u32) -> Vec<u8> {
    [&[0; 4][..], &index.to_ne_bytes(), &flags.to_ne_bytes(), &flags.to_ne_bytes()].concat()
}

#[derive(Debug, Clone, PartialEq)]
pub struct Interface {
    pub index: u32,
    pub name: String,
    /// `wireguard`, or empty for a real one and `lo`
    pub kind: String,
    pub mtu: u32,
}

/// Interfaces, addresses and routes of one network
pub struct Route(Socket);

impl Route {
    pub fn new() -> io::Result<Route> {
        Socket::new(libc::NETLINK_ROUTE).map(Route)
    }

    pub fn links(&self) -> io::Result<Vec<Interface>> {
        let all = self.0.talk(Msg::new(GETLINK, DUMP, &link(0, 0)))?;
        Ok(all
            .iter()
            .map(|b| {
                let index = u32::from_ne_bytes(number(b.get(4..).unwrap_or(&[])));
                let mut i = Interface { index, name: String::new(), kind: String::new(), mtu: 0 };
                for (k, d) in Attrs(b.get(16..).unwrap_or(&[])) {
                    match k {
                        3 => i.name = word(d),
                        4 => i.mtu = u32::from_ne_bytes(number(d)),
                        18 => i.kind = Attrs(d).find(|(k, _)| *k == 1).map_or(String::new(), |(_, d)| word(d)),
                        _ => {}
                    }
                }
                i
            })
            .collect())
    }

    /// Makes a WireGuard interface, at once in the other network `net` if there is one. Its encrypted packets always go through
    /// the network of this socket.
    pub fn add_wireguard(&self, name: &str, net: Option<RawFd>) -> io::Result<()> {
        let mut m = Msg::new(NEWLINK, ACK | CREATE | EXCL, &link(0, 0));
        m.attr(3, &[name.as_bytes(), &[0]].concat());
        if let Some(fd) = net {
            m.attr(28, &fd.to_ne_bytes());
        }
        m.nest(18, |m| {
            m.attr(1, b"wireguard");
        });
        self.0.talk(m).map(drop)
    }

    pub fn remove(&self, index: u32) -> io::Result<()> {
        self.0.talk(Msg::new(DELLINK, ACK, &link(index, 0))).map(drop)
    }

    /// Switches an interface on, with this size of packets if one is given
    pub fn up(&self, index: u32, mtu: Option<u16>) -> io::Result<()> {
        let mut m = Msg::new(NEWLINK, ACK, &link(index, libc::IFF_UP as u32));
        if let Some(mtu) = mtu {
            m.attr(4, &(mtu as u32).to_ne_bytes());
        }
        self.0.talk(m).map(drop)
    }

    pub fn addresses(&self, index: u32) -> io::Result<Vec<Ipv4Addr>> {
        let all = self.0.talk(Msg::new(GETADDR, DUMP, &[libc::AF_INET as u8, 0, 0, 0, 0, 0, 0, 0]))?;
        let ours = all.iter().filter(|b| b.len() > 8 && u32::from_ne_bytes(number(&b[4..])) == index);
        Ok(ours.filter_map(|b| Attrs(&b[8..]).find(|(k, _)| *k == 2)).map(|(_, d)| Ipv4Addr::from(number::<4>(d))).collect())
    }

    /// From now on this is the only address of the interface.
    pub fn set_address(&self, index: u32, a: Ipv4Addr) -> io::Result<()> {
        let head = [&[libc::AF_INET as u8, 32, 0, 0][..], &index.to_ne_bytes()].concat();
        let have = self.addresses(index)?;
        if !have.contains(&a) {
            let mut m = Msg::new(NEWADDR, ACK | CREATE | EXCL, &head);
            m.attr(1, &a.octets()).attr(2, &a.octets());
            self.0.talk(m)?;
        }
        for old in have.into_iter().filter(|h| *h != a) {
            let mut m = Msg::new(DELADDR, ACK, &head);
            m.attr(2, &old.octets());
            self.0.talk(m)?;
        }
        Ok(())
    }

    /// Everything to `net/bits` goes to this interface, or nowhere if there is none.
    pub fn route(&self, net: Ipv4Addr, bits: u8, to: Option<u32>) -> io::Result<()> {
        // Table main, made by an administrator. Kind 1 = normal, scope link. Kind 7 = unreachable, with the narrowest scope: a
        // question for a neighbour on the same link passes over routes with a wider one
        let (scope, kind) = if to.is_some() { (253, 1) } else { (254, 7) };
        let head = [libc::AF_INET as u8, bits, 0, 0, 254, 4, scope, kind, 0, 0, 0, 0];
        let mut m = Msg::new(NEWROUTE, ACK | CREATE | REPLACE, &head);
        if bits > 0 {
            m.attr(1, &net.octets());
        }
        if let Some(i) = to {
            m.attr(4, &i.to_ne_bytes());
        }
        self.0.talk(m).map(drop)
    }
}

/// The server at the other end
#[derive(Debug, Clone, PartialEq)]
pub struct Peer {
    pub public: Key,
    pub shared: Option<Key>,
    pub at: SocketAddrV4,
}

/// What the kernel says about the tunnel
#[derive(Debug, Clone, PartialEq)]
pub struct Status {
    pub public: Option<Key>,
    /// Where the encrypted packets leave the NAS
    pub port: u16,
    pub peers: Vec<PeerStatus>,
}

#[derive(Debug, Clone, PartialEq)]
pub struct PeerStatus {
    pub public: Key,
    pub at: Option<SocketAddrV4>,
    /// Unix time of the last handshake, 0 = never
    pub handshake: u64,
    pub received: u64,
    pub sent: u64,
}

/// Keys and servers of the WireGuard interfaces in one network
pub struct WireGuard {
    s: Socket,
    family: u16,
}

const GET: [u8; 4] = [0, 1, 0, 0]; // WG_CMD_GET_DEVICE, version 1
const SET: [u8; 4] = [1, 1, 0, 0];

fn endpoint(a: SocketAddrV4) -> [u8; 16] {
    // `sockaddr_in`
    let mut b = [0; 16];
    b[..2].copy_from_slice(&(libc::AF_INET as u16).to_ne_bytes());
    b[2..4].copy_from_slice(&a.port().to_be_bytes());
    b[4..8].copy_from_slice(&a.ip().octets());
    b
}

fn peer_status(d: &[u8]) -> Option<PeerStatus> {
    let (mut public, mut p) = (None, PeerStatus { public: Key([0; 32]), at: None, handshake: 0, received: 0, sent: 0 });
    for (k, d) in Attrs(d) {
        match k {
            1 => public = Some(Key(number(d))),
            4 if d.len() >= 8 && u16::from_ne_bytes(number(d)) == libc::AF_INET as u16 => {
                p.at = Some(SocketAddrV4::new(number::<4>(&d[4..]).into(), u16::from_be_bytes(number(&d[2..]))));
            }
            6 => p.handshake = u64::from_ne_bytes(number(d)),
            7 => p.received = u64::from_ne_bytes(number(d)),
            8 => p.sent = u64::from_ne_bytes(number(d)),
            _ => {}
        }
    }
    Some(PeerStatus { public: public?, ..p })
}

impl WireGuard {
    /// Fails if the kernel has no WireGuard
    pub fn new() -> io::Result<WireGuard> {
        let s = Socket::new(libc::NETLINK_GENERIC)?;
        let mut m = Msg::new(16, ACK, &[3, 1, 0, 0]); // the list of families: what is the number of ...
        m.attr(2, b"wireguard\0");
        let all = s.talk(m)?;
        let family = all.iter().filter_map(|b| Attrs(b.get(4..)?).find(|(k, _)| *k == 1)).map(|(_, d)| u16::from_ne_bytes(number(d))).next();
        Ok(WireGuard { s, family: family.ok_or(io::ErrorKind::NotFound)? })
    }

    /// Port 0: the kernel chooses one
    pub fn set_key(&self, index: u32, private: &Key) -> io::Result<()> {
        let mut m = Msg::new(self.family, ACK, &SET);
        m.attr(1, &index.to_ne_bytes()).attr(3, &private.0);
        self.s.talk(m).map(drop)
    }

    /// From now on this is the only server, and everything goes to it. One single step for the kernel.
    pub fn set_peer(&self, index: u32, peer: Option<&Peer>) -> io::Result<()> {
        let mut m = Msg::new(self.family, ACK, &SET);
        m.attr(1, &index.to_ne_bytes()).attr(5, &1u32.to_ne_bytes()); // replace all peers
        if let Some(p) = peer {
            m.nest(8, |m| {
                m.nest(0, |m| {
                    m.attr(1, &p.public.0);
                    if let Some(k) = &p.shared {
                        m.attr(2, &k.0);
                    }
                    m.attr(4, &endpoint(p.at));
                    // A sign of life every 25 s keeps the way through the router open and shows us that the server is there
                    m.attr(5, &25u16.to_ne_bytes());
                    m.nest(9, |m| {
                        // Everything: 0.0.0.0/0
                        m.nest(0, |m| {
                            m.attr(1, &(libc::AF_INET as u16).to_ne_bytes()).attr(2, &[0; 4]).attr(3, &[0]);
                        });
                    });
                });
            });
        }
        self.s.talk(m).map(drop)
    }

    pub fn status(&self, index: u32) -> io::Result<Status> {
        let mut m = Msg::new(self.family, DUMP | ACK, &GET);
        m.attr(1, &index.to_ne_bytes());
        let mut s = Status { public: None, port: 0, peers: vec![] };
        for b in self.s.talk(m)? {
            for (k, d) in Attrs(b.get(4..).unwrap_or(&[])) {
                match k {
                    4 => s.public = Some(Key(number(d))),
                    6 => s.port = u16::from_ne_bytes(number(d)),
                    8 => s.peers.extend(Attrs(d).filter_map(|(_, d)| peer_status(d))),
                    _ => {}
                }
            }
        }
        Ok(s)
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn attributes_there_and_back() {
        let mut m = Msg::new(7, ACK, &[9; 4]);
        m.attr(1, b"abc");
        m.nest(2, |m| {
            m.attr(3, &[1, 2, 3, 4]).attr(4, &[]);
        });
        m.attr(5, &[6]);
        assert_eq!(m.0.len() % 4, 0);
        assert_eq!(m.0[4..8], [7u16.to_ne_bytes(), 5u16.to_ne_bytes()].concat());
        let v: Vec<_> = Attrs(&m.0[20..]).collect();
        assert_eq!((v.len(), v[0], v[2]), (3, (1, &b"abc"[..]), (5, &[6][..])));
        assert_eq!(Attrs(v[1].1).collect::<Vec<_>>(), [(3, &[1, 2, 3, 4][..]), (4, &[][..])]);
        for n in 0..m.0.len() - 20 {
            let _ = Attrs(&m.0[20..20 + n]).count(); // half an answer: no crash, and an end
        }
        assert_eq!(Attrs(&[0; 64]).count(), 0);
    }

    #[test]
    fn what_the_kernel_says_about_a_server() {
        let mut m = Msg(vec![]);
        m.attr(1, &[7; 32]).attr(4, &endpoint("193.32.127.66:51820".parse().unwrap()));
        m.attr(6, &[1_798_112_553u64.to_ne_bytes(), 5u64.to_ne_bytes()].concat()).attr(7, &9u64.to_ne_bytes());
        let p = peer_status(&m.0).unwrap();
        assert_eq!((p.at.unwrap().to_string().as_str(), p.handshake, p.received, p.sent), ("193.32.127.66:51820", 1_798_112_553, 9, 0));
        assert!(peer_status(&[]).is_none());
    }

    /// Needs no rights: every network has `lo`
    #[test]
    fn asks_the_real_kernel() {
        let r = Route::new().unwrap();
        let l = r.links().unwrap();
        assert!(l.iter().any(|i| i.name == "lo" && i.index == 1 && i.kind.is_empty() && i.mtu > 0), "{l:?}");
        assert!(r.addresses(1).unwrap().iter().all(|a| a.is_loopback()));
        if r.add_wireguard("feather-test", None).is_ok() {
            let i = r.links().unwrap().into_iter().find(|i| i.name == "feather-test").unwrap();
            assert_eq!(i.kind, "wireguard");
            r.remove(i.index).unwrap();
        }
    }
}

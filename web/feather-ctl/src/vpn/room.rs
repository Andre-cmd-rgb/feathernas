//! The room: a network of its own in which nothing exists but `lo` and the tunnel `wg0`.
//!
//! Whoever is in it can only reach what is behind the tunnel. Without a tunnel that is nobody. This does not depend on any rule
//! that could be missing or wrong: there simply is no other way out. The tunnel is made from the normal network, so its
//! encrypted packets leave through the cable, but it exists only in the room.
//!
//! The room is a file, `/run/feather/vpn/net`. It lives as long as that file is mounted, whatever happens to the service.

use super::key::Key;
use super::netlink::{Interface, Peer, Route, Status, WireGuard};
use super::{DIR, ROOM};
use std::ffi::CString;
use std::fs::{self, File};
use std::io;
use std::net::Ipv4Addr;
use std::os::fd::AsRawFd;
use std::os::unix::fs::{MetadataExt, PermissionsExt};
use std::path::Path;

pub const TUNNEL: &str = "wg0";

/// Nothing in the tunnel may lead to these, except to its name server. Private addresses at the provider are none of our business
const NOWHERE: [([u8; 4], u8); 9] = [
    ([0, 0, 0, 0], 8), ([10, 0, 0, 0], 8), ([100, 64, 0, 0], 10), ([169, 254, 0, 0], 16), ([172, 16, 0, 0], 12), ([192, 0, 0, 0], 24),
    ([192, 168, 0, 0], 16), ([224, 0, 0, 0], 4), ([240, 0, 0, 0], 4),
];

fn check(r: libc::c_int) -> io::Result<()> {
    if r < 0 { Err(io::Error::last_os_error()) } else { Ok(()) }
}

fn odd(what: &str) -> io::Error {
    io::Error::other(what)
}

/// Which network is this? The number and the file system of its file
fn which(m: &fs::Metadata) -> (u64, u64) {
    (m.dev(), m.ino())
}

/// Runs `f` in a thread of its own, which `enter` puts into another network first. That thread ends afterwards, so nobody can
/// forget to come back.
fn apart<T: Send>(enter: impl FnOnce() -> io::Result<()> + Send, f: impl FnOnce() -> io::Result<T> + Send) -> io::Result<T> {
    std::thread::scope(|s| {
        let t = std::thread::Builder::new().spawn_scoped(s, move || {
            enter()?;
            f()
        })?;
        t.join().unwrap_or_else(|_| Err(odd("thread")))
    })
}

fn new_network() -> io::Result<()> {
    // SAFETY: no pointers. Only this thread changes.
    check(unsafe { libc::unshare(libc::CLONE_NEWNET) })
}

fn go_to(net: &File) -> io::Result<()> {
    // SAFETY: no pointers. Only this thread changes, and anything but a network is refused.
    check(unsafe { libc::setns(net.as_raw_fd(), libc::CLONE_NEWNET) })
}

fn find(r: &Route) -> io::Result<Option<Interface>> {
    Ok(r.links()?.into_iter().find(|i| i.name == TUNNEL))
}

/// The room, and sockets that were opened in it
pub struct Room {
    net: File,
    route: Route,
    wireguard: WireGuard,
}

/// Opens the room, if there is one. Whatever else lies there is refused: above all the normal network.
fn existing(root: &Path) -> io::Result<File> {
    let f = File::open(root.join(&ROOM[1..]))?;
    let normal = [fs::metadata("/proc/1/ns/net")?, fs::metadata("/proc/thread-self/ns/net")?];
    // SAFETY: no pointers.
    let kind = unsafe { libc::ioctl(f.as_raw_fd(), libc::NS_GET_NSTYPE as _) };
    let me = which(&f.metadata()?);
    if kind != libc::CLONE_NEWNET || normal.iter().any(|n| which(n) == me) {
        return Err(odd("this is not the room"));
    }
    Ok(f)
}

/// Only `lo` and the tunnel. Anything else would be a way out.
fn nothing_else(links: &[Interface]) -> io::Result<()> {
    let good = |i: &Interface| (i.name == "lo" && i.index == 1 && i.kind.is_empty()) || (i.name == TUNNEL && i.kind == "wireguard");
    match links.iter().find(|i| !good(i)) {
        None if !links.is_empty() => Ok(()),
        None => Err(odd("the room is empty")),
        Some(i) => Err(odd(&format!("{} does not belong into the room", i.name))),
    }
}

fn mount(from: Option<&str>, to: &Path) -> io::Result<()> {
    use std::os::unix::ffi::OsStrExt;
    let to = CString::new(to.as_os_str().as_bytes())?;
    let from = from.map(CString::new).transpose()?;
    // SAFETY: both names end with a zero byte and live until the call is over.
    check(unsafe {
        match &from {
            Some(f) => libc::mount(f.as_ptr(), to.as_ptr(), std::ptr::null(), libc::MS_BIND, std::ptr::null()),
            None => libc::umount2(to.as_ptr(), libc::MNT_DETACH),
        }
    })
}

impl Room {
    /// The room as it is, or a new and empty one. Has to be called from the normal network.
    pub fn open(root: &Path) -> io::Result<Room> {
        if which(&fs::metadata("/proc/1/ns/net")?) != which(&fs::metadata("/proc/thread-self/ns/net")?) {
            return Err(odd("not called from the normal network"));
        }
        let net = match existing(root).and_then(Room::enter) {
            Ok(r) if r.links().is_ok() => return Ok(r),
            _ => Room::make(root)?,
        };
        Room::enter(net)
    }

    /// Without making a new one
    pub fn look(root: &Path) -> io::Result<Room> {
        existing(root).and_then(Room::enter)
    }

    fn enter(net: File) -> io::Result<Room> {
        let (route, wireguard) = apart(|| go_to(&net), || Ok((Route::new()?, WireGuard::new()?)))?;
        Ok(Room { net, route, wireguard })
    }

    fn make(root: &Path) -> io::Result<File> {
        let (dir, path) = (root.join(&DIR[1..]), root.join(&ROOM[1..]));
        fs::create_dir_all(&dir)?;
        fs::set_permissions(&dir, fs::Permissions::from_mode(0o755))?;
        while mount(None, &path).is_ok() {}
        let _ = fs::remove_file(&path);
        File::create_new(&path)?;
        apart(new_network, || {
            let r = Route::new()?;
            for (net, bits) in NOWHERE {
                r.route(net.into(), bits, None)?;
            }
            r.up(1, None)?;
            // With another server, others see another address, and every connection from before is dead. Then the torrent program shall
            // notice it after about half a minute and not after a quarter of an hour. Counts only in here
            let _ = fs::write("/proc/sys/net/ipv4/tcp_retries2", "6");
            // Last: whoever sees the room sees it complete
            mount(Some("/proc/thread-self/ns/net"), &path)
        })?;
        existing(root)
    }

    /// Closes the room. Whoever is still in it stays there, without the tunnel.
    pub fn close(self, root: &Path) {
        let _ = self.no_tunnel();
        while mount(None, &root.join(&ROOM[1..])).is_ok() {}
        let _ = fs::remove_file(root.join(&ROOM[1..]));
    }

    /// What is in it. An error if there is anything that does not belong there.
    pub fn links(&self) -> io::Result<Vec<Interface>> {
        let l = self.route.links()?;
        nothing_else(&l)?;
        Ok(l)
    }

    fn index(&self) -> io::Result<u32> {
        find(&self.route)?.map(|i| i.index).ok_or(io::ErrorKind::NotFound.into())
    }

    /// Makes the tunnel, or changes key and address of the one that is there. The server comes later.
    pub fn tunnel(&self, private: &Key, address: Ipv4Addr, dns: Ipv4Addr, mtu: u16) -> io::Result<()> {
        if find(&self.route)?.is_none() {
            // From here, the normal network, straight into the room
            Route::new()?.add_wireguard(TUNNEL, Some(self.net.as_raw_fd()))?;
        }
        let i = self.index()?;
        self.wireguard.set_key(i, private)?;
        self.route.set_address(i, address)?;
        self.route.up(i, Some(mtu))?;
        self.route.route(Ipv4Addr::UNSPECIFIED, 0, Some(i))?;
        self.route.route(dns, 32, Some(i))
    }

    /// Takes the tunnel away, and with it the key out of the kernel
    pub fn no_tunnel(&self) -> io::Result<()> {
        find(&self.route)?.map_or(Ok(()), |i| self.route.remove(i.index))
    }

    pub fn set_peer(&self, peer: Option<&Peer>) -> io::Result<()> {
        self.wireguard.set_peer(self.index()?, peer)
    }

    pub fn status(&self) -> io::Result<Status> {
        self.wireguard.status(self.index()?)
    }

    /// Does something in the room, for example opens a connection. The result still belongs to it when `f` is over.
    pub fn inside<T: Send>(&self, f: impl FnOnce() -> io::Result<T> + Send) -> io::Result<T> {
        apart(|| go_to(&self.net), f)
    }

    /// Is this process in the room?
    pub fn has(&self, pid: u32) -> io::Result<bool> {
        Ok(which(&fs::metadata(format!("/proc/{pid}/ns/net"))?) == which(&self.net.metadata()?))
    }
}

/// Takes this thread into the room for ever. Only for a process that starts another program right afterwards.
pub fn go_in(root: &Path) -> io::Result<()> {
    let r = Room::look(root)?;
    r.links()?;
    go_to(&r.net)?;
    // Asked again from the inside: the kernel, not what we believe
    if which(&fs::metadata("/proc/thread-self/ns/net")?) != which(&r.net.metadata()?) {
        return Err(odd("still in the normal network"));
    }
    nothing_else(&Route::new()?.links()?)
}

#[cfg(test)]
mod tests {
    use super::*;

    fn interface(name: &str, index: u32, kind: &str) -> Interface {
        Interface { index, name: name.into(), kind: kind.into(), mtu: 0 }
    }

    #[test]
    fn what_may_be_in_the_room() {
        let (lo, wg) = (interface("lo", 1, ""), interface(TUNNEL, 7, "wireguard"));
        assert!(nothing_else(&[lo.clone(), wg.clone()]).is_ok() && nothing_else(std::slice::from_ref(&lo)).is_ok());
        assert!(nothing_else(&[]).is_err());
        for bad in [interface("eth0", 2, ""), interface(TUNNEL, 7, "veth"), interface(TUNNEL, 7, ""), interface("lo", 2, "dummy"), interface("wg1", 8, "wireguard")] {
            assert!(nothing_else(&[lo.clone(), wg.clone(), bad]).is_err());
        }
    }

    /// The normal network must never pass for the room, whatever lies there
    #[test]
    fn the_normal_network_is_not_the_room() {
        let t = std::env::temp_dir().join(format!("feather-room-{}", std::process::id()));
        let _ = fs::remove_dir_all(&t);
        fs::create_dir_all(t.join(&DIR[1..])).unwrap();
        let p = t.join(&ROOM[1..]);
        assert!(existing(&t).is_err());
        fs::write(&p, "").unwrap();
        assert!(existing(&t).is_err());
        fs::remove_file(&p).unwrap();
        for own in ["/proc/self/ns/net", "/proc/1/ns/net", "/proc/self/ns/mnt"] {
            std::os::unix::fs::symlink(own, &p).unwrap();
            assert!(existing(&t).is_err(), "{own}");
            fs::remove_file(&p).unwrap();
        }
        fs::remove_dir_all(&t).unwrap();
    }
}

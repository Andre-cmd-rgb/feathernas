//! Giving up rights and talking to the helper. Only on Linux; other systems run the demo.

use feather_common::cmd::Cmd;
use feather_common::Res;
use std::path::Path;

/// Started as root to open port 80: becomes the user `feather`, for good.
#[cfg(unix)]
pub fn drop_rights(root: &Path) -> Result<(), String> {
    use feather_common::util::read_small;
    let fail = |what: &str| format!("{what}: {}", std::io::Error::last_os_error());
    // SAFETY: plain system calls without pointers, except for the valid ones to `gid` and `none`.
    unsafe {
        let none = libc::rlimit { rlim_cur: 0, rlim_max: 0 };
        // No memory dumps, they could contain a password
        libc::setrlimit(libc::RLIMIT_CORE, &none);
        libc::prctl(libc::PR_SET_NO_NEW_PRIVS, 1, 0, 0, 0);
        libc::umask(0o077);
        if libc::getuid() != 0 {
            return Ok(());
        }
        let passwd = read_small(&root.join("etc/passwd"), 256 * 1024).unwrap_or_default();
        let ids = passwd.lines().find_map(|l| {
            let f: Vec<&str> = l.split(':').collect();
            (f.first() == Some(&"feather")).then(|| Some((f.get(2)?.parse().ok()?, f.get(3)?.parse().ok()?)))?
        });
        let (uid, gid): (libc::uid_t, libc::gid_t) =
            ids.filter(|(u, _)| *u != 0).ok_or("the user `feather` is missing, not running as root")?;
        if libc::setgroups(1, &gid) != 0 || libc::setgid(gid) != 0 || libc::setuid(uid) != 0 {
            return Err(fail("cannot become `feather`"));
        }
        // If this works, something above did not
        if libc::setuid(0) == 0 || libc::getuid() == 0 {
            return Err("still has the rights of root".into());
        }
    }
    Ok(())
}

#[cfg(not(unix))]
pub fn drop_rights(_: &Path) -> Result<(), String> {
    Ok(())
}

const AWAY: &str = "The NAS cannot make changes right now. Restart it if this stays.";

/// Hands one command to `feather-ctl serve`.
#[cfg(unix)]
pub fn ask(root: &Path, cmd: &Cmd, stdin: &str) -> Res<String> {
    use feather_common::wire;
    use std::os::unix::net::UnixStream;
    use std::time::Duration;
    let talk = || -> std::io::Result<(bool, String)> {
        let mut s = UnixStream::connect(root.join("run/feather/ctl.sock"))?;
        // Looking at the disks can take a while if they have to wake up
        s.set_read_timeout(Some(Duration::from_secs(90)))?;
        s.set_write_timeout(Some(Duration::from_secs(5)))?;
        wire::send_request(&mut s, &cmd.args(), stdin)?;
        wire::read_answer(&mut s)
    };
    match talk() {
        Ok((true, t)) => Ok(t),
        Ok((false, t)) => Err(t.into()),
        Err(e) => {
            feather_common::log!("featherd: feather-ctl does not answer: {e}");
            Err(AWAY.into())
        }
    }
}

#[cfg(not(unix))]
pub fn ask(_: &Path, _: &Cmd, _: &str) -> Res<String> {
    Err(AWAY.into())
}

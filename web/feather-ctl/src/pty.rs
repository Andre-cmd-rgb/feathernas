//! Runs `ksmbd.adduser` on a small terminal of its own and answers its two password prompts.
//!
//! Why not `-p`: the password would be visible in the process list.
//! Why not a pipe: without a terminal, ksmbd.adduser 3.5 compares every typed character with an
//! uninitialised "erase" character (`__prompt_password_stdin`), so a letter could get lost.

use crate::env::{last_line, wait};
use feather_common::{Msg, Res};
use std::fs::File;
use std::io::{Read, Write};
use std::os::fd::{AsRawFd, FromRawFd, OwnedFd};
use std::process::Command;
use std::time::{Duration, Instant};

const LIMIT: Duration = Duration::from_secs(20);

pub fn type_password(mut cmd: Command, password: &str) -> Res<()> {
    let io = |e: std::io::Error| crate::env::failed("ksmbd.adduser", &e);
    let (mut master, mut slave) = (-1, -1);
    // SAFETY: openpty fills in two descriptors that we own from here on. All zeros is a valid termios.
    let (mut tty, slave) = unsafe {
        let (name, term, size) = (std::ptr::null_mut(), std::ptr::null_mut(), std::ptr::null_mut());
        if libc::openpty(&mut master, &mut slave, name, term, size) != 0 {
            return Err(io(std::io::Error::last_os_error()));
        }
        libc::fcntl(master, libc::F_SETFD, libc::FD_CLOEXEC);
        libc::fcntl(slave, libc::F_SETFD, libc::FD_CLOEXEC);
        // ksmbd.adduser does this too. But what we read back can end up in the log, so do not rely on it
        let mut t: libc::termios = std::mem::zeroed();
        libc::tcgetattr(slave, &mut t);
        t.c_lflag &= !libc::ECHO;
        libc::tcsetattr(slave, libc::TCSANOW, &t);
        (File::from_raw_fd(master), OwnedFd::from_raw_fd(slave))
    };
    cmd.stdin(slave.try_clone().map_err(io)?).stdout(slave.try_clone().map_err(io)?).stderr(slave);
    let mut child = cmd.spawn().map_err(io)?;
    drop(cmd); // closes our copies of the slave side

    let end = Instant::now() + LIMIT;
    let mut seen: Vec<u8> = vec![];
    let mut answered = 0;
    let mut from = 0;
    let mut buf = [0; 512];
    loop {
        let left = end.saturating_duration_since(Instant::now()).as_millis() as i32;
        let mut p = libc::pollfd { fd: tty.as_raw_fd(), events: libc::POLLIN, revents: 0 };
        // SAFETY: one valid pollfd.
        if left == 0 || unsafe { libc::poll(&mut p, 1, left) } == 0 {
            break;
        }
        // The read fails when the program has ended
        let Ok(n @ 1..) = tty.read(&mut buf) else { break };
        seen.extend(&buf[..n]);
        if seen.len() > 16 * 1024 {
            break;
        }
        // The prompt comes after the program has switched the echo off and emptied its input
        let prompt: &[u8] = if answered == 0 { b"New password: " } else { b"Retype password: " };
        if answered < 2 && seen[from..].windows(prompt.len()).any(|w| w == prompt) {
            from = seen.len();
            answered += 1;
            tty.write_all(password.as_bytes()).and_then(|()| tty.write_all(b"\n")).map_err(io)?;
        }
    }
    let code = wait(&mut child, end.saturating_duration_since(Instant::now()));
    if code == Some(0) && answered == 2 {
        return Ok(());
    }
    feather_common::log!("feather-ctl: ksmbd.adduser ended with {code:?}: {}", last_line(&String::from_utf8_lossy(&seen)));
    Err(Msg::Borrowed("File sharing did not accept the password."))
}

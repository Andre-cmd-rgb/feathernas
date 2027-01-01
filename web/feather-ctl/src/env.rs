//! Files and programs of the system. `--root DIR` moves all of it into a folder for tests.

use feather_common::shares::DATA;
use feather_common::util::{read_small, write_atomic};
use feather_common::{Msg, Res};
use std::fs::{File, OpenOptions};
use std::io::{Read, Write};
use std::path::PathBuf;
use std::process::{Child, Command, Stdio};
use std::sync::{mpsc, Arc, Mutex};
use std::time::{Duration, Instant};

#[derive(Clone)]
pub struct Env {
    pub root: PathBuf,
}

pub struct Ran {
    pub code: Option<i32>,
    pub out: String,
    pub err: String,
}

impl Ran {
    pub fn ok(&self) -> bool {
        self.code == Some(0)
    }

    /// The image's own scripts explain a failure in one plain sentence on stderr.
    pub fn why(&self, else_say: &str) -> Msg {
        // Whole: the longest ones say which disk must not be erased, and a half sentence would be taken for no reason at all
        let l = line(&self.err, 2000);
        if self.code.is_some() && l.ends_with(['.', '?']) { l.into() } else { else_say.to_string().into() }
    }
}

const KEEP: usize = 64 * 1024;
const PATHS: [&str; 5] = ["/usr/lib/feather", "/usr/sbin", "/usr/bin", "/sbin", "/bin"];

impl Env {
    pub fn path(&self, abs: &str) -> PathBuf {
        self.root.join(abs.trim_start_matches('/'))
    }

    pub fn has(&self, abs: &str) -> bool {
        self.path(abs).exists()
    }

    pub fn read(&self, abs: &str) -> Option<String> {
        read_small(&self.path(abs), 256 * 1024).ok()
    }

    /// Where a program is, if it is installed. Only fixed folders, never `$PATH`.
    pub fn tool(&self, name: &str) -> Option<PathBuf> {
        PATHS.iter().map(|d| self.path(d).join(name)).find(|p| p.is_file())
    }

    /// Prepares a program with an empty environment and no shell.
    pub fn command(&self, tool: &str, args: &[&str]) -> Option<Command> {
        let mut c = Command::new(self.tool(tool)?);
        c.args(args)
            .env_clear()
            .env("PATH", "/usr/sbin:/usr/bin:/sbin:/bin")
            .env("LC_ALL", "C")
            .current_dir("/")
            .stdin(Stdio::null());
        Some(c)
    }

    /// Runs a program and collects what it prints. `None` if it is not installed.
    pub fn run(&self, tool: &str, args: &[&str], limit: Duration) -> Option<Ran> {
        self.feed(tool, args, "", limit)
    }

    /// The same, and gives it something to read. That is never part of a message.
    pub fn feed(&self, tool: &str, args: &[&str], input: &str, limit: Duration) -> Option<Ran> {
        let mut c = self.command(tool, args)?;
        if !input.is_empty() {
            c.stdin(Stdio::piped());
        }
        let mut child = match c.stdout(Stdio::piped()).stderr(Stdio::piped()).spawn() {
            Ok(c) => c,
            Err(e) => return Some(Ran { code: None, out: String::new(), err: e.to_string() }),
        };
        let (out, err) = (child.stdout.take().map(collect), child.stderr.take().map(collect));
        if let Some(mut to) = child.stdin.take() {
            // A few KB fit into the pipe, whether the program reads them or not
            let _ = to.write_all(input.as_bytes());
        }
        let code = wait(&mut child, limit);
        let (out, err) = (out.map_or(String::new(), |f| f()), err.map_or(String::new(), |f| f()));
        if code != Some(0) {
            feather_common::log!("feather-ctl: {tool} {}: ended with {code:?}: {}", args.join(" "), last_line(&err));
        }
        Some(Ran { code, out, err })
    }

    /// Writes a file that the web page may read, but nobody else.
    pub fn publish(&self, abs: &str, text: &str) -> Res<()> {
        self.write(abs, text, 0o640, self.id("/etc/group", "feather"))
    }

    /// Files are always owned by root; `group` is for those the web page or ksmbd reads.
    pub fn write(&self, abs: &str, text: &str, mode: u32, group: Option<u32>) -> Res<()> {
        write_atomic(&self.path(abs), text.as_bytes(), mode, group).map_err(|e| failed(abs, &e))
    }

    /// Finds `name:x:ID:` in passwd or group.
    pub fn id(&self, file: &str, name: &str) -> Option<u32> {
        self.read(file)?.lines().find_map(|l| {
            let mut f = l.split(':');
            (f.next() == Some(name)).then(|| f.nth(1)?.parse().ok())?
        })
    }

    /// Seconds since the start. Unlike the clock, nothing can set it back.
    pub fn uptime(&self) -> u64 {
        self.read("/proc/uptime").and_then(|t| t.split(['.', ' ']).next()?.parse().ok()).unwrap_or(0)
    }

    /// A different word for each start
    pub fn boot(&self) -> String {
        self.read("/proc/sys/kernel/random/boot_id").and_then(|t| t.split_whitespace().next().map(str::to_string)).unwrap_or_else(|| "-".into())
    }

    /// Only one change at a time. The lock goes away with the returned file. The one before may still store the settings, on two disks or in
    /// two places of the flash memory. That is some seconds on the NAS, and up to 15 in the emulator.
    pub fn lock(&self) -> Res<File> {
        let end = Instant::now() + Duration::from_secs(40);
        loop {
            if let Some(f) = self.try_lock("ctl")? {
                return Ok(f);
            }
            if Instant::now() > end {
                return Err("The NAS is busy with another change. Try again in a minute.".into());
            }
            std::thread::sleep(Duration::from_millis(100));
        }
    }

    /// `None` if somebody else holds it.
    pub fn try_lock(&self, name: &str) -> Res<Option<File>> {
        let mut o = OpenOptions::new();
        o.write(true).create(true).truncate(false);
        #[cfg(unix)]
        std::os::unix::fs::OpenOptionsExt::mode(&mut o, 0o600);
        let f = o.open(self.path(&format!("/run/feather/{name}.lock"))).map_err(|e| failed("lock", &e))?;
        Ok(f.try_lock().is_ok().then_some(f))
    }

    pub fn is_mounted(&self, dir: &str) -> bool {
        self.read("/proc/self/mountinfo")
            .is_some_and(|t| t.lines().any(|l| l.split(' ').nth(4) == Some(dir)))
    }

    /// An error with the reason if nothing can be stored in this data area now. Without this check it would end up in memory. One of two separate disks can be
    /// gone for good while the other one works, and waiting does not help then
    pub fn open(&self, data: &str) -> Res<()> {
        if self.is_mounted(data) {
            return Ok(());
        }
        let two = self.read("/etc/feather/data.conf").is_some_and(|t| t.lines().any(|l| l.len() > 6 && l.starts_with("uuid2=")));
        // While the NAS starts, one is opened after the other
        let alone = two && !self.has("/run/feather/disks-opening") && DATA.iter().any(|d| self.is_mounted(d));
        Err(if alone { "The disk for this is missing or does not work. The page Disks says what to do." } else { "The disks are not ready yet." }.into())
    }
}

/// Reads what a program prints while it runs. Call the result once the program has ended.
fn collect(mut from: impl Read + Send + 'static) -> impl FnOnce() -> String {
    let text = Arc::new(Mutex::new(vec![]));
    let (keep, (busy, end)) = (text.clone(), mpsc::channel::<()>());
    std::thread::spawn(move || {
        let _busy = busy;
        let mut buf = [0; 4096];
        while let Ok(n @ 1..) = from.read(&mut buf) {
            let mut keep = keep.lock().unwrap();
            if keep.len() < KEEP {
                keep.extend(&buf[..n]);
            }
        }
    });
    move || {
        // Normally over at once. But something that the program has started and left running holds the
        // other end open, maybe for ever
        let _ = end.recv_timeout(Duration::from_secs(1));
        let text = text.lock().unwrap();
        String::from_utf8_lossy(&text).into_owned()
    }
}

pub fn wait(child: &mut Child, limit: Duration) -> Option<i32> {
    let end = Instant::now() + limit;
    let mut nap = Duration::from_millis(5);
    loop {
        match child.try_wait() {
            Ok(Some(s)) => return s.code(),
            Ok(None) if Instant::now() < end => {
                std::thread::sleep(nap);
                nap = (nap * 2).min(Duration::from_millis(50)); // a person waits for most of these programs
            }
            _ => {
                let _ = child.kill();
                let _ = child.wait();
                return None;
            }
        }
    }
}

/// Details go to the log, the user gets a sentence they can act on.
pub fn failed(what: &str, e: &std::io::Error) -> Msg {
    feather_common::log!("feather-ctl: {what}: {e}");
    match e.kind() {
        std::io::ErrorKind::StorageFull => "There is no space left.".into(),
        std::io::ErrorKind::ReadOnlyFilesystem => "The disk cannot be written to right now.".into(),
        _ => "The NAS could not save the change.".into(),
    }
}

/// Makes one short, harmless line out of a program's output.
pub fn last_line(out: &str) -> String {
    line(out, 160)
}

fn line(out: &str, most: usize) -> String {
    let l = out.lines().map(str::trim).rfind(|l| !l.is_empty()).unwrap_or("");
    l.chars().filter(|c| (' '..='~').contains(c)).take(most).collect()
}

pub use feather_common::util::now;

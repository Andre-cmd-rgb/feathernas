//! Every change the web page can ask for. The page builds a `Cmd`, the helper builds it again from
//! the plain arguments, so nothing gets through that does not pass these checks twice.

use crate::settings::{Net, LOOKS, SIGNING, USB};
use crate::shares::{Access, Level, MAX_SHARES, MAX_USERS};
use crate::tailscale::Server;
use crate::torrents::Do as Torrents;
use crate::{names, Msg, Res};

/// What a person must type before disks are erased.
pub const ERASE: &str = "ERASE";
/// The same if only the settings of the NAS are lost, and the disks still have its files.
pub const ERASE_FILES: &str = "ERASE MY FILES";

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Mode {
    /// Mirror, RAID 1
    Safe,
    /// RAID 0
    Big,
    Separate,
    /// Only one disk. A second one can make it a mirror later
    Single,
    /// Put a new disk into the mirror
    Repair,
}

const MODES: [(&str, Mode); 5] = [
    ("safe", Mode::Safe),
    ("big", Mode::Big),
    ("separate", Mode::Separate),
    ("single", Mode::Single),
    ("repair", Mode::Repair),
];

impl Mode {
    pub fn parse(s: &str) -> Option<Mode> {
        MODES.iter().find(|(n, _)| *n == s).map(|(_, m)| *m)
    }

    pub fn name(self) -> &'static str {
        MODES.iter().find(|(_, m)| *m == self).map_or("", |(n, _)| n)
    }

    /// How many disks it takes
    pub fn disks(self) -> usize {
        if matches!(self, Mode::Single | Mode::Repair) { 1 } else { 2 }
    }
}

/// Torrents and the VPN, see `feather-ctl/src/vpn`. A secret comes as one line on stdin, sealed by the page
#[derive(Debug, Clone, PartialEq)]
pub enum Vpn {
    /// Makes a key for one secret and returns its public half
    Key,
    /// WireGuard file of a provider on stdin, or several with the same key
    File,
    /// Another server, if the files name more than one
    Next,
    /// Asks now which address others see
    Check,
    /// Forgets the key
    Forget,
    /// How torrents go out: through the VPN only, or through the normal network
    Way { open: bool },
}

/// Reaching the NAS from anywhere, see `feather-ctl/src/tailscale`
#[derive(Debug, Clone, PartialEq)]
pub enum Tailscale {
    On,
    /// Keeps who the NAS is there, so it needs no new login
    Off,
    /// Asks for a new link
    Login,
    /// Signs the NAS out, forgets who it was, and switches off
    Out,
    /// A control server of somebody's own. `None`: Tailscale's
    Server(Option<Server>),
}

#[derive(Debug, Clone, PartialEq)]
pub enum Cmd {
    /// `second`: on the second disk, when both disks are separate
    ShareAdd { name: String, second: bool, access: Access },
    ShareRename { old: String, new: String },
    ShareRemove { name: String },
    /// Who may use one share
    ShareAccess { name: String, access: Access },
    /// Rules of its own for a folder in a share
    FolderAccess { share: String, path: String, access: Access },
    /// Takes them away: from now on the same as the folder above
    FolderSame { share: String, path: String },
    /// Makes the folders in the recycle bin that files from this folder need. Only root can make those of a folder
    /// with rules of its own
    BinPrepare { share: String, path: String },
    /// Deleted files go to a folder in the share instead of being gone
    ShareBin { name: String, on: bool },
    /// `sure`: also folders in it that have rules of their own
    ShareEmptyBin { name: String, sure: bool },
    /// The same in all shared folders. `sure`: in these, and there only the folders with rules of their own that the question with this
    /// number was about. A yes without saying to which question and for which ones does not exist
    BinEmpty { sure: Option<(u64, Vec<String>)> },
    /// Password on stdin. `access` lists shares, not users
    UserAdd { name: String, access: Access },
    UserRemove { name: String },
    /// Password on stdin
    UserPasswd { name: String },
    /// Which shares one user may use
    UserAccess { name: String, access: Access },
    /// On stdin: setup code (or `button`) and password, one line each
    AdminSetup { name: String },
    /// On stdin: current and new password, one line each
    AdminPasswd,
    HostName { name: String },
    /// How the page looks, on every device: one of `settings::LOOKS`
    Look { name: String },
    Network { net: Net },
    /// The page was opened at the new fixed address, so it works
    NetworkKeep,
    /// Somebody has reached this system from the network and is its owner: a very first start may stay
    StartKeep,
    /// Takes a disk back into the mirror that had stopped working
    DisksRetry,
    /// Somebody has read this note and does not want to see it again
    NoteRead { text: String },
    /// Looks at what is on the disks
    DisksScan,
    /// Goes on with the data of an earlier featherNAS. Erases nothing
    DisksAdopt { id: String },
    /// Says exactly what would be erased and returns a token for that
    DisksPlan { mode: Mode, disks: Vec<String> },
    /// Erases. The page's password on stdin once setup is finished, before that an empty line
    /// `files`: somebody has typed that the files of this NAS shall go too
    DisksCreate { token: String, files: bool },
    DisksSpeed { disk: String },
    /// Compares both halves of the mirror
    DisksCheck,
    SetupFinish,
    UpdatesCheck,
    UpdatesInstall,
    /// Back to the version before the last update
    UpdatesUndo,
    /// Same as the button on the front
    UsbCopy,
    /// Ends the copy of what somebody has chosen on a stick
    UsbStop,
    /// When a stick is copied: one of `settings::USB`
    UsbWhen { when: String },
    /// Which transfers have a signature: one of `settings::SIGNING`
    Signing { which: String },
    PowerRestart,
    PowerOff,
    RescueOnce,
    /// Downloads, see `torrents.rs`
    Torrents(Torrents),
    Vpn(Vpn),
    Tailscale(Tailscale),
}

const BAD: Msg = Msg::Borrowed("The NAS did not understand that request.");

fn access(args: &[&str], max: usize, check: fn(&str) -> Res<&str>) -> Res<Access> {
    if args.len() > max {
        return Err("Too many at once.".into());
    }
    let mut v: Access = vec![];
    for a in args {
        let (n, l) = a.split_once('=').ok_or(BAD)?;
        let n = check(n)?;
        if v.iter().any(|(x, _)| x.eq_ignore_ascii_case(n)) {
            return Err(BAD);
        }
        v.push((n.to_string(), Level::parse(l).ok_or(BAD)?));
    }
    Ok(v)
}

/// A path in a share that only leads down. The kernel checks it again when it is opened.
fn below(path: &str) -> Res<String> {
    let good = |p: &str| (1..=255).contains(&p.len()) && p != "." && p != "..";
    if path.len() > 3900 || !path.split('/').all(good) {
        return Err(BAD);
    }
    if path.contains(char::is_control) {
        return Err("Give this folder a name without strange signs first.".into());
    }
    if path.split('/').next().is_some_and(|p| p.eq_ignore_ascii_case(crate::shares::BIN)) {
        return Err("The recycle bin has the rules of the folders its files come from.".into());
    }
    Ok(path.to_string())
}

fn users(args: &[&str]) -> Res<Access> {
    access(args, MAX_USERS, names::user)
}

fn shares(args: &[&str]) -> Res<Access> {
    access(args, MAX_SHARES, names::share)
}

impl Cmd {
    pub fn parse(args: &[&str]) -> Res<Cmd> {
        let share = |s: &str| names::share(s).map(str::to_string);
        let user = |s: &str| names::user(s).map(str::to_string);
        Ok(match args {
            ["share", "add", name, "on=2", rest @ ..] => {
                Cmd::ShareAdd { name: share(name)?, second: true, access: users(rest)? }
            }
            ["share", "add", name, rest @ ..] => {
                Cmd::ShareAdd { name: share(name)?, second: false, access: users(rest)? }
            }
            ["share", "rename", old, new] => Cmd::ShareRename { old: share(old)?, new: share(new)? },
            ["share", "remove", name] => Cmd::ShareRemove { name: share(name)? },
            ["share", "access", name, rest @ ..] => Cmd::ShareAccess { name: share(name)?, access: users(rest)? },
            ["folder", "access", name, path, rest @ ..] => {
                Cmd::FolderAccess { share: share(name)?, path: below(path)?, access: users(rest)? }
            }
            ["folder", "same", name, path] => Cmd::FolderSame { share: share(name)?, path: below(path)? },
            ["bin", "prepare", name, path] => Cmd::BinPrepare { share: share(name)?, path: below(path)? },
            ["share", "bin", name, on @ ("on" | "off")] => Cmd::ShareBin { name: share(name)?, on: *on == "on" },
            ["share", "empty-bin", name] => Cmd::ShareEmptyBin { name: share(name)?, sure: false },
            ["bin", "empty"] => Cmd::BinEmpty { sure: None },
            ["bin", "empty", "sure", question, names @ ..] if !names.is_empty() => {
                let question = question.parse().ok().filter(|q| *q > 0).ok_or("Say which question this is the answer to.")?;
                Cmd::BinEmpty { sure: Some((question, names.iter().map(|n| share(n)).collect::<Res<_>>()?)) }
            }
            ["share", "empty-bin", name, "sure"] => Cmd::ShareEmptyBin { name: share(name)?, sure: true },
            ["user", "add", name, rest @ ..] => Cmd::UserAdd { name: user(name)?, access: shares(rest)? },
            ["user", "remove", name] => Cmd::UserRemove { name: user(name)? },
            ["user", "passwd", name] => Cmd::UserPasswd { name: user(name)? },
            ["user", "access", name, rest @ ..] => Cmd::UserAccess { name: user(name)?, access: shares(rest)? },
            ["admin", "setup", name] => Cmd::AdminSetup { name: user(name)? },
            ["admin", "passwd"] => Cmd::AdminPasswd,
            ["name", name] => Cmd::HostName { name: names::host(name)?.to_string() },
            ["network", "auto"] => Cmd::Network { net: Net::Auto },
            ["network", "fixed", a, g, d] => Cmd::Network { net: Net::fixed(a, g, d)? },
            ["network", "keep"] => Cmd::NetworkKeep,
            ["start", "keep"] => Cmd::StartKeep,
            ["disks", "retry"] => Cmd::DisksRetry,
            ["look", name] if LOOKS.contains(name) => Cmd::Look { name: name.to_string() },
            ["note", "read", text] if (1..=1000).contains(&text.len()) && !text.contains(char::is_control) => {
                Cmd::NoteRead { text: text.to_string() }
            }
            ["disks", "scan"] => Cmd::DisksScan,
            ["disks", "plan", mode, rest @ ..] if (1..=2).contains(&rest.len()) => {
                let disks: Vec<String> =
                    rest.iter().map(|d| names::disk(d).map(str::to_string)).collect::<Res<_>>()?;
                if disks.len() == 2 && disks[0] == disks[1] {
                    return Err(BAD);
                }
                let mode = Mode::parse(mode).ok_or(BAD)?;
                if disks.len() != mode.disks() {
                    return Err(BAD);
                }
                Cmd::DisksPlan { mode, disks }
            }
            ["disks", "adopt", id] => {
                let ok = (1..=64).contains(&id.len()) && id.bytes().all(|b| b.is_ascii_hexdigit() || b":-".contains(&b));
                if !ok || id.starts_with('-') {
                    return Err(BAD);
                }
                Cmd::DisksAdopt { id: id.to_string() }
            }
            ["disks", "create", token, word] => {
                if token.len() != 32 || !token.bytes().all(|b| b.is_ascii_hexdigit()) {
                    return Err(BAD);
                }
                if *word != ERASE && *word != ERASE_FILES {
                    return Err("Type ERASE in capital letters to go on.".into());
                }
                Cmd::DisksCreate { token: token.to_string(), files: *word == ERASE_FILES }
            }
            ["disks", "speed", d] => Cmd::DisksSpeed { disk: names::disk(d)?.to_string() },
            ["disks", "check"] => Cmd::DisksCheck,
            ["setup", "finish"] => Cmd::SetupFinish,
            ["updates", "check"] => Cmd::UpdatesCheck,
            ["updates", "install"] => Cmd::UpdatesInstall,
            ["updates", "undo"] => Cmd::UpdatesUndo,
            ["usb", "copy"] => Cmd::UsbCopy,
            ["usb", "stop"] => Cmd::UsbStop,
            ["usb", "when", when] if USB.contains(when) => Cmd::UsbWhen { when: when.to_string() },
            ["signing", which] if SIGNING.contains(which) => Cmd::Signing { which: which.to_string() },
            ["power", "restart"] => Cmd::PowerRestart,
            ["power", "off"] => Cmd::PowerOff,
            ["rescue-once"] => Cmd::RescueOnce,
            ["torrents", rest @ ..] => Cmd::Torrents(Torrents::parse(rest)?),
            ["vpn", rest @ ..] => Cmd::Vpn(match rest {
                ["key"] => Vpn::Key,
                ["file"] => Vpn::File,
                ["next"] => Vpn::Next,
                ["check"] => Vpn::Check,
                ["forget"] => Vpn::Forget,
                ["way", "vpn"] => Vpn::Way { open: false },
                // Others see the address of the home then. So never by a slip
                ["way", "open", "sure"] => Vpn::Way { open: true },
                _ => return Err(BAD),
            }),
            ["tailscale", rest @ ..] => Cmd::Tailscale(match rest {
                ["on"] => Tailscale::On,
                ["off"] => Tailscale::Off,
                ["login"] => Tailscale::Login,
                ["out"] => Tailscale::Out,
                ["server", "-"] => Tailscale::Server(None),
                ["server", url] => Tailscale::Server(Some(Server::parse(url)?)),
                _ => return Err(BAD),
            }),
            _ => return Err(BAD),
        })
    }

    pub fn args(&self) -> Vec<String> {
        let own = |v: &[&str]| -> Vec<String> { v.iter().map(|s| s.to_string()).collect() };
        let with = |v: &[&str], access: &Access| -> Vec<String> {
            let mut v = own(v);
            v.extend(access.iter().map(|(n, l)| format!("{n}={}", l.name())));
            v
        };
        match self {
            Cmd::ShareAdd { name, second: true, access } => with(&["share", "add", name, "on=2"], access),
            Cmd::ShareAdd { name, second: false, access } => with(&["share", "add", name], access),
            Cmd::ShareRename { old, new } => own(&["share", "rename", old, new]),
            Cmd::ShareRemove { name } => own(&["share", "remove", name]),
            Cmd::ShareAccess { name, access } => with(&["share", "access", name], access),
            Cmd::FolderAccess { share, path, access } => with(&["folder", "access", share, path], access),
            Cmd::FolderSame { share, path } => own(&["folder", "same", share, path]),
            Cmd::BinPrepare { share, path } => own(&["bin", "prepare", share, path]),
            Cmd::ShareBin { name, on } => own(&["share", "bin", name, if *on { "on" } else { "off" }]),
            Cmd::BinEmpty { sure: None } => own(&["bin", "empty"]),
            Cmd::BinEmpty { sure: Some((question, names)) } => [own(&["bin", "empty", "sure", &question.to_string()]), names.clone()].concat(),
            Cmd::ShareEmptyBin { name, sure: false } => own(&["share", "empty-bin", name]),
            Cmd::ShareEmptyBin { name, sure: true } => own(&["share", "empty-bin", name, "sure"]),
            Cmd::UserAdd { name, access } => with(&["user", "add", name], access),
            Cmd::UserRemove { name } => own(&["user", "remove", name]),
            Cmd::UserPasswd { name } => own(&["user", "passwd", name]),
            Cmd::UserAccess { name, access } => with(&["user", "access", name], access),
            Cmd::AdminSetup { name } => own(&["admin", "setup", name]),
            Cmd::AdminPasswd => own(&["admin", "passwd"]),
            Cmd::HostName { name } => own(&["name", name]),
            Cmd::Network { net } => match net.words() {
                None => own(&["network", "auto"]),
                Some([a, g, d]) => own(&["network", "fixed", &a, &g, &d]),
            },
            Cmd::NetworkKeep => own(&["network", "keep"]),
            Cmd::StartKeep => own(&["start", "keep"]),
            Cmd::DisksRetry => own(&["disks", "retry"]),
            Cmd::Look { name } => own(&["look", name]),
            Cmd::NoteRead { text } => own(&["note", "read", text]),
            Cmd::DisksScan => own(&["disks", "scan"]),
            Cmd::DisksAdopt { id } => own(&["disks", "adopt", id]),
            Cmd::DisksPlan { mode, disks } => {
                let mut v = own(&["disks", "plan", mode.name()]);
                v.extend(disks.iter().cloned());
                v
            }
            Cmd::DisksCreate { token, files } => own(&["disks", "create", token, if *files { ERASE_FILES } else { ERASE }]),
            Cmd::DisksSpeed { disk } => own(&["disks", "speed", disk]),
            Cmd::DisksCheck => own(&["disks", "check"]),
            Cmd::SetupFinish => own(&["setup", "finish"]),
            Cmd::UpdatesCheck => own(&["updates", "check"]),
            Cmd::UpdatesInstall => own(&["updates", "install"]),
            Cmd::UpdatesUndo => own(&["updates", "undo"]),
            Cmd::UsbCopy => own(&["usb", "copy"]),
            Cmd::UsbStop => own(&["usb", "stop"]),
            Cmd::UsbWhen { when } => own(&["usb", "when", when]),
            Cmd::Signing { which } => own(&["signing", which]),
            Cmd::PowerRestart => own(&["power", "restart"]),
            Cmd::PowerOff => own(&["power", "off"]),
            Cmd::RescueOnce => own(&["rescue-once"]),
            Cmd::Torrents(d) => std::iter::once("torrents".to_string()).chain(d.args()).collect(),
            Cmd::Vpn(v) => match v {
                Vpn::Key => own(&["vpn", "key"]),
                Vpn::File => own(&["vpn", "file"]),
                Vpn::Next => own(&["vpn", "next"]),
                Vpn::Check => own(&["vpn", "check"]),
                Vpn::Forget => own(&["vpn", "forget"]),
                Vpn::Way { open: false } => own(&["vpn", "way", "vpn"]),
                Vpn::Way { open: true } => own(&["vpn", "way", "open", "sure"]),
            },
            Cmd::Tailscale(t) => match t {
                Tailscale::On => own(&["tailscale", "on"]),
                Tailscale::Off => own(&["tailscale", "off"]),
                Tailscale::Login => own(&["tailscale", "login"]),
                Tailscale::Out => own(&["tailscale", "out"]),
                Tailscale::Server(s) => own(&["tailscale", "server", &s.as_ref().map_or("-".into(), Server::text)]),
            },
        }
    }

    /// How many lines of secrets the command expects on stdin.
    pub fn secrets(&self) -> usize {
        match self {
            Cmd::UserAdd { .. } | Cmd::UserPasswd { .. } | Cmd::DisksCreate { .. } => 1,
            Cmd::Vpn(Vpn::File) => 1,
            Cmd::AdminSetup { .. } | Cmd::AdminPasswd => 2,
            _ => 0,
        }
    }
}

/// Splits stdin into exactly `n` lines.
pub fn secret_lines(stdin: &str, n: usize) -> Res<Vec<&str>> {
    if n == 0 {
        return if stdin.is_empty() { Ok(vec![]) } else { Err(BAD) };
    }
    let v: Vec<&str> = stdin.strip_suffix('\n').unwrap_or(stdin).split('\n').collect();
    if v.len() == n {
        Ok(v)
    } else {
        Err(BAD)
    }
}

#[cfg(test)]
mod tests {
    #[test]
    fn the_longest_note_fits() {
        // From say_repaired in rootfs/overlay/usr/lib/feather/disks, with the longest month
        let note = "The disks could not store everything on 24 September at 23:59. Files that were saved shortly before may be missing, \
            although the PC has shown no error. Parts of files were found, they are in the folder lost+found of the data area.";
        assert!(note.len() > 200);
        let c = super::Cmd::NoteRead { text: note.to_string() };
        let mut wire = vec![];
        crate::wire::send_request(&mut wire, &c.args(), "").expect("too long for the socket");
        let (args, _) = crate::wire::read_request(&mut wire.as_slice()).unwrap();
        let args: Vec<&str> = args.iter().map(String::as_str).collect();
        assert_eq!(super::Cmd::parse(&args).unwrap(), c);
    }

    use super::*;

    const T: &str = "0123456789abcdef0123456789abcdef";

    #[test]
    fn arguments_round_trip() {
        for a in [
            "share|add|Family videos|anna=write|marc=read",
            "share|add|x|on=2|anna=read",
            "share|add|x",
            "share|rename|a b|c",
            "share|remove|x",
            "share|access|x|anna=none",
            "user|add|anna|Family videos=write",
            "user|add|anna",
            "user|remove|anna",
            "user|passwd|anna",
            "user|access|anna|Family videos=read|x=none",
            "admin|setup|robin",
            "admin|passwd",
            "name|nas",
            "look|sunset",
            "look|midnight",
            "network|auto",
            "network|fixed|192.168.1.20/24|192.168.1.1|-",
            "network|keep",
            "disks|scan",
            "disks|plan|safe|sda|sdb",
            "disks|plan|repair|sdb",
            "disks|plan|single|sda",
            "disks|adopt|1f0c6e0a:4b1d2c3e:9a8b7c6d:5e4f3a2b",
            "share|bin|x|on",
            "share|bin|x|off",
            "bin|prepare|x|Private/in",
            "bin|empty",
            "bin|empty|sure|17|x",
            "bin|empty|sure|17|x|Our photos",
            "share|empty-bin|x",
            "share|empty-bin|x|sure",
            "updates|undo",
            "usb|copy",
            "usb|stop",
            "usb|when|plugged",
            "usb|when|button",
            "signing|always",
            "signing|asked",
            "disks|speed|sda",
            "disks|check",
            "setup|finish",
            "updates|check",
            "updates|install",
            "power|restart",
            "power|off",
            "rescue-once",
            "vpn|key",
            "vpn|file",
            "vpn|next",
            "vpn|check",
            "vpn|forget",
            "vpn|way|vpn",
            "vpn|way|open|sure",
            "tailscale|on",
            "tailscale|off",
            "tailscale|login",
            "tailscale|out",
            "tailscale|server|-",
            "tailscale|server|https://head.example.org",
            "tailscale|server|http://192.168.1.5:8080",
        ] {
            let v: Vec<&str> = a.split('|').collect();
            assert_eq!(Cmd::parse(&v).unwrap().args(), v);
        }
        for word in ["ERASE", "ERASE MY FILES"] {
            let v = ["disks", "create", T, word];
            assert_eq!(Cmd::parse(&v).unwrap().args(), v);
        }
    }

    #[test]
    fn refused() {
        for a in [
            "", "share", "share|add", "share|add|../x", "share|add|x|anna", "share|add|x|anna=all",
            "share|add|x|anna=read|anna=write", "share|add|x|--root=read", "share|remove|x|y", "share|add|x|on=3",
            "share|rename|global|x", "user|add|root", "user|add|-a", "user|add|anna|secret", "user|add|anna|../x=read",
            "user|access|anna|x=read|X=write", "power", "power|off|now", "rescue-once|x",
            "--root|/tmp|share|remove|x", "admin|reset", "admin|code", "admin|setup", "admin|setup|root", "listen",
            "status|publish", "usb", "usb|plugged", "usb|stop|x", "usb|when", "usb|when|x", "usb|when|never", "usb|when|button|x", "look", "look|", "look|purple", "look|Sunset", "look|../admin", "look|sunset|midnight", "name|NAS", "name|a;b", "network|fixed|1.2.3.4/24|-|-", "network|fixed",
            "disks|plan|safe", "disks|plan|safe|sda|sda", "disks|plan|safe|sda|sdb|sdc", "disks|plan|x|sda",
            "disks|plan|safe|sda1", "disks|plan|safe|../sda", "disks|create", "disks|create|x|ERASE",
            "disks|plan|safe|sda", "disks|plan|single|sda|sdb", "disks|adopt", "disks|adopt|--erase", "disks|adopt|a b",
            "disks|adopt|../x", "share|bin|x", "share|bin|x|maybe", "share|empty-bin|x|yes", "bin|empty|yes", "bin|empty|sure", "bin|empty|sure|x", "bin|empty|sure|17", "bin|empty|sure|0|x", "bin|empty|sure|x|y", "bin|empty|sure|17|x|../y", "disks|speed|sda/../sdb", "smart|sda", "job|disks", "share|add|x\n[y]",
            "signing", "signing|", "signing|never", "signing|off", "signing|asked|x", "signing|Always",
            "vpn", "vpn|key|x", "vpn|file|x", "vpn|forget|x",
            "vpn|way", "vpn|way|open", "vpn|way|open|yes", "vpn|way|vpn|sure", "vpn|run", "vpn|file|/etc/passwd",
            "tailscale", "tailscale|", "tailscale|On", "tailscale|on|x", "tailscale|off|now", "tailscale|login|x", "tailscale|out|sure", "tailscale|run",
            "tailscale|enter", "tailscale|server", "tailscale|server|", "tailscale|server|-|x", "tailscale|server|head.example.org",
            "tailscale|server|http://head.example.org", "tailscale|server|https://a/b", "tailscale|server|https://a\non = yes",
        ] {
            let v: Vec<&str> = a.split('|').collect();
            assert!(Cmd::parse(&v).is_err(), "{a:?} must be refused");
        }
        assert!(Cmd::parse(&["disks", "create", T]).is_err());
        for word in ["erase", "ERASE MY", "ERASE  MY FILES", ""] {
            assert!(Cmd::parse(&["disks", "create", T, word]).unwrap_err().contains("ERASE"));
        }
        let many: Vec<String> = (0..33).map(|i| format!("u{i}=read")).collect();
        let mut v = vec!["share", "add", "x"];
        v.extend(many.iter().map(String::as_str));
        assert!(Cmd::parse(&v).is_err());
    }

    #[test]
    fn secrets() {
        assert_eq!(secret_lines("a\nb\n", 2).unwrap(), ["a", "b"]);
        assert_eq!(secret_lines("a b", 1).unwrap(), ["a b"]);
        assert!(secret_lines("", 0).unwrap().is_empty());
        assert!(secret_lines("a\nb\n", 1).is_err());
        assert!(secret_lines("a", 2).is_err());
        assert!(secret_lines("a", 0).is_err());
    }
}

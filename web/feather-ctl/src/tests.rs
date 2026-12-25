//! The helper on a made-up system in a temporary folder. Nothing here can reach a real disk: every
//! path is below that folder, and the programs that would erase something are small shell scripts.

use crate::env::Env;
use crate::ops::{self, run, CONF, USERS};
use feather_common::cmd::Cmd;
use feather_common::json::Json;
use feather_common::{password, Res};
use std::fs;
use std::path::PathBuf;

const MOUNTED: &str = "20 1 9:1 / /srv/data rw,noatime - ext4 /dev/md1 rw\n";

mod rules;

struct Tree(Env);

impl Drop for Tree {
    fn drop(&mut self) {
        let _ = fs::remove_dir_all(&self.0.root);
    }
}

impl Tree {
    fn new(name: &str) -> Tree {
        let root: PathBuf = std::env::temp_dir().join(format!("feather-{name}-{}", std::process::id()));
        let _ = fs::remove_dir_all(&root);
        for d in ["etc/ksmbd", "etc/feather", "run/feather", "srv/data", "usr/sbin", "sbin", "usr/lib/feather", "proc/self", "dev", "tmp"] {
            fs::create_dir_all(root.join(d)).unwrap();
        }
        let t = Tree(Env { root });
        t.put(CONF, "; made by hand\n[global]\n\tworkgroup = WORKGROUP\n");
        t.put(USERS, "anna:AAAA==\nmarc:BBBB==\n");
        let (uid, gid) = ids();
        t.put("/etc/passwd", &format!("root:x:0:0::/root:/bin/sh\nfeather-files:x:{uid}:{gid}::/:/bin/false\n"));
        t.put("/etc/group", &format!("root:x:0:\nfeather-files:x:{gid}:\n"));
        t.put("/etc/hostname", "feathernas\n");
        t.put("/proc/self/mountinfo", MOUNTED);
        t.put("/proc/uptime", "1000.5 900.1\n");
        t
    }

    fn put(&self, p: &str, text: &str) {
        let p = self.0.path(p);
        fs::create_dir_all(p.parent().unwrap()).unwrap();
        fs::write(p, text).unwrap();
    }

    fn run(&self, args: &str, stdin: &str) -> Res<String> {
        let v: Vec<&str> = args.split('|').collect();
        run(&self.0, &Cmd::parse(&v)?, stdin)
    }

    fn read(&self, p: &str) -> String {
        self.0.read(p).unwrap_or_default()
    }

    fn conf(&self) -> String {
        self.read(CONF)
    }

    fn json(&self, f: &str) -> Json {
        Json::parse(&self.read(&format!("/run/feather/{f}.json"))).unwrap()
    }

    #[cfg(unix)]
    fn tool(&self, p: &str, script: &str) {
        use std::os::unix::fs::PermissionsExt;
        self.put(p, &format!("#!/bin/sh\nR='{}'\n{script}\n", self.0.root.display()));
        fs::set_permissions(self.0.path(p), fs::Permissions::from_mode(0o755)).unwrap();
    }

    #[cfg(unix)]
    fn disk(&self, dev: &str, seq: u32) {
        self.put(&format!("/sys/block/{dev}/size"), "1953525168\n");
        self.put(&format!("/sys/block/{dev}/diskseq"), &format!("{seq}\n"));
    }

    fn calls(&self) -> Vec<String> {
        self.read("/calls").lines().map(str::to_string).collect()
    }
}

#[cfg(unix)]
fn ids() -> (u32, u32) {
    // SAFETY: no preconditions.
    unsafe { (libc::getuid(), libc::getgid()) }
}

#[cfg(not(unix))]
fn ids() -> (u32, u32) {
    (990, 991)
}

#[test]
fn share_life() {
    let t = Tree::new("share");
    t.run("share|add|Photos|anna=write|marc=read", "").unwrap();
    assert!(t.0.path("/srv/data/Photos").is_dir());
    assert!(t.conf().starts_with("; made by hand\n[global]\n"));
    assert!(t.conf().contains("\tvalid users = anna marc\n\twrite list = anna\n"));
    assert!(t.conf().contains("\tforce user = feather-files\n"));
    assert_eq!(t.json("state").get("shares").items()[0].get("access").get("marc").as_str(), Some("read"));

    t.put("/srv/data/Photos/a.jpg", "x");
    t.run("share|rename|Photos|Pictures", "").unwrap();
    assert!(t.run("share|add|Photos", "").unwrap_err().contains("Pictures"));
    t.run("share|access|Pictures|anna=none|marc=none", "").unwrap();
    assert!(t.conf().contains("valid users = .no-one"));
    t.run("share|remove|Pictures", "").unwrap();
    assert!(!t.conf().contains("Pictures"));
    assert!(t.0.has("/srv/data/Photos/a.jpg"), "removing a share must keep its files");
    // Shared again: same files, and the user is told
    assert!(t.run("share|add|Photos", "").unwrap().contains("already on the disk"));
    assert!(t.0.has("/srv/data/Photos/a.jpg"));
}

#[test]
fn refusals_change_nothing() {
    let t = Tree::new("refuse");
    let before = t.conf();
    assert!(t.run("share|add|Photos|ghost=read", "").is_err());
    assert!(t.run("share|remove|Photos", "").is_err());
    assert!(t.run("share|add|Photos", "unexpected stdin").is_err());
    assert!(t.run("share|add|Photos|on=2", "").unwrap_err().contains("not ready"));
    t.put("/srv/data/File", "x");
    assert!(t.run("share|add|File", "").is_err());
    t.put("/proc/self/mountinfo", "");
    assert!(t.run("share|add|Photos", "").unwrap_err().contains("not ready"));
    assert!(!t.0.has("/srv/data/Photos"));
    t.put("/etc/passwd", "root:x:0:0::/root:/bin/sh\n");
    assert!(t.run("share|add|Photos", "").unwrap_err().contains("not set up"));
    assert_eq!(t.conf(), before);

    t.put("/proc/self/mountinfo", MOUNTED);
    t.put(CONF, "[global]\nbroken line\n");
    assert!(t.run("share|remove|Photos", "").unwrap_err().contains("Line 2"));
    assert_eq!(t.json("state").get("bad_line").as_u64(), Some(2));
}

#[test]
fn bare_system() {
    let t = Tree::new("bare");
    assert!(t.run("user|add|tom", "12345678\n").unwrap_err().contains("not installed"));
    assert!(t.run("user|remove|anna", "").unwrap_err().contains("not installed"));
    assert_eq!(t.json("state").get("sharing").as_bool(), Some(false));
    assert!(t.run("rescue-once", "").unwrap_err().contains("cannot start"));
    assert!(t.run("updates|check", "").unwrap_err().contains("cannot update"));
    assert!(t.run("network|auto", "").unwrap_err().contains("cannot change"));
    assert!(t.run("disks|scan", "").unwrap_err().contains("cannot set up"));
    assert!(t.run("disks|check", "").unwrap_err().contains("no complete mirror"));
    assert!(t.run("usb|copy", "").unwrap_err().contains("cannot copy"));
    fs::remove_file(t.0.path(CONF)).unwrap();
    fs::remove_file(t.0.path(USERS)).unwrap();
    ops::publish(&t.0).unwrap();
    assert!(t.json("state").get("shares").items().is_empty());
}

#[test]
fn first_login() {
    let t = Tree::new("admin");
    let shown = ops::admin_code(&t.0).unwrap();
    let code = shown.rsplit(' ').next().unwrap().to_string();
    assert_eq!(code.len(), 19);
    assert_eq!(ops::admin_code(&t.0).unwrap(), shown, "the code must stay the same until it is used");
    assert_eq!(t.json("state").get("owner"), &Json::Null);
    let setup = "admin|setup|robin";
    assert!(t.run(setup, "aaaa-bbbb-cccc-dddd\nlong enough\n").is_err());
    assert!(t.run(setup, "button\nlong enough\n").is_err(), "nobody pressed the button");
    assert!(t.run(setup, &format!("{code}\nshort\n")).is_err());
    t.run(setup, &format!("{}\nlong enough\n", code.to_uppercase())).unwrap();
    assert!(!t.0.has("/etc/feather/setup-code"));
    assert_eq!(t.json("state").get("owner").as_str(), Some("robin"));
    assert!(t.run(setup, &format!("{code}\nlong enough\n")).is_err(), "only once");
    assert!(t.run("admin|passwd", "wrong\nanother long one\n").is_err());
    t.run("admin|passwd", "long enough\nanother long one\n").unwrap();
    let stored = t.read("/etc/feather/admin");
    let (name, hash) = stored.split_once(':').unwrap();
    assert_eq!((name, password::check("another long one", hash)), ("robin", Some(true)));
    assert!(ops::admin_code(&t.0).unwrap().contains("already has an owner"));
    #[cfg(unix)]
    {
        use std::os::unix::fs::PermissionsExt;
        let mode = fs::metadata(t.0.path("/etc/feather/admin")).unwrap().permissions().mode();
        assert_eq!(mode & 0o777, 0o640);
    }
}

#[test]
fn front_button() {
    let t = Tree::new("button");
    ops::button(&t.0).unwrap();
    t.put("/proc/uptime", "1301.0 1.0\n");
    assert!(t.run("admin|setup|robin", "button\nlong enough\n").is_err(), "too late");
    ops::button(&t.0).unwrap();
    t.put("/proc/uptime", "1400.0 1.0\n");
    t.run("admin|setup|robin", "button\nlong enough\n").unwrap();
    assert!(!t.0.has(ops::CLAIM));
    // From now on the button copies a USB stick
    assert!(ops::button(&t.0).unwrap_err().contains("cannot copy"));
    assert!(!t.0.has(ops::CLAIM));
}

#[test]
fn finishing_needs_login_and_disks() {
    let t = Tree::new("finish");
    assert!(t.run("setup|finish", "").unwrap_err().contains("login"));
    ops::button(&t.0).unwrap();
    t.run("admin|setup|robin", "button\nlong enough\n").unwrap();
    t.run("name|my-nas", "").unwrap();
    t.put("/proc/self/mountinfo", "");
    assert!(t.run("setup|finish", "").unwrap_err().contains("disks"));
    t.put("/proc/self/mountinfo", MOUNTED);
    t.run("setup|finish", "").unwrap();
    let s = t.json("state");
    assert_eq!((s.get("ready").as_bool(), s.get("name").as_str()), (Some(true), Some("my-nas")));
}

#[test]
fn recycle_bin() {
    let t = Tree::new("bin");
    t.run("share|add|A|anna=write", "").unwrap();
    assert!(t.run("share|bin|A|on", "").unwrap_err().contains("no recycle bin yet"));
    t.put("/etc/feather/feather.conf", "recycle_bin = yes\n");
    t.run("share|bin|A|on", "").unwrap();
    t.run("share|bin|A|on", "").unwrap();
    assert_eq!(t.json("state").get("shares").items()[0].get("bin").as_bool(), Some(true));
    t.put("/srv/data/A/keep.txt", "x");
    t.put("/srv/data/A/Recycle bin/sub/old.txt", "x");
    assert!(t.run("share|bin|A|off", "").unwrap_err().contains("Empty it"));
    ops::tidy_bins(&t.0);
    assert!(t.0.has("/srv/data/A/Recycle bin/sub/old.txt"), "not 30 days old yet");
    assert!(t.run("share|empty-bin|A", "").unwrap().contains("1 file deleted"));
    assert!(t.0.has("/srv/data/A/keep.txt") && !t.0.has("/srv/data/A/Recycle bin/sub"));
    t.run("share|bin|A|off", "").unwrap();
    assert!(!t.0.has("/srv/data/A/Recycle bin"));
    // A new folder starts with one, a folder that was already there does not
    t.run("share|add|New|anna=write", "").unwrap();
    assert!(t.0.has("/srv/data/New/Recycle bin"));
    t.put("/srv/data/Old/file.txt", "x");
    t.run("share|add|Old|anna=write", "").unwrap();
    assert!(!t.0.has("/srv/data/Old/Recycle bin"));
    // Never outside the shared folders
    t.put(CONF, "[global]\n[B]\npath = /srv/data/../../etc\n[C]\npath = /srv/data\n[D]\npath = /srv/database\n");
    for s in ["B", "C", "D"] {
        assert!(t.run(&format!("share|bin|{s}|on"), "").unwrap_err().contains("by hand"), "{s}");
    }
}

#[cfg(unix)]
mod with_programs {
    use super::*;
    use crate::disks;

    pub const FAKE_ADDUSER: &str = r#"
        mode=$1; db=$3; name=$6
        case $mode in
          -d) grep -v "^$name:" "$db" > "$db.n"; mv "$db.n" "$db"; exit 0;;
        esac
        stty -echo; printf 'New password: '; read -r a; printf '\nRetype password: '; read -r b
        [ "$a" = "$b" ] || exit 1
        grep -v "^$name:" "$db" > "$db.n"; echo "$name:$(printf %s "$a" | base64)" >> "$db.n"; mv "$db.n" "$db"
        echo "$@" >> $R/args"#;

    #[test]
    fn user_life() {
        let t = Tree::new("user");
        t.tool("/usr/sbin/ksmbd.adduser", FAKE_ADDUSER);
        t.put(CONF, "[global]\n[A]\npath = /srv/data/A\nvalid users = tom\nwrite list = tom\n[Open]\npath = /srv/data/Open\n");
        t.run("user|add|tom", "p\u{e4}ss w\"$rd;'\\1\n").unwrap();
        // Rules left over from an earlier person with this name are gone
        assert!(t.conf().contains("[A]\npath = /srv/data/A\n\tvalid users = .no-one\n"), "{}", t.conf());
        assert!(!t.conf().contains("tom"));
        // The others keep the access they had to a folder without rules, the new person starts with none
        assert!(t.conf().contains("[Open]\npath = /srv/data/Open\n\tread only = yes\n\tvalid users = anna marc\n"), "{}", t.conf());
        assert!(t.read(USERS).contains("tom:cMOkc3Mgdy"), "{:?}", t.read(USERS));
        assert!(!t.read("/args").contains("ss"), "the password must not be an argument");
        assert!(t.run("user|add|tom", "12345678\n").is_err());
        t.run("user|passwd|tom", "87654321\n").unwrap();
        assert!(t.read(USERS).contains("tom:ODc2NTQzMjE="));
        assert!(t.run("user|passwd|ghost", "87654321\n").is_err());
        t.run("user|access|tom|A=write|Open=read", "").unwrap();
        assert!(t.conf().contains("write list = tom"));
        t.run("user|remove|tom", "").unwrap();
        assert!(!t.conf().contains("tom") && !t.read(USERS).contains("tom"));
        assert_eq!(t.json("state").get("users").items().len(), 2);
        t.run("user|add|eva|A=write", "12345678\n").unwrap();
        assert!(t.conf().contains("write list = eva"));
        assert!(t.run("user|add|eli|Nope=write", "12345678\n").is_err());
        assert!(!t.read(USERS).contains("eli"));
    }

    #[test]
    fn owner_also_opens_folders() {
        let t = Tree::new("owner");
        t.tool("/usr/sbin/ksmbd.adduser", FAKE_ADDUSER);
        ops::button(&t.0).unwrap();
        t.run("admin|setup|robin", "button\n1234567890\n").unwrap();
        assert!(t.read(USERS).contains("robin:MTIzNDU2Nzg5MA=="));
        t.run("admin|passwd", "1234567890\n0987654321\n").unwrap();
        assert!(t.read(USERS).contains("robin:MDk4NzY1NDMyMQ=="));
        assert!(t.run("user|remove|robin", "").unwrap_err().contains("your own"));
        assert!(t.run("user|passwd|robin", "12345678\n").unwrap_err().contains("your own"));
    }

    #[test]
    fn adduser_that_fails() {
        let t = Tree::new("badtool");
        t.tool("/usr/sbin/ksmbd.adduser", "echo oops; exit 1");
        assert!(t.run("user|add|tom", "12345678\n").is_err());
        t.tool("/usr/sbin/ksmbd.adduser", "printf 'New password: '; read a; printf 'Retype password: '; read b; exit 0");
        assert!(t.run("user|add|tom", "12345678\n").unwrap_err().contains("did not save"));
    }

    #[test]
    fn power_and_rescue() {
        let t = Tree::new("power");
        t.tool("/sbin/reboot", "echo reboot >> $R/calls");
        t.tool("/sbin/poweroff", "echo poweroff >> $R/calls");
        t.tool("/usr/lib/feather/settings", "echo \"$@\" >> $R/calls");
        t.run("power|restart", "").unwrap();
        assert_eq!(t.calls(), ["save", "reboot", "save"], "settings are stored before the restart");
        t.tool("/usr/lib/feather/settings", "exit 0");
        t.run("power|off", "").unwrap();
        assert_eq!(t.calls().last().unwrap(), "poweroff");
        t.tool("/usr/lib/feather/rescue-once", "echo 'flag not written' >&2; exit 3");
        assert!(t.run("rescue-once", "").unwrap_err().contains("keeps running"));
        assert_eq!(t.calls().last().unwrap(), "poweroff", "no restart after a failed hook");
        assert!(!t.0.has("/run/feather/rescue"), "a failed hook leaves no mark");
        t.tool("/usr/lib/feather/rescue-once", "exit 0");
        t.run("rescue-once", "").unwrap();
        assert_eq!(t.calls().last().unwrap(), "reboot");
        assert!(t.0.has("/run/feather/rescue"), "the stop script must know");
        let n = t.calls().len();
        let held = t.0.try_lock("job").unwrap().unwrap();
        for c in ["power|off", "power|restart", "rescue-once", "updates|undo"] {
            assert!(t.run(c, "").unwrap_err().contains("busy"), "{c}");
        }
        assert_eq!(t.calls().len(), n);
        // Whoever has to wait hears for what
        t.tool("/usr/lib/feather/update", "exit 0");
        t.put("/run/feather/job.json", r#"{"name":"update-check","state":"run","text":"Looking for updates"}"#);
        for c in ["power|off", "updates|install"] {
            assert!(t.run(c, "").unwrap_err().contains("still busy: Looking for updates."), "{c}");
        }
        drop(held);
    }

    #[test]
    fn settings_are_stored() {
        let t = Tree::new("keep");
        t.tool("/usr/lib/feather/settings", "exit 1");
        assert!(t.run("share|add|A", "").unwrap().contains("may be lost"));
        t.put("/run/feather/settings", "nowhere\n");
        assert_eq!(t.run("share|add|B", "").unwrap(), "");
    }

    #[test]
    fn reload_only_when_running() {
        let t = Tree::new("reload");
        t.tool("/usr/sbin/ksmbd.control", "echo \"$@\" >> $R/calls");
        t.run("share|add|A", "").unwrap();
        assert!(t.calls().is_empty());
        t.put("/run/ksmbd.lock", "123\n");
        t.run("share|add|B", "").unwrap();
        assert_eq!(t.calls(), ["--reload"]);
        t.tool("/usr/sbin/ksmbd.control", "exit 1");
        assert!(t.run("share|remove|B", "").unwrap().contains("restart the NAS"));
    }

    /// A file server that writes down what happens to it. The kernel's part is a file: the last name stays in it
    fn serving(t: &Tree) {
        t.tool("/usr/sbin/ksmbd.adduser", FAKE_ADDUSER);
        t.tool("/usr/sbin/ksmbd.control", "echo reload >> $R/calls");
        t.tool("/usr/lib/feather/sharing", "echo knows >> $R/calls");
        t.tool("/usr/bin/sv", "echo \"$@\" >> $R/calls");
        t.put("/run/ksmbd.lock", "1");
        t.put(END, "");
        t.put(CONF, "[global]\n[A]\npath = /srv/data/A\nvalid users = anna marc\nwrite list = anna marc\n");
    }
    const END: &str = "/sys/class/ksmbd-control/end_sessions";

    /// What the command did: the calls, and who was disconnected last
    fn did(t: &Tree, args: &str, stdin: &str) -> (String, String) {
        let _ = fs::remove_file(t.0.path("/calls"));
        t.put(END, "");
        t.run(args, stdin).unwrap();
        (t.calls().join(" "), t.read(END))
    }

    #[test]
    fn only_those_who_lose_something_are_disconnected() {
        let t = Tree::new("lose");
        serving(&t);
        let is = |args: &str, stdin: &str, end: &str| {
            let (calls, who) = did(&t, args, stdin);
            assert_eq!(who, end, "{args}");
            assert!(!calls.contains("restart"), "{args}: {calls}");
            assert!(end.is_empty() || calls.ends_with("reload knows"), "{args}: signed in again with the old rights? {calls}");
        };
        is("share|rename|A|B", "", "");
        is("share|access|B|anna=write|marc=read", "", "marc");
        is("share|access|B|anna=write|marc=write", "", "");
        is("share|access|B|anna=write|marc=none", "", "marc");
        is("share|add|C|anna=read", "", "");
        is("share|remove|C", "", "anna");
        is("user|access|anna|B=read", "", "anna");
        is("user|passwd|marc", "12345678\n", "marc");
        is("user|add|tom|B=write", "12345678\n", "");
        is("user|remove|tom", "", "tom");
        // Nobody listens: nothing to end
        fs::remove_file(t.0.path("/run/ksmbd.lock")).unwrap();
        is("user|passwd|marc", "12345678\n", "");
    }

    /// The owner is one of the people. A new password of theirs counts for the folders as well, also after "admin reset"
    #[test]
    fn a_new_password_of_the_owner_counts_at_once() {
        let t = Tree::new("ownerpw");
        serving(&t);
        ops::button(&t.0).unwrap();
        assert_eq!(did(&t, "admin|setup|robin", "button\n1234567890\n").1, "robin");
        assert_eq!(did(&t, "admin|passwd", "1234567890\n0987654321\n").1, "robin");
        t.tool("/usr/lib/feather/settings", "exit 0");
        ops::admin_reset(&t.0).unwrap();
        ops::button(&t.0).unwrap();
        let (calls, who) = did(&t, "admin|setup|robin", "button\n1111111111\n");
        assert_eq!(who, "robin");
        assert!(calls.contains("reload knows") && !calls.contains("restart"), "{calls}");
    }

    #[test]
    fn nobody_waits_for_somebody_else() {
        use std::sync::atomic::{AtomicUsize, Ordering::SeqCst};
        let who: Vec<String> = ["anna", "marc", "tom"].map(String::from).into();
        let begun = AtomicUsize::new(0);
        // Each one ends only when all have begun
        let all_there = |_: &String| {
            begun.fetch_add(1, SeqCst);
            (0..500).any(|_| begun.load(SeqCst) == 3 || { std::thread::sleep(std::time::Duration::from_millis(10)); false })
        };
        assert!(ops::at_once(&who, all_there), "one after the other");
        let asked = AtomicUsize::new(0);
        assert!(!ops::at_once(&who, |n| { asked.fetch_add(1, SeqCst); n != "anna" }));
        assert_eq!(asked.load(SeqCst), 3, "a failure of the first keeps the others connected");
        assert!(ops::at_once(&[], |_| false));
    }

    #[test]
    fn a_failed_change_is_not_called_saved() {
        let (yes, no) = (|| Ok("said".to_string()), || Err("The change has failed.".into()));
        let ended = || Err("The change is saved, but marc may still be connected.".into());
        assert_eq!(ops::both(yes(), Ok(())).unwrap(), "said");
        assert!(ops::both(yes(), ended()).unwrap_err().contains("is saved"));
        assert!(ops::both(no(), ended()).unwrap_err().contains("has failed"));
        assert!(ops::both(no(), Ok(())).unwrap_err().contains("has failed"));
    }

    #[test]
    fn in_doubt_the_file_server_starts_again() {
        let t = Tree::new("doubt");
        serving(&t);
        let restarted = |why: &str| {
            let (calls, _) = did(&t, "user|passwd|marc", "12345678\n");
            assert!(calls.contains("restart ksmbd"), "{why}: {calls}");
        };
        t.tool("/usr/lib/feather/sharing", "exit 1");
        restarted("it does not say that it knows the new accounts");
        fs::remove_file(t.0.path("/usr/lib/feather/sharing")).unwrap();
        restarted("nobody can ask it");
        t.tool("/usr/lib/feather/sharing", "exit 0");
        t.tool("/usr/sbin/ksmbd.control", "exit 1");
        restarted("it was not told");
        t.tool("/usr/sbin/ksmbd.control", "exit 0");
        assert!(!did(&t, "user|passwd|marc", "12345678\n").0.contains("restart"));
        // Another kernel, or a session that does not end
        fs::remove_file(t.0.path(END)).unwrap();
        let _ = fs::remove_file(t.0.path("/calls"));
        t.run("user|passwd|marc", "12345678\n").unwrap();
        assert_eq!(t.calls(), ["-w 45 restart ksmbd"]);
        fs::create_dir(t.0.path(END)).unwrap();
        t.run("share|access|A|anna=write", "").unwrap();
        assert_eq!(t.calls(), ["-w 45 restart ksmbd", "-w 45 restart ksmbd"]);
        t.tool("/usr/bin/sv", "exit 1");
        let e = t.run("user|passwd|marc", "12345678\n").unwrap_err();
        assert!(e.contains("saved") && e.contains("marc may still be connected"), "{e}");
    }

    #[test]
    fn a_link_is_not_a_folder() {
        let t = Tree::new("link");
        std::os::unix::fs::symlink("/etc", t.0.path("/srv/data/Evil")).unwrap();
        assert!(t.run("share|add|Evil", "").is_err());
        assert!(!t.conf().contains("Evil"));
    }

    #[test]
    fn name_and_address() {
        let t = Tree::new("net");
        t.tool("/usr/lib/feather/network", "echo network $1 >> $R/calls");
        t.tool("/usr/lib/feather/name", "echo name $1 $(cat $R/etc/hostname) >> $R/calls");
        let fixed = "network|fixed|192.168.1.20/24|192.168.1.1|-";
        t.run(fixed, "").unwrap();
        t.run("name|my-nas", "").unwrap();
        assert!(t.calls().is_empty(), "during setup, both change only at the end");
        ops::button(&t.0).unwrap();
        t.run("admin|setup|robin", "button\n1234567890\n").unwrap();
        t.run("setup|finish", "").unwrap();
        assert_eq!(t.calls(), ["name apply my-nas", "network apply"]);
        assert_eq!(t.json("state").get("network").items()[0].as_str(), Some("192.168.1.20/24"));

        t.tool("/usr/lib/feather/settings", "echo settings $1 >> $R/calls");
        t.put("/run/feather/network.good", "");
        t.run("share|add|A", "").unwrap();
        assert!(!t.calls().contains(&"settings save".into()), "nothing is stored during the trial");
        t.run("network|keep", "").unwrap();
        assert_eq!(t.calls().last().unwrap(), "network confirm");
        t.run("name|other", "").unwrap();
        assert_eq!(t.calls().last().unwrap(), "name apply other");
    }

    #[test]
    fn looks() {
        use feather_common::settings::LOOK;
        let t = Tree::new("looks");
        t.tool("/usr/lib/feather/settings", "echo settings $1 >> $R/calls");
        let shown = || t.json("state").get("look").as_str().map(str::to_string);
        // A NAS that was set up before there were looks
        ops::publish(&t.0).unwrap();
        assert_eq!(shown().as_deref(), Some(LOOK));
        t.run("look|midnight", "").unwrap();
        assert_eq!((t.read("/etc/feather/look").as_str(), shown().as_deref()), ("midnight\n", Some("midnight")));
        assert_eq!(t.calls(), ["settings save"]);
        assert!(t.run("look|purple", "").is_err() && t.run("look|", "").is_err());
        assert_eq!((t.read("/etc/feather/look").as_str(), t.calls().len()), ("midnight\n", 1), "a wrong one changes nothing");
        // From another version, or damaged
        t.put("/etc/feather/look", "aurora\n");
        ops::publish(&t.0).unwrap();
        assert_eq!(shown().as_deref(), Some(LOOK));
    }

    #[test]
    fn updates() {
        let t = Tree::new("updates");
        t.tool("/sbin/reboot", "echo reboot >> $R/calls");
        t.tool("/usr/lib/feather/update", "echo '{\"online\":false}'");
        assert!(t.run("updates|check", "").unwrap_err().contains("internet"));
        assert_eq!(t.json("job").get("state").as_str(), Some("failed"));
        t.tool("/usr/lib/feather/update", "case $1 in check) echo '{\"online\":true,\"version\":\"2027.01.03\",\"notes\":\"New kernel\"}';; *) exit 1;; esac");
        t.run("updates|check", "").unwrap();
        assert!(t.run("updates|install", "").unwrap_err().contains("keeps its current version"));
        assert!(t.run("updates|undo", "").unwrap_err().contains("no earlier version"));
        assert!(t.calls().is_empty());
        t.tool("/usr/lib/feather/update", "echo The signature is wrong. >&2; exit 1");
        assert_eq!(t.run("updates|install", "").unwrap_err(), "The signature is wrong.");
        t.tool("/usr/lib/feather/update", "echo '{\"state\":\"rolled-back\",\"other\":\"2026.11.30\"}'");
        ops::read_versions(&t.0);
        ops::publish(&t.0).unwrap();
        assert_eq!(t.json("state").get("update_state").as_str(), Some("rolled-back"));
        // The name of a release, empty for a test version
        assert_eq!((t.json("state").get("version"), t.json("state").get("release").as_str()), (&Json::Null, Some("")));
        t.put("/etc/feather-release", "VERSION=2026.12.24.7\nBUILT=1798110000\n");
        ops::publish(&t.0).unwrap();
        assert_eq!((t.json("state").get("version").as_str(), t.json("state").get("release").as_str()), (Some("2026.12.24.7"), Some("")));
        t.put("/etc/feather-release", "VERSION=2026.12.24.7\nRELEASE=v0.9.0\nBUILT=1798110000\n");
        ops::publish(&t.0).unwrap();
        assert_eq!(t.json("state").get("release").as_str(), Some("v0.9.0"));
        t.run("updates|install", "").unwrap();
        assert_eq!(t.calls(), ["reboot"]);
    }

    const DISKS: &str = r#"case $1 in
        list) echo '{"data":"'$(cat $R/data)'","mode":"'$(cat $R/mode)'","modes":["mirror","stripe","single"],"looking":'$(cat $R/looking)',"disks":[
            {"name":"sda","model":"ST1000VX000","serial":"'$(cat $R/serial)'","bytes":1,"state":"foreign","detail":"QNAP mirror"},
            {"name":"sdb","model":"ST1000VX000","serial":"S2","bytes":1,"state":"'$(cat $R/sdb)'","detail":""}]}';;
        status) cat $R/status 2> /dev/null;;
        *) echo "$@" >> $R/calls;;
        esac"#;

    fn with_disks(name: &str) -> Tree {
        let t = Tree::new(name);
        t.disk("sda", 1);
        t.disk("sdb", 2);
        t.put("/data", "none");
        t.put("/mode", "");
        t.put("/serial", "S1");
        t.put("/sdb", "blank");
        t.put("/looking", "false");
        t.tool("/usr/lib/feather/disks", DISKS);
        t
    }

    #[test]
    fn a_disk_may_still_be_starting() {
        let t = with_disks("looking");
        let published = |t: &Tree| {
            t.run("disks|scan", "").unwrap();
            Json::parse(&t.read("/run/feather/disks.json")).unwrap().get("looking").as_bool()
        };
        t.put("/looking", "true");
        assert_eq!(published(&t), Some(true), "the page can say so");
        assert!(t.run("disks|plan|single|sda", "").unwrap_err().contains("still be starting"));
        assert!(t.run("disks|plan|safe|sda|sdb", "").is_ok(), "both are there");
        t.put("/looking", "false");
        assert_eq!(published(&t), Some(false));
        let k = token(&t, "disks|plan|single|sda");
        t.put("/looking", "true");
        assert!(t.run(&format!("disks|create|{k}|ERASE"), "\n").is_err(), "also at the last moment");
        assert!(t.calls().is_empty());
    }

    #[test]
    fn what_the_comparison_has_evened_out() {
        let t = with_disks("evened");
        let published = |t: &Tree| {
            t.run("disks|scan", "").unwrap();
            let j = Json::parse(&t.read("/run/feather/disks.json")).unwrap();
            (j.get("evened").as_u64(), j.get("evened_time").as_u64())
        };
        t.put("/status", r#"{"state":"ok","mode":"mirror","evened":19,"evened_time":1798930800}"#);
        assert_eq!(published(&t), (Some(0), Some(0)), "there is no mirror");
        t.put("/mode", "mirror");
        assert_eq!(published(&t), (Some(19), Some(1_798_930_800)));
        t.put("/status", r#"{"state":"ok","mode":"mirror"}"#);
        assert_eq!(published(&t), (Some(0), Some(0)), "an older system does not say it");
    }

    fn token(t: &Tree, plan: &str) -> String {
        Json::parse(&t.run(plan, "").unwrap()).unwrap().get("token").as_str().unwrap().to_string()
    }

    #[test]
    fn erase_only_what_was_shown() {
        let t = with_disks("plan");
        let plan = "disks|plan|safe|sda|sdb";
        let shown = Json::parse(&t.run(plan, "").unwrap()).unwrap();
        assert_eq!(shown.get("disks").items()[0].get("detail").as_str(), Some("QNAP mirror"));
        let create = |t: &Tree, token: &str| t.run(&format!("disks|create|{token}|ERASE"), "\n");

        assert!(create(&t, &"0".repeat(32)).unwrap_err().contains("Look at the list"));
        let k = token(&t, plan);
        assert!(t.run(&format!("disks|create|{k}|yes"), "\n").unwrap_err().contains("ERASE"));
        t.put("/serial", "OTHER");
        assert!(create(&t, &k).unwrap_err().contains("Nothing was erased"));
        t.put("/serial", "S1");
        assert!(create(&t, &k).is_err(), "a token works once");
        let k = token(&t, plan);
        t.disk("sdb", 3);
        assert!(create(&t, &k).unwrap_err().contains("changed"), "unplugged and plugged in again");
        let k = token(&t, plan);
        t.put("/proc/uptime", "2000.0 1.0\n");
        assert!(create(&t, &k).is_err(), "too old");
        assert!(t.calls().is_empty(), "nothing was erased so far: {:?}", t.calls());

        let k = token(&t, plan);
        create(&t, &k).unwrap();
        assert_eq!(t.calls(), ["setup mirror sda sdb"]);
        let k = token(&t, "disks|plan|big|sdb|sda");
        create(&t, &k).unwrap();
        let k = token(&t, "disks|plan|single|sdb");
        create(&t, &k).unwrap();
        assert_eq!(t.calls()[1..], ["setup stripe sdb sda", "setup single sdb"]);
    }

    #[test]
    fn erase_refusals() {
        let t = with_disks("erase");
        assert!(t.run("disks|plan|separate|sda|sdb", "").unwrap_err().contains("yet"));
        assert!(t.run("disks|plan|repair|sdb", "").unwrap_err().contains("complete"));
        assert!(t.run("disks|plan|safe|sda|sdc", "").unwrap_err().contains("gone"));
        t.put("/data", "ok");
        assert!(t.run("disks|plan|safe|sda|sdb", "").unwrap_err().contains("already set up"));
        t.put("/data", "none");
        assert!(t.run("disks|plan|safe|sda|sdb", "").is_ok(), "not our board, so all disks are inside");
        t.put("/sys/class/scsi_host/host2/proc_name", "sata_mv\n");
        fs::remove_dir_all(t.0.path("/sys/block/sda")).unwrap();
        let near = "devices/platform/f1080000.sata/ata3/host2/target2:0:0/2:0:0:0/block/sda";
        t.put(&format!("/sys/{near}/size"), "1953525168\n");
        std::os::unix::fs::symlink(format!("../{near}"), t.0.path("/sys/block/sda")).unwrap();
        assert!(t.run("disks|plan|single|sda", "").is_ok());
        // sdb hangs on another controller: eSATA
        fs::remove_dir_all(t.0.path("/sys/block/sdb")).unwrap();
        let far = "devices/pci0/ata9/host9/block/sdb";
        t.put(&format!("/sys/{far}/size"), "1953525168\n");
        std::os::unix::fs::symlink(format!("../{far}"), t.0.path("/sys/block/sdb")).unwrap();
        assert!(t.run("disks|plan|safe|sda|sdb", "").unwrap_err().contains("inside the NAS"));
        assert!(t.calls().is_empty());
    }

    #[test]
    fn after_setup_the_password_is_needed() {
        let t = with_disks("repair");
        ops::button(&t.0).unwrap();
        t.run("admin|setup|robin", "button\n1234567890\n").unwrap();
        t.run("setup|finish", "").unwrap();
        t.put("/data", "degraded");
        let k = token(&t, "disks|plan|repair|sdb");
        assert!(t.run(&format!("disks|create|{k}|ERASE"), "\n").unwrap_err().contains("password"));
        assert!(t.run(&format!("disks|create|{k}|ERASE"), "wrong pass\n").unwrap_err().contains("password"));
        t.run(&format!("disks|create|{k}|ERASE"), "1234567890\n").unwrap();
        assert_eq!(t.calls(), ["replace sdb"]);
        t.put("/data", "ok");
        assert!(t.run("disks|plan|repair|sdb", "").unwrap_err().contains("complete"));
        t.put("/mode", "single");
        token(&t, "disks|plan|repair|sdb");
        t.put("/sdb", "member");
        assert!(t.run("disks|plan|repair|sdb", "").unwrap_err().contains("in use"));
    }

    #[test]
    fn failed_setup_and_adopt() {
        let t = with_disks("adopt");
        let k = token(&t, "disks|plan|safe|sda|sdb");
        t.put("/proc/self/mountinfo", "");
        assert!(t.run(&format!("disks|create|{k}|ERASE"), "\n").unwrap_err().contains("do not open"));
        assert_eq!(t.json("job").get("state").as_str(), Some("failed"));
        assert!(t.run("disks|adopt|12ab:34cd", "").unwrap_err().contains("not there"));
        t.tool("/usr/lib/feather/disks", "case $1 in list) echo '{\"data\":\"none\",\"disks\":[{\"name\":\"sda\",\"state\":\"feather\",\"detail\":\"12ab:34cd\"}]}';; *) echo \"$@\" >> $R/calls;; esac");
        t.put("/proc/self/mountinfo", MOUNTED);
        t.run("disks|adopt|12ab:34cd", "").unwrap();
        assert_eq!(t.calls().last().unwrap(), "adopt 12ab:34cd");
    }

    #[test]
    fn notes_and_retry() {
        let t = Tree::new("notes");
        t.tool("/usr/lib/feather/settings", "echo settings $1 >> $R/calls");
        t.tool("/usr/lib/feather/disks", "case $1 in retry) echo retry >> $R/calls; [ ! -e $R/bad ] || { echo 'Disk 2 could not be taken back. Replace it.' >&2; exit 1; } ;; esac");
        t.put("/etc/feather/notes/repaired", "Files may be missing.\n");
        t.put("/run/feather/notes/last-end", "The NAS restarted by itself.\n");
        t.run("note|read|Something else", "").unwrap();
        assert!(t.0.has("/run/feather/notes/last-end") && t.0.has("/etc/feather/notes/repaired"));
        t.run("note|read|The NAS restarted by itself.", "").unwrap();
        assert!(!t.0.has("/run/feather/notes/last-end") && t.0.has("/etc/feather/notes/repaired"));
        t.run("note|read|Files may be missing.", "").unwrap();
        assert!(!t.0.has("/etc/feather/notes/repaired"));
        assert_eq!(t.calls().last().unwrap(), "settings save");
        assert!(t.run("note|read|../../x\ny", "").is_err());
        t.run("disks|retry", "").unwrap();
        assert!(t.calls().contains(&"retry".to_string()));
        t.put("/bad", "");
        assert_eq!(t.run("disks|retry", "").unwrap_err(), "Disk 2 could not be taken back. Replace it.");
    }

    #[test]
    fn mirror_check() {
        let t = Tree::new("check");
        for (f, v) in [("array_state", "active"), ("level", "raid1"), ("raid_disks", "2"), ("sync_action", "idle"), ("degraded", "1")] {
            t.put(&format!("/sys/block/md1/md/{f}"), &format!("{v}\n"));
        }
        assert!(t.run("disks|check", "").is_err(), "not while a disk is missing");
        t.put("/sys/block/md1/md/degraded", "0\n");
        t.run("disks|check", "").unwrap();
        assert_eq!(t.read("/sys/block/md1/md/sync_action"), "check\n");
        assert!(t.json("check").get("at").as_u64().is_some());
        assert!(!disks::awake(&t.0));
        t.put("/run/feather/board.json", "{\"disks\":{\"sda\":\"awake\",\"sdb\":\"asleep\"}}");
        assert!(!disks::awake(&t.0));
        t.put("/run/feather/board.json", "{\"disks\":{\"sda\":\"awake\"}}");
        assert!(disks::awake(&t.0));
    }

    #[test]
    fn speed_of_a_fake_disk() {
        let t = Tree::new("speed");
        t.disk("sda", 5);
        // The fake disk is smaller than /sys says, so two of the three places read nothing
        t.put("/dev/sda", &"x".repeat(4 << 20));
        t.run("disks|speed|sda", "").unwrap();
        let j = t.json("job");
        assert_eq!(j.get("state").as_str(), Some("done"));
        assert_eq!(j.get("result").get("seq").as_str(), Some("5"));
        assert!(t.run("disks|speed|sdb", "").is_err());
    }

    #[test]
    fn usb_by_itself() {
        let t = Tree::new("plugged");
        t.tool("/usr/lib/feather/settings", "echo $1 >> $R/calls");
        t.tool("/usr/lib/feather/usb-copy", r#"echo "copy $1" >> $R/calls; [ ! -e $R/answer ] || cp $R/answer $R/run/feather/usb.json; [ ! -e $R/bad ]"#);
        let copies = || t.calls().iter().filter(|c| c.starts_with("copy")).count();
        // Not without an owner, not before the end of the setup
        ops::plugged(&t.0).unwrap();
        ops::button(&t.0).unwrap();
        t.tool("/usr/sbin/ksmbd.adduser", FAKE_ADDUSER);
        t.run("admin|setup|robin", "button\n1234567890\n").unwrap();
        ops::plugged(&t.0).unwrap();
        assert_eq!(copies(), 0);
        t.run("setup|finish", "").unwrap();
        assert_eq!(t.json("state").get("usb").as_str(), Some("plugged"));
        let last = || t.0.read("/run/feather/usb-last.json").and_then(|j| Json::parse(&j)).map(|j| (j.get("ok").as_bool(), j.get("text").as_str().unwrap().to_string()));
        // Somebody else was quicker: not a word
        fs::remove_file(t.0.path("/calls")).unwrap();
        ops::plugged(&t.0).unwrap();
        assert_eq!((t.calls(), last()), (vec!["copy new".to_string(), "save".into()], None), "the new folder must survive a restart");
        assert!(t.json("state").get("shares").items().iter().any(|s| s.get("name").as_str() == Some("USB copies")), "the page must know the folder");
        let answer = |state: &str, n: [u32; 4], message: &str| {
            let [new, changed, same, failed] = n;
            t.put("/answer", &format!(r#"{{"state":"{state}","stick":"KINGSTON","files":{new},"changed":{changed},"same":{same},"skipped":0,"failed":{failed},"bytes":1,"total":1,"message":"{message}"}}"#));
        };
        let good = |s: &str| Some((Some(true), s.to_string()));
        for (n, text) in [([12, 3, 7, 0], "Copied from KINGSTON: 12 files new, 3 changed."), ([1, 0, 7, 0], "Copied from KINGSTON: 1 file new."), ([0, 2, 0, 0], "Copied from KINGSTON: 2 files changed.")] {
            answer("done", n, "");
            assert_eq!(ops::plugged(&t.0).unwrap(), format!("{text} You can take it out."));
            assert_eq!(last(), good(text));
        }
        // Nothing new: only whoever has pressed the button hears it
        answer("done", [0, 0, 7, 0], "");
        assert_eq!((ops::plugged(&t.0).unwrap().as_str(), last()), ("", good("Nothing new on KINGSTON.")));
        assert!(ops::button(&t.0).unwrap().starts_with("Nothing new on KINGSTON."));
        assert_eq!(t.calls().last().map(String::as_str), Some("save"));
        // Some files could not be read, or all of it went wrong
        t.put("/bad", "");
        answer("doubt", [5, 0, 0, 1], "Could not be copied: a.jpg. Do not empty the stick yet.");
        let text = "Copied from KINGSTON: 5 files new. Could not be copied: a.jpg. Do not empty the stick yet.";
        assert_eq!((ops::plugged(&t.0).unwrap_err().as_ref(), last()), (text, Some((Some(false), text.into()))));
        answer("doubt", [0, 0, 9, 0], "KINGSTON was not removed safely.");
        assert_eq!(ops::plugged(&t.0).unwrap_err(), "KINGSTON was not removed safely.");
        answer("failed", [5, 0, 0, 0], "The stick was pulled out too early.");
        assert_eq!(ops::plugged(&t.0).unwrap_err(), "The stick was pulled out too early.");
        // Killed in the middle
        answer("copying", [5, 0, 0, 0], "");
        assert!(ops::plugged(&t.0).unwrap_err().contains("could not be copied"));
        // Only the button
        let was = copies();
        for when in ["button"] {
            t.run(&format!("usb|when|{when}"), "").unwrap();
            assert_eq!(t.json("state").get("usb").as_str(), Some(when));
            ops::plugged(&t.0).unwrap();
        }
        assert_eq!(copies(), was);
        let _ = ops::button(&t.0);
        assert_eq!(copies(), was + 1);
    }

    #[test]
    fn usb_never_says_done_without_reason() {
        let t = Tree::new("doubt");
        t.tool("/usr/lib/feather/usb-copy", "cp $R/answer $R/run/feather/usb.json");
        t.tool("/usr/sbin/ksmbd.adduser", FAKE_ADDUSER);
        ops::button(&t.0).unwrap();
        t.run("admin|setup|robin", "button\n1234567890\n").unwrap();
        // Whatever the script returns: only this one word is good
        for state in ["doubt", "failed", "copying", "counting", "", "something new"] {
            t.put("/answer", &format!(r#"{{"state":"{state}","stick":"K","files":5,"changed":0,"same":0,"skipped":0,"failed":0,"message":""}}"#));
            let said = ops::button(&t.0).unwrap_err();
            assert!(!said.contains("take it out") && t.json("usb-last").get("ok").as_bool() == Some(false), "{state}: {said}");
        }
        for (n, text) in [(1, "Copied from K: 5 files new. One link was left out."), (3, "Copied from K: 5 files new. 3 links were left out.")] {
            t.put("/answer", &format!(r#"{{"state":"done","stick":"K","files":5,"changed":0,"same":0,"skipped":{n},"failed":0,"message":""}}"#));
            assert_eq!(ops::button(&t.0).unwrap(), format!("{text} You can take it out."));
        }
    }

    #[test]
    fn usb_stick() {
        let t = Tree::new("stick");
        ops::button(&t.0).unwrap();
        t.tool("/usr/sbin/ksmbd.adduser", FAKE_ADDUSER);
        t.run("admin|setup|robin", "button\n1234567890\n").unwrap();
        assert!(ops::button(&t.0).unwrap_err().contains("cannot copy"));
        let status = |s: &str| format!("echo '{{\"state\":\"{s}\",\"files\":12,\"skipped\":0,\"bytes\":5000,\"total\":9000,\"message\":\"\"}}' > $R/run/feather/usb.json");
        t.tool("/usr/lib/feather/usb-copy", "echo There is no USB stick. >&2; exit 1");
        assert_eq!(ops::button(&t.0).unwrap_err(), "There is no USB stick.");
        t.tool("/usr/lib/feather/usb-copy", &format!("{}; sleep 1; {}", status("copying"), status("done")));
        let said = ops::button(&t.0).unwrap();
        assert!(said.contains("12 files new") && said.contains("take it out"), "{said}");
        // Only the owner can open the copies
        assert!(t.conf().contains("[USB copies]\n\tpath = /srv/data/USB copies\n\tread only = yes\n\tvalid users = robin\n\twrite list = robin\n"), "{}", t.conf());
        ops::button(&t.0).unwrap();
        assert_eq!(t.conf().matches("[USB copies]").count(), 1);
        // After the copy it looks at everything once more, and nobody knows how long that takes
        t.tool("/usr/lib/feather/usb-copy", &format!("{}; sleep 1; cp $R/run/feather/job.json $R/job1; {}; sleep 2; cp $R/run/feather/job.json $R/job2; {}", status("copying"), status("checking"), status("done")));
        ops::button(&t.0).unwrap();
        let job = |n: u32| Json::parse(&t.read(&format!("/job{n}"))).unwrap();
        assert_eq!(job(1).get("percent").as_u64(), Some(50));
        assert_eq!((job(2).get("percent"), job(2).get("text").as_str()), (&Json::Null, Some("Checking that everything on the USB stick was copied")));
        // The folder may get another name, the copies still belong into it
        t.run("share|rename|USB copies|Sticks", "").unwrap();
        ops::button(&t.0).unwrap();
        assert_eq!(t.conf().matches("path = /srv/data/USB copies\n").count(), 1);
    }

    /// Without the folder there is no copy. That must not end in silence, and not in a try every ten seconds either
    #[test]
    fn usb_without_a_folder() {
        let t = Tree::new("nofolder");
        t.tool("/usr/sbin/ksmbd.adduser", FAKE_ADDUSER);
        t.tool("/usr/lib/feather/usb-copy", "echo \"copy $1\" >> $R/calls");
        ops::button(&t.0).unwrap();
        t.run("admin|setup|robin", "button\n1234567890\n").unwrap();
        t.run("setup|finish", "").unwrap();
        t.run("share|add|usb copies", "").unwrap();
        for alone in [true, false] {
            let _ = fs::remove_file(t.0.path("/calls"));
            let _ = fs::remove_file(t.0.path("/run/feather/usb-last.json"));
            let said = if alone { ops::plugged(&t.0) } else { ops::button(&t.0) }.unwrap_err();
            assert!(said.contains("There is already a folder with that name.") && said.ends_with("Do not empty the stick yet."), "{said}");
            let last = t.json("usb-last");
            assert_eq!((last.get("ok").as_bool(), last.get("text").as_str()), (Some(false), Some(&*said)));
            assert_eq!(t.calls().iter().filter(|c| c.starts_with("copy")).collect::<Vec<_>>(), ["copy refused"]);
        }
    }

    /// A web server that was taken over could otherwise change the update after its signature was checked
    #[test]
    fn nobody_else_can_touch_a_download() {
        let t = Tree::new("download");
        t.tool("/sbin/reboot", "exit 0");
        // The web server's account has made the files first, so they would stay its own
        t.put("/tmp/update.img", "planted");
        t.put("/tmp/update.payload", "planted");
        fs::hard_link(t.0.path("/tmp/update.img"), t.0.path("/still-open")).unwrap();
        t.tool("/usr/lib/feather/update", "stat -c '%a %s' $R/tmp/update.img $R/tmp/update.payload > $R/calls; echo signed > $R/tmp/update.img");
        t.run("updates|install", "").unwrap();
        assert_eq!(t.calls(), ["600 0", "600 0"]);
        assert_eq!(t.read("/still-open"), "planted", "the download must be a new file");
        assert!(!t.0.has("/tmp/update.img") && !t.0.has("/tmp/update.payload"));
    }

    #[test]
    fn an_untested_address_is_never_stored() {
        let t = Tree::new("trial");
        t.tool("/usr/lib/feather/settings", "cat $R/etc/feather/network >> $R/calls");
        t.tool("/usr/lib/feather/network", "[ $1 != apply ] || touch $R/run/feather/network.good");
        t.put("/etc/feather/network", "mode = auto\n");
        t.run("network|fixed|192.168.1.20/24|-|-", "").unwrap();
        t.run("share|add|A", "").unwrap();
        assert!(!t.calls().contains(&"mode = fixed".into()), "during setup: {:?}", t.calls());
        assert_eq!(t.json("state").get("network").items()[0].as_str(), Some("192.168.1.20/24"), "but the page shows it");
        t.put("/etc/feather/setup-done", "");
        t.run("network|fixed|192.168.1.21/24|-|-", "").unwrap();
        assert!(!t.calls().contains(&"mode = fixed".into()), "after setup: {:?}", t.calls());
        assert!(t.read("/etc/feather/network").contains("192.168.1.21"));
    }

    #[test]
    fn an_automatic_address_needs_no_visitor() {
        let t = Tree::new("auto");
        t.tool("/usr/lib/feather/network", "echo network $1 >> $R/calls");
        t.put("/etc/feather/network", "mode = fixed\naddress = 192.168.1.20/24\n");
        t.put("/etc/feather/setup-done", "");
        t.run("network|auto", "").unwrap();
        assert_eq!(t.calls(), ["network apply", "network confirm"]);
        t.run("network|auto", "").unwrap();
        assert_eq!(t.calls().len(), 2, "nothing to change");
        // Chosen, but the NAS went off before it was tried
        t.put("/etc/feather/network.wanted", "mode = fixed\naddress = 192.168.1.9/24\n");
        ops::forget_wanted(&t.0);
        ops::publish(&t.0).unwrap();
        assert_eq!(t.json("state").get("network"), &Json::Null);
    }

    #[test]
    fn a_program_that_leaves_something_running() {
        let t = Tree::new("daemon");
        t.tool("/usr/lib/feather/disks", "echo started; sleep 8 & exit 0");
        let start = std::time::Instant::now();
        let r = t.0.run("disks", &["list"], std::time::Duration::from_secs(20)).unwrap();
        assert!(r.ok() && r.out == "started\n", "{:?}", r.out);
        assert!(start.elapsed().as_secs() < 6, "waited {:?}", start.elapsed());
    }

    #[test]
    fn the_password_is_never_echoed() {
        let t = Tree::new("echo");
        t.tool("/usr/sbin/ksmbd.adduser", "stty -a > $R/tty; exit 1");
        assert!(t.run("user|add|tom", "12345678\n").is_err());
        assert!(t.read("/tty").contains("-echo "), "{}", t.read("/tty"));
    }

    #[test]
    fn a_strange_bin() {
        let t = Tree::new("strange");
        t.run("share|add|A", "").unwrap();
        let bin = t.0.path("/srv/data/A/Recycle bin");
        t.put("/outside/keep.txt", "x");
        t.put("/srv/data/A/Recycle bin/z/last.txt", "x");
        std::os::unix::fs::symlink(t.0.path("/outside"), bin.join("link")).unwrap();
        // More folders in folders than we follow
        let mut deep = bin.join("deep");
        deep.extend(["d"; 200]);
        fs::create_dir_all(&deep).unwrap();
        let said = t.run("share|empty-bin|A", "").unwrap();
        assert!(said.contains("2 files") && said.contains("could not"), "{said}");
        assert!(!bin.join("z").exists() && !bin.join("link").exists());
        assert!(t.0.has("/outside/keep.txt"));
    }

    #[test]
    fn a_folder_that_was_moved_into_the_bin_waits_too() {
        let t = Tree::new("moved");
        for f in ["/bin/old.txt", "/bin/kept/old.txt", "/bin/d/old.txt", "/share/holiday/deep/photo", "/outside/x"] {
            t.put(f, "x");
        }
        std::os::unix::fs::symlink(t.0.path("/outside/x"), t.0.path("/share/holiday/link")).unwrap();
        let outside = fs::metadata(t.0.path("/outside/x")).unwrap();
        std::thread::sleep(std::time::Duration::from_millis(2100));
        let limit = crate::env::now() - 1;
        fs::rename(t.0.path("/share/holiday"), t.0.path("/bin/holiday")).unwrap();
        t.put("/bin/d/new.txt", "x");
        let clean = |limit| {
            let mut done = ops::Emptied { account: ids().0, ..Default::default() };
            ops::empty(&t.0.path("/bin"), limit, ops::MAX_DEPTH, &mut done).unwrap();
            done.files
        };
        let (bin, tidy) = (t.0.path("/bin"), |l| clean(Some(l)));
        assert_eq!(tidy(limit), 4, "three old files and the link itself");
        assert!(!bin.join("old.txt").exists() && !bin.join("kept").exists() && !bin.join("d/old.txt").exists());
        assert!(bin.join("d/new.txt").exists() && bin.join("holiday/deep/photo").exists());
        use std::os::unix::fs::MetadataExt;
        let now = fs::metadata(t.0.path("/outside/x")).unwrap();
        assert_eq!((outside.ctime(), outside.ctime_nsec()), (now.ctime(), now.ctime_nsec()), "a link was followed");
        // Only once: it does not wait for ever
        std::thread::sleep(std::time::Duration::from_millis(2100));
        tidy(crate::env::now() - 1);
        assert!(!bin.join("holiday").exists() && !bin.join("d").exists());
    }

    /// Somebody swaps a folder for a link while the bin is being emptied
    #[test]
    fn a_link_that_appears_at_the_wrong_moment() {
        use std::sync::atomic::{AtomicBool, Ordering::Relaxed};
        let t = Tree::new("race");
        let (bin, outside, away) = (t.0.path("/bin"), t.0.path("/outside"), t.0.path("/away"));
        let dir = bin.join("x");
        fs::create_dir_all(&bin).unwrap();
        fs::create_dir_all(&outside).unwrap();
        fs::write(outside.join("keep"), "x").unwrap();
        let stop = AtomicBool::new(false);
        std::thread::scope(|s| {
            s.spawn(|| {
                while !stop.load(Relaxed) {
                    let _ = fs::create_dir(&dir);
                    let _ = fs::rename(&dir, &away);
                    let _ = std::os::unix::fs::symlink(&outside, &dir);
                    std::thread::sleep(std::time::Duration::from_micros(200));
                    let _ = fs::remove_file(&dir);
                    let _ = fs::remove_dir(&away);
                }
            });
            let end = std::time::Instant::now() + std::time::Duration::from_secs(2);
            while std::time::Instant::now() < end && outside.join("keep").exists() {
                let _ = ops::empty(&bin, None, ops::MAX_DEPTH, &mut ops::Emptied { account: ids().0, ..Default::default() });
            }
            stop.store(true, Relaxed);
        });
        assert!(outside.join("keep").exists(), "a file outside the bin was deleted");
    }
}

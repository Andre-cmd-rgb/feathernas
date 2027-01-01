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
#[cfg(target_os = "linux")]
mod tailscale;
mod torrents;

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
    /// Another process writes it. If this one did, a test that starts a program at that moment would hand it the open file, and until
    /// that has ended the kernel does not start ours ("Text file busy")
    fn tool(&self, p: &str, script: &str) {
        use std::io::Write;
        let path = self.0.path(p);
        fs::create_dir_all(path.parent().unwrap()).unwrap();
        let mut sh = std::process::Command::new("sh").args(["-c", "rm -f \"$0\"; cat > \"$0\" && chmod 755 \"$0\""]).arg(&path).stdin(std::process::Stdio::piped()).spawn().unwrap();
        write!(sh.stdin.take().unwrap(), "#!/bin/sh\nR='{}'\n{script}\n", self.0.root.display()).unwrap();
        assert!(sh.wait().unwrap().success());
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

/// Two separate disks do not need each other. What is on the one that works goes on, and nothing ends up in memory in the place of the other one
#[test]
fn one_of_two_separate_disks_is_missing() {
    let why = Err("The disk for this is missing or does not work. The page Disks says what to do.".to_string());
    for (gone, works, on) in [("/srv/data", "/srv/data2", ""), ("/srv/data2", "/srv/data", "|on=2")] {
        let t = Tree::new("one-gone");
        t.put("/etc/feather/data.conf", "mode=separate\nuuid=a\nuuid2=b\n");
        t.put("/proc/self/mountinfo", &format!("20 1 9:1 / {works} rw,noatime - ext4 /dev/md1 rw\n"));
        fs::create_dir_all(t.0.path("/srv/data2")).unwrap();
        let open = |d: &str| t.0.open(d).map_err(|e| e.to_string());
        assert_eq!((open(works), open(gone)), (Ok(()), why.clone()));
        // Nobody is asked for the disk then, so the folder goes where there is one
        t.run("share|add|Here", "").unwrap();
        assert!(t.0.has(&format!("{works}/Here")) && t.conf().contains(&format!("path = {works}/Here")));
        if !on.is_empty() {
            assert_eq!(t.run(&format!("share|add|There{on}"), "").map_err(|e| e.to_string()), why.clone().map(|_: ()| String::new()));
        }
        assert!(!t.0.has(&format!("{gone}/Here")) && !t.0.has(&format!("{gone}/There")), "written where a disk is missing");
        // While the NAS starts, the other one may still come
        t.put("/run/feather/disks-opening", "");
        assert_eq!(open(gone), Err("The disks are not ready yet.".into()));
    }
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
    ops::button(&t.0, t.0.uptime(), &|| ()).unwrap();
    t.put("/proc/uptime", "1301.0 1.0\n");
    assert!(t.run("admin|setup|robin", "button\nlong enough\n").is_err(), "too late");
    ops::button(&t.0, t.0.uptime(), &|| ()).unwrap();
    t.put("/proc/uptime", "1400.0 1.0\n");
    t.run("admin|setup|robin", "button\nlong enough\n").unwrap();
    assert!(!t.0.has(ops::CLAIM));
    // From now on the button copies a USB stick
    assert!(ops::button(&t.0, t.0.uptime(), &|| ()).unwrap_err().contains("cannot copy"));
    assert!(!t.0.has(ops::CLAIM));
}

/// The owner is robin, at the time `at`
fn claim(t: &Tree, at: u64) {
    t.put("/proc/uptime", &format!("{at}.0 1.0\n"));
    ops::button(&t.0, t.0.uptime(), &|| ()).unwrap();
    t.run("admin|setup|robin", "button\nlong enough\n").unwrap();
}

/// Presses the button and says whether the login is still there
fn press(t: &Tree, from: u64, every: u64, n: u64) -> bool {
    for i in 0..n {
        t.put("/proc/uptime", &format!("{}.0 1.0\n", from + i * every));
        let _ = ops::button(&t.0, t.0.uptime(), &|| ());
    }
    t.0.has("/etc/feather/admin")
}

/// A restart: another start, the seconds begin at 0, and what is not stored is gone
fn restart(t: &Tree, n: u32) {
    t.put("/proc/sys/kernel/random/boot_id", &format!("start-{n}\n"));
    for f in fs::read_dir(t.0.path("/run/feather")).unwrap().flatten() {
        let _ = fs::remove_file(f.path());
    }
}

#[test]
fn five_presses_give_a_new_login_back() {
    let t = Tree::new("five");
    claim(&t, 1000);
    assert!(press(&t, 1010, 1, 4), "four are not enough");
    assert!(press(&t, 1100, 3, 9), "too slow");
    assert!(!press(&t, 1200, 1, 5));
    let told = t.read("/run/feather/state.json");
    assert!(told.contains("\"owner\":null") && !told.contains("robin"), "the page still sees the old owner: {told}");
    // After the setup only while the login is new
    claim(&t, 1300);
    t.put("/etc/feather/setup-done", "");
    assert!(!press(&t, 1400, 1, 5));
    claim(&t, 1500);
    assert!(press(&t, 1500 + 3601, 1, 9));
}

#[test]
fn more_than_five_presses_claim_nothing() {
    for n in 5..=8 {
        let t = Tree::new("more");
        claim(&t, 1000);
        // Every half second: two in each second of the counter
        for i in 0..n {
            t.put("/proc/uptime", &format!("{}.0 1.0\n", 1100 + i / 2));
            ops::button(&t.0, t.0.uptime(), &|| ()).ok();
        }
        assert!(!t.0.has("/etc/feather/admin") && !t.0.has(ops::CLAIM), "{n} presses");
        assert!(t.run("admin|setup|other", "button\nlong enough\n").is_err(), "somebody else gets it after {n} presses");
        // It takes 40 s. What was pressed meanwhile waits, and is answered right after it, or by somebody else in between
        t.put("/run/feather/start-over", "busy 1102\n");
        press(&t, 1140, 1, 1);
        assert!(!t.0.has(ops::CLAIM), "a press while it is being done");
        t.put("/run/feather/start-over", "done 1142\n");
        press(&t, 1172, 1, 1);
        assert!(!t.0.has(ops::CLAIM), "30 s after its end");
        press(&t, 1173, 1, 1);
        assert!(t.0.has(ops::CLAIM), "and then the button works again");
    }
}

#[test]
fn the_hour_counts_running_time_over_restarts() {
    let t = Tree::new("hour");
    restart(&t, 1);
    claim(&t, 1000);
    t.put("/etc/feather/setup-done", "");
    let at = |s: u64| t.put("/proc/uptime", &format!("{s}.0 1.0\n"));
    let run = |from: u64, to: u64| {
        for s in (from..=to).step_by(30) {
            at(s);
            crate::again::tick(&t.0);
        }
    };
    // Half an hour, a restart, and it still works
    run(1000, 1000 + 1800);
    restart(&t, 2);
    run(20, 200);
    assert!(!press(&t, 210, 1, 5), "after a restart");
    // Eight restarts, each two minutes after the last: that is a quarter of an hour, and not over
    for n in 10..18 {
        restart(&t, n);
        run(20, 120);
    }
    assert!(!press(&t, 130, 1, 5), "after eight restarts");
    // Many short runs of 5 minutes: it is over after an hour in all, with up to a minute more for each restart
    claim(&t, 300);
    let mut total = 0;
    let mut n = 20;
    while t.0.has("/etc/feather/claimed") {
        n += 1;
        restart(&t, n);
        run(0, 300);
        total += 300;
        assert!(total <= 3600 + 60 * 12, "much longer than an hour");
    }
    assert!(total >= 3600, "shorter than an hour: {total}");
    assert!(press(&t, 310, 1, 9), "it is over");
    // Without restarts it is the whole hour
    fs::remove_file(t.0.path("/etc/feather/admin")).unwrap();
    claim(&t, 1000);
    run(1000, 1000 + 3570);
    assert!(t.0.has("/etc/feather/claimed"));
    run(1000 + 3600, 1000 + 3630);
    assert!(!t.0.has("/etc/feather/claimed"));
}

mod steady_clock {
    use super::*;
    use crate::clock::{begin, limit, tick, IN_BIN};
    use crate::ops::CLOCK_IS_RIGHT;
    const DAY: u64 = 86400;
    const BEGIN: u64 = 1_800_000_000;

    /// A start: what the chip says, and then the clock at once, or something else that the network says
    fn start(t: &Tree, n: u32, chip: u64) {
        restart(t, n);
        t.put("/run/feather/clock-at-start", &format!("{chip} 5\n"));
    }

    /// The NAS runs from `from` to `to` seconds after its start. The clock is `clock` at the start
    fn runs(t: &Tree, from: u64, to: u64, clock: u64) {
        let mut up = from;
        while up <= to {
            t.put("/proc/uptime", &format!("{up}.0 1.0\n"));
            tick(&t.0, clock + up);
            up += 300;
        }
    }

    fn at(t: &Tree, up: u64, clock: u64) -> Option<u64> {
        t.put("/proc/uptime", &format!("{up}.0 1.0\n"));
        limit(&t.0, clock + up)
    }

    #[test]
    fn right_all_the_time() {
        let t = Tree::new("steady1");
        start(&t, 1, BEGIN);
        runs(&t, 10, 29 * DAY, BEGIN);
        assert_eq!(at(&t, 29 * DAY, BEGIN), None);
        runs(&t, 29 * DAY, 31 * DAY, BEGIN);
        assert_eq!(at(&t, 31 * DAY, BEGIN), Some(BEGIN + 31 * DAY - IN_BIN));
    }

    #[test]
    fn far_ahead_and_started_again_and_again() {
        let t = Tree::new("steady2");
        start(&t, 1, BEGIN);
        runs(&t, 10, 40 * DAY, BEGIN);
        let wrong = BEGIN + 440 * DAY;
        // 16 looks in a row with the same wrong time
        t.put("/proc/uptime", &format!("{}.0 1.0\n", 40 * DAY + 10));
        for _ in 0..16 {
            assert_eq!(limit(&t.0, wrong), None);
        }
        // 16 starts of an hour each. The chip has the wrong time by now
        for n in 0..16 {
            let now = wrong + u64::from(n) * 3700;
            start(&t, n + 2, now);
            runs(&t, 10, 3600, now);
            assert_eq!(at(&t, 3600, now), None, "start {n}");
        }
        // Whoever turns the clock off right after the jump wins nothing either
        let now = wrong + 100 * DAY;
        start(&t, 30, wrong + 17 * 3700);
        runs(&t, 10, 10, wrong + 17 * 3700);
        runs(&t, 40, 40, now);
        start(&t, 31, now + 300 * DAY);
        runs(&t, 10, 3600, now + 300 * DAY);
        assert_eq!(at(&t, 3600, now + 300 * DAY), None);
        // It stays wrong, but runs evenly: after 30 days that have really passed, what was there before is 30 days old
        runs(&t, 3600, 31 * DAY, now + 300 * DAY);
        assert_eq!(at(&t, 31 * DAY, now + 300 * DAY), Some(now + 331 * DAY - IN_BIN));
    }

    /// The network says a time that cannot be true. Nothing else has to look at the year: 30 even days are what counts
    #[test]
    fn a_time_that_cannot_be_true() {
        fn hourly(t: &Tree, from: u64, to: u64, clock: u64) {
            (from..=to).step_by(3600).for_each(|up| _ = at(t, up, clock));
        }
        const Y2039: u64 = 2_177_452_800;
        for (name, wrong) in [("year2039", Y2039), ("year2101", 4_133_980_800), ("before", BEGIN - 60 * DAY)] {
            let t = Tree::new(name);
            t.put("/etc/feather-release", &format!("VERSION=1\nBUILT={}\n", BEGIN - 5 * DAY));
            start(&t, 1, BEGIN);
            hourly(&t, 10, 40 * DAY, BEGIN);
            assert!(at(&t, 40 * DAY, BEGIN).is_some());
            // Until 30 days have really passed, also over a restart
            hourly(&t, 40 * DAY + 300, 60 * DAY, wrong);
            assert_eq!(at(&t, 60 * DAY, wrong), None, "{name}");
            start(&t, 2, wrong + 60 * DAY);
            hourly(&t, 10, 3600, wrong + 60 * DAY);
            assert_eq!(at(&t, 3600, wrong + 60 * DAY), None, "{name}, after a restart");
            // And right again: the 30 days begin anew
            hourly(&t, 3900, 29 * DAY, BEGIN + 60 * DAY);
            assert_eq!(at(&t, 29 * DAY, BEGIN + 60 * DAY), None, "{name}, right again");
        }
    }

    /// The NAS was off, and the chip says such a year at the next start. The network does not correct it
    #[test]
    fn the_chip_says_a_year_that_cannot_be_true() {
        for (name, wrong) in [("chip2039", 2_177_452_800), ("chip2080", 3_471_292_800)] {
            let t = Tree::new(name);
            t.put("/etc/feather-release", &format!("VERSION=1\nBUILT={}\n", BEGIN - 5 * DAY));
            start(&t, 1, BEGIN);
            runs(&t, 10, 5 * DAY, BEGIN);
            start(&t, 2, wrong);
            runs(&t, 10, 2 * 3600, wrong);
            assert_eq!(at(&t, 2 * 3600, wrong), None, "{name}");
        }
    }

    #[test]
    fn many_small_steps_are_a_jump() {
        let t = Tree::new("steady3");
        start(&t, 1, BEGIN);
        let mut clock = BEGIN;
        for hour in 0..24 * 20 {
            runs(&t, hour * 3600 + 10, hour * 3600 + 10, clock);
            clock += 3 * 3600; // each hour three hours too many: after 20 days it says 80
        }
        assert_eq!(at(&t, 20 * DAY, clock), None);
    }

    #[test]
    fn on_once_a_week_does_not_fall_behind() {
        let t = Tree::new("steady4");
        for n in 0..52 {
            let now = BEGIN + u64::from(n) * 7 * DAY;
            start(&t, n, now);
            runs(&t, 10, 2 * 3600, now);
            let l = at(&t, 2 * 3600, now);
            assert_eq!(l, (n > 4).then_some(now + 2 * 3600 - IN_BIN), "week {n}");
        }
    }

    /// As in a real start: the first looks come before the network has set the clock
    #[test]
    fn an_empty_battery_waits_for_an_update() {
        let t = Tree::new("steady5");
        let release = |built: u64| t.put("/etc/feather-release", &format!("VERSION=1\nBUILT={built}\n"));
        const Y2000: u64 = 946_684_800;
        release(BEGIN - 5 * DAY);
        for n in 0..24 {
            let now = BEGIN + u64::from(n) * 30 * DAY;
            // An update every month, and the NAS is only on for two hours after it
            release(now - 5 * DAY);
            start(&t, n, Y2000);
            begin(&t.0, Y2000).unwrap();
            runs(&t, 10, 40, Y2000);
            runs(&t, 70, 7200, now);
            let l = at(&t, 7300, now);
            assert_eq!(l, (n > 0).then_some(now - 5 * DAY - IN_BIN), "month {n}");
        }
        // Without an update nothing moves on
        let now = BEGIN + 24 * 30 * DAY;
        start(&t, 90, Y2000);
        runs(&t, 10, 40, Y2000);
        runs(&t, 70, 3600, now);
        assert_eq!(at(&t, 3700, now), Some(now - 35 * DAY - IN_BIN));
    }

    /// That can be true, so it is a step back: files may look older than they are, and an update does not change that
    #[test]
    fn a_chip_that_is_some_days_behind() {
        let t = Tree::new("steady8");
        let release = |built: u64| t.put("/etc/feather-release", &format!("VERSION=1\nBUILT={built}\n"));
        release(BEGIN - 90 * DAY);
        start(&t, 1, BEGIN);
        runs(&t, 10, 3600, BEGIN);
        start(&t, 2, BEGIN - 20 * DAY);
        runs(&t, 10, 40, BEGIN - 20 * DAY);
        runs(&t, 70, 3600, BEGIN + DAY);
        release(BEGIN - 3 * DAY);
        assert_eq!(at(&t, 3700, BEGIN + DAY), None);
        runs(&t, 3700, 31 * DAY, BEGIN + DAY);
        assert_eq!(at(&t, 31 * DAY, BEGIN + DAY), Some(BEGIN + 32 * DAY - IN_BIN), "after 30 even days it is over");
    }

    /// The system is newer than what the chip says, but the date could stand on a file
    #[test]
    fn a_chip_that_is_a_hundred_days_behind() {
        for empty_first in [false, true] {
            let t = Tree::new("steady9");
            let release = |built: u64| t.put("/etc/feather-release", &format!("VERSION=1\nBUILT={built}\n"));
            release(BEGIN - 200 * DAY);
            if !empty_first {
                start(&t, 1, BEGIN - 150 * DAY);
                runs(&t, 10, 3600, BEGIN - 150 * DAY);
            }
            release(BEGIN - 5 * DAY);
            start(&t, 2, BEGIN - 100 * DAY);
            begin(&t.0, BEGIN - 100 * DAY).unwrap();
            // A file is deleted two hours after the start, then the network comes
            runs(&t, 10, 7500, BEGIN - 100 * DAY);
            let file = BEGIN - 100 * DAY + 7200;
            runs(&t, 7800, 4 * 3600, BEGIN);
            assert_eq!(at(&t, 4 * 3600, BEGIN), None, "a file from {file}");
            // Also after the next start and the next update
            release(BEGIN + DAY);
            start(&t, 3, BEGIN + 2 * DAY);
            runs(&t, 10, 3600, BEGIN + 2 * DAY);
            assert_eq!(at(&t, 3700, BEGIN + 2 * DAY), None);
            runs(&t, 3700, 31 * DAY, BEGIN + 2 * DAY);
            assert!(at(&t, 31 * DAY, BEGIN + 2 * DAY).is_some(), "30 even days are enough");
        }
    }

    /// Nobody has seen the clock go back
    #[test]
    fn a_chip_that_was_behind_from_the_first_look() {
        // Is the network there after three days, or before the first look?
        for days in [3, 0] {
            let t = Tree::new("steady10");
            let release = |built: u64| t.put("/etc/feather-release", &format!("VERSION=1\nBUILT={built}\n"));
            release(BEGIN - 90 * DAY);
            start(&t, 1, BEGIN - 60 * DAY);
            if days > 0 {
                begin(&t.0, BEGIN - 60 * DAY).unwrap();
                runs(&t, 10, days * DAY, BEGIN - 60 * DAY);
            }
            runs(&t, days * DAY + 300, days * DAY + 3600, BEGIN);
            // The next day an update
            let now = BEGIN + (days + 1) * DAY;
            release(now - DAY);
            start(&t, 2, now);
            runs(&t, 10, 3600, now);
            assert_eq!(at(&t, 3700, now), None, "{days} days without a network");
            runs(&t, 3700, 31 * DAY, now);
            assert!(at(&t, 31 * DAY, now).is_some(), "30 even days are enough");
        }
    }

    /// Switched on, the update is there, and it is installed at once: the chip has the right time by then, and that is no step
    #[test]
    fn an_empty_battery_and_a_restart_soon_after() {
        const Y2000: u64 = 946_684_800;
        for minutes in [3, 5, 20] {
            let t = Tree::new(&format!("steady11-{minutes}"));
            let release = |built: u64| t.put("/etc/feather-release", &format!("VERSION=1\nBUILT={built}\n"));
            release(BEGIN - 5 * DAY);
            for n in 0..=12 {
                let now = BEGIN + u64::from(n) * 30 * DAY;
                start(&t, 2 * n, Y2000);
                begin(&t.0, Y2000).unwrap();
                runs(&t, 10, 40, Y2000);
                runs(&t, 80, minutes * 60, now);
                // The chip was set meanwhile
                let now = now + minutes * 60 + 30;
                if n > 0 {
                    release(now - 5 * DAY);
                }
                start(&t, 2 * n + 1, now);
                begin(&t.0, now).unwrap();
                runs(&t, 10, 7200, now);
                let l = at(&t, 7300, now);
                assert_eq!(l, (n > 0).then_some(now - 5 * DAY - IN_BIN), "restart after {minutes} minutes, month {n}");
            }
        }
    }

    /// Whatever happens to the chip, the network and the system: no file goes before it was 29 days in the bin (one day is tolerance)
    #[test]
    fn made_up_lives() {
        const Y2000: u64 = 946_684_800;
        let mut seed = 20_261_225_u64;
        let mut random = move |below: u64| {
            seed ^= seed << 13;
            seed ^= seed >> 7;
            seed ^= seed << 17;
            seed % below
        };
        let mut gone = 0;
        for life in 0..40 {
            let t = Tree::new("lives");
            let empty = random(3) == 0;
            let mut now = BEGIN + random(200) * DAY;
            // How far the chip is behind
            let mut behind = if random(2) == 0 { 0 } else { random(150) * DAY };
            let mut built = now - random(300) * DAY;
            // What the clock said when a file was deleted, and when that really was
            let mut bin: Vec<(u64, u64)> = vec![];
            for n in 0..1 + random(12) {
                if random(3) == 0 {
                    built = built.max(now - random(20) * DAY);
                }
                t.put("/etc/feather-release", &format!("VERSION=1\nBUILT={built}\n"));
                let chip = if empty { Y2000 } else { now - behind };
                start(&t, n as u32, chip);
                begin(&t.0, chip).unwrap();
                let long = [600, 4 * 3600, 3 * DAY, 40 * DAY][random(4) as usize];
                let network = [20, 100, 5000, 2 * DAY, u64::MAX][random(5) as usize];
                let mut up = 10;
                while up < long {
                    let clock = if up >= network { now } else { chip };
                    // The look after a step of the clock comes at once, files are deleted at any time
                    t.put("/proc/uptime", &format!("{up}.0 1.0\n"));
                    tick(&t.0, clock + up);
                    bin.push((clock + up, now + up));
                    if up > 3600 {
                        if let Some(l) = limit(&t.0, clock + up) {
                            for (date, real) in &bin {
                                assert!(*date < CLOCK_IS_RIGHT || *date >= l || now + up - real >= 29 * DAY, "life {life}, start {n}: gone after {} hours", (now + up - real) / 3600);
                            }
                            let before = bin.len();
                            bin.retain(|(date, _)| *date >= l);
                            gone += before - bin.len();
                        }
                    }
                    let next = up + 1 + random((long / 12).max(30));
                    up = if up < network && next > network { network } else { next };
                }
                if up >= network && long > 700 {
                    behind = 0;
                }
                now += up + [30, 3600, 5 * DAY, 40 * DAY][random(4) as usize];
                if random(6) == 0 {
                    behind += random(100) * DAY;
                }
            }
        }
        assert!(gone > 100, "hardly any file has left a bin, this test proves nothing: {gone}");
    }

    /// The time is not on a disk with files, so it does not matter which of two separate ones is there
    #[test]
    fn the_first_of_two_disks_is_missing() {
        let t = Tree::new("steady6");
        start(&t, 1, BEGIN);
        runs(&t, 10, 31 * DAY, BEGIN);
        fs::remove_dir_all(t.0.path("/srv/data")).unwrap();
        assert!(at(&t, 31 * DAY, BEGIN).is_some());
        assert!(!t.0.has("/srv/data"), "written where a disk is missing");
        start(&t, 2, BEGIN + 32 * DAY);
        assert!(at(&t, 100, BEGIN + 32 * DAY).is_some());
    }

    /// The network corrects the chip by some hours right after the first look, forward or back. That is no jump
    #[test]
    fn a_small_correction_at_the_beginning() {
        for chip in [BEGIN + 12 * 3600, BEGIN - 12 * 3600] {
            let t = Tree::new("steady12");
            t.tool("/usr/lib/feather/settings", "echo $1 >> $R/calls");
            start(&t, 1, chip);
            begin(&t.0, chip).unwrap();
            runs(&t, 10, 40, chip);
            runs(&t, 70, 3600, BEGIN);
            assert_eq!(at(&t, 31 * DAY, BEGIN), Some(BEGIN + 31 * DAY - IN_BIN));
            assert!(!t.0.has("/calls"), "stored although nothing has jumped");
        }
    }

    /// Every store writes to the disks. "settings save" stands for that here
    #[cfg(unix)]
    #[test]
    fn only_a_jump_is_worth_a_store() {
        let t = Tree::new("steady7");
        t.tool("/usr/lib/feather/settings", "echo $1 >> $R/calls");
        let stores = || t.read("/calls").lines().count();
        start(&t, 100, BEGIN);
        t.put("/proc/uptime", "5.0 1.0\n");
        begin(&t.0, BEGIN + 5).unwrap();
        assert!(t.0.has("/etc/feather/clock-steady"), "it has to be there before the start stores the settings");
        let before = stores();
        // Forty days, with a tidying each day, and starts in between
        for n in 0..8 {
            let now = BEGIN + u64::from(n) * 5 * DAY;
            start(&t, n + 1, now);
            for d in 0..5 {
                runs(&t, d * DAY + 10, d * DAY + 1200, now);
                let l = at(&t, d * DAY + 1300, now);
                assert_eq!(l.is_some(), u64::from(n) * 5 + d >= 30, "start {n}, day {d}");
            }
        }
        assert_eq!(stores(), before, "stored although nothing has happened");
        // A jump, and then rest
        let now = BEGIN + 35 * DAY;
        runs(&t, 5 * DAY, 5 * DAY + 3600, now + 100 * DAY);
        assert_eq!(stores(), before + 2, "the jump, and that it is over");
        // It jumps all the time: that is one jump
        for i in 0..50 {
            runs(&t, 6 * DAY + i * 30, 6 * DAY + i * 30, now + i * 9 * DAY);
        }
        assert_eq!(stores(), before + 3);
        // And the next start does not believe it
        start(&t, 20, now + 500 * DAY);
        runs(&t, 10, 3600, now + 500 * DAY);
        assert_eq!(at(&t, 3700, now + 500 * DAY), None);
    }
}

#[test]
fn finishing_needs_login_and_disks() {
    let t = Tree::new("finish");
    assert!(t.run("setup|finish", "").unwrap_err().contains("login"));
    ops::button(&t.0, t.0.uptime(), &|| ()).unwrap();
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
    // One with a bin that the page cannot show: Windows goes on showing it, and the page does not speak of it. The others are hidden
    t.put(CONF, "[global]\n[Hand]\npath = /mnt/usb\n[New]\npath = /srv/data/New\n");
    t.put("/mnt/usb/Recycle bin/a", "x");
    fs::create_dir(t.0.path("/srv/data/New/RECYCLE BIN")).unwrap();
    ops::publish(&t.0).unwrap();
    let bins: Vec<_> = t.json("state").get("shares").items().iter().map(|s| (s.get("name").as_str().unwrap().to_string(), s.get("bin").as_bool())).collect();
    assert_eq!(bins, [("Hand".to_string(), Some(false)), ("New".to_string(), Some(true))]);
    #[cfg(target_os = "linux")]
    if ids().0 == 0 {
        let hidden = |p: &str| {
            let p = std::ffi::CString::new(t.0.path(p).to_str().unwrap()).unwrap();
            // SAFETY: both texts end with a zero byte, and nothing is written.
            unsafe { libc::lgetxattr(p.as_ptr(), c"trusted.feather-hidden".as_ptr(), std::ptr::null_mut(), 0) > 0 }
        };
        assert!(hidden("/srv/data/New/Recycle bin") && !hidden("/srv/data/New/RECYCLE BIN") && !hidden("/mnt/usb/Recycle bin"));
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
        ops::button(&t.0, t.0.uptime(), &|| ()).unwrap();
        t.run("admin|setup|robin", "button\n1234567890\n").unwrap();
        assert!(t.read(USERS).contains("robin:MTIzNDU2Nzg5MA=="));
        t.run("admin|passwd", "1234567890\n0987654321\n").unwrap();
        assert!(t.read(USERS).contains("robin:MDk4NzY1NDMyMQ=="));
        assert!(t.run("user|remove|robin", "").unwrap_err().contains("your own"));
        assert!(t.run("user|passwd|robin", "12345678\n").unwrap_err().contains("your own"));
    }

    /// `sv stop` takes a moment, as with a real program. `$R/stubborn`: this service does not end. `$R/broken`: it does not start
    const FAKE_SV: &str = r#"
        echo "sv $*" >> $R/calls
        for s in "$@"; do :; done
        case "$*" in
          *force-stop*) grep -qx "$s" $R/stubborn 2> /dev/null || : > $R/down-$s;;
          *restart*) ! grep -qx "$s" $R/broken 2> /dev/null;;
          status*) [ -e $R/down-$s ] && echo "down: $s: 1s" || echo "run: $s: (pid 7) 1s";;
          *start*) rm -f $R/down-$s;;
        esac"#;

    /// Accounts, access and settings, and what is told about them
    fn everything(t: &Tree) -> Vec<Option<String>> {
        ["/etc/ksmbd/ksmbdpwd.db", CONF, "/etc/hostname", "/etc/feather/look", "/etc/feather/usb", "/etc/feather/signing", "/etc/feather/network", "/etc/feather/network.wanted", "/etc/passwd", "/etc/group", feather_common::torrents::CONF, feather_common::torrents::NETWORK, crate::vpn::CONF, feather_common::tailscale::CONF, feather_common::tailscale::IDENTITY]
            .iter()
            .map(|f| t.0.read(f))
            .collect()
    }

    fn prepared(name: &str) -> Tree {
        let t = Tree::new(name);
        t.tool("/usr/sbin/ksmbd.adduser", FAKE_ADDUSER);
        t.tool("/usr/sbin/sv", FAKE_SV);
        t.put("/run/ksmbd.lock", "");
        fs::create_dir_all(t.0.path("/run/feather/alerts")).unwrap();
        t.put(CONF, "[global]\n[A]\n\tpath = /srv/data/A\n\tvalid users = anna\n\twrite list = anna\n");
        t.put("/srv/data/A/photo", "x");
        ops::start_people(&t.0).unwrap();
        t
    }

    #[test]
    fn five_presses_put_back_what_the_first_login_has_changed() {
        let t = prepared("others");
        let before = everything(&t);
        claim(&t, 1000);
        t.run("user|add|eva|A=write", "12345678\n").unwrap();
        t.run("user|passwd|marc", "another password\n").unwrap();
        t.run("user|remove|anna", "").unwrap();
        t.run("share|add|New|eva=write", "").unwrap();
        t.run("look|midnight", "").unwrap();
        t.run("name|other", "").unwrap();
        t.run("usb|when|button", "").unwrap();
        t.tool("/usr/lib/feather/name", "true");
        t.run("signing|asked", "").unwrap();
        // Downloads, through a VPN of that person
        t.put("/etc/sv/torrents/run", "");
        for (f, text) in [(feather_common::torrents::CONF, "on = yes\n"), (feather_common::torrents::NETWORK, "vpn\n"), (crate::vpn::CONF, "key = x\n")] {
            t.put(f, text);
        }
        // And the NAS in a tailnet of that person
        t.put("/etc/sv/tailscale/run", "");
        t.put(feather_common::tailscale::CONF, "on = yes\n");
        t.put(feather_common::tailscale::IDENTITY, "{}");
        assert!(everything(&t) != before);
        let _ = fs::remove_file(t.0.path("/calls"));
        assert!(!press(&t, 1100, 1, 5));
        assert_eq!(everything(&t), before);
        assert!(t.0.has("/srv/data/A/photo") && t.0.has("/srv/data/New"), "files stay");
        let calls = t.calls();
        let at = |what: &str| calls.iter().position(|c| c.ends_with(what)).unwrap_or_else(|| panic!("no {what}: {calls:?}"));
        assert!(at("force-stop web") < at("force-stop files") && at("force-stop files") < at("restart ksmbd") && at("restart ksmbd") < at("start web"), "{calls:?}");
        assert!(at("force-stop torrents") < at("force-restart vpn") && at("force-restart vpn") < at("start torrents"), "{calls:?}");
        assert!(at("force-stop tailscale") < at("force-restart tailscale") && !t.0.has(feather_common::tailscale::IDENTITY), "{calls:?}");
        assert_eq!(t.json("downloads").get("network").as_str(), Some("none"));
        assert!(!t.0.has("/run/feather/alerts/start-over") && !t.0.has("/etc/feather/claimed"));
    }

    /// Also while the page asks for something and its words come slowly
    #[test]
    fn the_button_answers_within_seconds() {
        use std::io::Write;
        use std::os::unix::net::{UnixListener, UnixStream};
        use std::time::{Duration, Instant};
        let t = Tree::new("soon");
        let path = t.0.path("/run/feather/ctl.sock");
        let listener = UnixListener::bind(&path).unwrap();
        let button = UnixListener::bind(t.0.path("/run/feather/button.sock")).unwrap();
        let env = t.0.clone();
        std::thread::spawn(move || crate::serve::listen(&env, &listener, &button, None));
        let mut words = vec![];
        feather_common::wire::send_request(&mut words, &["look".into(), "x".repeat(200)], "").unwrap();
        let mut page = UnixStream::connect(&path).unwrap();
        std::thread::spawn(move || {
            for b in words.chunks(1) {
                if page.write_all(b).is_err() {
                    return;
                }
                std::thread::sleep(Duration::from_millis(100));
            }
        });
        std::thread::sleep(Duration::from_millis(500)); // its turn has begun
        let start = Instant::now();
        crate::serve::ask_button(&t.0).expect("the service answers").unwrap();
        assert!(start.elapsed() < Duration::from_secs(10), "after {:?}", start.elapsed());
    }

    /// The page of the first device does not stop asking, with four requests at a time that wait at the socket. Ten rounds
    #[test]
    fn what_still_waits_is_not_carried_out() {
        std::thread::scope(|s| {
            for first in 0..4 {
                s.spawn(move || (first..10).step_by(4).for_each(ask_while_pressing));
            }
        });
    }

    fn ask_while_pressing(round: usize) {
        use std::os::unix::net::{UnixListener, UnixStream};
        use std::sync::atomic::{AtomicBool, AtomicUsize, Ordering::Relaxed};
        use std::sync::Arc;
        let t = prepared(&format!("flood{round}"));
        let before = everything(&t);
        claim(&t, 1000);
        let path = t.0.path("/run/feather/ctl.sock");
        let listener = UnixListener::bind(&path).unwrap();
        let button = UnixListener::bind(t.0.path("/run/feather/button.sock")).unwrap();
        let env = t.0.clone();
        std::thread::spawn(move || crate::serve::listen(&env, &listener, &button, None));
        let (carried, end) = (Arc::new(AtomicUsize::new(0)), Arc::new(AtomicBool::new(false)));
        let askers: Vec<_> = (0..4)
            .map(|k| {
                let (path, web_down, carried, end) = (path.clone(), t.0.path("/down-web"), carried.clone(), end.clone());
                std::thread::spawn(move || {
                    for n in 0.. {
                        // A page that has ended asks nothing more. What it has sent before stays at the socket
                        if web_down.exists() || end.load(Relaxed) {
                            return;
                        }
                        let (args, secret): (Vec<String>, &str) = match k {
                            0 => (vec!["user".into(), "add".into(), format!("guest{n}"), "A=write".into()], "12345678\n"),
                            1 => (vec!["user".into(), "passwd".into(), "marc".into()], "another password\n"),
                            2 => (vec!["share".into(), "access".into(), "A".into(), "marc=write".into()], ""),
                            _ => (vec!["share".into(), "add".into(), format!("New{n}"), "marc=write".into()], ""),
                        };
                        let Ok(mut s) = UnixStream::connect(&path) else { return };
                        let _ = s.set_read_timeout(Some(std::time::Duration::from_secs(20)));
                        if feather_common::wire::send_request(&mut s, &args, secret).is_ok() && feather_common::wire::read_answer(&mut s).is_ok_and(|(ok, _)| ok) {
                            carried.fetch_add(1, Relaxed);
                        }
                    }
                })
            })
            .collect();
        while carried.load(Relaxed) < 8 {
            std::thread::sleep(std::time::Duration::from_millis(5));
        }
        for i in 0..5 {
            t.put("/proc/uptime", &format!("{}.0 1.0\n", 1100 + i));
            let _ = crate::serve::ask_button(&t.0).expect("the service answers");
        }
        end.store(true, Relaxed);
        for a in askers {
            a.join().unwrap();
        }
        // Whatever was still on its way has had its time
        std::thread::sleep(std::time::Duration::from_millis(100));
        assert!(!t.0.has("/etc/feather/admin"), "round {round}");
        assert_eq!(everything(&t), before, "round {round}");
    }

    /// The service may have had something to finish. What counts is when the button was pressed
    #[test]
    fn presses_that_had_to_wait() {
        let t = prepared("waited");
        claim(&t, 1000);
        let late = |now: u64, at: u64| {
            t.put("/proc/uptime", &format!("{now}.0 1.0\n"));
            let _ = ops::button(&t.0, at, &|| ());
            t.0.has("/etc/feather/admin")
        };
        // Pressed within four seconds, each handled 20 seconds after the one before
        for i in 0..4 {
            assert!(late(1120 + 20 * i, 1100 + i));
        }
        assert!(!late(1200, 1104));
        // The sixth and seventh: pressed before it was over, so they are no new claim, however late they come
        for now in [1201, 1300] {
            late(now, 1105);
            assert!(!t.0.has("/run/feather/claim"));
        }
        late(1301, 1301);
        assert!(t.0.has("/run/feather/claim"));
        // Slowly pressed, but handled at once
        t.run("admin|setup|robin", "button\nlong enough\n").unwrap();
        for i in 0..6 {
            assert!(late(1500, 1400 + 5 * i));
        }
    }

    /// The login was made by an older version, which did not write down what was there before
    #[test]
    fn five_presses_say_what_they_cannot_put_back() {
        let t = prepared("unknown");
        t.tool("/usr/lib/feather/settings", "echo settings $1 >> $R/calls");
        claim(&t, 1000);
        t.run("user|add|eva|A=write", "12345678\n").unwrap();
        fs::remove_file(t.0.path("/etc/feather/claimed")).unwrap();
        let _ = fs::remove_file(t.0.path("/calls"));
        assert!(!press(&t, 1100, 1, 5), "the login goes");
        assert!(t.read(USERS).contains("eva"));
        assert!(t.read("/etc/feather/notes/start-over").contains("not put back"));
        assert!(t.calls().iter().any(|c| c == "settings save"), "after a power cut the login would be back");
        assert!(!t.0.has("/run/feather/alerts/start-over"));
    }

    /// And what could not be done is finished with the next login
    #[test]
    fn the_presses_are_stored_at_once() {
        for fails in ["broken", "stubborn"] {
            let t = prepared(&format!("stored-{fails}"));
            t.tool("/usr/lib/feather/settings", "echo settings $1 >> $R/calls; rm -rf $R/stored; mkdir $R/stored; cp -a $R/etc/feather $R/etc/ksmbd $R/stored/");
            let before = everything(&t);
            claim(&t, 1000);
            t.run("user|add|eva|A=write", "12345678\n").unwrap();
            let _ = fs::remove_file(t.0.path("/calls"));
            t.put(&format!("/{fails}"), if fails == "broken" { "ksmbd\n" } else { "web\n" });
            press(&t, 1100, 1, 4);
            t.put("/proc/uptime", "1104.0 1.0\n");
            assert!(ops::button(&t.0, 1104, &|| ()).is_err(), "{fails}");
            assert!(t.0.has("/run/feather/alerts/start-over"));
            let calls = t.calls();
            let at = |what: &str| calls.iter().position(|c| c.contains(what)).unwrap_or_else(|| panic!("no {what}: {calls:?}"));
            assert!(at("settings save") < at("force-stop web"), "{calls:?}");
            // The power goes: only what was stored is there again
            for d in ["feather", "ksmbd"] {
                fs::remove_dir_all(t.0.path(&format!("/etc/{d}"))).unwrap();
                fs::rename(t.0.path(&format!("/stored/{d}")), t.0.path(&format!("/etc/{d}"))).unwrap();
            }
            restart(&t, 2);
            fs::remove_file(t.0.path(&format!("/{fails}"))).unwrap();
            assert!(!t.0.has(ops::ADMIN), "{fails}");
            claim(&t, 60);
            assert!(!t.read(USERS).contains("eva"), "{fails}");
            assert!(!press(&t, 100, 1, 5));
            assert_eq!(everything(&t), before, "{fails}");
        }
    }

    /// While a new address is on trial nothing is stored
    #[test]
    fn five_presses_end_the_trial_of_an_address() {
        for works in [true, false] {
            let t = prepared(if works { "trial" } else { "trial2" });
            t.tool("/usr/lib/feather/settings", "[ -e $R/run/feather/network.good ] || echo \"settings $1 $(ls $R/etc/feather/admin 2> /dev/null)\" >> $R/calls");
            let confirm = if works { "rm -f $R/run/feather/network.good" } else { "exit 1" };
            t.tool("/usr/lib/feather/network", &format!("echo network $1 >> $R/calls; [ $1 != confirm ] || {confirm}"));
            claim(&t, 1000);
            fs::remove_file(t.0.path("/etc/feather/claimed")).unwrap();
            t.put("/run/feather/network.good", "mode = auto\n");
            t.put(ops::NET, "mode = fixed\naddress = 192.168.1.20/24\n");
            let _ = fs::remove_file(t.0.path("/calls"));
            assert!(press(&t, 1100, 1, 4));
            t.put("/proc/uptime", "1104.0 1.0\n");
            let r = ops::button(&t.0, 1104, &|| ());
            assert!(!t.0.has(ops::ADMIN));
            assert_eq!(r.is_ok(), works);
            assert_eq!(t.calls().iter().any(|c| c == "settings save "), works, "stored without the login: {:?}", t.calls());
            assert_eq!(t.0.has("/run/feather/alerts/start-over"), !works, "if it is not stored, nobody says that it worked");
            assert_eq!(t.read(ops::NET), "mode = auto\n", "the last good address");
        }
    }

    /// Each of the five is a press for the copy as well, and is remembered while something else runs. Not after the login is gone: a copy
    /// makes a folder
    #[test]
    fn five_presses_leave_no_copy_behind() {
        let t = prepared("nocopy");
        t.tool("/usr/lib/feather/usb-copy", "echo \"copy $1\" >> $R/calls");
        let before = everything(&t);
        claim(&t, 1000);
        t.put("/run/feather/usb-press", "");
        t.put("/run/feather/usb-before", "KINGSTON was pulled out too early.");
        press(&t, 1100, 1, 5);
        assert!(!t.0.has(ops::ADMIN) && !t.0.has("/run/feather/usb-press") && !t.0.has("/run/feather/usb-before"));
        // The end of the copy that was running has seen the press before it was gone
        t.put("/run/feather/usb-press", "");
        let _ = fs::remove_file(t.0.path("/calls"));
        assert_eq!(ops::asked_by_button(&t.0).unwrap(), "");
        assert!(!t.calls().iter().any(|c| c.starts_with("copy")) && !t.0.has("/run/feather/usb-press"), "{:?}", t.calls());
        assert_eq!(everything(&t), before);
    }

    #[test]
    fn if_something_cannot_be_put_back_nobody_says_that_it_worked() {
        let t = prepared("stubborn");
        let before = everything(&t);
        claim(&t, 1000);
        t.run("user|add|eva|A=write", "12345678\n").unwrap();
        t.put("/stubborn", "web\n");
        press(&t, 1100, 1, 4);
        t.put("/proc/uptime", "1104.0 1.0\n");
        assert!(ops::button(&t.0, t.0.uptime(), &|| ()).is_err());
        assert!(!t.0.has("/etc/feather/admin"));
        let alert = t.read("/run/feather/alerts/start-over");
        assert!(alert.contains("not everything"), "red light and a sentence: {alert:?} {:?}", t.calls());
        assert!(t.0.has("/etc/feather/claimed"));
        // The old page may still run: no new login before a restart
        t.put("/proc/uptime", "1200.0 1.0\n");
        ops::button(&t.0, t.0.uptime(), &|| ()).unwrap();
        assert!(t.run("admin|setup|robin", "button\nlong enough\n").unwrap_err().contains("Restart the NAS"));
        // The next login tries once more, and only then remembers what was there before
        restart(&t, 2);
        fs::remove_file(t.0.path("/stubborn")).unwrap();
        claim(&t, 1200);
        assert!(!t.0.has("/run/feather/alerts/start-over") && !t.read(USERS).contains("eva"));
        assert!(!press(&t, 1300, 1, 5));
        assert_eq!(everything(&t), before);
    }

    /// The downloads belong to a program that speaks with strangers. It must not keep the accounts of a wrong login alive
    #[test]
    fn downloads_that_do_not_end_keep_no_account() {
        let t = prepared("stubborn-loads");
        let before = everything(&t);
        claim(&t, 1000);
        t.run("user|add|eva|A=write", "12345678\n").unwrap();
        t.put("/etc/sv/torrents/run", "");
        t.put(feather_common::torrents::CONF, "on = yes\n");
        t.put("/stubborn", "torrents\n");
        press(&t, 1100, 1, 4);
        t.put("/proc/uptime", "1104.0 1.0\n");
        assert!(ops::button(&t.0, t.0.uptime(), &|| ()).is_err(), "nobody says that it worked");
        assert!(!t.read(USERS).contains("eva") && !t.read(CONF).contains("eva"));
        assert!(t.0.has("/etc/feather/claimed") && t.0.has("/run/feather/alerts/start-over"));
        restart(&t, 2);
        fs::remove_file(t.0.path("/stubborn")).unwrap();
        claim(&t, 1200);
        assert!(!press(&t, 1300, 1, 5));
        assert_eq!(everything(&t), before);
    }

    /// Before the first login somebody had switched Tailscale on in the shell. That one comes back, and only root reads it
    #[test]
    fn five_presses_bring_the_older_tailnet_back() {
        use std::os::unix::fs::PermissionsExt;
        let t = prepared("tailnets");
        t.put("/etc/sv/tailscale/run", "");
        let files = [(feather_common::tailscale::CONF, "on = yes\n"), (feather_common::tailscale::IDENTITY, "{\"state\":{\"a\":\"AAAA\"}}")];
        files.iter().for_each(|(f, text)| t.put(f, text));
        let before = everything(&t);
        claim(&t, 1000);
        fs::remove_file(t.0.path(files[1].0)).unwrap();
        t.put(files[0].0, "on = no\n");
        t.put("/stubborn", "tailscale\n");
        press(&t, 1100, 1, 4);
        t.put("/proc/uptime", "1104.0 1.0\n");
        assert!(ops::button(&t.0, t.0.uptime(), &|| ()).is_err(), "it has not ended, so nobody says that it worked");
        assert_eq!(everything(&t), before);
        for (f, _) in files {
            assert_eq!(fs::metadata(t.0.path(f)).unwrap().permissions().mode() & 0o777, 0o600, "{f}");
        }
    }

    #[test]
    fn without_an_owner_the_page_gets_almost_nothing() {
        let c = |args: &str| crate::serve::without_owner(&Cmd::parse(&args.split('|').collect::<Vec<_>>()).unwrap());
        for yes in ["admin|setup|robin", "start|keep", "network|keep"] {
            assert!(c(yes), "{yes}");
        }
        for no in ["user|add|tom", "user|passwd|tom", "share|add|A", "share|access|A|tom=write", "share|remove|A", "admin|passwd", "name|x", "power|off", "disks|scan", "setup|finish", "look|midnight", "tailscale|on", "tailscale|login"] {
            assert!(!c(no), "{no}");
        }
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
        // Also where there is something else to say. The key would be there again
        let said = t.run("vpn|forget", "").unwrap();
        assert!(said.contains("forgotten the key") && said.contains("may be lost"), "{said}");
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
        ops::button(&t.0, t.0.uptime(), &|| ()).unwrap();
        assert_eq!(did(&t, "admin|setup|robin", "button\n1234567890\n").1, "robin");
        assert_eq!(did(&t, "admin|passwd", "1234567890\n0987654321\n").1, "robin");
        t.tool("/usr/lib/feather/settings", "exit 0");
        ops::admin_reset(&t.0).unwrap();
        ops::button(&t.0, t.0.uptime(), &|| ()).unwrap();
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
        ops::button(&t.0, t.0.uptime(), &|| ()).unwrap();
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
    fn signatures() {
        let t = Tree::new("signatures");
        let shown = || t.json("state").get("signing").as_str().map(str::to_string);
        let stored = || t.0.read(ops::SIGNING);
        t.tool("/usr/lib/feather/name", "echo name $1 $(cat $R/etc/feather/signing) >> $R/calls");
        ops::publish(&t.0).unwrap();
        assert_eq!(shown().as_deref(), Some("always"), "the standard");
        t.run("signing|asked", "").unwrap();
        assert_eq!((stored().as_deref(), shown().as_deref()), (Some("asked\n"), Some("asked")));
        assert_eq!(t.calls(), ["name signing asked"]);
        assert!(t.run("signing|never", "").is_err() && t.run("signing|", "").is_err());
        // The file server does not take it: the page says what is really so, and so does the next start
        t.tool("/usr/lib/feather/name", "echo name $1 $(cat $R/etc/feather/signing) >> $R/calls; [ $1 != signing ]");
        assert!(t.run("signing|always", "").unwrap_err().contains("did not take the change"));
        assert_eq!((stored().as_deref(), shown().as_deref()), (Some("asked\n"), Some("asked")));
        assert_eq!(t.calls().last().unwrap(), "name signing asked");
        fs::remove_file(t.0.path(ops::SIGNING)).unwrap();
        assert!(t.run("signing|asked", "").is_err());
        assert_eq!((stored(), shown().as_deref()), (None, Some("always")));
        // Damaged
        t.put(ops::SIGNING, "off\n");
        ops::publish(&t.0).unwrap();
        assert_eq!(shown().as_deref(), Some("always"));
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
        t.tool("/usr/lib/feather/update", "echo '{\"online\":false,\"none\":true}'");
        assert_eq!(t.run("updates|check", "").unwrap_err(), "No published version was found.");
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
        // QNAP's system can only be started while it is still there
        t.tool("/usr/lib/feather/rescue-once", "exit 0");
        for (slot, there) in [("a", true), ("2", false)] {
            t.tool("/usr/lib/feather/update", &format!("echo '{{\"slot\":\"{slot}\",\"state\":\"good\"}}'"));
            ops::read_versions(&t.0);
            ops::publish(&t.0).unwrap();
            assert_eq!(t.json("state").get("can_rescue").as_bool(), Some(there), "{slot}");
        }
        t.tool("/usr/lib/feather/update", "echo '{\"slot\":\"a\",\"state\":\"good\"}'");
        t.put("/run/feather/alerts/flash", "Started from a disk.\n");
        ops::read_versions(&t.0);
        ops::publish(&t.0).unwrap();
        assert_eq!(t.json("state").get("can_rescue").as_bool(), Some(false), "a disk has started, but QNAP's system is gone");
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
            {"name":"sdb","model":"ST1000VX000","serial":"S2","bytes":1,"state":"'$(cat $R/sdb)'","detail":"","files":'$(cat $R/files 2> /dev/null || echo false)',"other":'$(cat $R/files 2> /dev/null || echo false)'}]}';;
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
        // An old disk with files of its own, and the one in use is gone: the page has to know it, or it would call its files lost
        t.put("/files", "true");
        published(&t);
        let scan = Json::parse(&t.read("/run/feather/disks.json")).unwrap();
        assert!(["files", "other"].iter().all(|k| scan.get("disks").items()[1].get(k).as_bool() == Some(true) && scan.get("disks").items()[0].get(k).as_bool() == Some(false)));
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
    fn lost_settings_are_no_reason_to_erase_files() {
        let t = with_disks("lost");
        let plan = "disks|plan|safe|sda|sdb";
        let create = |t: &Tree, word: &str| t.run(&format!("disks|create|{}|{word}", token(t, plan)), "\n");
        t.put("/sdb", "feather");
        t.put("/run/feather/settings.lost", "");
        let said = create(&t, "ERASE").unwrap_err();
        assert!(said.contains("files are still on these disks") && t.calls().is_empty(), "{said} {:?}", t.calls());
        create(&t, "ERASE MY FILES").unwrap();
        assert_eq!(t.calls(), ["setup mirror sda:1 sdb:2 --erase-files"]);
        // Other disks, or the old half of a mirror that is in use: one word is enough
        t.put("/sdb", "foreign");
        create(&t, "ERASE").unwrap();
        t.put("/sdb", "feather");
        std::fs::remove_file(t.0.path("/run/feather/settings.lost")).unwrap();
        create(&t, "ERASE").unwrap();
        assert_eq!(t.calls().len(), 3);
        // Files of ours that are not in use: at any time, and also for a second copy
        t.put("/files", "true");
        assert!(create(&t, "ERASE").unwrap_err().contains("ERASE MY FILES"));
        t.put("/data", "ok");
        t.put("/mode", "single");
        let repair = |word: &str| t.run(&format!("disks|create|{}|{word}", token(&t, "disks|plan|repair|sdb")), "\n");
        assert!(repair("ERASE").unwrap_err().contains("ERASE MY FILES"));
        assert_eq!(t.calls().len(), 3);
        repair("ERASE MY FILES").unwrap();
        assert_eq!(t.calls().last().unwrap(), "replace sdb:2 --erase-files");
    }

    /// A new disk in the place of a dead one of two separate disks: only it is erased, and only after the same questions as everywhere
    #[test]
    fn a_new_one_of_two_separate_disks() {
        let t = with_disks("half");
        t.put("/data", "half");
        t.put("/mode", "separate");
        t.run("disks|scan", "").unwrap();
        assert_eq!(t.json("disks").get("gone").as_str(), Some("/srv/data2/"));
        let new = |word: &str| t.run(&format!("disks|create|{}|{word}", token(&t, "disks|plan|repair|sdb")), "\n");
        assert!(new("yes").unwrap_err().contains("ERASE") && t.calls().is_empty());
        // "disks" says that it is done, but nothing is open there
        assert!(new("ERASE").unwrap_err().contains("do not open"));
        assert_eq!((t.calls(), t.json("job").get("text").as_str().is_some()), (vec!["replace sdb:2".to_string()], true));
        t.put("/proc/self/mountinfo", &format!("{MOUNTED}21 1 9:1 / /srv/data2 rw,noatime - ext4 /dev/md1 rw\n"));
        new("ERASE").unwrap();
        // One with files of ours needs the longer word, and the one in use is never a choice
        t.put("/files", "true");
        assert!(new("ERASE").unwrap_err().contains("ERASE MY FILES"));
        t.put("/sdb", "member");
        assert!(t.run("disks|plan|repair|sdb", "").unwrap_err().contains("in use"));
        assert_eq!(t.calls().len(), 2);
    }

    /// The disks have died, and the owner sets up new ones. The folders are still in the settings, so they are there again, empty, for the same people
    #[test]
    fn folders_on_new_disks() {
        for (mode, data, devs, second) in [("safe", "failed", "sda|sdb", "/srv/data/Music"), ("repair", "half", "sdb", "/srv/data2/Music")] {
            let t = with_disks(&format!("new-{mode}"));
            t.put("/data", data);
            let both = format!("{MOUNTED}21 1 9:1 / /srv/data2 rw,noatime - ext4 /dev/md1 rw\n");
            t.put("/proc/self/mountinfo", &both);
            fs::create_dir_all(t.0.path("/srv/data2")).unwrap();
            t.run("share|add|Photos|anna=write", "").unwrap();
            t.run("share|add|Music|on=2|anna=read", "").unwrap();
            t.run("share|add|Kept", "").unwrap();
            t.put("/srv/data/Kept/a.jpg", "x");
            let before = t.conf();
            for f in ["/srv/data/Photos", "/srv/data2/Music"] {
                fs::remove_dir_all(t.0.path(f)).unwrap();
            }
            if mode == "safe" {
                t.put("/proc/self/mountinfo", MOUNTED);
            }
            t.run(&format!("disks|create|{}|ERASE", token(&t, &format!("disks|plan|{mode}|{devs}"))), "\n").unwrap();
            assert_eq!(t.conf(), before.replace("/srv/data2/Music", second), "{mode}");
            for f in ["/srv/data/Photos", second, "/srv/data/Kept/a.jpg"] {
                assert!(t.0.has(f), "{mode}: {f}");
            }
            assert!(mode == "repair" || !t.0.has("/srv/data2/Music"), "written where no disk is");
        }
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
        assert_eq!(t.calls(), ["setup mirror sda:1 sdb:3"]);
        let k = token(&t, "disks|plan|big|sdb|sda");
        create(&t, &k).unwrap();
        let k = token(&t, "disks|plan|single|sdb");
        create(&t, &k).unwrap();
        assert_eq!(t.calls()[1..], ["setup stripe sdb:3 sda:1", "setup single sdb:3"]);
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
        ops::button(&t.0, t.0.uptime(), &|| ()).unwrap();
        t.run("admin|setup|robin", "button\n1234567890\n").unwrap();
        t.run("setup|finish", "").unwrap();
        t.put("/data", "degraded");
        let k = token(&t, "disks|plan|repair|sdb");
        assert!(t.run(&format!("disks|create|{k}|ERASE"), "\n").unwrap_err().contains("password"));
        assert!(t.run(&format!("disks|create|{k}|ERASE"), "wrong pass\n").unwrap_err().contains("password"));
        t.run(&format!("disks|create|{k}|ERASE"), "1234567890\n").unwrap();
        assert_eq!(t.calls(), ["replace sdb:2"]);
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
        // The second one of two separate disks, while the first one is in use. Never while a mirror is
        for (mode, may) in [("single", true), ("mirror", false)] {
            t.tool("/usr/lib/feather/disks", &format!("case $1 in list) echo '{{\"data\":\"ok\",\"mode\":\"{mode}\",\"disks\":[{{\"name\":\"sda\",\"state\":\"feather\",\"detail\":\"12ab:34cd\"}}]}}';; esac"));
            assert_eq!(t.run("disks|adopt|12ab:34cd", "").is_ok(), may, "{mode}");
        }
    }

    /// Of two separate disks, the second one is opened alone, and the first one comes back later. Each has the place of the other one then
    #[test]
    fn folders_go_along_with_their_disk() {
        let t = with_disks("along");
        let both = format!("{MOUNTED}21 1 9:1 / /srv/data2 rw,noatime - ext4 /dev/md1 rw\n");
        t.put("/proc/self/mountinfo", &both);
        fs::create_dir_all(t.0.path("/srv/data2")).unwrap();
        for s in ["Photos", "Kept", "Music|on=2", "Gone|on=2"] {
            t.run(&format!("share|add|{s}|anna=write"), "").unwrap();
        }
        let path = |name: &str| t.conf().split(&format!("[{name}]")).nth(1).and_then(|s| s.lines().find_map(|l| l.trim().strip_prefix("path = ")).map(str::to_string)).unwrap();
        let disks = |data: &str| t.tool("/usr/lib/feather/disks", &format!("case $1 in list) echo '{{\"data\":\"{data}\",\"mode\":\"single\",\"disks\":[{{\"name\":\"sda\",\"state\":\"feather\",\"detail\":\"12ab:34cd\"}}]}}';; esac"));
        let has = |place: &str, names: &[&str]| {
            let _ = fs::remove_dir_all(t.0.path(place));
            names.iter().for_each(|n| fs::create_dir_all(t.0.path(&format!("{place}/{n}"))).unwrap());
        };
        has("/srv/data", &["Music"]);
        has("/srv/data2", &[]);
        t.put("/proc/self/mountinfo", MOUNTED);
        disks("failed");
        t.run("disks|adopt|12ab:34cd", "").unwrap();
        let now = || ["Photos", "Kept", "Music", "Gone"].map(|n| path(n).replace("/srv/", ""));
        assert_eq!(now(), ["data/Photos", "data/Kept", "data/Music", "data2/Gone"]);
        // The other one. "Kept" is on both, and nobody moves what is there
        has("/srv/data", &["Music", "Kept"]);
        has("/srv/data2", &["Photos", "Kept", "Music"]);
        t.put("/proc/self/mountinfo", &both);
        disks("ok");
        t.run("disks|adopt|12ab:34cd", "").unwrap();
        assert_eq!(now(), ["data2/Photos", "data/Kept", "data/Music", "data2/Gone"]);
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
        // A long message arrives as it is, and without one nobody is told to replace a disk: it may have the only copy of something
        let long = format!("Disk 2 still has files that Disk 1 could not store. {}Do not erase Disk 2.", "1. Copy them. ".repeat(50));
        t.tool("/usr/lib/feather/disks", &format!("case $1 in retry) echo '{long}' >&2; exit 1 ;; esac"));
        assert_eq!(t.run("disks|retry", "").unwrap_err(), long);
        t.tool("/usr/lib/feather/disks", "case $1 in retry) echo 'mdadm: something else' >&2; exit 1 ;; esac");
        assert!(!t.run("disks|retry", "").unwrap_err().contains("eplace"));
        // Not behind a repair that takes hours: it would hold up everything else. Another job is no reason
        t.tool("/usr/lib/feather/disks", "case $1 in retry) echo again >> $R/calls ;; esac");
        let job = t.0.try_lock("job").unwrap().unwrap();
        t.put("/run/feather/job.json", r#"{"name":"disks","state":"run","text":"Opening your data"}"#);
        let said = t.run("disks|retry", "").unwrap_err();
        assert!(said.contains("busy: Opening your data") && !t.calls().contains(&"again".to_string()), "{said}");
        t.put("/run/feather/job.json", r#"{"name":"usb","state":"run","text":"Copying"}"#);
        t.run("disks|retry", "").unwrap();
        assert!(t.calls().contains(&"again".to_string()));
        drop(job);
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
        assert!(!t.0.path("/etc/feather/mirror-check").exists(), "that one belongs to the script watch");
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

    /// 20 seconds after the last time: five within ten seconds mean something else
    fn push_button(t: &Tree) -> Res<String> {
        let at = t.0.uptime() + 20;
        t.put("/proc/uptime", &format!("{at}.0 1.0\n"));
        ops::button(&t.0, at, &|| ())
    }

    #[test]
    #[cfg(target_os = "linux")]
    fn a_copy_that_has_lost_its_service() {
        let t = Tree::new("lost-pick");
        t.tool("/usr/lib/feather/usb-pick", "echo \"pick $1\" >> $R/calls");
        crate::sticks::clear_up(&t.0);
        assert!(t.calls().is_empty(), "nothing was copied");
        t.put("/run/feather/pick.list", "Photos\0\0\0");
        t.put(ops::PICK_STOP, "");
        crate::sticks::clear_up(&t.0);
        assert_eq!(t.calls(), ["pick end"]);
        assert!(!t.0.has("/run/feather/pick.list") && !t.0.has(ops::PICK_STOP));
    }

    #[test]
    fn usb_by_itself() {
        let t = Tree::new("plugged");
        t.tool("/usr/lib/feather/settings", "echo $1 >> $R/calls");
        t.tool("/usr/lib/feather/usb-copy", r#"echo "copy $1" >> $R/calls; [ ! -e $R/answer ] || cp $R/answer $R/run/feather/usb.json; [ ! -e $R/bad ]"#);
        let copies = || t.calls().iter().filter(|c| c.starts_with("copy")).count();
        // Not without an owner, not before the end of the setup
        ops::plugged(&t.0).unwrap();
        push_button(&t).unwrap();
        t.tool("/usr/sbin/ksmbd.adduser", FAKE_ADDUSER);
        t.run("admin|setup|robin", "button\n1234567890\n").unwrap();
        ops::plugged(&t.0).unwrap();
        assert_eq!(copies(), 0);
        t.run("setup|finish", "").unwrap();
        // Nobody has chosen anything: a stick is only plugged in, and there is no folder for copies either
        assert_eq!(t.json("state").get("usb").as_str(), Some("button"));
        ops::plugged(&t.0).unwrap();
        assert!(copies() == 0 && !t.conf().contains("USB copies"));
        t.run("usb|when|plugged", "").unwrap();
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
        assert!(push_button(&t).unwrap().starts_with("Nothing new on KINGSTON."));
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
        let _ = push_button(&t);
        assert_eq!(copies(), was + 1);
    }

    #[test]
    fn usb_never_says_done_without_reason() {
        let t = Tree::new("no-reason");
        t.tool("/usr/lib/feather/usb-copy", "cp $R/answer $R/run/feather/usb.json");
        t.tool("/usr/sbin/ksmbd.adduser", FAKE_ADDUSER);
        push_button(&t).unwrap();
        t.run("admin|setup|robin", "button\n1234567890\n").unwrap();
        // Whatever the script returns: only this one word is good
        for state in ["doubt", "failed", "copying", "counting", "", "something new"] {
            t.put("/answer", &format!(r#"{{"state":"{state}","stick":"K","files":5,"changed":0,"same":0,"skipped":0,"failed":0,"message":""}}"#));
            let said = push_button(&t).unwrap_err();
            assert!(!said.contains("take it out") && t.json("usb-last").get("ok").as_bool() == Some(false), "{state}: {said}");
        }
        for (n, text) in [(1, "Copied from K: 5 files new. One link was left out."), (3, "Copied from K: 5 files new. 3 links were left out.")] {
            t.put("/answer", &format!(r#"{{"state":"done","stick":"K","files":5,"changed":0,"same":0,"skipped":{n},"failed":0,"message":""}}"#));
            assert_eq!(push_button(&t).unwrap(), format!("{text} You can take it out."));
        }
    }

    #[test]
    fn usb_stick() {
        let t = Tree::new("stick");
        // Not five times within ten seconds, that means something else
        let mut now = 100;
        let mut push = || {
            now += 20;
            t.put("/proc/uptime", &format!("{now}.0 1.0\n"));
            ops::button(&t.0, t.0.uptime(), &|| ())
        };
        push().unwrap();
        t.tool("/usr/sbin/ksmbd.adduser", FAKE_ADDUSER);
        t.run("admin|setup|robin", "button\n1234567890\n").unwrap();
        assert!(push().unwrap_err().contains("cannot copy"));
        let status = |s: &str| format!("echo '{{\"state\":\"{s}\",\"files\":12,\"skipped\":0,\"bytes\":5000,\"total\":9000,\"message\":\"\"}}' > $R/run/feather/usb.json");
        t.tool("/usr/lib/feather/usb-copy", "echo There is no USB stick. >&2; exit 1");
        assert_eq!(push().unwrap_err(), "There is no USB stick.");
        t.tool("/usr/lib/feather/usb-copy", &format!("{}; sleep 1; {}", status("copying"), status("done")));
        let said = push().unwrap();
        assert!(said.contains("12 files new") && said.contains("take it out"), "{said}");
        // Only the owner can open the copies
        assert!(t.conf().contains("[USB copies]\n\tpath = /srv/data/USB copies\n\tread only = yes\n\tvalid users = robin\n\twrite list = robin\n"), "{}", t.conf());
        push().unwrap();
        assert_eq!(t.conf().matches("[USB copies]").count(), 1);
        // After the copy it looks at everything once more, and nobody knows how long that takes
        t.tool("/usr/lib/feather/usb-copy", &format!("{}; sleep 1; cp $R/run/feather/job.json $R/job1; {}; sleep 2; cp $R/run/feather/job.json $R/job2; {}", status("copying"), status("checking"), status("done")));
        push_button(&t).unwrap();
        let job = |n: u32| Json::parse(&t.read(&format!("/job{n}"))).unwrap();
        assert_eq!(job(1).get("percent").as_u64(), Some(50));
        assert_eq!((job(2).get("percent"), job(2).get("text").as_str()), (&Json::Null, Some("Checking that everything on the USB stick was copied")));
        // The folder may get another name, the copies still belong into it
        t.run("share|rename|USB copies|Sticks", "").unwrap();
        push().unwrap();
        assert_eq!(t.conf().matches("path = /srv/data/USB copies\n").count(), 1);
    }

    /// Whoever presses the button wants everything compared. The copy by itself does less, so its "done" is no answer to that
    #[test]
    fn a_press_of_the_button_is_never_lost() {
        let t = Tree::new("press");
        t.tool("/usr/sbin/ksmbd.adduser", FAKE_ADDUSER);
        // As the real one: "new" goes on as with the button, if there was a press meanwhile
        t.tool("/usr/lib/feather/usb-copy", r#"echo "copy $1" >> $R/calls; [ "$1" != new ] || { touch $R/run/feather/usb-press; mv $R/run/feather/usb-press $R/run/feather/usb-press-done; }
            echo '{"state":"done","stick":"K","files":0,"changed":0,"same":3,"skipped":0,"failed":0,"message":""}' > $R/run/feather/usb.json"#);
        push_button(&t).unwrap();
        t.run("admin|setup|robin", "button\n1234567890\n").unwrap();
        t.run("setup|finish", "").unwrap();
        t.run("usb|when|plugged", "").unwrap();
        let copies = || t.calls().into_iter().filter(|c| c.starts_with("copy")).collect::<Vec<_>>();
        t.put("/calls", "");
        // Any other work of the page
        let work = t.0.try_lock("job").unwrap().unwrap();
        push_button(&t).unwrap();
        push_button(&t).unwrap();
        ops::asked_by_button(&t.0).unwrap();
        assert!(copies().is_empty() && t.0.has("/run/feather/usb-press"));
        drop(work);
        assert_eq!(ops::asked_by_button(&t.0).unwrap(), "Nothing new on K. You can take it out.");
        assert_eq!((copies(), t.0.has("/run/feather/usb-press")), (vec!["copy ".to_string()], false), "several presses are one");
        assert_eq!(ops::asked_by_button(&t.0).unwrap(), "");
        assert_eq!(copies().len(), 1);
        // One stick is pulled out while the button waits, and the next copy is about the other one. The first one is not forgotten
        let bad = r#"echo '{"state":"doubt","stick":"A","files":0,"changed":0,"same":0,"skipped":0,"failed":0,"message":"A was pulled out too early. Do not empty the stick yet."}' > $R/run/feather/usb.json; exit 1"#;
        let good = t.read("/usr/lib/feather/usb-copy");
        t.tool("/usr/lib/feather/usb-copy", &format!("touch $R/run/feather/usb-press; {bad}"));
        assert_eq!(ops::plugged(&t.0).unwrap_err(), "A was pulled out too early. Do not empty the stick yet.");
        t.tool("/usr/lib/feather/usb-copy", good.split_once('\n').unwrap().1);
        assert_eq!(ops::asked_by_button(&t.0).unwrap_err(), "A was pulled out too early. Nothing new on K. Do not empty the stick yet.");
        assert_eq!(t.json("usb-last").get("ok").as_bool(), Some(false));
        assert_eq!(push_button(&t).unwrap(), "Nothing new on K. You can take it out.", "said once, together with the other one");
        // "done" stands there, but the script has died after that
        t.tool("/usr/lib/feather/usb-copy", &format!("{}\nexit 137", good.split_once('\n').unwrap().1));
        assert!(push_button(&t).unwrap_err().ends_with("Do not empty the stick yet."));
        t.tool("/usr/lib/feather/usb-copy", good.split_once('\n').unwrap().1);
        // Pressed during a copy by itself: whoever has pressed hears of it, also if nothing was new
        assert_eq!(ops::plugged(&t.0).unwrap(), "Nothing new on K. You can take it out.");
    }

    /// What was wrong with the copy before a press belongs to the copy that this press starts: no other call takes it away, and it goes with that
    #[test]
    fn what_was_wrong_before_stays_with_its_press() {
        let t = Tree::new("before");
        t.tool("/usr/sbin/ksmbd.adduser", FAKE_ADDUSER);
        t.tool("/usr/lib/feather/usb-copy", "true");
        push_button(&t).unwrap();
        t.run("admin|setup|robin", "button\n1234567890\n").unwrap();
        let (press, before) = ("/run/feather/usb-press", "/run/feather/usb-before");
        // Two at once, a second press or the look every half minute: the other one has the press already, and its copy is running
        t.put(press, "");
        t.put(before, "A was pulled out too early. Do not empty the stick yet.");
        let lock = t.0.lock().unwrap();
        let env = t.0.clone();
        let second = std::thread::spawn(move || ops::asked_by_button(&env).unwrap());
        std::thread::sleep(std::time::Duration::from_millis(1500));
        fs::remove_file(t.0.path(press)).unwrap();
        drop(lock);
        assert_eq!(second.join().unwrap(), "");
        assert!(t.0.has(before), "the copy that is running needs it at its end");
        // The copy cannot even begin
        t.put(press, "");
        t.put("/proc/self/mountinfo", "");
        assert!(ops::asked_by_button(&t.0).unwrap_err().contains("not ready yet"));
        assert!(!t.0.has(before) && !t.0.has(press), "the next good copy would say an old sentence");
    }

    /// Without the folder there is no copy. That must not end in silence, and not in a try every ten seconds either
    #[test]
    fn usb_without_a_folder() {
        let t = Tree::new("nofolder");
        t.tool("/usr/sbin/ksmbd.adduser", FAKE_ADDUSER);
        t.tool("/usr/lib/feather/usb-copy", "echo \"copy $1\" >> $R/calls");
        push_button(&t).unwrap();
        t.run("admin|setup|robin", "button\n1234567890\n").unwrap();
        t.run("setup|finish", "").unwrap();
        t.run("usb|when|plugged", "").unwrap();
        t.run("share|add|usb copies", "").unwrap();
        for alone in [true, false] {
            let _ = fs::remove_file(t.0.path("/calls"));
            let _ = fs::remove_file(t.0.path("/run/feather/usb-last.json"));
            let said = if alone { ops::plugged(&t.0) } else { push_button(&t) }.unwrap_err();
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
        // The second file cannot be made: nothing is installed, and the first one does not stay
        t.put("/tmp/update.payload/in/the/way", "");
        assert!(t.run("updates|install", "").is_err());
        assert_eq!(t.calls().len(), 2, "the update was begun");
        assert!(!t.0.has("/tmp/update.img"), "a file is left");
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
        if ids().0 != 0 {
            println!("SKIPPED: only root can note what it has seen, and without that nothing is ever deleted");
            return;
        }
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
        // Nobody has noted when these came here. An older version may have put them there a moment ago
        assert_eq!(tidy(limit), 0);
        assert!(fs::symlink_metadata(bin.join("holiday/link")).is_ok(), "a link is something that somebody may want back, too");
        for f in ["old.txt", "kept/old.txt", "d/old.txt", "d/new.txt", "holiday/deep/photo"] {
            assert!(bin.join(f).exists(), "{f}");
        }
        use std::os::unix::fs::MetadataExt;
        let now = fs::metadata(t.0.path("/outside/x")).unwrap();
        assert_eq!((outside.ctime(), outside.ctime_nsec()), (now.ctime(), now.ctime_nsec()), "a link was followed");
        // Only once: it does not wait for ever. What has come since then is new again, unless somebody has noted it
        t.put("/bin/d/late.txt", "x");
        t.put("/bin/d/noted.txt", "x");
        crate::marks::set(&fs::File::open(bin.join("d")).unwrap(), b"noted.txt", Some(crate::marks::Mark::now(7))).unwrap();
        std::thread::sleep(std::time::Duration::from_millis(2100));
        assert_eq!(tidy(crate::env::now() - 1), 7);
        assert!(!bin.join("holiday").exists() && !bin.join("old.txt").exists() && !bin.join("d/noted.txt").exists() && bin.join("d/late.txt").exists());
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

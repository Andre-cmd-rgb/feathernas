//! Live numbers from `/proc`, `/sys` and `/run`. Nothing in here makes a disk move, so they can sleep. And nothing
//! waits for one: a disk that does not answer must not stop the page (see `md.rs`).

use crate::past::Raw;
use feather_common::disk::{self, Place};
use feather_common::json::Json;
use feather_common::settings::Settings;
use feather_common::shares::DATA;
use feather_common::util::read_small;
use feather_common::{health, md, obj};
use std::fs;
use std::path::{Path, PathBuf};
use std::time::UNIX_EPOCH;

/// Name and temperature of a disk
type Warm = Option<(String, Option<u64>)>;

pub struct Sys {
    pub root: PathBuf,
    pub set: Settings,
    /// Of the disks in the two bays, and when that file was written
    warm: std::sync::Mutex<(Option<std::time::SystemTime>, [Warm; 2])>,
    #[cfg(target_os = "linux")]
    pub files: crate::nas_files::NasFiles,
    #[cfg(target_os = "linux")]
    pub loads: crate::nas_downloads::NasLoads,
}

/// `(busy, total)` in clock ticks since the start
fn cpu(stat: &str) -> Option<(u64, u64)> {
    let v: Vec<u64> = stat.lines().next()?.strip_prefix("cpu ")?.split_whitespace().filter_map(|n| n.parse().ok()).collect();
    if v.len() < 5 {
        return None;
    }
    // user nice system idle iowait irq softirq steal. The two guest fields are already part of user
    let total: u64 = v.iter().take(8).sum();
    // While the processor waits for a disk it is free for others
    Some((total - v[3] - v[4], total))
}

/// `(programs, total, files)` in KB. `files` is what Linux keeps in memory to answer faster and gives back at once.
/// `Cached` would be the wrong number here: it also counts our system, which lives in memory and cannot go.
fn memory(info: &str) -> Option<(u64, u64, u64)> {
    let get = |k: &str| info.lines().find_map(|l| l.strip_prefix(k)?.split_whitespace().next()?.parse::<u64>().ok());
    let (total, free) = (get("MemTotal:")?, get("MemAvailable:")?);
    let files: u64 = ["Active(file):", "Inactive(file):", "SReclaimable:"].iter().filter_map(|k| get(k)).sum();
    Some((total.saturating_sub(free), total, files.min(free)))
}

/// Name, received and sent bytes of the network cable
fn network(dev: &str) -> Option<(String, u64, u64)> {
    let all = dev.lines().filter_map(|l| {
        let (name, rest) = l.split_once(':')?;
        let v: Vec<u64> = rest.split_whitespace().filter_map(|n| n.parse().ok()).collect();
        Some((name.trim().to_string(), *v.first()?, *v.get(8)?))
    });
    let all: Vec<_> = all.filter(|(n, ..)| n != "lo").collect();
    let wired = all.iter().position(|(n, ..)| n.starts_with("eth") || n.starts_with("en")).unwrap_or(0);
    all.into_iter().nth(wired)
}

fn array(a: &md::Array) -> Json {
    obj! {
        "name": Json::str(&a.name),
        "level": Json::str(&a.level),
        "places": Json::num(a.places),
        "working": Json::num(a.working),
        "failed": Json::Arr(a.parts.iter().filter(|p| p.failed).map(|p| Json::str(whole(&p.name))).collect()),
        "disks": Json::Arr(a.parts.iter().filter(|p| !p.failed).map(|p| Json::str(whole(&p.name))).collect()),
        "work": a.work.as_ref().map_or(Json::Null, |w| obj! {
            "kind": Json::str(&w.kind),
            "done": Json::opt(w.done),
            "minutes": Json::opt(w.minutes),
        }),
    }
}

/// `sda2` -> `sda`
fn whole(part: &str) -> &str {
    if part.starts_with("sd") { part.trim_end_matches(|c: char| c.is_ascii_digit()) } else { part }
}

#[cfg(unix)]
fn space(dir: &Path) -> Option<(u64, u64)> {
    let p = std::ffi::CString::new(std::os::unix::ffi::OsStrExt::as_bytes(dir.as_os_str())).ok()?;
    let mut s = std::mem::MaybeUninit::<libc::statvfs>::zeroed();
    // SAFETY: `p` is a valid C string and `s` is large enough.
    let s = unsafe {
        if libc::statvfs(p.as_ptr(), s.as_mut_ptr()) != 0 {
            return None;
        }
        s.assume_init()
    };
    #[allow(clippy::unnecessary_cast)]
    let (block, all, free, open) = (s.f_frsize as u64, s.f_blocks as u64, s.f_bfree as u64, s.f_bavail as u64);
    // As `df` counts: what is kept back for the system is neither used nor free
    let used = all - free;
    Some((used * block, (used + open) * block))
}

#[cfg(not(unix))]
fn space(_: &Path) -> Option<(u64, u64)> {
    None
}

/// Bytes that are free for everybody
pub fn free(dir: &Path) -> Option<u64> {
    space(dir).map(|(used, all)| all - used)
}

/// Mixes numbers into one that changes when any of them does (FNV-1a)
fn mix(h: u64, b: &[u8]) -> u64 {
    b.iter().fold(h, |h, b| (h ^ *b as u64).wrapping_mul(0x100_0000_01b3))
}

/// Files whose change means that the page should ask for `state` again
const WATCHED: [&str; 6] = ["state", "disks", "smart", "update", "check", "network.good"];

impl Sys {
    pub fn new(root: PathBuf, set: Settings) -> Sys {
        Sys {
            #[cfg(target_os = "linux")]
            files: crate::nas_files::NasFiles::new(&root),
            #[cfg(target_os = "linux")]
            loads: crate::nas_downloads::NasLoads::new(&root),
            root,
            set,
            warm: Default::default(),
        }
    }

    pub fn read(&self, abs: &str) -> String {
        read_small(&self.root.join(abs), 256 * 1024).unwrap_or_default()
    }

    fn run_file(&self, name: &str) -> PathBuf {
        self.root.join("run/feather").join(if name.contains('.') { name.to_string() } else { format!("{name}.json") })
    }

    pub fn json(&self, name: &str) -> Json {
        read_small(&self.run_file(name), 256 * 1024).ok().and_then(|t| Json::parse(&t)).unwrap_or(Json::Null)
    }

    pub fn uptime(&self) -> u64 {
        self.read("proc/uptime").split(['.', ' ']).next().and_then(|n| n.parse().ok()).unwrap_or(0)
    }

    /// Time stamp of a button press that is not older than `limit` seconds
    pub fn pressed(&self, limit: u64) -> Option<u64> {
        let at: u64 = self.read("run/feather/claim").trim().parse().ok()?;
        (self.uptime().checked_sub(at)? <= limit).then_some(at)
    }

    /// This start is not confirmed yet, and nobody has said that the page was reached
    pub fn unconfirmed(&self) -> bool {
        ["healthy", "confirmed", "reached"].iter().all(|f| !self.root.join("run/feather").join(f).exists())
    }

    /// The very first start on this NAS: without a person it goes back to QNAP's system after 15 minutes
    pub fn first_start(&self) -> bool {
        let has = |f: &str| self.root.join("run/feather").join(f).exists();
        has("first-start") && !has("confirmed")
    }

    /// No settings could be read at this start, although this NAS had some
    pub fn lost(&self) -> bool {
        self.root.join("run/feather/settings.lost").exists()
    }

    pub fn trial(&self) -> bool {
        self.run_file("network.good").exists()
    }

    fn revision(&self, arrays: &[md::Array]) -> String {
        let mut h = 0xcbf2_9ce4_8422_2325;
        for f in WATCHED {
            let t = fs::metadata(self.run_file(f)).and_then(|m| m.modified()).ok();
            // On the NAS, every time after January 2038 is one before 1970 here. It is another one after each change all the same
            let t = t.map_or(0, |t| t.duration_since(UNIX_EPOCH).unwrap_or_else(|e| e.duration()).as_nanos());
            h = mix(h, &t.to_le_bytes());
        }
        // Disks that come and go
        let mut names: Vec<_> = fs::read_dir(self.root.join("sys/block")).into_iter().flatten().flatten().map(|e| e.file_name()).collect();
        names.sort();
        for n in &names {
            h = mix(h, n.as_encoded_bytes());
            // A card in a reader comes and goes without that, and the kernel finds the parts of a stick a moment later than the stick
            let Some(dev) = n.to_str().filter(|n| n.starts_with("sd")) else { continue };
            if fs::read_link(self.root.join("sys/block").join(dev)).is_ok_and(|p| p.to_string_lossy().contains("/usb")) {
                h = mix(h, format!("{} {:?}", self.read(&format!("sys/block/{dev}/diskseq")), disk::parts(&self.root, dev)).as_bytes());
            }
        }
        for a in arrays {
            // Not the progress, that changes all the time
            h = mix(h, format!("{} {} {} {} {:?}", a.name, a.level, a.places, a.working, a.parts).as_bytes());
        }
        format!("{h:x}")
    }

    /// What the last look at the disks has found, which happens every half an hour. The file is large, so it is only read
    /// when it is a new one. A disk that sleeps is not asked, and what it had before says nothing about now
    fn warmth(&self, board: &Json) -> [Option<u64>; 2] {
        let mut warm = self.warm.lock().unwrap_or_else(|e| e.into_inner());
        let written = fs::metadata(self.run_file("smart")).and_then(|m| m.modified()).ok();
        if warm.0 != written {
            let (smart, disks) = (self.json("smart"), disk::list(&self.root, &self.set));
            let temp = |dev: &str| health::summary(smart.get("disks").items().iter().find(|j| health::device(j) == Some(dev))?).get("temp").as_u64();
            *warm = (written, [1, 2].map(|bay| disks.iter().find(|d| d.place == Place::Bay(bay)).map(|d| (d.dev.clone(), temp(&d.dev)))));
        }
        [0, 1].map(|i| {
            let (dev, temp) = warm.1[i].as_ref()?;
            temp.filter(|_| board.get("disks").get(dev).as_str() != Some("asleep"))
        })
    }

    /// What the graphs need, every 2 seconds. Nothing here asks a disk
    pub fn numbers(&self) -> Raw {
        let board = self.json("board");
        Raw {
            cpu: cpu(&self.read("proc/stat")),
            net: network(&self.read("proc/net/dev")).map(|(_, rx, tx)| (tx, rx)),
            memory: memory(&self.read("proc/meminfo")).map(|(used, all, _)| (used, all)),
            chip: board.get("temp_cpu").as_u64().filter(|t| *t > 0),
            disks: self.warmth(&board),
        }
    }

    pub fn live(&self, ms: u128) -> Json {
        let arrays = md::read(&self.root);
        let mounts = self.read("proc/self/mountinfo");
        let volumes = DATA.iter().filter(|d| mounts.lines().any(|l| l.split(' ').nth(4) == Some(d))).filter_map(|d| {
            let (used, total) = space(&self.root.join(&d[1..]))?;
            Some(Json::Arr(vec![Json::num(used), Json::num(total)]))
        });
        let net = network(&self.read("proc/net/dev")).map_or(Json::Null, |(name, rx, tx)| {
            let sys = |f: &str| self.read(&format!("sys/class/net/{name}/{f}")).trim().parse::<i64>().ok().filter(|n| *n >= 0);
            obj! { "rx": Json::num(rx), "tx": Json::num(tx), "link": Json::opt(sys("carrier")), "speed": Json::opt(sys("speed")) }
        });
        let pair = |p: Option<(u64, u64)>| p.map_or(Json::Null, |(a, b)| Json::Arr(vec![Json::num(a), Json::num(b)]));
        let board = self.json("board");
        let temp = |k: &str| Json::opt(board.get(k).as_i64().filter(|t| *t > 0));
        // "alerts": something is wrong now, and the light is red. "notes": it is over, but good to know, like a restart that
        // nobody asked for. Those in /etc stay over restarts until somebody has read them
        let lines = |dirs: &[&str]| -> Vec<Json> {
            let mut v: Vec<PathBuf> = vec![];
            for d in dirs {
                let mut files: Vec<_> = fs::read_dir(self.root.join(d)).into_iter().flatten().flatten().map(|e| e.path()).collect();
                files.sort();
                v.append(&mut files);
            }
            let first = |t: String| t.lines().next().map(|l| l.trim().to_string()).filter(|l| !l.is_empty());
            v.iter().take(10).filter_map(|p| read_small(p, 1000).ok().and_then(first)).map(Json::str).collect()
        };
        let notes = lines(&["etc/feather/notes", "run/feather/notes"]);
        let alerts = lines(&["run/feather/alerts"]);
        obj! {
            "ms": Json::num(ms),
            "up": Json::num(self.uptime()),
            "cpu": pair(cpu(&self.read("proc/stat"))),
            "memory": memory(&self.read("proc/meminfo")).map_or(Json::Null, |(a, b, c)| Json::Arr([a, b, c].map(Json::num).into())),
            "net": net,
            "volumes": Json::Arr(volumes.collect()),
            "arrays": Json::Arr(arrays.iter().map(array).collect()),
            "chip": temp("temp_cpu"),
            "fan": Json::Bool(board.get("fan_ok").as_bool() != Some(false)),
            "sleep": board.get("disks").clone(),
            // The notes are in both lists, for pages that do not know the second one
            "alerts": Json::Arr(alerts.into_iter().chain(notes.iter().cloned()).collect()),
            "notes": Json::Arr(notes),
            // Only if the system lives in the flash memory: "1 good", "2 damaged", "sda good", see flash-ctl
            "copies": read_small(&self.root.join("run/feather/copies"), 1000).map_or(Json::Null, |t| Json::Arr(t.lines().take(9).map(Json::str).collect())),
            "job": self.json("job"),
            "rev": Json::Str(self.revision(&arrays)),
        }
    }

    pub fn state(&self) -> Json {
        let smart = self.json("smart");
        let known = disk::list(&self.root, &self.set);
        let scan = renumbered(self.json("disks"), &known);
        let disks = known.into_iter().map(|d| {
            let info = smart.get("disks").items().iter().find(|j| health::device(j) == Some(&d.dev));
            // After a swap, the old values belong to another disk
            let info = info.map(health::summary).filter(|i| {
                let full = i.get("model").as_str().unwrap_or("");
                full.is_empty() || d.model.is_empty() || full.contains(d.model.as_str())
            });
            obj! {
                "dev": Json::str(&d.dev),
                "seq": Json::str(&d.seq),
                "bytes": Json::num(d.bytes),
                "model": Json::str(&d.model),
                "bay": bay(&d),
                "usb": Json::Bool(d.place == Place::Usb),
                "parts": if d.place == Place::Usb {
                    Json::Arr(disk::parts(&self.root, &d.dev).into_iter().map(|(n, bytes)| Json::Arr(vec![Json::Str(n), Json::num(bytes)])).collect())
                } else { Json::Null },
                "health": info.unwrap_or(Json::Null),
            }
        });
        obj! {
            "now": Json::num(feather_common::util::now()),
            "conf": self.json("state"),
            "disks": Json::Arr(disks.collect()),
            "scan": scan,
            "update": self.json("update"),
            // What became of the last USB stick
            "usb": self.json("usb-last"),
            "check": self.json("check").get("at").clone(),
            "trial": Json::Bool(self.trial()),
            // The bay at the left, seen from the front. Null: not known
            "left": Json::opt(self.set.left_bay()),
        }
    }
}

fn bay(d: &disk::Disk) -> Json {
    match d.place {
        Place::Bay(n) => Json::num(n),
        _ => Json::Null,
    }
}

/// `disks.json` may be older than a change of `swap_bays`: feather-ctl needs some seconds for a new one after a restart. Each disk
/// gets the number it has now, or the page would have two for the same one, and somebody could pull out the wrong disk
fn renumbered(mut scan: Json, known: &[disk::Disk]) -> Json {
    let Json::Obj(all) = &mut scan else { return scan };
    for (_, list) in all.iter_mut().filter(|(k, _)| k == "disks") {
        let Json::Arr(list) = list else { continue };
        for one in list {
            let is = |k: &str, v: &str| one.get(k).as_str() == Some(v);
            let Some(now) = known.iter().find(|d| is("dev", &d.dev) && is("seq", &d.seq)).map(bay) else { continue };
            if let Json::Obj(one) = one {
                one.iter_mut().filter(|(k, _)| k == "bay").for_each(|(_, v)| *v = now.clone());
            }
        }
    }
    scan
}

#[cfg(test)]
mod tests {
    use super::*;

    // Captured on Linux 6.18, 24 Dec 2026
    const STAT: &str = "cpu  2749203 1 761857 1001604 3699 0 18565 0 0 0\ncpu0 155007 0 51350 68238 314 0 9808 0 0 0\n";
    const NET: &str = "Inter-|   Receive                                                |  Transmit\n face |bytes    packets errs drop fifo frame compressed multicast|bytes    packets errs drop fifo colls carrier compressed\n    lo:   18766     204    0    0    0     0          0         0    18766     204    0    0    0     0       0          0\n  eth0: 530766555   29474    0    0    0     0          0       268  1771708   24262    0    0    0     0       0          0\n";

    #[test]
    fn numbers() {
        assert_eq!(cpu(STAT), Some((3529626, 4534929)));
        assert_eq!(cpu(""), None);
        assert_eq!(cpu("cpu 1 2\n"), None);
        assert_eq!(network(NET), Some(("eth0".into(), 530766555, 1771708)));
        assert_eq!(network(""), None);
        assert_eq!(memory("MemTotal:         515000 kB\nMemFree: 1 kB\nMemAvailable:     400000 kB\n"), Some((115000, 515000, 0)));
        let info = "MemTotal: 507904 kB\nMemFree: 9000 kB\nMemAvailable: 444416 kB\nBuffers: 20000 kB\nCached: 430000 kB\n\
                    Active(file): 180000 kB\nInactive(file): 210000 kB\nShmem: 30000 kB\nSReclaimable: 9000 kB\n";
        assert_eq!(memory(info), Some((63488, 507904, 399000)));
        // Never more than there is
        let info = info.replace("210000", "290000");
        assert_eq!(memory(&info).map(|(a, b, c)| (a + c, b)), Some((507904, 507904)));
        assert_eq!(memory("MemTotal: x\n"), None);
        assert_eq!((whole("sda2"), whole("sda"), whole("loop1")), ("sda", "sda", "loop1"));
    }

    fn tree(name: &str) -> (Sys, PathBuf) {
        let root = std::env::temp_dir().join(format!("featherd-{name}-{}", std::process::id()));
        let _ = fs::remove_dir_all(&root);
        (Sys::new(root.clone(), Settings::default()), root)
    }

    #[test]
    fn empty_system() {
        // No array program, no file server, no board service, nothing at all
        let (s, _) = tree("empty");
        let l = s.live(5);
        assert_eq!(Json::parse(&l.text()), Some(l.clone()));
        assert_eq!((l.get("cpu"), l.get("net")), (&Json::Null, &Json::Null));
        assert!(l.get("arrays").items().is_empty() && l.get("volumes").items().is_empty());
        let n = s.numbers();
        assert!(n.cpu.is_none() && n.net.is_none() && n.memory.is_none() && n.chip.is_none() && n.disks == [None; 2]);
        let t = s.state();
        assert_eq!(Json::parse(&t.text()), Some(t.clone()));
        assert!(t.get("disks").items().is_empty());
        assert_eq!(s.pressed(300), None);
    }

    /// The list of the last look at the disks has the numbers from before a change of the setting
    #[test]
    fn one_number_for_a_disk() {
        let (s, root) = tree("numbers");
        let put = |p: &str, t: &str| {
            let p = root.join(p);
            fs::create_dir_all(p.parent().unwrap()).unwrap();
            fs::write(p, t).unwrap();
        };
        put("sys/block/sda/size", "1953525168");
        put("sys/block/sdb/size", "1953525168");
        let entry = |d, seq, bay| format!("{{\"dev\":\"{d}\",\"seq\":\"{seq}\",\"serial\":\"S-{d}\",\"bay\":{bay}}}");
        put("run/feather/disks.json", &format!("{{\"data\":\"ok\",\"disks\":[{},{},{}]}}", entry("sdb", "", 1), entry("sda", "", 2), entry("sda", "old", 2)));
        let t = s.state();
        let bays = |list: &Json| list.items().iter().map(|d| (d.get("dev").as_str().unwrap().to_string(), d.get("bay").as_u64())).collect::<Vec<_>>();
        assert_eq!(bays(t.get("disks")), [("sda".to_string(), Some(1)), ("sdb".to_string(), Some(2))]);
        assert_eq!(bays(t.get("scan").get("disks")), [("sdb".to_string(), Some(2)), ("sda".to_string(), Some(1)), ("sda".to_string(), Some(2))], "a disk that is gone keeps its own");
        assert_eq!((t.get("scan").get("data").as_str(), t.get("scan").get("disks").items()[0].get("serial").as_str()), (Some("ok"), Some("S-sdb")));
        put("run/feather/disks.json", "[]");
        assert_eq!(s.state().get("scan"), &Json::Arr(vec![]));
    }

    #[test]
    fn whole_system() {
        let (s, root) = tree("full");
        let put = |p: &str, t: &str| {
            let p = root.join(p);
            fs::create_dir_all(p.parent().unwrap()).unwrap();
            fs::write(p, t).unwrap();
        };
        put("proc/uptime", "300.25 100.0\n");
        put("proc/stat", STAT);
        put("proc/net/dev", NET);
        put("sys/class/net/eth0/speed", "1000\n");
        for (f, v) in [("array_state", "active"), ("level", "raid1"), ("raid_disks", "2"), ("degraded", "1"), ("sync_action", "idle"), ("dev-sda2/state", "in_sync"), ("dev-sdb2/state", "faulty")] {
            put(&format!("sys/block/md1/md/{f}"), &format!("{v}\n"));
        }
        put("run/feather/alerts/smart-sda", "Disk 1 is failing.\nmore\n");
        put("run/feather/notes/last-end", "The NAS restarted by itself.\n");
        put("etc/feather/notes/repaired", "Files may be missing.\n");
        put("run/feather/board.json", "{\"temp_cpu\":55,\"temp_disk\":-1,\"fan_ok\":false,\"disks\":{\"sda\":\"asleep\"}}");
        put("run/feather/smart.json", "{\"updated\":1,\"disks\":[{\"device\":{\"name\":\"/dev/sda\"},\"model_name\":\"ST1000VX000-1CU1\",\"smart_status\":{\"passed\":true}}]}");
        put("run/feather/state.json", "{\"owner\":\"robin\"}");
        put("run/feather/update.json", "{\"online\":true,\"version\":\"2027.01.03\",\"release\":\"v0.9.1\"}");
        put("run/feather/claim", "250\n");
        for (d, m) in [("sda", "ST1000VX000-1CU1"), ("sdb", "OTHER")] {
            put(&format!("sys/block/{d}/size"), "1953525168\n");
            put(&format!("sys/block/{d}/device/model"), &format!("{m}\n"));
        }
        assert_eq!(s.live(1).get("copies"), &Json::Null);
        put("run/feather/copies", "1 good\n2 damaged\nsda good\n");
        let l = s.live(1);
        assert_eq!(l.get("copies").items(), [Json::str("1 good"), Json::str("2 damaged"), Json::str("sda good")]);
        assert_eq!(l.get("alerts").items(), [Json::str("Disk 1 is failing."), Json::str("Files may be missing."), Json::str("The NAS restarted by itself.")]);
        assert_eq!(l.get("notes").items(), [Json::str("Files may be missing."), Json::str("The NAS restarted by itself.")]);
        let n = s.numbers();
        assert_eq!((n.cpu, n.net, n.chip, n.disks), (Some((3529626, 4534929)), Some((1771708, 530766555)), Some(55), [None; 2]));
        assert!(s.unconfirmed() && !s.first_start());
        put("run/feather/first-start", "");
        assert!(s.first_start());
        for f in ["healthy", "confirmed", "reached"] {
            put(&format!("run/feather/{f}"), "");
            assert!(!s.unconfirmed(), "{f}");
            fs::remove_file(root.join("run/feather").join(f)).unwrap();
        }
        assert_eq!(l.get("arrays").items()[0].get("failed").items(), [Json::str("sdb")]);
        assert_eq!((l.get("chip").as_u64(), l.get("fan").as_bool()), (Some(55), Some(false)));
        assert_eq!(l.get("net").get("speed").as_u64(), Some(1000));
        assert_eq!(l.get("sleep").get("sda").as_str(), Some("asleep"));
        let t = s.state();
        assert_eq!(t.get("disks").items()[0].get("health").get("health").as_str(), Some("good"));
        assert_eq!(t.get("disks").items()[1].get("health"), &Json::Null);
        assert_eq!(t.get("conf").get("owner").as_str(), Some("robin"));
        assert_eq!(t.get("update").get("release").as_str(), Some("v0.9.1"));
        assert_eq!((s.pressed(300), s.pressed(10)), (Some(250), None));

        // Temperatures of the disks: sda sleeps, sdb is awake
        let disks = ["sda", "sdb"].map(|d| format!("{{\"device\":{{\"name\":\"/dev/{d}\"}},\"temperature\":{{\"current\":31}}}}")).join(",");
        put("run/feather/smart.json", &format!("{{\"updated\":2,\"disks\":[{disks}]}}"));
        fs::File::options().write(true).open(root.join("run/feather/smart.json")).unwrap().set_modified(UNIX_EPOCH).unwrap();
        assert_eq!(s.numbers().disks, [None, Some(31)]);
        put("run/feather/board.json", "{\"disks\":{\"sda\":\"awake\",\"sdb\":\"asleep\"}}");
        assert_eq!(s.numbers().disks, [Some(31), None], "without a new file");

        let before = s.live(1).get("rev").clone();
        assert_eq!(s.live(2).get("rev"), &before);
        put("sys/block/sdc/size", "0\n");
        assert_ne!(s.live(3).get("rev"), &before);
        // A new list of what is on the disks: an open page has to load everything again
        let before = s.live(4).get("rev").clone();
        put("run/feather/disks.json", "{\"disks\":[]}");
        assert_ne!(s.live(5).get("rev"), &before);
        // A half-written or broken file is no reason to fail
        put("run/feather/state.json", "{\"owner\":");
        assert_eq!(s.state().get("conf"), &Json::Null);
        fs::remove_dir_all(&root).unwrap();
    }
}

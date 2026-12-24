//! The arrays: missing disks and progress, as the kernel describes them in `/sys/block/md*/md`.
//!
//! **Not from `/proc/mdstat`.** The kernel holds a lock for that file while it waits for a disk. If one disk of
//! a mirror does not answer, everybody who reads it stands still for up to minutes, and the page with them.
//! The files used here are answered from memory.

use std::fs;
use std::path::Path;

#[derive(Debug, Clone, PartialEq, Default)]
pub struct Array {
    pub name: String,
    /// `raid1`, `raid0`, empty while inactive
    pub level: String,
    /// Places in the array and how many of them work. Both 0 for RAID 0, which has no spare copy
    pub places: u32,
    pub working: u32,
    pub parts: Vec<Part>,
    pub work: Option<Work>,
}

#[derive(Debug, Clone, PartialEq)]
pub struct Part {
    pub name: String,
    pub failed: bool,
}

#[derive(Debug, Clone, PartialEq)]
pub struct Work {
    /// `recovery`, `resync`, `check`, `repair` or `reshape`
    pub kind: String,
    /// Tenths of a percent, `None` while waiting for another array
    pub done: Option<u32>,
    pub minutes: Option<u32>,
}

/// All arrays below `root`, sorted by name
pub fn read(root: &Path) -> Vec<Array> {
    let mut v: Vec<Array> = fs::read_dir(root.join("sys/block"))
        .into_iter()
        .flatten()
        .flatten()
        .filter_map(|e| one(e.file_name().to_str().filter(|n| n.starts_with("md"))?, &e.path().join("md")))
        .collect();
    v.sort_by(|a, b| a.name.cmp(&b.name));
    v
}

fn one(name: &str, dir: &Path) -> Option<Array> {
    let get = |f: &str| fs::read_to_string(dir.join(f)).map(|t| t.trim().to_string()).unwrap_or_default();
    let mut a = Array { name: name.to_string(), ..Default::default() };
    match get("array_state").as_str() {
        "" | "clear" => return None,
        "inactive" => {}
        _ => a.level = get("level"),
    }
    // Only levels that can lose a disk have the file "degraded"
    if let Ok(missing) = get("degraded").parse::<u32>() {
        a.places = first(&get("raid_disks")).unwrap_or(0);
        a.working = a.places.saturating_sub(missing);
    }
    for e in fs::read_dir(dir).into_iter().flatten().flatten() {
        if let Some(part) = e.file_name().to_str().and_then(|n| n.strip_prefix("dev-")) {
            // "faulty" next to one of the other two: only a new bad spot that is not noted on the disk yet
            let state = get(&format!("dev-{part}/state"));
            let is = |word: &str| state.split(',').any(|w| w == word);
            let failed = is("faulty") && !is("in_sync") && !is("spare");
            a.parts.push(Part { name: part.to_string(), failed });
        }
    }
    a.parts.sort_by(|a, b| a.name.cmp(&b.name));
    let kind = match get("sync_action").as_str() {
        "" | "idle" | "frozen" => return Some(a),
        "recover" => "recovery".to_string(),
        k => k.to_string(),
    };
    // "123456 / 1953125000" sectors, "none" or "delayed"
    let at = get("sync_completed").split_once(" / ").and_then(|(d, n)| Some((d.parse::<u64>().ok()?, n.parse::<u64>().ok()?)));
    let at = at.filter(|(d, n)| *n > 0 && d <= n);
    let speed = first::<u64>(&get("sync_speed")).filter(|s| *s > 0); // KB per second
    a.work = Some(Work {
        kind,
        done: at.map(|(d, n)| (u128::from(d) * 1000 / u128::from(n)) as u32),
        minutes: at.zip(speed).and_then(|((d, n), s)| u32::try_from(((n - d) / 2).div_ceil(s).div_ceil(60)).ok()),
    });
    Some(a)
}

/// The number at the start: "2 (1)" is 2
fn first<T: std::str::FromStr>(s: &str) -> Option<T> {
    s.split(' ').next()?.parse().ok()
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::path::PathBuf;

    struct Tree(PathBuf);

    impl Drop for Tree {
        fn drop(&mut self) {
            let _ = fs::remove_dir_all(&self.0);
        }
    }

    /// files: "md1/level=raid1"
    fn tree(name: &str, files: &[&str]) -> Tree {
        let t = Tree(std::env::temp_dir().join(format!("feather-md-{name}-{}", std::process::id())));
        let _ = fs::remove_dir_all(&t.0);
        for f in files {
            let (path, text) = f.split_once('=').unwrap();
            let (md, rest) = path.split_once('/').unwrap();
            let p = t.0.join("sys/block").join(md).join("md").join(rest);
            fs::create_dir_all(p.parent().unwrap()).unwrap();
            fs::write(p, format!("{text}\n")).unwrap();
        }
        t
    }

    const MIRROR: [&str; 6] = [
        "md0/array_state=active",
        "md0/level=raid1",
        "md0/raid_disks=2",
        "md0/dev-sda2/state=in_sync",
        "md0/dev-sdb2/state=in_sync",
        "md0/sync_speed=none",
    ];

    fn mirror(name: &str, more: &[&str]) -> Array {
        let t = tree(name, &[&MIRROR[..], more].concat());
        let v = read(&t.0);
        assert_eq!(v.len(), 1);
        v[0].clone()
    }

    #[test]
    fn healthy() {
        let a = mirror("healthy", &["md0/degraded=0", "md0/sync_action=idle", "md0/sync_completed=none"]);
        assert_eq!((a.name.as_str(), a.level.as_str(), a.places, a.working), ("md0", "raid1", 2, 2));
        assert_eq!(a.work, None);
        assert_eq!(a.parts.iter().map(|p| (p.name.as_str(), p.failed)).collect::<Vec<_>>(), [("sda2", false), ("sdb2", false)]);
    }

    #[test]
    fn working() {
        let a = mirror("resync", &["md0/degraded=0", "md0/sync_action=resync", "md0/sync_completed=39680 / 614272", "md0/sync_speed=19840"]);
        assert_eq!(a.work, Some(Work { kind: "resync".into(), done: Some(64), minutes: Some(1) }));
        let a = mirror("recover", &["md0/degraded=1", "md0/sync_action=recover", "md0/sync_completed=11264 / 1951428608", "md0/sync_speed=100000"]);
        assert_eq!((a.places, a.working), (2, 1));
        // 975,708,672 KB at 100,000 KB/s are 163 minutes
        assert_eq!(a.work, Some(Work { kind: "recovery".into(), done: Some(0), minutes: Some(163) }));
        let a = mirror("delayed", &["md0/degraded=0", "md0/sync_action=check", "md0/sync_completed=delayed"]);
        assert_eq!(a.work, Some(Work { kind: "check".into(), done: None, minutes: None }));
    }

    #[test]
    fn broken() {
        let a = mirror("broken", &["md0/degraded=1", "md0/sync_action=idle", "md0/dev-sdb2/state=faulty"]);
        assert_eq!((a.places, a.working), (2, 1));
        assert!(!a.parts[0].failed && a.parts[1].failed);
        let a = mirror("spot", &["md0/degraded=0", "md0/sync_action=idle", "md0/dev-sdb2/state=faulty,in_sync,blocked,write_error"]);
        assert!(!a.parts[0].failed && !a.parts[1].failed);
        let a = mirror("gone", &["md0/degraded=1", "md0/sync_action=idle", "md0/dev-sdb2/state=faulty,blocked,write_error,want_replacement"]);
        assert!(a.parts[1].failed);
    }

    #[test]
    fn others() {
        let t = tree(
            "others",
            &[
                "md2/array_state=clear",
                "md1/array_state=inactive",
                "md1/level=raid1",
                "md1/dev-sda1/state=spare",
                "md0/array_state=clean",
                "md0/level=raid0",
                "md0/raid_disks=2",
                "sda/size=1",
            ],
        );
        let v = read(&t.0);
        assert_eq!(v.iter().map(|a| (a.name.as_str(), a.level.as_str(), a.places)).collect::<Vec<_>>(), [("md0", "raid0", 0), ("md1", "", 0)]);
        assert!(read(Path::new("/nowhere/at/all")).is_empty());
        // Nonsense is no reason to fail
        let a = mirror("odd", &["md0/degraded=9", "md0/sync_action=resync", "md0/sync_completed=9 / 0", "md0/sync_speed=-1"]);
        assert_eq!((a.working, a.work.unwrap().done), (0, None));
        let a = mirror("odd2", &["md0/degraded=x", "md0/sync_action=resync", "md0/sync_completed=9 / 3"]);
        assert_eq!((a.places, a.work.unwrap().done), (0, None));
    }
}

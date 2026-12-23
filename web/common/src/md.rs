//! `/proc/mdstat`: arrays, missing disks and progress.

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
    pub spare: bool,
}

#[derive(Debug, Clone, PartialEq)]
pub struct Work {
    /// `recovery`, `resync`, `check`, `repair` or `reshape`
    pub kind: String,
    /// Tenths of a percent, `None` while waiting for another array
    pub done: Option<u32>,
    pub minutes: Option<u32>,
}

pub fn parse(text: &str) -> Vec<Array> {
    let mut v: Vec<Array> = vec![];
    for line in text.lines() {
        if let Some((name, rest)) = line.split_once(" : ") {
            if !name.starts_with("md") || name.contains(' ') {
                continue;
            }
            let mut a = Array { name: name.to_string(), ..Default::default() };
            for w in rest.split(' ') {
                if let Some((dev, flags)) = w.split_once('[') {
                    a.parts.push(Part {
                        name: dev.to_string(),
                        failed: flags.contains("(F)"),
                        spare: flags.contains("(S)"),
                    });
                } else if w.starts_with("raid") || w == "linear" {
                    a.level = w.to_string();
                }
            }
            v.push(a);
            continue;
        }
        let Some(a) = v.last_mut().filter(|_| line.starts_with(' ')) else { continue };
        if line.contains(" blocks") {
            // "... super 1.2 [2/1] [U_]"
            for w in line.split(' ') {
                let pair = w.strip_prefix('[').and_then(|w| w.strip_suffix(']')).and_then(|w| w.split_once('/'));
                if let Some((n, up)) = pair.and_then(|(n, up)| Some((n.parse().ok()?, up.parse().ok()?))) {
                    (a.places, a.working) = (n, up);
                }
            }
        } else if let Some((left, right)) = line.split_once('=').filter(|_| !line.contains('[')) {
            // "resync=DELAYED", "resync=PENDING"
            if right.starts_with(|c: char| c.is_ascii_uppercase()) {
                a.work = Some(Work { kind: left.trim().to_string(), done: None, minutes: None });
            }
        } else if let Some((left, right)) = line.split_once("] ").and_then(|(_, r)| r.split_once('=')) {
            // "[==>....]  recovery = 12.6% (370/2929) finish=127.5min speed=33440K/sec"
            let done = right.trim_start().split('%').next().and_then(tenths);
            let minutes = right.split_once("finish=").and_then(|(_, r)| tenths(r.split("min").next()?));
            a.work = Some(Work { kind: left.trim().to_string(), done, minutes: minutes.map(|m| m.div_ceil(10)) });
        }
    }
    v
}

/// "12.6" -> 126, without floating point
fn tenths(s: &str) -> Option<u32> {
    let (a, b) = s.split_once('.').unwrap_or((s, "0"));
    let b = b.bytes().next().filter(u8::is_ascii_digit)? - b'0';
    a.parse::<u32>().ok()?.checked_mul(10)?.checked_add(b as u32)
}

#[cfg(test)]
mod tests {
    use super::*;

    // Captured on Linux 6.18 with a small test mirror on loop devices, 24 Dec 2026
    const HEAD: &str = "Personalities : [raid1] \n";
    const TAIL: &str = "      \nunused devices: <none>\n";

    fn one(body: &str) -> Array {
        let v = parse(&format!("{HEAD}{body}{TAIL}"));
        assert_eq!(v.len(), 1);
        v[0].clone()
    }

    #[test]
    fn healthy() {
        let a = one("md127 : active raid1 loop1[1] loop0[0]\n      307136 blocks super 1.0 [2/2] [UU]\n");
        assert_eq!((a.name.as_str(), a.level.as_str(), a.places, a.working), ("md127", "raid1", 2, 2));
        assert_eq!(a.work, None);
        assert_eq!(a.parts.len(), 2);
    }

    #[test]
    fn working() {
        let a = one("md127 : active raid1 loop1[1] loop0[0]\n      307136 blocks super 1.0 [2/2] [UU]\n      [=>...................]  resync =  6.3% (19840/307136) finish=0.2min speed=19840K/sec\n");
        assert_eq!(a.work, Some(Work { kind: "resync".into(), done: Some(63), minutes: Some(1) }));
        let a = one("md127 : active raid1 loop2[2] loop0[0]\n      307136 blocks super 1.0 [2/1] [U_]\n      [>....................]  recovery =  1.8% (5632/307136) finish=0.8min speed=5632K/sec\n");
        assert_eq!((a.places, a.working), (2, 1));
        assert_eq!(a.work.unwrap().done, Some(18));
    }

    #[test]
    fn broken() {
        let a = one("md127 : active raid1 loop1[1](F) loop0[0]\n      307136 blocks super 1.0 [2/1] [U_]\n");
        assert_eq!((a.places, a.working), (2, 1));
        assert!(a.parts[0].failed && !a.parts[1].failed);
        let a = one("md127 : active raid1 loop0[0]\n      307136 blocks super 1.0 [2/1] [U_]\n");
        assert_eq!(a.parts.len(), 1);
    }

    #[test]
    fn others() {
        // Forms from drivers/md/md.c that the test mirror did not show
        let v = parse(
            "Personalities : [raid1] [raid0] \nmd1 : active raid1 sdb3[1] sda3[0]\n      9 blocks super 1.2 [2/2] [UU]\n      \tresync=DELAYED\n      bitmap: 0/65 pages [0KB], 65536KB chunk\n\nmd0 : active raid0 sdb1[1] sda1[0]\n      18 blocks super 1.2 512k chunks\n      \nmd9 : inactive sda1[0](S)\n      530128 blocks\n       \nunused devices: <none>\n",
        );
        assert_eq!(v.len(), 3);
        assert_eq!(v[0].work, Some(Work { kind: "resync".into(), done: None, minutes: None }));
        assert_eq!((v[1].level.as_str(), v[1].places), ("raid0", 0));
        assert_eq!(v[2].level, "");
        assert!(v[2].parts[0].spare);
        assert!(parse("Personalities : \nunused devices: <none>\n").is_empty());
        assert!(parse("").is_empty());
        parse("md : [\nmd1 : active [/] [\n  blocks [/] [2/x]\n [ = \n ]  = %\n=\n");
    }
}

//! Which disks there are and where they sit, from `/sys` only. This never touches a disk.

use crate::settings::Settings;
use crate::util::read_small;
use crate::names;
use std::fs;
use std::path::Path;

#[derive(Debug, Clone, Copy, PartialEq, Eq, PartialOrd, Ord)]
pub enum Place {
    /// Inside the NAS, counted from 1
    Bay(u8),
    /// eSATA
    Cable,
    Usb,
}

#[derive(Debug, Clone, PartialEq)]
pub struct Disk {
    /// Kernel name, `sda`
    pub dev: String,
    /// The kernel gives every disk that is plugged in a new number
    pub seq: String,
    pub bytes: u64,
    pub model: String,
    pub place: Place,
}
/// `.../host3/target3:0:0/...` -> 3
fn host(path: &str) -> Option<u32> {
    let at = path.find("/host")? + 5;
    path[at..].split('/').next()?.parse().ok()
}

fn names_in(dir: &Path) -> impl Iterator<Item = String> {
    fs::read_dir(dir).into_iter().flatten().filter_map(|e| e.ok()?.file_name().into_string().ok())
}

/// The two bays are the two ports of the `sata_mv` controller, in the order of their numbers. This is
/// the same rule as in `boot-ctl bays`: both must mean the same disk when they say "disk 1".
fn bay_hosts(root: &Path) -> Vec<u32> {
    let dir = root.join("sys/class/scsi_host");
    let ours = |n: &String| read_small(&dir.join(n).join("proc_name"), 64).is_ok_and(|p| p.trim() == "sata_mv");
    let mut v: Vec<u32> = names_in(&dir).filter(ours).filter_map(|n| n.strip_prefix("host")?.parse().ok()).collect();
    v.sort();
    v
}

/// The first port is not always the bay that the case calls 1. The script `disk-name` reads the same setting for the messages
/// of the NAS: both must name the same disk, because somebody will pull it out
fn number(port: u8, set: &Settings) -> u8 {
    if set.swap_bays && port < 2 { 2 - port } else { port + 1 }
}

/// `None` if there is no such controller, as in an emulator. Then every disk that is not on USB counts
/// as inside, in the order of the names.
fn place(path: &str, set: &Settings, bays: &[u32]) -> Option<Place> {
    if path.contains("/usb") {
        return Some(Place::Usb);
    }
    if bays.is_empty() {
        return None;
    }
    let Some(i) = host(path).and_then(|h| bays.iter().position(|b| *b == h)) else {
        return Some(Place::Cable);
    };
    Some(Place::Bay(number(i as u8, set)))
}

pub fn list(root: &Path, set: &Settings) -> Vec<Disk> {
    let block = root.join("sys/block");
    let bays = bay_hosts(root);
    let mut v: Vec<(Disk, bool)> = vec![];
    for dev in names_in(&block).filter(|n| names::disk(n).is_ok()) {
        let dir = block.join(&dev);
        let sys = |f: &str| read_small(&dir.join(f), 4096).unwrap_or_default().trim().to_string();
        let sectors: u64 = sys("size").parse().unwrap_or(0);
        // An empty card reader has size 0
        if sectors == 0 {
            continue;
        }
        let path = fs::read_link(&dir).map(|p| p.to_string_lossy().replace('\\', "/")).unwrap_or_default();
        let known = place(&path, set, &bays);
        let d = Disk {
            seq: sys("diskseq"),
            bytes: sectors * 512,
            model: sys("device/model"),
            place: known.unwrap_or(Place::Bay(0)),
            dev,
        };
        v.push((d, known.is_some()));
    }
    v.sort_by(|a, b| a.0.dev.cmp(&b.0.dev));
    let mut port = 0;
    for (d, known) in &mut v {
        if !*known {
            d.place = Place::Bay(number(port, set));
            port += 1;
        }
    }
    let mut v: Vec<Disk> = v.into_iter().map(|(d, _)| d).collect();
    v.sort_by(|a, b| (a.place, &a.dev).cmp(&(b.place, &b.dev)));
    v
}

/// The parts of a disk, each with its size in bytes. The disk itself if it has none, as some USB sticks
pub fn parts(root: &Path, dev: &str) -> Vec<(String, u64)> {
    let dir = root.join("sys/block").join(dev);
    let size = |d: &Path| read_small(&d.join("size"), 64).ok().and_then(|t| t.trim().parse::<u64>().ok()).unwrap_or(0) * 512;
    let number = |n: &str| n.strip_prefix(dev)?.parse::<u32>().ok();
    // One that only holds others has two sectors
    let mut v: Vec<_> = names_in(&dir).filter_map(|n| Some((number(&n)?, size(&dir.join(&n)), n))).filter(|p| p.1 > 1024).collect();
    v.sort();
    if v.is_empty() { vec![(dev.into(), size(&dir))] } else { v.into_iter().map(|(_, bytes, n)| (n, bytes)).collect() }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn places() {
        let set = Settings::default();
        let ocp = "../devices/platform/ocp@f1000000";
        let bay = |n| format!("{ocp}/f1080000.sata/ata{n}/host{n}/target{n}:0:0/{n}:0:0:0/block/sda");
        // Another controller may be found first and take the lower numbers
        assert_eq!(place(&bay(2), &set, &[2, 3]), Some(Place::Bay(1)));
        assert_eq!(place(&bay(3), &set, &[2, 3]), Some(Place::Bay(2)));
        let swapped = Settings { swap_bays: true, ..Default::default() };
        assert_eq!(place(&bay(2), &swapped, &[2, 3]), Some(Place::Bay(2)));
        assert_eq!(place(&bay(3), &swapped, &[2, 3]), Some(Place::Bay(1)));
        let pci = format!("{ocp}/f1040000.pcie/pci0000:00/0000:00:01.0/ata1/host0/target0:0:0/0:0:0:0/block/sdc");
        assert_eq!(place(&pci, &set, &[2, 3]), Some(Place::Cable));
        assert_eq!(place(&pci, &set, &[]), None);
        let usb = format!("{ocp}/f1050000.ehci/usb1/1-1/1-1.2/1-1.2:1.0/host6/target6:0:0/6:0:0:0/block/sdd");
        assert_eq!(place(&usb, &set, &[2, 3]), Some(Place::Usb));
        assert_eq!(place(&usb, &set, &[]), Some(Place::Usb));
        assert_eq!(place("", &set, &[2, 3]), Some(Place::Cable));
    }

    #[test]
    fn parts_of_a_stick() {
        let root = std::env::temp_dir().join(format!("feather-parts-{}", std::process::id()));
        let put = |f: &str, sectors: u64| {
            fs::create_dir_all(root.join("sys/block").join(f)).unwrap();
            fs::write(root.join("sys/block").join(f).join("size"), format!("{sectors}\n")).unwrap();
        };
        put("sdc", 5000);
        fs::create_dir_all(root.join("sys/block/sdc/device")).unwrap();
        let all = || parts(&root, "sdc").into_iter().map(|p| format!("{} {}", p.0, p.1)).collect::<Vec<_>>();
        assert_eq!(all(), ["sdc 2560000"]);
        for (n, sectors) in [("sdc10", 100), ("sdc1", 1000), ("sdc2", 2), ("sdc5", 3000)] {
            put(&format!("sdc/{n}"), sectors);
        }
        assert_eq!(all(), ["sdc1 512000", "sdc5 1536000", "sdc10 51200"], "in their order, and none that only holds others");
        fs::remove_dir_all(&root).unwrap();
    }

    #[test]
    fn listing() {
        let root = std::env::temp_dir().join(format!("feather-disk-{}", std::process::id()));
        for (d, size) in [("sda", "1953525168"), ("sdb", "1953525168"), ("sdc", "0"), ("md1", "5"), ("sr0", "5")] {
            let p = root.join("sys/block").join(d);
            fs::create_dir_all(p.join("device")).unwrap();
            fs::write(p.join("size"), format!("{size}\n")).unwrap();
            fs::write(p.join("diskseq"), "7\n").unwrap();
            fs::write(p.join("device/model"), "ST1000VX000-1CU1\n").unwrap();
        }
        let v = list(&root, &Settings::default());
        let swapped = list(&root, &Settings { swap_bays: true, ..Default::default() });
        assert_eq!(swapped.iter().map(|d| (d.dev.as_str(), d.place)).collect::<Vec<_>>(), [("sdb", Place::Bay(1)), ("sda", Place::Bay(2))]);
        for (n, name) in [(0, "ahci"), (4, "sata_mv"), (3, "sata_mv")] {
            let p = root.join(format!("sys/class/scsi_host/host{n}"));
            fs::create_dir_all(&p).unwrap();
            fs::write(p.join("proc_name"), format!("{name}\n")).unwrap();
        }
        assert_eq!(bay_hosts(&root), [3, 4]);
        fs::remove_dir_all(&root).unwrap();
        assert_eq!(v.iter().map(|d| d.dev.as_str()).collect::<Vec<_>>(), ["sda", "sdb"]);
        assert_eq!(v[1].place, Place::Bay(2));
        assert_eq!((v[0].bytes, v[0].model.as_str(), v[0].seq.as_str()), (1000204886016, "ST1000VX000-1CU1", "7"));
        assert!(list(Path::new("/nowhere"), &Settings::default()).is_empty());
    }
}

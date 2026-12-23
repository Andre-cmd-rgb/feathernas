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

/// Parts of a device path up to `/ataN`, and that N.
fn port(path: &str) -> Option<(&str, u32)> {
    let at = path.find("/ata")?;
    let n: String = path[at + 4..].chars().take_while(char::is_ascii_digit).collect();
    Some((&path[..at], n.parse().ok()?))
}

/// `ports` lists the port numbers of the same controller.
fn place(path: &str, set: &Settings, ports: impl Fn(&str) -> Vec<u32>) -> Option<Place> {
    if path.contains("/usb") {
        return Some(Place::Usb);
    }
    let (controller, n) = port(path)?;
    if !controller.contains(&set.bay_controller) {
        return Some(Place::Cable);
    }
    let bay = ports(controller).iter().filter(|p| **p < n).count() as u8 + 1;
    Some(Place::Bay(if set.swap_bays && bay <= 2 { 3 - bay } else { bay }))
}

pub fn list(root: &Path, set: &Settings) -> Vec<Disk> {
    let block = root.join("sys/block");
    let mut v: Vec<(Disk, bool)> = vec![];
    let names = fs::read_dir(&block).into_iter().flatten().filter_map(|e| e.ok()?.file_name().into_string().ok());
    for dev in names.filter(|n| names::disk(n).is_ok()) {
        let dir = block.join(&dev);
        let sys = |f: &str| read_small(&dir.join(f), 4096).unwrap_or_default().trim().to_string();
        let sectors: u64 = sys("size").parse().unwrap_or(0);
        // An empty card reader has size 0
        if sectors == 0 {
            continue;
        }
        let path = fs::read_link(&dir).map(|p| p.to_string_lossy().replace('\\', "/")).unwrap_or_default();
        let ports = |controller: &str| -> Vec<u32> {
            // The link is relative to /sys/block
            let d = block.join(controller);
            let names = fs::read_dir(d).into_iter().flatten().filter_map(|e| e.ok()?.file_name().into_string().ok());
            names.filter_map(|n| n.strip_prefix("ata")?.parse().ok()).collect()
        };
        let known = place(&path, set, ports);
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
    // Without a port number (emulators), count in the order of the names
    let mut next = 1;
    for (d, known) in &mut v {
        if !*known {
            d.place = Place::Bay(next);
            next += 1;
        }
    }
    let mut v: Vec<Disk> = v.into_iter().map(|(d, _)| d).collect();
    v.sort_by(|a, b| (a.place, &a.dev).cmp(&(b.place, &b.dev)));
    v
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn places() {
        let set = Settings { bay_controller: "f1080000.sata".into(), ..Default::default() };
        let ocp = "../devices/platform/ocp@f1000000";
        let bay = |n| format!("{ocp}/f1080000.sata/ata{n}/host{n}/target{n}:0:0/{n}:0:0:0/block/sda");
        // The PCI controller may be found first and take the lower port numbers
        let p = |path: &str, s: &Settings| place(path, s, |_| vec![4, 3]);
        assert_eq!(p(&bay(3), &set), Some(Place::Bay(1)));
        assert_eq!(p(&bay(4), &set), Some(Place::Bay(2)));
        let swapped = Settings { swap_bays: true, ..set.clone() };
        assert_eq!(p(&bay(3), &swapped), Some(Place::Bay(2)));
        assert_eq!(p(&bay(4), &swapped), Some(Place::Bay(1)));
        let pci = format!("{ocp}/f1040000.pcie/pci0000:00/0000:00:01.0/ata1/host0/target0:0:0/0:0:0:0/block/sdc");
        assert_eq!(p(&pci, &set), Some(Place::Cable));
        assert_eq!(p(&pci, &Settings::default()), Some(Place::Bay(1)));
        let usb = format!("{ocp}/f1050000.ehci/usb1/1-1/1-1.2/1-1.2:1.0/host6/target6:0:0/6:0:0:0/block/sdd");
        assert_eq!(p(&usb, &set), Some(Place::Usb));
        assert_eq!(p("../devices/pci0/virtio0/host0/block/sda", &set), None);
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
        fs::remove_dir_all(&root).unwrap();
        assert_eq!(v.iter().map(|d| d.dev.as_str()).collect::<Vec<_>>(), ["sda", "sdb"]);
        assert_eq!(v[1].place, Place::Bay(2));
        assert_eq!((v[0].bytes, v[0].model.as_str(), v[0].seq.as_str()), (1000204886016, "ST1000VX000-1CU1", "7"));
        assert!(list(Path::new("/nowhere"), &Settings::default()).is_empty());
    }
}

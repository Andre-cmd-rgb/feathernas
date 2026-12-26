//! Our two small settings files, both `name = value` lines where `#` starts a comment.
//! `feather.conf` describes the machine: `/usr/share/feather/feather.conf` comes with the image, and
//! `/etc/feather/feather.conf` can change single lines of it. `/etc/feather/network` belongs to the
//! web page.
//! `/etc/feather/look` is a single word: the look of the page, see `look`. The same with `/etc/feather/usb`, see `usb`, and
//! `/etc/feather/signing`, see `signing`.

use crate::Res;
use std::net::Ipv4Addr;
use std::path::Path;

/// The look of the page on every NAS where nobody has chosen one. This is the only place to change it
pub const LOOK: &str = "sunset";
/// All looks. Their colours are at the top of `featherd/ui/app.css`, for light and for dark
pub const LOOKS: [&str; 2] = ["sunset", "midnight"];

/// Nothing stored, or a look that only another version knows: the standard.
pub fn look(stored: Option<&str>) -> &'static str {
    LOOKS.iter().find(|l| Some(**l) == stored.map(str::trim)).unwrap_or(&LOOK)
}

/// When a whole USB stick is copied. The button on the front always works. The first one is the standard, also on a NAS that has nothing stored:
/// a stick is only plugged in, and somebody chooses on the page what to copy
pub const USB: [&str; 2] = ["button", "plugged"];

pub fn usb(stored: Option<&str>) -> &'static str {
    USB.iter().find(|l| Some(**l) == stored.map(str::trim)).unwrap_or(&USB[0])
}

/// Which transfers of the file server have a signature: all, or only those of a device that asks for it. The first one is the standard,
/// and it also counts if the file says something else. The script `name` reads the same file
pub const SIGNING: [&str; 2] = ["always", "asked"];

pub fn signing(stored: Option<&str>) -> &'static str {
    SIGNING.iter().find(|l| Some(**l) == stored.map(str::trim)).unwrap_or(&SIGNING[0])
}

fn lines(text: &str) -> impl Iterator<Item = (usize, &str, &str)> {
    text.lines().enumerate().filter_map(|(i, l)| {
        let l = l.split('#').next().unwrap_or("").trim();
        let (k, v) = l.split_once('=').unwrap_or((l, ""));
        (!l.is_empty()).then_some((i + 1, k.trim(), v.trim()))
    })
}

#[derive(Debug, Clone, PartialEq, Default)]
pub struct Settings {
    /// Set if the first port of the disk controller is the bay that the case calls 2
    pub swap_bays: bool,
    /// Is the first port of the disk controller the left bay, seen from the front? `None`: nobody has looked yet
    pub first_is_left: Option<bool>,
    /// Set if the kernel moves deleted files to the recycle bin
    pub recycle_bin: bool,
    /// More names people use to open the page, such as `nas.example.org`
    pub hosts: Vec<String>,
}

impl Settings {
    /// Unknown or wrong lines are reported and skipped, the default stays in place.
    pub fn parse(text: &str) -> (Settings, Vec<String>) {
        let mut s = Settings::default();
        let mut bad = vec![];
        for (n, k, v) in lines(text) {
            match (k, v) {
                ("swap_bays", "yes" | "no") => s.swap_bays = v == "yes",
                ("first_bay", "left" | "right" | "unknown") => s.first_is_left = (v != "unknown").then_some(v == "left"),
                ("recycle_bin", "yes" | "no") => s.recycle_bin = v == "yes",
                ("hosts", v) => s.hosts = v.split_whitespace().map(str::to_ascii_lowercase).collect(),
                _ => bad.push(format!("feather.conf line {n}: not understood, ignored")),
            }
        }
        (s, bad)
    }

    /// The number on the case of the bay at the left, if somebody has looked
    pub fn left_bay(&self) -> Option<u8> {
        self.first_is_left.map(|left| if left == self.swap_bays { 2 } else { 1 })
    }

    pub fn load(root: &Path) -> Settings {
        let mut text = String::new();
        for dir in ["usr/share/feather", "etc/feather"] {
            text += &crate::util::read_small(&root.join(dir).join("feather.conf"), 16 * 1024).unwrap_or_default();
            text.push('\n');
        }
        let (s, bad) = Settings::parse(&text);
        for b in bad {
            crate::log!("{b}");
        }
        s
    }
}

/// How the network cable gets its address.
#[derive(Debug, Clone, PartialEq, Default)]
pub enum Net {
    #[default]
    Auto,
    Fixed { address: Ipv4Addr, prefix: u8, gateway: Option<Ipv4Addr>, dns: Option<Ipv4Addr> },
}

impl Net {
    /// `address/prefix`, gateway and name server. `-` stands for none.
    pub fn fixed(address: &str, gateway: &str, dns: &str) -> Res<Net> {
        let bad = "That is not a complete address. Example: 192.168.1.20/24";
        let (a, p) = address.split_once('/').ok_or(bad)?;
        let address: Ipv4Addr = a.parse().map_err(|_| bad)?;
        let length = "The length of the network part is a number from 8 to 30. At almost every home it is 24.";
        let prefix: u8 = p.parse().ok().filter(|p| (8..=30).contains(p)).ok_or(length)?;
        let opt = |s: &str| if s == "-" { Ok(None) } else { s.parse::<Ipv4Addr>().map(Some) };
        let gateway = opt(gateway).map_err(|_| "The router address is not right.")?;
        let dns = opt(dns).map_err(|_| "The name server address is not right.")?;

        let mask = u32::MAX << (32 - prefix);
        let n = u32::from(address);
        // Home networks only: the page is not made for the open internet
        if !(address.is_private() || address.is_link_local()) {
            return Err("Use an address of your home network, such as 192.168.1.20/24.".into());
        }
        if n & !mask == 0 || n & !mask == !mask {
            return Err("That address is reserved in its network. Choose another last number.".into());
        }
        if let Some(g) = gateway {
            if g == address {
                return Err("The router has an address of its own. It cannot be that of the NAS.".into());
            }
            if u32::from(g) & mask != n & mask {
                return Err("The router must be in the same network as the NAS.".into());
            }
        }
        if dns.is_some_and(|d| d.is_unspecified() || d.is_broadcast() || d.is_multicast()) {
            return Err("The name server address is not right.".into());
        }
        Ok(Net::Fixed { address, prefix, gateway, dns })
    }

    /// The three words `fixed` takes.
    pub fn words(&self) -> Option<[String; 3]> {
        let Net::Fixed { address, prefix, gateway, dns } = self else { return None };
        let o = |a: &Option<Ipv4Addr>| a.map_or("-".to_string(), |a| a.to_string());
        Some([format!("{address}/{prefix}"), o(gateway), o(dns)])
    }

    pub fn text(&self) -> String {
        match self.words() {
            None => "mode = auto\n".into(),
            Some([a, g, d]) => format!("mode = fixed\naddress = {a}\ngateway = {g}\ndns = {d}\n"),
        }
    }

    /// Anything that is not a complete fixed address means automatic, so the NAS stays reachable.
    pub fn parse(text: &str) -> Net {
        let get = |key: &str| lines(text).find(|(_, k, _)| *k == key).map(|(_, _, v)| v);
        if get("mode") != Some("fixed") {
            return Net::Auto;
        }
        Net::fixed(get("address").unwrap_or(""), get("gateway").unwrap_or("-"), get("dns").unwrap_or("-"))
            .unwrap_or_default()
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn usb_sticks() {
        assert_eq!((usb(None), usb(Some("plugged\n")), usb(Some("never"))), ("button", "plugged", "button"));
    }

    #[test]
    fn signatures() {
        for (stored, counts) in [(None, "always"), (Some("asked\n"), "asked"), (Some("always\n"), "always"), (Some(""), "always"), (Some("off"), "always"), (Some("asked always"), "always")] {
            assert_eq!(signing(stored), counts, "{stored:?}");
        }
    }

    #[test]
    fn looks() {
        assert!(LOOKS.contains(&LOOK));
        assert_eq!((look(None), look(Some("")), look(Some("purple"))), (LOOK, LOOK, LOOK));
        assert!(LOOKS.iter().all(|l| look(Some(&format!("{l}\n"))) == *l));
    }

    #[test]
    fn settings() {
        let (s, bad) = Settings::parse("# x\nswap_bays = yes # here\nhosts = NAS.example.org b\n");
        assert!(bad.is_empty());
        assert!(s.swap_bays && s.left_bay().is_none());
        for (text, left) in [("first_bay = left", Some(1)), ("first_bay = right", Some(2)), ("first_bay = unknown", None), ("swap_bays = yes\nfirst_bay = left", Some(2)), ("swap_bays = yes\nfirst_bay = right", Some(1))] {
            assert_eq!(Settings::parse(text).0.left_bay(), left, "{text}");
        }
        assert_eq!(Settings::parse("first_bay = top\n").1.len(), 1);
        assert_eq!(s.hosts, ["nas.example.org", "b"]);
        let (s, bad) = Settings::parse("swap_bays = maybe\nzzz\n");
        assert_eq!((s, bad.len()), (Settings::default(), 2));
    }

    #[test]
    fn network() {
        let n = Net::fixed("192.168.1.20/24", "192.168.1.1", "-").unwrap();
        assert_eq!(Net::parse(&n.text()), n);
        assert_eq!(Net::parse(&Net::Auto.text()), Net::Auto);
        assert_eq!(Net::parse("mode = fixed\naddress = nonsense\n"), Net::Auto);
        assert_eq!(Net::parse(""), Net::Auto);
        for (a, g, d) in [
            ("192.168.1.20", "-", "-"),
            ("192.168.1.0/24", "-", "-"),
            ("192.168.1.255/24", "-", "-"),
            ("192.168.1.20/31", "-", "-"),
            ("192.168.1.20/0", "-", "-"),
            ("8.8.8.8/24", "-", "-"),
            ("127.0.0.1/8", "-", "-"),
            ("192.168.1.20/24", "192.168.2.1", "-"),
            ("192.168.1.20/24", "192.168.1.20", "-"),
            ("192.168.1.20/24", "x", "-"),
            ("192.168.1.20/24", "-", "0.0.0.0"),
            ("192.168.1.20/24\n", "-", "-"),
            ("192.168.1.020/24", "-", "-"),
        ] {
            assert!(Net::fixed(a, g, d).is_err(), "{a} {g} {d}");
        }
        // It names the field that is wrong
        assert!(Net::fixed("192.168.1.20/99", "-", "-").unwrap_err().contains("length"));
        assert!(Net::fixed("192.168.1.20/24", "192.168.1.20", "-").unwrap_err().contains("of its own"));
    }
}

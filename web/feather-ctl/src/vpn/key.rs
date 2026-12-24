//! Keys of WireGuard: 32 bytes, written in base64. They never show up in a log, and their memory is overwritten.

const SIGNS: &[u8; 64] = b"ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/";

#[derive(Clone, PartialEq, Eq)]
pub struct Key(pub [u8; 32]);

impl Drop for Key {
    fn drop(&mut self) {
        for b in &mut self.0 {
            // SAFETY: `b` is a valid, exclusive reference.
            unsafe { std::ptr::write_volatile(b, 0) };
        }
    }
}

impl std::fmt::Debug for Key {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.write_str("Key")
    }
}

impl Key {
    /// Exactly one way to write each key: 43 signs and `=`. All zero is no key.
    pub fn parse(s: &str) -> Option<Key> {
        let s = s.as_bytes().strip_suffix(b"=").filter(|s| s.len() == 43)?;
        let (mut k, mut bits, mut have, mut n) = (Key([0; 32]), 0u32, 0, 0);
        for c in s {
            bits = bits << 6 | SIGNS.iter().position(|s| s == c)? as u32;
            have += 6;
            if have >= 8 {
                have -= 8;
                k.0[n] = (bits >> have) as u8;
                n += 1;
            }
        }
        (bits & 3 == 0 && k.0 != [0; 32]).then_some(k)
    }

    pub fn text(&self) -> String {
        let mut o = String::with_capacity(44);
        for c in self.0.chunks(3) {
            let n = c.iter().fold(0u32, |n, b| n << 8 | *b as u32) << (8 * (3 - c.len()));
            for i in 0..=c.len() {
                o.push(SIGNS[(n >> (18 - 6 * i)) as usize & 63] as char);
            }
        }
        o.push('=');
        o
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn there_and_back() {
        // From RFC 7748, section 6.1
        let k = Key::parse("dwdtCnMYpX08FsFyUbJmRd9ML4frwJkqsXf7pR25LCo=").unwrap();
        assert_eq!(feather_common::util::hex(&k.0), "77076d0a7318a57d3c16c17251b26645df4c2f87ebc0992ab177fba51db92c2a");
        assert_eq!(k.text(), "dwdtCnMYpX08FsFyUbJmRd9ML4frwJkqsXf7pR25LCo=");
        for i in 1..=255u8 {
            let k = Key(std::array::from_fn(|n| i.wrapping_mul(n as u8 | 1)));
            assert_eq!(Key::parse(&k.text()).unwrap(), k);
        }
        assert_eq!(format!("{k:?}"), "Key");
    }

    #[test]
    fn refused() {
        for s in [
            "", "=", "AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA=", "dwdtCnMYpX08FsFyUbJmRd9ML4frwJkqsXf7pR25LCo",
            "dwdtCnMYpX08FsFyUbJmRd9ML4frwJkqsXf7pR25LCp=", "dwdtCnMYpX08FsFyUbJmRd9ML4frwJkqsXf7pR25LC-=",
            " dwdtCnMYpX08FsFyUbJmRd9ML4frwJkqsXf7pR25LCo=", "dwdtCnMYpX08FsFyUbJmRd9ML4frwJkqsXf7pR25LCoA=",
        ] {
            assert!(Key::parse(s).is_none(), "{s}");
        }
    }
}

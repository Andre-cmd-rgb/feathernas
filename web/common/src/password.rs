//! The web page's admin password, stored as `scrypt$log2(N)$r$p$salt$hash`.
//!
//! scrypt needs a lot of memory for every guess, which hurts a graphics card much more than this
//! CPU. PBKDF2 at 1 s would be only some ten thousand rounds here, far too few.

use crate::util::{hex, random, same, unhex};
use scrypt::{scrypt, Params};
use std::time::{Duration, Instant};

const R: u32 = 8;
const P: u32 = 1;
/// 8 MB per guess at least, 32 MB at most (the NAS has 512 MB).
const MIN_LOG_N: u8 = 13;
const MAX_LOG_N: u8 = 15;
/// Checking a password should stay well below one second.
const BUDGET: Duration = Duration::from_millis(700);

fn derive(password: &str, salt: &[u8], log_n: u8, r: u32, p: u32) -> Option<[u8; 32]> {
    let mut out = [0; 32];
    scrypt(password.as_bytes(), salt, &Params::new(log_n, r, p).ok()?, &mut out).ok()?;
    Some(out)
}

/// Measures this machine and picks the largest cost that stays inside the budget.
fn cost() -> u8 {
    let t = Instant::now();
    let _ = derive("measure", b"measure", MIN_LOG_N - 1, R, P);
    let mut time = t.elapsed() * 2;
    let mut log_n = MIN_LOG_N;
    while log_n < MAX_LOG_N && time * 2 <= BUDGET {
        log_n += 1;
        time *= 2;
    }
    log_n
}

pub fn hash(password: &str) -> std::io::Result<String> {
    hash_with(password, cost())
}

pub fn hash_with(password: &str, log_n: u8) -> std::io::Result<String> {
    let mut salt = [0; 16];
    random(&mut salt)?;
    let h = derive(password, &salt, log_n, R, P).ok_or_else(|| std::io::Error::other("scrypt"))?;
    Ok(format!("scrypt${log_n}${R}${P}${}${}\n", hex(&salt), hex(&h)))
}

/// What a browser keeps after signing in, to show later that it has done so with the current password. It
/// opens nothing and cannot be turned back into the password: `stored` has a random salt in it.
pub fn mark(stored: &str) -> Option<String> {
    // At the lowest cost, scrypt is simply a hash
    derive(stored.trim_end(), b"signed in before", 1, R, P).map(|m| hex(&m))
}

/// `None` if the stored text is damaged.
pub fn check(password: &str, stored: &str) -> Option<bool> {
    let f: Vec<&str> = stored.trim_end().split('$').collect();
    let [kind, n, r, p, salt, want] = f[..] else { return None };
    let (n, r, p): (u8, u32, u32) = (n.parse().ok()?, r.parse().ok()?, p.parse().ok()?);
    // A damaged file must not make the NAS run out of memory
    if kind != "scrypt" || !(10..=16).contains(&n) || r != R || p != P {
        return None;
    }
    let (salt, want) = (unhex(salt)?, unhex(want)?);
    if salt.len() != 16 || want.len() != 32 {
        return None;
    }
    Some(same(&derive(password, &salt, n, r, p)?, &want))
}

#[cfg(test)]
mod tests {
    use super::*;

    /// Third test vector of RFC 7914, section 12
    #[test]
    fn rfc_7914() {
        let mut out = [0; 64];
        scrypt(b"pleaseletmein", b"SodiumChloride", &Params::new(14, 8, 1).unwrap(), &mut out).unwrap();
        assert_eq!(
            hex(&out),
            "7023bdcb3afd7348461c06cd81fd38ebfda8fbba904f8e3ea9b543f6545da1f2\
             d5432955613f0fcf62d49705242a9af9e61e85dc0d651e40dfcf017b45575887"
        );
    }

    #[test]
    fn round_trip() {
        let a = hash_with("correct horse", 10).unwrap();
        assert_eq!(check("correct horse", &a), Some(true));
        assert_eq!(check("correct horsf", &a), Some(false));
        assert_eq!(check("", &a), Some(false));
        let b = hash_with("correct horse", 10).unwrap();
        assert_ne!(a, b, "salt must differ");
        assert_eq!(mark(&a), mark(a.trim_end()));
        assert_ne!(mark(&a), mark(&b), "a new password ends all marks");
    }

    #[test]
    fn damaged() {
        let a = hash_with("x", 10).unwrap();
        for s in [
            "".to_string(),
            "scrypt".into(),
            a.replace("scrypt", "plain"),
            a.replace("$10$", "$30$"),
            a.replace("$8$", "$4000000000$"),
            a[..a.len() - 3].to_string(),
            a.replace('$', ":"),
        ] {
            assert_eq!(check("x", &s), None, "{s}");
        }
    }
}

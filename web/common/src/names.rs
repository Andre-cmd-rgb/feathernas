//! Checks for everything a person can type. Only plain ASCII names get through, so there are no
//! look-alike letters, no path tricks and nothing that could change the meaning of a config file.

use crate::Res;

pub const MAX_SHARE: usize = 32;
pub const MAX_USER: usize = 31;
/// ksmbd.adduser takes up to 128 bytes.
pub const MAX_PASSWORD: usize = 64;
pub const MIN_PASSWORD: usize = 8;
pub const MIN_ADMIN_PASSWORD: usize = 10;

const SHARE_RESERVED: &[&str] = &[
    // Sections with a special meaning for ksmbd or Samba
    "global", "homes", "printers", "print", "ipc", "admin",
    // Names Windows cannot open
    "con", "prn", "aux", "nul", "com0", "com1", "com2", "com3", "com4", "com5", "com6", "com7",
    "com8", "com9", "lpt0", "lpt1", "lpt2", "lpt3", "lpt4", "lpt5", "lpt6", "lpt7", "lpt8", "lpt9",
];

pub const USER_RESERVED: &[&str] = &[
    "root", "nobody", "nogroup", "guest", "anonymous", "feather", "feather-files", "daemon", "none",
];

pub fn share(s: &str) -> Res<&str> {
    if s.is_empty() {
        return Err("Give the folder a name.".into());
    }
    if s.len() > MAX_SHARE {
        return Err("That folder name is too long. Use 32 letters or fewer.".into());
    }
    let b = s.as_bytes();
    if !b.iter().all(|c| c.is_ascii_alphanumeric() || b" -_.".contains(c)) {
        return Err("Use only the letters A to Z, numbers, spaces, dots, - and _ in a folder name.".into());
    }
    if !b[0].is_ascii_alphanumeric() {
        return Err("Start the folder name with a letter or a number.".into());
    }
    if matches!(b[b.len() - 1], b' ' | b'.') || s.contains("  ") || s.contains("..") {
        return Err("A folder name cannot end with a space or a dot, or have two in a row.".into());
    }
    // Windows also reserves "con.txt" and the like
    let stem = s.split('.').next().unwrap_or(s).trim_end();
    if SHARE_RESERVED.iter().any(|r| r.eq_ignore_ascii_case(stem)) {
        return Err("That name is reserved. Choose another folder name.".into());
    }
    Ok(s)
}

pub fn user(s: &str) -> Res<&str> {
    if s.is_empty() {
        return Err("Give the person a name.".into());
    }
    if s.len() > MAX_USER {
        return Err("That name is too long. Use 31 letters or fewer.".into());
    }
    let b = s.as_bytes();
    if !b[0].is_ascii_lowercase()
        || !b.iter().all(|c| c.is_ascii_lowercase() || c.is_ascii_digit() || b"-_".contains(c))
    {
        return Err("Use small letters a to z, numbers, - and _ in the name, and start with a letter.".into());
    }
    if USER_RESERVED.contains(&s) {
        return Err("That name is reserved. Choose another one.".into());
    }
    Ok(s)
}

fn any_password(s: &str, min: usize) -> Res<&str> {
    if s.chars().any(char::is_control) {
        return Err("That password has a character that cannot be used.".into());
    }
    if s.chars().count() < min {
        return Err(if min == MIN_PASSWORD {
            "Use a password with at least 8 characters.".into()
        } else {
            "Use a password with at least 10 characters.".into()
        });
    }
    if s.len() > MAX_PASSWORD {
        return Err("That password is too long.".into());
    }
    Ok(s)
}

/// Password of a file-sharing user.
pub fn password(s: &str) -> Res<&str> {
    any_password(s, MIN_PASSWORD)
}

/// Password of this web page.
pub fn admin_password(s: &str) -> Res<&str> {
    any_password(s, MIN_ADMIN_PASSWORD)
}

/// Name of the NAS on the network. Windows allows 15 characters.
pub fn host(s: &str) -> Res<&str> {
    let b = s.as_bytes();
    if b.is_empty() || b.len() > 15 {
        return Err("Use 1 to 15 letters for the name of the NAS.".into());
    }
    let inner = b.iter().all(|c| c.is_ascii_lowercase() || c.is_ascii_digit() || *c == b'-');
    if !inner || !b[0].is_ascii_lowercase() || b[b.len() - 1] == b'-' {
        return Err("Use small letters a to z, numbers and - for the name, and start with a letter.".into());
    }
    if ["localhost", "local", "workgroup"].contains(&s) {
        return Err("That name is reserved. Choose another one.".into());
    }
    Ok(s)
}

/// Kernel name of a disk, such as `sda`.
pub fn disk(s: &str) -> Res<&str> {
    let ok = s.len() == 3 && s.starts_with("sd") && s.as_bytes()[2].is_ascii_lowercase();
    if ok { Ok(s) } else { Err("That is not a disk.".into()) }
}

/// Letters and digits of the setup code. Leaves out 0, 1, i, l and o, which are easy to mix up.
pub const CODE_ALPHABET: &[u8; 31] = b"abcdefghjkmnpqrstuvwxyz23456789";
pub const CODE_LEN: usize = 16;

/// Takes a setup code as typed and removes spaces, dashes and capitals.
pub fn setup_code(s: &str) -> Option<String> {
    if s.len() > 64 {
        return None;
    }
    let code: String =
        s.chars().filter(|c| *c != '-' && *c != ' ').map(|c| c.to_ascii_lowercase()).collect();
    let ok = code.len() == CODE_LEN && code.bytes().all(|b| CODE_ALPHABET.contains(&b));
    ok.then_some(code)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn good_shares() {
        for s in ["Photos", "a", "Family videos", "2024", "back-up_1", "v1.2", "Console"] {
            assert_eq!(share(s), Ok(s));
        }
        assert!(share(&"a".repeat(32)).is_ok());
    }

    #[test]
    fn bad_shares() {
        for s in [
            "", " ", ".", "..", "../etc", "a/b", "a\\b", "/etc", "-rf", "_x", ".hidden", "a\nb",
            "a\r", "a\0b", "a\tb", "[global]", "a]", "[a", "a;b", "a#b", "a=b", "a%b", "a$", "IPC$",
            "global", "GLOBAL", "Homes", "printers", "con", "NUL", "com1", "lpt9.txt", "con .x",
            "trailing ", "trailing.", "two  spaces", "a..b", "a,b", "a\"b", "a'b", "$(id)", "`id`",
            // Cyrillic a, full-width letter, zero-width space, right-to-left mark, combining accent
            "Ph\u{43e}tos", "\u{ff30}hotos", "Pho\u{200b}tos", "Photos\u{202e}", "e\u{301}", "Café",
        ] {
            assert!(share(s).is_err(), "{s:?} must be refused");
        }
        assert!(share(&"a".repeat(33)).is_err());
    }

    #[test]
    fn users() {
        for s in ["anna", "a", "marc-2", "tv_room"] {
            assert_eq!(user(s), Ok(s));
        }
        for s in [
            "", "Anna", "-a", "_a", "1a", "a b", "a:b", "a,b", "@users", "a\n", "root", "nobody",
            "feather-files", "\u{430}nna", "a/b", "../x", "a.b", ".no-one",
        ] {
            assert!(user(s).is_err(), "{s:?} must be refused");
        }
        assert!(user(&"a".repeat(31)).is_ok());
        assert!(user(&"a".repeat(32)).is_err());
    }

    #[test]
    fn passwords() {
        assert!(password("12345678").is_ok());
        assert!(password("p\u{e4}ssw\u{f6}rd").is_ok());
        assert!(password("1234567").is_err());
        assert!(password("12345678\n").is_err());
        assert!(password("1234\u{7f}5678").is_err());
        assert!(password(&"x".repeat(65)).is_err());
        assert!(admin_password("123456789").is_err());
        assert!(admin_password("1234567890").is_ok());
    }

    #[test]
    fn hosts_and_disks() {
        for s in ["nas", "my-nas2", "a"] {
            assert_eq!(host(s), Ok(s));
        }
        for s in ["", "NAS", "-a", "a-", "1a", "a.b", "a b", "a_b", "sixteen-letters-", "localhost", "n\u{430}s", "a\n"] {
            assert!(host(s).is_err(), "{s:?}");
        }
        assert!(disk("sda").is_ok() && disk("sdz").is_ok());
        for s in ["", "sd", "sda1", "sdaa", "../", "SDA", "hda", "md0", "sd\n", "s\u{434}"] {
            assert!(disk(s).is_err(), "{s:?}");
        }
    }

    #[test]
    fn codes() {
        assert_eq!(setup_code("ABCD-efgh jkmn-pqrs").as_deref(), Some("abcdefghjkmnpqrs"));
        for s in ["", "abcd", "abcdefghjkmnpqr0", "abcdefghjkmnpqrst", "abcdefghjkmnpqr\n"] {
            assert_eq!(setup_code(s), None);
        }
    }
}

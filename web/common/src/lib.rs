//! Code shared by `featherd` (the web page) and `feather-ctl` (the root helper).
//! Both programs check every name and command with the same functions.

pub mod cmd;
pub mod conf;
pub mod disk;
#[cfg(target_os = "linux")]
pub mod files;
pub mod health;
pub mod json;
#[cfg(target_os = "linux")]
pub mod kernel;
pub mod md;
pub mod names;
pub mod password;
pub mod rules;
pub mod settings;
pub mod shares;
pub mod tailscale;
pub mod torrents;
pub mod util;
pub mod wire;

/// An error the user can read. Always one or two short, plain sentences.
pub type Msg = std::borrow::Cow<'static, str>;
pub type Res<T> = Result<T, Msg>;

#[cfg(test)]
mod tests {
    /// Damaged files and strange input may give an error, but never a crash
    #[test]
    fn random_damage() {
        let good = [
            r#"{"a":[1,-2.5e3,null,true],"b":{"c":"x\"\\né😀"}}"#,
            "md1 : active raid1 sdb2[1](F) sda2[0]\n      9 blocks super 1.2 [2/1] [U_]\n      [=>..]  recovery = 12.6% (3/9) finish=127.5min speed=1K/sec\n",
            "[global]\n\tforce user = x ; y\n[A b]\n path = /a\nvalid users = a, b\n",
            "scrypt$10$8$1$00112233445566778899aabbccddeeff$00",
            "on = yes\nserver = https://head.example.org:8443\n",
            "mode = fixed\naddress = 192.168.1.20/24\ngateway = 192.168.1.1\ndns = -\n",
        ];
        let odd: Vec<char> = "[]{}()=:;#%/\\\"\n\r\t -.,0é\u{202e}\0".chars().collect();
        let mut seed = 7u32;
        let mut next = |n: usize| {
            seed ^= seed << 13;
            seed ^= seed >> 17;
            seed ^= seed << 5;
            seed as usize % n
        };
        for i in 0..5_000 {
            let mut t: Vec<char> = good[i % good.len()].chars().collect();
            for _ in 0..=next(5) {
                let at = next(t.len());
                match next(4) {
                    0 => t[at] = odd[next(odd.len())],
                    1 => t.insert(at, odd[next(odd.len())]),
                    2 => drop(t.remove(at)),
                    _ => t.truncate(at + 1),
                }
                if t.is_empty() {
                    t.push('x');
                }
            }
            let t: String = t.into_iter().collect();
            if let Some(j) = crate::json::Json::parse(&t) {
                assert_eq!(crate::json::Json::parse(&j.text()), Some(j));
            }
            crate::settings::Settings::parse(&t);
            crate::settings::Net::parse(&t);
            let c = crate::tailscale::Conf::parse(&t);
            let _ = c.server();
            assert_eq!(crate::tailscale::Conf::parse(&c.text()), c);
            if i % 100 == 3 {
                crate::password::check("x", &t);
            }
            let _ = crate::names::share(&t).and(crate::names::user(&t)).and(crate::names::host(&t));
            crate::names::setup_code(&t);
            let mut c = crate::conf::Conf::parse(&t);
            crate::shares::list(&c, &["a".into()]);
            // Whatever the file looked like: one change must not make a good file bad
            let was_good = c.bad_line().is_none();
            let _ = crate::shares::forget_user(&mut c, "a");
            let _ = crate::shares::add(&mut c, "New", "/srv/data/New", &[]);
            if was_good {
                assert_eq!(c.bad_line(), None, "{t:?} became {:?}", c.text());
            }
        }
    }
}

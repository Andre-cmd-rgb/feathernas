//! The page itself: one compressed file for each look, made by `build.rs` from `ui/`.

use crate::http::{Request, Response};
use feather_common::settings;

/// Look, page and ETag. They only differ in the first lines, but this way nothing has to be put together here
const PAGES: &[(&str, &[u8], &str)] = include!(concat!(env!("OUT_DIR"), "/pages.rs"));
/// The scripts of the page Downloads and of the viewer, and the fonts, each with its ETag and its name. The page asks for one of
/// them when somebody needs it for the first time
const MORE: &[(&[u8], &str, &str)] = include!(concat!(env!("OUT_DIR"), "/more.rs"));
/// Content-Security-Policy with the hashes of our scripts and one style sheet
const POLICY: &str = include_str!(concat!(env!("OUT_DIR"), "/policy.txt"));

/// `look` is what the NAS has stored.
pub fn answer(r: &Request, look: Option<&str>) -> Response {
    let look = settings::look(look);
    let (_, page, etag) = PAGES.iter().find(|p| p.0 == look).unwrap_or(&PAGES[0]);
    let headers = format!(
        "Content-Security-Policy: {POLICY}\r\nETag: {etag}\r\nCache-Control: no-cache\r\nContent-Encoding: gzip\r\n\
         Permissions-Policy: camera=(), geolocation=(), microphone=()\r\n"
    );
    if r.known.as_deref() == Some(etag) {
        let headers = headers.replace("Content-Encoding: gzip\r\n", "");
        return Response { status: 304, headers, ..Default::default() };
    }
    Response { status: 200, kind: "text/html; charset=utf-8", headers, body: (*page).into(), ..Default::default() }
}

/// `/downloads-CONTENT.js`, `/viewer-CONTENT.js` and the fonts, `None` for the name of another version. There is nothing secret in
/// them, so like the page they need no session
pub fn second(r: &Request) -> Option<Response> {
    let (body, etag, _) = *MORE.iter().find(|m| r.path == m.2)?;
    let headers = format!("ETag: {etag}\r\nCache-Control: max-age=31536000, immutable\r\n");
    if r.known.as_deref() == Some(etag) {
        return Some(Response { status: 304, headers, ..Default::default() });
    }
    // They are packed already
    if r.path.ends_with(".woff2") {
        return Some(Response { status: 200, kind: "font/woff2", headers, body: body.into(), ..Default::default() });
    }
    let headers = headers + "Content-Encoding: gzip\r\n";
    Some(Response { status: 200, kind: "text/javascript; charset=utf-8", headers, body: body.into(), ..Default::default() })
}

#[cfg(test)]
mod tests {
    use super::*;
    use feather_common::names;

    /// Contrast of two colours as WCAG 2 defines it
    fn contrast(a: &str, b: &str) -> f64 {
        let light = |c: &str| {
            let part = |i: usize| {
                let v = u8::from_str_radix(&c[i..i + 2], 16).unwrap() as f64 / 255.0;
                if v <= 0.04045 { v / 12.92 } else { ((v + 0.055) / 1.055).powf(2.4) }
            };
            0.2126 * part(1) + 0.7152 * part(3) + 0.0722 * part(5)
        };
        let (a, b) = (light(a), light(b));
        (a.max(b) + 0.05) / (a.min(b) + 0.05)
    }

    #[test]
    fn colours_are_easy_to_read() {
        let css = include_str!("../ui/app.css");
        for (look, dark) in settings::LOOKS.iter().flat_map(|l| [(l, false), (l, true)]) {
            let theme = format!("{look}, {}", if dark { "dark" } else { "light" });
            let start = format!("[data-look={look}] {{\n{}--page: ", if dark { "    " } else { "  " });
            let b = css.split(&start).nth(1).and_then(|b| b.split('}').next()).unwrap_or_else(|| panic!("no colours for {theme}"));
            let c = |n: &str| {
                if n == "page" {
                    return b[..7].to_string();
                }
                if n == "white" {
                    return "#ffffff".to_string();
                }
                let l = b.lines().find_map(|l| l.trim().strip_prefix("--")?.strip_prefix(n)?.strip_prefix(": "));
                l.unwrap_or_else(|| panic!("{n}")).trim_end_matches(';').to_string()
            };
            let text = [
                ("text", "card"), ("text", "page"), ("text", "fill"), ("text", "bad-fill"), ("soft", "card"),
                ("soft", "fill"), ("soft", "page"), ("main", "card"), ("main", "fill"), ("white", "solid"),
                ("card", "bad"), ("card", "text"), ("bad", "card"), ("bad", "fill"), ("bad", "bad-fill"), ("warn", "card"),
                ("warn", "page"), ("main", "page"), ("good", "card"), ("soft", "bad-fill"), ("text", "pick"),
            ];
            let marks = [("edge", "card"), ("edge", "fill"), ("edge", "page"), ("bad", "page"), ("good", "page"), ("down", "card"), ("down", "fill"), ("up", "card"), ("good", "card"), ("warn", "fill"), ("solid", "card")];
            for (want, pairs) in [(4.5, &text[..]), (3.0, &marks[..])] {
                for (x, y) in pairs {
                    let k = contrast(&c(x), &c(y));
                    assert!(k >= want, "{theme}: {x} on {y} is {k:.2}, needs {want}");
                }
            }
        }
    }

    /// A power cut during a start can bring up QNAP's system, and its setup would erase the disks
    #[test]
    fn says_what_to_do_with_a_qnap_page() {
        let js = include_str!("../ui/app.js");
        let text = "If you ever see a QNAP page, do not set anything up there. Unplug the NAS and plug it in again.";
        assert!(js.contains(&format!("const QNAP_PAGE = '{text}';")));
        for place in ["function stepDone()", "function settings()"] {
            let body = js.split_once(place).unwrap().1.split("\n}\n").next().unwrap();
            assert!(body.contains("QNAP_PAGE"), "missing in {place}");
        }
    }

    #[test]
    fn refuses_the_same_names_as_the_nas() {
        let list = names::USER_RESERVED.join(" ");
        assert!(include_str!("../ui/app.js").contains(&format!("const RESERVED = '{list}'.split(' ');")));
    }

    #[test]
    fn page() {
        assert!(!POLICY.contains("unsafe") && POLICY.contains("script-src 'sha256-") && POLICY.contains("style-src 'sha256-"));
        for look in settings::LOOKS {
            let a = answer(&Request::default(), Some(look));
            assert_eq!(a.status, 200);
            assert_eq!(&a.body[..2], [0x1f, 0x8b]);
            assert!(a.body.len() < 64_000, "the page must stay under 64 KB, it has {}", a.body.len());
            let etag = a.headers.split("ETag: ").nth(1).unwrap().split('\r').next().unwrap();
            let r = Request { known: Some(etag.into()), ..Default::default() };
            let a = answer(&r, Some(look));
            assert_eq!((a.status, a.body.len()), (304, 0));
            // Whoever has another look in the cache gets the new one
            assert!(settings::LOOKS.iter().all(|l| *l == look || answer(&r, Some(l)).status == 200));
        }
    }

    #[test]
    fn scripts_for_later() {
        // The page, Downloads, the viewer, copying from a stick, Tailscale, the steps for a broken disk, and the styles
        assert_eq!(POLICY.matches("'sha256-").count(), 7);
        assert!(POLICY.contains("; connect-src 'self'; img-src 'self' data:; media-src 'self'; font-src 'self'; base-uri 'none'; "), "{POLICY}");
        assert!(POLICY.starts_with("default-src 'none'; ") && POLICY.ends_with("trusted-types second"));
        let ask = |path: &str, known: Option<&str>| second(&Request { path: path.into(), known: known.map(Into::into), ..Default::default() });
        assert_eq!(MORE.len(), 7);
        for (n, start) in ["/downloads-", "/viewer-", "/stick-", "/tailscale-", "/repair-"].iter().enumerate() {
            let (body, etag, name) = MORE[n];
            assert!(name.starts_with(start) && include_str!("../ui/app.js").contains(&format!("'{start}@MORE@.js'")), "{name}");
            let a = ask(name, None).unwrap();
            assert_eq!((a.status, a.kind, &a.body[..2]), (200, "text/javascript; charset=utf-8", &[0x1f, 0x8b][..]));
            assert_eq!(&a.body[..], body);
            assert!(a.body.len() < 20_000, "{name} has {}", a.body.len());
            let a = ask(name, Some(etag)).unwrap();
            assert_eq!((a.status, a.body.len()), (304, 0));
            // The name of another version gets nothing, never this one
            assert!(ask(&format!("{start}0000000000000000.js"), None).is_none() && ask(&start.replace('-', ".js"), None).is_none());
        }
    }

    #[test]
    fn fonts() {
        for (body, etag, name) in &MORE[5..] {
            let ask = |known: Option<&str>| second(&Request { path: (*name).into(), known: known.map(Into::into), ..Default::default() }).unwrap();
            let a = ask(None);
            assert_eq!((a.status, a.kind, &a.body[..4]), (200, "font/woff2", &b"wOF2"[..]));
            assert!(!a.headers.contains("gzip") && body.len() < 24_000, "{name} has {}", body.len());
            assert_eq!(ask(Some(etag)).status, 304);
        }
    }

    /// A look that is missing here would be shown as another one
    #[test]
    fn looks() {
        let mut names: Vec<&str> = PAGES.iter().map(|p| p.0).collect();
        names.sort_by_key(|n| settings::LOOKS.iter().position(|l| l == n));
        assert_eq!(names, settings::LOOKS);
        assert!(include_str!("../ui/app.js").contains(&format!("const LOOKS = [{}];", settings::LOOKS.map(|l| format!("'{l}'")).join(", "))));
        for look in [None, Some(""), Some("purple")] {
            assert_eq!(answer(&Request::default(), look).headers, answer(&Request::default(), Some(settings::LOOK)).headers);
        }
    }
}

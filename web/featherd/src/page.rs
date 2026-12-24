//! The page itself: one compressed file, made by `build.rs` from `ui/`.

use crate::http::{Request, Response};

const PAGE: &[u8] = include_bytes!(concat!(env!("OUT_DIR"), "/page.gz"));
/// Content-Security-Policy with the hashes of our one script and one style sheet
const POLICY: &str = include_str!(concat!(env!("OUT_DIR"), "/policy.txt"));
const ETAG: &str = include_str!(concat!(env!("OUT_DIR"), "/etag.txt"));

pub fn answer(r: &Request) -> Response {
    let headers = format!(
        "Content-Security-Policy: {POLICY}\r\nETag: {ETAG}\r\nCache-Control: no-cache\r\nContent-Encoding: gzip\r\n\
         Permissions-Policy: camera=(), geolocation=(), microphone=()\r\n"
    );
    if r.known.as_deref() == Some(ETAG) {
        let headers = headers.replace("Content-Encoding: gzip\r\n", "");
        return Response { status: 304, headers, ..Default::default() };
    }
    Response { status: 200, kind: "text/html; charset=utf-8", headers, body: PAGE.into(), ..Default::default() }
}

#[cfg(test)]
mod tests {
    use super::*;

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
        let blocks: Vec<&str> = css.split(":root {").skip(1).map(|b| b.split('}').next().unwrap()).collect();
        assert_eq!(blocks.len(), 2, "light and dark");
        for (theme, b) in ["light", "dark"].iter().zip(blocks) {
            let c = |n: &str| {
                let l = b.lines().find_map(|l| l.trim().strip_prefix("--")?.strip_prefix(n)?.strip_prefix(": "));
                l.unwrap_or_else(|| panic!("{n}")).trim_end_matches(';').to_string()
            };
            let text = [
                ("text", "card"), ("text", "page"), ("text", "fill"), ("text", "bad-fill"), ("soft", "card"),
                ("soft", "fill"), ("soft", "page"), ("main", "card"), ("main", "fill"), ("on-main", "main"),
                ("card", "bad"), ("card", "text"), ("bad", "card"), ("bad", "fill"), ("bad", "bad-fill"), ("warn", "card"),
                ("warn", "page"), ("main", "page"), ("good", "card"), ("soft", "bad-fill"),
            ];
            let marks = [("edge", "card"), ("edge", "fill"), ("edge", "page"), ("bad", "page"), ("good", "page"), ("down", "card"), ("down", "fill"), ("up", "card"), ("good", "card"), ("warn", "fill")];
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
    fn page() {
        let a = answer(&Request::default());
        assert_eq!(a.status, 200);
        assert_eq!(&a.body[..2], [0x1f, 0x8b]);
        assert!(a.body.len() < 48_000, "the page must stay under 48 KB, it has {}", a.body.len());
        assert!(!POLICY.contains("unsafe") && POLICY.contains("script-src 'sha256-") && POLICY.contains("style-src 'sha256-"));
        let r = Request { known: Some(ETAG.into()), ..Default::default() };
        let a = answer(&r);
        assert_eq!((a.status, a.body.len()), (304, 0));
    }
}

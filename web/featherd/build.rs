//! Puts `ui/index.html`, `app.css` and `app.js` into one file for each look, compresses them and writes the content
//! security policy with the hashes of script and style. No other tools are needed. The page Downloads is a second script, which
//! the first one loads when somebody opens it. Its hash is in the same policy, so nothing else could run in its place,
//! and in its name, so that a page never gets the one of another version.

use sha2::{Digest, Sha256};
use std::{env, fs, path::Path};

fn read(name: &str) -> String {
    println!("cargo:rerun-if-changed=ui/{name}");
    fs::read_to_string(Path::new("ui").join(name)).unwrap().replace('\r', "")
}

/// Drops indentation, empty lines and lines that are only a comment. So no text in the sources may
/// span several lines.
fn slim(s: &str, comment: &str) -> String {
    let keep = |l: &&str| !l.is_empty() && !l.starts_with(comment);
    s.lines().map(str::trim).filter(keep).collect::<Vec<_>>().join("\n")
}

/// Style sheets also lose the spaces that only people need. Not in texts between quotation marks
fn tight(css: &str) -> String {
    let mut o = String::with_capacity(css.len());
    for (i, part) in css.split('"').enumerate() {
        if i > 0 {
            o.push('"');
        }
        if i % 2 == 1 {
            o.push_str(part);
            continue;
        }
        let mut p = part.replace('\n', "");
        for (a, b) in [(" {", "{"), ("{ ", "{"), (" }", "}"), ("; ", ";"), (": ", ":"), (", ", ","), (";}", "}")] {
            p = p.replace(a, b);
        }
        o.push_str(&p);
    }
    o
}

fn base64(b: &[u8]) -> String {
    const A: &[u8; 64] = b"ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/";
    let mut o = String::new();
    for c in b.chunks(3) {
        let n = (c[0] as u32) << 16 | (*c.get(1).unwrap_or(&0) as u32) << 8 | *c.get(2).unwrap_or(&0) as u32;
        for i in 0..4 {
            o.push(if i <= c.len() { A[(n >> (18 - 6 * i)) as usize & 63] as char } else { '=' });
        }
    }
    o
}

/// A colour of a look without its `#`. For each look, `app.css` has a block for light and then one for dark
fn colour<'a>(css: &'a str, look: &str, dark: usize, name: &str) -> &'a str {
    let block = css.split(&format!("[data-look={look}]{{--page:")).nth(1 + dark).and_then(|b| b.split('}').next());
    let value = block.and_then(|b| b.split(&format!(";--{name}:#")).nth(1)?.split(';').next());
    value.unwrap_or_else(|| panic!("app.css has no --{name} for {look}"))
}

/// Tries harder than gzip: 5 % smaller, and any browser can read it. Returns the ETag
fn pack(text: &str, to: &Path) -> String {
    let mut gz = vec![];
    zopfli::compress(zopfli::Options::default(), zopfli::Format::Gzip, text.as_bytes(), &mut gz).unwrap();
    fs::write(to, &gz).unwrap();
    format!("\"{}\"", Sha256::digest(&gz)[..8].iter().map(|b| format!("{b:02x}")).collect::<String>())
}

/// The script of the page Downloads, with its styles as a text in it. What belongs to the VPN has files of its own
fn second() -> String {
    println!("cargo:rerun-if-changed=ui");
    let css = tight(&slim(&read("downloads.css"), "/*"));
    let mut js = format!("const SECOND = {css:?};\n");
    for name in ["seal.js", "vpnfile.js", "downloads.js"] {
        if Path::new("ui").join(name).exists() {
            js += &slim(&read(name), "//");
            js.push('\n');
        }
    }
    js
}

fn main() {
    let css = tight(&slim(&read("app.css"), "/*"));
    assert!(!css.contains("*/"), "each line of a comment in app.css begins with /*, or the rule after it is lost");
    let more = second();
    let name: String = Sha256::digest(more.as_bytes())[..8].iter().map(|b| format!("{b:02x}")).collect();
    let js = slim(&read("app.js"), "//");
    assert_eq!(js.matches("@MORE@").count(), 1);
    let js = js.replace("@MORE@", &name);
    assert!(!css.contains("</") && !js.contains("</"), "this would end the tag early");
    let html = slim(&read("index.html"), "<!--");
    let out = env::var("OUT_DIR").unwrap();
    let out = Path::new(&out);

    let hash = |s: &str| base64(&Sha256::digest(s.as_bytes()));
    let policy = format!(
        "default-src 'none'; script-src 'sha256-{}' 'sha256-{}'; style-src 'sha256-{}'; connect-src 'self'; img-src data:; \
         base-uri 'none'; form-action 'none'; frame-ancestors 'none'; require-trusted-types-for 'script'; trusted-types second",
        hash(&js),
        hash(&more),
        hash(&css)
    );
    let tag = pack(&more, &out.join("downloads.gz"));
    fs::write(out.join("downloads.rs"), format!("(include_bytes!(\"downloads.gz\"), {tag:?}, \"/downloads-{name}.js\")")).unwrap();

    fs::write(out.join("policy.txt"), policy).unwrap();

    // One ready page for each look, so that the first thing anybody sees has the right colours
    let mut looks: Vec<&str> = css.split("[data-look=").skip(1).filter_map(|s| s.split(']').next()).collect();
    looks.sort();
    looks.dedup();
    let mut pages = String::from("&[");
    for look in looks {
        let page = html.replace("@LOOK@", look).replace("@ICON@", colour(&css, look, 0, "main"));
        let page = page.replace("@LIGHT@", colour(&css, look, 0, "card")).replace("@DARK@", colour(&css, look, 1, "card"));
        let page = page.replace("@CSS@", &css).replace("@JS@", &js);
        assert!(page.contains(&css) && page.contains(&js));
        let tag = pack(&page, &out.join(format!("{look}.gz")));
        pages += &format!("({look:?}, include_bytes!(\"{look}.gz\"), {tag:?}), ");
    }
    fs::write(out.join("pages.rs"), pages + "]").unwrap();
}

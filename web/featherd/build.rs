//! Puts `ui/index.html`, `app.css` and `app.js` into one file for each look, compresses them and writes the content
//! security policy with the hashes of script and style. No other tools are needed. The page Downloads, the viewer for pictures, videos and
//! texts, copying from a USB stick, the window for Tailscale and the steps for a broken disk are scripts of their own, which the first one loads when somebody needs them.
//! Their hashes are in the same policy, so nothing else could run in their place, and in their names, so that a page never gets the one of
//! another version.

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
    format!("\"{}\"", name_of(&gz))
}

/// The scripts that are loaded later: the name, what the styles are called in it, and its files. What belongs to the VPN has files
/// of its own, and so has the window that asks for a folder: two of them need it
const MORE: [(&str, &str, &[&str], &[&str]); 5] = [
    ("downloads", "SECOND", &["downloads.css", "picker.css"], &["seal.js", "vpnfile.js", "picker.js", "downloads.js"]),
    ("viewer", "VIEWER", &["viewer.css"], &["viewer.js"]),
    ("stick", "STICK", &["picker.css"], &["picker.js", "stick.js"]),
    ("tailscale", "TAILSCALE", &["tailscale.css"], &["tailscale.js"]),
    ("repair", "REPAIR", &[], &["repair.js"]),
];

/// The fonts in `ui/fonts`. The page is the same on every device with them, and also without the internet
const FONTS: [&str; 2] = ["geist", "mono"];

/// The beginning of what a file is called by: its content
fn name_of(content: &[u8]) -> String {
    Sha256::digest(content)[..8].iter().map(|b| format!("{b:02x}")).collect()
}

/// One of them, with its styles as a text in it
fn script(styles: &str, sheets: &[&str], files: &[&str]) -> String {
    let css: String = sheets.iter().map(|f| tight(&slim(&read(f), "/*"))).collect();
    assert!(!css.contains("*/"), "each line of a comment in {sheets:?} begins with /*, or the rule after it is lost");
    let mut js = format!("const {styles} = {css:?};\n");
    for file in files {
        if Path::new("ui").join(file).exists() {
            js += &slim(&read(file), "//");
            js.push('\n');
        }
    }
    js
}

fn main() {
    println!("cargo:rerun-if-changed=ui");
    let mut css = tight(&slim(&read("app.css"), "/*"));
    assert!(!css.contains("*/"), "each line of a comment in app.css begins with /*, or the rule after it is lost");
    let mut js = slim(&read("app.js"), "//");
    let html = slim(&read("index.html"), "<!--");
    let out = env::var("OUT_DIR").unwrap();
    let out = Path::new(&out);
    let hash = |s: &str| base64(&Sha256::digest(s.as_bytes()));

    let (mut hashes, mut list) = (String::new(), String::from("&["));
    for (name, styles, sheets, files) in MORE {
        let text = script(styles, sheets, files);
        let (before, after) = (format!("/{name}-@MORE@.js"), format!("/{name}-{}.js", name_of(text.as_bytes())));
        assert_eq!(js.matches(&before).count(), 1, "app.js has to name {before} once");
        js = js.replace(&before, &after);
        hashes += &format!(" 'sha256-{}'", hash(&text));
        let tag = pack(&text, &out.join(format!("{name}.gz")));
        list += &format!("(include_bytes!(\"{name}.gz\"), {tag:?}, {after:?}), ");
    }
    let mut html = html;
    for name in FONTS {
        let font = fs::read(format!("ui/fonts/{name}.woff2")).unwrap();
        let (before, content) = (format!("/{name}-@FONT@.woff2"), name_of(&font));
        let after = format!("/{name}-{content}.woff2");
        assert_eq!(css.matches(&before).count(), 1, "app.css has to name {before} once");
        css = css.replace(&before, &after);
        html = html.replace(&before, &after);
        fs::write(out.join(format!("{name}.woff2")), &font).unwrap();
        list += &format!("(include_bytes!(\"{name}.woff2\"), {:?}, {after:?}), ", format!("\"{content}\""));
    }
    fs::write(out.join("more.rs"), list + "]").unwrap();
    assert!(!css.contains("@FONT@") && !html.contains("@FONT@"));
    assert!(!js.contains("@MORE@") && !css.contains("</") && !js.contains("</"), "this would end the tag early");

    // Pictures, videos and fonts may only come from the NAS. The page shows nothing from anywhere else
    let policy = format!(
        "default-src 'none'; script-src 'sha256-{}'{hashes}; style-src 'sha256-{}'; connect-src 'self'; img-src 'self' data:; media-src 'self'; font-src 'self'; \
         base-uri 'none'; form-action 'none'; frame-ancestors 'none'; require-trusted-types-for 'script'; trusted-types second",
        hash(&js),
        hash(&css)
    );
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

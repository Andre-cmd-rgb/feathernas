//! A small JSON reader and writer. Numbers stay text, so the CPU's missing floating point unit
//! does not matter and large counters keep every digit.

use std::fmt::Write;

#[derive(Debug, Clone, PartialEq, Default)]
pub enum Json {
    #[default]
    Null,
    Bool(bool),
    Num(String),
    Str(String),
    Arr(Vec<Json>),
    Obj(Vec<(String, Json)>),
}

const MAX_DEPTH: u32 = 16;

impl Json {
    pub fn parse(s: &str) -> Option<Json> {
        let mut p = Parser { b: s.as_bytes(), s, i: 0 };
        let v = p.value(0)?;
        p.space();
        (p.i == p.b.len()).then_some(v)
    }

    pub fn str(s: impl Into<String>) -> Json {
        Json::Str(s.into())
    }

    pub fn num(n: impl std::fmt::Display) -> Json {
        Json::Num(n.to_string())
    }

    pub fn opt(n: Option<impl std::fmt::Display>) -> Json {
        n.map_or(Json::Null, Json::num)
    }

    pub fn opt_str(s: Option<impl Into<String>>) -> Json {
        s.map_or(Json::Null, Json::str)
    }

    pub fn get(&self, key: &str) -> &Json {
        match self {
            Json::Obj(o) => o.iter().find(|(k, _)| k == key).map_or(&Json::Null, |(_, v)| v),
            _ => &Json::Null,
        }
    }

    pub fn items(&self) -> &[Json] {
        match self {
            Json::Arr(a) => a,
            _ => &[],
        }
    }

    pub fn as_str(&self) -> Option<&str> {
        match self {
            Json::Str(s) => Some(s),
            _ => None,
        }
    }

    pub fn as_u64(&self) -> Option<u64> {
        match self {
            Json::Num(n) => n.parse().ok(),
            _ => None,
        }
    }

    pub fn as_i64(&self) -> Option<i64> {
        match self {
            Json::Num(n) => n.parse().ok(),
            _ => None,
        }
    }

    pub fn as_bool(&self) -> Option<bool> {
        match self {
            Json::Bool(b) => Some(*b),
            _ => None,
        }
    }

    pub fn write(&self, o: &mut String) {
        match self {
            Json::Null => o.push_str("null"),
            Json::Bool(b) => o.push_str(if *b { "true" } else { "false" }),
            Json::Num(n) => o.push_str(n),
            Json::Str(s) => quote(s, o),
            Json::Arr(a) => {
                o.push('[');
                for (i, v) in a.iter().enumerate() {
                    if i > 0 {
                        o.push(',');
                    }
                    v.write(o);
                }
                o.push(']');
            }
            Json::Obj(a) => {
                o.push('{');
                for (i, (k, v)) in a.iter().enumerate() {
                    if i > 0 {
                        o.push(',');
                    }
                    quote(k, o);
                    o.push(':');
                    v.write(o);
                }
                o.push('}');
            }
        }
    }

    pub fn text(&self) -> String {
        let mut o = String::new();
        self.write(&mut o);
        o
    }
}

/// Builds an object: `obj! { "a": Json::num(1) }`
#[macro_export]
macro_rules! obj {
    ($($k:literal : $v:expr),* $(,)?) => {
        $crate::json::Json::Obj(vec![$(($k.to_string(), $v)),*])
    };
}

/// Also escapes `<`, `>`, `&` and the two line separators, so the text is safe even inside HTML.
pub fn quote(s: &str, o: &mut String) {
    o.push('"');
    for c in s.chars() {
        match c {
            '"' => o.push_str("\\\""),
            '\\' => o.push_str("\\\\"),
            '\n' => o.push_str("\\n"),
            c if (c as u32) < 0x20 || matches!(c, '<' | '>' | '&' | '\u{7f}' | '\u{2028}' | '\u{2029}') => {
                let _ = write!(o, "\\u{:04x}", c as u32);
            }
            c => o.push(c),
        }
    }
    o.push('"');
}

struct Parser<'a> {
    b: &'a [u8],
    s: &'a str,
    i: usize,
}

impl Parser<'_> {
    fn space(&mut self) {
        while self.b.get(self.i).is_some_and(|c| b" \t\r\n".contains(c)) {
            self.i += 1;
        }
    }

    fn eat(&mut self, c: u8) -> bool {
        self.space();
        let hit = self.b.get(self.i) == Some(&c);
        self.i += hit as usize;
        hit
    }

    fn word(&mut self, w: &str, v: Json) -> Option<Json> {
        self.b[self.i..].starts_with(w.as_bytes()).then(|| {
            self.i += w.len();
            v
        })
    }

    fn value(&mut self, depth: u32) -> Option<Json> {
        if depth > MAX_DEPTH {
            return None;
        }
        self.space();
        match self.b.get(self.i)? {
            b'n' => self.word("null", Json::Null),
            b't' => self.word("true", Json::Bool(true)),
            b'f' => self.word("false", Json::Bool(false)),
            b'"' => self.string().map(Json::Str),
            b'[' => {
                self.i += 1;
                let mut a = vec![];
                if self.eat(b']') {
                    return Some(Json::Arr(a));
                }
                loop {
                    a.push(self.value(depth + 1)?);
                    if self.eat(b']') {
                        return Some(Json::Arr(a));
                    }
                    if !self.eat(b',') {
                        return None;
                    }
                }
            }
            b'{' => {
                self.i += 1;
                let mut a = vec![];
                if self.eat(b'}') {
                    return Some(Json::Obj(a));
                }
                loop {
                    self.space();
                    let k = self.string()?;
                    if !self.eat(b':') {
                        return None;
                    }
                    a.push((k, self.value(depth + 1)?));
                    if self.eat(b'}') {
                        return Some(Json::Obj(a));
                    }
                    if !self.eat(b',') {
                        return None;
                    }
                }
            }
            _ => self.number(),
        }
    }

    fn number(&mut self) -> Option<Json> {
        let start = self.i;
        let digits = |p: &mut Self| {
            let from = p.i;
            while p.b.get(p.i).is_some_and(u8::is_ascii_digit) {
                p.i += 1;
            }
            p.i > from
        };
        if self.b.get(self.i) == Some(&b'-') {
            self.i += 1;
        }
        let zero = self.b.get(self.i) == Some(&b'0');
        let first = self.i;
        if !digits(self) || (zero && self.i > first + 1) {
            return None;
        }
        if self.b.get(self.i) == Some(&b'.') {
            self.i += 1;
            if !digits(self) {
                return None;
            }
        }
        if matches!(self.b.get(self.i), Some(b'e' | b'E')) {
            self.i += 1;
            if matches!(self.b.get(self.i), Some(b'+' | b'-')) {
                self.i += 1;
            }
            if !digits(self) {
                return None;
            }
        }
        Some(Json::Num(self.s[start..self.i].to_string()))
    }

    fn string(&mut self) -> Option<String> {
        if self.b.get(self.i) != Some(&b'"') {
            return None;
        }
        self.i += 1;
        let mut o = String::new();
        loop {
            let from = self.i;
            while !matches!(self.b.get(self.i)?, b'"' | b'\\' | 0..=0x1f) {
                self.i += 1;
            }
            o.push_str(&self.s[from..self.i]);
            let c = self.b[self.i];
            self.i += 1;
            match c {
                b'"' => return Some(o),
                b'\\' => {
                    let e = *self.b.get(self.i)?;
                    self.i += 1;
                    o.push(match e {
                        b'"' | b'\\' | b'/' => e as char,
                        b'b' => '\u{8}',
                        b'f' => '\u{c}',
                        b'n' => '\n',
                        b'r' => '\r',
                        b't' => '\t',
                        b'u' => self.unicode()?,
                        _ => return None,
                    });
                }
                _ => return None,
            }
        }
    }

    fn hex4(&mut self) -> Option<u32> {
        let h = self.b.get(self.i..self.i + 4)?;
        if !h.iter().all(u8::is_ascii_hexdigit) {
            return None;
        }
        self.i += 4;
        u32::from_str_radix(std::str::from_utf8(h).ok()?, 16).ok()
    }

    fn unicode(&mut self) -> Option<char> {
        let hi = self.hex4()?;
        if !(0xd800..0xdc00).contains(&hi) {
            return char::from_u32(hi);
        }
        if !self.b[self.i..].starts_with(b"\\u") {
            return None;
        }
        self.i += 2;
        let lo = self.hex4()?;
        if !(0xdc00..0xe000).contains(&lo) {
            return None;
        }
        char::from_u32(0x10000 + ((hi - 0xd800) << 10) + (lo - 0xdc00))
    }
}

/// A name of a file, whatever bytes are in it. One that is not a part of UTF-8 becomes `\udc80` to `\udcff`, which UTF-8
/// cannot contain, so nothing gets lost.
pub fn quote_name(n: &[u8], o: &mut String) {
    if let Ok(s) = std::str::from_utf8(n) {
        return quote(s, o);
    }
    let mut part = String::new();
    o.push('"');
    for c in n.utf8_chunks() {
        part.clear();
        quote(c.valid(), &mut part);
        o.push_str(&part[1..part.len() - 1]);
        for b in c.invalid() {
            let _ = write!(o, "\\udc{b:02x}");
        }
    }
    o.push('"');
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn names_survive() {
        let q = |n: &[u8]| {
            let mut o = String::new();
            quote_name(n, &mut o);
            o
        };
        assert_eq!(q(b"a\"b"), "\"a\\\"b\"");
        assert_eq!(q(b"\xff<b>\n\xc3"), "\"\\udcff\\u003cb\\u003e\\n\\udcc3\"");
        assert_eq!(q("ä😀".as_bytes()), "\"ä😀\"");
        // A lone surrogate written as UTF-8 is not UTF-8, so it cannot be mixed up with a strange byte
        assert_eq!(q(b"\xed\xb2\x80"), "\"\\udced\\udcb2\\udc80\"");
    }

    #[test]
    fn round_trip() {
        let t = r#"{"a":[1,-2.5e3,null,true,false],"b":{"c":"x\"\\\n\u00e9"},"d":[],"e":{}}"#;
        let v = Json::parse(t).unwrap();
        assert_eq!(Json::parse(&v.text()), Some(v.clone()));
        assert_eq!(v.get("b").get("c").as_str(), Some("x\"\\\n\u{e9}"));
        assert_eq!(v.get("a").items().len(), 5);
        assert_eq!(v.get("nope").get("deeper"), &Json::Null);
        assert_eq!(Json::parse("18446744073709551615").unwrap().as_u64(), Some(u64::MAX));
        assert_eq!(Json::parse(r#""\ud83d\ude00""#).unwrap().as_str(), Some("\u{1f600}"));
    }

    #[test]
    fn malformed() {
        for t in [
            "", "{", "[1,]", "{\"a\"}", "{\"a\":1,}", "01", "1.", "-", "nul", "\"a", "\"\\x\"", "[1 2]",
            "1 2", "\"\n\"", "\"\\ud83d\"", "\"\\u12\"", "\"\\u+123\"", "'a'", "\"\\", "{1:2}",
        ] {
            assert_eq!(Json::parse(t), None, "{t:?}");
        }
        assert_eq!(Json::parse(&"[".repeat(100_000)), None);
    }

    #[test]
    fn output_is_safe_in_html() {
        let mut o = String::new();
        quote("</script><b>&\u{2028}\u{1}", &mut o);
        assert_eq!(o, r#""\u003c/script\u003e\u003cb\u003e\u0026\u2028\u0001""#);
    }
}

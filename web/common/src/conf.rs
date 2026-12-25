//! Edits `ksmbd.conf` without touching anything it was not asked to change: comments, order and
//! unknown settings stay. Follows the rules of the real parser in ksmbd-tools 3.5
//! (`tools/config_parser.c`):
//! - `;` and `#` start a comment anywhere in a line
//! - section names and keys ignore case, a section that appears twice is merged
//! - the first value that is not empty wins
//! - one invalid line makes ksmbd refuse the whole file

use crate::Res;

#[derive(Debug, Clone, PartialEq)]
pub struct Conf {
    lines: Vec<String>,
}

enum Line<'a> {
    Nothing,
    Section(&'a str),
    Value(&'a str, &'a str),
    Bad,
}

fn space(c: char) -> bool {
    c == ' ' || c == '\t'
}

fn uncomment(s: &str) -> &str {
    s.find([';', '#']).map_or(s, |i| &s[..i])
}

fn classify(line: &str) -> Line<'_> {
    let l = line.trim_start_matches(space);
    if uncomment(l).is_empty() {
        return Line::Nothing;
    }
    // ksmbd refuses control characters, also the \r of a file saved on Windows
    if uncomment(l).chars().any(|c| c.is_ascii_control() && c != '\t') {
        return Line::Bad;
    }
    if let Some(rest) = l.strip_prefix('[') {
        if let Some((name, after)) = rest.split_once(']') {
            let clean = !name.is_empty() && name.len() < 64 && !name.contains('[');
            if clean && uncomment(after.trim_start_matches(space)).is_empty() {
                return Line::Section(name);
            }
        }
    }
    match uncomment(l).split_once('=') {
        Some((k, v)) if !k.is_empty() => Line::Value(k.trim_matches(space), v.trim_matches(space)),
        _ => Line::Bad,
    }
}

/// The name in a line that begins a section. Every look at a value asks all lines this, and the lists of names in the others are long
fn section(line: &str) -> Option<&str> {
    match line.trim_start_matches(space).starts_with('[').then(|| classify(line)) {
        Some(Line::Section(n)) => Some(n),
        _ => None,
    }
}

fn same_name(a: &str, b: &str) -> bool {
    a.to_lowercase() == b.to_lowercase()
}

/// A value goes into the file only if it cannot end the line or start a comment.
fn clean(v: &str) -> Res<()> {
    if v.chars().any(|c| c.is_control() || c == ';' || c == '#') || v.trim() != v {
        return Err("That value cannot be stored in the file-sharing settings.".into());
    }
    Ok(())
}

impl Conf {
    pub fn parse(text: &str) -> Conf {
        Conf { lines: text.split_terminator('\n').map(str::to_string).collect() }
    }

    pub fn text(&self) -> String {
        let mut s = self.lines.join("\n");
        if !self.lines.is_empty() {
            s.push('\n');
        }
        s
    }

    /// Number of the first line ksmbd would refuse, if any.
    pub fn bad_line(&self) -> Option<usize> {
        let mut section = false;
        self.lines
            .iter()
            .position(|l| match classify(l) {
                Line::Bad => true,
                Line::Section(_) => {
                    section = true;
                    false
                }
                Line::Value(..) => !section,
                Line::Nothing => false,
            })
            .map(|i| i + 1)
    }

    /// Section names in file order, each once.
    pub fn sections(&self) -> Vec<&str> {
        let mut v: Vec<&str> = vec![];
        for l in &self.lines {
            if let Some(n) = section(l) {
                if !v.iter().any(|x| same_name(x, n)) {
                    v.push(n);
                }
            }
        }
        v
    }

    pub fn has(&self, section: &str) -> bool {
        self.sections().iter().any(|s| same_name(s, section))
    }

    /// Line numbers that belong to a section, without its header.
    fn body(&self, section: &str) -> Vec<usize> {
        let mut inside = false;
        let mut v = vec![];
        for (i, l) in self.lines.iter().enumerate() {
            match self::section(l) {
                Some(n) => inside = same_name(n, section),
                None if inside => v.push(i),
                None => {}
            }
        }
        v
    }

    /// The value ksmbd would use, or `None` if the key is missing or empty.
    pub fn get(&self, section: &str, key: &str) -> Option<&str> {
        self.body(section).into_iter().find_map(|i| match classify(&self.lines[i]) {
            Line::Value(k, v) if k.eq_ignore_ascii_case(key) && !v.is_empty() => Some(v),
            _ => None,
        })
    }

    pub fn unset(&mut self, section: &str, key: &str) {
        for i in self.body(section).into_iter().rev() {
            if matches!(classify(&self.lines[i]), Line::Value(k, _) if k.eq_ignore_ascii_case(key)) {
                self.lines.remove(i);
            }
        }
    }

    pub fn set(&mut self, section: &str, key: &str, value: &str) -> Res<()> {
        clean(value)?;
        let hits: Vec<usize> = self
            .body(section)
            .into_iter()
            .filter(|i| matches!(classify(&self.lines[*i]), Line::Value(k, _) if k.eq_ignore_ascii_case(key)))
            .collect();
        let line = format!("\t{key} = {value}");
        if let Some((first, rest)) = hits.split_first() {
            for i in rest.iter().rev() {
                self.lines.remove(*i);
            }
            self.lines[*first] = line;
            return Ok(());
        }
        // After the last setting of the section, so that blank lines and comments in front of the
        // next section stay in front of it
        let at = self
            .body(section)
            .into_iter()
            .rev()
            .find(|i| matches!(classify(&self.lines[*i]), Line::Value(..)))
            .or_else(|| self.header(section))
            .ok_or("That folder does not exist.")?;
        self.lines.insert(at + 1, line);
        Ok(())
    }

    fn header(&self, section: &str) -> Option<usize> {
        self.lines.iter().position(|l| matches!(classify(l), Line::Section(n) if same_name(n, section)))
    }

    pub fn add(&mut self, section: &str, values: &[(&str, &str)]) -> Res<()> {
        clean(section)?;
        if section.is_empty() || section.contains(['[', ']']) || self.has(section) {
            return Err("That name cannot be used.".into());
        }
        if self.lines.last().is_some_and(|l| !l.trim().is_empty()) {
            self.lines.push(String::new());
        }
        self.lines.push(format!("[{section}]"));
        for (k, v) in values {
            self.set(section, k, v)?;
        }
        Ok(())
    }

    pub fn rename(&mut self, old: &str, new: &str) -> Res<()> {
        clean(new)?;
        if new.is_empty() || new.contains(['[', ']']) || (self.has(new) && !same_name(old, new)) {
            return Err("That name cannot be used.".into());
        }
        for l in &mut self.lines {
            if matches!(classify(l), Line::Section(n) if same_name(n, old)) {
                *l = format!("[{new}]");
            }
        }
        Ok(())
    }

    /// Removes a section. Comments after its last setting stay, they may belong to the next one.
    pub fn remove(&mut self, section: &str) {
        while let Some(start) = self.header(section) {
            let mut end = start;
            for (i, l) in self.lines.iter().enumerate().skip(start + 1) {
                match classify(l) {
                    Line::Section(_) => break,
                    Line::Nothing => {}
                    _ => end = i,
                }
            }
            self.lines.drain(start..=end);
            let blank = |l: Option<&String>| l.is_none_or(|l| l.trim().is_empty());
            if start > 0 && blank(self.lines.get(start - 1)) && blank(self.lines.get(start)) {
                self.lines.remove(start - 1);
            }
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    const SAMPLE: &str = "; featherNAS\n[global]\n\tworkgroup = WORKGROUP\n\tnetbios name = nas ; shown in Windows\n\n# family\n[Photos]\n\tpath = /srv/data/Photos\n\tRead Only = yes\n\tvalid users =\n\tvalid users = anna marc\n\n; keep this note\n[Music]\n\tpath=/srv/data/Music\n";

    #[test]
    fn untouched_text_round_trips() {
        for t in [SAMPLE, "", "\n", "\n\n[a]\n", "[a]\n x = 1\n\n\n# end\n"] {
            assert_eq!(Conf::parse(t).text(), t);
        }
        // A missing last newline is added
        assert_eq!(Conf::parse("[a]").text(), "[a]\n");
    }

    #[test]
    fn reads_like_ksmbd() {
        let c = Conf::parse(SAMPLE);
        assert_eq!(c.sections(), ["global", "Photos", "Music"]);
        assert_eq!(c.get("GLOBAL", "NetBIOS name"), Some("nas"));
        assert_eq!(c.get("photos", "read only"), Some("yes"));
        assert_eq!(c.get("Photos", "valid users"), Some("anna marc"));
        assert_eq!(c.get("Music", "path"), Some("/srv/data/Music"));
        assert_eq!(c.get("Music", "valid users"), None);
        assert_eq!(c.bad_line(), None);
        // The first value wins, and a section given twice is one section
        let c = Conf::parse("[A]\nx = 1\nx = 2\n[b]\n[a]\nx = 3\ny = 4\n");
        assert_eq!((c.get("a", "x"), c.get("a", "y")), (Some("1"), Some("4")));
        assert_eq!(c.sections(), ["A", "b"]);
    }

    #[test]
    fn finds_lines_ksmbd_refuses() {
        for (t, n) in [
            ("[a]\nhello\n", 2),
            ("x = 1\n[a]\n", 1),
            ("[a]\n\n= 1\n", 3),
            ("[a]\nx = 1\r\n", 2),
            ("[a] b\n", 1),
            ("[a\n", 1),
        ] {
            assert_eq!(Conf::parse(t).bad_line(), Some(n), "{t:?}");
        }
        assert_eq!(Conf::parse("[a] ; fine\n\tx = \n").bad_line(), None);
    }

    #[test]
    fn set_changes_one_line() {
        let mut c = Conf::parse(SAMPLE);
        c.set("photos", "Valid users", "anna").unwrap();
        assert_eq!(
            c.text(),
            SAMPLE.replace("\tvalid users =\n\tvalid users = anna marc\n", "\tValid users = anna\n")
        );
        let mut c = Conf::parse(SAMPLE);
        c.set("Photos", "write list", "anna").unwrap();
        assert_eq!(c.text(), SAMPLE.replace("anna marc\n", "anna marc\n\twrite list = anna\n"));
        let mut c = Conf::parse(SAMPLE);
        c.unset("Photos", "valid users");
        assert_eq!(c.get("Photos", "valid users"), None);
        assert!(c.set("nope", "a", "b").is_err());
    }

    #[test]
    fn add_rename_remove() {
        let mut c = Conf::parse(SAMPLE);
        c.add("Backup", &[("path", "/srv/data/Backup"), ("read only", "yes")]).unwrap();
        assert_eq!(c.text(), format!("{SAMPLE}\n[Backup]\n\tpath = /srv/data/Backup\n\tread only = yes\n"));
        assert!(c.add("backup", &[]).is_err());
        c.remove("BACKUP");
        assert_eq!(c.text().trim_end(), SAMPLE.trim_end());

        let mut c = Conf::parse(SAMPLE);
        c.rename("photos", "Pictures").unwrap();
        assert_eq!(c.text(), SAMPLE.replace("[Photos]", "[Pictures]"));
        assert!(c.rename("Pictures", "music").is_err());
        c.rename("Pictures", "PICTURES").unwrap();

        let mut c = Conf::parse(SAMPLE);
        c.remove("Photos");
        assert!(c.text().contains("; keep this note\n[Music]"));
        assert!(!c.text().contains("anna"));
        assert_eq!(c.sections(), ["global", "Music"]);
        assert_eq!(c.bad_line(), None);
    }

    #[test]
    fn nothing_can_break_out_of_a_line() {
        let mut c = Conf::parse(SAMPLE);
        for v in ["a\n[evil]", "a\r", "a;b", "a#b", " a", "a "] {
            assert!(c.set("Photos", "comment", v).is_err());
            assert!(c.add(v, &[]).is_err());
            assert!(c.rename("Photos", v).is_err());
        }
        assert!(c.add("a]\n[b", &[]).is_err());
        assert!(c.rename("Photos", "a]").is_err());
        assert_eq!(c.text(), SAMPLE);
    }
}

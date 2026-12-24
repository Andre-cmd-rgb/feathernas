//! How `featherd` talks to `feather-ctl serve` over a Unix socket: a list of arguments and the
//! text for stdin, each with its length in front. No shell and no quoting anywhere.
//!
//! Request:  `FTHR1` count(u8) { len(u16) bytes }* len(u16) stdin
//! Answer:   code(u8) len(u16) text

use std::io::{self, Read, Write};

const MAGIC: &[u8; 5] = b"FTHR1";
const MAX_ARGS: usize = 72;
/// Also a whole sentence (`note read TEXT`) or the path of a folder (`folder access SHARE PATH`)
const MAX_ARG: usize = 4000;
/// Passwords, or the file of a VPN provider with a seal around it
const MAX_STDIN: usize = 7500;
const MAX_ANSWER: usize = 4096;

fn bad(m: &str) -> io::Error {
    io::Error::new(io::ErrorKind::InvalidData, m)
}

fn put(o: &mut Vec<u8>, s: &str, max: usize) -> io::Result<()> {
    if s.len() > max {
        return Err(bad("too long"));
    }
    o.extend((s.len() as u16).to_be_bytes());
    o.extend(s.as_bytes());
    Ok(())
}

fn take(r: &mut impl Read, max: usize) -> io::Result<String> {
    let mut n = [0; 2];
    r.read_exact(&mut n)?;
    let n = u16::from_be_bytes(n) as usize;
    if n > max {
        return Err(bad("too long"));
    }
    let mut b = vec![0; n];
    r.read_exact(&mut b)?;
    String::from_utf8(b).map_err(|_| bad("not text"))
}

pub fn send_request(w: &mut impl Write, args: &[String], stdin: &str) -> io::Result<()> {
    if args.len() > MAX_ARGS {
        return Err(bad("too many arguments"));
    }
    let mut o = MAGIC.to_vec();
    o.push(args.len() as u8);
    for a in args {
        put(&mut o, a, MAX_ARG)?;
    }
    put(&mut o, stdin, MAX_STDIN)?;
    let res = w.write_all(&o);
    // The buffer may hold a password
    for b in &mut o {
        // SAFETY: `b` is a valid, exclusive reference.
        unsafe { std::ptr::write_volatile(b, 0) };
    }
    res
}

pub fn read_request(r: &mut impl Read) -> io::Result<(Vec<String>, String)> {
    let mut head = [0; 6];
    r.read_exact(&mut head)?;
    if &head[..5] != MAGIC || head[5] as usize > MAX_ARGS {
        return Err(bad("not a request"));
    }
    let args = (0..head[5]).map(|_| take(r, MAX_ARG)).collect::<io::Result<_>>()?;
    Ok((args, take(r, MAX_STDIN)?))
}

pub fn send_answer(w: &mut impl Write, ok: bool, text: &str) -> io::Result<()> {
    let mut end = text.len().min(MAX_ANSWER);
    while !text.is_char_boundary(end) {
        end -= 1;
    }
    let mut o = vec![!ok as u8];
    put(&mut o, &text[..end], MAX_ANSWER)?;
    w.write_all(&o)
}

pub fn read_answer(r: &mut impl Read) -> io::Result<(bool, String)> {
    let mut code = [0; 1];
    r.read_exact(&mut code)?;
    Ok((code[0] == 0, take(r, MAX_ANSWER)?))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn round_trip() {
        let args: Vec<String> = vec!["note".into(), "read".into(), "Family videos ".repeat(70)];
        let mut b = vec![];
        send_request(&mut b, &args, "secret\n").unwrap();
        assert_eq!(read_request(&mut &b[..]).unwrap(), (args, "secret\n".to_string()));
        let mut b = vec![];
        send_answer(&mut b, false, "No.").unwrap();
        assert_eq!(read_answer(&mut &b[..]).unwrap(), (false, "No.".to_string()));
        let mut b = vec![];
        send_answer(&mut b, true, &"é".repeat(5000)).unwrap();
        assert!(read_answer(&mut &b[..]).unwrap().1.len() <= MAX_ANSWER);
    }

    #[test]
    fn malformed() {
        for b in [
            &b""[..],
            b"FTHR1",
            b"XXXXX\x00\x00\x00",
            b"FTHR1\xff",
            b"FTHR1\x01\xff\xff",
            b"FTHR1\x01\x00\x05ab",
            b"FTHR1\x01\x00\x02\xff\xfe\x00\x00",
            b"FTHR1\x00\x7f\xff",
        ] {
            assert!(read_request(&mut &b[..]).is_err(), "{b:?}");
        }
        let long = vec!["x".repeat(4001)];
        assert!(send_request(&mut vec![], &long, "").is_err());
        assert!(send_request(&mut vec![], &[], &"x".repeat(7501)).is_err());
    }
}

//! Secrets on their way from the page: the page itself is not encrypted, so it seals them for a key that exists only for this
//! one time. The page has the other half in `ui/seal.js`, the arithmetic here is in `feather-tool`.
//!
//! That helps against somebody who only listens. Whoever can change the page on its way can also take the seal out of it.
//!
//! What arrives is `s:BASE64` from the page or `h:HEX` from the command line, which only keeps a file with several lines in one.

use crate::env::Env;
use feather_common::util::{unhex, wipe};
use feather_common::Res;
use std::sync::Mutex;
use std::time::{Duration, Instant};

/// Long enough to look for a file
const VALID: Duration = Duration::from_secs(1800);
const OLD: &str = "This took too long. Load the page again.";

/// Private half of the newest key, and since when. Only here, only in memory
static KEY: Mutex<Option<(Instant, String)>> = Mutex::new(None);

/// Makes a new key and returns its public half.
pub fn key(env: &Env) -> Res<String> {
    let r = env.run("feather-tool", &["seal-key"], Duration::from_secs(10)).filter(|r| r.ok());
    let mut r = r.ok_or("The NAS could not make a key.")?;
    let out = std::mem::take(&mut r.out);
    let pair = out.trim().split_once(' ').map(|(a, b)| (a.to_string(), b.to_string()));
    wipe(out);
    let (private, public) = pair.ok_or("The NAS could not make a key.")?;
    if let Some((_, old)) = KEY.lock().unwrap_or_else(|e| e.into_inner()).replace((Instant::now(), private)) {
        wipe(old);
    }
    Ok(public)
}

/// Opens a secret. A key opens one, then it is gone.
pub fn open(env: &Env, secret: &str) -> Res<String> {
    let text = |b: Vec<u8>| String::from_utf8(b).map_err(|_| "That is not text.".into());
    if let Some(h) = secret.strip_prefix("h:") {
        return text(unhex(h).ok_or("That is not text.")?);
    }
    let sealed = secret.strip_prefix("s:").filter(|s| s.bytes().all(|b| b.is_ascii_alphanumeric() || b == b'-' || b == b'_')).ok_or(OLD)?;
    let (since, private) = KEY.lock().unwrap_or_else(|e| e.into_inner()).take().ok_or(OLD)?;
    let ask = format!("{private} {sealed}\n");
    wipe(private);
    let r = if since.elapsed() < VALID { env.feed("feather-tool", &["unseal"], &ask, Duration::from_secs(10)) } else { None };
    wipe(ask);
    match r {
        Some(r) if r.ok() => Ok(r.out),
        _ => Err(OLD.into()),
    }
}

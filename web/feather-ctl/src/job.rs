//! Work that takes longer than a web request. One at a time; the page follows `/run/feather/job.json`.

use crate::env::{now, Env};
use feather_common::json::Json;
use feather_common::{obj, Res};
use std::sync::atomic::{AtomicBool, Ordering::Relaxed};

pub const FILE: &str = "/run/feather/job.json";
pub const BUSY: &str = "The NAS is still busy";

pub struct Job {
    env: Env,
    name: &'static str,
}

impl Job {
    /// Shows a step. `percent` only if it is really known.
    pub fn step(&self, text: &str, percent: Option<u32>) {
        self.write("run", text, percent, Json::Null);
    }

    fn write(&self, state: &str, text: &str, percent: Option<u32>, result: Json) {
        let j = obj! {
            "name": Json::str(self.name),
            "state": Json::str(state),
            "text": Json::str(text),
            "percent": Json::opt(percent),
            "result": result,
            "at": Json::num(now()),
        };
        let _ = self.env.publish(FILE, &j.text());
    }
}

/// Starts `work`. It returns a sentence for the user and, if there is one, a result as data.
pub fn start<F>(env: &Env, name: &'static str, first: &str, work: F) -> Res<String>
where
    F: FnOnce(&Env, &Job) -> Res<(String, Json)> + Send + 'static,
{
    let Some(lock) = env.try_lock("job")? else {
        return Err(format!("{BUSY}: {}. Try again when it is done.", running(env)).into());
    };
    let job = Job { env: env.clone(), name };
    job.step(first, None);
    let run = move || {
        let r = work(&job.env, &job);
        match &r {
            Ok((text, data)) => job.write("done", text, None, data.clone()),
            Err(e) => {
                feather_common::log!("feather-ctl: {name}: {e}");
                job.write("failed", e, None, Json::Null);
            }
        }
        drop(lock);
        if in_service() {
            // Somebody has pressed the button meanwhile
            if let Err(e) = crate::ops::asked_by_button(&job.env) {
                feather_common::log!("feather-ctl: button: {e}");
            }
        }
        r
    };
    if in_service() {
        if std::thread::Builder::new().name(name.into()).spawn(move || drop(run())).is_err() {
            settle(env);
            return Err("The NAS has too little memory for this right now.".into());
        }
        return Ok(String::new());
    }
    run().map(|(text, _)| text)
}

/// Set once by the service. Commands typed at a console wait for the result instead.
static BACKGROUND: AtomicBool = AtomicBool::new(false);

pub fn use_background() {
    BACKGROUND.store(true, Relaxed);
}

pub fn in_service() -> bool {
    BACKGROUND.load(Relaxed)
}

/// What the page says that it is doing
pub fn running(env: &Env) -> String {
    let j = env.read(FILE).and_then(|t| Json::parse(&t));
    let text = j.as_ref().filter(|j| j.get("state").as_str() == Some("run")).and_then(|j| j.get("text").as_str());
    // Between the end of a job and the moment when it lets go it has no text any more
    text.unwrap_or("something is just ending").to_string()
}

/// Emptying a bin looks at this again and again
static STOP: AtomicBool = AtomicBool::new(false);

pub fn ask_to_stop(yes: bool) {
    STOP.store(yes, Relaxed);
}

pub fn stopped() -> bool {
    STOP.load(Relaxed)
}

pub fn busy(env: &Env) -> bool {
    env.try_lock("job").is_ok_and(|l| l.is_none())
}

/// Not only for a moment: a program that somebody starts just now has the lock as well, until it is really that program
pub fn stays_busy(env: &Env) -> bool {
    for _ in 0..10 {
        if !busy(env) {
            return false;
        }
        std::thread::sleep(std::time::Duration::from_millis(50));
    }
    true
}

/// After a crash or restart of the service nothing is running, so the page must not say so.
pub fn settle(env: &Env) {
    let old = env.read(FILE).and_then(|t| Json::parse(&t));
    if old.is_some_and(|j| j.get("state").as_str() == Some("run")) && !busy(env) {
        let j = Job { env: env.clone(), name: "none" };
        j.write("failed", "The NAS was interrupted. Try again.", None, Json::Null);
    }
}

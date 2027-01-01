//! featherd: the web page of featherNAS. Runs without rights, reads only `/proc`, `/sys` and `/run`,
//! and asks `feather-ctl` for every change.

mod api;
mod auth;
#[cfg(any(test, not(target_arch = "arm")))]
mod demo;
#[cfg(any(test, not(target_arch = "arm")))]
mod demo_files;
#[cfg(any(test, not(target_arch = "arm")))]
mod demo_downloads;
mod downloads;
mod files;
mod http;
#[cfg(target_os = "linux")]
mod nas_downloads;
#[cfg(target_os = "linux")]
mod nas_files;
mod os;
mod page;
mod past;
mod sys;
mod tailscale;
mod undo;
mod zip;

use api::App;
use feather_common::settings::Settings;
use std::net::{IpAddr, TcpListener, TcpStream};
use std::path::PathBuf;
use std::process::ExitCode;
use std::sync::atomic::{AtomicU8, Ordering::Relaxed};
use std::sync::{Arc, Mutex};
use std::time::Duration;

const MAX_CONNECTIONS: usize = 32;
/// Browsers open up to 6
const MAX_PER_DEVICE: usize = 12;
const STACK: usize = 128 * 1024;
/// Who keeps a place when all are taken. Signing in is the moment in which the password is checked
const STRANGER: u8 = 0;
const SIGNING_IN: u8 = 1;
const SIGNED_IN: u8 = 2;

const HELP: &str = "featherd [--listen ADDRESS:PORT] [--demo[=setup|first|lost|copy|trouble|failed|readonly]]

  --demo          made-up data, changes only in memory, listens on 127.0.0.1:8080
  --demo=setup    a NAS that starts for the first time
  --demo=lost     a NAS whose settings cannot be read. Its files are still on the disks
  --demo=first    the same, freshly installed: 15 minutes for the button
  --demo=copy     the first copy of a new mirror is still running
  --demo=trouble  a NAS that needs attention
  --demo=failed   a disk stopped working, and there are notes about what happened
  --demo=readonly the disks refuse to be written, and there is no internet
  --demo=downloads-WORD   the page Downloads: off, novpn, waiting, offline, full, failed
  --demo=tailscale-WORD   the window in the Settings: loading, waiting, starting, login, approval, connected, soon, expired, failed,
                          or far: this page has come through it. Without a WORD it is off, and plays them all once it is on
  --root DIR      uses the files of a system copy in DIR (for tests)";

fn main() -> ExitCode {
    let mut demo = None;
    let mut listen: Option<String> = None;
    let mut root = PathBuf::from("/");
    let mut args = std::env::args().skip(1);
    while let Some(a) = args.next() {
        match a.as_str() {
            "--listen" => listen = args.next(),
            "--root" => root = args.next().unwrap_or_default().into(),
            _ if a == "--demo" || a.starts_with("--demo=") => {
                demo = Some(a.strip_prefix("--demo=").unwrap_or("").to_string())
            }
            _ => {
                println!("{HELP}");
                return if a == "--help" { ExitCode::SUCCESS } else { ExitCode::FAILURE };
            }
        }
    }
    let listen = listen.unwrap_or_else(|| if demo.is_some() { "127.0.0.1:8080" } else { "0.0.0.0:80" }.to_string());
    let listener = match TcpListener::bind(&listen) {
        Ok(l) => l,
        Err(e) => {
            feather_common::log!("featherd: cannot use {listen}: {e}");
            return ExitCode::FAILURE;
        }
    };
    let set = Settings::load(&root);
    // From here on without any rights
    if let Err(e) = os::drop_rights(&root) {
        feather_common::log!("featherd: {e}");
        return ExitCode::FAILURE;
    }
    let source = match demo {
        None => api::Source::System(sys::Sys::new(root, set.clone())),
        #[cfg(any(test, not(target_arch = "arm")))]
        Some(kind) => {
            println!("Demo data on http://{listen}/   name: {}   password: {}", demo::NAME, demo::PASSWORD);
            api::Source::Demo(demo::Demo::new(&kind).into())
        }
        #[cfg(not(any(test, not(target_arch = "arm"))))]
        Some(_) => {
            feather_common::log!("featherd: this build has no demo");
            return ExitCode::FAILURE;
        }
    };
    let app = Arc::new(App::new(source, set));
    let watcher = app.clone();
    if let Err(e) = std::thread::Builder::new().stack_size(STACK).spawn(move || watcher.keep_the_past()) {
        feather_common::log!("featherd: the graphs stay empty: {e}");
    }
    // Finished downloads go into their folder also when nobody looks at the page
    #[cfg(target_os = "linux")]
    if app.system().is_some() {
        let app = app.clone();
        let r = std::thread::Builder::new().stack_size(2 * STACK).spawn(move || app.system().map(|s| s.loads.keep_going(&app)));
        if let Err(e) = r {
            feather_common::log!("featherd: no thread for the downloads: {e}");
        }
    }
    serve(listener, app);
    ExitCode::FAILURE
}

struct Slot {
    stream: Arc<TcpStream>,
    ip: IpAddr,
    rank: Arc<AtomicU8>,
}

/// One small thread per connection. Nobody connected means that only the numbers for the graphs are written down.
fn serve(listener: TcpListener, app: Arc<App>) {
    let slots: Arc<Mutex<Vec<Slot>>> = Arc::default();
    loop {
        let (stream, peer) = match listener.accept() {
            Ok(x) => x,
            Err(e) => {
                feather_common::log!("featherd: {e}");
                std::thread::sleep(Duration::from_millis(200));
                continue;
            }
        };
        let ip = peer.ip().to_canonical();
        // Which address of ours somebody has opened says by which way they have come
        let local = stream.local_addr().map_or(ip, |a| a.ip().to_canonical());
        if !app.lets_in(ip, local) {
            continue;
        }
        let stream = Arc::new(stream);
        let rank = Arc::new(AtomicU8::new(STRANGER));
        {
            let mut s = slots.lock().unwrap();
            if s.iter().filter(|x| x.ip == ip).count() >= MAX_PER_DEVICE {
                continue;
            }
            if s.len() >= MAX_CONNECTIONS {
                // Full: the oldest stranger goes, so that a flood cannot keep the owner out. Nobody who is signed in ever does
                match s.iter().enumerate().map(|(i, x)| (x.rank.load(Relaxed), i)).min().filter(|x| x.0 < SIGNED_IN) {
                    Some((_, i)) => drop(s.remove(i).stream.shutdown(std::net::Shutdown::Both)),
                    None => continue,
                }
            }
            s.push(Slot { stream: stream.clone(), ip, rank: rank.clone() });
        }
        let (app, slots) = (app.clone(), slots.clone());
        let done = stream.clone();
        let r = std::thread::Builder::new().stack_size(STACK).spawn({
            let slots = slots.clone();
            move || {
                connection(&app, &stream, ip, local, &rank);
                slots.lock().unwrap().retain(|x| !Arc::ptr_eq(&x.stream, &stream));
            }
        });
        if r.is_err() {
            slots.lock().unwrap().retain(|x| !Arc::ptr_eq(&x.stream, &done));
        }
    }
}

fn connection(app: &App, stream: &TcpStream, ip: IpAddr, local: IpAddr, rank: &AtomicU8) {
    let _ = stream.set_nodelay(true);
    let mut c = http::Conn::new(stream);
    // A limit, so that no single connection lives for ever
    for _ in 0..1000 {
        // From here on, a flood of strangers cannot push this connection out any more, for example in the middle of a file
        let known = |r: &http::Request| {
            let yes = app.is_signed_in(r);
            rank.store(if yes { SIGNED_IN } else { STRANGER }, Relaxed);
            yes
        };
        match c.next(&known) {
            http::Next::Gone => return,
            http::Next::Refuse(http::Refuse(status)) => {
                c.send(&http::Response::text(status, "This is not a request the NAS understands.\n").bytes(false, true));
                return;
            }
            http::Next::Request(r) => {
                let login = r.path == "/api/login";
                if login {
                    rank.fetch_max(SIGNING_IN, Relaxed);
                }
                let (answer, signed_in) = app.answer(&r, ip, local, Some(&mut c));
                rank.store(if signed_in || (login && answer.status == 200) { SIGNED_IN } else { STRANGER }, Relaxed);
                let head_only = r.method == Some(http::Method::Head);
                // What is left of an upload that was refused could be taken for the next request
                let close = r.close || c.is_stuck();
                if !c.send(&answer.bytes(head_only, close)) {
                    return;
                }
                if let Some(job) = answer.job.filter(|_| !head_only) {
                    let mut out = http::Out::new(&mut c, answer.length.is_none());
                    if app.work(&app.me(), *job, &mut out).and_then(|()| out.end()).is_err() {
                        return;
                    }
                }
                if c.is_stuck() {
                    c.linger();
                }
                if close {
                    return;
                }
            }
        }
    }
}

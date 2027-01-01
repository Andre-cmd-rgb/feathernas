//! feather-ctl: the only part of featherNAS's web page that runs as root. `feather-ctl files` gives the rights up at once.
// On other systems it is only built for its tests
#![cfg_attr(not(unix), allow(dead_code))]

mod again;
mod clock;
mod disks;
mod env;
#[cfg(target_os = "linux")]
mod files;
#[cfg(all(test, target_os = "linux"))]
mod files_tests;
mod folders;
mod job;
#[cfg(target_os = "linux")]
mod marks;
mod ops;
#[cfg(unix)]
mod pty;
#[cfg(unix)]
mod serve;
#[cfg(target_os = "linux")]
mod stick;
#[cfg(target_os = "linux")]
mod sticks;
#[cfg(target_os = "linux")]
mod tailscale;
#[cfg(test)]
mod tests;
mod torrents;
#[cfg(target_os = "linux")]
mod vpn;

use env::Env;
use feather_common::cmd::Cmd;
use feather_common::Res;
use std::io::Read;
use std::process::ExitCode;

const HELP: &str = "feather-ctl [--root DIR] COMMAND

Shared folders
  share add NAME [on=2] [USER=none|read|write ...]
  share rename OLD NEW
  share remove NAME                      keeps the files
  share access NAME [USER=none|read|write ...]
  share bin NAME on|off                  recycle bin
  share empty-bin NAME [sure]             sure: also folders with rules of their own, without a question
  bin empty                               the same in all shared folders
  bin empty sure QUESTION NAME...         in these, only the folders with rules that this question was about
Folders in them, PATH such as Holidays/2026
  folder access NAME PATH [USER=none|read|write ...]     rules of its own, others get none
  folder same NAME PATH                  the same as the folder above
  bin prepare NAME PATH                  makes the place in the recycle bin for files of this folder
People
  user add NAME [SHARE=none|read|write ...]      password on stdin
  user access NAME [SHARE=none|read|write ...]
  user passwd NAME                       password on stdin
  user remove NAME
Disks
  disks scan
  disks plan safe|big|separate DISK DISK
  disks plan single|repair DISK
  disks create TOKEN ERASE               erases; password on stdin after setup
  disks adopt ID                         goes on with an existing featherNAS mirror
  disks speed DISK
  disks check                            compares both halves of the mirror
System
  name NAME
  look sunset|midnight                   of the page, on every device
  network auto | fixed ADDRESS/PREFIX ROUTER DNS | keep       - stands for none
  updates check|install|undo
  usb copy                               brings what is new on the USB sticks to the NAS
  usb when button|plugged                when a stick is copied. The button always works
  usb stop                               ends the copy of what somebody has chosen on a stick
  signing always|asked                   sign all transfers of files, or only if a device asks for it (faster). Ends all connections
Downloads (torrents)
  torrents on|off
  torrents set share=NAME path=PATH speed=KB up=KB after=none|fair|long
  power restart|off
  rescue-once                            restarts into the QNAP system, one time
VPN for the torrents
  vpn file                               WireGuard file of your provider on stdin, or several with the same key
  vpn next | check                       another server | asks which address others see
  vpn forget                             forgets the key
  vpn way vpn | way open sure            open: torrents through the normal network, everybody sees the address of your home
Tailscale: reaches the NAS from anywhere
  tailscale on | off                     off keeps who the NAS is, so it needs no new login
  tailscale login                        asks for a new link, for example before the login ends
  tailscale out                          signs the NAS out, forgets who it was, and switches off
  tailscale server URL | server -        a control server of your own, such as https://head.example.org. Only while it is off. - is Tailscale's
Login for the web page
  admin code                             shows the setup code
  admin reset                            forgets the login, makes a new setup code
  admin setup NAME                       setup code and password on stdin, one line each
  admin passwd                           old and new password on stdin, one line each
  setup finish

  --root DIR works on a copy of the system in DIR, for tests

For the image: serve and files (services), files ping (does it still answer?), button copy (front button), usb plugged (a stick has come), stick PLACE ID (shows the page what is on it), tidy (the daily tidying of the recycle bins, now), status publish, people apply, torrents publish|end, torrents prepare|enter WAY, vpn run (service), vpn enter in DIR PROGRAM ... (as the torrent user, where torrents may be), tailscale run (service), tailscale enter (only the service starts it)";

fn main() -> ExitCode {
    // Every file gets its mode explicitly. This is for the image's scripts that we start
    #[cfg(unix)]
    // SAFETY: umask has no preconditions.
    unsafe {
        libc::umask(0o022);
    }
    let args: Vec<String> = std::env::args().skip(1).collect();
    let mut args: Vec<&str> = args.iter().map(String::as_str).collect();
    let mut env = Env { root: "/".into() };
    if let ["--root", dir, ..] = args[..] {
        env.root = dir.into();
        args.drain(..2);
    }
    let res = match args[..] {
        [] | ["help" | "--help" | "-h"] => Ok(HELP.to_string()),
        #[cfg(unix)]
        ["serve"] => serve::run(&env),
        #[cfg(target_os = "linux")]
        ["files"] => files::run(&env),
        #[cfg(target_os = "linux")]
        ["stick", place, id] => stick::run(&env, place, id),
        #[cfg(target_os = "linux")]
        ["marks"] => marks::serve(&env.root, feather_common::shares::FILE_OWNER, files::HELPER_GROUP),
        #[cfg(target_os = "linux")]
        ["files", "ping"] => files::ping(&env),
        ["tidy"] => {
            ops::tidy_bins(&env);
            Ok(String::new())
        }
        #[cfg(target_os = "linux")]
        ["vpn", "run"] => vpn::service(&env),
        #[cfg(target_os = "linux")]
        ["vpn", "enter", "in", dir, program, ref args @ ..] => vpn::enter(&env, dir, program, args),
        #[cfg(target_os = "linux")]
        ["tailscale", "run"] => tailscale::service(&env),
        #[cfg(target_os = "linux")]
        ["tailscale", "enter"] => tailscale::enter(&env),
        ["status", "publish"] => ops::publish(&env).map(|()| String::new()),
        ["people", "apply"] => ops::start_people(&env),
        ["torrents", "publish"] => torrents::publish(&env).map(|()| String::new()),
        #[cfg(target_os = "linux")]
        ["torrents", "prepare", way] => torrents::prepare(&env, way),
        #[cfg(unix)]
        ["torrents", "end"] => serve::ask_downloads(&env, serve::END).unwrap_or(Err("The service ctl does not answer.".into())),
        #[cfg(target_os = "linux")]
        ["torrents", "enter", way] => torrents::enter(&env, way),
        ["admin", "code"] => ops::admin_code(&env),
        ["admin", "reset"] => ops::admin_reset(&env),
        ["button", "copy"] => button(&env),
        ["usb", "plugged"] => plugged(&env),
        _ => from_shell(&env, &args),
    };
    match res {
        Ok(m) => {
            if !m.is_empty() {
                println!("{m}");
            }
            ExitCode::SUCCESS
        }
        Err(m) => {
            eprintln!("{m}");
            ExitCode::FAILURE
        }
    }
}

/// The page shows progress of the service's jobs, so let the service do it if it runs.
fn button(env: &Env) -> Res<String> {
    #[cfg(unix)]
    if let Some(r) = serve::ask_button(env) {
        return r;
    }
    // Without the service nobody waits at its socket
    ops::button(env, env.uptime(), &|| ())
}

fn plugged(env: &Env) -> Res<String> {
    #[cfg(unix)]
    if let Some(r) = serve::tell_plugged(env) {
        return r;
    }
    ops::plugged(env)
}

fn from_shell(env: &Env, args: &[&str]) -> Res<String> {
    let cmd = Cmd::parse(args).map_err(|e| format!("{e}\nRun feather-ctl --help for the commands."))?;
    let mut stdin = String::new();
    if cmd.secrets() > 0 {
        let r = std::io::stdin().take(512 * 1024).read_to_string(&mut stdin);
        r.map_err(|_| "Could not read stdin.")?;
    }
    if matches!(cmd, Cmd::Vpn(_)) && !stdin.trim().is_empty() {
        // May have several lines. What the page sends is sealed instead
        stdin = format!("h:{}\n", feather_common::util::hex(stdin.trim().as_bytes()));
    }
    ops::run(env, &cmd, &stdin)
}

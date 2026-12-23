# Web page brief

One small Rust program, `featherd`, that serves the NAS's web page. It runs on a 1.6 GHz ARMv5 CPU
without floating point and with 512 MB RAM, so every request must be cheap.

## Targets
- Static binary for `armv5te-unknown-linux-musleabi`, stripped, under 1.5 MB.
- Under 4 MB RSS when idle, no CPU use when nobody has the page open.
- Whole page (HTML + CSS + JS, one request, precompressed) under 40 KB on the wire.
- No framework, no web fonts, no external requests, no build step for the front end.

## Build on Windows
    rustup target add armv5te-unknown-linux-musleabi   (already installed)
    cargo build --release --target armv5te-unknown-linux-musleabi
with `.cargo/config.toml` in `web/`: linker `rust-lld`, flags `-C link-self-contained=yes
-C linker-flavor=ld.lld`, and profile: opt-level "s", lto "fat", codegen-units 1, panic "abort", strip.
Host builds (Windows/Linux x86) must also compile and run with `--demo`, which serves made-up data
marked "Demo data" on the page.

## Dependencies
Prefer the standard library. Every crate must be justified in `web/README.md`. No async runtime, no
C code to cross-compile, no OpenSSL. Pin versions and commit `Cargo.lock`.

## Pages (one page, four sections)
1. **Overview**: free/used space, disk health in plain words, temperature, network speed now, uptime.
2. **Disks**: each disk's model, health, hours, temperature, bad sectors; mirror state and rebuild progress.
3. **Shares**: list, add, rename, remove (removing a share never deletes files), who can read or write.
4. **System**: users and passwords, updates (check, install), restart, shut down, start the QNAP
   rescue system once.

Plain, short English. Works on a phone. Light and dark. Keyboard usable, visible focus, real labels.
Destructive actions ask for confirmation on the page (no `alert`/`confirm`).

## Where data comes from
Read `/proc` and `/sys` directly (`/proc/mdstat`, `/proc/stat`, `/proc/net/dev`, `/sys/class/hwmon`,
`statvfs`). Never read a disk just to draw the page: disks must be able to sleep. SMART comes from a
JSON file that a systemd timer writes to `/run/feather/smart.json`, never from the web program.

## Doing privileged things
`featherd` runs as the unprivileged user `feather`. Every change goes through one root helper,
`/usr/lib/feather/feather-ctl`, called with a fixed argument list, never through a shell. The helper
validates everything again itself. Design its commands and write it as a second binary in the same
workspace, sharing the validation code:
`share add|rename|remove|access`, `user add|remove|passwd` (password on stdin only),
`updates check|install`, `power restart|off`, `rescue-once`, `status smart`.
ksmbd configuration lives in `/etc/ksmbd/ksmbd.conf`, users via `ksmbd.adduser`; `--root DIR` makes the
helper work on a copy of the tree for tests.

## Security
- Password login for one admin account, hash in `/etc/feather/admin` (PBKDF2-HMAC-SHA256 or scrypt,
  tuned to at most about 1 s on this CPU). First start: a random setup code printed on the console and
  stored root-only, no default password.
- Session cookie `HttpOnly; SameSite=Strict`, random 128-bit id from `/dev/urandom`, expiry, logout.
- Check `Origin`/`Host` and require a CSRF token on every change. Slow down repeated failed logins.
- Strict limits on header size, body size, time and number of connections. Escape all output. CSP
  without `unsafe-inline` (use hashes).
- Plain HTTP on the home network only, and say so honestly in the docs.

## Tests
`cargo test` on the host: HTTP parser limits and malformed input, auth, CSRF, name validation (path
traversal, newlines, `[`/`]`, leading `-`, unicode look-alikes), config editing round trips, parsers
with real `/proc` samples. Run the ARM binary under `qemu-arm-static` in the `nas-build` WSL distro and
record size, RSS and time per request.

# Owner's requests, 24 Dec 2026 (these win over anything above)
First-time NAS owner who does not want to spend time on it. Obvious, quick, good looking, few words.

## First start: setup in the browser, like TrueNAS or Proxmox but shorter
1. **You**: create the admin (name, password). Protected by the setup code or by a time window after a
   button press on the NAS, so nobody else on the network can claim it.
2. **Name**: the NAS's name on the network, shown as the address it will have. Cable only, automatic
   address by default, fixed address behind "Advanced".
3. **Disks**: shows the disks found with size and health, then a choice in plain words:
   **Safe** (mirror, RAID 1, recommended: one disk can die, half the space), **Big** (RAID 0: all the
   space, one dead disk loses everything), **Separate**. Show the resulting space for the real disks.
   With more disks on eSATA/USB, offer them as a **backup disk**, not as part of the array: a loose
   cable would break it. Clear list of what will be erased, typed confirmation.
4. **First folder** and who can use it.
5. **Done**: how to open it from Windows, Mac and phone, with copy buttons.
Going back never loses input. Reloading or a power cut resumes safely.

## Home
Rings for storage, processor and memory, a live network graph (in and out), disk health at a glance,
one sentence on top that says whether everything is fine. Live updates only while the page is open.

## Disks
Health in one word first, details on demand (hours, temperature, bad sectors), mirror state, a
read-speed test button, monthly check, warnings.

## Shared folders and users
Add people in seconds, tick which folders each can read or change. Recycle bin per folder.

## Also wanted if they fit the size limits
The front USB copy button backs up a plugged-in USB stick, scheduled copy to a backup disk, warnings by
e-mail or phone notification, a light file browser with photo thumbnails made on the viewer's device.

## Confirmed by the owner, 24 Dec 2026
- The sketch's look is right. The real page should match it.
- Required, no longer optional: the **front button** copy (plug in a USB stick, press, it is copied to the
  NAS) and the **recycle bin** for deleted files.
- Access means choosing which folders each person can see. No photo gallery for now.
- Later the same day: folder **names** need not be hidden. Everyone may see the list; opening a folder
  without access is refused. This replaces "can see" above.

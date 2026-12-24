# Web page of featherNAS

Two small programs without any runtime:

- **`featherd`** serves the page. It has no rights: it can read `/proc`, `/sys` and `/run`, and nothing else
  that matters. Folders in the shares are closed to it (0770).
- **`feather-ctl`** runs as root and makes the changes. It also works as a command: `feather-ctl --help`.

`featherd` sends every change to `feather-ctl serve` over a Unix socket, as a list of words. Both check it with
the same code (`common/`), so a mistake in one does not open the other. No shell is involved anywhere.

## Try it
    cargo run -p featherd -- --demo            http://127.0.0.1:8080, name robin, password feather-demo
    cargo run -p featherd -- --demo=setup      a NAS that starts for the first time
    cargo run -p featherd -- --demo=first      the same, freshly installed: there are 15 minutes for the button
    cargo run -p featherd -- --demo=copy       a new mirror, the first copy of the disks still runs
    cargo run -p featherd -- --demo=trouble    a NAS that needs attention

The demo invents its data, says so on the page and works on Windows, macOS and Linux. In the setup demo the
button on the front presses itself after 12 seconds; the setup code is `abcd-efgh-jkmn-pqrs`.

## Build and test
    ./build.sh                                 for the NAS, into dist/ (what the image needs: dist/INSTALL.md)
    cargo test                                 on any computer
    tests/e2e.sh                               both ARM programs together, needs Linux and qemu-user-static
    MEASURE=1 tests/e2e.sh                     also size, memory and time per request
    tests/ui_looking.sh                        the setup step "disks" in a real browser, with a slow disk
    tests/ui_parts.sh                          dropdowns, windows, fields, messages and Home in a real browser

The last two need Chrome or Chromium and nothing else. For other browsers, `PAGE=FILE tests/ui_parts.sh` writes a page
that tests itself.

To run the unit tests as ARM code, build them with `cargo test --target armv5te-unknown-linux-musleabi
--no-run` and start them with `qemu-arm-static`. The front end has no build tools: `featherd/build.rs` puts
`ui/index.html`, `app.css` and `app.js` into one compressed file.

## Measured on 24 December 2026
On a PC: size and memory on an emulated ARMv5 machine with Linux 6.18, times with `tests/e2e.sh`. **The times
say nothing about the NAS**, whose processor is much slower.

| | Goal | Measured |
|---|---|---|
| `featherd` + `feather-ctl` | under 1.5 MB together | 0.65 + 0.71 MB, together 0.41 MB compressed with xz |
| Memory of `featherd` after 100 requests | under 4 MB | 0.66 MB |
| Memory of `feather-ctl serve` | | 0.72 MB, 8.9 MB for a moment while it checks a password |
| Processor time in 10 s without visitors | none | 0 ticks, both |
| Whole page, one request | under 40 KB | 30 KB |
| Live numbers, once per second | | 0.35 KB, 2 ms in the emulator |

Checking a password can take up to 32 MB on a fast machine: the cost is chosen when the password is set, so that
it stays below one second.

## Crates
Versions are exact and `Cargo.lock` is part of the repo.

| Crate | Why |
|---|---|
| `scrypt` (with `sha2`, `hmac`, `pbkdf2`, `salsa20` from the same RustCrypto project) | Stores the password. Pure Rust, tested against RFC 7914. Not something to write by hand |
| `libc` | Structures of Linux calls such as `statvfs` that the standard library does not offer. Only declarations |
| `miniz_oxide`, `sha2` in `build.rs` | Compress the page and make the hashes for its security policy. Not part of the programs |

HTTP, JSON, the ksmbd.conf editor and the parsers are our own, each a few hundred lines with their tests.

## The parts of the page
`ui/app.css` begins with the sizes, distances, corners and colours. Each part exists once, and pages only put them
together. Nothing of the browser's own is used for dropdowns, ticks, questions or mistakes in a form.

| Part | In `ui/app.js` |
|---|---|
| Button that shows that it works, address to copy | `button`, `copyable`, `copyCode` |
| Text and password field, form | `field`, `password`, `form` |
| Switch, cards to choose from, dropdown | `toggle`, `choices`, `pick` |
| Window over the page, question before a change | `dialog`, `sure` |
| Message at the bottom, progress, empty page | `say`, `meter`, `empty` |

- Windows and dropdowns are `<dialog>` elements, so the browser itself keeps everything behind them out of reach. On
  phones they come up from below. All of them work with the keyboard alone, and the focus goes back afterwards.
- Text has a contrast of at least 4.5 to 1, borders and signs of 3 to 1, in both themes. A test in `page.rs` checks it.
- Up to 699 pixels the pages are at the bottom, up to 1119 above, on wider screens at the side. From 1700 on, everything
  grows with the window, and Home fills it.
- `state` is asked for only when something changed, and the page is drawn again only if the answer is different.

## How it stays quiet
Everything the page shows comes from memory. Disk health is read by the image's board service while a disk is
awake anyway, `drivetemp` is not used because it can keep a disk from sleeping, and folder sizes are not shown
because counting them would wake the disks. The page asks once per second on Home, every two seconds
elsewhere, and not at all in a hidden tab. Without a visitor both programs only wait.

## Security
**The page uses plain HTTP and is meant for the home network only.** Someone who can listen in on the network,
for example on a Wi-Fi with a known password, can read the password while you sign in and can take over the
session. A certificate that browsers trust is not possible for a device at home without outside help. For a
safe way over a network you do not trust, use SSH: `ssh -L 8080:localhost:80 root@nas`, then
`http://localhost:8080`. `featherd` refuses visitors that do not come from a private address, so a port opened
in the router by mistake does not show the page to the internet.

What is done against the two attackers we planned for:

**Someone hostile on the home network**
- No default password. The first login needs the button on the front or the setup code. The button counts only if
  exactly one device had the setup page open during the last five minutes. A stranger can block that, but not win
  it, also not while the owner's phone locks itself on the way. Closing the page counts as leaving at once.
- Wrong passwords: three free tries, then the wait doubles up to 5 minutes, per address. Many addresses together
  are slowed down as a whole, but a browser that has signed in before is not affected. It keeps a mark that proves
  this, also after a restart of the NAS, until the password changes. During such a flood, a new browser may have to wait
  until it ends.
- Passwords are stored with scrypt, at a cost measured on the machine itself. The check is refused before any
  work is done if it is too early, so it cannot be used to keep the processor busy.
- Limits: 8 KB per head and body, 5 seconds for each, 32 connections, 12 per device. When all are taken, the
  oldest one without a login has to go.
- Erasing disks after the setup needs the password again, not only a session.

**A malicious page open in the same browser**
- Every change needs our own origin, a session cookie that other pages cannot send (`SameSite=Strict`), and a
  random token that they cannot read.
- Requests under a foreign name are refused, against "DNS rebinding".
- Security policy with hashes: no inline code, no other sources, no frames, no `innerHTML` (Trusted Types).

**If `featherd` itself has a hole**
- It runs as user `feather` without any capability and cannot gain rights again. It can ask `feather-ctl` for the
  same things a signed-in person can, and nothing more. It cannot read the files in the shares.
- An update is kept in files that only root can open while it is checked and stored.
- Disks can only be erased with a token for exactly the disks that were shown, once, within 15 minutes, with the
  word ERASE, and after the setup with the password.

Known limits: file sharing passwords are stored as NT hashes, because SMB needs them that way (readable by root
only). The first login is also a file sharing login with the same password. Changed access counts from the next
time a person connects, because ksmbd does not end open connections.

## What ksmbd does differently from what one expects
- An empty list of users means everybody. So a folder that nobody may open gets `valid users = .no-one`, a name
  no person can have. Removing the last person must never open a folder to all.
- `write list` beats `valid users`. So a removed person is taken out of every list, else a new person with the
  same name would get the old access.
- One wrong line and ksmbd refuses the whole file. It is checked before every change and after.
- `ksmbd.adduser` compares typed letters with an uninitialised value if it has no terminal, and shows the password
  in the process list if it is given with `-p`. So it gets a small terminal of its own (`feather-ctl/src/pty.rs`).

# Contributing

Thank you for looking. The most useful things right now:

- **Tell how it went on your TS-219P+**, good or bad. Say your disks, the QTS version that was on it, and the step you were at.
- **Report bugs** as an issue, with the version (web page, Settings). For security holes see [SECURITY.md](SECURITY.md).
- **Small fixes.** For anything larger, please open an issue first, so that nobody works for nothing.

**Never post private things:** copies of your flash memory (`mtd*.bin`), your settings, serial numbers, or the address of
your network port. And no QNAP software: it is not ours to share.

## Rules
- **Never write to the flash memory** outside the places that do it now: `flash_put` in `boot/qts/lib.sh` and in `boot/common/flash.sh`, and
  `settings`, which has blocks of its own there once featherNAS is installed in it.
- **No speed without a measurement on the real NAS.** Say if a number comes from the emulator or is an estimate.
- **Keep it small.** The image may have 6.5 MB at most (`FLASH_COPY_BYTES` in `boot/layout.conf`) and has less than 6 today. Every new program and crate needs a reason,
  in the README next to it.
- Plain, short English, in the code and on the page.
- Nothing is downloaded without a fixed version and a checksum.

## Before you send a change
**`make check`**, always. It takes some minutes and needs Debian 13 with the packages from the [README](README.md#build-it).
At its end it names what it could not test. GitHub runs the same on every pull request. Then:

| You changed | Also run |
|---|---|
| `boot/` | the tests in [boot/README.md](boot/README.md#tests). They need files from your own NAS |
| `rootfs/`, `kernel/`, `tests/` | `make test` |
| `kernel/patches/` | the tests named in the README of that series |
| only documents | `python3 scripts/check-links.py`, a second: links, names of files and commands. What people do every day is in [docs/guide.md](docs/guide.md) |
| only `web/` | nothing else. `cargo test` in `web/` also works on Windows and macOS |

**If the page looks different now**, `make pictures` makes the pictures of the README again, about a minute with Chrome or Chromium. They show
only the made-up data of the demo. Look at them before you commit them, and whether their descriptions in the README still fit.
`make pictures TO=/tmp/pictures` leaves the present ones alone.

If you could try it on a real NAS, say so. That is worth more than all tests in the emulator.

Everything that people notice gets a line in [CHANGELOG.md](CHANGELOG.md), in the part at the top. If that one is published already, make
a new one above it, called "Next".

## Style
[.editorconfig](.editorconfig) has the white space. Otherwise: write like the code around it. It is compact on purpose.

- **Comments** say why, not what, and describe the code as it is, not how it came to be. That belongs in the commit.
- **Every program** says in its first lines what it does, how to call it and which variables it reads. Then the licence, as an
  `SPDX-License-Identifier` line.
- **Shell:** `#!/bin/sh` for the NAS, where BusyBox runs it, and bash with `set -euo pipefail` on the PC. The scripts in
  `boot/qts/` also have to work with BusyBox 1.01 from 2005. A short guard stays on one line:
  `[ -s "$f" ] || { echo "$f is missing" >&2; exit 1; }`. That is why no formatter is used. shellcheck must have nothing to
  warn about. If something is meant that way, a note for shellcheck says why.
- **Python:** only the standard library, except in tests that cannot do without (`unicorn`, `impacket`).
- **C:** the style of the Linux kernel, but `//` comments and very short functions on one line are fine. The two models for
  QEMU in `bench/` follow QEMU's style.
- **Errors** are whole sentences for a person: what is wrong, and what to do if that is known.

## Commits
One thing in each. The first line says what changes for somebody who uses or reads it; below it the reason, and how it was
tested if that is not obvious.

By sending a change you agree to publish it under the licence of the part it belongs to: GPL-2.0-or-later, and
GPL-2.0-only for `kernel/patches/`.

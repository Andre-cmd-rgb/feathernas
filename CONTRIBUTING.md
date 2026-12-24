# Contributing

Thank you for looking. The most useful things right now:

- **Tell how it went on your TS-219P+**, good or bad. Say your QTS version, your disks, and the step you were at.
- **Report bugs** as an issue, with the version (web page, Settings). For security holes see [SECURITY.md](SECURITY.md).
- **Small fixes.** For anything larger, please open an issue first, so that nobody works for nothing.

**Never post private things:** copies of your flash memory (`mtd*.bin`), your settings, serial numbers, or the address of
your network port. And no QNAP software: it is not ours to share.

## Rules
- **Never write to the flash memory** outside the one place that does it now, `flash_put` in `boot/qts/lib.sh`.
- **No speed without a measurement on the real NAS.** Say if a number comes from the emulator or is an estimate.
- **Keep it small.** The whole system has to fit into 14 MB. Every new program and crate needs a reason, in the README next
  to it.
- Plain, short English, in the code and on the page.
- Nothing is downloaded without a fixed version and a checksum.

## Before you send a change
| You changed | Run |
|---|---|
| `web/` | `cargo test` in `web/`, on any computer |
| `boot/` | the tests in [boot/README.md](boot/README.md#tests). Most need files from your own NAS |
| `rootfs/`, `kernel/`, `scripts/` | `tests/run.sh`, on Debian 13 |

GitHub runs what it can on every pull request. A test on the real NAS is worth more than all of them, so say if you
did one.

By sending a change you agree to publish it under the licence of the part it belongs to: GPL-2.0-or-later, and
GPL-2.0-only for `kernel/patches/`.

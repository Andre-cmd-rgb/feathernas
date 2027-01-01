# Tests of the image

A whole featherNAS in an emulator, with disks, a network and somebody who presses its buttons. The programs, the scripts and
the settings are byte for byte those of the NAS. The kernel has the same source and patches, but is built for another board.

```sh
make test                    # builds what is missing, then runs everything: about two hours
make test T=smb              # one test
make test T="smb degraded"   # tests whose function in tests.py has one of these names, or a part of them
```

It needs no root, and nothing leaves the computer: the emulated network only passes connections from 127.0.0.1 in. The
packages are in the [README](../README.md#build-it) of the project. The result is `~/.cache/feathernas/out/report.md`. The
disks and the log of a failed test stay in `~/.cache/feathernas/tests/failed-NAME`.

| File | What |
|---|---|
| `run.sh` | builds the emulator's image and starts `tests.py`. `SKIP_BUILD=1` takes the image from last time |
| `tests.py` | the tests, one function each, with a title that says what it proves |
| `emu.py` | the emulated NAS: disks, U-Boot's decisions, the board controller, other computers on the cable, QEMU |
| `smb_raw.py` | single requests to the file server that no normal client sends. Needs `python3-impacket` |
| `odd_disk.py` | a disk that falls silent, gets slow or reports errors |
| `twin/` | the same system for a PC, which KVM runs directly: every pull request gets the answer of nearly all tests from it, in minutes. See its [README](twin/README.md) |
| `test_halves.py` | which half of a mirror is used, and which one may be erased: the real script with made-up disks, in every order of up to five events. Part of `make check` |
| `test_tool.py` | the C program for disks, signatures and USB sticks, on the PC and with the address sanitizer. Part of `make check` |
| `test_settings.py` | the script `settings` on files instead of disks and flash memory, with a power cut at every write. Part of `make check` |
| `serve_for_windows.py` | offers the emulated NAS to a real Windows 11 |
| `endurance.py` | a busy life for hours, see below. Started by hand, `make test` and the workflows leave it out |
| `qemu-extra.config` | kernel settings that only these tests need |

A few tests only run if you ask for them with a variable:

| Variable | What |
|---|---|
| `OTHER_IMAGE=FILE` | another version of the emulator image, to update to it and back |
| `TORRENTS_IMAGE=FILE` | the part for Downloads, see [Parts](../docs/releases.md#parts). `bash .github/scripts/parts.sh build torrents FOLDER` makes `FOLDER/torrents.tar.xz` |
| `TAILSCALE_IMAGE=FILE` | the same for Tailscale, `FOLDER/tailscale.tar.xz`. `tailscale-world-x86_64` beside it, or `-aarch64` on a computer with ARM, is the other end: a made-up Tailscale server with devices, so nothing is asked on the internet |
| `OLD_IMAGE=FILE` | an emulator image of version 2026.12.24.4, for the change to settings that know their NAS |
| `IDLE_MINUTES=N` | how long nobody may touch the sleeping disks (30) |

## For hours
```sh
python3 tests/endurance.py ~/.cache/feathernas/out/emulator.uimg          # two hours
python3 tests/endurance.py IMAGE 10 --seed 7 --only "cut|loose"           # ten minutes, only these pieces of life
```
Up to seven people work with their files at the same time, over SMB and on the page. Meanwhile something happens: people and folders change, a
disk is loose, a USB stick is copied, the clock jumps, the work at 04:10, a restart, a power cut. After each stretch it compares all files that the NAS
has confirmed with its own list, lets everybody try what they may and may not do, and looks for growth, lines in the kernel's log, lights and
messages that should not be there. It goes on after a finding. Each one says the seed, the stretch and the command to see it again.

A new piece of life is one function with `@piece`, a new check is one with `@after`, see the head of `PIECES`.

## With a real Windows
smbclient does not notice some mistakes that Windows refuses. On Windows with WSL:

```
in WSL:      tests/serve_for_windows.py ~/.cache/feathernas/out/emulator.uimg      prints the port and waits
in Windows:  powershell -ExecutionPolicy Bypass -File bench/crypto/model/Test-Windows.ps1 -Port PORT -Stop
```

## What the emulator cannot show
- The answers of the real board controller: temperatures, buttons, the fan.
- The Marvell chips for disks, network, crypto, clock and watchdog.
- How real disks fall asleep and wake up.
- **Any speed.** Times in the report are those of the emulator.

U-Boot itself, with its real machine code, is tested in [boot/](../boot/README.md#tests), changes to the file server in
[kernel/patches/shares/tests](../kernel/patches/shares/tests/README.md) and [bench/](../bench/README.md).

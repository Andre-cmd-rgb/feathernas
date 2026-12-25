# featherNAS

A tiny Linux system for one old NAS, the **QNAP TS-219P+**. It starts instead of QNAP's system and makes the box a
simple file server: shared folders for Windows, Mac and phones, and one small web page to look after them.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/images/home-dark.png">
  <img src="docs/images/home-light.png" width="640" alt="The home page: the network speed as a graph, processor, memory and temperature as rings, the NAS with its two disks and how much is free, and three folders with their addresses">
</picture>

*The page with made-up demo data. The speeds in the picture are not measurements.*

> **This is young.** It has been running on one NAS since 24 December 2026, and nobody has tried it on a second one.
> Do not give it the only copy of your files. Published versions are on the
> [releases page](https://github.com/Andre-cmd-rgb/feathernas/releases), the first one is **v1.0.0**. That number means that a
> simple file server is complete, not that it is proven.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/images/files-dark.png">
  <img src="docs/images/files-light.png" width="640" alt="The photos in a folder as a list, like in the Windows Explorer: names, date and size, and on the right the properties of the one that is selected, with a small picture of it">
</picture>

*The files in the browser: look at pictures, videos and texts, upload, download, rename, delete and take it back.*

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/images/downloads-dark.png">
  <img src="docs/images/downloads-light.png" width="640" alt="Downloads: a list of torrents, below each one a line that shows how far it is. On the right it says that others see an address of the VPN, and there are the folder and the speed for all of them">
</picture>

*Torrents that the NAS loads by itself. New: this and its VPN have not run on the real NAS yet.*

## Is it for you?
- You have a **TS-219P+** (Marvell 88F6282, 512 MB of memory). It is built and tested for this model only. Do not
  try it on another one, also not on a TS-219P or TS-219P II.
- It runs **QTS 4.1.3**. The install scripts were only checked with that version and refuse others.
- You can type commands into a Linux window, also on a Windows PC. The guide has every one of them, but there is no installer to
  click.
- You have a second copy of everything that is on the NAS.

## Read this first
1. **It erases your disks.** The setup page wipes the disks that you choose there. You type ERASE first.
2. **Your NAS can end up dead.** You need no serial cable, and most failures lead back to QNAP's system by
   themselves or after you unplug the box. But not every case is covered, and without a serial cable there may
   be nothing you can do.
3. **The web page has no encryption.** Someone who can listen in on your network can read your password while you
   sign in. Use it at home only.
4. **The NAS does not belong on the internet.** Open no port for it in your router, above all not 80 and 445.
5. **A mirror is not a backup.** It helps when a disk dies. It does not help when you delete a file, or when the
   NAS is stolen. Keep another copy somewhere else.
6. **Wait a minute before you delete the original or cut the power.** A file that was copied in the last minute before a power cut can be
   missing or empty, although Windows showed no error. And if a disk does not answer any more, copies can stand still for some minutes: do
   not unplug the NAS then.
7. **It asks GitHub for updates once a day**, so GitHub sees your internet address. It installs nothing without a
   click. It also gets the time from pool.ntp.org.
8. **If you ever see a QNAP page, do not set anything up there.** Pull the plug and plug the NAS in again. While that
   page is there, anybody in your network can erase the disks **without a password**. So install featherNAS with a
   cable straight from your PC to the NAS, or in a network where you trust everybody. The page can appear
   during the installation, when you ask for it, when no disk with featherNAS is in the NAS, and when the start program cannot
   read one, for example because it is dying. Then it comes back at every start: pull out the dying disk.
9. **Never put a disk from a QNAP next to a featherNAS disk**, also not your own old one. If QNAP's system starts from
   it, it takes the featherNAS disk for a new one and erases it without asking.
   [Wipe the old disk on another computer first](docs/install.md#wipe-a-qnap-disk-on-another-computer).

There is no warranty. featherNAS is not made, supported or approved by QNAP.

## What works
**On the real NAS:** it starts from the disks and restarts, the setup in the browser made a mirror and a shared folder, and
Windows 11 copied files there and back without a wrong byte, signed with the chip's crypto engine, large ones and 40,000 small
ones. Deleted files went to the recycle bin and came back out of it. The files in the browser and the rules for single folders
work, tried with two people from Windows. Several updates went in, each with a way back to the version before. A file server that
hangs was noticed and started again. If a start is not confirmed, the NAS goes back to the older version or, right after the installation, to QNAP's system.

**Tested in an emulator**, where the disks, the network and the start program are not the real ones:
- setup in the browser: your login, a name, the disks, the first folder
- a mirror of two disks: one missing, one replaced, power cut while writing
- shared folders over SMB3, with Linux and Windows 11 as clients, and a list of people for each folder
- finding the NAS by its name
- signed updates, with a way back to the version before
- disks that sleep when nobody uses them, and a watchdog that restarts a system that hangs
- USB sticks that are copied as soon as they are plugged in, only what is new on them, and the copy button on the front
- the fan: which speed it is told to have at which temperature

**Written, but not proven yet:**
- the page Downloads, for torrents, and the VPN for them
- copying from many computers at once
- an installation with a published version, by somebody who only has the guide
- weeks of normal use
- what happens with real disks that die or are replaced: so far only with disks of the emulator that go wrong on command
- USB sticks and the copy button, the fan control and the sleep of the disks: their tests in the emulator pass, but its buttons, fan and disks
  are not the real ones

**Not there:** encryption for the web page, access from outside your home, alerts by e-mail, copies to a backup disk,
IPv6, apps, a new password for the page without SSH if you have forgotten yours. People cannot get another name, only be removed and
added again. Programs on a PC cannot make hard links in shared folders. What may come is in the [roadmap](docs/roadmap.md).

## Measured
On one TS-219P+, 24 December 2026, with a PC connected by cable. The copies with all kernel patches, the rest with the
first image:

| | QTS 4.1.3 | featherNAS |
|---|---|---|
| Restart until it answers | more than 3 minutes | 28 s, 40 to 51 s with everything that has come since |
| Memory in use (featherNAS: before its setup) | 137 MB | 16 MB |
| Network only, NAS to PC | 113 MB/s | 118.5 MB/s |
| Network only, PC to NAS | 107 MB/s | 111.7 MB/s |
| Copy from Windows 11 to the NAS, signed (without signing) | not measured | 55 MB/s (71) |
| Copy from the NAS to Windows 11, signed (without signing) | not measured | 73 MB/s (109) |
| 10,000 files of 4 KB, one after the other: to the NAS, from it | not measured | 132 s, 70 s |

"Network only" is raw TCP, without disks and file sharing. Copying files will be slower.
[All numbers and how they were made](docs/measurements.md).

## How the installation stays safe
- **Everything is checked first.** A script that only reads compares the model, the QTS version, the flash memory
  and the disks with what is expected, and stops if anything differs.
- **Nothing is written by accident.** The scripts that run under QTS only show what they would do, until you add
  `--write`.
- **One write to the flash memory.** Only the settings of the start program (U-Boot) are changed, after a
  comparison with your backup. The result is read back, and the backup is put back if it is wrong. U-Boot itself
  and QNAP's system are never written.
- **A trial run before the real one.** The first restart after that write ends in QTS on purpose.
- **One try per start.** A start uses up its permission. Only a system that has worked for a while gets a new one.
  Otherwise the next start takes the older version, or, until featherNAS was confirmed for the first time, QNAP's system.
- **Your files are not touched** until you choose the disks on the setup page. Before that, only an unused corner
  of QNAP's swap space is written.

Some things no script can prevent. U-Boot waits for ever if a disk stops answering while it is read, and then you
have to pull the disk out. All known cases are in the
[failure table](boot/docs/boot-design.md#failure-table).

To install, read the [installation guide](docs/install.md) from top to bottom before the first
command. It has been done on one NAS so far. What you can do with the NAS afterwards is in the [guide](docs/guide.md).

## Try the page without a NAS
On Windows, macOS or Linux, with [Rust](https://rustup.rs):

```sh
cd web
cargo run -p featherd -- --demo          # then open http://127.0.0.1:8080, name robin, password feather-demo
cargo run -p featherd -- --demo=setup    # the first start of a new NAS
```

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/images/setup-dark.png">
  <img src="docs/images/setup-light.png" width="640" alt="The setup asks how two disks should work: safe, big or separate. Beside it stands the NAS with its two disks">
</picture>

## Build it
On **Debian 13**, also in WSL on Windows. The packages, once:

```sh
# to build
sudo apt-get install --no-install-recommends bc bison build-essential ccache cmake cpio file flex gcc-arm-linux-gnueabi git \
    libssl-dev openssh-client python3 rsync rustup unzip wget xz-utils
rustup default stable
rustup target add armv5te-unknown-linux-musleabi

# to test as well
sudo apt-get install --no-install-recommends curl dosfstools e2fsprogs exfatprogs fdisk ipxe-qemu mdadm mtools ntfs-3g openssl \
    pyflakes3 python3-impacket qemu-system-arm shellcheck smbclient
```

Then, in the folder of this repository, and without root:

```sh
make check      # quick checks of everything, some minutes
make image      # the image for the NAS. The first time it builds its own compiler, which takes an hour or two
make test       # starts the system in an emulator and tests it, about two hours
```

The result is `~/.cache/feathernas/out/feathernas-<version>.uimg`. Everything that is built or downloaded is in
`~/.cache/feathernas`, up to 15 GB. More about folders and variables: [scripts/README.md](scripts/README.md).

**For your own NAS** set `FEATHER_SSH_KEY` to your public key if you want to log in by SSH. The
[installation guide](docs/install.md#your-own-build) has the exact commands. You do not have to build anything to install
featherNAS: a published release does it as well, from v1.0.0 on.

## What is where
| Folder | What is in it |
|---|---|
| [docs/](docs/guide.md) | [guide for every day](docs/guide.md), [installation](docs/install.md), [in the flash memory](docs/flash-memory.md), [how it works](docs/how-it-works.md), [decisions](docs/decisions.md), [measurements](docs/measurements.md), [roadmap](docs/roadmap.md), [builds and releases](docs/releases.md), [parts from others and their licences](docs/licences.md) |
| [boot/](boot/README.md) | how the NAS starts, the install scripts, and the way back to QNAP |
| [kernel/](kernel/README.md) | settings and patches for Linux 6.18 |
| [rootfs/](rootfs/README.md) | the system: programs, start scripts, signing of updates |
| [web/](web/README.md) | the web page and the helper that makes the changes, in Rust |
| [scripts/](scripts/README.md) | the quick checks and the builds of the kernel |
| [tests/](tests/README.md) | start the whole system in an emulator and test it |
| [bench/](bench/README.md) | measure file transfers and signing on the NAS |

What has changed from version to version is in the [changelog](CHANGELOG.md).

Found a hole? [SECURITY.md](SECURITY.md). Want to help? [CONTRIBUTING.md](CONTRIBUTING.md).

## Thanks
- [Oignontom8283/qnap-ts219-debian-omv](https://github.com/Oignontom8283/qnap-ts219-debian-omv): the idea to load the
  system from the disk, with a marker that is used up before the start.
- [DrMeosch/ts219p-kernel](https://github.com/DrMeosch/ts219p-kernel): facts about the board.
- qcontrol by Martin Michlmayr and Ian Campbell: how to talk to the chip that runs the fan and the lights.
- The authors of Linux, ksmbd and ksmbd-tools, Buildroot, BusyBox, musl, mdadm, e2fsprogs, nftables, dropbear,
  wsdd2, mdnsd, Monocypher, the RustCrypto crates and [all other parts](docs/licences.md). Patches that come from others name their authors.

## Licence
- Our own code: GPL-2.0, or any later version ([LICENSE](LICENSE)). A file with an SPDX line of its own follows that
  line: some tools in `bench/` are GPL-2.0 only.
- The kernel patches in `kernel/patches/`: GPL-2.0 only, like Linux itself.
- An image also contains parts from others, under their own licences: [the list](docs/licences.md). Every release has the source and the
  licence text of all of them in one file, for example `feathernas-v1.0.0-sources.tar`.

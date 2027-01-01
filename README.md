# featherNAS

A small, complete system for one NAS, the **QNAP TS-219P+**. It replaces QNAP's system and makes the box a simple file server:
shared folders for Windows, Mac and phones, and one web page to look after them.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/images/home-dark.png">
  <img src="docs/images/home-light.png" width="640" alt="The home page: the network speed as a graph, processor, memory and temperature as rings, the NAS with its two disks and how much is free, and three folders with their addresses">
</picture>

*The page with made-up demo data. The speeds in the picture are not measurements.*

- **Your files on two disks**, as a mirror if you like, with a list of people for each folder and rules for single folders.
- **One page for everything:** files, people, disks, settings, and a recycle bin for 30 days.
- **A USB stick is copied** when you press the button on the front, only what is new on it. Or open it on the page and choose what goes where.
- **Torrents**, through your own VPN or without. Off until you switch them on.
- **From anywhere**, through [Tailscale](docs/guide.md#from-anywhere-with-tailscale), without an open port in your router. Off until you switch it on. New: not tried on a real NAS yet.
- **It looks after itself:** it runs from memory, so the disks can sleep. A system that hangs is restarted, and an update that does not work is
  undone. Updates are signed, and nothing is installed without a click.

> **This is young.** It has been running on one NAS since 24 December 2026, and nobody has tried it on a second one. The last step of the
> installation has not been done on any real NAS yet. [What is proven and what not](#what-works). Do not give it the only copy of your files.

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

## What you need
- A **TS-219P+** (Marvell 88F6282, 512 MB of memory) with **QTS 4.1.3**, QNAP's system. featherNAS is built and tested for this model only: do not try it on
  another one, also not on a TS-219P or TS-219P II. The install scripts refuse other versions of QTS.
- A second copy of everything that is on the NAS. The installation erases the disks.
- A Linux window, also on a Windows PC. The guide has every command, but there is no installer to click.

## Install it
Read the [installation guide](docs/install.md) from top to bottom before the first command. In short:
1. Save the flash memory of the NAS. This backup is what repairs it if something goes wrong.
2. Put featherNAS onto the disks. You start this from QNAP's system.
3. Use it.
4. Put it into the flash memory. QNAP's system goes away in this last step. **No real NAS has done it yet**, and until then featherNAS runs from the disks.

Published versions are on the [releases page](https://github.com/Andre-cmd-rgb/feathernas/releases). The [guide for every day](docs/guide.md) says what you can do with the NAS.

## Read this first
1. **It erases your disks.** The setup page wipes every disk that is in the two bays, it does not ask which one. You type ERASE first.
2. **Your NAS can end up dead.** Most failures of the installation recover by themselves, or after you unplug the box. But not every case is covered, and
   without a serial cable there may be nothing you can do. [All known cases](boot/docs/boot-design.md#failure-table).
3. **The web page has no encryption.** Someone who can listen in on your network can read your password while you
   sign in. Use it at home only.
4. **The NAS does not belong on the internet.** Open no port for it in your router, above all not 80 and 445. The way in from outside is
   [Tailscale](docs/guide.md#from-anywhere-with-tailscale).
5. **A mirror is not a backup.** It helps when a disk dies. It does not help when you delete a file, or when the
   NAS is stolen. Keep another copy somewhere else.
6. **Wait a minute before you delete the original or cut the power.** A file that was copied in the last minute before a power cut can be
   missing or empty, although Windows showed no error. And if a disk does not answer any more, copies can stand still for some minutes: do
   not unplug the NAS then.
7. **It asks GitHub for updates once a day**, so GitHub sees your internet address. It also gets the time from pool.ntp.org. If you switch on Tailscale, their
   server sees it too, and which devices you have.
8. **If you ever see a QNAP page, do not set anything up there.** Pull the plug and plug the NAS in again. While that page is there, anybody in your
   network can erase the disks **without a password**. This is possible until the last step of the installation. [When it appears, and what to
   do](docs/install.md#two-ways-to-lose-everything).
9. **Never put a disk from a QNAP next to a featherNAS disk**, also not your own old one: the featherNAS disk can be erased without a question.
   [Wipe the old disk on another computer first](docs/install.md#wipe-a-qnap-disk-on-another-computer).

There is no warranty. featherNAS is not made, supported or approved by QNAP.

## What works
**On the real NAS:** it starts from the disks and restarts, the setup in the browser made a mirror and a shared folder, and
Windows 11 copied files there and back without a wrong byte, signed with the chip's crypto engine, large ones and 40,000 small
ones. Deleted files went to the recycle bin and came back out of it. The files in the browser and the rules for single folders
work, tried with two people from Windows. Several updates went in, each with a way back to the version before. A file server that
hangs was noticed and started again. A start that nobody confirmed was undone.

**Only in an emulator**, where the disks, the network and the start program are not the real ones:
- a mirror with one disk missing or replaced, and with a power cut while writing
- Linux as a client, and finding the NAS by its name
- disks that sleep, the fan, USB sticks and the copy button
- Downloads, for torrents, and the VPN for them
- featherNAS in the flash memory. This ran with the start program of a real NAS, but without its flash chip

**Not proven yet:** Tailscale, an installation with a published version by somebody who only has the guide, a Mac or a phone,
copying from many computers at once, real disks that die, and weeks of normal use.

**Not there:** encryption for the web page, access from outside your home without Tailscale, alerts by e-mail, copies to a backup disk,
IPv6, apps, a new password for the page without SSH if you have forgotten yours. People cannot get another name, only be removed and
added again. Programs on a PC cannot make hard links in shared folders. What may come is in the [roadmap](docs/roadmap.md).

## Measured
On one TS-219P+, 24 December 2026, with a PC connected by cable. The copies of large files on 26 December with all kernel patches, the rest
with the first image:

| | QNAP's system (QTS 4.1.3) | featherNAS |
|---|---|---|
| Restart until it answers | more than 3 minutes | 28 s, 40 to 51 s with everything that has come since |
| Memory in use (featherNAS: before its setup) | 137 MB | 16 MB |
| Network only, NAS to PC | 113 MB/s | 118.5 MB/s |
| Network only, PC to NAS | 107 MB/s | 111.7 MB/s |
| Copy from Windows 11 to the NAS, signed ([without signatures](docs/guide.md#faster-copies)) | not measured | 54 to 62 MB/s (70 to 87) |
| Copy from the NAS to Windows 11, signed (without signatures) | not measured | 72 MB/s (106 to 109) |
| 10,000 files of 4 KB, one after the other: to the NAS, from it | not measured | 132 s, 70 s |

"Network only" is raw TCP, without disks and file sharing. Copying files will be slower.
[All numbers and how they were made](docs/measurements.md).

## Get help
- Something does not work, or you are stuck in the installation: [open an issue](https://github.com/Andre-cmd-rgb/feathernas/issues).
  [What to write, and what to leave out](docs/guide.md#report-a-fault).
- You have found a hole in the security: [SECURITY.md](SECURITY.md).
- You want to help: [CONTRIBUTING.md](CONTRIBUTING.md).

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
[installation guide](docs/install.md#your-own-build) has the exact commands. A published release needs no build.

## What is where
| Folder | What is in it |
|---|---|
| [docs/](docs/guide.md) | [guide for every day](docs/guide.md), [installation](docs/install.md), [its last step, into the flash memory](docs/flash-memory.md), [how it works](docs/how-it-works.md), [decisions](docs/decisions.md), [measurements](docs/measurements.md), [roadmap](docs/roadmap.md), [builds and releases](docs/releases.md), [parts from others and their licences](docs/licences.md) |
| [boot/](boot/README.md) | how the NAS starts, the install scripts, and how to restore your backup |
| [kernel/](kernel/README.md) | settings and patches for Linux 6.18 |
| [rootfs/](rootfs/README.md) | the system: programs, start scripts, signing of updates |
| [web/](web/README.md) | the web page and the helper that makes the changes, in Rust |
| [scripts/](scripts/README.md) | the quick checks and the builds of the kernel |
| [tests/](tests/README.md) | start the whole system in an emulator and test it |
| `parts/` | what a NAS only loads when somebody switches it on: [Downloads and Tailscale](docs/releases.md#parts) |
| [bench/](bench/README.md) | measure file transfers and signing on the NAS |

What has changed from version to version is in the [changelog](CHANGELOG.md).

## Thanks
- [Oignontom8283/qnap-ts219-debian-omv](https://github.com/Oignontom8283/qnap-ts219-debian-omv): the idea to load the
  system from the disk, with a marker that is used up before the start.
- [DrMeosch/ts219p-kernel](https://github.com/DrMeosch/ts219p-kernel): facts about the board.
- qcontrol by Martin Michlmayr and Ian Campbell: how to talk to the chip that runs the fan and the lights.
- Tailscale is a service of Tailscale Inc.; featherNAS is not made or endorsed by them. Their code is free, and it is in the part that brings the NAS into their network.
- The authors of Linux, ksmbd and ksmbd-tools, Buildroot, BusyBox, musl, mdadm, e2fsprogs, nftables, dropbear,
  wsdd2, mdnsd, Monocypher, the RustCrypto crates and [all other parts](docs/licences.md). Patches that come from others name their authors.

## Licence
- Our own code: GPL-2.0, or any later version ([LICENSE](LICENSE)). A file with an SPDX line of its own follows that
  line: some tools in `bench/` are GPL-2.0 only.
- The kernel patches in `kernel/patches/`: GPL-2.0 only, like Linux itself.
- An image also contains parts from others, under their own licences: [the list](docs/licences.md). Every release has the source and the
  licence text of all of them, for example in `feathernas-v1.0.0-sources.tar`. The programs for Downloads and Tailscale have such a file of their own.

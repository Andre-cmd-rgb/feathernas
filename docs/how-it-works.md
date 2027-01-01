# How featherNAS works

An overview, for people who want to know what is inside. How to use the NAS is in the [guide](guide.md). Each part links to the document with the details.

## The box
| | |
|---|---|
| Chip | Marvell 88F6282: one ARMv5 core at 1.6 GHz, no floating point, with an engine for encryption |
| Memory | 512 MB |
| Flash memory | 16 MB. Holds the start program (U-Boot) and its settings. The rest is for two copies of featherNAS. Until the last step of the installation QNAP's system is there |
| Disks | two bays. Also USB and eSATA ports |
| Network | one port, 1 Gbit/s |
| Board controller | a small chip of its own for the fan, the lights, the buzzer and the power button |

Two names come up often: **U-Boot** is the program in the flash memory that starts the system. **QTS** is QNAP's
system, which featherNAS replaces.

## Starting
featherNAS lies in a small area of 64 MB on **both** disks, and U-Boot's settings tell it to look there first.

1. U-Boot looks for a start marker on the disks: "this system may be started".
2. It loads that system into memory, checks it, and **uses the marker up** before it starts anything.
3. It switches on the chip's watchdog. If the system hangs, the box restarts after about 20 seconds.
4. Our system starts. When the network, the web page and the file server have worked for 30 seconds in a row, it
   renews the marker.
5. If all markers are used up, U-Boot renews them and begins again with our systems.

So a system that does not work gets one try, and then the other version starts.

**The last step of the [installation](install.md#14-into-the-flash-memory)** puts featherNAS into the flash memory, twice, and removes QTS. Then U-Boot
takes one of these two copies first and the disks after them, so the NAS starts without a disk too. No real NAS has done this yet.
[How it works](../boot/docs/stage2-flash.md).

**Until then QTS is the emergency way in.** It starts if no system of ours was ever confirmed on this NAS, if somebody has asked for it on the page, or
if there is none that can be loaded. Crashes and power cuts alone never lead to it. If both versions are broken, pull out both disks: then U-Boot has only
QTS left.

The first start after an [installation](install.md) is special: a person has to confirm it within 15 minutes, by opening the
page and pressing the button on the front of the NAS, or over SSH.

More: [boot-design.md](../boot/docs/boot-design.md), with a table of everything that can go wrong,
[watchdogs.md](../boot/docs/watchdogs.md) and [qts.md](../boot/docs/qts.md).

## The system
One file holds the kernel (Linux 6.18) and all programs. It is unpacked into memory at every start and never changes
while it runs. Whatever happens to a running system, the next start is clean.

- It is built with Buildroot, from sources with fixed versions and checksums.
- A few small files survive a restart: logins, folders, name, network. They are packed into one block of 64 KB, stored
  twice in turn on each disk. A power cut while saving costs at most the last change.
- SSH only listens if there is a key, stored by you or built into your own image. There are no passwords for it.
- The firewall lets in only what is used, and only from private addresses. With [Tailscale](#from-anywhere-tailscale), also from the devices of your own Tailscale network.

More: [rootfs/README.md](../rootfs/README.md), and [INTERFACES.md](../rootfs/INTERFACES.md) with the names of all files
and commands.

## The disks
Every disk is divided the same way:

| From | What |
|---|---|
| 0 | the table of partitions, then nothing |
| 960 MB | 64 MB: two places for the system, the start markers, the settings |
| 1 GB | your files, up to 200 MB before the end, because a new disk may be a little smaller |

In the setup you choose what the two disks do:

| | | Space | If one disk dies |
|---|---|---|---|
| **Safe** | mirror, RAID 1 | one disk | you lose nothing |
| **Big** | RAID 0 | both disks | you lose everything |
| **Separate** | no RAID | both, as two areas | you lose what was on it |

One disk alone works too. A second one can join later and makes it a mirror.

- Nothing is written to a new disk until somebody chooses it. Disks at the USB and eSATA ports are never part of this.
- If both halves of a mirror were used without each other, they are never mixed. One is used, the other is left as it
  is, and you decide.
- Once a month the two halves are compared.
- After 20 minutes without use the disks go to sleep. Looking at the web page does not wake them.

The file system is ext4, on Linux software RAID. So you can read the disks with a Linux PC as well.

## Sharing files
The file server is **ksmbd**, a part of the Linux kernel. It speaks SMB3, which Windows 8 and later, macOS, Linux and
phones understand. Older versions of SMB and guests without a password are refused. Every transfer is signed or encrypted, unless the
owner has [switched that off](guide.md#faster-copies).

- For each folder you choose who can open it and who can change it. Everybody with a login sees the names of all
  folders.
- Any folder inside can have rules of its own: who can change it, who can open it, and for whom it is closed. They hold for everything
  below it, at once, on the page and in Windows. [How](../kernel/patches/shares/rules.md).
- The NAS shows up under its name in Windows and on a Mac.
- A USB stick is copied to the folder "USB copies" when you press the button on the front, and only what is new on it. What it replaces is kept
  as an older version. It can also be copied as soon as it is plugged in, if you choose that. Or you open it on the page and choose
  what is copied, and where it goes. The stick is only read. [How](../rootfs/INTERFACES.md#copy-button-and-usb-sticks).
- Our [kernel patches](../kernel/patches/README.md) come in seven series. `fixes` is always there: without it, Windows 11
  refuses files that it reads from the NAS. The others are for speed (three), for signing with the crypto engine, for a recycle bin and rules for
  single folders, and so that file copies go before the tunnel of the torrents.
- Encrypted SMB is switched off if the kernel does not have the `dataplane` series. Without it, encryption is not safe
  on this processor.

## The web page
Two small programs in Rust, one of them in two roles:

- `featherd` shows the page. It cannot open your files itself.
- `feather-ctl` runs as root and makes the changes. It accepts a short list of commands and checks each one again.
- `feather-ctl files` opens, moves and deletes files for the page. It has no rights except for the shared folders.

The page is one file with no parts from elsewhere, about 60 KB on the wire. What not everybody needs is in small files of its own, which come from the NAS when
somebody opens it: Downloads, the pictures and videos, the copy from a USB stick, and Tailscale. The page asks for new numbers only while somebody looks at it. The NAS writes down the numbers for the graphs by itself, in memory.

There is no default password. For the first login you press the button on the front of the NAS, which shows that
the box is yours.

More: [web/README.md](../web/README.md), also on what is done against attackers.

## Torrents and the VPN
The torrent program lives in a network of its own in which there is nothing but a WireGuard tunnel. If the tunnel is down, it reaches nobody.
File sharing, the page and updates do not go through it. The owner drops the WireGuard file of their VPN provider
on the page. Without a VPN it is possible too, after a clear question.

More: [vpn.md](vpn.md), also on what a VPN does not hide.

## From anywhere: Tailscale
Off until the owner [switches it on](guide.md#from-anywhere-with-tailscale). Until then nothing of it is loaded, and only its service sleeps. Then the NAS gets a second part, as it gets
the one for the torrents: signed, loaded from the release, checked and kept on the disks.

- **The program** is a small one of ours, in Go, around Tailscale's own code. It finds the other devices and encrypts, and it is the end of the tunnel. It runs as a user without any rights,
  in a folder in which there is nothing but itself and the list of certificate authorities, and gets two things from us: a network device (`tailscale0`) and a line to its supervisor.
- **The supervisor** is `feather-ctl tailscale run`, as root. It makes the device, sets the address, keeps what the program has to remember, and starts it again if it
  falls silent. It believes nothing that the program says: an address, a name or a link that does not look exactly as it should is thrown away.
- **The firewall** lets in from there only the page, the shared folders, SSH and the question "are you there?" (ping). The NAS answers, and opens no connection into that network. The program itself
  reaches neither the services of the NAS nor the devices in your home, except for the name server, UDP from its one port for a direct connection to one that has Tailscale too (the firewall cannot see which one has), and a server of your own if it is there.
  While it is on, one more port takes encrypted packets (UDP 41641), and the program throws away whatever does not come from your network.
- What the page and the file server hear from there goes the same way as at home, with the same sign-in.

Why it is made like this: [decisions](decisions.md#from-outside). What is in it: [parts/tailscale](../parts/tailscale/README.md). Files and commands: [INTERFACES.md](../rootfs/INTERFACES.md).

## Updates
An update is always the whole system.

1. Once a day the NAS asks GitHub for the first 512 bytes of the newest release: version, one line of news, signature.
2. If there is something newer, the web page says so. Nothing is installed without a click.
3. The NAS downloads it and checks the signature. Older versions and foreign files are refused.
4. It goes into the place that is not in use, and is read back. The running version stays.
5. The NAS restarts into the new version, for one try. If that is not healthy after 10 minutes, the NAS restarts into
   the old one.

The page also has a button to go back to the version before. A system that you build yourself asks nobody, unless you
give it an address with `UPDATE_URL`.

How releases are made: [releases.md](releases.md).

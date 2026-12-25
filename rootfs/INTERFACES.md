# Names, files and commands in the image

What the parts of the project rely on: `web/` calls the scripts of the image, the image calls the tools of `boot/`, and the
kernel has to offer what both need. Whoever changes one side finds here what the other one expects.

The system is one read-only image that is unpacked into RAM at every start. Nothing written to it
survives a restart, except the files listed under "Settings". Programs: BusyBox (init, `runsv`
supervision, shell), musl. No systemd, no apt, no smartctl, no D-Bus.

| What | Where |
|---|---|
| Services | `/etc/sv/<name>/run`, supervised. `/usr/bin/sv restart ksmbd`. Names: `board net time ssh ksmbd discover mdns ctl files web watch cron log torrents vpn` |
| `web` | runs `/usr/bin/featherd` as **root**; it binds port 80 and becomes user `feather` itself |
| `ctl` | runs `/usr/lib/feather/feather-ctl serve` as root |
| `files` | runs `/usr/lib/feather/feather-ctl files` as **root**; it opens `/run/feather/files.sock` and becomes user `feather-files` itself, with the group `feather-owner` if the image has it. Holds nothing open on the disks while nobody uses the file list. Starts `feather-ctl marks`, a small process that only notes who has deleted something. `feather-ctl files ping` (root) asks it for an answer: exit 0, or 1 after at most 10 s and a sentence. Wakes no disk; if it fails, `sv restart files`. While a disk is silent, a deletion can end with an error on the page, and files can be in the bin all the same, some of them without an Undo. Nothing is lost. `feather-ctl tidy` (root) does the daily tidying of the recycle bins at once, for tests |
| Reload the file server after a config change | `/usr/sbin/ksmbd.control --reload`. It returns before the change counts; `/usr/lib/feather/sharing` waits for that. **If `ksmbd.conf` has a wrong line, the folders and rights of before stay in use**, also a right that was just taken away. Only the log says so (`dmesg`: "the shares stay as they were"). The page never writes such a file, so this can only happen by hand. New accounts count all the same. **At the next start of the file server, such a file shuts everybody out**, until it is corrected. A damaged line in `ksmbdpwd.db` keeps that account as it was, and shuts it out after the next start of the file server |
| End the connections of one person | the name into `/sys/class/ksmbd-control/end_sessions`. Exists with the kernel series `shares`. See [there](../kernel/patches/shares/README.md#end-the-sessions-of-one-person) |
| Restart, shut down | `/sbin/reboot`, `/sbin/poweroff` (clean: stops services, unmounts, stops the mirror). Within the first two minutes they also keep a version that was confirmed before as the one to start |
| QNAP's system once | `/usr/lib/feather/rescue-once`, then `/sbin/reboot`. It also makes `/run/feather/rescue`, which tells the stop script not to choose featherNAS again |
| Helper scripts | `/usr/lib/feather/`. Exit 0 = done; else one plain sentence on stderr that may be shown |
| Which disks are in the bays | `/usr/lib/feather/bays`: like `boot-ctl bays`, but does not wake sleeping disks |
| Runtime state | `/run/feather/` (0755) |
| Log | kernel log only: `/bin/dmesg`. After a crash: `/run/feather/last-crash` |
| Timed jobs | first Sunday of the month 04:30: `feather-ctl disks check`. Daily 04:10: every executable in `/usr/lib/feather/daily.d/` |
| SSH | keys only: `/root/.ssh/authorized_keys` (a setting) and the key given at build time (`FEATHER_SSH_KEY`, not a setting) |

## Settings
Only these files survive a restart. After changing one, call **`/usr/lib/feather/settings save`** (root;
returns when it is stored and read back; does nothing if nothing changed). Limit 63 KB compressed.
- everything in `/etc/feather/` (admin password hash, `board.conf`, `data.conf`, `network`, `look` of the page, ...)
- `/etc/ksmbd/ksmbd.conf`, `/etc/ksmbd/ksmbdpwd.db`, `/etc/ksmbd/ksmbd.subauth` (random identifier of this server)
- `/etc/dropbear/` (host key), `/root/.ssh/authorized_keys`, `/etc/hostname`

They are stored in the boot area of every disk, as a block of 64 KB: 512 bytes
`FEATHER1 <number> <bytes> <sha256> <mark>\n` padded with zeros, then a gzip tar of at most 65024 bytes. Two places are used in
turn, odd numbers in `SETTINGS_1` and even ones in `SETTINGS_0` of `boot/layout.conf`. The highest valid number with our
mark wins.

`/run/feather/settings` says how the start went: `loaded`, `new` (first start) or `nowhere` (no place
to store them yet: changes are lost at restart until the disks are set up).

**Disks of another featherNAS.** The mark in a settings block is the first 32 hex digits of the SHA-256 of
`featherNAS settings <address of the network port>\n`.
`settings load`, `settings judge` (called at the start and when a disk comes or goes) and `settings take` keep
`/run/feather/foreign`, one line `DISK NUMBER VERDICT` for each disk that was looked at. `NUMBER` is the kernel's `diskseq`, so a
disk that is put in again counts as new.

| Verdict | Means |
|---|---|
| `own` | our mark, or no settings on it. May be written |
| `foreign` | another NAS's mark. Nobody writes to it, there is a message, `disks setup`, `replace` and `adopt` make it ours |
| `borrowed` | the same, but there is no disk of ours. Its name, folders, file accounts and time zone are used. Not its login, its SSH keys, its network address, its data area or anything that could run. So the page shows the setup, and "Keep my files" (`disks adopt`) makes the disks ours. Until then only the start markers are written |

- Settings without a mark (versions up to 2026.12.24.4) count as ours as long as nothing here has our mark. They get it at the
  first start. Older versions ignore the mark, so going back works.
- No address of its own (port dead, or `00:50:43:...`, which U-Boot makes up when its own settings are damaged): the mark that is on
  the disks counts as ours. With two different marks, nothing is written until the port works again.
- If our disk appears only after the start, its settings are not overwritten. A message asks for a restart.

In `ksmbd.conf` the `[global]` section is **replaced by the image's own at every start**
(`/usr/share/feather/ksmbd-global.conf`), so that updates can improve it. Shares are kept as they are, except
those whose path is not inside `/srv/data/` or `/srv/data2/`: they are removed at every start.
`smb3 encryption` is `disabled` unless the kernel has the `dataplane` patches (`uname -r` contains `+dataplane`): without
them, encrypted transfers are not safe on this processor.
`/etc/feather/timezone` holds a POSIX time zone such as `CET-1CEST,M3.5.0,M10.5.0/3`. It is used for the
names of USB copies. None = UTC.

## Network and name
| Command | Does |
|---|---|
| `/usr/lib/feather/network apply` | tries `/etc/feather/network` (`mode = auto`, or `mode = fixed` with `address`, `gateway`, `dns`, `-` = none). **Goes back by itself after 120 s** unless confirmed. Do not call `settings save` in between |
| `/usr/lib/feather/network confirm` | keeps it and saves the settings. Call it when the page is opened under the new address. `/run/feather/network.good` exists while a trial runs |
| `/usr/lib/feather/name apply` | reads `/etc/hostname`, tells the file server and the discovery services, saves the settings. Cuts running file copies |

With a fixed address the NAS also keeps 169.254.100.100, so plugging it straight into a PC always works. It never gives a fixed address
up. If another device has it too, `/run/feather/alerts/address` says so, until that is over (it looks every 30 s).

With an address from the router: `/run/feather/lease` has it, and how long it runs. When the cable comes in, the NAS first asks the router
that has given the address (`network plugged`). If that one is silent for 2 s, it asks everybody, and also for the address that it has. It
keeps that as long as the lease runs and nobody else has it, also if no router answers. Then it has 169.254.100.100 as well.

With both addresses, the name service (`mdnsd`) says both after each start, the normal one first, until somebody on the network asks a
question. From then on whoever asked last decides: after a PC with an address in 169.254.x.x both, 169.254.100.100 first; after any
other only the normal one.

## Disks and first setup
At the first start there may be no disk, blank disks, or disks with other people's data. The page must
work in all cases. **Nothing writes to a disk until `disks setup`, `adopt` or `replace` names it.**

| Command | Does |
|---|---|
| `/usr/lib/feather/disks list` | JSON: `{"data":"none","mode":"","looking":false,"modes":["mirror","separate","stripe","single"],"disks":[{"name":"sda","model":"WDC ...","serial":"...","bytes":1000204886016,"state":"blank","detail":"","failed":0}]}` |
| `disks setup mirror sda sdb` | **ERASES** both, makes the mirror and `/srv/data`. Exit 0 = ready to use (the copy between the disks goes on in the background). Takes up to a minute |
| `disks setup single sda` | the same with one disk. `replace` later adds the second and makes it a mirror |
| `disks setup stripe sda sdb` | RAID 0: one large area, everything is lost when one disk fails |
| `disks setup separate sda sdb` | two areas: `/srv/data` and `/srv/data2` |
| `disks adopt <uuid>` | uses an existing featherNAS data area again (settings were lost). Erases nothing |
| `disks replace sdb` | **ERASES** sdb and makes it the second half |
| `disks retry` | takes a disk back into the mirror that had stopped working. Exit 1 and a sentence if it does not work |
| `disks status` | JSON: `{"state":"ok","mode":"mirror","missing":0,"action":"recover","percent":12.5,"mismatches":0,"evened":0,"evened_time":0}` |

`looking` is true while a disk may still show up: during the first 40 s, and whenever the kernel is working on a
connection. **Do not offer a setup then, say "Looking for disks".** `feather-ctl disks scan` is called by the
image after every change of the disks, and once more 45 s after the start; also call it when the setup or
the Disks page opens.
`data` and `state`: `none` (not set up), `ok`, `degraded` (works, one disk missing), `failed` (was set up,
cannot start). `modes` is empty while the data area works. `action`: `idle`, `resync` (first copy),
`recover` (new disk is filled), `check` (monthly comparison).
Disk `state`: `blank`, `member` (in use), `feather` (featherNAS disk that is not in use, `detail` = its uuid),
`foreign` (`detail` says what is on it, for example `QNAP system`, `ntfs`, `ext4 swap`).
`failed`: 0, or the unix time at which this disk had stopped working.

Which disk of a mirror is used, when they are not the same any more:

| What has happened | What the NAS does |
|---|---|
| a disk was only pulled out, and is put in again | it goes back into the mirror by itself |
| a disk did not do its work, and the kernel has thrown it out | it **never** comes back by itself, also not after a restart. `/etc/feather/failed-disks` (a setting) has its serial number, the alert `failed-<disk>` names it, only `retry` or `replace` takes it again |
| the same, and then the good disk is pulled out by mistake | nothing is started from the failed one, and no new setup is offered. The alert `data` asks for the good one, and with it everything goes on |
| the NAS starts with the failed disk only | it is used. The alert says that newer files may be on the other one, and never "replace it" |
| both disks were used alone, one after the other | nothing is ever put together. The one that was used longer (`Events` in the papers of md) is in use. The alert `mirror` says which one that is, that the other one has files of its own, and how to look at them. `replace` erases that one, after the question on the page |
| the one that was used longer appears while the NAS runs | the alert asks for a restart, then it is in use. Until then `replace` refuses to erase it |

**A disk that is there but does not answer** would hold up everything that asks it, for minutes. So the script `bays` asks each new disk
first, all at the same time: one block within 15 s, then eight more within 5 s. Who cannot do that gets a line `DISK NUMBER` in `/run/feather/silent` (`NUMBER`: the
kernel's `diskseq`) and an alert, and does not exist for `disks`, `settings` and `boot-ctl` until it is plugged in again or the NAS
restarts. `bays all` lists it as well. The kernel itself reads the partition tables of all disks before our first program runs. It waits 20 s for
that and then goes on (`kernel/patches/fixes/0010-init-do-not-wait-for-ever-for-a-disk-that-does-not-a.patch`). **So nothing at the start may call a plain `sync`:** it waits for every disk, also for
one that does not answer.

When both disks were gone for a moment and come back under new names, the data area is started again by itself, with a note. If that does not
work, the NAS restarts (not within its first 10 minutes).

## The very first start (since 2026.12.24.8)
A system that starts on a NAS for the first time goes back to QNAP's after 15 minutes, unless a person confirms it. It
may look fine from the inside and still be out of reach, and only somebody outside can tell. Until now that needs SSH and
`boot-ctl good first`. A published image has no SSH key, so there the front button does it.

**What counts: a person at the NAS *and* a way to its page.** The button alone is not enough, because somebody who cannot
find the NAS in the network would confirm a system that nobody reaches. An open page alone is not enough either: routers and
PCs open port 80 by themselves. So one of these:

| Who | How | Why it is proof |
|---|---|---|
| the new owner | has the setup page open on a phone or PC, and presses the copy button. This is the same press that makes them the owner, so there is no extra step | the page was reached from the network, and somebody stands at the NAS |
| the owner of settings that are there already (installed again) | signs in on the page. No button | the same, and they know the password |
| somebody with SSH | `boot-ctl good first`, as before | |

It is confirmed at the moment of the press, not only when name and password are complete. So nobody is thrown out while typing.
Whoever is in the same home and can press the button can also pull the disks out; confirming gives no access to any file.

| What the owner sees and hears | Means |
|---|---|
| light blinks green fast | the NAS is starting |
| light blinks green slowly, one short beep | ready, waits for you: open the page, press the button |
| one short beep at the press | the press was noticed |
| a second beep within 10 s, light steady green | confirmed: this system stays |
| no second beep, light still blinks slowly | nobody has the page open. Open it and press again |
| light red | there is a message on the page |
| nothing done for 15 minutes | the NAS restarts, and QNAP's page comes. The next restart tries featherNAS again |

How: when a page gets the answer "yours" for the button, and after a sign-in, `featherd` sends `start keep` to `feather-ctl`, but only
for a visitor from the network, not from the NAS itself. That makes `/run/feather/reached`. The script `healthy` is waiting for it and
calls `boot-ctl good first`. So a press that comes early counts as well, and a system in which something else does not work is not
confirmed by it. If it cannot be stored, there is an alert, and the next press tries again. `/api/hello` has `"first_start":true` as
long as the NAS waits.

## File sharing
| What | Where |
|---|---|
| Data area (ext4) | `/srv/data`, one folder per share: `/srv/data/<share>` |
| Owner of all shared files | user and group `feather-files` (1000), set as `force user` / `force group` in `[global]` |
| Config, accounts | `/etc/ksmbd/ksmbd.conf` (0644), `/etc/ksmbd/ksmbdpwd.db` (0600), tool `/usr/sbin/ksmbd.adduser` (ksmbd-tools 3.5.7) |
| Shares and accounts | none until the page makes them. A share without a user list is open to every account |
| Rules of a single folder | on the folder: owner and group `root`, access list (`system.posix_acl_access`) with `group:<number>` for each person and `group:feather-owner`. Made by `feather-ctl folder access`, read by `web/common/src/rules.rs`. How it works: [rules.md](../kernel/patches/shares/rules.md) |
| Numbers of the people | `/etc/feather/people`, one line `name number`. A setting. Random, made with the person and removed with the person. `feather-ctl people apply` puts them into `/etc/passwd` and `/etc/group` at each start, but only if the kernel knows such rules (`/sys/module/ksmbd/parameters/folder_rules`) |
| Group `feather-owner` (1001) | may do everything in folders with rules. Only the file helper of the page has it, never the file server |

Whoever makes folders in the data area as root: a folder that does not belong to `feather-files` counts as a folder with rules.
Without an access list everybody can open it and nobody can change it, or nobody gets in, as its mode says.

## Downloads (torrents)
A part of the system that not everybody needs, so it is not in the image. It is one signed file of its own, and Transmission comes with it.

| What | Where |
|---|---|
| Parts | `/usr/lib/feather/part get\|put\|open\|close NAME`. Stored in `/srv/data/.feather/parts/NAME-VERSION.part`, the newest two. Unpacked into a RAM disk `/run/feather/part/NAME`, only while it is used. Loaded from the folder where the updates come from, as `feathernas-NAME.part`. A part has the header of an update with another first line, `FEATHERNAS-PART 1 torrents-1`. The number at the end goes up when a part needs a newer system. Without a part, or with a damaged one, everything else works |
| Service | `torrents`, script `/usr/lib/feather/torrents`. Sleeps while it is switched off. `torrents names`: the name server has changed. `torrents clean`: before the data area is stopped. The settings of Transmission are written by itself, with its own rights, in its world (`feather-ctl torrents enter`) |
| Settings | `/etc/feather/torrents.conf`: `on`, `share` and `path` (where new ones go), `speed` and `up` (KB per second, 0 = no limit), `after` (`none`, `fair`, `long`). Changed with `feather-ctl torrents on\|off\|set` |
| Which way | `/etc/feather/torrents.network`: one word, `vpn` or `open`. Anything but exactly `open` is the VPN, and without the file nothing starts. It can be changed only while Downloads is off: the service holds `/run/feather/torrents.lock` from before it reads the word until Transmission has ended, and `feather-ctl vpn way` needs that lock. The service reads the word once, gives it to `torrents prepare WAY` and `torrents enter WAY`, and both refuse if the file has another one |
| Everything that was loaded | `/srv/data/.feather/torrents/vpn` and `.../open`, for each way: `state` (Transmission's own), `files/ID`, `list` (ours, only for root), `way` (whose folder this is; nothing starts in the folder of the other way), `identity` (behind which key and server its numbers were seen). No PC sees `.feather` |
| For the page | `/run/feather/downloads.json` (settings and list, from `feather-ctl`), `/run/feather/torrents.json` (`{"state":"off\|getting\|failed\|nodisk\|waiting\|starting","text":""}`, from the service) |
| Control | the unix socket `/run/feather/part/torrents/world/run/rpc.sock`, only for `featherd`. No port |

- **The world of Transmission** is the folder `world` of the part: chroot, user `feather-torrents` (902) with no other group, no rights, no new ones, a list of
  refused system calls, 160 MB of memory at most, lowest priority, first to go if the memory runs out. In it are only the program, its state and its files.
- **When one is complete:** `feather-ctl torrents take` gives its files to `feather-files` and waits until they are on the disk. The file helper gives them a second
  name in the shared folder (a copy, if that is on another disk). So Transmission can go on sharing what it can only read now, and nothing needs
  space twice. When it is no longer shared, the first name goes. Folders with rules of their own work as targets: rules are only on folders.
- **What the disk did not take is never ready.** `take` first writes `taking` into `list`, and only a good end takes that word away. Anything else
  means `check`, and the page says so (`fault`). The kernel tells about a lost write only once, so the service `ctl` keeps one file on the disk open
  from `torrents prepare` until `torrents end`, and hears of all of them. If it has not looked all the time, everything unfinished is checked.
  Before a check the files go back to `feather-torrents`, and out of the memory: what is read is what is on the disk.
- **A finished one gets into its folder only once.** First `list` notes which folder it is (`dir`), then it lies there under a hidden name
  (`.feather-...`), then `list` notes what it is (`ino`), then it gets its name. Whatever breaks off in between, and whatever the owner renames or
  moves in the meantime, the next try goes on with these. If it or the folder is gone, nothing is done before he has chosen (`gone`).
- **Which file or folder something is** (`Stat::id`): its number on the disk together with its time of birth, from `statx`. The number alone goes to
  the next new file as soon as something is deleted. Before Transmission's own files are deleted, all of them must be in the shared folder.
- **What Transmission has loaded is deleted in one place only** (`release` in `featherd`), and only if the owner has all of it, or has said "Remove anyway" or
  "Delete the second copy". If some of it was renamed, moved or deleted, it stays and the page says so (`kept`). The sharing ends in any case when its time is over.
- **After a power cut or crash,** everything that was not complete is compared with its checksums before it counts. `feather-ctl torrents prepare`
  marks each of them in `list` before Transmission starts (`check`), and the mark goes when that check has come to its end. A restart or a pause
  in the middle of it changes nothing about that. `running` says whether the last end was a clean one, `/run/feather/torrents.went` that it runs now.
- **What is in a shared folder is known by its number on the disk** (`ino` in `list`), not only by its name. If something else has the name now,
  "Remove, its files as well" leaves it alone.
- **Less than 5 GB free:** the speed for loading is 0 until there is room again.

## Copy button and USB
The button runs `/usr/lib/feather/feather-ctl button copy`. To start the copy, call
**`/usr/lib/feather/usb-copy`** (returns when finished; run it in the background). It copies all sticks to a
new folder `/srv/data/<usb_copy_to>/2026-12-24 15.04.05/`, with `usb_copy_to=USB copies` in
`/etc/feather/board.conf`. Progress in `/run/feather/usb.json`:
`{"state":"copying","files":12,"skipped":0,"failed":0,"bytes":1048576,"total":2097152,"message":""}`. `state` is
`copying`, `done` or `failed` (then `message` says why). `failed` counts files on the stick that could not be
read; the copy goes on, and with `done` the `message` names the first five. `skipped` are links and devices.
2 % of the disk, at most 4 GB, always stay free; the copy stops with a message before that.

## The VPN of the torrents
The design and its reasons: [docs/vpn.md](../docs/vpn.md). All of it is in `web/feather-ctl/src/vpn`.

| What | Where |
|---|---|
| `vpn` | runs `/usr/lib/feather/feather-ctl vpn run` as root. Makes the room, finds a server, stays with it. May be restarted at any time: room and tunnel are in the kernel and stay |
| How torrents go out | `/etc/feather/torrents.network` (a setting): `vpn` or `open`. Missing: nothing chosen, nothing starts. Anything but exactly `open` counts as `vpn`. Changed only with `feather-ctl vpn way`, and only while Downloads is off |
| Settings and keys | `/etc/feather/vpn.conf` (0600, a setting) |
| The room | `/run/feather/vpn/net`, a network namespace as a file. In it are `lo` and `wg0` and nothing else. It is there before the tunnel is, and stays the same when server or key change |
| Name servers for the torrent program | `/run/feather/vpn/resolv.conf`, there before the room |
| `/run/feather/vpn/identity` | changes with key, account and provider. The torrents then throw away their number in the DHT |
| `/run/feather/vpn/server` | through which server the torrent program has been seen. Before the tunnel leads to another one, the service ends that program and removes this file, and the next start has new numbers |
| `/run/feather/vpn/tunnel-of` | the same for the tunnel that is in the room now. If they differ, the service takes the old tunnel away before anything else |
| How it is | `/run/feather/vpn.json`: `state` (`off`, `clock` = waits for the right time, `connecting`, `up`, `down`), `text`, `provider` (`mullvad`, `other`), `server`, `servers` (how many the file has), `country`, `city` and `address` (what others see), `checked` (when that was asked), `since`, `handshake`, `device` (what the provider calls this key), `made` (when the file came). Everything but `state` and `text` may be missing or null |
| The one door | `world::enter()`: whoever starts the torrent program calls it as root with the way that was read, right before `chroot` and the change of the user. It puts the thread into the room, or loads the firewall rules for the way without VPN, or refuses |
| Files in the torrents part | `/run/feather/part/torrents/ask/`: `ask` (TLS), `roots.crt` |
| Users | `feather-torrents` (902): the torrent program and nobody else. `feather-vpn` (903): `ask` |
| Firewall | set `tunnel` in `table ip feather`: server, its port, our port. Set `partners`: the port for callers from outside, only without VPN. `table ip torrents`: only without VPN |

## Status files
| File | Content |
|---|---|
| `/run/feather/board.json` | `{"temp_board":38,"temp_cpu":55,"temp_disk":34,"fan":"low","fan_ok":true,"light":"status-green","disks":{"sda":"awake","sdb":"asleep"}}`, -1 = unknown |
| `/run/feather/smart.json` | `{"updated":<unix time>,"disks":[...]}` with the field names of `smartctl --json`: `device.name`, `model_name`, `serial_number`, `user_capacity.bytes`, `smart_status.passed`, `temperature.current`, `power_on_time.hours`, `ata_smart_attributes.table[]` (`id`, `value`, `worst`, `thresh`, `raw.value`). Refreshed every 30 min, only while a disk is awake. There is no `smartctl` |
| `/run/feather/alerts/<name>` | one line of plain English per problem; any file turns the light red, and each new one is one long beep. The service `watch` looks every 20 s and makes and removes `readonly`, `spots`, `mismatch`, `sharing` (asked with the script `sharing`) `page` (the web page does not answer: then only the light can say it) and `watch` (one of its own looks hangs for more than 3 minutes) |
| `/run/feather/notes/<name>` | like an alert, but without the red light: good to know, nothing is wrong now. `last-end`: "The NAS restarted by itself on 24 December at 11:23, because the system had crashed." Gone after the next normal restart |
| `/etc/feather/notes/<name>` | the same, but a setting: it stays, also over restarts, until somebody has read it (`feather-ctl note read TEXT`). `repaired`: files may be missing after a repair of the data area |
| `/run/feather/notes/one-disk`, `spare` | the NAS has started with one disk of a mirror, and when that was last used; the second copy of the system on the disks is damaged (from `boot-ctl spare`) |
| `/run/feather/notes/passwords` | 50 wrong passwords for the shared folders within about an hour, and the last name (from `ksmbd.mountd`) |
| `/run/feather/clock-at-start` | what the clock said before the network was there, and the seconds since the start. For `clock.rs` of `feather-ctl`, which keeps `/etc/feather/clock-steady`: since when the clock has run evenly. The recycle bins need 30 days |
| `/etc/feather/claimed` | the first login is new: for how long, and accounts, access and small settings from before it, which five presses of the button put back. Gone after an hour of running. Only for root. If that could not be finished, there is `/run/feather/alerts/start-over`, and the next login does it again. If there is no such file (a login from an older version), five presses only delete the login, and `/etc/feather/notes/start-over` says so |
| `/run/feather/last-end` | how the last run ended, if known: `clean`, `crash`, `hang` (the watchdog), `power`, or `disks` (they had refused to be written: the note about them is the reason) |
| `/run/feather/healthy` | exists once this start is confirmed good |
| `/etc/feather-release` | `VERSION=2026.12.24` `BUILT=<unix time>` `KERNEL=6.18.71` `BUILDROOT=2025.02.21` |

## Updates: the whole image
| Command | Does |
|---|---|
| `/usr/lib/feather/update check` | asks the server, prints and stores in `/run/feather/update.json`: `{"checked":<unix time>,"online":true,"version":"2027.01.03","release":"v0.8","bytes":6900000,"notes":"one line","worked":<unix time>,"failing":0}`; `worked`: the last check that really reached the server, 0 = never; `failing`: since when it fails, 0 = it works. Both survive a restart (stored when they turn, or weekly). Empty version = nothing newer. Also runs once a day. If the answer is not from featherNAS: it counts as failed, exit 1 and a sentence on stderr, after the JSON; with a wrong signature also `/run/feather/alerts/update` |
| `update install` | downloads that version, then as below |
| `update install FILE` | checks signature and version, writes the other slot, reads it back, arms one trial start. Then call `/sbin/reboot` |
| `update status` | JSON: `{"running":"2026.12.24","slot":"a","other":"2026.11.30","next":"a","state":"good"}`; `state` is `trial` until confirmed, `rolled-back` if the last update did not start properly |
| `update rollback` | the next start uses the other version |

`/etc/feather-update.pub` holds one public key per line; a signature from any of them is good. The download runs as the user `feather-net` and ends after 14 MB.
By hand: put the file into `/tmp` (RAM, 16 MB: room for one version, the largest possible one has 14 MB). It is checked while it is copied to a folder of root. An update that does not become healthy is undone by itself.

## Ports, local network only
TCP 22 (only with a key), 80, 445, 3702. UDP 3702, 5353, 5355. IPv4 only.

## When a disk refuses to be written
A PC hears "done" as soon as a file is in the memory of the NAS. When no disk takes it then (the last one of a mirror, or one of a
RAID 0), `watch` stops the file system within 20 s (`trigger_fs_error` of ext4): from then on every copy fails at once with "write protected",
and everything on the disk can still be read. Files of the last seconds before that may be lost although the PC has shown no error;
the message says so. It comes first, because stopping can take long: md tries what was refused again, each 512 bytes alone, and until then nobody else
gets an answer from the disk. For the message after the restart, `/etc/feather/disks-refused` is stored at once, but on a very slow disk that takes many minutes as well. With a second disk of a mirror nothing is lost and nothing is stopped. A place that cannot be **read** never stops anything: there is a
warning (`spots`), and saving goes on. After a restart it works again, until something is lost again; then the disk has to be replaced.

**The monthly comparison** of the two disks: if it finds places that are not the same, `watch` evens them out once (`repair` of md) and
compares again, without a red light. Then `disks status` has `"evened":19,"evened_time":<unix time>` for a calm line on the page. Only if there are
some again, there is the alert `mismatch`. The state is a setting, `/etc/feather/mirror-check`. Healthy disks should have none, because
`disks` sets `stable_writes`: a page is not changed while it is on its way to both disks.

## Sleeping disks
The page may call `disks list`, `disks status`, `feather-ctl disks scan`, `update status` and `settings save` at any
time: while a disk sleeps they answer from memory and do not wake it. SMART skips a sleeping disk and keeps its
last values. `boot-ctl` always reads the disks. After using `boot-ctl try` or `write` by hand, remove
`/run/feather/boot-state`, or the page shows the old state of the versions until the next start.

## Start
The image does not care whether it was started from a disk or, one day, from the flash memory. `rootfs/image.sh` links the root
file system **into** the kernel, adds the device tree and wraps it as one uImage with the name `feathernas-<version>`: one file,
one checksum, no `root=`, no separate RAM disk. `rootfs/sign.sh` puts a signed header of 512 bytes in front for updates; on the
disks there is only the uImage.

**Size:** 14 MB at most, that is one place in the boot area. Above 11 MB it could never move into the flash memory
([why](../boot/docs/stage2-flash.md#the-finding-that-makes-it-simple)).

| Word on the kernel's command line | Meaning |
|---|---|
| `feather.slot=a` or `b`, `feather.disk=0` or `1` | which image was started, and from which bay |
| `feather.settings=disk` | the settings are in the boot area of the disks |
| `feather.settings=mtd:<name>` | the settings are in this flash partition, 64 KB at its start and 64 KB at its middle. For stage 2, used in no image yet |
| `feather.pic=/dev/ttyS1` | serial port of the board controller, only for the emulator |

What happens, in this order:

1. The kernel unpacks the image. `/init` sets the fan to high and switches off the board controller's own watchdog (`0x67`, as
   Debian's qcontrol does on the TS-219P II). The kernel keeps feeding the chip's watchdog that U-Boot has armed. If the start
   gets stuck, a time limit of 180 s restarts the box. Then `feather-board` opens the watchdog (20 s), and nothing ever
   switches it off again: when the system stops, the next program takes it over, and the restart itself has the last 20 s.
2. The settings are loaded and the services started. SSH and the web page come up **with or without disks**.
3. If the settings name a data area, it is started, with one disk if the other is missing.
4. When SSH (if there is a key), the web page, the network and the file server (if there is a data area) have worked for 30 s
   in a row: `boot-ctl good`, then `/run/feather/healthy`. On the very first start `good` refuses. That is no alert, the light
   keeps blinking green, and `healthy` appears after `boot-ctl good first`.
5. A **trial** start that is not healthy after 10 minutes restarts and gets the old version.

## The tools of boot/
The build copies `boot-ctl`, `image/start-guard`, `image/rescue-once` and `layout.conf` from `boot/` to `/usr/lib/feather/`, and a
test compares them.

| `/usr/lib/feather/boot-ctl` | Does |
|---|---|
| `write a FILE` | puts a checked uImage into slot a on all disks and reads it back. Refuses the running slot |
| `try b` | next start: b as first choice, the running one as second |
| `good` | this start is confirmed: the running slot is armed again and is the first choice. From the first time on, U-Boot no longer goes to QTS when all tries are used up |
| `rescue` | the next start is QTS, once. Use `rescue-once`, which also tells the stop script |
| `state` | one line: `default=a next=a trial=0 failed=0 other=2026.11.30`. `trial=1`: started, not confirmed. `failed=1`: the last update did not come up and this is the old version. `other`: the version in the other slot |
| `disk sdb` | copies the whole boot area to a disk that has none |
| `bays` | which disks are in the two bays. `disks` and `settings` use no others |

Disks of another featherNAS, as judged in `/run/feather/foreign`: `good`, `write` and `try` leave out a disk that is `foreign` or
not judged yet, after waiting for the judgement for at most 60 s in all. `state`, `rescue` and `disk` leave out only what is
known to be `foreign`. `write` also leaves out `borrowed` ones. U-Boot does not know that file. So it marks an image on such a
disk as tried, and may start it once.

`disks setup` divides a disk into partition 1, the boot area (type `da`, at `AREA_LBA`), and partition 2, the data (from
`AREA_LBA + AREA_SECTORS`). It never writes inside the area. A disk without a boot area is given to `boot-ctl disk sdX`
afterwards.

## Kernel options
`kernel/ts219p.config` has them all. Leaving one of these out breaks something in the image:

| For | Options |
|---|---|
| start | `BLK_DEV_INITRD`, `KERNEL_XZ`, `TMPFS`, `TMPFS_XATTR`, `DEVTMPFS`, `WATCHDOG_HANDLE_BOOT_ENABLED`, `MAGIC_SYSRQ`, `PSTORE_RAM`, `PSTORE_CONSOLE` (their place in memory: `kernel/patches/fixes/0009-ARM-dts-kirkwood-ts219-keep-the-last-kernel-messages.patch`) |
| buttons, clock | `INPUT_EVDEV`, `RTC_HCTOSYS`, `RTC_SYSTOHC` |
| network | `IP_MULTICAST`, `NF_TABLES`, `NF_TABLES_IPV4` (the rules are in `table ip`) |
| VPN of the torrents | `NAMESPACES`, `NET_NS`, `WIREGUARD`. All other namespaces stay off, above all `USER_NS` |
| disks, files, memory | `MD_RAID0`, `MD_RAID1`, `SMB_SERVER`, `ZRAM` |
| USB sticks | `USB_STORAGE`, `VFAT_FS`, `EXFAT_FS`, `NTFS3_FS`, `NLS_UTF8`, `NLS_CODEPAGE_437`, `NLS_ISO8859_1` |
| settings in the flash memory (stage 2) | `MTD_BLOCK` |

All are built in (`=y`). Modules work as well, with `KERNEL_OUT` for `rootfs/build.sh`, but cost more space. The image needs none
of `CGROUPS`, `AUTOFS_FS`, `FHANDLE`, `IPV6`, `NF_CONNTRACK`, `NFSD`, `XFS_FS`, `IKCONFIG`, and no `HWMON` driver
other than the one for the chip's own temperature.

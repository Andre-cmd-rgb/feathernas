# Names, files and commands in the image

What the parts of the project rely on: `web/` calls the scripts of the image, the image calls the tools of `boot/`, and the
kernel has to offer what both need. Whoever changes one side finds here what the other one expects.

The system is one read-only image that is unpacked into RAM at every start. Nothing written to it
survives a restart, except the files listed under "Settings". Programs: BusyBox (init, `runsv`
supervision, shell), musl. No systemd, no apt, no smartctl, no D-Bus.

| What | Where |
|---|---|
| Services | `/etc/sv/<name>/run`, supervised. `/usr/bin/sv restart ksmbd`. Names: `board net time ssh ksmbd discover mdns ctl files web watch cron log torrents vpn tailscale` |
| `web` | runs `/usr/bin/featherd` as **root**; it binds port 80 and becomes user `feather` itself |
| `ctl` | runs `/usr/lib/feather/feather-ctl serve` as root |
| `files` | runs `/usr/lib/feather/feather-ctl files` as **root**; it opens `/run/feather/files.sock` and becomes user `feather-files` itself, with the group `feather-owner` if the image has it. Holds nothing open on the disks while nobody uses the file list. Starts `feather-ctl marks`, a small process that only notes who has deleted something. `feather-ctl files ping` (root) asks it for an answer: exit 0, or 1 after at most 10 s and a sentence. Wakes no disk; if it fails, `sv restart files`. While a disk is silent, a deletion can end with an error on the page, and files can be in the bin all the same, some of them without an Undo. Nothing is lost. `feather-ctl tidy` (root) does the daily tidying of the recycle bins at once, for tests |
| Reload the file server after a config change | `/usr/sbin/ksmbd.control --reload`. It returns before the change counts; `/usr/lib/feather/sharing` waits for that. **If `ksmbd.conf` has a wrong line, the folders and rights of before stay in use**, also a right that was just taken away. Only the log says so (`dmesg`: "the shares stay as they were"). The page never writes such a file, so this can only happen by hand. New accounts count all the same. **At the next start of the file server, such a file shuts everybody out**, until it is corrected. A damaged line in `ksmbdpwd.db` keeps that account as it was, and shuts it out after the next start of the file server |
| End the connections of one person | the name into `/sys/class/ksmbd-control/end_sessions`. Exists with the kernel series `shares`. See [there](../kernel/patches/shares/README.md#end-the-sessions-of-one-person) |
| Restart, shut down | `/sbin/reboot`, `/sbin/poweroff` (clean: stops services, unmounts, stops the mirror). Within the first two minutes they also keep a version that was confirmed before as the one to start |
| QNAP's system once | `/usr/lib/feather/rescue-once`, then `/sbin/reboot`. It also makes `/run/feather/rescue`, which tells the stop script not to choose featherNAS again. Refused once featherNAS is in the flash memory: then QNAP's system is gone |
| Helper scripts | `/usr/lib/feather/`. Exit 0 = done; else one plain sentence on stderr that may be shown |
| Which disks are in the bays | `/usr/lib/feather/bays`: like `boot-ctl bays`, but does not wake sleeping disks |
| What a disk is called | `/usr/lib/feather/disk-name sda`: "Disk 1 (serial number ending in 1A2B)". `swap_bays` in `/usr/share/feather/feather.conf`, then in `/etc/feather/feather.conf` (the last one wins) says which port is which bay. The page reads the same, in `web/common/src/settings.rs`. Nobody else may number the bays: somebody pulls out a disk because of it |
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

They are stored as a block of 64 KB: 512 bytes
`FEATHER1 <number> <bytes> <sha256> <mark>\n` padded with zeros, then a gzip tar of at most 65024 bytes. **All places hold the same:**
- the boot area of every disk, in `SETTINGS_1` (odd numbers) and `SETTINGS_0` (even ones) of `boot/layout.conf`
- the flash memory, if our system is installed there (stage 2): the partition `settings`, even numbers at its start, odd ones at its middle. It
  counts only if the partition `head` begins with `FLASH_MAGIC`. Before that, QNAP's files are in that place, and nobody writes there

**Nobody tells the system where its settings are.** It looks in all these places at every start, whatever has started it, and the highest valid
number with our mark wins. A place that has older ones, because of a power cut or because it was not there, gets the newest at the next `save`, and
every start calls that. The number is the time in seconds, or one more than the last one if the clock is not set or is behind. So if each of two disks was
used alone for a while, the last change wins, and a disk from an earlier life of the same NAS, which has the same mark, does not win when it comes back.

A disk without a boot area is asked for it only once: `/run/feather/no-area` has a line `DISK NUMBER` for each. Whatever makes a boot area while the system
runs has to remove that file, as `boot-ctl disk` does.

**Nothing is overwritten without a word:**
- Each block carries what came before it (`etc/feather/stored-before`, in use as `/run/feather/settings.known`; the lines are explained in the script):
  the last 100 blocks, and by serial number what was stored last on each disk. An older block that is in there is only an earlier state, and is
  replaced silently, however long the disk was away. One that is not was made while that disk was used without the others: it gets the newest settings as
  well, and the page says so, `/etc/feather/notes/settings-<disk>`, until somebody has read it. The note also names people that
  only that disk had, and the folders in the data area that nobody shares: the files in use can be from the one disk and the settings from the other.
- One exception is silent: after an update from a version without this list, blocks with a lower number that have no list either.
- **Other files:** if a disk has settings that name another data area than the one in use (`uuid`, `uuid2` in `data.conf`), time does not decide in
  silence. The later settings are in use, the disk is not written, and there is the alert `other-files-<disk>`, until a person starts the NAS
  with that disk alone or erases it. Example: a new disk that was only tried out in this NAS, and then one of the family's mirror beside it.
  If such a disk comes after the start, nobody has to restart: those in use stay in use, and get the higher number at once. Only a NAS without any data
  area waits for the restart (`settings-late`).
- **Before a person's choice replaces the settings of a disk** (`disks adopt`), `settings facts` takes over what it knows about disks and files (below),
  and a note names its people and its old name. The choice (`settings take`) holds until both blocks of that disk are written.
- `forget` settles what was on the disks that were there at that moment; their serial numbers are in the block. A disk that comes later is treated as
  above. If it has no files, it gets the new settings, with a note, and nothing else of it is taken over.
- **A block that cannot be read is not an empty one.** `save` does not write to a disk of which it could not read both blocks once in this start: alert
  `settings-unread-<disk>`. If the place of the boot area itself cannot be read, nobody knows whose disk it is: it has no line in `/run/feather/foreign`,
  nobody writes to it, and it is asked again each time. The alert is the same.
- As long as not every place has taken a store, no state counts as stored, and the next `save` writes again.
- **Six facts are taken over from such a block**, because they are about disks and files and no matter of taste: `failed-disks`, `disks-refused` with
  the word in its second line (if both have one, the worse one counts: `filling`, then no word, then `itself` and `gone`), the wish `compare`,
  `kept-disks`, `catching-up`, and the unread `notes/`. Everything else comes from the newest block only. A disk that a person has tried again or replaced, or that is part of a complete mirror, is in
  `/etc/feather/failures-settled` ("SERIAL TIME"): a mark from before that time is not taken over. A change in this file alone
  is not stored, it goes with the next one: every store wears the flash memory. `mirror-check` is not taken over, the halves have changed since.
- **The name of a disk is no proof.** `save`, `take`, `forget` and `facts` open every disk before they look whose it is, and hold it until the end: the
  kernel gives its name to nobody else meanwhile. Right before each write, `diskseq` has to be the one that was judged in this run.
- `save` always writes the older of the two blocks of each disk, never its newest. So a power cut loses neither settings nor facts.
- A disk that comes after the start and has a **higher** number, unknown to this start, is not written: alert `settings-late`. Until the restart the other
  places still get changes, with numbers below that one, and `disks setup`, `adopt` and `replace` are refused: the newer settings would know nothing of it.
- If something was changed and no place can take it, `save` ends with 1 and there is the alert `settings`. Only before the disks are set up
  (`nowhere`) it says nothing.
- `FEATHER2` and higher are for formats of later versions. This version still reads the `FEATHER1` block next to it, but does not write there, and says
  so: alert `settings-newer`. Only `take` and `forget` go over them, because then a person has decided.
  **No version may write a new format before its start is confirmed** (`/run/feather/healthy`): if it is taken back, the version before needs its settings.

`/run/feather/settings` says how the start went:

| | Means |
|---|---|
| `loaded` | settings found and in use |
| `new` | a place for them, and nothing of ours: first start, or the start after `settings forget` |
| `lost` | none can be read, but there were some: our system is in the flash memory, or a disk has a damaged block, a block of a newer version or a data area of ours. There is the alert `settings-lost`, and **nothing is stored by itself** until a person has made a new login (`/etc/feather/admin`). Otherwise the next start would look like a new NAS. `/run/feather/settings.lost` exists until the first start after the disks are in use again or the setup is finished (`/etc/feather/lost` remembers it over a restart): as long as it is there, the page says that the files are still on the disks, and the helper erases disks with our data only after the words ERASE MY FILES |
| `nowhere` | no place to store them yet: changes are lost at a restart until the disks are set up |
| `forgetting` | `settings forget` has begun, or was ended in the middle. The next `save` looks whether one of its blocks is complete: then it is `forgotten`, otherwise as before |
| `forgotten` | `settings forget` was called. Nothing is stored any more, restart the NAS |

**`settings forget`** is the clean start for a NAS that gets a new owner or a new beginning. It writes a block with the highest number and nothing in it
into every place, first into the flash memory, and then once more, so that no old password is left. As soon as the first one is complete, no power cut
and no disk that was there can bring the old login back. That the two halves of a mirror may differ (`compare`, `disks-refused`) is kept. One limit: a disk that was used while the clock was wrong and far in the future, and
was not there during `forget`, has a higher number, and wins. Files on the disks stay. Exit code 1 if a place could not be written.
Before that it asks every disk in the background, for half a minute at most. If one does not answer, has failed or is not in use, it says "Nothing was done"
and why, with exit code 1. The same if the settings of a disk cannot be read, or belong to other files. A disk that dies while it stores is waited for a minute at most.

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
names of older versions from USB sticks. None = UTC.

## Network and name
| Command | Does |
|---|---|
| `/usr/lib/feather/network apply` | tries `/etc/feather/network` (`mode = auto`, or `mode = fixed` with `address`, `gateway`, `dns`, `-` = none). **Goes back by itself after 120 s** unless confirmed. Do not call `settings save` in between |
| `/usr/lib/feather/network confirm` | keeps it and saves the settings. Call it when the page is opened under the new address. `/run/feather/network.good` exists while a trial runs |
| `/usr/lib/feather/name apply` | reads `/etc/hostname`, tells the file server and the discovery services, saves the settings. Cuts running file copies |
| `/usr/lib/feather/name signing` | reads `/etc/feather/signing` (a setting): with `asked`, only a device that asks for signatures gets them (`server signing = auto`). Anything else, or no such file: every transfer has one (`mandatory`). Restarts the file server, because it reads that only then. Exit 0 = done. The page changes it with `feather-ctl signing always` or `asked` |

With a fixed address the NAS also keeps 169.254.100.100, so plugging it straight into a PC always works. It never gives a fixed address
up. If another device has it too, `/run/feather/alerts/address` says so, until that is over (it looks every 30 s).

With an address from the router: `/run/feather/lease` has it, and how long it runs. When the cable comes in, the NAS first asks the router
that has given the address (`network plugged`). If that one is silent for 4 s, it asks everybody, and also for the address that it has. It
keeps that as long as the lease runs and nobody else has it, also if no router answers. Then it has 169.254.100.100 as well.

With both addresses, the name service (`mdnsd`) says both after each start, the normal one first, until somebody on the network asks a
question. From then on whoever asked last decides: after a PC with an address in 169.254.x.x both, 169.254.100.100 first; after any
other only the normal one.

## Disks and first setup
At the first start there may be no disk, blank disks, or disks with other people's data. The page must
work in all cases. **Nothing writes to a disk until `disks setup`, `adopt` or `replace` names it.**
`/srv/data` and `/srv/data2` are empty folders in memory until a disk is opened there. `/srv` is read-only for everybody, so nothing can end up in them.

| Command | Does |
|---|---|
| `/usr/lib/feather/disks list` | JSON: `{"data":"none","mode":"","looking":false,"modes":["mirror","separate","stripe","single"],"disks":[{"name":"sda","model":"WDC ...","serial":"...","bytes":1000204886016,"state":"blank","detail":"","files":false,"failed":0,"keep":false}]}` |
| `disks setup mirror sda sdb` | **ERASES** both, makes the mirror and `/srv/data`. Exit 0 = ready to use (the copy between the disks goes on in the background). Takes up to a minute |
| `disks setup single sda` | the same with one disk. `replace` later adds the second and makes it a mirror |
| `feather-ctl disks create`, which the page calls for `setup` and `replace` | afterwards the shared folders that are in the settings and not on the disks are made anew, empty. If there is only one data area now, those of the second one come into the first |
| `disks setup stripe sda sdb` | RAID 0: one large area, everything is lost when one disk fails |
| `disks setup separate sda sdb` | two areas: `/srv/data` and `/srv/data2` |
| `... --erase-files` | `setup` and `replace` refuse a disk with a data area of ours that is not in use (`"files":true` in the list), unless this is their last word. The page asks for ERASE MY FILES then. The old half of the mirror that is running does not count, `replace` has its own rules for it |
| `disks adopt <uuid>` | uses an existing featherNAS data area again (settings were lost). Erases nothing. Two separate disks are opened together if both name each other at `PARTNER` (see below). Otherwise, or if one of them comes later, `adopt` with its uuid adds it to a single disk. A pair that an older version has made gets these notes at the next start with both |
| `disks replace sdb` | **ERASES** sdb and makes it the second half. Of two separate disks, if `data` is `half`: sdb gets a new area in the place of the one that is missing, and the other disk is not touched |
| `disks retry` | takes a disk back into the mirror that had stopped working. Exit 1 and a sentence if it does not work |
| `disks status` | JSON: `{"state":"ok","mode":"mirror","missing":0,"action":"recover","percent":12.5,"mismatches":0,"evened":0,"evened_time":0}` |

`looking` is true while a disk may still show up: during the first 40 s, and whenever the kernel is working on a
connection. **Do not offer a setup then, say "Looking for disks".** `feather-ctl disks scan` is called by the
image after every change of the disks, and once more 45 s after the start; also call it when the setup or
the Disks page opens.
`data` and `state`: `none` (not set up), `ok`, `degraded` (works, one disk missing), `half` (of two separate
disks only one works, and its folders are shared; `feather-ctl disks scan` adds `"gone":"/srv/data2/"`, where the other folders were), `failed` (was set up,
cannot start). `modes` is empty while the data area works. `action`: `idle`, `resync` (first copy),
`recover` (new disk is filled), `check` (monthly comparison).
Disk `state`: `blank`, `member` (in use), `feather` (featherNAS disk that is not in use, `detail` = its uuid),
`unknown` (it is not proven that it has no files of ours: its table or the place of md's papers cannot be read, or they are wiped and there is still something behind them. `files` is true, and there is the alert `unclear-<disk>`),
`foreign` (`detail` says what is on it, for example `QNAP system`, `ntfs`, `ext4 swap`).
`keep`: true if this disk has files that the one in use could not store. Never say "pull it out" or offer to erase it then: the alert `mirror` has the steps.
`failed`: 0, or the unix time at which this disk had stopped working. Also for a `member` that md has just thrown out. `disks faulty`, which `watch` calls
then, asks for a new list (`feather-ctl disks scan`) at its end, so that an open page shows it.

Which disk of a mirror is used, when they are not the same any more:

| What has happened | What the NAS does |
|---|---|
| a disk was only pulled out, and is put in again | it goes back into the mirror by itself |
| a disk did not do its work, and the kernel has thrown it out | it **never** comes back by itself, also not after a restart. `/etc/feather/failed-disks` (a setting) has its serial number, the alert `failed-<disk>` names it, only `retry` or `replace` takes it again |
| the same, and then the good disk is pulled out by mistake | nothing is started from the failed one, and no new setup is offered. The alert `data` asks for the good one, and with it everything goes on |
| the NAS starts with the failed disk only | it is used. The alert says that newer files may be on the other one, and never "replace it" |
| both disks were used alone, one after the other | nothing is ever put together. The one that was used last is in use, see "Two halves that do not belong together" below. The alert `mirror` says which one that is, that the other one may have files of its own, and how to look at them. `replace` refuses to erase that one |
| the one that was used last appears while the NAS runs | the alert asks for a restart, then it is in use. `replace` refuses to erase it |
| nobody can tell which one was used last | the alert says so, and the same one is in use at each start. Once the NAS was started with the other one alone, that one is in use |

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
  the next new file as soon as something is deleted.
- **Before Transmission's own files are deleted, all of them must be in the shared folder:** as a second name of the same file, or as a copy, which
  has the same size, exactly the same time and no second name. The same name and size alone say nothing.
- **What an interrupted hand-over has left under its hidden name** is deleted only if everything in it is ours, by the same rule. Everybody who may
  use the folder can put something in there. Then it stays and gets a name that people see, "Left from a download".
- **What Transmission has loaded is deleted in one place only** (`release` in `featherd`), and only if the owner has all of it, or has said "Remove anyway" or
  "Delete the second copy". If some of it was renamed, moved or deleted, it stays and the page says so (`kept`). The sharing ends in any case when its time is over.
  If the power fails in the middle of that, `torrents prepare` brings it to its end. It knows it by the closed folder `...__XXXXXX`, into which
  Transmission moves everything first.
- **After a power cut or crash,** everything that was not complete is compared with its checksums before it counts. `feather-ctl torrents prepare`
  marks each of them in `list` before Transmission starts (`check`), and the mark goes when that check has come to its end. A restart or a pause
  in the middle of it changes nothing about that. `running` says whether the last end was a clean one, `/run/feather/torrents.went` that it runs now.
- **What is in a shared folder is known by its number on the disk** (`ino` in `list`), not only by its name. If something else has the name now,
  "Remove, its files as well" leaves it alone.
- **Less than 5 GB free:** the speed for loading is 0 until there is room again.

## Copy button and USB sticks
Nothing happens to a stick by itself. The button on the front copies all of it, and so does "Copy all to the NAS" on the page. `/etc/feather/usb` (a
setting) says when a whole stick is copied: `button` (also if there is no such file), or `plugged`: then also as soon as it is plugged in. The page
changes it with `feather-ctl usb when WORD`. The button works with both.

| What | Does |
|---|---|
| `feather-board` | sees that a USB disk has come, or a card in a card reader, and calls `event usb` |
| `/usr/lib/feather/usb-plugged` | ends at once if `/etc/feather/usb` does not say `plugged`. Otherwise it waits until the setup is finished (`/etc/feather/setup-done`), `/run/feather/healthy` exists and the disks can be written to, as long as the stick is there. Then `feather-ctl usb plugged`. After a crash (`last-end`) it does not copy a stick that was plugged in at the start: the stick may be the reason. The note `usb` says so |
| `/usr/lib/feather/feather-ctl button copy` | the button. Before there is an owner: the proof that somebody is at the NAS |
| both | make the shared folder "USB copies" if it is not there, call `usb-copy`, and show the job on the page. `/run/feather/usb-last.json` has the line about the last copy: `{"at":<unix time>,"ok":true,"text":"Copied from KINGSTON: 12 files new, 3 changed."}` |
| **`/usr/lib/feather/usb-copy`** | copies all sticks and returns when it is done. Everything is compared with the NAS. `usb-copy new`: only those that it was not at yet, as `/run/feather/usb-seen` knows (disk and `diskseq` of the kernel) |
| `/usr/lib/feather/feather-tool unclean DEVICE` | was this file system not closed properly? Exit 0: it was, 1: it was not, 2: and it must not be copied |
| `/usr/lib/feather/usb-sticks` | the names of the USB disks that are plugged in. `usb-sticks new`: as above |
| `/usr/lib/feather/usb-mount` | the only place that opens or closes the file system of a stick, for all of this. Always for reading only, and the folder around it is closed to everybody but root (0700) |
| `/usr/lib/feather/usb-open PART NUMBER` | shows the page what is on a part of a stick, see [below](#one-stick-on-the-page). `NUMBER` is the `diskseq`, so nobody gets another stick than the one that was asked for. `usb-open end` closes all of them |
| `/usr/lib/feather/usb-pick PART NUMBER HOW DATA` | copies what somebody has chosen on the page. `usb-pick end` ends it and clears up. `feather-ctl serve` does that when it starts and finds a copy that has gone on without it |

**On the disks.** `usb_copy_to=USB copies` in `/etc/feather/board.conf` is the folder below `/srv/data`. In it, each file system has one of its own:

| | |
|---|---|
| `KINGSTON/Files/` | each file as it was on the stick the last time. What is deleted on the stick stays here: people empty the card of a camera after copying it |
| `KINGSTON/Older versions/2026-12-25 15.04.05/` | what this copy has replaced, with the same folders around it, and the same rules on them |

- **Which stick it is:** the attribute `trusted.feather-usb` of its folder. It holds the kind, identity and size of the file system, the number of the
  partition, and maker, model and serial number of the stick. So the folder can be renamed. Two sticks with the same file system (copies
  of one image, many cheap new ones) get two folders. The price: a card in another card reader is a new one and is copied completely again.
  Two copies of one card in the same reader look the same. So everything is compared for a stick without a serial number, and in a reader (one with
  several places, or one that calls itself so). What is different goes to "Older versions".
- **Not with hard links between dated folders.** All names of such a file are one file: whoever changes it in one folder changes it in all of
  them, because the file server writes into the file. And a second name stays open for somebody who is shut out later, that is why
  shares do not allow them ([rules.md](../kernel/patches/shares/rules.md)). It would also cost 100,000 new names each time for a stick with 100,000 files
  on which nothing has changed.
- **What counts as unchanged.** With the button: only what was compared completely. By itself: the same size and the same time, but the content is
  compared if the time is before 2000, in the future, or on 1 or 2 January of any year: clocks that were never set begin there, and the next recording
  can look the same. The same size with
  another time is always compared. If somebody changes the copy on the NAS, that counts as well: the next copy puts the file of the stick there again and
  moves theirs to "Older versions".
- **A file counts as copied** only when it is on the disks, was read back from there, and is the same. Until then it has no name (`O_TMPFILE`), so
  after a power cut or when the stick is pulled out there is no half file.
- **"Done" has to be proven**, because people empty a card after it. Each file system gets a mark, which only `proven()` in `usb.c` sets, and without that
  mark on all of them the result is never `done`. What is wrong with one stick does not concern the others: they are copied, and each sentence names its stick.
  After each round of copying, the stick is counted again. It is done if that round
  found nothing more to copy, saw no less than any round before, and meanwhile the disk has refused nothing (`ioerr_cnt`, and "I/O error" in the log)
  and is still the same (`diskseq`, and it really reads something). What the kernel says about the **file system** counts from the moment it was opened,
  for all rounds: ext4 tells of damage once, and then leaves things out without a word. `usb-copy` writes "usb: opening sdc1" into the log for that.
  After 10 messages in 5 s the kernel leaves out the rest, so that is doubt as well. Its log holds 512 KB and belongs to all, so the copy reads it once a
  second. Lines that are gone before that are also doubt. A file system that goes over the end of its partition is a doubt as soon as
  something behind the end is asked for, which the kernel only notes ("attempt to access beyond end of device"). The log says `is not proven:` and which condition was not met. Otherwise it copies once more, three times at
  most. Then the state is `doubt`: the message says what may be missing, and "Do not empty the stick yet". What goes wrong while copying counts as well as what
  goes wrong in the count after it. Files whose size and time prove nothing must all have been compared, or it is doubt. The reason: FAT skips a block of a folder that
  it cannot read, exFAT leaves out a file whose name it cannot read, and with all of them the error can get lost on its way to the program.
- **Not closed properly**, because the stick was pulled out of a computer that was still writing:

  | File system | How we know | What can be missing | So |
  |---|---|---|---|
  | ext4, ext3 | `needs_recovery` | the newest changes are only in the journal, also the news which blocks belong to something else now. Files are missing, old, or have the content of others | not copied |
  | NTFS | the mark of the volume, or `$LogFile` is open | names and sizes that are only in `$LogFile`. The kernel does not apply it when it may only read | copied, `doubt` |
  | FAT32, FAT16, exFAT | the mark in the first sector, on FAT also the one in its table | no journal: each file that has a name is copied. What was being written may have no name yet, be empty or end too early | copied, `doubt` |
  | ext2 | not marked as closed, or with errors | the same | copied, `doubt` |
  | FAT12 | has no such mark | | |

  The message says to plug the stick into the computer once more and to eject it there. That puts it in order.
- **What nobody notices:**
  - by itself, a file that has changed but has the same size and the same plausible time. An encrypted container can be like that. The button finds it
  - by itself, a recording of a device whose clock was never set and begins on another day than 1 or 2 January, with the same name, size and time as an
    older one
  - two copies of one card in a reader with one place that calls itself something else, if a file has the same size and time but another content.
    The button finds that as well
  - a damaged folder on FAT or exFAT, if neither the disk nor the kernel finds a mistake. These two do not check their folders. In a review, 22 sticks of
    each kind were damaged at one place by chance: 9 (FAT32) and 13 (exFAT) ended as `done` although files were missing or wrong, with ext4 and NTFS none
  - a stick that says that all is well and gives wrong data
- **Space:** first everything is counted. If it does not fit, nothing is copied. The number of files counts as well: the data area has room for one per 256 KB. 2 % of the disk, at most 4 GB, always stay free.
- **The stick** is opened for reading only, and the kernel refuses to write to it (`blockdev --setro`). Linux alone would only warn, and FAT freed a
  folder that it could not read, so this needs [two patches](../kernel/patches/README.md#usb-sticks-are-only-read). FAT, exFAT, NTFS, ext4, and each partition.
  Links and devices are skipped, and the page says how many. So are the folders at its top that Windows and macOS keep for themselves, and an empty
  `lost+found`. At most 32 file systems at once, the rest is named. A partition that cannot be read is named, unless it is empty or of a kind that systems make for
  themselves (`feather-tool idle`: Microsoft reserved, EFI, Apple boot, swap and the like).
- **Partitions that are missing:** the kernel leaves out what it does not find in the table, and only a line in its log could tell, if there is one. Partitions
  inside another one are a chain, so everything behind a damaged link is gone. `feather-tool parts` reads the table, the chain or the GPT itself, and each
  entry has to be in `/sys` with its start and its size, cut at the end of the disk as the kernel does it. If not, the rest is copied, and the state is `doubt`: "A part of KINGSTON cannot be found".
- **NTFS, files without their content:** Windows can keep a file in the cloud only (OneDrive). It has its name, size and time, and Linux reads zeros. Such a
  file is not copied, and the message names it: "is only in the cloud, not on the stick". What the NAS has under this name stays. The sign is a mark of Windows
  (reparse point) on a file that has not all of its blocks, or one more mark that it is not here (offline, recall). Small ones lie in the record of the file and need none. Files that Windows has compressed for the system, deduplicated or encrypted cannot be read by Linux:
  "only Windows can read it".
- **A press of the button is never lost.** If the NAS copies by itself just then, it compares everything after that, for all sticks, and only then says that all is
  well. If the page does something else, the press waits in `/run/feather/usb-press` until that has ended. More presses are the same one.
  If the copy before it has ended badly, because a stick was pulled out for example, its sentence stays with the new one, and there is no good beep.
- **The folder of a stick is moved while it is copied,** to the recycle bin for example: not `done`, and the message says so. Another name is no reason.
- **No folder for the copies:** if "USB copies" cannot be made (64 folders, or one with this name), the page says why, with the long beep, and nobody
  tries again until the stick is plugged in again or the button is pressed (`usb-copy refused`).
- **Time zone:** FAT stores the local time of the camera without saying which. It counts as UTC, so that nothing looks changed when the clocks change.
  The times of these copies are therefore off by the time zone when a PC shows them.
- **Card readers:** the kernel learns the size of a card only when somebody opens the disk. `usb-sticks` does that once for each new `diskseq`.
- **Who may open it:** only the owner, until the owner gives "USB copies" to others on the page. A stick may belong to a guest or have private
  things on it, and with the copy by itself nobody is asked. For a single stick, rules of its folder hold for its older versions as well.

Progress in `/run/feather/usb.json`:
`{"state":"copying","stick":"KINGSTON","files":12,"changed":3,"same":80,"skipped":0,"failed":0,"bytes":1048576,"total":2097152,"message":""}`. `state` is
`counting`, `copying`, `checking` (it looks at everything once more), `done`, `doubt` (`message` says for which stick, and what may be missing) or `failed` (the NAS itself has a problem, and `message`
says which). Whoever reads it: only `done` is good. `files` are new ones. `failed` counts what could not be copied, and `message` names the first five. `skipped` are links and devices. `bytes` and `total` are only for the bar.

### One stick on the page
The owner can open a stick on the page, look around, and copy a part of it to any folder. Nothing is opened before the owner
asks for it.

| Step | What happens |
|---|---|
| A stick is plugged in | the page shows it, from what the kernel says about the disk. Nothing of it is read |
| The owner opens it | `featherd` asks `feather-ctl serve` over `/run/feather/sticks.sock`, and that starts `usb-open`. One for each part of a stick |
| It is open | `feather-ctl stick` answers what the page asks, at `/run/feather/stick/PART-NUMBER.sock` |
| Nobody asks for 5 minutes, or it is pulled out | `feather-ctl stick` ends, and `usb-open` closes the file system |
| The button, or "Copy all to the NAS" | `usb-open end` first. ext4 tells of damage only once, so the copy of a whole stick must be the first one to open it |

At the end of the system, nothing closes it: it is open for reading only, so it can go away at any time.

- **`feather-ctl stick` has no rights.** It is the user `feather-usb` (904), sees the stick as its whole file system (`chroot`), and seccomp takes away what
  only others need. It keeps one right of root: to read what belongs to other accounts, as on a stick with ext4 or NTFS (`CAP_DAC_READ_SEARCH`). There is
  nothing else in its world to read. It hands over names and content, never an open file.
- **A stick that hangs** keeps only this process waiting. The shared folders have their own helper, and nobody else on the page asks a stick anything.
- **Only the owner,** in every way that leads there: `can()` in `featherd/src/files.rs` decides it for the list, downloads, pictures and copies alike. For the page,
  a part of a stick is a shared folder with the name `:usb-PART-NUMBER`, which no shared folder can have.
- **What is copied** goes through `feather-tool pick`, see `usb.c`. The list of names is in `/run/feather/pick.list` (0600, each one ends with a zero byte), because a name
  can be anything. While it works it has the rights of the file helper and not those of root. So new files belong to `feather-files` and get the rules of the folder
  they are in, and it cannot get anywhere that the page could not.
- **Nothing is replaced.** A folder that is there already gets what is in the new one. A file whose name is taken is left out, or gets a number: the page asks.
  In the shared folder itself, `Recycle bin` and `lost+found` always get a number, however they are written: nothing from a stick is put into the real ones.
- **Long names.** FAT, exFAT and NTFS allow 255 characters, the NAS 255 bytes, which is 85 Chinese or Japanese characters. The page shows such files and can
  download them. They cannot be copied, and the message at the end names them.
- **The same as with the whole stick:** no file has a name before it is read back from the disk and compared, 2 % (at most 4 GB) stay free, links and
  devices are left out, and files that are only in the cloud or that only Windows can read are named.
- **It never says that the stick can be emptied.** It is one round, and proves nothing about the rest of the stick.
- **One copy at a time.** It is a job like all others, so a press of the button waits until it has ended. `feather-ctl usb stop` ends it: what is complete stays. If it
  does not listen for a minute, because the stick hangs, it is killed.
- **After a crash** nothing about a stick happens by itself.

Progress in `/run/feather/pick.json`, as in `usb.json`: `state` is `counting`, `copying`, `done`, `stopped`, `doubt` (some of it could not be copied, `message` names it) or
`failed`. Besides `files` it has `folders`, `there` (left out, the name is taken) and `renamed` (got a number).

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

## Tailscale
Reaches the page and the folders from anywhere. Off until somebody switches it on, and while it is off nothing of it is loaded, and only its service sleeps. Its
program is a part of its own, as Transmission: see "Parts" above. All the rest is in `web/feather-ctl/src/tailscale`.

| What | Where |
|---|---|
| `tailscale` | runs `/usr/lib/feather/feather-ctl tailscale run` as root. Off: takes away what is left, and sleeps. On: waits for clock and disks, gets the part, makes the device, loads the firewall, starts the program and stays with it. May be restarted at any time: the program and the device end with it. If anything fails it tries again, later each time, at most after 10 minutes, without an end: the owner may be far away |
| Settings | `/etc/feather/tailscale.conf` (0600): `on = yes\|no`, `server = URL` (only if it is not Tailscale's own). Changed with `feather-ctl tailscale on\|off\|login\|out\|server` |
| Who the NAS is | `/etc/feather/tailscale.state` (0600, a setting): JSON, `state` from the program, `of` = the mark of this NAS, `server` = where it is valid. **Whoever has it is the NAS in that tailnet.** On another NAS it is not used. Stored before the program goes on, 8 times at once and then once in 15 minutes at most |
| How it is | `/run/feather/tailscale.json` (0640, group `feather`): `{"on":false}`, or `on`, `state` (`loading`, `waiting`, `starting`, `login`, `approval`, `connected`, `expired`, `failed`), `text` (a whole sentence, or empty), `url` (the link to sign in), `address`, `name`, `account`, `expires` (unix time or 0), `online`, `server`. **The link lets anybody take the NAS into their tailnet**, so nobody else may read it |
| `/run/feather/tailscale.sock` | only for root: `feather-ctl` asks the service for `login`, `out` or `again` |
| The device | `tailscale0`, a TUN device with the MTU 1280, `IFF_NO_PI` and `IFF_VNET_HDR`. It has one address as /32, and the way to 100.64.0.0/10. The port for the encrypted packets is UDP 41641 |
| The world of the program | `/run/feather/part/tailscale/world`: chroot, user `feather-tailscale` (905), no rights, no sockets but the usual ones, a list of calls that it may not use. It can write nowhere. Before each start the service writes `etc/resolv.conf` there, and again when the router names other name servers. Open files: 3 = the device, 4 = the line to the service, 2 = messages, which get into the log without addresses, names and links, and only some each minute |
| Its limits | 128 MB of memory that it can write (the addresses do not count, Go reserves 512 MB of them), 64 threads, 256 files |
| Firewall | `table ip tailscale`, only while it is on. In `table ip feather` only what is without effect while there is no `tailscale0`, and the set `tailscale` with the UDP port |

- **From the tailnet** only TCP 22, 80, 445 and a ping get in, only from 100.64.0.0/10, and only to our address there. Nothing in the NAS can open a
  connection into the tailnet. The program itself reaches the internet, and at home only the name servers, a control server of your own, and other devices
  by UDP from its port.
- **Nothing that the program says is believed.** An address outside of 100.64.0.0/10, a link to somewhere else, a strange name: left out. A line that nobody
  understands, too many lines, or 120 seconds without one: the program is ended and started again.
- **If the network at home uses 100.64.0.0/10 itself,** for the NAS or its name server, Tailscale stays off and says so: its way would cut the NAS off.
- **`tailscale out`** tells the server, for at most 20 seconds, and forgets who the NAS was in any case. `tailscale off` keeps it.
- **After five presses of the button** on a new NAS both files are as they were before that login, so normally gone: somebody else may have taken the NAS into
  a network of theirs.
- **The file server** needs nothing: ksmbd listens on each interface that comes up, and stops when it goes.

`tests/test_tailscale.py` plays the program, with a real device, real packets and the real firewall.

## Status files
| File | Content |
|---|---|
| `/run/feather/board.json` | `{"temp_board":38,"temp_cpu":55,"temp_disk":34,"fan":"low","fan_ok":true,"light":"status-green","disks":{"sda":"awake","sdb":"asleep"}}`, -1 = unknown |
| `/run/feather/smart.json` | `{"updated":<unix time>,"disks":[...]}` with the field names of `smartctl --json`: `device.name`, `model_name`, `serial_number`, `user_capacity.bytes`, `smart_status.passed`, `temperature.current`, `power_on_time.hours`, `ata_smart_attributes.table[]` (`id`, `value`, `worst`, `thresh`, `raw.value`). Refreshed every 30 min, only while a disk is awake. There is no `smartctl` |
| `/run/feather/alerts/<name>` | one line of plain English per problem; any file turns the light red, and each new one is one long beep. The service `watch` looks every 20 s and makes and removes `readonly` (`readonly2` for the second one of two separate disks), `spots`, `mismatch`, `sharing` (asked with the script `sharing`) `page` (the web page does not answer: then only the light can say it) and `watch` (one of its own looks hangs for more than 3 minutes) |
| `/run/feather/notes/<name>` | like an alert, but without the red light: good to know, nothing is wrong now. `last-end`: "The NAS restarted by itself on 24 December at 11:23, because the system had crashed." Gone after the next normal restart |
| `/etc/feather/notes/<name>` | the same, but a setting: it stays, also over restarts, until somebody has read it (`feather-ctl note read TEXT`). `repaired`: files may be missing after a repair of the data area |
| `/run/feather/notes/one-disk`, `spare` | the NAS has started with one disk of a mirror, and when that was last used; the second copy of the system on the disks is damaged (from `boot-ctl spare`) |
| `/run/feather/notes/start` | a disk in use cannot start the system, because it did not get its copy (from `boot-ctl disk` and `spare`). Gone as soon as it has one |
| `/run/feather/notes/passwords` | 50 wrong passwords for the shared folders within about an hour, and the last name (from `ksmbd.mountd`) |
| `/run/feather/clock-at-start` | what the clock said before the network was there, and the seconds since the start. For `clock.rs` of `feather-ctl`, which keeps `/etc/feather/clock-steady`: since when the clock has run evenly. The recycle bins need 30 days |
| `/etc/feather/claimed` | the first login is new: for how long, and accounts, access, small settings and Tailscale from before it, which five presses of the button put back. Gone after an hour of running. Only for root. If that could not be finished, there is `/run/feather/alerts/start-over`, and the next login does it again. If there is no such file (a login from an older version), five presses only delete the login, and `/etc/feather/notes/start-over` says so |
| `/run/feather/notes/usb` | a stick was not copied by itself after a crash. Gone with the next copy |
| `/run/feather/last-end` | how the last run ended, if known: `clean`, `crash`, `hang` (the watchdog), `power`, or `disks` (they had refused to be written: the note about them is the reason) |
| `/run/feather/copies` | only if the system lives in the flash memory: one line for each copy, `1 good`, `2 damaged`, `sda good`. From `flash-ctl spare`, 10 minutes after a start and once a week |
| `/run/feather/healthy` | exists once this start is confirmed good |
| `/run/feather/disks-opening` | the start is still opening the disks. A version on trial is not good before that has ended |
| `/run/feather/notes/older` | the NAS has started with an older version, from a disk that was away during an update. The next start takes the newer one (from `boot-ctl good`) |
| `/etc/feather-release` | `VERSION=2026.12.24` `BUILT=<unix time>` `KERNEL=6.18.71` `BUILDROOT=2025.02.21`, in a published version also `RELEASE=v1.0.0` |

## Updates: the whole image
| Command | Does |
|---|---|
| `/usr/lib/feather/update check` | asks the server, prints and stores in `/run/feather/update.json`: `{"checked":<unix time>,"online":true,"version":"2027.01.03","release":"v0.8","bytes":6900000,"notes":"one line","worked":<unix time>,"failing":0}`; `worked`: the last check that really reached the server, 0 = never; `failing`: since when it fails, 0 = it works. Both survive a restart (stored when they turn, or weekly, and at most once a day, but not while one of two disks is away). Empty version = nothing newer. `"none":true` = the answer was 404, for example because no version is published. That also comes from a router without internet, so it only chooses a sentence, and after a restart that can be the one from before: `online` is false and `failing` counts as without an answer. Also runs once a day. If the answer is not from featherNAS: it counts as failed, exit 1 and a sentence on stderr, after the JSON; with a wrong signature also `/run/feather/alerts/update` |
| `update install` | downloads that version, then as below |
| `update install FILE` | checks signature and version, writes the other slot, reads it back, arms one trial start. Then call `/sbin/reboot` |
| `update status` | JSON: `{"running":"2026.12.24","release":"v1.0.0","slot":"a","other":"2026.11.30","next":"a","state":"good"}`; `slot` and `next` are `1` or `2` in the flash memory; `state` is `trial` until confirmed, `rolled-back` if the last update did not start properly |
| `update rollback` | the next start uses the other version |

`/etc/feather-update.pub` holds one public key per line; a signature from any of them is good. The download runs as the user `feather-net` and ends after 14 MB.
By hand: put the file into `/tmp` (RAM, 16 MB: room for one version, the largest possible one has 14 MB). It is checked while it is copied to a folder of root. An update that does not become healthy is undone by itself.

## Ports, local network only
TCP 22 (only with a key), 80, 445, 3702. UDP 3702, 5353, 5355. IPv4 only.
While Tailscale is on, also UDP 41641, from everywhere: it takes only what is encrypted by a device of the same tailnet.

## When a disk refuses to be written
A PC hears "done" as soon as a file is in the memory of the NAS. When no disk takes it then (the last one of a mirror, or one of a
RAID 0), `watch` stops the file system within 20 s (`trigger_fs_error` of ext4): from then on every copy fails at once with "write protected",
and everything on the disk can still be read. Files of the last seconds before that may be lost although the PC has shown no error;
the message says so. It comes first, because stopping can take long: md tries what was refused again, piece by piece, and until then nobody else
gets an answer from the disk (our patch `fixes/0012` ends that after 16 refused pieces, or after the second one if they take long). For the message after the restart, `/etc/feather/disks-refused` is stored at once; on a very slow disk that takes some minutes. With a second disk of a mirror nothing is lost and nothing is stopped. A place that cannot be **read** never stops anything: there is a
warning (`spots`), and saving goes on. After a restart it works again, until something is lost again; then the disk has to be replaced.

**If the last disk still refuses everything at the next start,** `disks` opens the data area for reading only: md with `--readonly`, ext4 with `ro,noload`. Everything
that was there can be read, every other request gets "write protected", and `/run/feather/only-read-md0` is there (`only-read-md1` for the second one of two separate disks). What decides is a write to a sector that belongs
to nobody (`PROBE` in `layout.conf`). One bad spot is no reason: a file system that is damaged is repaired, and each start tries the normal way first. An older half
of the mirror is never taken or filled by itself. Until somebody has copied the files off, no disk goes to sleep: it may never start again.
The message names the disk, with the end of its serial number. **With two separate disks** it has other steps, because somebody could touch the healthy one. Each of them
works without the other one. `setup` refuses a single new disk beside it. `replace` takes one, but only once the bad one is out.

**What the last disk refuses is not noted as bad.** md notes a refused place in `bad_blocks` and never reads it again. That is right if the other disk has taken the write. If
nobody has, the older content is the only copy: our patch `fixes/0013` keeps it readable, and the array takes no writes any more until the next start (`broken`). That also holds for two disks that both refuse the same write: none is
thrown out, both are in use after the restart. Each may have taken another part. So the setting
`/etc/feather/compare` is made, `watch` compares the two as soon as the mirror is complete, and takes it back when a comparison has come to its end. Otherwise the
superblock was always lost, because ext4 writes into it when it stops, and nothing could be opened any more, also with a disk that was well again. Entries from the time with two
disks stay, that content is outdated.

**Reading only also if a block cannot be read** that `e2fsck` needs, and there is no other disk that has it. `e2fsck -fy` answers "Force rewrite?" with yes and writes zeros over such
a block, although it may be readable the next time. One block of inodes is 16 files, the first one is all names. So: `-p`, which
ends at a read error without writing. Then `-fn`, which only looks. Then `-fy`, and our patch `patches/e2fsprogs/0100` ends that at a read error as well, because `-fn` may give up
before it has seen everything. `only-read-md0` contains the reason: `refused`, `unread`, or `damaged` if the repair did not help. For a superblock that cannot be read, the copy of ext4 is used (`sb=131072`). If it cannot even be mounted, or the uppermost
folder cannot be read, nothing is opened and nothing is changed. A block in the content of a file does not count: only that file gives an error.
Idea for later: "Replace" as the way out. Copy what can be read to a new disk, and list the files that are damaged.

**Which disk is taken back by itself:** only one that belongs to the disk in use, and that is what both disks say themselves, in 4 KB at `PARTNER` in the boot area:
`partner MIRROR OWN OTHER TIME CHECKSUM`, one line, then zeros. `MIRROR` and `OWN`/`OTHER` are md's `Array UUID` and `Device UUID`, `OTHER` is `-` if it belongs to
nobody any more, `TIME` is unix time, `CHECKSUM` the first 16 digits of the SHA-256 of the five words before it with a line feed. "Replace" writes `-` to the disk in use
before anything else, then adds the new disk, then both names. If the disk in use refuses something while a new one is being filled, both get `-` at once, but never two complete ones, and never because ext4 has stopped by itself
(then `/etc/feather/disks-refused` has a second line, `itself`) or because both disks were only gone for a moment (`gone`). If two complete
halves were running together until the end (`AA`, `Events` at most one apart), missing or old notes are written afresh, for example after an update. In all other cases the
other disk is left as it is, the page says so, and only "Replace" erases it. If the start leaves out a disk that the one in use names, or something was refused
during a filling (`filling` in that file) and the new disk is not there, the one in use gets `-`, for good. A disk that it does not name changes nothing. RAID 0 and single disks have no such note.
A half that knows that it was alone (not `AA`) is always started alone, and its partner is taken back afterwards, by the bitmap. Both can have the same number of `Events`, if
one was lost a moment before the other: md would take both for complete then, and what is missing on one would stay missing.
**Two halves that do not belong together** raise two questions, and only the second one may cost files.
**1. Which one is in use:** the one that was used last. Not the one with more `Events`: that number and md's `Update Time` also grow with starts that never get anywhere. So there is a second
line in the same sector: `last OWN COUNT TIME NEXT [HALF COUNT OWN-COUNT]... CHECKSUM`. `healthy` calls `disks confirmed` when a start is good, and `watch` calls `disks whole` when a new disk is filled. Then `COUNT` goes up on each half in use, by two if
it is alone, and `TIME` is written, `-` if the clock is wrong. For up to five others that this one has met there is the `COUNT` of both at that time. In this order: if one says `AA` and names the other one, that other one, because it has everything; `NEXT` (a half that was used later came while
this one was in use, and the message has promised the next start to it); only one of the two was confirmed since they have met: that one; none of them: the same as the last time; the later `TIME`, if they are more than
30 s apart; the one that was alone while the other one says `AA`, if they name each other; the later or only known `TIME`; more `Events`; the name. So nothing changes from one start to the next unless somebody uses
one of them alone. The clock begins in 2000 when its battery is empty. As soon as a time server has answered, `event` calls `disks clock`, and the `TIME` of this start is written anew.
**2. Whether the other one may be erased** (`keep` in `disks list`, the words "add it again as a new disk", and "Replace"): only if it is proven that the disk in use has everything that is on it. It says `AA`, it was
never without a partner, and that partner was the disk in use: its own note names it. From the time before the notes: md's table in its superblock, if both have the numbers 0 and 1 from the beginning, which md never gives to another disk.
Counts and times are no proof: a loose cable or a silent disk at one start makes the older half the last one, too. So a half that was used alone always stays, whatever happens later, and only
`disks replace sdX erase-the-only-copy` over SSH erases it. The page says how to look at it, and to put a new disk in its place. A half that was only being filled can never be used, "Replace" still takes it.
What was on the disk in use before the start is kept in `/run/feather/disks-before`: a half that is put in later is compared with that. If the disk in use was alone before and the other one is silent, the
alert `mirror` says that older files may be shown. The start program (`boot/`) never looks at any of this: it takes its system from either disk, and only `disks` decides about the files.
`tests/test_halves.py` runs these decisions through every order of up to five events. Before a change of them is merged, run it with `ALL=1` and five steps, about ten minutes. Versions without the second line drop it when they write the first one: then the times and counts are not known, nothing else.
**After a power cut** one disk can have what was just being written, and the other one not. Both there: md evens it out, by the bitmap. One missing at the next start: our patch
`fixes/0028` keeps the marks in the bitmap until it is back. A new disk was being filled: if md's papers do not say `clean`, the filling begins at the front again. The source is always
the complete one. A normal restart goes on where the filling was.
**A disk that has something which the one in use could not store is not taken back by itself.** What a disk has refused is on md's list of bad blocks, and the other one has it. If the first
one is then used alone and the other one comes back, md would note "bad" for these places on that one as well, and nobody could read them any more. So the page says what to do, and
"Replace" refuses to erase it. It would be nicer to copy these places from the other one. But an entry does not say where it comes from: versions up to v18 also noted what a disk refused
while it was alone, and what the other one has there may be outdated. If both have the same entry, nothing is lost, and
it is taken back as always.
**Before a disk that was away is taken back, everything that md would copy to it is read on the disk in use.** md copies 64 MB for each mark in its bitmap, although only some KB of that may
be new. If a place cannot be read there, the other disk has the last good content, and in the middle of copying it would be half new and half old. So first the marks are taken from the
bitmap on the disk, and their places are read past the cache. Up to 16 of them at once; more go on without the lock of the disks (`disks source`), and the alert `mirror` says that the NAS
looks first. Something cannot be read, or the marks cannot: the other disk is not touched, stays whole and could be used alone, and the page says the same as above. "Try again" looks
again. A spot that goes bad in between: md ends the copying there and writes nothing (`fixes/0029`). The alert `catching` says that both disks must be kept,
and then `disks ended` takes the other one out: it is half new and half old, cannot be started alone, and on md's papers it looks like a new disk that was not filled to its end. So
`/etc/feather/catching-up` has `SERIAL TIME` since before it was taken back. It gets into `kept-disks` as `part`, is not taken back, and the page says what to do,
also after restarts. What was read is forgotten as soon as a disk is back or seen missing: the next time all of it is read again. When the mirror is complete again, `watch` calls `disks whole`: all
notes about the time before are put away.
**A disk is there, the mirror misses one, and there is no message:** `disks` is only told once that a disk has come, and its partitions may not be known yet. So `watch` asks again, five
times with longer and longer pauses (`disks again`). If it stays out, the alert `out` says why.
**Always the same disk:** each command of `disks` holds the disks in the bays open from before it judges them until its end. The kernel gives a name to another disk only when nobody
holds it any more, so a disk that is swapped in the middle is never written. `disks replace sdb:12` and `setup` also check the number (`diskseq`) that whoever asks has seen; the page gives it.
**While "Replace" adds a disk**, the old one has `new:SERIAL` as its partner. They get the notes of a pair only when the new one has a place in the mirror by its own papers. md writes
its papers on both disks at the same time, and one step less is fine for it. If the power fails when only the old one has them, the empty disk looked complete, and the start "repaired" that
mixture on both. Now `fixes/0032` takes a disk that calls itself a spare for one, `disks start` never puts such a disk together with the complete one, and if the note says that a person
has ordered it, the filling begins again from the front by itself.
**md does not see that a disk is gone before it writes to it.** So `disks changed` tells it (`drop_gone`). Otherwise a disk that is back under another name would stay outside, with the state `ok`.
**A disk that must be kept is remembered** in `/etc/feather/kept-disks`, `SERIAL TIME KIND`: when it was last used, and `whole` or `part`. "Replace" and `disks setup` refuse it, and a new setup is not offered for it. Only the word
`erase-the-only-copy` at the end of these two commands, over SSH, erases it. If it is not in the NAS, the alert `kept` names it. It is over when that disk is
in use itself or erased. When another one has taken its place, a note says it once more, and the entry stays (`told`): it may come back.
The same if the power fails just when a disk that was away gets its place back: md writes "spare" on it first, and then nobody can tell that nothing has been copied yet.
A `part` is also kept if the disk in use can be read again and nothing was lost: nobody can tell, "Try again" does not take it back, and the way out on the page is a new disk.
**A mirror is never `ok` with only one disk in use.** If the power fails while a single disk gets a second one, the two may say different numbers: that of the complete half counts.
**Known, and left as it is:** both disks refuse the same write while a comparison evens something out (`repair`). md then moves the mark for "not the same from here on" to where the
comparison was. The place is still compared, because `watch` stores the wish for it. Only if the NAS is restarted in the 20 s before `watch` has looked, the two can stay different there until the
monthly comparison. The write had failed.
**One gap is known:** versions up to v17 do not write these notes. Whoever goes back to one of them and replaces a disk there has two disks that still name each other,
although they have parted. If the disk in use then fails, the old one is used alone and the failed one comes back, it is filled from the old one, and what was saved on it
since the replacement is lost. v17 itself does the same. md knows better: a table in its superblock (`dev_roles` at 256, own number `dev_number` at 160) says who was there
last, but `mdadm --examine` does not show it, and a number can be given to another disk later. Not used, not tried.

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

**Size:** 6,815,744 bytes at most, or it does not fit into the flash memory twice ([why](../boot/docs/stage2-flash.md#two-copies)). A place on
the disks has 14 MB.

| Word on the kernel's command line | Meaning |
|---|---|
| `feather.slot=a` or `b`, `feather.disk=0` or `1` | which image was started, and from which bay |
| `feather.flash=1` or `2` | which copy in the flash memory was started. Ask `boot-ctl running` instead: U-Boot with lost settings starts copy 1 and says nothing |
| `feather.settings=...` | only older versions read it. This one looks for its settings itself |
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
   keeps blinking green, and `healthy` appears after `boot-ctl good first`. A **trial** start also waits until the disks are open.
5. A **trial** start that is not healthy after 10 minutes restarts and gets the old version. If opening the disks takes longer,
   for example because the files are repaired, it has three minutes from then on, and 25 minutes in all.

## The tools of boot/
The build copies `boot-ctl`, `flash-ctl`, `uboot-flash.txt`, `image/start-guard`, `image/rescue-once` and `layout.conf` from `boot/` to `/usr/lib/feather/`, and a
test compares them.

| `/usr/lib/feather/boot-ctl` | Does |
|---|---|
| `write a FILE` | puts a checked uImage into slot a on all disks and reads it back. Refuses the running slot, and everything while the running version is on trial: the other slot is its way back |
| `try b` | next start: b as first choice, the running one as second |
| `good` | this start is confirmed: the running slot is armed again and is the first choice. From the first time on, U-Boot no longer goes to QTS when all tries are used up. If this start came from a disk that was away during an update, the newer version on the other disk becomes the first choice instead |
| `rescue` | the next start is QTS, once, as long as it is in the flash memory. Use `rescue-once`, which also tells the stop script |
| `state` | one line: `default=a next=a trial=0 failed=0 other=2026.11.30`. `trial=1`: started, not confirmed. `failed=1`: the last update did not come up and this is the old version. `other`: the version in the other slot |
| `disk sdb` | copies the whole boot area to a disk that has none |
| `running` | `a b`: this copy runs, and that is the other one. `1 2` in the flash memory. Nothing if it was started in another way. Does not read the disks |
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
| Tailscale | `TUN`. Its program is written in Go and also needs `FUTEX`, `EPOLL`, `EVENTFD`, `POSIX_TIMERS` and `KUSER_HELPERS`, which are on by themselves |
| disks, files, memory | `MD_RAID0`, `MD_RAID1`, `SMB_SERVER`, `ZRAM` |
| USB sticks | `USB_STORAGE`, `VFAT_FS`, `EXFAT_FS`, `NTFS3_FS`, `NLS_UTF8`, `NLS_CODEPAGE_437`, `NLS_ISO8859_1` |
| settings in the flash memory (stage 2) | `MTD_BLOCK` |

All are built in (`=y`). Modules work as well, with `KERNEL_OUT` for `rootfs/build.sh`, but cost more space. The image needs none
of `CGROUPS`, `AUTOFS_FS`, `FHANDLE`, `IPV6`, `NF_CONNTRACK`, `NFSD`, `XFS_FS`, `IKCONFIG`, and no `HWMON` driver
other than the one for the chip's own temperature.

# Shared names and files in the image (version 3, 24 Dec)

The system is one read-only image that is unpacked into RAM at every start. Nothing written to it
survives a restart, except the files listed under "Settings". Programs: BusyBox (init, `runsv`
supervision, shell), musl. No systemd, no apt, no smartctl, no D-Bus.

| What | Where |
|---|---|
| Services | `/etc/sv/<name>/run`, supervised. `/usr/bin/sv restart ksmbd`. Names: `board net time ssh ksmbd discover mdns ctl files web cron log` |
| `web` | runs `/usr/bin/featherd` as **root**; it binds port 80 and becomes user `feather` itself |
| `ctl` | runs `/usr/lib/feather/feather-ctl serve` as root |
| `files` | runs `/usr/lib/feather/feather-ctl files` as **root**; it opens `/run/feather/files.sock` and becomes user `feather-files` itself, with the group `feather-owner` if the image has it. Holds nothing open on the disks while nobody uses the file list |
| Reload the file server after a config change | `/usr/sbin/ksmbd.control --reload` |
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
- everything in `/etc/feather/` (admin password hash, `board.conf`, `data.conf`, `network`, ...)
- `/etc/ksmbd/ksmbd.conf`, `/etc/ksmbd/ksmbdpwd.db`, `/etc/ksmbd/ksmbd.subauth` (random identifier of this server)
- `/etc/dropbear/` (host key), `/root/.ssh/authorized_keys`, `/etc/hostname`

`/run/feather/settings` says how the start went: `loaded`, `new` (first start) or `nowhere` (no place
to store them yet: changes are lost at restart until the disks are set up).

**Disks of another featherNAS.** Every settings block carries a mark: a hash of the address of the network port.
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

With a fixed address the NAS also keeps 169.254.100.100, so plugging it straight into a PC always works.

## Disks and first setup
At the first start there may be no disk, blank disks, or disks with other people's data. The page must
work in all cases. **Nothing writes to a disk until `disks setup`, `adopt` or `replace` names it.**

| Command | Does |
|---|---|
| `/usr/lib/feather/disks list` | JSON: `{"data":"none","mode":"","looking":false,"modes":["mirror","separate","stripe","single"],"disks":[{"name":"sda","model":"WDC ...","serial":"...","bytes":1000204886016,"state":"blank","detail":""}]}` |
| `disks setup mirror sda sdb` | **ERASES** both, makes the mirror and `/srv/data`. Exit 0 = ready to use (the copy between the disks goes on in the background). Takes up to a minute |
| `disks setup single sda` | the same with one disk. `replace` later adds the second and makes it a mirror |
| `disks setup stripe sda sdb` | RAID 0: one large area, everything is lost when one disk fails |
| `disks setup separate sda sdb` | two areas: `/srv/data` and `/srv/data2` |
| `disks adopt <uuid>` | uses an existing featherNAS data area again (settings were lost). Erases nothing |
| `disks replace sdb` | **ERASES** sdb and makes it the second half |
| `disks status` | JSON: `{"state":"ok","mode":"mirror","missing":0,"action":"recover","percent":12.5,"mismatches":0}` |

`looking` is true while a disk may still show up: during the first 40 s, and whenever the kernel is working on a
connection. **Do not offer a setup then, say "Looking for disks".** `feather-ctl disks scan` is called by the
image after every change of the disks, and once more 45 s after the start; also call it when the setup or
the Disks page opens.
`data` and `state`: `none` (not set up), `ok`, `degraded` (works, one disk missing), `failed` (was set up,
cannot start). `modes` is empty while the data area works. `action`: `idle`, `resync` (first copy),
`recover` (new disk is filled), `check` (monthly comparison).
Disk `state`: `blank`, `member` (in use), `feather` (featherNAS disk that is not in use, `detail` = its uuid),
`foreign` (`detail` says what is on it, for example `QNAP system`, `ntfs`, `ext4 swap`).
A returning disk goes back into the mirror by itself, unless it was used alone in the meantime. Then
`/run/feather/alerts/mirror` says so and `replace` is the way.

## File sharing
| What | Where |
|---|---|
| Data area (ext4) | `/srv/data`, one folder per share: `/srv/data/<share>` |
| Owner of all shared files | user and group `feather-files` (1000), set as `force user` / `force group` in `[global]` |
| Config, accounts | `/etc/ksmbd/ksmbd.conf` (0644), `/etc/ksmbd/ksmbdpwd.db` (0600), tool `/usr/sbin/ksmbd.adduser` (ksmbd-tools 3.5.7) |
| Shares and accounts | none until the page makes them. A share without a user list is open to every account |

## Copy button and USB
The button runs `/usr/lib/feather/feather-ctl button copy`. To start the copy, call
**`/usr/lib/feather/usb-copy`** (returns when finished; run it in the background). It copies all sticks to a
new folder `/srv/data/<usb_copy_to>/2026-12-24 15.04.05/`, with `usb_copy_to=USB copies` in
`/etc/feather/board.conf`. Progress in `/run/feather/usb.json`:
`{"state":"copying","files":12,"skipped":0,"failed":0,"bytes":1048576,"total":2097152,"message":""}`. `state` is
`copying`, `done` or `failed` (then `message` says why). `failed` counts files on the stick that could not be
read; the copy goes on, and with `done` the `message` names the first five. `skipped` are links and devices.
2 % of the disk, at most 4 GB, always stay free; the copy stops with a message before that.

## Status files
| File | Content |
|---|---|
| `/run/feather/board.json` | `{"temp_board":38,"temp_cpu":55,"temp_disk":34,"fan":"low","fan_ok":true,"light":"status-green","disks":{"sda":"awake","sdb":"asleep"}}`, -1 = unknown |
| `/run/feather/smart.json` | `{"updated":<unix time>,"disks":[...]}` with the field names of `smartctl --json`: `device.name`, `model_name`, `serial_number`, `user_capacity.bytes`, `smart_status.passed`, `temperature.current`, `power_on_time.hours`, `ata_smart_attributes.table[]` (`id`, `value`, `worst`, `thresh`, `raw.value`). Refreshed every 30 min, only while a disk is awake. There is no `smartctl` |
| `/run/feather/alerts/<name>` | one line of plain English per problem; any file turns the light red |
| `/run/feather/healthy` | exists once this start is confirmed good |
| `/etc/feather-release` | `VERSION=2026.12.24` `BUILT=<unix time>` `KERNEL=6.18.71` `BUILDROOT=2025.02.21` |

## Updates: the whole image
| Command | Does |
|---|---|
| `/usr/lib/feather/update check` | asks the server, prints and stores in `/run/feather/update.json`: `{"checked":<unix time>,"online":true,"version":"2027.01.03","bytes":6900000,"notes":"one line"}`; empty version = nothing newer. Also runs once a day. If the answer is not from featherNAS: exit 1 and a sentence on stderr, after the JSON; with a wrong signature also `/run/feather/alerts/update` |
| `update install` | downloads that version, then as below |
| `update install FILE` | checks signature and version, writes the other slot, reads it back, arms one trial start. Then call `/sbin/reboot` |
| `update status` | JSON: `{"running":"2026.12.24","slot":"a","other":"2026.11.30","next":"a","state":"good"}`; `state` is `trial` until confirmed, `rolled-back` if the last update did not start properly |
| `update rollback` | the next start uses the other version |

`/etc/feather-update.pub` holds one public key per line; a signature from any of them is good. The download runs as the user `feather-net` and ends after 14 MB.
Upload to a file in `/tmp` (RAM, up to 96 MB); it is checked while it is copied to a folder of root. An update that does not become healthy is undone by itself.

## Ports, local network only
TCP 22 (only with a key), 80, 445, 3702. UDP 3702, 5353, 5355. IPv4 only.

## Sleeping disks
The page may call `disks list`, `disks status`, `feather-ctl disks scan`, `update status` and `settings save` at any
time: while a disk sleeps they answer from memory and do not wake it. SMART skips a sleeping disk and keeps its
last values. `boot-ctl` always reads the disks. After using `boot-ctl try` or `write` by hand, remove
`/run/feather/boot-state`, or the page shows the old state of the versions until the next start.

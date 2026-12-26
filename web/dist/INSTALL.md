# What the image needs from the web part

`web/build.sh` builds the two programs and puts them here. `rootfs/post-build.sh` picks them up.

| From `web/dist/` | In the image | Owner, mode |
|---|---|---|
| `featherd` | `/usr/bin/featherd` | root:root 0755 |
| `feather-ctl` | `/usr/lib/feather/feather-ctl` | root:root 0755 |
| `usr/share/feather/feather.conf` | same path | root:root 0644 |

Both are static ARMv5TE programs without setuid. There is nothing else to install: the page is inside
`featherd`. The image has no systemd, so there are no units; `rootfs/overlay/etc/sv/web/run`,
`ctl/run` and `files/run` already start them the right way. The reader for SMART data belongs to the image as well.

## Accounts and folders
| What | Why |
|---|---|
| user and group `feather`, not 0, no login | `featherd` starts as root, opens port 80 and then becomes this user for good. It refuses to run if the user is missing |
| user and group `feather-files` | owner of shared files. Without it, no folder can be added. `feather-ctl files` becomes this user |
| group `feather-owner` | may do everything in folders with rules of their own. Only `feather-ctl files` gets it |
| `/etc/feather` root:feather 0750, or 0755 | `featherd` reads `admin` in it (written 0640 root:feather). `setup-code` is 0600 root |
| `/run/feather` root:root 0755 | `feather-ctl` makes `ctl.sock` and `files.sock` there (0660 root:feather) |
| `/srv/data`, `/srv/data2` | mount points |

Start order does not matter. Without `ctl` the page says that the NAS is starting, without `files` that the files are not available.

## Files the two programs write
| File | Content |
|---|---|
| `/etc/feather/admin` | `name:scrypt$...`, the login of the page |
| `/etc/feather/setup-code` | only until the first login exists |
| `/etc/feather/setup-done` | empty, exists once the setup is finished |
| `/etc/feather/network`, `/etc/hostname` | as in INTERFACES.md |
| `/etc/feather/network.wanted` | an address that was chosen but not tried yet. `/etc/feather/network` changes only when the trial starts |
| `/etc/feather/mirror-checked` | time of the last mirror comparison. What it has found is in `mirror-check`, from the script `watch` |
| `/etc/feather/look` | the look of the page |
| `/etc/feather/signing` | `asked`: only a device that asks for signatures gets them. Anything else: all transfers have one |
| `/etc/feather/people` | the number of each person, for folders with rules of their own |
| `/etc/feather/claimed` | only while the first login is new, see INTERFACES.md |
| `/etc/feather/clock-steady` | since when the clock has run evenly. The recycle bins need it |
| `/etc/ksmbd/ksmbd.conf` | the shares |
| `/run/feather/state.json`, `disks.json`, `job.json`, `check.json` | what the page may know (0640 root:feather) |
| `/run/feather/plan.json`, `update-status.json`, `*.lock` | for `feather-ctl` only (0600) |
| `/tmp/update.img`, `/tmp/update.payload` | made empty (0600) before `update install`, so that no other account can own them |
| `/run/feather/claim` | time of the last button press during setup |

## Scripts it calls, all in `/usr/lib/feather/` (see `rootfs/INTERFACES.md`)
`disks list|status|setup|adopt|replace|retry`, `settings save`, `sharing`, `name apply`, `network apply|confirm`, `usb-copy`,
`update check|install|status|rollback`, and `rescue-once`. Every one may be missing: the page then hides
that function or says that it is not there. Also `/sbin/reboot`, `/sbin/poweroff`, `sv restart web`.

They run as root with an empty environment (`PATH`, `LC_ALL=C`), in `/`, with no input. If one fails, the
last line it wrote to stderr is shown to the user when it ends with a full stop.

`rescue-once` belongs to `boot/`: it prepares one start of the QNAP system and ends with 0 only when that is
safely done. It must not restart by itself, `feather-ctl` does that afterwards. Limit: 60 s.

## Setup code
While the NAS has no owner, `feather-ctl serve` prints the setup code at every start, so it is in the kernel
log. `feather-ctl admin code` shows it again. Normally nobody needs it, the button on the front is enough.
Forgotten password: `feather-ctl admin reset`, over SSH. Shares, people and files stay.

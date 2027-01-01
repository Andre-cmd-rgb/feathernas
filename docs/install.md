# Install featherNAS on a TS-219P+

featherNAS replaces QNAP's system, called QTS, on this NAS. The way there, from beginning to end:

1. Save the flash memory (steps 1 and 2).
2. Put featherNAS onto the disks (steps 3 to 12). You start this from QTS.
3. Use it (step 13).
4. Put it into the flash memory, which removes QTS (step 14).

Steps 1 to 13 take about an hour and a half at the NAS, most of it waiting for restarts. They have been done on one NAS so far, with a
system that was built for it. **Nobody has done them with a published one yet.** Step 14 has not been done on any
real NAS. Read all of it before the first command, and [the warnings](../README.md#read-this-first) as well.

**featherNAS is on this NAS already?** Do not begin at step 1, that can cost you the only backup of the original flash memory. Go to
[Installed before](#installed-before).

## Two ways to lose everything
Both come from QTS, so they count until step 14 is done. Both were seen in a test with this QTS version, see [qts.md](../boot/docs/qts.md).

1. **Never put a disk from a QNAP next to a featherNAS disk**, also not your own old one. If QTS starts from it, it
   takes the featherNAS disk for a new one and erases it without asking. Wipe it first, see below.
2. **While QTS runs without its own disks, anybody in the same network can erase the disks without a password.** So do the first
   installation and every repair with a cable straight from the PC to the NAS, or in a network where you trust everybody.

**If a QNAP page appears and you did not ask for it, pull the plug** and plug the NAS in again. Never set anything up on that page: the
disks are full of files. Once featherNAS was confirmed (step 10), QTS only comes when you ask for it, when no disk with featherNAS is
there, or **when the start program cannot read a disk with featherNAS, for example because it is dying**. Then it comes back at every start:
- Switch the NAS off, pull out the dying disk, and switch it on again.
- If you do not know which one it is, try with one disk alone, then with the other one alone, and **stop as soon as featherNAS comes**: two
  disks that were both used alone no longer have the same files.
- If neither starts, try each one in the other bay as well: the start program does not always see a disk that is alone in one of them.

### Wipe a QNAP disk on another computer
This is for a disk that you want to **add** to a featherNAS later. **Do not wipe the disks for the installation itself**: the
scripts need the partitions that QTS has made on them, and without them they refuse to work.

Everything on the disk is lost, and there is no way back. Look at the size twice: the wrong number erases the wrong disk, also
the one of your PC.
- **Windows:** right-click Start, Terminal (Administrator), type `diskpart`. Then `list disk`, `select disk N` with the number of
  the disk, `list disk` again: the star must be at the right one. Then `clean`, and `exit`. If Windows offers to "initialize" or format
  the disk, say no.
- **Linux:** find it with `lsblk`, then `sudo wipefs -af /dev/sdX`, with the whole disk and not a partition. Without the
  `f` it refuses, because Linux joins QNAP's mirrors as soon as the disk is plugged in. Then unplug the disk.

This removes the partitions, so QTS no longer finds its system on the disk. The files themselves can still be recovered.
Before you give a disk away, overwrite all of it: `clean all` in `diskpart`, or `sudo shred -n 1 /dev/sdX`. That takes
hours.

## The steps
| Steps | What changes on the NAS | The way back |
|---|---|---|
| 1 to 5 | nothing, except that QTS lets you in by SSH | switch it off again in QTS |
| 6, 7 | an unused corner of QTS's swap space on the disks | not needed, QTS does not notice |
| 8 | **the settings of the start program in the flash memory** | `uninstall.sh` |
| 9 to 11 | nothing. featherNAS starts, and QTS once more | unplug, plug in, or `uninstall.sh` |
| 12 | **the setup in the browser erases the disks** | none for your files. The NAS itself can be [restored from your backup](#restore-from-your-backup) |
| 13 | nothing is erased. The first files go to the NAS | the same |
| 14 | **featherNAS goes into the flash memory, and QTS is gone** | only [your backup](#restore-from-your-backup) |

**After each step you can stop for as long as you like**, only not between the first line of step 10 and the button: from there on 15 minutes count.
Until step 10 the NAS starts QTS as before.

- Every script that runs under QTS only shows what it would do, until you add `--write`. If a script stops, or says something
  else than this page, do not go on. Until step 12 there is always time to [ask](https://github.com/Andre-cmd-rgb/feathernas/issues).
- The start program itself, U-Boot, is never written, only its settings. They are compared with your backup before, read back
  afterwards, and put back if they are wrong.
- A start of featherNAS uses up its permission. Only a system that has worked for a while gets a new one, so a bad one is not started for ever.
- One thing no script can prevent: U-Boot waits for ever if a disk stops answering while it is read. Then pull that disk out. All known
  cases are in the [failure table](../boot/docs/boot-design.md#failure-table).

## What you need
- A **TS-219P+** with **QTS 4.1.3** that runs from its disks. Look at the label on the case: it must say TS-219P+, not TS-219P and not
  TS-219P II. The scripts cannot tell all of them apart. They refuse other versions of QTS. Please do not change your version for
  this: QNAP no longer offers 4.1.3, and a change can make things worse.
- **Disks that QTS has set up**, one or two, where QTS has put its partitions in the usual places of a 1 TB disk. The
  check is in step 1.
- **A second copy of all your files**, somewhere else. Open some of them from there, to see that the copy is good. The files on
  the NAS will be erased.
- A computer with **Linux**, or with Windows and Linux in it, see below.
- A router that gives out addresses (DHCP), like every home router, in a home where you trust everybody. The PC and the NAS both
  hang on it. A cable straight from the PC to the NAS works too, but it is harder: both then make up an address that begins with
  169.254, and the PC has no internet for step 3. Whether Linux in Windows reaches the NAS that way, nobody has tried.
- For step 14 also **two disks**, and a login by SSH, which only [your own build](#your-own-build) has.
- Somebody next to the NAS, who can unplug it and press its copy button, the one on the front next to the USB port.

### With a Windows PC
Windows can run a Linux beside itself, called WSL. It needs Windows 11, or a Windows 10 that is up to date.

1. Right-click Start, Terminal (Administrator), or PowerShell as administrator. There, and only this one command:
   `wsl --install -d Debian`. Restart the PC if it asks for it.
2. Open **Debian** from the Start menu. The first time it asks for a name and a password. They are for this Linux only.
3. There: `sudo apt-get update && sudo apt-get install git openssh-client openssl python3 wget`. It asks for that password.

**All commands below belong into this Debian window**, never into PowerShell: it damages the copies of step 2. Paste with a right-click. In
the Explorer, `\\wsl.localhost\Debian\home` in the address bar shows the files of this Linux.

### Good to know, if you rarely use a command line
- A password does not show while you type it, not even as dots. Then press Enter.
- The first time, `ssh` asks `Are you sure you want to continue connecting`. Type `yes`.
- **A new window forgets `$NAS` and `$IMAGE`.** Type the lines `export NAS=...` and `IMAGE=...` again, with the file that step 3 has named, else the
  commands go nowhere. `echo $NAS` shows whether it is still there.
- **Every block of commands goes to its folder by itself** (`cd ...`). If you give single commands of it, give its `cd` first.
- The beginning of the line shows where you are. After `ssh admin@$NAS` it is the NAS, and `exit` brings you back to your PC.

## 1. Open a door into QTS
On the web page of QTS: Control Panel, Network Services, Telnet / SSH, allow SSH. The numbers in the address bar of that page are the
address of your NAS. Put them in the place of `192.168.1.50`. The password is the one of `admin` in QTS:

```sh
export NAS=192.168.1.50
ssh admin@$NAS '/sbin/getcfg System Model; /sbin/getcfg System Version; cat /sys/block/sd[ab]/sd[ab]2/start /sys/block/sd[ab]/sd[ab]2/size'
```

It must print a model that begins with `TS-219`, the version `4.1.3`, then `1060296` once for each disk, and `1060284`
once for each disk.

| If it says | Then |
|---|---|
| `no matching host key type found`, `no matching key exchange method found` or `no matching cipher found` | the NAS only knows old methods. Allow them for this one address with the lines below, once, and try again |
| another version of QTS | stop. Nobody has looked at how it treats our settings |
| other numbers | stop. The scripts would not find their place on these disks |

Only for the first line of this table:

```sh
mkdir -p -m 700 ~/.ssh
cat >> ~/.ssh/config << END
Host $NAS
    HostKeyAlgorithms +ssh-rsa
    KexAlgorithms +diffie-hellman-group14-sha1
    Ciphers +aes128-cbc
END
```

## 2. Save the flash memory
The 16 MB flash memory holds the start program and QTS. The installer needs a copy of the part "U-Boot Config", and refuses to work
without it. Save all six: they are the only way to repair the NAS or to bring QTS back later. This only reads. It asks for the password
eight times.

**Do this only while the NAS is still a plain QNAP.** Once step 8 is done, that part is no longer the original one. So the
commands never go over a copy that is there already.

```sh
mkdir -p -m 700 ~/nas-backup
cd ~/nas-backup
ssh admin@$NAS cat /proc/mtd
for i in 0 1 2 3 4 5; do [ -s mtd$i.bin ] || ssh admin@$NAS "dd if=/dev/mtdblock$i bs=262144" > mtd$i.bin; done
ssh admin@$NAS 'md5sum /dev/mtdblock[0-5]'
md5sum mtd?.bin
ls -l
```

The first thing printed must be exactly this table. If not, stop: it is another box.

```
dev:    size   erasesize  name
mtd0: 00080000 00040000 "U-Boot"
mtd1: 00200000 00040000 "Kernel"
mtd2: 00900000 00040000 "RootFS1"
mtd3: 00300000 00040000 "RootFS2"
mtd4: 00040000 00040000 "U-Boot Config"
mtd5: 00140000 00040000 "NAS Config"
```

The two lists of checksums must be the same, line by line. Only `mtd5` may differ, if QTS has saved a setting in between:
then `rm ~/nas-backup/mtd5.bin` and give all commands of this step again: they only copy what is missing. The same helps if a copy
was cut off. The sizes must be 524288, 2097152,
9437184, 3145728, 262144 and 1310720 bytes.

**Put a second copy of the folder somewhere else**, for example on a USB stick, and keep both for as long as you have the NAS: nobody can give you
these files again. Keep them private: they hold the settings of
your NAS and its network address. Never send them to anybody, also not with a bug report.

## 3. Get the system
There are two ways. Both end with the file that `$IMAGE` names, and both get later updates from the releases.

### A published release
Take this one, unless you want to change something or to log in to the NAS by SSH. These commands look for the newest one by themselves. For another one of the
[releases](https://github.com/Andre-cmd-rgb/feathernas/releases), put its name into the first line, for example `R=v1.0.0`.

```sh
R= IMAGE=
from=https://github.com/Andre-cmd-rgb/feathernas at=latest/download
[ -z "$R" ] || at=download/$R
mkdir -p ~/feathernas-release && cd ~/feathernas-release &&
for f in SHA256SUMS SHA256SUMS.sig update.pub.pem; do wget -O $f $from/releases/$at/$f || { f=; break; }; done && [ "$f" ] &&
R=$(sed -n 's/^.* feathernas-\(v[0-9][0-9a-z.-]*\)\.uimg$/\1/p' SHA256SUMS) && [ "$R" ] &&
wget -O feathernas-$R.uimg $from/releases/$at/feathernas-$R.uimg &&
{ [ -d ~/feathernas ] || git clone $from.git ~/feathernas; } &&
git -C ~/feathernas fetch --tags origin && git -C ~/feathernas checkout $R &&
openssl pkey -pubin -in update.pub.pem -outform DER | tail -c 32 | od -An -v -tx1 | tr -d ' \n' | grep -xf - ~/feathernas/rootfs/update.pub &&
openssl pkeyutl -verify -pubin -inkey update.pub.pem -rawin -in SHA256SUMS -sigfile SHA256SUMS.sig &&
sha256sum -c --ignore-missing SHA256SUMS &&
IMAGE=$PWD/feathernas-$R.uimg
echo "The image: ${IMAGE:-none, something above has failed}"
```

What `git` says about a "detached HEAD" is fine. The three checks at the end must print one line of 64 letters and digits,
`Signature Verified Successfully`, and `OK` behind the `.uimg` file. The last line then names the image, and with it the release. If a step fails, the ones after it
do not run:

| It says | Then |
|---|---|
| `404 Not Found` | there is no release with that name, or none at all. Look at the [releases](https://github.com/Andre-cmd-rgb/feathernas/releases). If that page is empty, only [your own build](#your-own-build) is left |
| `not a git repository`, or that your local changes would be overwritten | there is another `~/feathernas`, or you have changed something in it: `mv ~/feathernas ~/feathernas-old` |
| one of the three checks fails | do not use these files. Try once more, and if it fails again, tell us |
| anything else | most often the internet |

Then give all commands of this block again. What is there from the last try is not in the way.

### Your own build
You need this for SSH, and so for step 14: a published system lets nobody in that way, because it has no key. It takes a computer with Debian 13,
15 GB of free space and one or two hours. Install the packages and Rust as the [README](../README.md#build-it) says. Then:

```sh
IMAGE=
[ -d ~/feathernas ] || git clone https://github.com/Andre-cmd-rgb/feathernas.git ~/feathernas
cd ~/feathernas && git checkout main && git pull
[ -e ~/.ssh/id_ed25519 ] || ssh-keygen -t ed25519
export FEATHER_SSH_KEY=~/.ssh/id_ed25519.pub
export UPDATE_URL=https://github.com/Andre-cmd-rgb/feathernas/releases/latest/download/feathernas.img
make image && IMAGE=$(ls -t ~/.cache/feathernas/out/feathernas-*.uimg | head -n 1)
echo "The image: ${IMAGE:-none, the build has failed}"
cat ~/.cache/feathernas/br/target/usr/share/feather/authorized_keys
```

**Look at the [list for a release](releases.md#open-before-the-next-release) first.** As long as a box about the start program is open there, do not
go further than step 7 with a system of your own: step 8 writes the new settings, and they should go to no NAS yet.

The last command must print your public key. Without `UPDATE_URL` the NAS never asks for updates.
**Downloads and Tailscale do not work with your own build** until a release comes that is newer than it: the NAS refuses a program for them that is older than
itself, and only the releases have signed ones.

To see your system run before it goes on the NAS, `make test T=smb` starts one in an emulator. The image must stay below
14 MB, and it has to unpack fast enough. That is only a question if you have changed the kernel, see
[watchdogs.md](../boot/docs/watchdogs.md#the-chips-own-watchdog).

### Check it
```sh
cd ~/feathernas
python3 boot/pc/mkimage.py check "$IMAGE"
python3 boot/pc/mkenv.py show ~/nas-backup/mtd4.bin
```

The first one must print `ok`. The second one lists the settings in your copy; `REFUSED` means that the copy is damaged. If
they are not the ones that QNAP delivers, step 4 refuses them.

## 4. Put everything on the NAS
```sh
cd ~/feathernas
sh boot/pc/bundle.sh "$IMAGE" ~/nas-backup/mtd4.bin ~/nas-bundle &&
tar -C ~/nas-bundle -cf - . | ssh admin@$NAS 'mkdir -p /tmp/f && tar -C /tmp/f -xf -'
```

`bundle.sh` ends with `ready: ` and the folder. It only writes on the PC. The folder must not exist before: if there is
an older one, `mv ~/nas-bundle ~/nas-bundle-old`. It is as private as the backup. Keep it: `new.bin` in it is the new settings block, and `uninstall.sh` asks for it. The `tar` command copies it
to the NAS and says nothing if all is well.

`/tmp` on the NAS is memory. **After every restart of QTS, run the `tar` command again**, on the PC, and then the two below. This
is what "copy the bundle again" means from here on.

Now log in. All commands of steps 5 to 10 run there, on the NAS:

```sh
ssh admin@$NAS
cd /tmp/f
```

## 5. Check the NAS
```sh
cd /tmp/f
sh preflight.sh mtd4.bin
```

It only reads, and must end with `PREFLIGHT PASSED`. A line that begins with `NO` names what is
different:

| NO ... | Then |
|---|---|
| `is damaged or missing, copy the bundle again` | `exit`, then the `tar` command of step 4 again, and log in |
| `QTS may still copy its swap mirror` | wait until QTS has run for three minutes |
| `too much swap in use` | restart QTS, copy the bundle again |
| `flash content = backup` | **step 8 was done before**, also long ago: stop, and go to [Installed before](#installed-before). Never replace `~/nas-backup/mtd4.bin` then, it is the only original. If step 8 was certainly never done, QTS has changed its settings since step 2: `mv ~/nas-backup/mtd4.bin ~/nas-backup/mtd4-old.bin`, all on the PC, then all commands of step 2 again (they begin with `cd ~/nas-backup`), `mv ~/nas-bundle ~/nas-bundle-old`, and all of step 4 again |
| anything else | stop. This NAS is not the one that the installer was made for |

## 6. Write the system to the disks
This writes to the disks, but not to your files: only to the unused end of QTS's swap space. The way back: nothing to do. Look
first, then write:

```sh
cd /tmp/f
sh write-boot-area.sh image mtd4.bin
sh write-boot-area.sh image mtd4.bin --write
```

The dry run ends with `DRY RUN finished`, the one with `--write` with `BOOT AREA VERIFIED on: sdb sda` (or the one disk that
you have). The place is about 1 GB from the start of each disk. The swap is off until the next restart. Nothing starts from there
yet.

If it says `Do NOT go on`, a disk does not keep what is written to it. Restart QTS and forget the installation until you
have a better disk. The same command can always run again, also after a power cut.

## 7. Arrange a trial
```sh
cd /tmp/f
sh arm.sh probe --write
```

With this, the start program will read and write its markers on the disks once, and start QTS nevertheless. It ends like
this. With one disk there is only its line:

```
done on 2 disk(s)
sdb is "ide device 0" in U-Boot
sda is "ide device 1" in U-Boot
sdb: image a FN2-, image b off, keep off
sda: image a FN1-, image b off, keep off
```

## 8. The one write to the flash memory
**This replaces the settings of the start program.** For the NAS itself it is the most dangerous step of all.
The way back is `uninstall.sh`, with the copy of step 2. So go on only if:
- the checksums of step 2 were the same, and a second copy of `~/nas-backup` lies somewhere else
- steps 5 to 7 ended as they should
- nobody unplugs the NAS during the command with `--write`

```sh
cd /tmp/f
sh write-uboot-env.sh new.bin mtd4.bin
sh write-uboot-env.sh new.bin mtd4.bin --write
```

The dry run ends with `DRY RUN finished`, the one with `--write` with `FLASH VERIFIED`.

| It says | Then |
|---|---|
| `STOPPED: ...` | nothing was written. The sentence says why |
| `ROLLED BACK: the flash is as it was before.` | the flash memory did not take the new settings. QTS works as before. Do not try again, tell us |
| `ROLLBACK FAILED` | do not switch the NAS off, and do not repeat it. Copy the output and ask. With damaged settings the start program uses its own, and those start QTS |

If the power fails in this moment, the NAS starts QTS, perhaps under another address: look at the list of devices in your
router, and at 169.254.100.100. QTS may have another address now: on the PC, `export NAS=` with the new one, and if `ssh` finds no matching method, the lines at the
end of step 1 again, they are for one address only. Then copy the bundle again and log in (step 4). Then, in `/tmp/f`, `sh uninstall.sh mtd4.bin new.bin --write`, and
begin again at step 5.

## 9. Restart into QTS
```sh
reboot
```

This is the real test of step 8: the same start program with the new settings, but QTS at the end. It takes 3 to 4
minutes. Then log in again and look at `uptime`: QTS sometimes ignores the first `reboot`.

**If the NAS is not back after 15 minutes**, unplug it, wait 10 seconds and plug it in. If that does not help, pull out
both disks and plug it in once more: then QTS starts from the flash memory, without your volumes. Put the disks back
before the next start.

When QTS has run for three minutes, copy the bundle again (the `tar` command of step 4, on the PC), log in, and:

```sh
cd /tmp/f
sh arm.sh result
```

| It says | Then |
|---|---|
| `U-Boot reads and writes this disk` | good, go on. QTS copies one disk's marker over the other one at every start, so you often get an answer for one disk only |
| `U-Boot did not use this disk` | go on. Perhaps the other disk works. In the worst case step 10 ends in QTS again |
| `this is not the result of a probe` | **stop.** Something else was written than should be. `sh uninstall.sh mtd4.bin new.bin --write`, and tell us |

## 10. Start featherNAS
Nothing is erased here. The way back is to do nothing: after 15 minutes QTS comes back. Have the browser ready, on a PC or a
phone, and stand next to the NAS.

```sh
cd /tmp/f
sh arm.sh on --write && reboot
```

If it says `could not be switched:` and a disk, there is no restart, and that disk is probably failing. With `done on 1 disk(s)` above it the
other one is switched, and every restart from now on tries featherNAS: give `reboot` by itself. With `done on 0 disk(s)` stop here.

**You now have 15 minutes to confirm it.** If nobody does, QTS starts again, on purpose: featherNAS could be out of reach.

1. Wait until the status light blinks green **slowly** and the NAS beeps once. Before that it blinks fast.
2. Open `http://` and the address that QTS had, for example `http://192.168.1.50`. If your router gave the NAS another address, look
   there. If the NAS hangs directly on a PC, it is `http://169.254.100.100`. The browser says "not secure", because the page has no
   encryption. Only one device may have the page open.
3. Choose your login: a name, and a password with at least 10 characters. It is also your login for the folders later. Write both
   down: without SSH nobody can set a new password for you.
4. The page asks for the button. Press the **copy button** on the front of the NAS, next to the USB port. It beeps, and within
   10 seconds a second time. Now the light is steady green: this system stays, and the NAS is yours.
5. The page goes on with the name of the NAS. **Stop here** and close it. Step 11 comes first.

| What you see and hear | Then |
|---|---|
| no second beep, the light still blinks slowly | nobody had the page open, or two devices had. Close it on the other one, wait five minutes, and press again |
| red light | there is a message on the page |
| the page wants a login, and you have not chosen one yet | another device was faster. Press the copy button five times within ten seconds. This deletes that login. **Accounts, access to the folders, name, look, network, downloads with their VPN, and when USB sticks are copied are then as they were before it**, your files stay. If the page says that not everything could be taken back, restart the NAS first. It works until the setup is finished, and in the first hour that the NAS has run after the login was made. Unplug the other device from the network, or connect the NAS straight to your PC. Wait half a minute, in which the button does nothing, and begin again at 2 |
| no page, but the light blinks slowly | the NAS runs and has another address. Look at the list of devices in your router |
| the NAS starts again and again, and QTS does not come back | is a disk from another featherNAS in the other bay? Take it out |
| QTS is back | the 15 minutes were over. Restart QTS: the next start tries featherNAS once more |

### With SSH
If you have built the system with your key, you can also confirm it from your computer:

```sh
ssh-keygen -R $NAS
ssh root@$NAS
```

The first command forgets the key of QTS, else `ssh` warns that the NAS has changed. Look around, then confirm:

```sh
/usr/lib/feather/boot-ctl state         # default=a next=a trial=1 failed=0 other=
/usr/lib/feather/boot-ctl bays          # one line for each disk, for example 0 sda
ls /run/feather/alerts                  # nothing
/usr/lib/feather/boot-ctl good first    # says nothing if all is well
/usr/lib/feather/boot-ctl state         # now with trial=0
```

If something looks wrong and you need more time, `touch /run/feather/confirmed` stops the restart, once.

**Store your key**, so that you can still log in after an update from the releases:

```sh
mkdir -p -m 700 /root/.ssh &&
cp /usr/share/feather/authorized_keys /root/.ssh/ &&
/usr/lib/feather/settings save
```

### If featherNAS does not come up
Do nothing for 30 minutes. Then QTS is back, in one of these ways. The times are estimates.

| What happened | Back in QTS after about |
|---|---|
| the start program does not accept the system | 4 minutes |
| it hangs or crashes at any point | 5 minutes. The chip's watchdog resets the NAS |
| it runs, but something in it does not work | 14 minutes |
| it runs, but sees no disk, or nobody confirms it | 20 minutes |
| the programs that should do all that do not work | 30 minutes |

Then wait three minutes, copy the bundle again, log in, `cd /tmp/f`, and run **`sh arm.sh off --write` first**. On its way to QTS the start
program has made the next try ready, so without this any restart would begin the same thing again. The disks still hold
QTS and all its files, so this is your normal QTS.

What helps to find the reason: did the NAS ask your router for an address in between? If yes, the kernel was running. The
messages of the kernel can be sent over the network, see
[watchdogs.md](../boot/docs/watchdogs.md#kernel-messages-over-the-network-netconsole).

## 11. Restart it, before anything is erased
Your old files are still on the disks. This is the last step at which you can [restore your backup](#restore-from-your-backup) and still have all of them.

1. Switch the NAS off with the power button, wait until its lights are out, and switch it on again. The light must become
   steady green by itself after about a minute, without any button. The page must ask for the login that you have chosen: so
   it was stored. If you have confirmed by SSH, look for the file `/run/feather/healthy` instead.
2. The same once more, but this time unplug the NAS and plug it in after 10 seconds. If it does not start by itself, press the
   power button.
3. Only with SSH: `/usr/lib/feather/rescue-once; reboot`. This time QTS must come, with your volumes. `reboot` there:
   featherNAS again. Without SSH, step 9 has already shown that QTS still starts.

## 12. Set it up in the browser
**This erases the disks, all of them that are in the two bays.** From here on there is no way back to the files on them. Before you type `ERASE`:
- Open some files of your second copy once more, on another computer.
- With two disks, the page must say that it has found **two**. If it finds one only, stop and switch the NAS off: the other one still
  holds a QNAP system, and that is [the first way to lose everything](#two-ways-to-lose-everything). Look whether it is pushed in completely,
  and begin this step again.

Open `http://feathernas.local`, or `http://` and the address of the NAS, and sign in with the login of step 10. If you have
confirmed the start by SSH, the page asks for a login and the button now. It goes on with three things:

1. **A name** for the NAS, and the look of the page. Later you open it with that name and `.local`.
2. **The disks**: Safe (a mirror), Big or Separate. Then type `ERASE`, or `ERASE MY FILES` if a featherNAS has used them before. This takes up to two minutes. A mirror goes on
   copying for some hours, and you can use it at once.
3. **The first folder**, and who may use it.

At the end the page shows how to open the folder from Windows, a Mac and a phone.

## 13. The first file
1. On Windows, paste the address that the page shows into the address bar of the Explorer, for example `\\nas\Photos`. Windows asks for a
   name and a password: they are the ones of step 10. If it offers your Windows account or a PIN instead, choose "More
   choices", then "Use a different account".
2. Copy one file into the folder, and open it from there.
3. Restart the NAS on its page: Settings, Restart. After about a minute, sign in and open the file again.
4. Now copy the rest. **Keep your second copy**, also afterwards: a mirror is not a backup, and this system is young.

| If | Then |
|---|---|
| Windows does not find the name | use the address: `\\192.168.1.50\Photos` |
| Windows says that the name or the password is wrong | small letters for the name, as on the page. Windows remembers an older one: Control Panel, Credential Manager, Windows Credentials, remove the entry of the NAS |

## 14. Into the flash memory
<!-- Once a real NAS has done this step: delete the block below, and the same sentence in README.md, SECURITY.md, at the top of this page, in docs/flash-memory.md,
     docs/roadmap.md, docs/how-it-works.md, docs/decisions.md, boot/README.md, boot/docs/boot-design.md and boot/docs/stage2-flash.md -->
> **No real NAS has done this yet.** It has only run in an emulator, with the start program of a real NAS. Do not do it alone, and not before the
> [roadmap](roadmap.md#the-last-step-into-the-flash-memory) says that it has worked. Until then stop here: from the disks, featherNAS does everything as well.

This last step writes featherNAS into the flash memory, twice, and **removes QTS**. Then the NAS starts without any disk, a dying disk cannot stop the
start, and no page of QNAP can appear any more.

**It goes one way.** Afterwards QTS only comes back from your backup of step 2. So look whether both copies of it are still there.

It needs both disks, a login by SSH, and some days between its parts. All commands, what you see, and what has to be tried before:
**[featherNAS in the flash memory](flash-memory.md)**.

## Afterwards
- **What you can do with the NAS now** is in the [guide](guide.md): people and folders, the recycle bin, disks, lights and beeps.
- **Wait a minute** after a copy before you delete the original or cut the power: what was copied in the last minute before a power cut can be missing or
  empty, although Windows showed no error.
- **Updates** appear on the page, under Settings. Nothing is installed without a click. The NAS restarts, and copies that are running
  stop. Files and settings stay. A version that does not work is undone by itself.
- **Back to the version before:** Settings, Version before, Go back. The NAS keeps one older version, so this works for one step only,
  and only after there was an update. Rules for single folders are the exception: a version that does not know them closes these
  folders for everybody, until you update again.
- **Another disk one day, or a page of QNAP** before step 14: see [the two warnings](#two-ways-to-lose-everything) at the top.
- **How fast it is** depends on the PC as well. What was measured on a real NAS is in [measurements.md](measurements.md).
- What else can happen, and what to do then, is in the
  [failure table](../boot/docs/boot-design.md#failure-table).

## Installed before
For a NAS that has featherNAS already. **Do not repeat step 2, and keep `~/nas-backup` as it is**: the flash memory now holds our settings,
and the copy that you have is the only one of the original ones.

**Is step 14 done?** Then QTS is gone, and what this chapter does from QTS no longer works. An update on the page is enough for a newer version, and
for everything else there is [flash-memory.md](flash-memory.md#later).

| What you want | How |
|---|---|
| only a newer version | the page: Settings, Updates, Look for updates. That is the same as a new installation: an update replaces the whole system, and nothing of the old one is left except your settings and files |
| your version finds no updates | write the new one from QTS, below. Begin with step 1 there |
| the NAS does not start any more | [If an installed NAS no longer starts](#if-an-installed-nas-no-longer-starts) |
| a new disk, because the only one has died, or both | after step 14: the page Disks offers to begin again. Before it: [New disks, and nothing on them](#new-disks-and-nothing-on-them) |
| begin with nothing, as on the first day | [the end of this chapter](#begin-with-nothing) |

### Write a version from QTS
Only before step 14. Files, folders, people and the login stay. QTS runs without its volumes then, and
[anybody in the network can erase the disks](#two-ways-to-lose-everything). So only in a network where you trust everybody, or with a
cable straight from the PC.

1. On the PC, step 3 for the system that you want. Then a new bundle, with the **old** copy of the settings:

   ```sh
   cd ~/feathernas && git checkout main && git pull &&
   sh boot/pc/bundle.sh "$IMAGE" ~/nas-backup/mtd4.bin ~/nas-bundle-new
   ```

   **Its scripts must come from the newest source, only the image
   in it may be older.** That is what the first line is for, and if it fails there is no bundle:
   correct what `git` says first. If `~/nas-bundle-new` is there from another time, `mv ~/nas-bundle-new ~/nas-bundle-new-old`. So do not take the bundle of the installation: older scripts leave a marker on the disks, and a system that
   nobody confirms would then start again and again, without QTS in between.
2. On the page of featherNAS: Settings, QNAP system, Start it. Look into the list of devices in your router for the address, or take
   169.254.100.100. **Do not set anything up on the page of QNAP.**
3. Wait three minutes. On the PC, `export NAS=` with that address, then `ssh-keygen -R $NAS`. The login is `admin`, and the password is
   QNAP's default one, usually `admin` as well. If `ssh` finds no matching method, the lines at the end of step 1 help for this address too.
4. `tar -C ~/nas-bundle-new -cf - . | ssh admin@$NAS 'mkdir -p /tmp/f && tar -C /tmp/f -xf -'`, then `ssh admin@$NAS` and there:

   ```sh
   cd /tmp/f
   sh write-boot-area.sh image mtd4.bin
   sh write-boot-area.sh image mtd4.bin --write
   ```

   The one with `--write` must end with `BOOT AREA VERIFIED on:` and **both disks** (or the one that you have). If not, stop here: `reboot`
   alone brings QTS once more, and the same commands can run again. If one disk is missing there, find out why, or pull it
   out and leave it out. With its broken versions beside it, the good one may never start.

   **`STOPPED: writing /dev/sdb failed`** (or `sda`): this disk takes no writes any more, and the other one may not have been written yet. Take
   the disk that is named out, and give the command with `--write` again. Nobody has looked yet which bay is which. So pull out one disk, wait ten seconds,
   and look with `ls -d /sys/block/sd[ab]`: the name that is missing now is the one that you have in your hand. If it is the wrong one, put it back,
   and take the other.

   Both also say what happens to the version before:

   | It says | Then |
   |---|---|
   | `image b is gone` | it is erased, and the page offers no way back to it. After the start the NAS stores a second copy of the new one |
   | `image b stays` | it may be the last one that has worked, so it is left alone, and the page can still go back to it. Until the next update there is no second copy of the new one. It is the same if the power failed in the middle of the command with `--write` and you give it again |
   | nothing about image b | there was none |

   Only if it ended as it should:

   ```sh
   cd /tmp/f
   sh arm.sh on --write && reboot
   ```

   If it says `could not be switched:`, see [step 10](#10-start-feathernas).
5. Wait until the light blinks green slowly, open the page and **sign in with your old login** within 15 minutes. That confirms it, without
   the button. Leave the NAS on for five more minutes, for the second copy.

The other steps of the installation are not needed: the settings of the start program are there already, and so are your disks. If they are
[from before v1.0.0](#newer-settings-for-an-installed-nas) and there is no second copy, one power cut during a start brings QNAP's page. Then
set nothing up there, unplug the NAS and plug it in again.

### New disks, and nothing on them
Only before step 14, and only if **no disk with featherNAS is left that works**: the only one has died, or both. Then the NAS starts QTS from its flash memory. If one still
works, featherNAS starts from it, and its page Disks says what to do. **Nobody has done this on a real NAS yet.** Each step has been done by itself, in the
installation, but not with a flash memory that has our settings already.

**This is the one time that you set something up on QNAP's page**, and it erases every disk that is in the NAS. You need `~/nas-backup` from the first installation. Without it, stop
and ask.

1. Switch the NAS off and take out **every** old disk, also one that only seems to be dead. Keep them until the end. Push in the new ones. They must be empty: one that was in a QNAP before has to be
   [wiped on another computer](#wipe-a-qnap-disk-on-another-computer) first. Connect the NAS straight to the PC, without internet, and switch it on.
2. On QNAP's page, set up the disks. If it wants to load or install another version of QTS, say no: that writes into the flash memory, and nobody has looked at what it does with our
   settings. If it goes no further without that, stop and ask.
3. Restart QTS. Then [step 1](#1-open-a-door-into-qts), **but never step 2**: your `~/nas-backup` is the only original. If step 1 shows another version or other numbers than it
   should, stop and ask. Nobody knows whether QTS makes the same partitions on a disk of another size. Nothing is broken then: the scripts refuse such a disk as well.
4. Step 3 for the system that you want. Then the bundle and the commands of [Write a version from QTS](#write-a-version-from-qts), its steps 1 and 4, three minutes after the start of QTS.
   `preflight.sh` would only say that the flash memory is not the original one any more, and steps 7 to 9 are not needed: the settings of the start program are there already.
5. Go on with [step 10](#10-start-feathernas) at "You now have 15 minutes". Login, name and folders were on the old disks as well, so all of it begins anew. If nobody confirms it, QTS comes back, as in the
   installation.

### Begin with nothing
This needs a system with your SSH key. Without one, delete folders and people on the page.

Before you begin:
- **Take out every disk that is not in use**, above all one from an earlier featherNAS. Afterwards the NAS no longer knows which one it
  was using, and the page takes the first one that it finds.
- **Replace a disk that has stopped working first**, on the page Disks. The NAS forgets that as well, and would trust it again.

**Not if the disks were set up as Separate.** "Keep my files" opens both of them again, but that has only been tried in the emulator. The page Disks
says how your disks work. So does this, after `ssh root@$NAS`:

```sh
grep '^mode=' /etc/feather/data.conf
```

| It says | Then |
|---|---|
| `mode=mirror` or `mode=single` | you can go on |
| `mode=separate` | **stop.** Copy all files of both disks to another computer first, and open some of them there. If you then want a new beginning, the files on the disks count as lost: choose "Erase them and start over" below, never "Keep my files" |
| `mode=stripe` (Big) | nobody has tried it. Copy all files to another computer first, as for `separate` |

The commands below make the NAS forget its login, name, fixed address, folders, people and the SSH keys that were added later. A key that was built
into the system stays. The old settings do not come back. They erase no files.
For safety they do nothing unless the disks are a mirror or a single disk, and every disk in the NAS is in use, has not failed, and answers. That can take up to half a minute, and longer with a disk that is dying. Otherwise they say
`Nothing was done` and why:

```sh
if grep -qE '^mode=(mirror|single)$' /etc/feather/data.conf; then
    /usr/lib/feather/settings forget && reboot
else
    echo "Nothing was done. The disks are not a mirror or a single disk."
fi
```

**A disk that is dead** can also keep the page Disks and other commands waiting. Take it out first, the NAS can stay on. The page Disks says
which one it is, and how the number on its label ends.

If your files are safe elsewhere and you want it for another layout, give the line with `settings forget` by itself. `ssh` then warns about a new host key: the NAS has made a new one, so
remove the old one as it says.

After the restart the page begins with the login, as in step 10, but without the 15 minutes. At the disks it says that they already have your
files. With a mirror or a single disk, "Keep my files" goes on with them. **"Erase them and start over" erases everything on both disks**, after
you have typed `ERASE MY FILES`.

## If an installed NAS no longer starts
Wait half an hour first: the NAS tries both versions in turn, by itself.

**After step 14**, see [flash-memory.md](flash-memory.md#later). **Before it**, QTS is the emergency way in. Connect the
NAS straight to the PC, see [the warnings](#two-ways-to-lose-everything).

1. Switch the NAS off (hold the power button, or unplug it), pull out both disks, switch it on. QTS starts from the flash memory,
   at 169.254.100.100 or an address from your router, with QNAP's default login. This may take five minutes.
2. Put the disks back while it runs. **Set nothing up on QNAP's page**, that would erase them.
3. Go on with [Write a version from QTS](#write-a-version-from-qts): make the bundle as in its step 1, with the image of a version that
   has worked, and then do its steps 3 to 5. A disk that is failing is a likely reason to be here: step 4 says what to do if one takes no writes.

Nobody has done this on a real NAS yet. The scripts have been tested, putting the disks back into a running QTS has not.

## Newer settings for an installed NAS
Only before step 14, which brings the newest settings by itself. The start program has its orders from step 8. Later versions of featherNAS may come with better ones, but an update never
writes to that part of the flash memory. **You decide, and nothing stops working if you leave it.** Do it only with a released version, not with one that you
have built in between: what has to be true before is on the [list for a release](releases.md#open-before-the-next-release). The one change so far:

| Settings from | When all tries of a start are used up |
|---|---|
| test versions before v1.0.0 | QTS comes, for example after a few crashes or power cuts in a row |
| v1.0.0 and newer | featherNAS is tried again. QTS comes if you ask for it, or without disks |

It is the same single write as in step 8, with the same risk: if the power fails in that second, QTS starts and you go on from
there. You need the folder `~/nas-backup` of step 2 and a cable straight from the PC to the NAS.

1. **Update featherNAS first**, on its page, and let it start once. Only newer versions know the new order.
2. Keep the bundle of the installation: the `new.bin` in it is the way back. Make another one with the new version: step 3, and then
   `cd ~/feathernas && sh boot/pc/bundle.sh "$IMAGE" ~/nas-backup/mtd4.bin ~/nas-bundle-settings`
3. On the page: Settings, QNAP system, Start it. Wait until QTS has run for three minutes, copy the new bundle (the `tar`
   command of step 4, with `~/nas-bundle-settings`) and log in.
4. ```sh
   cd /tmp/f
   sh arm.sh pause --write && sh write-uboot-env.sh new.bin mtd4.bin
   ```

   `pause` keeps your versions and lets QTS come once more. The dry run must say `flash holds our settings, another version of
   them`. After a power cut in the write and `uninstall.sh` it says `flash holds exactly the backup` instead, that is right as well.
   Then:

   ```sh
   cd /tmp/f
   sh write-uboot-env.sh new.bin mtd4.bin --write && reboot
   ```

   The write must say `FLASH VERIFIED`, otherwise the NAS does not restart. For everything else see the table in step 8.
5. **QTS comes once more.** That shows that the way to QTS works with the new settings. `reboot` there: featherNAS.

**With the newer settings, a version from before them does not know how to ask for QTS.** Right after step 1 this is the version
before, which the page offers to go back to. If it runs, the button "QNAP system" only restarts featherNAS. Then pull out both disks,
or update first.

**Back to the settings before:** take the *second* bundle and put the `new.bin` of the first one beside its own, under another name.
The scripts of the first bundle cannot do this, and the second one refuses files that have been exchanged. On the PC:

```sh
cp ~/nas-bundle/new.bin ~/nas-bundle-settings/first.bin
```

Then steps 3 to 5 with that bundle, and with `first.bin` instead of `new.bin` in step 4. Or `uninstall.sh`, as below, which restores the
original ones.

If the power fails during the write, QTS starts, perhaps under another address (see step 8). QTS may have another address now: on the PC, `export NAS=` with the new one, and if `ssh` finds no matching method, the lines at the
end of step 1 again, they are for one address only. Then copy the second bundle again, log in, and in `/tmp/f` give `sh uninstall.sh mtd4.bin new.bin --write`. Then step 4 again. Your versions on the disks stay as they are.

This was tested with an imitation of the start program and of QTS. Nobody has done it on a real NAS yet.

## Restore from your backup
This puts the flash memory back as it was before the installation, from the copies of step 2. Then QTS starts again.

**After step 12 this costs all files on the disks**: QTS cannot read them, and erases them when it sets the disks up. Copy them to
another computer first, and open some of them there. Before step 12 all your old files are still there.

| You are | Then |
|---|---|
| after step 8, but before step 14 | only the settings of the start program have changed. Go on with 1 below |
| after step 14, and featherNAS runs | `flash-ctl back --write` writes the old flash memory from the disks, [see there](flash-memory.md#from-when-on-is-there-no-simple-way-back). Restart, then go on with 1 below |
| after step 14, and nothing starts | first put in a disk that was in this NAS. Then only [the reset button](../boot/docs/stage2-flash.md#the-reset-button) is left, with a PC and the backup. Nobody has tried it on a TS-219P+, and the program for the PC is not published yet: ask for help |

1. On the page of featherNAS: Settings, QNAP system, Start it. Or by SSH: `/usr/lib/feather/rescue-once; reboot`. QTS
   starts. If featherNAS does not start any more, switch the NAS off, pull out both disks and switch it on. The same if an older
   version runs and the button only restarts it, or update it first.
2. If the disks were erased in step 12, QTS runs without its volumes: its address comes from your router, or is
   169.254.100.100, and the login is `admin` with QNAP's default password, usually `admin` as well. Use `ssh-keygen -R $NAS` once more. If `ssh` finds
   no matching method, the lines at the end of step 1 help for this address too.
3. Wait three minutes. Copy the bundle to the NAS as in step 4, then, on the NAS. The one with `--write` writes to the flash memory, so do not
   unplug the NAS while it runs:

   ```sh
   cd /tmp/f
   sh uninstall.sh mtd4.bin new.bin
   sh uninstall.sh mtd4.bin new.bin --write && reboot
   ```

   The one with `--write` says `UNINSTALLED`, otherwise the NAS does not restart. It also works without disks, and with a disk that is broken.
4. If the disks were erased, QTS now offers to set them up. This time that is what you want. **It erases the disks**, so look once
   more whether your files are safe.

If you no longer have the bundle, make it again on the PC, from the backup: step 3, and then
`cd ~/feathernas && sh boot/pc/bundle.sh "$IMAGE" ~/nas-backup/mtd4.bin ~/nas-bundle`

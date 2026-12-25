# Install featherNAS on a TS-219P+

This takes about an hour and a half at the NAS, most of it waiting for restarts. It has been done on one NAS so far, with a
system that was built for it. Nobody has done it with a published one yet. Read all of it before the first command, and
[the warnings](../README.md#read-this-first) as well.

## Two ways to lose everything
Both were seen in a test with this QTS version, see [qts.md](../boot/docs/qts.md).

1. **Never put a disk from a QNAP next to a featherNAS disk**, also not your own old one. If QTS starts from it, it
   takes the featherNAS disk for a new one and erases it without asking. Wipe it first, see below.
2. **While QNAP's rescue system runs, anybody in the same network can erase the disks without a password.** QTS is this
   rescue system as soon as its own disks are wiped. So do the first installation and every rescue with a cable straight
   from the PC to the NAS, or in a network where you trust everybody. **If a QNAP page appears and you did not ask for
   it, pull the plug** and plug the NAS in again. Never set anything up on that page. Once featherNAS was confirmed (step 10),
   QTS only comes when you ask for it, or when no disk with featherNAS is there.

### Wipe a QNAP disk on another computer
Everything on the disk is lost. Look at the size twice: the wrong number erases the wrong disk.
- **Windows:** open `diskpart` as administrator, then `list disk`, `select disk N`, `clean`.
- **Linux:** find it with `lsblk`, then `sudo wipefs -af /dev/sdX`, with the whole disk and not a partition. Without the
  `f` it refuses, because Linux joins QNAP's mirrors as soon as the disk is plugged in. Then unplug the disk.

This removes the partitions, so QTS no longer finds its system on the disk. The files themselves can still be recovered.
Before you give a disk away, overwrite all of it: `clean all` in `diskpart`, or `sudo shred -n 1 /dev/sdX`. That takes
hours.

## The steps
What happens, in this order:

| Steps | What changes on the NAS | The way back |
|---|---|---|
| 1 to 5 | nothing | |
| 6, 7 | an unused corner of QTS's swap space on the disks | not needed, QTS does not notice |
| 8 | **the settings of the start program in the flash memory** | `uninstall.sh` |
| 9 to 11 | nothing. featherNAS starts, and QTS once more | unplug, plug in, or `uninstall.sh` |
| 12 | **the setup in the browser erases the disks** | none for your files. QTS itself stays in the flash memory |

Every script that can write only shows what it would do, until you add `--write`. If a script stops, or says something
else than this page, do not go on. Until step 12 there is always time to
[ask](https://github.com/Andre-cmd-rgb/feathernas/issues).

## What you need
- A **TS-219P+** with **QTS 4.1.3** that runs from its disks. The scripts refuse other models and other versions of QTS.
  Please do not change your version for this: QNAP no longer offers 4.1.3, and a change can make things worse.
- **Disks that QTS has set up**, one or two, where QTS has put its partitions in the usual places of a 1 TB disk. The
  check is in step 1.
- **A second copy of all your files**, somewhere else.
- A computer with **Linux** and a cable or Wi-Fi to the same network. On Windows, Linux in WSL is fine. All commands without
  another note are for this computer. Do not use the Windows PowerShell for them: it damages the copies of step 2. The
  programs, on Debian or Ubuntu: `sudo apt-get install git openssh-client openssl python3 wget`.
- A router that gives out addresses (DHCP), like every home router.
- Somebody next to the NAS, who can unplug it and press its copy button, the one on the front next to the USB port.

## 1. Open a door into QTS
On the web page of QTS: Control Panel, Network Services, Telnet / SSH, allow SSH. Then, with the address of your NAS:

```sh
export NAS=192.168.1.50
ssh admin@$NAS '/sbin/getcfg System Model; /sbin/getcfg System Version; cat /sys/block/sd[ab]/sd[ab]2/start /sys/block/sd[ab]/sd[ab]2/size'
```

It must print a model that begins with `TS-219`, the version `4.1.3`, then `1060296` once for each disk, and `1060284`
once for each disk.

| If it says | Then |
|---|---|
| `no matching host key type found` | the NAS only knows old methods. Add `-o HostKeyAlgorithms=+ssh-rsa` after every `ssh` |
| another version of QTS | stop. Nobody has looked at how it treats our settings |
| other numbers | stop. The scripts would not find their place on these disks |

## 2. Save the flash memory
The 16 MB flash memory holds the start program and QTS. The installer needs a copy of its fourth part, and refuses to work
without one. Save all six: with them a NAS that no longer starts can be repaired.

```sh
mkdir -m 700 ~/nas-backup
cd ~/nas-backup
ssh admin@$NAS cat /proc/mtd
for i in 0 1 2 3 4 5; do ssh admin@$NAS "dd if=/dev/mtdblock$i bs=262144" > mtd$i.bin; done
ssh admin@$NAS 'md5sum /dev/mtdblock[0-5]'
md5sum mtd?.bin
ls -l
```

The first command must print exactly this table. If not, stop: it is another box.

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
then copy that one again. The sizes must be 524288, 2097152, 9437184, 3145728, 262144 and 1310720 bytes.

**Put a second copy of the folder somewhere else**, for example on a USB stick. Keep it private: it holds the settings of
your NAS and its network address. Never send it to anybody, also not with a bug report.

## 3. Get the system
There are two ways. Both end with the file that `$IMAGE` names, and both get later updates from the releases.

### A published release
Take this one, unless you want to change something or to log in to the NAS by SSH. It must be **v0.9.0 or newer**: older ones
cannot be confirmed without SSH in step 10. The name of the newest one is on the
[releases page](https://github.com/Andre-cmd-rgb/feathernas/releases).

```sh
R=v0.9.0
git clone --branch $R https://github.com/Andre-cmd-rgb/feathernas.git ~/feathernas
mkdir ~/feathernas-$R
cd ~/feathernas-$R
for f in feathernas-$R.uimg SHA256SUMS SHA256SUMS.sig update.pub.pem; do
    wget https://github.com/Andre-cmd-rgb/feathernas/releases/download/$R/$f
done
openssl pkey -pubin -in update.pub.pem -outform DER | tail -c 32 | od -An -v -tx1 | tr -d ' \n' | grep -xf - ~/feathernas/rootfs/update.pub
openssl pkeyutl -verify -pubin -inkey update.pub.pem -rawin -in SHA256SUMS -sigfile SHA256SUMS.sig
sha256sum -c --ignore-missing SHA256SUMS
IMAGE=$PWD/feathernas-$R.uimg
cd ~/feathernas
```

The three checks must print one line of 64 letters and digits, `Signature Verified Successfully`, and `OK` behind the
`.uimg` file. If one of them does not, throw the files away and tell us.

### Your own build
You need this for SSH: a published system lets nobody in that way, because it has no key. It takes a computer with Debian 13,
15 GB of free space and one or two hours. Install the packages and Rust as the [README](../README.md#build-it) says. Then:

```sh
git clone https://github.com/Andre-cmd-rgb/feathernas.git ~/feathernas
cd ~/feathernas
[ -e ~/.ssh/id_ed25519 ] || ssh-keygen -t ed25519
export FEATHER_SSH_KEY=~/.ssh/id_ed25519.pub
export UPDATE_URL=https://github.com/Andre-cmd-rgb/feathernas/releases/latest/download/feathernas.img
make image
IMAGE=$(ls -t ~/.cache/feathernas/out/feathernas-*.uimg | head -n 1)
cat ~/.cache/feathernas/br/target/usr/share/feather/authorized_keys
```

The last command must print your public key. Without `UPDATE_URL` the NAS never asks for updates.

To see your system run before it goes on the NAS, `make test T=smb` starts one in an emulator. The image must stay below
14 MB, and it has to unpack fast enough. That is only a question if you have changed the kernel, see
[watchdogs.md](../boot/docs/watchdogs.md#the-chips-own-watchdog).

### Check it
```sh
python3 boot/pc/mkimage.py check "$IMAGE"
python3 boot/pc/mkenv.py show ~/nas-backup/mtd4.bin
```

The first one must print `ok`. The second one lists the settings in your copy; `REFUSED` means that the copy is damaged. If
they are not the ones that QNAP delivers, step 4 refuses them.

## 4. Put everything on the NAS
```sh
sh boot/pc/bundle.sh "$IMAGE" ~/nas-backup/mtd4.bin ~/nas-bundle
tar -C ~/nas-bundle -cf - . | ssh admin@$NAS 'mkdir -p /tmp/f && tar -C /tmp/f -xf -'
```

The first command ends with `ready: ` and the folder. That folder must not exist before, and it is as private as the
backup. Keep it: `new.bin` in it is the new settings block, and `uninstall.sh` asks for it.

`/tmp` on the NAS is memory. **After every restart of QTS, run the second command again.**

Now log in. All commands of steps 5 to 10 run there:

```sh
ssh admin@$NAS
cd /tmp/f
```

## 5. Check the NAS
```sh
sh preflight.sh mtd4.bin
```

It only reads, and must end with `PREFLIGHT PASSED`. A line that begins with `NO` names what is
different:

| NO ... | Then |
|---|---|
| `is damaged or missing, copy the bundle again` | the second command of step 4 again |
| `QTS may still copy its swap mirror` | wait until QTS has run for three minutes |
| `too much swap in use` | restart QTS, copy the bundle again |
| `flash content = backup` | the settings have changed since step 2. Make a new copy of `mtd4.bin` and a new bundle |
| anything else | stop. This NAS is not the one that the installer was made for |

## 6. Write the system to the disks
Look first, then write:

```sh
sh write-boot-area.sh image mtd4.bin
sh write-boot-area.sh image mtd4.bin --write
```

The first one ends with `DRY RUN finished`, the second one with `BOOT AREA VERIFIED on: sdb sda` (or the one disk that
you have). It writes to the unused end of QTS's swap space, about 1 GB from the start of each disk, and switches the swap
off until the next restart. Nothing starts from there yet.

If it says `Do NOT go on`, a disk does not keep what is written to it. Restart QTS and forget the installation until you
have a better disk. The same command can always run again, also after a power cut.

## 7. Arrange a trial
```sh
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
Do not unplug the NAS during the second command.

```sh
sh write-uboot-env.sh new.bin mtd4.bin
sh write-uboot-env.sh new.bin mtd4.bin --write
```

The first one ends with `DRY RUN finished`, the second one with `FLASH VERIFIED`.

| It says | Then |
|---|---|
| `STOPPED: ...` | nothing was written. The sentence says why |
| `ROLLED BACK: the flash is as it was before.` | the flash memory did not take the new settings. QTS works as before. Do not try again, tell us |
| `ROLLBACK FAILED` | do not switch the NAS off, and do not repeat it. Copy the output and ask. With damaged settings the start program uses its own, and those start QTS |

If the power fails in this moment, the NAS starts QTS, perhaps under another address: look at the list of devices in your
router, and at 169.254.100.100. Then `sh uninstall.sh mtd4.bin new.bin --write`, and begin again at step 5.

## 9. Restart into QTS
```sh
reboot
```

This is the real test of step 8: the same start program with the new settings, but QTS at the end. It takes 3 to 4
minutes. Then log in again and look at `uptime`: QTS sometimes ignores the first `reboot`.

**If the NAS is not back after 15 minutes**, unplug it, wait 10 seconds and plug it in. If that does not help, pull out
both disks and plug it in once more: then QTS starts from the flash memory, without your volumes. Put the disks back
before the next start.

When QTS has run for three minutes, copy the bundle again (step 4), and:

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
```sh
sh arm.sh on --write
reboot
```

**You now have 15 minutes to confirm it.** If nobody does, the NAS goes back to QTS, on purpose: it could be a system that
nobody can reach.

1. Wait until the status light blinks green **slowly** and the NAS beeps once. Before that it blinks fast.
2. Open `http://` and the address that QTS had, on a PC or a phone. If your router gave the NAS another address, look there. If
   the NAS hangs directly on a PC, it is `http://169.254.100.100`. Only one device may have the page open.
3. Choose your login: a name, and a password with at least 10 characters. It is also your login for the folders later.
4. The page asks for the button. Press the **copy button** on the front of the NAS, next to the USB port. It beeps, and within
   10 seconds a second time. Now the light is steady green: this system stays, and the NAS is yours.
5. The page goes on with the name of the NAS. **Stop here** and close it. Steps 11 and 12 come first.

| What you see and hear | Then |
|---|---|
| no second beep, the light still blinks slowly | nobody had the page open, or two devices had. Close it on the other one, wait five minutes, and press again |
| red light | there is a message on the page |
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
mkdir -p -m 700 /root/.ssh
cp /usr/share/feather/authorized_keys /root/.ssh/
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

Then wait three minutes, copy the bundle again, and run **`sh arm.sh off --write` first**. On its way to QTS the start
program has made the next try ready, so without this any restart would begin the same thing again. The disks still hold
QTS and all its files, so this is your normal QTS.

What helps to find the reason: did the NAS ask your router for an address in between? If yes, the kernel was running. The
messages of the kernel can be sent over the network, see
[watchdogs.md](../boot/docs/watchdogs.md#kernel-messages-over-the-network-netconsole).

## 11. Restart it, before anything is erased
1. Switch the NAS off with the power button, wait until its lights are out, and switch it on again. The light must become
   steady green by itself after about a minute, without any button. The page must ask for the login that you have chosen: so
   it was stored. If you have confirmed by SSH, look for the file `/run/feather/healthy` instead.
2. The same once more, but this time unplug the NAS and plug it in after 10 seconds. If it does not start by itself, press the
   power button.
3. Only with SSH: `/usr/lib/feather/rescue-once; reboot`. This time QTS must come, with your volumes. `reboot` there:
   featherNAS again. Without SSH, step 9 has already shown that QTS still starts, and after the setup the page has a button for
   it, under Settings.

## 12. Set it up in the browser
**This erases the disks.** From here on there is no way back to the files on them.

Open `http://feathernas.local`, or `http://` and the address of the NAS, and sign in with the login of step 10. If you have
confirmed the start by SSH, the page asks for a login and the button now. It goes on with three things:

1. **A name** for the NAS. Later you open it with that name and `.local`.
2. **The disks**: Safe (a mirror), Big or Separate. Then type `ERASE`. This takes up to two minutes. A mirror goes on
   copying for some hours, and you can use it at once.
3. **The first folder**, and who may use it.

At the end the page shows how to open the folder from Windows, a Mac and a phone.

## Afterwards
- **Updates** appear on the page, under Settings. Nothing is installed without a click, and a version that does not work
  is undone by itself.
- **A second disk** may be needed one day, and **a page of QNAP** appears if the NAS finds no disk with featherNAS. For both, see
  [the two warnings](#two-ways-to-lose-everything) at the top.
- **How fast it is** depends on the PC as well. What was measured on a real NAS is in [measurements.md](measurements.md).
- What else can happen, and what to do then, is in the
  [failure table](../boot/docs/boot-design.md#failure-table).

## If an installed NAS no longer starts
Wait half an hour first: the NAS tries both versions in turn, by itself. If that does not help, QTS is your way in. Connect the
NAS straight to the PC, see [the warnings](#two-ways-to-lose-everything).

1. Switch the NAS off (hold the power button, or unplug it), pull out both disks, switch it on. QTS starts from the flash memory,
   at 169.254.100.100 or an address from your router, with QNAP's default login. This may take five minutes.
2. Put the disks back while it runs. **Set nothing up on QNAP's page**, that would erase them.
3. Copy a bundle as in step 4. **Its scripts must be from this version or newer, only the image in it may be older.** So do not take
   the bundle of the installation. Make a new one from the newest source, with the image of a version that has worked. Older
   scripts leave a marker on the disks, and a system that nobody confirms would then start again and again, without QTS in
   between. Then, on the NAS:

   ```sh
   cd /tmp/f
   sh write-boot-area.sh image mtd4.bin --write
   sh arm.sh on --write
   reboot
   ```

   This replaces only the systems. Your files and settings stay. The new one has to be confirmed as in step 10.

   **`BOOT AREA VERIFIED on:` must name both disks.** (If you have only one, that one.) If one is missing there, stop before `arm.sh` and find out why, or
   pull that one out and leave it out. With its broken versions beside it, the good one may never start.

Nobody has done this on a real NAS yet. The scripts have been tested, putting the disks back into a running QTS has not.

## Newer settings for an installed NAS
The start program has its orders from step 8. Later versions of featherNAS may come with better ones, but an update never
writes to that part of the flash memory. **You decide, and nothing stops working if you leave it.** The one change so far:

| Settings from | When all tries of a start are used up |
|---|---|
| v0.9 | QTS comes, for example after a few crashes or power cuts in a row |
| newer | featherNAS is tried again. QTS comes if you ask for it, or without disks |

It is the same single write as in step 8, with the same risk: if the power fails in that second, QTS starts and you go on from
there. You need the folder `~/nas-backup` of step 2 and a cable straight from the PC to the NAS.

1. **Update featherNAS first**, on its page, and let it start once. Only newer versions know the new order.
2. Keep the bundle of the installation: the `new.bin` in it is the way back. Make another one with the new version, as in steps
   3 and 4: `sh boot/pc/bundle.sh "$IMAGE" ~/nas-backup/mtd4.bin ~/nas-bundle-2`
3. On the page: Settings, QNAP system, Start it. Wait until QTS has run for three minutes, copy the new bundle (step 4) and log in.
4. ```sh
   cd /tmp/f
   sh arm.sh pause --write
   sh write-uboot-env.sh new.bin mtd4.bin
   sh write-uboot-env.sh new.bin mtd4.bin --write
   reboot
   ```

   `pause` keeps your versions and lets QTS come once more. The dry run must say `flash holds our settings, another version of
   them`, and the write must end with `FLASH VERIFIED`. For everything else see the table in step 8.
5. **QTS comes once more.** That shows that the way to QTS works with the new settings. `reboot` there: featherNAS.

**With the newer settings, a version from before them does not know how to ask for QTS.** Right after step 1 this is the version
before, which the page offers to go back to. If it runs, the button "QNAP system" only restarts featherNAS. Then pull out both disks,
or update first.

**Back to the settings before:** take the *second* bundle and put the `new.bin` of the first one beside its own, under another name.
The scripts of the first bundle cannot do this, and the second one refuses files that have been exchanged. On the PC:

```sh
cp ~/nas-bundle/new.bin ~/nas-bundle-2/first.bin
```

Then steps 3 to 5 with that bundle, and with `first.bin` instead of `new.bin` in step 4. Or `uninstall.sh`, as below, which goes all
the way back to QNAP.

If the power fails during the write, QTS starts, perhaps under another address (see step 8). Then `sh uninstall.sh mtd4.bin
new.bin --write`, and step 4 again. Your versions on the disks stay as they are.

This was tested with an imitation of the start program and of QTS. Nobody has done it on a real NAS yet.

## Back to QNAP
The original settings go back into the flash memory. QTS itself was never touched.

1. On the page of featherNAS: Settings, QNAP system, Start it. Or by SSH: `/usr/lib/feather/rescue-once; reboot`. QTS
   starts. If featherNAS does not start any more, switch the NAS off, pull out both disks and switch it on. The same if an older
   version runs and the button only restarts it, or update it first.
2. If the disks were erased in step 12, QTS runs without its volumes: its address comes from your router, or is
   169.254.100.100, and the login is QNAP's default one. Use `ssh-keygen -R $NAS` once more.
3. Copy the bundle to the NAS as in step 4, then, on the NAS:

   ```sh
   cd /tmp/f
   sh uninstall.sh mtd4.bin new.bin
   sh uninstall.sh mtd4.bin new.bin --write
   reboot
   ```

   The second one ends with `UNINSTALLED`. It also works without disks, and with a disk that is broken.
4. If the disks were erased, QTS now offers to set them up. This time that is what you want.

If you no longer have `new.bin`, `python3 boot/pc/mkenv.py make mtd4.bin new.bin` makes it again from the backup.

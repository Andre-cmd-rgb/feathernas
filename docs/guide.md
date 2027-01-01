# Using your NAS

For every day, after the [installation](install.md). Most of it happens on the page of the NAS: open `http://nas.local` in a browser, with the
name that you gave it in the place of `nas`, or `http://` and its address, for example `http://192.168.1.50`.

**Four things first:**
1. **A mirror is no backup.** It helps when a disk dies. It does not help when a file is deleted or overwritten, or when the NAS is stolen or burns.
   Keep a second copy of everything that matters somewhere else.
2. **Wait a minute** after a copy, before you delete the original or cut the power. A file from the last minute before a power cut can be missing or
   empty, although Windows showed no error.
3. **Keep the NAS out of the internet.** Open no port for it in your router. From outside your home you reach it [with Tailscale](#from-anywhere-with-tailscale).
4. **This is young.** It has run on one real NAS until now. Where this page says "not tried", only the [emulator](../tests/README.md) has seen it: a program on a PC
   that imitates the NAS.

| | |
|---|---|
| [First start](#first-start-and-owner) · [Connect](#connect) | [People and folders](#people-and-folders) · [Files in the browser](#files-in-the-browser) · [Recycle bin](#the-recycle-bin) |
| [USB sticks](#usb-sticks) · [Disks](#disks) | [Updates](#updates) · [Downloads and the VPN](#downloads-and-the-vpn) · [From anywhere](#from-anywhere-with-tailscale) · [Settings](#settings) · [Power cut](#power-cut) |
| [When something is wrong](#when-something-is-wrong) | [Lights](#the-status-light) · [Beeps](#the-beeps) · [Report a fault](#report-a-fault) · [What it cannot do](#what-it-cannot-do) |

## First start and owner
The first person who sets the NAS up is its **owner**. There is one owner, and only the owner can sign in to the page.

1. Open the page and choose a name and a password with at least 10 characters. Small letters and numbers for the name, a letter first.
2. Press the **copy button** on the front, next to the USB port, when the page asks for it. This shows that the NAS is yours. Only one device may have the
   page open.
3. The page goes on with the name of the NAS, the disks and the first folder.

**Write the password down.** If you forget it, nobody can set a new one without SSH, the login for a command line that only
[your own build](install.md#your-own-build) has.

If somebody else was faster, press the copy button five times within ten seconds. That deletes the new login, and no files. It works until the setup is
finished, and in the first hour that the NAS has run after the login was made.

## Connect
Use the name and the password that the NAS knows, not those of your PC. The page shows the address of each folder: Folders, "How to connect".

| From | How | Example |
|---|---|---|
| Windows | the address into the address bar of the Explorer | `\\nas\Photos` |
| Mac | Finder, Go, Connect to Server | `smb://nas.local/Photos` |
| Linux | the address bar of the file manager, or "Connect to Server" | `smb://nas.local/Photos` |
| iPhone, iPad | Files, the three dots, Connect to Server | `smb://nas.local` |
| Android | a file app that can open SMB | `smb://192.168.1.50` |

On a real NAS this was tried with Windows 11 only. Linux has been tested in the emulator. **Nobody has tried a Mac or a phone yet.** What a device needs is
SMB 3 with signing. Windows 8 and later have it.

| If | Then |
|---|---|
| the name is not found | take the address, `\\192.168.1.50\Photos`. The page shows it: Settings, Network |
| Windows offers your Windows account or a PIN | "More choices", then "Use a different account" |
| name or password are wrong, but you are sure | Windows remembers an old one: Control Panel, Credential Manager, Windows Credentials, remove the entry of the NAS |
| the network is gone for some seconds, or the PC is very busy | a copy waits up to half a minute and goes on. After a longer break Windows asks: "Try again" |
| an error when saving, after the PC was away | somebody else may have changed the file meanwhile. Save yours under another name |
| a second person at the same PC | Windows uses one login for each NAS at a time. Sign out of Windows first |

### Faster copies
Every copy is signed, so that nobody in your network can change files on their way. The chip that makes the signatures is the slowest part of a
copy. If you trust everybody in your network, you can do without:

1. On the page of the NAS: Settings, "Sign copies", "Only if the device asks for it".
2. Windows 11 Pro asks for it by itself since version 24H2. On each such PC that shall be faster, open the Terminal as administrator and enter
   `Set-SmbClientConfiguration -RequireSecuritySignature $false`. The page shows the line and copies it. It counts for every server that this PC
   opens, also in other networks. With `$true` instead, everything is as before.

What you gain is in the [measurements](measurements.md). What you give up counts for everybody who uses the NAS, also for a PC that still signs:
see [SECURITY.md](../SECURITY.md).

## People and folders
**Folders** has the shared folders: "Add a folder", and "Who can use it" beside a folder that you select. **People** is the list of everybody: "Add a person",
or press somebody to see the account and what this person may do in each folder. Up to 32 people and 64 shared folders.

| | Means |
|---|---|
| Can change | open, add, change and delete files |
| Can open | look at files and copy them |
| No access | cannot open the folder. **Its name can still be seen** |

- **Less counts at once** and ends the copies of that person. **More counts from the next time they connect.**
- A folder inside a shared folder can have **rules of its own**: select it, "Who can use it", "Own rules". They hold for everything in it. If a folder is closed for
  somebody, everything in it is closed too.
- **The owner can look into every folder on the page**, also into those with "No access".
- A new password for somebody: People, choose the person, "New password". Removing a person deletes no files.
- "Remove" at a shared folder deletes no files either. They stay on the disk. Add a folder with **the name that the page says when you remove it**, and they are back. It can be an older one, if the folder was renamed.

## Files in the browser
**Folders** on the page works like the Explorer, with the same keys: F2 renames, Del deletes, Enter opens. Drop files or folders on the page to upload them. "Download"
gives one file as it is, and folders as a zip. If something could not be read, or was changed meanwhile, a text at the end of the zip names it.

**Pictures, videos, texts and Markdown files open in the page**: double click, Enter, or a tap on the phone. The arrow keys, or a finger to the side, go on to the next
one in the folder, Esc closes. Click on a large picture to see it in its full size. All other files are downloaded.

- When the page says that an upload is done, the file is on the disks, also if the power fails right after that.
- An upload that is cut off leaves no half file behind.
- If a name is taken, the page asks: Skip, Replace or Keep both. "Replace" puts the old file into the recycle bin, if the folder has one.
- After "Delete" there is an "Undo" for a moment. It only brings back exactly what was deleted. If somebody has emptied the recycle bin meanwhile, it says that it is gone.
- The page only shows files, it does not change them. The NAS sends them as they are, so a large photo takes a moment.
- Your browser decides what it can show. Many films from a camera, `.mkv` files and `.heic` photos from an iPhone work only in some browsers. Then the page says so and offers
  "Download". If a film has no sound, your browser does not know its kind of sound: download it too.
- Of a very long text the page shows the first 1 MB. HTML and PDF files can only be downloaded.

## The recycle bin
What is deleted in a shared folder goes to **one recycle bin for all folders** and stays there for 30 days. It makes no difference whether that was on the page or from a PC.

- **Only the owner sees it**, on the page: Folders, "Recycle bin". In Windows there is no such folder. If somebody in the family has deleted something by mistake, the owner puts
  it back: select it, "Put back".
- The list says who has deleted it, when, and where it was. A name is missing if the NAS does not know it for certain.
- **It still needs its room.** If the disks are full, "Empty it".
- **Overwritten is not deleted.** If somebody saves a file over an older one from a PC, the older one is gone.
- Files from folders with rules of their own are not deleted after 30 days. They stay until you empty the bin.
- The 30 days only count while the NAS knows the time, so in the first 30 days after the installation nothing goes for good by itself.
- Each shared folder can be without a recycle bin: select it, "Recycle bin". Then deleted is gone.

## USB sticks
**A press of the button copies all of it:** the NAS copies a USB stick, or a memory card in a reader, and only what is new on it. It never writes to the stick, and there is no copy
in the other direction, from the NAS to a USB disk.

1. Push the stick into the port at the front. Nothing happens by itself.
2. Press the copy button next to it. The light at the port blinks while it copies.
3. **Pull the stick out only when the light has stopped.** Then look at the page Disks, which says how it went.

| You hear | Means |
|---|---|
| one short beep, and the light at the port is off | everything is on the NAS, read back and compared |
| one long beep | **not everything is safe. Do not empty the stick yet.** The page says what may be missing and why |

- **The copies are in the folder "USB copies"**, one folder for each stick: `Files` has everything as it was the last time, `Older versions` what has changed. What you delete on
  the stick stays on the NAS. At first only the owner can open "USB copies".
- **With the copy button**, or "Copy all to the NAS" on the page Disks, every file is compared completely.
- Shall every stick be copied as soon as you plug it in? Settings, "Copy a whole stick". **By itself**, a file with the same size and date as on the NAS counts as copied. That is
  faster. Press the button all the same before you empty a stick with something that you cannot replace.
- If the stick was not ejected properly on the PC, the page says so. Plug it into that PC once more, eject it there, and try again.
- **What nobody can notice:** a damaged folder on a stick with FAT or exFAT, if neither the stick nor the system finds a mistake, and a stick that gives wrong data. Look into the
  folder on the NAS before you empty the stick.
- **A part of the stick (a partition) that the NAS cannot read**, for example with BitLocker, is not copied. The page names it, and you hear the long beep. The rest is copied.
- FAT, exFAT, NTFS and ext4 can be read. Files that Windows keeps only in the cloud are not on the stick, and the page names them.

### Choose what is copied
1. Push the stick in. A moment later it is on the page Folders, below your folders, and on the page Disks. Only the owner sees it.
2. Open it. Pictures, videos and texts can be looked at right there.
3. Select files and folders, press **Copy to the NAS**, and choose the folder. You can also make a new one there. If you select nothing, everything in the open folder
   is copied.
4. The page shows how far it is. You can close it, the NAS goes on.

- If a name is taken, the page asks: leave the new file out, or keep both. A file on the NAS is never replaced.
- Every file is read back and compared. But the page does not say that you can empty the stick, because it does not know what you have left out.
- Pull the stick out only when the copy has ended. If you were too early, what is complete stays on the NAS.
- On a phone you can choose one thing at a time, with a long press, or everything in a folder.

*Tried in the emulator only, not with real sticks and the real button.*

## Disks
The page **Disks** shows both disks, how warm they are, and what to do.

| How they work | Space | If one disk dies |
|---|---|---|
| **Safe**: a mirror, both disks hold the same | one disk | you lose nothing. Put in a new one |
| **Big**: both disks as one | both disks | **everything is lost**. With a new one in its place, the page Disks offers to begin again |
| **Separate**: each disk by itself | both disks | you lose what was on it. The other one goes on, and a new one can take the place of the dead one |
| **One disk** | one disk | everything is lost, as with Big. A second disk can join later and makes it a mirror |

The choice is made at the setup. Changing it later erases everything. Once a month the NAS compares both halves of a mirror, on the first Sunday at 4:30 world time. That takes some hours, and you can use it
meanwhile.

**Never pull out a disk that is in use**, unless the page tells you which one. **Never put a disk from a QNAP next to a featherNAS disk**, not even your own old one:
[wipe it on another computer first](install.md#wipe-a-qnap-disk-on-another-computer).

### A disk has failed
The light turns red, the NAS gives one long beep, and the page Disks says which disk it is. With a mirror your files are still there, but **there is only one copy now**.

1. If you have no second copy elsewhere, make one now.
2. **Compare the end of the serial number** on the page with the label of the disk, before you pull it. Pulling out the good one by mistake is the easiest way to lose files. We do not know yet
   which place in the NAS is disk 1, so do not guess.
3. If the page has other steps, follow those: there may be files that are only on this disk. Otherwise pull out the broken disk. The NAS can stay on.
4. Push in a new one, at least as large as the other one, until it clicks. **Everything on it will be erased.**
5. On the page: "Use this disk", type `ERASE` and your password. If the power fails now, the filling begins again by itself. Copying takes hours, the page says about how many. Until it is over there is only one copy.

"Try the old disk again" is there for a disk that was only loose. If it fails a second time, replace it.

| Good to know | |
|---|---|
| the page says **"Keep disk 1"** or **"Keep both disks"** | that disk may have files that the disk in use does not have, or cannot store or read. The NAS does not take it back by itself, and the page does not erase it. The page has the steps: **copy the files first, throw nothing away** |
| the page says that a disk **is back** | first the NAS looks whether it can read everything on the other one. That can take some hours. Leave both disks in |
| the last disk takes nothing new any more | everything on it can still be read, also after a restart. Copy your files to another computer first: a new disk cannot be filled from it |
| a disk does not answer | copies can stand still for several minutes. Then the NAS goes on with the other one. **Do not unplug it** |
| a disk was pulled out by mistake | put it back. It gets what it has missed by itself, or the page says what to do |
| both disks were used alone, one after the other | the NAS never mixes them. It uses the one that was used last, and the same one at each start. If it cannot tell which one that is, the page says so. **The other one may have files of its own:** the page says how to look at them, and does not erase that disk. Copy what you need, then put a new disk in its place |
| the disks refuse to be written | every copy fails at once with "write protected", and everything can still be read. Copy your files to another computer first, then restart |
| "Has bad spots" | the disk still works. Look after your second copy and plan for a new disk |

*Failing and exchanged disks were tried in the emulator only.*

## Updates
Once a day the NAS asks GitHub whether there is a new version. **Nothing is installed without a click:** Settings, Updates, "Install". The NAS restarts, and copies that are running stop.
Files and settings stay.

- If the new version does not work, the NAS goes back to the old one by itself after about 10 minutes.
- If it works but you do not like it: Settings, "Version before", "Go back". There is one version before, not more.
- The NAS only takes versions with our signature. If it could not ask for two weeks, the page says so. "No published version was found" means that GitHub has answered, but
  there is none right now, or a router has answered in its place.
- There are corrections only for the newest version, so do not stay behind.

## Downloads and the VPN
The NAS can load torrents by itself, also when your PC is off. **It is off until you switch it on**, on the page Downloads.

You choose once how torrents go out:

| | Through a VPN | Through your normal network |
|---|---|---|
| Others who load the same thing see | an address of the VPN | **the internet address of your home** |
| Your internet provider sees | that you use a VPN, when, and how much | that you use torrents |
| If the VPN is not there | torrents wait. They never take the other way by themselves | |
| You need | a WireGuard file of your VPN provider | nothing |

A VPN is a tunnel to a company that passes your traffic on under its own address. featherNAS has none: you need your own, for example from Mullvad, who have nothing to do with us.

1. Downloads, "Set it up", "Through your VPN".
2. On the page of your provider, make a **WireGuard** file for **Linux** and download it. The page has the steps for Mullvad. Use this file only for the NAS.
3. Drop the file on the page Downloads, then "Switch on".
4. "Add": a magnet link or a .torrent file, and the folder where it goes. The files appear there when they are complete.

**What goes through the VPN:** torrents, and the question which address others see. Nothing else. **What never does:** shared folders, the page, updates, the clock, the question for the address of the VPN server
if your file has only its name, and what the browser on your PC does. The web page on which you found the torrent has seen you.

**What a VPN does not hide:** the provider of the VPN knows your address and could see where you go. A tracker with a login knows you by it. Nobody is "untraceable".

- With less than 5 GB of free space, nothing more is loaded until there is room.
- "Pause" and "Go on" are beside each download. "Switch off" stops all of them, and the list stays.

**What the page says about the way out**

| The page says | Means |
|---|---|
| Private: others see an address in ..., or Connected through the VPN | torrents go through the VPN |
| Connecting to the VPN | nothing goes out yet. This takes some seconds |
| Paused: the VPN is not connected | nothing goes out. It goes on by itself when the VPN is back |
| There is no file for the VPN | nothing goes out. Drop the file of your provider on the page |
| The NAS does not know the right time yet | nothing goes out. The VPN needs it, and it usually comes from the internet within a minute |
| **Without VPN: others see the address of your home** | you have chosen this way. "Change" goes back to the VPN |

"Go without VPN" and "Use the VPN" ask first, and everything stops before the way changes. Each way has a list of its own: what you have added with the VPN never goes out
without it.

**When sharing ends.** While something is loaded, and after that, other people get parts of it from you. "Share afterwards" is for all downloads:

| Choice | Ends |
|---|---|
| Until as much is given back | when others have got as much as you have loaded, after 3 days at the latest. This is the standard |
| Longer | the same, after 30 days at the latest |
| Not at all | as soon as it is complete |

**Removing one.** The NAS always asks first:

| It is | What happens |
|---|---|
| ready | it goes off the list and is no longer shared. **Your files stay**, unless you switch on "Its files as well". Then they go to the recycle bin, together with what you have put into that folder yourself |
| not ready | what is loaded already is gone **for good**, not in the recycle bin |
| ready, but its files were moved, renamed or deleted | the NAS may have the last complete copy, and says so. Only "Remove anyway" deletes it. Look into your folder first |

"Delete the second copy" is there if the NAS keeps a copy of its own because you have moved or renamed files. It only takes space, if your folder has all that you want.

- A file can be dangerous, wherever it comes from. And you answer for what you load: the law of your country holds here too.
- "Forget the file" takes the VPN file off the NAS. Torrents wait then. Remove the device at your provider as well.

*New, and tried in the emulator only. How much it slows down copies on a real NAS nobody has measured yet.*

## From anywhere, with Tailscale
Tailscale joins your devices to a small private network of their own, wherever they are. If the NAS is in it, you reach the page and your folders from
outside as if you were at home, and no port of your router is open for it. **It is off until you switch it on.**

*Tailscale is a service of Tailscale Inc.; featherNAS is not made or endorsed by them.* You need an account there, and their app on each device that you
take with you.

### Switch it on
Do this at home.
1. Settings, Network, "Tailscale", then "Switch on". The NAS loads the program for it, once.
2. "Open the link and sign in" with your account at Tailscale. Or copy the link and open it on your phone. **Give it to nobody:** whoever opens it first can
   take the NAS into their own network.
3. If the page says "Allow the NAS in your network", somebody has to do that in the admin console of Tailscale, at "Machines".
4. The page says "Connected" and shows the addresses. Put the app of [Tailscale](https://tailscale.com/download) on your phone and your PC, and sign in there with the
   same account.

### Use it
The app has to be switched on. The window "Tailscale" shows your own addresses and copies them. They look like this:

| On | How | Example |
|---|---|---|
| every device | the page, in the browser | `http://100.101.102.103` |
| Windows | the address into the address bar of the Explorer | `\\100.101.102.103\Photos` |
| Mac | Finder, Go, Connect to Server | `smb://100.101.102.103/Photos` |
| iPhone, iPad | Files, the three dots, Connect to Server | `smb://100.101.102.103` |
| Android | a file app that can open SMB | `smb://100.101.102.103` |

- Name and password are the same as at home.
- These addresses also work at home, as long as the app is on. At home the [usual ones](#connect) are the shorter way.
- Instead of the number there is also a name, such as `nas.tail1234.ts.net`, if your Tailscale network has "MagicDNS" switched on.
- It can never be faster than what the internet at your home sends, which is often much less than what it receives.
- The first setup and a change of the address of the NAS only work at home.

### What goes through it, and what does not
- **Only the page and the shared folders**, and SSH if [your own build](install.md#your-own-build) has a key. The other devices in your home cannot be reached through the NAS, and it is no way
  into the internet either.
- The NAS opens no connection to your other devices. Updates and torrents go the same way as before.
- **Who is in your Tailscale network can open the sign-in of the NAS**, if you have set no other rules there. Without a name and a password of the NAS it ends there.
- **Tailscale's server sees** which devices you have, their names and addresses, also the internet address of your home, and when they are connected. **It never sees your files.** If two devices
  find no direct way to each other, a server of Tailscale passes the data on. They are encrypted, and it cannot read them.

More: [SECURITY.md](../SECURITY.md#known-limits).

### The key ends
At Tailscale, a device has to sign in again after some time, usually after 180 days. **If you miss that, nobody reaches the NAS from outside**, until somebody does it at home. The
page warns 14 days before, so look at it now and then.

- Settings, Network, "Tailscale", "Renew", and open the link. That works from outside too, as long as the key has not ended.
- Or never again: in the admin console of Tailscale, at "Machines", the menu beside the NAS, "Disable key expiry". [More at Tailscale](https://tailscale.com/kb/1028/key-expiry).

### Switch it off, or leave
| | What happens |
|---|---|
| "Switch off" | nobody reaches the NAS from outside any more. When you switch it on again, it is the same device, and nobody has to sign in |
| "Sign out" | the NAS leaves your Tailscale network, forgets its key and switches Tailscale off. If the server did not answer meanwhile, remove the NAS from the list of your devices at Tailscale yourself |

If you do that from outside, you cut off your own way. Only at home can you switch it on again.

### If you do not reach it from outside
Look at home first, or ask somebody there, what the window "Tailscale" says.

| | |
|---|---|
| the app | is it switched on, and signed in to the same account? Does its list have the NAS? |
| "Connected", but this device does not reach it | try another network: some in hotels and companies let nothing like this through |
| "The key has ended" | [sign in again](#the-key-ends), at home |
| "Tailscale is waiting" | the disks, the clock or the internet are not ready. It goes on by itself |
| "Tailscale does not work" | the page says why. Addresses from 100.64.0.0 to 100.127.255.255 belong to Tailscale: if your router gives one of those to the NAS, it cannot be used |
| the list of Tailscale says that the NAS is offline | the power or the internet at home may be gone, and nobody can change that from outside |

### Your own server
Instead of the one of Tailscale, a server with [Headscale](https://headscale.net) that you run yourself can bring your devices together. Only over SSH, and while Tailscale is off:

```sh
ssh root@192.168.1.50 /usr/lib/feather/feather-ctl tailscale server https://headscale.example.org
ssh root@192.168.1.50 /usr/lib/feather/feather-ctl tailscale server -       # the one of Tailscale again
```

Then go on as above: the link leads to your server. It has to be `https`, or `http` if it is in your home. With another server the NAS is a new device. Nobody has tried it with a real
Headscale yet.

*All of this is new. It has not run on a real NAS yet, and nobody has measured how fast copies are this way.*

## Settings
| | |
|---|---|
| Password | your own, for the page and for the folders |
| Copy a whole stick | with the button on the front, or also as soon as it is plugged in |
| Colours | the look of the page, on all devices |
| Name of the NAS | afterwards the page and the folders are at a new address, and copies that are running stop |
| Address | automatic is right for most homes. **After a change, open the new address within two minutes**, or the NAS goes back to the old one |
| Tailscale | [reach the NAS from anywhere](#from-anywhere-with-tailscale) |
| Power | "Restart", "Shut down". The power button on the front shuts down as well. Wait until the lights are out before you unplug it |
| QNAP system | only until the [last step of the installation](install.md#14-into-the-flash-memory): starts the old system once, for repairs. [Read this first](install.md#two-ways-to-lose-everything), and set nothing up there |

**The clock** sets itself from the internet, there is nothing to choose. The page shows the time of your device. In the messages of the NAS itself it is world time (UTC).

**If the settings are lost**, the page says so. Your files are still on the disks. Make a login as on the first day, then "Keep my files". People and shared folders have to be made
again, with the same names of the folders. Erasing disks that have files of a featherNAS needs the words `ERASE MY FILES`. If the NAS asks for them, look twice.

## Power cut
The NAS starts again by itself when the power is back. If it does not, press the power button. Files that were there stay, and the page says that the power was gone.

- **What was copied in the last minute before the cut can be missing or empty**, although Windows showed no error. A PC hears "done" as soon as a file is in the memory of the NAS.
  Copy those files again.
- What the page itself has called done is safe.
- With a mirror, the NAS makes both disks equal again by itself, and you can use it meanwhile.

## When something is wrong
Look at the page first. It says in plain words what has happened and what to do.

**If a page of QNAP appears, set nothing up there**, that erases the disks. Unplug the NAS and plug it in again.
It can only appear until the last step of the installation. [More](install.md#two-ways-to-lose-everything).

### The status light
| Light | Means |
|---|---|
| green | everything is fine |
| blinks green fast | the NAS is starting |
| blinks green slowly | first start: it waits for the owner and the copy button |
| red | there is a message on the page. If you cannot open the page, the NAS may not have come up properly |
| blinks red slowly | one disk is missing from the mirror |
| blinks red and green in turn, slowly | a new disk is being filled. Until then there is only one copy |
| blinks red fast | the fan does not turn. Shut the NAS down and look at it |

### The beeps
| Beep | Means |
|---|---|
| one short | the NAS is ready, a button was noticed, or everything from a USB stick is on the NAS |
| one long | there is a new message on the page, a disk is missing, the fan does not turn, or a USB stick was not copied completely: do not empty it yet |

*This is what the program tells the board to do. Nobody has checked each of them on a real NAS yet.*

### It does not answer
| | |
|---|---|
| the page does not open | take the address instead of the name. The list of devices in your router has it |
| the light is green, but nothing answers | look at the network cable and the router |
| everything stands still | wait 10 minutes: a disk may be dying. Only then restart it |
| it does not start any more | [If an installed NAS no longer starts](install.md#if-an-installed-nas-no-longer-starts) |

### Report a fault
[Open an issue](https://github.com/Andre-cmd-rgb/feathernas/issues) with the version (Settings), what you did, what happened, and the sentence that the page shows.
**Issues are public.** Take out names, addresses and serial numbers.

The log of the NAS is only for those who can log in by SSH. It is gone after a restart, so take it before:

```sh
ssh root@192.168.1.50 /bin/dmesg > nas-log.txt
```

**Read it before you send it.** Names of people, folders and files, addresses and serial numbers can be in it: replace them. Never send copies of the
flash memory (`mtd*.bin`), your settings or passwords. A hole in the security does not belong in an issue: [SECURITY.md](../SECURITY.md).

## What it cannot do
- be reached from outside your home without [Tailscale](#from-anywhere-with-tailscale), and it should not be
- keep the page or the disks secret: neither is encrypted. Somebody in your network who listens can read the password when you sign in, and whoever has a disk can read it
- send a message by e-mail or to your phone. Look at the light and at the page now and then
- copy your files to a backup disk by itself. Do that from a PC
- play films on a TV, change them for a browser that does not know their format, make small previews of a whole folder, run apps
- change the name of a person, or let anybody but the owner sign in to the page
- get back a file that was overwritten

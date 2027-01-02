# Changelog

What people who use or build featherNAS notice. The newest release is at the top. The files are on the
[releases page](https://github.com/Andre-cmd-rgb/feathernas/releases).

## v1.2.0
Reach the NAS from anywhere, and many corrections. An update takes it in with a click, and the settings and files stay. v1.1.0 was never published, so what stands
there is new as well.

- **Reach the NAS from anywhere, with [Tailscale](docs/guide.md#from-anywhere-with-tailscale):** the page and your folders, without an open port in your router. Settings, Network, "Tailscale",
  "Switch on", and sign in once. It is off until then, and nothing of it is loaded before. You need an account at Tailscale, which is another company and not ours. Not tried on a real NAS yet.
- **A long upload goes on when you look at another tab.** If one file took more than an hour, the page was signed out meanwhile, and the files after it were not uploaded.
- **A zip of a large folder arrives.** It broke off without a word if the page may not open a folder in it, if a file in it was being written, or with some
  200,000 files and more. Now it is complete, and a text in it names what is missing or was changed meanwhile.
- **"Try again" after an Undo that lost the connection** works. The page said "It is too late to undo this", although the Undo was still running, or everything
  was back already.
- **What you delete while a long list is still loading stays away.** It was deleted, but came back in the list.
- **The page says why a fifth download at once does not begin.** The browser only showed a failed file with a number as its name.
- **Small files that you download quickly one after another all arrive.** While the NAS had other work to do, it could take the last ones for still running and refuse the next.
- **The page opens by the name of the NAS while it starts**, and says that it starts. Before, this only worked with its address.
- **Signing in also works while very many devices ask for the page at once.**
- **The button on the front answers within seconds,** whatever else is waiting for the NAS.
- **A new shared folder is still there after a power cut** right behind it. Its name could be in the list, but not the folder on the disk.
- **The list of deleted things opens** also with a very deep folder in the recycle bin.
- **Opening disks with damaged files takes as long as the repair needs.** After ten minutes the page said that it had failed, and the files stayed
  closed, although the repair went on. "Try again" for a disk says meanwhile that the NAS is busy, and holds up nothing else.
- **Nothing stays behind under a hidden name** if "Replace" is interrupted, by somebody else or by a power cut. Such a file is beside the other one,
  with a number behind its name.
- **A download without a name of its own arrives complete.** Some torrents name only their files. Just one of these came into your folder, the page said
  "ready", and the others were deleted. Now all of them come, in a folder that is called by the number of the torrent.
- **One download no longer stops the page for all others.** If a tracker answered with letters of another country, all downloads were shown as waiting, and
  finished ones did not get into their folder.
- **Large downloads get to the other disk.** With two separate disks, the page gave up on a file of many gigabytes while it was still being copied, and copied it
  again and again.
- **An answer of the program of the downloads has about a minute.** So the page does not wait longer, also if that is very slow.
- **Downloads can be switched off and on as often as you like.** After some times the page said that their program ends again and again, and waited for
  15 minutes.
- **The NAS says so if it cannot store that the key of your VPN is gone, or a new one.** The old one would be there again after a restart.
- **A torrent with more than 50 folders in each other is refused at once.** It was loaded, never got into your folder, and kept the disks busy for ever.
- **A new disk can start the NAS alone, also if the old one has a bad spot.** One sector that could not be read, even an unused one behind
  the system, was enough to leave the new disk without a system, and only the log said so. Now it gets everything that can be read. If that is not
  enough to start, the page says it, and the NAS tries again at each start.
- **A new disk stays in the mirror also if the other one is slow.** If that one needed very long when the new one was put in, the next restart could leave the new
  one out, although everything was on it, and the page asked for another new disk.
- **The way back to QNAP's system stays when disks are replaced,** once featherNAS is in the flash memory. A new disk now gets the saved flash memory from the
  other one. Until now it was gone after the second new disk.
- **The way back never writes the flash memory of another NAS.** A disk from another NAS can bring the saved one of that NAS. `flash-ctl install` says so
  before it replaces that one, and how to keep it.
- **The repair in the flash memory also works after the settings were lost or forgotten.** `flash-ctl install` began the installation once more then.
- `flash-ctl` refuses a build of your own if its name does not fit into the flash memory, and a new build with such a name stops at once.
- After an update that did not start, the page also says that it may have been a power cut.
- **A program that moves a part of a large file to another place in the same file gets the right content.** If the NAS did this copy by itself, and the old and the
  new place overlapped, some parts of the new place were wrong. Copies from one file to another, as the Explorer makes them, did not have this.
- **A USB stick with some kinds of damage no longer stops all copies from sticks** until the next restart.
- **An encrypted connection stays when somebody else uses the same file.** Some PCs ended it then.
- **Copying a file on the NAS says so if the disk is full.** When the NAS makes such a copy by itself, it could say "done" although the end of the file was missing.
- **"Keep my files" says how the old folders come back.** If the settings are gone, the NAS does not know any more which folders were shared. The setup said
  "Make your first folder", as if nothing were there. Now it asks for the names that they had.
- **The page says what to do when the fan does not turn,** and the drawing of the NAS shows the red light that the real one has. It only said "The fan does not answer", in yellow.
- **More messages say what to do next:** when file sharing does not run, when the settings cannot be stored, and when the firewall or the new version has a problem.
- **"Install" and "Go back" say that copies which are running will stop,** as "Restart" does.
- **No cut words in the buttons of a window on a phone,** for example "Go back and restart".
- **The setup says that a setup code is only for those who can log in by SSH.** A published version has no such login: there it is the button on the front.
- **Two separate disks no longer need each other.** If the first one was missing or dead, nobody could open the folders on the second one either. Now the folders on the disk
  that works stay open, the page says which disk is missing and which folders were on it, and a new disk can take its place. Only the new one is erased.
- **After a dead disk of "Big", or of a NAS with one disk, the page Disks offers to begin again** with the disks that are in the NAS. Before, nothing did. The shared
  folders come back empty, for the same people. So does a folder that was on one of two separate disks.
- **An old disk that was replaced can be looked at again.** Put in alone, the page Disks offers to open its files, and its shared folders work at once. Nothing on it is changed before.
- **The page Disks shows the steps also when a disk is there but damaged.** One of two separate disks that could not be opened looked healthy there, and only Home had the message.
- **"Looking for disks" ends.** With a dead disk in the NAS, the page could go on saying it until something was plugged in or out.
- **A message about an old disk beeps once.** "This disk has settings and files of its own" and two others beeped again after each change on the page.
- **The guide has a way for a NAS without any disk of its own left,** while QTS is still in its flash memory: "New disks, and nothing on them". Nobody has tried it on a real NAS yet.
- **The guide gets the newest published version by itself,** and a try that did not work is not in the way of the next one. It named a version that was not published.

## v1.1.0
Faster copies, and USB sticks on the page. An update takes it in with a click, and the settings and files stay.

- **A USB stick that you plug in is not copied by itself any more.** Press the button on the front, and all of it is copied as before. If you want the
  old way, choose it in the Settings, "Copy a whole stick". If you have chosen something there already, that stays.
- **See on the page what is on a USB stick, and copy what you want to where you want.** A stick is beside your folders as soon as it is plugged in. Open it, look at pictures
  and texts, select files and folders, and choose the folder on the NAS. Nothing on the NAS is ever replaced, and only the owner sees the stick.
- **Faster copies.** Less work for the processor, more memory kept free for the network, and fewer interruptions. The numbers are in the
  [measurements](docs/measurements.md).
- **Sign copies, or not:** Settings, "Sign copies". Signatures stay on. Whoever switches them off gets much faster copies, and gives up that nobody in
  the network can change files on their way. The page says what else a PC with Windows 11 needs. [More](docs/guide.md#faster-copies).

## v1.0.0
The first version that is published. The number says that everything which a simple file server needs is there. It does not say that it
is proven: it has run on **one** NAS, since 24 December 2026. Keep a second copy of your files somewhere else.

**Not proven yet**
- Nobody has installed a published version by the guide, and nobody has tried it on a second NAS.
- Downloads and the VPN have only run in the emulator, with a made-up provider, not on a real NAS and not with a real provider.
- Weeks of normal use, copies from many computers at once, and real disks that die or are replaced. All of that has only been seen in the
  emulator.
- The copy button with USB sticks, the control of the fan, and the sleep of real disks: the same.

**Good to know**
- Wait a minute after a copy before you delete the original or cut the power. A file from the last minute before a power cut can be missing or empty, although
  Windows showed no error.
- If a disk does not answer any more, copies can stand still for some minutes. Do not unplug the NAS then.
- A mirror is no backup, and the NAS does not belong on the internet: open no port for it in your router.
- How to use it every day: the [guide](docs/guide.md).

**Not in it**
- Encryption for the web page, a way in from outside your home, messages by e-mail or on the phone, copies to a backup disk, IPv6, apps.
- An installer to click. It takes a Linux window and an hour and a half, and it erases the disks.
- A new password for somebody who has forgotten the login of the page, and a way to begin from nothing, without SSH.

**What is new** since v0.7 below, sorted by what you notice.

### Files, folders and people
- **The files in the browser:** the page Folders is a list like in the Windows Explorer, with the same keys. Look, upload by dropping,
  download files or whole folders as a zip, rename, delete, and take it back with Undo.
- **Pictures, videos and texts open in the page:** a double click shows the file, and the arrows go to the next one in the folder. Large pictures can be
  zoomed, videos can be started anywhere in them, and Markdown is shown with its headings, lists and tables. The NAS sends the files as they are. So
  a video plays if your browser knows its kind, and there are no small pictures of a whole folder.
- **One recycle bin** for all shared folders, on the page beside the folders: what was deleted, from where, when, by whom, and how large it is. Put
  things back where they were, delete them for good, or empty it. In Windows there is no folder "Recycle bin" any more. What is in there now stays and is in
  the new list. Nothing else can get the name "Recycle bin" beside it. What
  was deleted before this version, or by an older one, waits its 30 days from the first night on. If you have set up a shared folder by
  hand outside of the data disks, nothing changes there: its recycle bin is a folder in Windows.
- **The recycle bins wait for a clock that can be trusted.** Files go after 30 days, but only once the clock has run evenly for 30 days.
  So nothing is deleted in the first 30 days after this update, or after the clock was set. With an empty battery in the NAS, files stay
  until updates come: what was deleted more than 30 days before the installed version was built then goes. After a clock
  that was behind, updates do not shorten the 30 days.
- **Rules for single folders:** any folder in a shared folder can have its own list of who can change it, who can open it, and for whom it
  is closed. They hold in Windows as well as on the page, and at once. If you go back to an older version, these folders are closed for
  everybody until you update again. Programs on a PC cannot make hard links in shared folders any more.
- **Removing a person no longer breaks off the copies of the others.** Only the connections of that person end. The same happens now to
  whoever gets a new password or can do less in a folder: until now they could go on until they connected again.
- Somebody who is removed on the page People is out at once, also with folders that are still open on their PC.
- Nobody with the right password is refused any more in the moment in which an account or a shared folder is changed.
- **Names with a capital letter** work over the network as well: `Anna` is `anna`, as on the page. Phones begin a name that way by themselves.
- **Safer files:** what the page calls done is still there after a power cut in the same second, and half an upload never has the name
  of a whole file. Files whose names only differ in capitals no longer replace each other in one upload. On a disk that is full to
  the last byte, single files can be deleted on the page.
- **Without a recycle bin, only the version is replaced that you were asked about.** If somebody saves a newer one while your files are
  still on their way, it stays, and the page asks you again.
- **An upload only goes into the folder that it was meant for.** If somebody renames or moves that folder while a large file is on its way, or
  closes it for you, the file is not stored, and the page says why. It went into another folder if that had got the old name.
- **Many wrong passwords** for the shared folders: the page tells you, with the name that was tried. Guesses with names that
  do not exist are not counted.
- **A right password is not called wrong any more when the disks are busy.** The login waits up to eight seconds, and after that the PC hears that the
  NAS cannot do it now.
- **A file that others may only read stays so** when two PCs wait for the same one. Both could get it, although neither of them shared it.
- **Links in the recycle bin** go after 30 days, too. Until now they stayed for ever, and the folder around them.
- **A USB stick is copied as soon as it is plugged in**, and only what is new on it. Each stick has one folder in "USB copies". What was changed or
  deleted on the stick is kept, and every file is read back and compared. The page only says that all is well if nothing speaks against it. Otherwise it says what
  may be missing, and not to empty the stick yet: a bad spot, a stick that was not removed safely, pulled out too early. Only the owner can open the
  copies until they are given to others. In the Settings: by itself, or only with the button on the front. The button compares every file completely.
  Older copies, in folders with a date, stay as they are.
- **A damaged USB stick stays as it is.** On a stick with FAT, a folder that could not be read was lost for good when the NAS had looked at it, although
  the stick was only to be read.
- The folder "USB copies" is still shared after a restart, and one file that cannot be read no longer looks as if nothing was copied.

### Downloads (torrents)
- **The NAS loads by itself,** also when the PC is off. A magnet link or a .torrent file on the page, a folder for each one, and
  the files appear there when they are complete. It is off until you switch it on, and loads its own signed part then.
- **What was loaded only goes when you have all of it.** At the end of the sharing the NAS deletes what it keeps itself. It keeps it if files in your folder
  were moved, renamed, changed or deleted, and asks you.
- **A download that was interrupted on its way into its folder** begins that way again. If somebody has put files into the hidden rest of it, they stay, in a
  folder called "Left from a download".
- **Only through a VPN, if you want:** drop the WireGuard file of your provider, for example Mullvad, on the page. The torrent program
  then lives in a network in which there is nothing but the tunnel. If the VPN is down, it waits and reaches nobody. File sharing never goes
  through the tunnel. Without a VPN it works as well, after a clear question: then everybody who loads the same thing sees the address of
  your home. What a VPN does not hide: [docs/vpn.md](docs/vpn.md#what-it-does-not-hide).

### The page
- **A new look for the page**, with smaller parts and more to see: Sunset or Midnight, both light and dark. The NAS stands in front of
  hills, with the sun or the moon behind them. The setup asks for it, and it can be changed in the Settings at any time, for all devices at once.
- **The page has a font of its own**, Geist. It comes from the NAS, never from the internet.
- **Every page fills the window**, also on a large monitor: one quiet surface with lines instead of boxes. Folders is a list as in the
  Explorer, and Home has the same list.
- **New pages People, Disks and Settings.** People is a list of people, and each of them has the folders that they may open or change. A choice counts at once and can be
  taken back for some seconds. Disks says what to do with a disk that is missing, new or broken, and how warm each disk was. The Settings are one list.
- **The graphs are never empty again.** The NAS writes the numbers down by itself, all the time and in memory only. A switch shows the
  last 10 minutes or 24 hours, also right after the page was opened. Processor, memory and temperature are rings, and a press on one
  opens its curve.
- **Easier on small tablets and phones:** names of files have room, and the question before deleting shows the whole names.
- A NAS without power is noticed within 15 seconds. The page also comes back by itself on a phone that slept during a restart, goes on
  after signing in again in another tab, and says which file an upload has stopped at.
- The page only speaks up when there is something to say. No "Everything is fine" any more.
- **Notes on the page** about things that are over: why the NAS has restarted by itself (crash, stopped working, no power), and what
  was started again. They come without the red light. A few stay until you have read them.
- The page also works while the clock of the NAS is wrong by many years. After January 2038 it ended at every request.
- Changes do not take longer and longer with many people and folders.
- If the NAS is busy and cannot do something right now, it says with what.

### Disks
- **Nothing is lost quietly.** If the last working disk no longer takes what the NAS writes, every copy fails at once and Windows says so.
  Red light, one long beep, and after the restart the page says from when on files may be missing.
- **A disk that has stopped working** stays out until you decide, also after a restart. The page names it and offers to try it again or
  to replace it. An open page shows it by itself. If the good disk is pulled out by mistake, the NAS asks for it instead of going on with the old files of the other one.
- **A disk that does not answer**, or far too slowly, no longer keeps the NAS from starting. It goes on with the other one and says so.
- The monthly comparison of the two disks puts small differences right by itself. The red light comes only if there are new ones right after.
- Restart and Shut down also work while a disk does not answer, and files that are still on their way to the disks get the time they need.
- **The settings are on both disks, or the page says so.** If one has not stored the last change, there is a message, and the NAS tries again. The same if
  they have become too large. What the NAS notes by itself while a disk is away never counts more than a change of yours on that disk.
- If the NAS was started with a disk of another featherNAS and your own disk is put in later, your settings stay as they are.
- If a disk is exchanged while the NAS writes a copy of its system, the new disk gets nothing of it. Before, files on it could be damaged.
- **A new disk can always start the NAS alone.** It gets a copy of the system in the first seconds. If the NAS was restarted or lost its power just
  then, it never got the rest. Now the next start makes up for it.
- **Which disk to pull out:** the messages of the NAS and the page could mean different disks with "Disk 1" and "Disk 2". Now both use the
  same setting, and whenever somebody has to touch a disk, the end of its serial number is there as well, as it is printed on the label.
- **If the last disk does not take anything new any more,** everything on it can still be read and copied off, also after a restart.
  If the disk works again after the restart, so does everything else. The message says which disk it is, also with two separate ones.
- **A dying disk** that refuses whole files no longer makes all copies stand still for minutes. The NAS goes on with the other one. A single bad
  spot can still take a while.
- **No repair over places that cannot be read.** If only one disk was in use and could not be read at an important place, the check at the start
  could delete files that were still on it. Now everything is opened for reading only, and the page says what to do.
- **After a power cut** the two disks of a mirror could hold different content at the place that was just being written, if one of them was missing
  at the next start or was just being filled. Now it is copied again.
- **A file that only the other disk has stays readable.** If a disk could not store or read a place, and the other one came back after it was loose
  or missing, the good content could be lost on both. Now the NAS looks first, leaves such a disk as it is, and the page says step by step what to do.
- **A power cut just when "Replace" begins** could damage the files on the good disk: the empty one was taken for a complete copy. It was a matter of
  a moment, and nobody has reported it. Now the filling begins again by itself.
- **Swapping disks while Replace or Set up works** is safe: they never write to a disk that came later under the same name. And a disk that could not
  be read in the first seconds after it was put in is tried again, and named on the page if it stays out.
- **Replace also works when the disk in use has a spot that it could not store.** Until now each new disk was refused then
  ("cannot be added"). Only that spot stays empty on the new disk, and the page says so.
- **A disk that was loose for a moment while nothing was written** is used again by itself. Until now the page said that all is well, with only one disk in use.
- **The newest files are in use, not the disk that was used more often,** when the two disks of a mirror were used without each other. It is the same one at
  each start. The other one can only be erased from the page if everything on it is certainly on the disk in use as well.
- **The NAS looks for its settings on both disks**, and the newest win. If they are lost, it says so, and that your files are still there. It
  no longer looks like a new NAS that offers to erase the disks: that needs the words ERASE MY FILES then.
- `settings forget` over SSH is a clean start: no login, people, folders or keys after the next restart. The files on the disks stay.
- If the two disks have different settings because each was used alone, the last change wins, and the page says so.
- **Disks with files that are not in use** are never called free. The page says that they have files, and erasing them needs the words ERASE MY
  FILES, at any time. The same for a disk that cannot be read at an important place.
- Two separate disks are opened together again after lost settings, or one after the other if the second one comes later. Each says which one it
  belongs to, so a disk of another pair is never opened with them.
- A disk that was only tried out in the NAS no longer takes over the settings of a disk with your files. If you open the files of such a disk, a note
  names its people.
- A disk that cannot be read at the place of its settings is not written, and the page says so.
- A disk that once had stopped working, and has been used alone or copied to a new disk since, is no longer left out when an old disk from the
  shelf comes back. The disk with the newer files stays in use, and cannot be erased by mistake.

### Installation, start and updates
- A published image can do a first installation: open the page and press the button on the front within 15 minutes. SSH is no
  longer needed for it.
- An [installation guide](docs/install.md), from the backup of the flash memory to the first file in a shared folder, also for a Windows PC,
  and for a NAS that has had featherNAS before.
- **The setup finds mistakes earlier:** a name that is reserved, or a password that is too long, is refused before you walk to the NAS. A
  long password was cut off after 64 characters without a word. People who were added before a mistake in the name of the folder stay in the
  list, and whoever is second at the setup is asked to sign in.
- If another device got the first login during the setup, press the copy button five times quickly. The login is deleted, and you
  can choose yours. Accounts, access to the folders and the settings are then as they were before that login. No file is touched.
- **QNAP's system no longer comes by itself** after crashes or power cuts, once featherNAS has worked on the NAS. It comes when you ask
  for it, when you pull out both disks, or when the start program cannot read a disk because it is dying. A NAS that was installed with a test version before v1.0.0 keeps the old order until you change it, see
  [Newer settings for an installed NAS](docs/install.md#newer-settings-for-an-installed-nas). A minute after the first confirmation the NAS
  also stores a second copy of its system.
- The second copy of the system on the disks is now also made if the disks are set up right after the first start was confirmed.
- The start program in the flash memory (U-Boot) can no longer be written while featherNAS runs, not even by a wrong command.
- Updates have a name, such as v1.0.0. The page shows it with the day it was built.
- The page warns if the NAS has not been able to look for updates for two weeks.
- If the NAS gets an answer about updates but finds no published version, the page says that, and not that the NAS needs internet.
- File sharing, the page and the list of files are started again when they hang.
- **The system can live in the flash memory, twice**, so that the NAS starts without a disk and a disk that hangs cannot stop the start. Not for
  use yet: no real NAS has done it. `flash-ctl check` only reads and says what is missing. [More](boot/docs/stage2-flash.md)

### Network and clock
- If the cable was loose for a moment, the NAS keeps its address and copies go on, also while the router is off, after the router was
  restarted, or if there are two routers. Plugged straight into a PC, it also stays there.
- Taken from a router straight to a PC, the NAS is found by its name there too.
- With a fixed address, or while the router was off, the NAS gave itself one new name after the other (`feathernas-2`, `-3`, ...) for Macs
  and other devices that look for `feathernas.local`. It keeps its name now.
- If another device has the fixed address of the NAS as well, the page says so.
- A router that gives an impossible address no longer makes the NAS unreachable.
- The clock is right within about a minute after the internet is there, also if that takes long.

### Speed and the file server
- **Every file transfer is signed now.** Windows 11 did that already, older clients that did not are slower than before.
- **The file server** has twelve corrections from newer Linux. It is steadier when many connect at once: a connection without a login
  ends after 20 seconds, or earlier if somebody else needs the place. A PC that takes back many lock requests, as Office does, keeps
  its connection. There are no guest logins at all any more, also not by the name `nobody`.
- Copies to the NAS lose far fewer network packets at their beginning.
- The log of the NAS keeps what matters: without a router, the search for one no longer pushes everything else out within an hour.
- **A copy goes on after a short break**, for example when the wireless was gone for some seconds or the PC was busy. The NAS waits up to
  half a minute now. Until now it could give up after 5 seconds.
- **Two people and one file:** if a PC had a file open, was away for more than half a minute and somebody else changed the file meanwhile,
  that PC can no longer write over it. It gets an error.
- If a third PC only looked at a file that two others were working on, the two could mix up their versions. Now each is asked first.

### For people who build it
- One command each to check, build and test: `make check`, `make image`, `make test`.
- The kernel scripts build in `~/.cache/feathernas`, like everything else.

## v0.7, not published
The first version that ran on a real NAS, for the QNAP TS-219P+ only. The [README](README.md#what-works) says what has run
there and what only in the emulator.

- **Start** from a small area on the disks. QNAP's system stays in the flash memory as the way back. Every start has one try,
  a watchdog, and somewhere to go if it fails.
- **Setup in the browser**, with the button on the front as proof that the NAS is yours: login, name, disks as a mirror, as one
  large area or separate, and the first folder.
- **Shared folders** over SMB3 for Windows, Mac, Linux and phones, with a list of people for each folder. Transfers can be
  signed with the chip's crypto engine.
- **Updates** of the whole system, signed, only after a click, and undone if the new version does not work.
- **Disks:** a mirror that survives a missing disk and a power cut, a monthly comparison, sleep after 20 minutes, a warning when a
  disk gets worse. A disk from another featherNAS is not touched without a question.
- **Recycle bin**, copy button for USB sticks, fan and lights.
- 49 patches for Linux 6.18.71: fixes for the file server that Windows 11 needs, faster copies, signing, the recycle bin.

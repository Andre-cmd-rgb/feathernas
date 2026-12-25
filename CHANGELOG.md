# Changelog

What people who use or build featherNAS notice. The newest release is at the top. The files are on the
[releases page](https://github.com/Andre-cmd-rgb/feathernas/releases).

## Next
- **The files in the browser:** the page Folders is a list like in the Windows Explorer, with the same keys. Look, upload by dropping,
  download files or whole folders as a zip, rename, delete, and take it back with Undo.
- **A new look for the page**, with smaller parts and more to see: Sunset or Midnight, both light and dark. The setup asks for it, and it
  can be changed in the Settings at any time, for all devices at once.
- **Every page fills the window**, also on a large monitor: one quiet surface with lines instead of boxes. Folders is a list as in the
  Explorer, and Home has the same list.
- The page only speaks up when there is something to say. No "Everything is fine" any more.
- **Easier on small tablets and phones:** names of files have room, the question before deleting shows the whole names, and with many
  folders the names of the people stay in sight. If somebody adds or removes a person or a folder elsewhere, the first ones that one sees
  stay where they are, so that a right does not go to the wrong person.
- A NAS without power is noticed within 15 seconds. The page also comes back by itself on a phone that slept during a restart, goes on
  after signing in again in another tab, and says which file an upload has stopped at.
- **The graphs are never empty again.** The NAS writes the numbers down by itself, all the time and in memory only. A switch shows the
  last 10 minutes or 24 hours, also right after the page was opened. Processor, memory and temperature are rings, and a press on one
  opens its curve.
- **Rules for single folders:** any folder in a shared folder can have its own list of who can change it, who can open it, and for whom it
  is closed. They hold in Windows as well as on the page, and at once. If you go back to an older version, these folders are closed for
  everybody until you update again. Programs on a PC cannot make hard links in shared folders any more.
- Nobody with the right password is refused any more in the moment in which an account or a shared folder is changed.
- **Removing a person no longer breaks off the copies of the others.** Only the connections of that person end. The same happens now to
  whoever gets a new password or can do less in a folder: until now they could go on until they connected again.
- **Nothing is lost quietly.** If the last working disk no longer takes what the NAS writes, every copy fails at once and Windows says so.
  Red light, one long beep, and after the restart the page says from when on files may be missing.
- **A disk that has stopped working** stays out until you decide, also after a restart. The page names it and offers to try it again or
  to replace it. If the good disk is pulled out by mistake, the NAS asks for it instead of going on with the old files of the other one.
- **A disk that does not answer**, or far too slowly, no longer keeps the NAS from starting. It goes on with the other one and says so.
- **Notes on the page** about things that are over: why the NAS has restarted by itself (crash, stopped working, no power), and what
  was started again. They come without the red light. A few stay until you have read them.
- File sharing, the page and the list of files are started again when they hang.
- **QNAP's system no longer comes by itself** after crashes or power cuts, once featherNAS has worked on the NAS. It comes when you ask
  for it, or when you pull out both disks. A NAS that is already installed keeps the old order until you change it, see
  [Newer settings for an installed NAS](docs/install.md#newer-settings-for-an-installed-nas).
- If the NAS was started with a disk of another featherNAS and your own disk is put in later, your settings stay as they are.
- If the cable was loose for a moment, the NAS keeps its address and copies go on, also while the router is off, after the router was
  restarted, or if there are two routers. Plugged straight into a PC, it also stays there.
- Taken from a router straight to a PC, the NAS is found by its name there too.
- With a fixed address, or while the router was off, the NAS gave itself one new name after the other (`feathernas-2`, `-3`, ...) for Macs
  and other devices that look for `feathernas.local`. It keeps its name now.
- If another device has the fixed address of the NAS as well, the page says so.
- A router that gives an impossible address no longer makes the NAS unreachable.
- The clock is right within about a minute after the internet is there, also if that takes long.
- The monthly comparison of the two disks puts small differences right by itself. The red light comes only if there are new ones right after.
- The page warns if the NAS has not been able to look for updates for two weeks.
- A published image can do a first installation: open the page and press the button on the front within 15 minutes. SSH is no
  longer needed for it.
- **Every file transfer is signed now.** Windows 11 did that already, older clients that did not are slower than before.
- **The file server** has twelve corrections from newer Linux. It is steadier when many connect at once: a connection without a login
  ends after 20 seconds, or earlier if somebody else needs the place. A PC that takes back many lock requests, as Office does, keeps
  its connection. There are no guest logins at all any more, also not by the name `nobody`.
- An [installation guide](docs/install.md) from the backup of the flash memory to the setup in the browser.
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

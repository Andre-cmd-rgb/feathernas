# Changelog

What people who use or build featherNAS notice. The newest release is at the top. The files are on the
[releases page](https://github.com/Andre-cmd-rgb/feathernas/releases).

## Next
- **The files in the browser:** the page Folders is a list like in the Windows Explorer, with the same keys. Look, upload by dropping,
  download files or whole folders as a zip, rename, delete, and take it back with Undo.
- **A new look for the page**, with smaller parts and more to see: Sunset or Midnight, both light and dark. The setup asks for it, and it
  can be changed in the Settings at any time, for all devices at once.
- **The graphs are never empty again.** The NAS writes the numbers down by itself, all the time and in memory only. A switch shows the
  last 10 minutes or 24 hours, also right after the page was opened. Processor, memory and temperature are rings, and a press on one
  opens its curve.
- **Rules for single folders:** any folder in a shared folder can have its own list of who can change it, who can open it, and for whom it
  is closed. They hold in Windows as well as on the page, and at once. If you go back to an older version, these folders are closed for
  everybody until you update again. Programs on a PC cannot make hard links in shared folders any more.
- **Nothing is lost quietly.** If the last working disk no longer takes what the NAS writes, every copy fails at once and Windows says so.
  Red light, one long beep, and after the restart the page says from when on files may be missing.
- **If the last disk does not take anything new any more,** everything on it can still be read and copied off, also after a restart.
  If the disk works again after the restart, so does everything else.
- **No repair over places that cannot be read.** If only one disk was in use and could not be read at an important place, the check at the start
  could delete files that were still on it. Now everything is opened for reading only, and the page says what to do.
- **A disk that has stopped working** stays out until you decide, also after a restart. The page names it and offers to try it again or
  to replace it. If the good disk is pulled out by mistake, the NAS asks for it instead of going on with the old files of the other one.
- **Which disk to pull out:** the messages of the NAS and the page could mean different disks with "Disk 1" and "Disk 2". Now both use the
  same setting, and whenever somebody has to touch a disk, the end of its serial number is there as well, as it is printed on the label.
- **A disk that does not answer**, or far too slowly, no longer keeps the NAS from starting. It goes on with the other one and says so.
- **A dying disk** that refuses whole files no longer makes all copies stand still for minutes. The NAS goes on with the other one. A single bad
  spot can still take a while.
- **Notes on the page** about things that are over: why the NAS has restarted by itself (crash, stopped working, no power), and what
  was started again. They come without the red light. A few stay until you have read them.
- File sharing, the page and the list of files are started again when they hang.
- If the NAS was started with a disk of another featherNAS and your own disk is put in later, your settings stay as they are.
- If the cable was loose for a moment, the NAS keeps its address and copies go on, also while the router is off.
- The monthly comparison of the two disks puts small differences right by itself. The red light comes only if there are new ones right after.
- The page warns if the NAS has not been able to look for updates for two weeks.
- A published image can do a first installation: open the page and press the button on the front within 15 minutes. SSH is no
  longer needed for it.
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

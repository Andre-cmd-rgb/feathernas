# Changelog

What people who use or build featherNAS notice. The newest release is at the top. The files are on the
[releases page](https://github.com/Andre-cmd-rgb/feathernas/releases).

## Next
- **The files in the browser:** the page Folders is a list like in the Windows Explorer, with the same keys. Look, upload by dropping,
  download files or whole folders as a zip, rename, delete, and take it back with Undo.
- **Rules for single folders:** any folder in a shared folder can have its own list of who can change it, who can open it, and for whom it
  is closed. They hold in Windows as well as on the page, and at once. If you go back to an older version, these folders are closed for
  everybody until you update again. Programs on a PC cannot make hard links in shared folders any more.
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

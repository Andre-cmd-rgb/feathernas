# Faster signed copies to the NAS

Windows 11 signs everything it sends. Two patches for Linux 6.18.71, for `git am` after `fixes`, `crypto` and
`dataplane`. They need all three. `shares` can be added before or after.

The kernel's own default is off for both. `/etc/sv/ksmbd/run` switches on what the real NAS has shown to be right and faster.

| Patch | What it does | Switch in `/sys/module/ksmbd/parameters/` | In our image |
|---|---|---|---|
| 0001 | The data of a signed WRITE stays in the network buffers. The signature is verified there, and only then the data is copied to the file: one copy instead of two, and no search for a megabyte of memory in one piece | `direct_write_signed` | **on** |
| 0002 | The crypto engine starts on the signature while the data is still arriving. Only if the client has one request at a time | `verify_early`, needs the one above | off |

Nothing reaches the file before the signature is right, as before. If the engine fails or gives another result than
software, software decides.

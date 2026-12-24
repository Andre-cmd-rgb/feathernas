# Kernel patches

All series apply to Linux 6.18.71 with `git am`, in this order. Only `fixes` is required.

| Folder | What it does | Status |
|---|---|---|
| `fixes/` | Makes ksmbd work with Windows 11: correct signatures on every reply, unsigned requests refused when signing is required, no freeze when two PCs use the same file | in every kernel |
| `crypto/` | Signs large SMB3 messages with the chip's crypto engine instead of the CPU | reviewed, runs on the NAS |
| `dataplane/` | Fewer memory copies when reading and writing files, network driver and cache fixes. Encrypted SMB needs it on this CPU | reviewed, runs on the NAS |
| `shares/` | Recycle bin for deleted files, and fixes for deleting and renaming | reviewed, loaded on the NAS, bin not tried there |

`crypto`, `dataplane` and `shares` are independent of each other and can be left out one by one.

Speeds named in the patches are estimates until they have been measured on the real NAS. The measured
numbers are in [docs/measurements.md](../../docs/measurements.md).

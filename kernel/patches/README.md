# Kernel patches

All series apply to Linux 6.18.71 with `git am`, in this order. Only `fixes` is required.

| Folder | What it does | Status |
|---|---|---|
| `fixes/` | Makes ksmbd work with Windows 11: correct signatures on every reply, and unsigned requests refused when signing is required | in every kernel |
| `crypto/` | Signs large SMB3 messages with the chip's crypto engine instead of the CPU | reviewed, not yet run on the NAS |
| `dataplane/` | Fewer memory copies when reading and writing files, network driver and cache fixes. Encrypted SMB needs it on this CPU | reviewed, not yet run on the NAS |
| `shares/` | Recycle bin for deleted files | in progress |

`crypto`, `dataplane` and `shares` are independent of each other and can be left out one by one.

Speeds named in the patches are estimates until they have been measured on the real NAS. The measured
numbers are in [docs/design.md](../../docs/design.md).

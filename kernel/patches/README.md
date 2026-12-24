# Kernel patches

All series apply to Linux 6.18.71 with `git am`, in this order. Only `fixes` is required. How to change a patch or add one:
[kernel/README.md](../README.md#change-something).

| Folder | What it does | Status |
|---|---|---|
| `fixes/` | Makes ksmbd work with Windows 11: correct signatures on every reply, unsigned requests refused when signing is required, no freeze when two PCs use the same file. Also for disks: one that does not answer does not stop the start (0010), a dying one does not hold up the others for minutes (0012), and what the last disk still has stays readable after it has refused a write (0013) | in every kernel, 0012 and 0013 not on the NAS yet |
| `crypto/` | Signs large SMB3 messages with the chip's crypto engine instead of the CPU. More in [bench/crypto](../../bench/crypto/README.md) | reviewed, runs on the NAS |
| [`dataplane/`](dataplane/README.md) | Fewer memory copies when reading and writing files, network driver and cache fixes. Encrypted SMB needs it on this CPU | reviewed, runs on the NAS |
| [`shares/`](shares/README.md) | Recycle bin for deleted files, [rules for single folders](shares/rules.md), and fixes for deleting and renaming | reviewed and loaded on the NAS up to patch 13, bin not tried there. The rules have only run in the emulator |

`crypto`, `dataplane` and `shares` are independent of each other and can be left out one by one.

Speeds named in the patches are estimates until they have been measured on the real NAS. The measured
numbers are in [docs/measurements.md](../../docs/measurements.md).

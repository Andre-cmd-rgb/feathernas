# Tests for the recycle bin

Run in `nas-build`. The test machine has two people (anna, marc), ten shares with different rights and five
disks (ext4, a tiny ext4, XFS, FAT). It listens on 127.0.0.1 only.

```
cd kernel/patches/shares/tests
W=/root/work/x                                   # anywhere outside the repo
bash mkimage.sh armel $W/root-arm.img            # once, needs the Debian mirror
OUT=$W/arm EXTRA=$PWD/debug-arm.config bash ../../../../scripts/build-kernel-qemu.sh LINUX
bash run.sh arm $W/arm/arch/arm/boot/zImage $W/root-arm.img $W/vm $W/arm/arch/arm/boot/dts/arm/versatile-pb.dtb
```

x86 finds more races, because it has several CPUs: `mkimage.sh amd64`, `OUT=$W/x86 bash build-x86.sh LINUX`,
`run.sh x86 $W/x86/arch/x86/boot/bzImage $W/root-x86.img $W/vm`. It needs `/dev/kvm`.

| File | What |
|---|---|
| `test_recycle.py` | every way to delete, names, rights, full disk, who gets into which folder |
| `stress_recycle.py` | many clients on the same few names, then looks for every file that was ever made |
| `Test-Windows.ps1` | the Windows 11 of this PC: Explorer, saving like Office, restoring, two people (`TESTS=shell`, then see its first lines) |
| `power_cut.py` | kills the machine while files are deleted and replaced (`TESTS=power`) |
| `race_parent.py` | a file is opened while it is moved and its folder deleted. Needs a kernel with `race_parent.diff` (`TESTS=race`) |
| `samba_tests.sh` | Samba's SMB2 tests, to compare two kernels (`TESTS=samba`) |
| `smbtest.py` | raw SMB3 client on top of impacket, root shell on the test machine |

A test also fails if the kernel log has a report from KASAN, lockdep or the like. `TEMPORARY=gone` is for a kernel
with patch 13, like ours.
Packages: `qemu-system-x86 socat python3-impacket xfsprogs smbclient samba-testsuite mmdebstrap`.

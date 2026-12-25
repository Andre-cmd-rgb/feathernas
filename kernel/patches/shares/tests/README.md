# Tests for the recycle bin and for rules of folders

The test machine is a Debian in the emulator with three people (anna, marc, tv), sixteen shares with different rights and four data
disks (ext4, a tiny ext4, XFS, FAT). It listens on 127.0.0.1 only. On Debian 13, besides the packages for the kernel
([README](../../../../README.md#build-it)):

```sh
sudo apt-get install qemu-system-x86 socat python3-impacket xfsprogs smbclient samba-testsuite mmdebstrap
cd kernel/patches/shares/tests
W=~/recycle-test                                 # anywhere outside the project
../../../../rootfs/kernel-tree.sh $W/linux shares
./mkimage.sh armel $W/root-arm.img               # once, as root (it makes files of several owners)
OUT=$W/arm EXTRA=$PWD/debug-arm.config ../../../../scripts/build-kernel-qemu.sh $W/linux
./run.sh arm $W/arm/arch/arm/boot/zImage $W/root-arm.img $W/vm $W/arm/arch/arm/boot/dts/arm/versatile-pb.dtb
```

x86 finds more races, because it has several CPUs. It needs `/dev/kvm`:

```sh
./mkimage.sh amd64 $W/root-x86.img
OUT=$W/x86 ./build-x86.sh $W/linux
./run.sh x86 $W/x86/arch/x86/boot/bzImage $W/root-x86.img $W/vm
```

| File | What |
|---|---|
| `test_recycle.py` | every way to delete, names, rights, full disk, who gets into which folder |
| `test_rules.py` | folders with rules of their own: every way in, out and to write, with raw requests (`TESTS=rules`) |
| `stress_rules.py` | does anybody see a byte of a closed folder while folders, files and rules change all the time? (`TESTS=rules-stress`) |
| `stress_recycle.py` | many clients on the same few names, then looks for every file that was ever made |
| `Test-Windows.ps1` | a real Windows 11 on the same PC: Explorer, saving like Office, restoring, two people (`TESTS=shell`, then see its first lines) |
| `power_cut.py` | kills the machine while files are deleted and replaced (`TESTS=power`) |
| `older_version.py` | back to a kernel without patches 19 and 20 and to the new one again: nothing is lost, and no wrong name (`TESTS=older`, `OLDER=KERNEL`) |
| `race_parent.py` | a file is opened while it is moved and its folder deleted. Needs a kernel with `race_parent.diff` (`TESTS=race`) |
| `samba_tests.sh` | Samba's SMB2 tests, to compare two kernels (`TESTS=samba`) |
| `smbtest.py` | raw SMB3 client on top of impacket, root shell on the test machine |

A test also fails if the kernel log has a report from KASAN, lockdep or the like. With patch 13 in the kernel, set
`TEMPORARY=gone`.

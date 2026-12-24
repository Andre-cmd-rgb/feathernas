# Dataplane patches

Faster SMB3 copies on the TS-219P+ (88F6282, one ARMv5 core, two disks in RAID1).
27 commits for Linux 6.18.71, for `git am` on `v6.18.71` after `kernel/patches/fixes`. `crypto` and `shares` can
be added in any order: eight combinations were tried, and the order makes no difference to the source.

**Always use it together with `kernel/patches/fixes/`.** Without those patches Windows 11 cannot copy files
(wrong signatures), and a request without a signature is accepted although one is required.

**Which path a client uses depends on signing.** Windows 11 signs by default. Then a READ is copied once and a
WRITE twice, and the paths without a signature (`splice_read`, `direct_write`) are not used at all.

**No number on this page was measured on the NAS.** The emulator says nothing about speed. Gains are estimates
from reading the code, to be checked with `bench/transfer`.

## Where the time goes

Unpatched, for every byte:

| | Copies by the CPU | Other passes over the data |
|---|---|---|
| READ | page cache to buffer, buffer to socket | zeroing the buffer first |
| WRITE | socket to buffer, buffer to page cache | none |

With the patches:

| | unsigned | signed | encrypted |
|---|---|---|---|
| READ | **0 copies** | 1 copy | 1 copy |
| WRITE | **1 copy** | 2 copies, unchanged | 2 copies, unchanged |

One copy is the minimum for WRITE: the network chip puts headers and data of each packet into one buffer,
so the data is never aligned to pages.

## Ranking by expected gain (estimates)

In percent of the CPU's whole time at 100 MB/s, assuming it copies 400 to 700 MB/s from DRAM to DRAM.

| # | Patch | Helps | Estimate | Switch | Default |
|---|---|---|---|---|---|
| 1 | 0003 to 0006 page cache to network without a copy, 0001 no zeroing | READ, unsigned | 30 to 55 % less | `ksmbd.splice_read` | on |
| 2 | 0013 plus large frames towards the NAS (settings below) | WRITE | 15 to 30 % less | MTU | off |
| 3 | 0011, 0012 one copy instead of two | WRITE, unsigned | 14 to 25 % less | `ksmbd.direct_write` | on |
| 4 | 0009 one copy instead of two | READ, signed or encrypted | 14 to 25 % less, signing itself costs more | `ksmbd.splice_private` | on |
| 5 | 0015 fewer uncached reads after sending | READ | 3 to 7 % | `mv643xx_eth.tx_reclaim_skb` | **off** |
| 6 | 0016 TSO headers in cached memory | READ | 2 to 6 %, could also be slower | `mv643xx_eth.tso_cached_headers` | **off** |
| 7 | 0014 buffer addresses in cached memory | both | 1 to 3 % | none | on |
| 8 | 0010 and 0020 fewer wake-ups of the receiver | WRITE | 1 to 3 % | `ksmbd.recv_batch` (bytes, e.g. 65536) | **off** |
| 9 | 0017 receive buffers from the NAPI cache | WRITE | 1 to 3 % | `mv643xx_eth.rx_napi_skb` | **off** |
| ? | 0024 the PC may pause the NAS, instead of losing packets | READ | no waiting after losses | `ethtool -A eth0 rx on`, boot: `mv643xx_eth.rx_flow_control=1` | **off** |
| ? | 0026 smaller bursts, for a PC that cannot ask for a pause | READ | the same as 0024 | `ksmbd.send_window` (KB on the way), `ksmbd.send_rate` (MB/s), 0 = off | **off** |
| ? | 0025 1024 receive buffers instead of 128 | WRITE | full speed from the start, measured | `ethtool -G eth0 rx N` | on |
| ? | 0018 L2 cache write-through | either way | unknown, measure | boot: `cache_feroceon_l2.writethrough=1` | off |

Switches are in `/sys/module/<module>/parameters/` or on the kernel command line. `layers.sh switches` lists
them. The network driver ones are off because no emulator behaves like the real chip in every detail.

## Fixes for wrong data

These matter more than speed. 0007, 0008 and 0013 are still open in the tree for Linux 7.5 (checked
24 Dec 2026). 0004 is solved there by a rewrite of the send path that is too large to take over.

- **0004** (`shares/0022` makes the five seconds longer, if nobody waits) A client that does not read for five seconds got the start of one response followed by the next
  one. Without signing, a copied file could be silently wrong. On a very slow emulated NAS with the `fixes` only, 7 of 288
  copies broke off with a wrong signature, as this fault would do it. With this series none of 240 did.
- **0007** `flush_kernel_vmap_range()` flushed only the first 4 KiB on this CPU. XFS relies on it for its
  metadata. The crypto series works around the same bug.
- **0008** Encrypted SMB on a CPU with a virtual cache: data could be encrypted before it was complete, or
  written to the file before it was decrypted. The authentication tag was on the stack, where the cipher does
  not see it, so encrypted connections should not work at all without this patch.
- **0013** With an MTU above about 1600, large downloads broke on Kirkwood: packets went out with a wrong
  checksum. Reproduced in the emulator, whose network chip has the limit from the device tree.
- **0019** Not wrong data, but a standstill: about once per 20 MB sent from the page cache, the network driver
  asked for up to 64 KiB of contiguous memory without waiting. Without any, nothing more was sent until there was.

- **0020** Not wrong data, but a standstill, and made by 0010 of this series: large copies to the NAS stopped. The
  receiver waited for 128 KB when only 32532 bytes of the request were left. Seen on the real NAS, reproduced with
  `bench/transfer/emu/batch.sh`. Now it only waits for what can still come, and never longer than 20 ms at a time.
- **0021** `ethtool -G` or a new MTU during a copy crashes the kernel, plain Linux too: the network stack goes on sending into
  memory that is being freed. Found in a review, proven in the emulator.
- **0022** Waiting for the DMA of the network chip to stop had no limit. With flow control, a PC that has crashed could
  have frozen the NAS that way. If it does not stop at all, its memory is never given to anybody else.
- **0023** Packets that were waiting when the link was away stayed where they were until the next one was sent.
- **0027** Nothing was wrong, but it looked like it: "page allocation failure" in the kernel log during large copies. The
  driver asks again a moment later, and up to 1023 other buffers are waiting. Seen on the real NAS.

QEMU has no caches, so an ordinary test does not notice a mistake in 0007 to 0009. Two tools do:
`bench/transfer/emu/cachealias.c` follows every access in the emulator and reports stale data, and
`layers.sh cache` tries the same steps on the real CPU.

## What happens when ...

- **a file changes while it is sent.** Unsigned: the client can get the new content, or zeros for a part
  that was cut off. It never gets data of another file. `sendfile()` and the kernel's NFS server behave the
  same way. Signed or encrypted: the data is copied first, because a change would break the signature.
- **a request fails half way.** READ and WRITE report what the file system reports. A response that cannot be
  sent completely ends the connection, the client repeats the request.
- **memory is short.** As before: a READ without memory gets an error, a WRITE without memory ends the connection.
  A WRITE holds network buffers of at most twice the size of its data, otherwise it copies.
- **a client is hostile.** Tiny segments are copied together. Everything that is not a plain, single WRITE takes
  the old path.

## Flow control (0024)

A network adapter at a USB port has little memory. If the PC is busy, packets are lost, and TCP slows down. Between the
NAS and such a PC 1 to 3 % were lost. With flow control the adapter asks for a pause instead.

- The NAS only **obeys** pause frames, it never sends any. The chip repeats a pause until the software ends it, so a crash
  in that moment would block the switch.
- A PC that has crashed or sleeps can go on asking for a pause. When nothing could be sent for 2 to 4 seconds, the NAS
  resets its port and does without flow control, until the cable has been out or the PC has been off.
- It is agreed on when the link comes up, so switching it takes the link down for some seconds. Copies wait and go on.
- `bench/transfer/emu/pause.sh` tests all of that. In the emulator 972 of 34993 segments had to be sent again without flow
  control and none with it. Not measured on the NAS: the
  USB adapter of the PC there offers no pause frames. For such an adapter there is 0026.

## Settings wanted in kernel/ts219p.config

| Setting | Why |
|---|---|
| `CONFIG_MD_RAID10=y` | only if the layout below is to be compared |
| `CONFIG_DMATEST=m`, `CONFIG_PROFILING=y` | for a measuring build only: test the XOR engine, let `perf` show where the cycles go |

Nothing else. `SMB_SERVER=y` (built in, not a module) and `CACHE_FEROCEON_L2_WRITETHROUGH` off are right.
Keep `STACKPROTECTOR_STRONG`: ksmbd parses data from the network inside the kernel.

## Settings wanted in the system

Starting points, to be measured one at a time.

```
# /etc/sysctl.d/feather.conf
net.ipv4.tcp_rmem = 4096 262144 4194304
net.ipv4.tcp_wmem = 4096 262144 4194304
vm.min_free_kbytes = 16384            # the network driver allocates without waiting
vm.dirty_background_bytes = 33554432  # start writing early ...
vm.dirty_bytes = 134217728            # ... and stop the client before memory is full

# per boot
echo 4096 > /sys/block/md0/queue/read_ahead_kb
echo 1 > /sys/block/md0/queue/stable_writes      # before mounting, see "RAID1" below
ethtool -G eth0 tx 1024                          # rx has 1024 already
ethtool -C eth0 rx-usecs 250 tx-usecs 250        # 0 for tx today: one interrupt per ACK

# ksmbd.conf, [global]
smb2 max read = 1MB ... 8MB       # measure; 8MB needs more memory per request
smb2 max write = 1MB ... 8MB
smb2 max credits = 1024           # 8192 allows one client 512 MB of requests, all the memory there is
server multi channel support = no
```

- **Do not load connection tracking** (`nf_conntrack`), it looks at every packet. nftables rules without `ct`
  are fine.
- **Use IPv4 for SMB.** The driver offers checksum and segmentation offload only for IPv4. Over IPv6, which
  Windows prefers when it finds the NAS by name, the CPU does both.
- `cgroup_disable=memory` on the command line saves the accounting of every page. Try it.
- `noatime` for the data file system.

### Large frames, only towards the NAS

Packets of 7800 bytes cut the per-packet work of WRITE to a fifth. In the other direction they are a loss: the
chip cannot do checksums above 1600 bytes. A route sets both separately:

```
ip link set eth0 mtu 7800
ip route change 192.168.1.0/24 dev eth0 mtu 1500 advmss 7760
```

The PC (and a switch, if there is one) must allow 9014 bytes. 7800 is on purpose: with the driver's overhead
it still fits an 8 KiB buffer. 9000 would need 16 KiB for each packet, in one piece.

## Looked at and left out

- **Large folios in ext4**: they need transparent huge pages, which 32-bit ARM has only with LPAE. Enabling them
  for ARMv5 means changing the page cache itself.
- **XOR/DMA engine for copies**: one descriptor per 1448-byte packet costs about what the copy costs.
  `feather_membench` measures it.
- **Faster `memcpy`**: `feather_membench` has ten candidates with different prefetch distances. If one is
  clearly ahead on the NAS, it is worth a patch. Guessing is not.
- **Skipping the second L2 invalidation after DMA**: probably safe on this CPU, small gain, and the price of
  being wrong is corrupt data.
- **Receiving signed WRITEs without the extra copy**: possible, `ksmbd_sign_smb3_pdu()` already takes a list
  of buffers. It touches the code of the crypto series, so it is left for later.
- **The 7.5 change that separates receive and worker threads**: it uses a second CPU core.

## RAID1

Both halves are written from the same pages, nothing is copied. The default bitmap (64 MiB per bit) costs one
extra write every 64 MiB. A sequential read stays on one disk. sda reads 104 MB/s and sdb 121 MB/s, so
reads should come from sdb: `echo writemostly > /sys/block/md0/md/dev-sda3/state` (name of the member).

Set `stable_writes` before mounting. Without it, a page that changes while it is being written can reach the two
disks in different versions. That is harmless, the page is written again, unless the file is deleted first. Then the
monthly check reports differences that mean nothing. This was seen on the unpatched kernel, with local programs
only, and it was gone with the setting. After that, a difference found by the check is a real warning.

Those speeds are from the start of the disks. Towards the end a disk like this has about half, and then the
disk is the limit, not the CPU. RAID10 with the "far 2" layout on the same two disks reads from both and only
from their fast halves, with the same safety, but writes more slowly. Worth comparing before the data goes on.

## Compared with Samba and kernel NFS (from the code, not measured)

| | READ copies | WRITE copies | Signing with the crypto engine |
|---|---|---|---|
| ksmbd with these patches | 0 | 1 | yes, crypto series |
| ksmbd 6.18 | 2 | 2 | no |
| Samba | 0 with sendfile | 2 | no, runs in user space |
| kernel NFS | 0 | 2 | does not apply |

Samba also switches between user space and kernel for every request, which on this CPU can mean flushing the
whole L1 cache. NFS would need the optional NFS client in Windows and has no user logins.

## Origin

- 0001, 0002: mainline, by Namjae Jeon and Gil Portnoy.
- 0003, 0005, 0006: RFC by Wang Zhaolong, July 2026, adapted and with a fix for the case that the response is
  replaced by an error. Linux 7.5 merged a different version by Huiwen He that copies once. The idea of 0009 is
  from there.
- 0014: follows the example of f88bee1c4bfa (mvneta) by Gregory Clement.
- The rest is new. None of it has been sent anywhere. The commits have no Signed-off-by, a person has to
  review and sign them before they could go upstream.

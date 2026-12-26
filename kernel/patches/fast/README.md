# Less processor time for large copies

Six patches for Linux 6.18.71, for `git am` after `fixes`, `crypto`, `dataplane` and `writes`. `shares` can be left out. All but 0005
are **off** in the kernel until they are switched on. `/etc/sv/ksmbd/run` does that for what the real NAS has shown to be right and faster
([numbers](../../../docs/measurements.md)).

| Patch | What it does | Switch in `/sys/module/` | Helps |
|---|---|---|---|
| 0001 | The private copy of a signed READ goes to plain pages. A mapping of its own needs two complete flushes of the L1 cache and three more passes over the data | `ksmbd/parameters/read_pages` | from the NAS, signed |
| 0002 | The receive ring holds plain buffers. The `sk_buff` is made when a packet has arrived, from one that is still in the cache | `mv643xx_eth/parameters/rx_build_skb` | to the NAS, and the ACKs of the other direction |
| 0003 | What a large WRITE has written goes to the disks at once and does not stay in memory | `ksmbd/parameters/write_dontcache` | to the NAS, more than about 400 MB |
| 0004 | Room for received frames that are larger than the MTU, so that one PC can send large frames and nobody else notices | `mv643xx_eth/parameters/rx_frame_size` (bytes, 3700), when the interface is brought up | to the NAS, only with a route for that PC |

| 0005 | Fewer interrupts: packets that were sent are cleared away every 250 us and not one by one, and what arrives is collected for 500 us instead of 250 | none, `ethtool -C` | to the NAS |
| 0006 | For a signature the crypto engine keeps its descriptor, instead of loading the same one again for every 1920 bytes | `marvell_cesa/parameters/cmac_keep_desc` | both, signed |

In our image 0001, 0002, 0005 and 0006 are on. 0003 made copies slower on the NAS (48 instead of 54 MB/s), so it stays off. 0004 needs
settings on the PC.

How a mistake would be noticed:
- 0006: ksmbd compares the first 64 signatures after a start with software. After that, the PC refuses a wrong one, or the NAS does.
- 0001: the signature is made after the copy, so only comparing hashes finds a mistake in the copy itself.
- 0002 and 0004: the chip checks the TCP checksum before the memory is read, so stale memory is found by the signature, or by a hash.
- 0003: compare the hash after `echo 3 > /proc/sys/vm/drop_caches`.

**0004 only for a PC that really sends large frames.** Each packet takes a whole page then, also an ordinary one, and TCP counts that
memory. So it offers every other PC about half the window: 0.65 instead of 1.4 MB, seen in the emulator. A WRITE of 1 MB does not fit
into it at once any more.

**After a broken copy a sign-in can wait.** ksmbd works off what has arrived from the PC that is gone, in one queue for all, and the answer
to a new PC stands behind it. That is so without this series too. It takes seconds only in an emulator with checkers, where it looks
like a server that does not work, see `bench/transfer/emu/stress.sh`.

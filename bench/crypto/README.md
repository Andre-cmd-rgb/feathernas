# SMB signing: what the NAS can do, and how to measure it

Windows 11 requires signed SMB. This folder measures the options on the real TS-219P+ and holds the
emulator model used to test the kernel patches in `kernel/patches/crypto/`.

Whole file copies, signed with the crypto engine, have been [measured on the NAS](../../docs/measurements.md): 50 to
71 MB/s. The check of the engine, `bench.sh verify`, has passed there. **Every other speed on this page is an estimate.**

## Measure on the NAS

1. A featherNAS with the `crypto` patches in its kernel, as in every release. `uname -r` contains `+crypto`.
   `CONFIG_CRYPTO_SELFTESTS=y` is on in `kernel/ts219p.config`, see [Safety net](#safety-net).
2. Build the module on the PC, against exactly that kernel. After `make image`, or `make kernel`:
   `make -C bench/crypto/module`
3. Copy `bench.sh` and `module/cryptobench.ko` into one folder on the NAS. No SMB clients connected.
4. `./bench.sh verify` first (about a minute). It compares the engine with software on 3,000 random
   messages: odd sizes, scattered memory, vmalloc buffers, several keys, eight at a time. **If this
   fails, do not use the engine**, the script says how to switch it off.
5. `./bench.sh` for everything (about 3 minutes). The report is also saved as `crypto-bench-<date>.txt`.

It measures, in this order, with 4 KB, 64 KB and 1 MB messages: software AES-CMAC, HMAC-SHA256, GMAC
(its GHASH part), engine AES-CBC, engine AES-CMAC. Each line has the throughput, the CPU use and the CPU
time per KB. The engine is tested with one and with four messages in flight.

| Result | What it decides |
|---|---|
| engine AES-CMAC, 1 MB, depth 4: MB/s | upper limit for signed transfers |
| the same line: CPU time per KB | what signing costs next to network and disk |
| second pass, outstanding reads on | if faster and `verify` passed: boot with `marvell_cesa.tdma_outstanding_reads=1` |
| small messages | size from which the engine needs less CPU: `marvell_cesa.cmac_min_len` (default 512) |

To compare with real transfers, switch the engine off and on while ksmbd runs:
`echo N > /sys/module/ksmbd/parameters/sign_offload`. ksmbd computes the first 64 large signatures after a
start in software as well, so before measuring: `echo 0 > /sys/module/ksmbd/parameters/sign_check`.

To check the engine with real SMB traffic instead, let ksmbd compare many more of them and copy files
in both directions: `echo 100000 > /sys/module/ksmbd/parameters/sign_check`. The number counts down.
One wrong result gives "the crypto engine computed a wrong signature" in the kernel log.

## Cost model (estimates)

Known inputs:
- CPU 1.6 GHz. The engine runs from the 200 MHz peripheral clock and needs 20 cycles per 16-byte AES
  block, not counting its own reads and writes (Marvell functional specification, 10.3.4). That alone
  caps it at 160 MB/s.
- A 2015 kernel mailing list post measured this very chip at 1.6 GHz: AES-CBC with 8 KB requests, one
  at a time: 21 MB/s in software, 50 MB/s with the engine, which then also wrote the ciphertext back
  to memory ([source](https://lkml.indiana.edu/1504.1/01792.html)). Not our NAS, not our kernel.
- Instructions per byte, counted in the emulator (exact, but not a speed): kernel AES 38, SHA-256 31,
  generic GHASH 54, table based ARM GHASH 12.

| Signing with | Throughput if nothing else ran | CPU at 60 MB/s |
|---|---|---|
| AES-CMAC, software (what ksmbd does today) | about 20 MB/s | impossible |
| HMAC-SHA256, software | 35 to 45 MB/s | impossible |
| GMAC, generic GHASH | 18 to 25 MB/s | impossible |
| GMAC, ARM GHASH | 80 to 100 MB/s | 60 to 75 % |
| **AES-CMAC, engine (the patches)** | **65 to 90 MB/s** | **3 to 6 %** |

Where the engine's time goes, per chunk of 1,920 bytes: about 17 us for AES, 3 to 5 us to fetch the data,
1 us for descriptors. The time cannot be overlapped on this chip, the engine waits for the transfer and
the other way round. So expect signed reads and writes to top out at the engine's speed, somewhat below
the 100 MB/s of the wire, with the CPU left to network and disk. Writes may hit the CPU limit first: raw
TCP reception alone took 97 % of it on the stock system.

What the CPU still does per MB: write back the caches for the message, build about 1,900 descriptors in
cached memory, and handle one interrupt per message or less.

## Decisions and why

- **AES-CMAC on the engine, ciphertext never leaves its SRAM.** The engine keeps the last block of an
  AES-CBC run by itself, which is all a CMAC needs.
- **No GMAC signing in ksmbd, although Windows 11 offers it.** The protocol reuses nonces when a session
  is bound to another connection, which reveals the key for forging signatures. Samba removed it for
  that reason ([CVE-2026-126983](https://www.samba.org/samba/security/CVE-2026-126983.html)). Windows 11
  also offers AES-CMAC, which ksmbd picks.
- **No SHA-256 on this chip.** The specification of the 88F628x family lists MD5 and SHA-1 only and calls
  the other modes reserved. Linux and FreeBSD both leave it off for the 88F6282 and use it on newer
  Marvell chips. No public document that we know says otherwise about the 88F6282.
- **No new AES or SHA-256 assembly.** The kernel already has scalar ARM versions of both
  (`arch/arm/crypto/aes-cipher-core.S`, `lib/crypto/arm/sha256-armv4.pl`). A dedicated CBC-MAC loop
  might gain 10 to 15 % on 20 MB/s, which changes nothing.
- `kernel/patches/crypto/optional/` has the ARM GHASH. It only helps if SMB *encryption* (AES-GCM) is ever
  switched on, and it passed the kernel's self-tests.

## Safety net

- With `CONFIG_CRYPTO_SELFTESTS=y` the kernel checks the engine at every boot, including a message long
  enough to need two engine runs (patch 5). If the result is wrong, the engine's algorithm is disabled
  and signing uses software. Without that option, `bench.sh verify` is the only such check before ksmbd runs.
  The tests take about 0.8 billion instructions, spread over the boot.
- A result is only used if it arrived together with the descriptor of the last operation.
- If the engine stops moving, a watchdog notices after 0.5 to 1 s. Everything it still had to do is signed in
  software, and it is not used again until the next boot.
- ksmbd compares the first 64 results after a start with software, and any result that would make it refuse
  a request. If the engine is wrong, ksmbd says so, uses the right signature and does without the engine.
- Switch it off for good with `marvell_cesa.cmac_min_len=4294967295` or `ksmbd.sign_offload=N` on the kernel
  command line.

## The emulator model

`model/mv_cesa.c` is a QEMU device written from the specification: TDMA chains, ownership, the SRAM, AES,
DES, MD5, SHA-1 and HMAC. It reports everything the specification does not allow, and it can stall, stop
early, die or return wrong results on request.

    model/build-qemu.sh <qemu-10.0.x source> <work>/qemu/build
    model/test-smb.sh <work>                 # signed SMB with smbclient, all dialects
    EXTRA_TESTS=model/test-smb-faults.sh ... # the same while the engine breaks, FAULTS=stall|die|wrong
    model/run-guest.sh <work> model/test-selftests.sh marvell_cesa.cmac_min_len=0
    model/test-protocol.sh <work>            # unsigned, tampered and failing requests, every signature checked
    TESTS=flood model/test-protocol.sh <work> initcall_blacklist=marvell_cesa_init   # without an engine
    model/Test-Windows.ps1                   # the Windows 11 of the PC as the client

`<work>` is a folder of your choice outside the project. Before the first start it needs, besides `qemu/build`:

| What | How |
|---|---|
| `<work>/linux` | `rootfs/kernel-tree.sh <work>/linux crypto` |
| `<work>/build-qemu` | `OUT=<work>/build-qemu EXTRA=bench/crypto/model/qemu-crypto.config scripts/build-kernel-qemu.sh <work>/linux` |
| `<work>/rootfs/tree.tar` | a Debian for armel with ksmbd-tools: `mmdebstrap --architectures=armel --variant=minbase --include=ksmbd-tools,iproute2,kmod,passwd trixie <work>/rootfs/tree.tar` |

What it proves: the driver builds chains that follow the specification, handles every message shape,
queueing and failure, and the results are right. The unchanged driver for AES, DES, MD5 and SHA-1, which is
known to work on real chips, passes on the same model. Its HMAC fails the extended tests now and then: a bug
in 6.18 that upstream has fixed since. Nothing on the NAS uses it.

What it cannot prove:
- **speed**, of anything;
- **cache handling**: QEMU has no caches, the NAS has a virtually tagged one. `bench.sh verify` tests this;
- **undocumented behaviour**. The patches rely on three things the old driver does not do: descriptors
  packed every 16 bytes (FreeBSD does that on this chip), descriptors in cached memory, and a marker in a
  descriptor field that the specification says a cipher operation does not use.

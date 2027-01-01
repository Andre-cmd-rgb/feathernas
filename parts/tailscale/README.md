<!-- SPDX-License-Identifier: GPL-2.0-or-later -->
# Tailscale

With this part, the NAS joins the tailnet of its owner: a private network between their own devices, wherever those are. Then the page and the
folders can be reached from anywhere, without opening a port in the router. It is off by default and not in the image: the NAS fetches it as one signed
file when somebody switches it on, like [the one for downloads](../../docs/how-it-works.md).

featherNAS is not made by Tailscale. What their server gets to know: which devices are in the tailnet, their names, addresses and versions, and when they
are online. Never files: what two devices say to each other is encrypted from one to the other, also if it goes over one of Tailscale's relays.

| File | For |
| --- | --- |
| `main.go` | the start, and that nothing private gets into the log |
| `talk.go` | the lines between the program and its supervisor, strictly checked |
| `store.go` | keeps the identity of the NAS, which the supervisor stores |
| `node.go` | puts the pieces of Tailscale together and follows what happens |
| `status.go` | makes one plain state and at most one sentence of it, for the page |
| `interfaces.go` | which addresses the NAS has, without netlink |
| `world/` | a whole tailnet on one computer, for the tests. Never shipped |
| `walk.py` | plays the supervisor against the real program, on a PC |
| `build.sh`, `pack.sh` | `.github/scripts/parts.sh build tailscale DIR` runs both |
| `kind` | goes up when a part and a system do not fit any more |

## How it is built up
`feather-ctl tailscale run`, the supervisor, is root. It opens the interface `tailscale0`, sets addresses, routes and the firewall, and keeps the state. This
program does the rest and may do nothing: a user without rights, in a folder with four files, without `/proc`, without any other program, with two open
files: the interface (3) and a socket to the supervisor (4). If that socket closes, it ends. The supervisor believes nothing that comes out of it.

**Why Tailscale's own code and no protocol of our own?** It is WireGuard with a lot around it: finding a way through two routers, relays, keys that
change, a server whose protocol follows its own clients and is written down nowhere else. A second implementation would be wrong in ways that
nobody sees, and would be out of date with their next change.

**Why not their `tailscaled`?** It wants to be root, sets routes, firewall and DNS itself, listens to a local interface for commands, updates itself and sends logs.
Here the same pieces (`LocalBackend`, the WireGuard engine, the client of the control server) are put together without all that. Also not `tsnet`, their
library for programs: it always brings a second network stack (gVisor's), which nobody needs who has a real interface. That alone is 3.5 MB.

**What is left out.** Tailscale's code has a switch for each feature. `build.sh` asks Tailscale's own tool for the smallest set and adds three:
direct connections (without it everything goes over a relay), the list of what is wrong, and Tailnet Lock, without which a tailnet that uses it could be
entered by whoever runs the server. Not there, among others: exit node, subnet router, their SSH, Serve and Funnel, Taildrop, DNS, updates, opening ports on
the router, log upload, answering questions of the server about the NAS (c2n). What the program sets in any case is in `fixed()` in `node.go`.

**No netlink.** Tailscale's code asks the kernel over netlink which addresses there are, and wants to be told of changes. That is a large piece of the kernel,
and the sandbox refuses it. So `interfaces.go` asks with the old calls of an ordinary socket, and Tailscale's code looks every 10 seconds by itself.

**Nothing private in the log.** What the program writes to its error output is in the log of the kernel, and people send that log to others. So only its own fixed sentences
go there, and everything else goes into a pipe that nobody reads. If Go itself ends the program, it says why and then where it was. The supervisor
shows only why, in one line such as `tailscale: panic: ...`, and replaces whatever looks like a name, an address or a key.

## What can happen
| What | What the program does |
| --- | --- |
| Nobody opens the link | It stays. After 6 days there is a new one, because Tailscale's are good for 7. `login` makes a new one at once |
| The supervisor restarts the program before somebody has signed in | A new link, the old one is good for nothing |
| The key ends, or an admin lets it end | State `expired` with a link, at once. Nothing gets in or out until somebody signs in. The address stays the same |
| An admin removes the NAS | The same, with another sentence, and it may get another address |
| `login` while connected | A link for one hour, next to the state `connected`. The old key is used until somebody has signed in, also after a restart |
| The server is away | What is connected stays connected, for days. `online` is false, and after a minute there is a sentence. It tries again all the time, at most half a minute apart |
| The server is away at the start | `starting` until it is there. What the others' addresses are is not stored |
| The cable is pulled, the NAS gets another address | Noticed within 10 seconds |
| The clock jumps | Keys end by the clock of the NAS. The supervisor only starts the program when the clock is right |
| The state cannot be stored | The program goes on with it, says so, and tries again every 5 minutes |
| Storing takes long, for example because the disks have to wake up | Tailscale's code waits, so that a new key is stored before it is used, but all changes of one piece of work together no longer than 12 seconds. The program goes on then, and the newest state is stored behind it. Longer would be dangerous: Tailscale's code holds its locks meanwhile, and ends the program after 35 seconds (`ipnlocal/watchdog.go`) |
| The supervisor does not answer | The same, and after 30 seconds the state counts as not stored |
| Signing out without the server | After 15 seconds the answer is that somebody has to remove the NAS there by hand |
| Tailscale's code hangs | For 3 minutes the program repeats the last status, because Tailscale's code may only be waiting for the store. Then it is silent, and 2 minutes later the supervisor ends it and starts it again: about 5 minutes in all |
| The supervisor is gone, or says something that was not agreed | The program ends |

**Tailnet Lock** has one limit: what the program knows about it is only in its memory, because it cannot write files. So after each start it believes the server once
about who may sign keys. After that it checks everything.

## Memory and size
The program for the NAS has 12.8 MB, the signed file 3.7 MB. While it is on, the unpacked program is in a RAM disk, and next to that it has memory of its own.
Measured with the same code for a PC with 32 bits, in a tailnet of two devices: 6 MB after the start, 9 to 12 MB during and after 100 MB of traffic. A large tailnet
takes more, nobody has measured how much. How fast it is on the NAS, nobody has measured either.

What the supervisor gives to it (`World` in `web/feather-ctl/src/tailscale/mod.rs`), and why:
- `GOMEMLIMIT=64MiB`: from there on Go tidies up more often instead of growing. Not reached in any test.
- `GOGC` stays at its usual 100. With 50, memory was the same, because so little is in use, and the processor of the NAS would only have more to do.
- 128 MB of memory that it can write to (`RLIMIT_DATA`). After the start it has asked for 48 MB, most of which it never touches. Not a limit of addresses: Go reserves
  hundreds of MB of them and uses a small part.
- 64 threads and 256 open files. It had at most 9 and 18. Each call that takes long gets a thread of its own, each connection a file.
- Priority 10, so that copies at home go first.

## Tests
```
bash parts/tailscale/build.sh test                       # the unit tests
bash tests/twin/build.sh part tailscale DIR              # DIR/tailscale.tar.xz for a PC with 32 bits, and DIR/tailscale-world-x86_64
python3 parts/tailscale/walk.py DIR/tailscale.tar.xz DIR/tailscale-world-x86_64 [NAME...]   # as root, 9 minutes for all
```
`walk.py` plays the supervisor against the real program, with the same walls around it as on the NAS, except that the filter of system calls is only there
with a program for 64 bits (`GOARCH=amd64 bash parts/tailscale/build.sh`, then `pack.sh`). It uses network namespaces and changes nothing on the computer.
`V=1` shows every line that the program says. With `QEMU=/path/to/qemu-arm-static` it runs the part as it is for the NAS.
`WORLD=-relay` lets everything go over the relay.

**`tailscale-world`** is a tailnet on one computer: a control server and a relay, both from Tailscale's own tests, and another device, called `phone`. The emulated NAS finds
the computer at 10.0.2.2, the device `phone` finds it at 127.0.0.1, and both have to use the same relay. So the control server tells each of them another address of it.
It is built twice, for PCs (`-x86_64`) and for computers with ARM (`-aarch64`): GitHub runs the emulator on those.
```
tailscale-world [-listen 127.0.0.1] [-nas 10.0.2.2] [-relay] [-log]
```
It prints one line, `{"server":"http://10.0.2.2:PORT","api":"http://127.0.0.1:PORT","peer":"100.64.0.1"}`, with `server` for `feather-ctl tailscale server`, and ends when its standard
input ends. `-relay` allows no direct connections, `-log` shows what Tailscale's code says. Each request to `api` is a POST with a JSON object, and gives one:

| Path | Takes | Does |
| --- | --- | --- |
| `/open` | `url` | opens the link and signs in, as the owner does. `{"ok":true}` |
| `/nodes` | | all devices: `{"nodes":[{"name","address","expires","authorized","state"}]}`. `state`: `here`, `deleted` or `out` |
| `/approval` | `on` | from now on an admin has to allow new devices |
| `/approve` | `name` | allows one |
| `/expire` | `name`, `seconds` | its key ends then. 0: now |
| `/delete` | `name` | removes it from the tailnet |
| `/server` | `on` | stops the control server, or starts it again at the same port |
| `/forward` | `name`, `port` | `{"port":N}`: what connects to 127.0.0.1:N comes out at that TCP port of the device, through the tailnet. For `smbclient` and the page |
| `/try` | `name`, `proto`, `port` | tries `tcp`, `udp` or `icmp`: `{"result":"open"}`, `refused` or `silent`. A UDP port without a program behind it is `silent` too |
| `/path` | `name` | `{"direct":true,"address":"...","active":true}`: whether `phone` reaches it directly or over the relay |

## A new version of Tailscale
The weekly check, `.github/scripts/upstream.py`, proposes it with its `go.mod`, `go.sum` and the Go that it needs. By hand, and for what the check cannot know:
1. With the Go of `build.sh` (`$WORK/go-VERSION-amd64/bin/go`) in this folder: `go get tailscale.com@vX.Y.Z && go mod tidy`. Its `go.mod` says which Go it needs. A new one of that is four lines in
   `build.sh` and one in `go.mod`, with the SHA256 from [go.dev/dl](https://go.dev/dl/?mode=json).
2. `build.sh` asks the new version itself for its switches, so a new feature is left out without doing anything. Compare the size all the same.
3. Look at what has changed in their `cmd/tailscaled/tailscaled.go` and `ipn/prefs.go`: new pieces that `newNode()` needs, new settings that `fixed()` has to switch off.
4. All of the tests above. `walk.py` is the one that finds what does not fit any more.
5. `build.sh modules` lists what is linked in. Whatever is new there has to get into the table below, with a look at its licence. `parts.sh sources` refuses what is not in it.

## Licences
What is linked into the program, with the versions of 1 January 2027. `go.mod` has those of today. Everything is free. Apache-2.0 fits our own code, which is GPL-2.0 or later, under the terms of version 3 of the GPL, so these are the terms of the
program as a whole. The sources and the texts of the licences are in `feathernas-tailscale-NAME-sources.tar` of each release.

| Module | Version | Licence |
| --- | --- | --- |
| Go and its library | 1.27.5 | BSD-3-Clause |
| `filippo.io/edwards25519` | v1.2.0 | BSD-3-Clause |
| `github.com/fxamacker/cbor/v2` | v2.9.3 | MIT |
| `github.com/gaissmai/bart` | v0.29.0 | MIT |
| `github.com/go-json-experiment/json` | v0.0.0-20260820222146-c27c302e5fc3 | BSD-3-Clause |
| `github.com/golang/groupcache` | v0.0.0-20241129210726-2c02b8208cf8 | Apache-2.0 |
| `github.com/hdevalence/ed25519consensus` | v0.2.0 | BSD-3-Clause |
| `github.com/jsimonetti/rtnetlink` | v1.4.2 | MIT |
| `github.com/klauspost/compress` | v1.20.2 | BSD-3-Clause, parts MIT and Apache-2.0 |
| `github.com/mdlayher/netlink` | v1.11.2 | MIT |
| `github.com/mdlayher/socket` | v0.7.0 | MIT |
| `github.com/safchain/ethtool` | v0.7.0 | Apache-2.0 |
| `github.com/tailscale/wireguard-go` | v0.0.0-20261204003109-5d2f71d36889 | MIT |
| `github.com/x448/float16` | v0.8.4 | MIT |
| `go4.org/mem` | v0.0.0-20240501181205-ae6ca9944745 | Apache-2.0 |
| `go4.org/netipx` | v0.0.0-20260823151212-3075585bcbeb | BSD-3-Clause |
| `golang.org/x/crypto` | v0.59.0 | BSD-3-Clause |
| `golang.org/x/exp` | v0.0.0-20260908205506-85c1c2202aba | BSD-3-Clause |
| `golang.org/x/net` | v0.62.0 | BSD-3-Clause |
| `golang.org/x/sync` | v0.25.0 | BSD-3-Clause |
| `golang.org/x/sys` | v0.50.0 | BSD-3-Clause |
| `golang.org/x/term` | v0.48.0 | BSD-3-Clause |
| `golang.org/x/text` | v0.44.0 | BSD-3-Clause |
| `golang.org/x/time` | v0.16.0 | BSD-3-Clause |
| `tailscale.com` | v1.106.8 | BSD-3-Clause |
| list of certificate authorities of Mozilla | see `parts/torrents/build.sh` | MPL-2.0 |

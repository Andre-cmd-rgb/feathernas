# Torrents and the VPN

What it promises, how it is built, and what it cannot do. The names of files and commands are in
[INTERFACES.md](../rootfs/INTERFACES.md#the-vpn-of-the-torrents), the code is in `web/feather-ctl/src/vpn`.

## Two ways, and no third one
The owner chooses once how torrents go out. The choice is one word in one file, and only the owner changes it.

| | Through the VPN | Through the normal network |
|---|---|---|
| Others in the torrent see | an address of the VPN | the address of the home |
| The torrent program lives | in a network of its own, "the room", with the tunnel and nothing else | in the normal network, behind firewall rules for its user |
| If something breaks | nobody is reachable. Torrents wait | |
| It reaches the home or the NAS itself | no | no, except for the router's name server |

**There is no way from one to the other by accident.** Without the word nothing starts. A word that cannot be read counts as "VPN".
It can be changed only while Downloads is off, and each start reads it once and stays with it. A lost key, a deleted setting or signing out leaves the word as it is.

## The room
A network namespace of Linux. Three things make it tight:
1. **There is nothing in it but `lo` and `wg0`.** No rule has to forbid anything, because no other way exists. The kernel makes `wg0` directly in
   the room, but its encrypted packets go out through the network from which it was made. That is how WireGuard was designed.
2. **One door.** Whoever starts the torrent program calls `world::enter()`, as root, right before `chroot` and the change of the user. It
   looks at the room itself and refuses if anything is not as it should be: not there, the normal network in its place, another
   interface in it.
3. **The room is older than the tunnel and outlives it.** It is there as soon as the NAS starts. The service `vpn` may crash, the
   server may change, the key may be wrong: the program stays where it is and reaches nobody.

**When the tunnel comes back**, the torrent program begins anew, because without a tunnel it takes all partners and trackers for unreachable
and would ask some of them again only after an hour.

**Before the tunnel leads to another server**, to another address of the same one, or gets another key, the torrent program ends. The next one has new numbers: the one it tells its partners, and the
one it has in the DHT. So these numbers do not say that two addresses are the same NAS. What can still say it: the same rare torrents
behind both addresses at nearly the same time, the same version of the same program, and a private tracker that knows its members.

Then two nets below that should never catch anything: every 16 seconds the service looks whether a process of the torrent user is outside
of the room, and ends it. And private addresses are unreachable in the tunnel too, except for its name server.

## Setting it up
The NAS needs the WireGuard file of a VPN provider. With Mullvad, on a PC:
1. Open [mullvad.net/account/wireguard-config](https://mullvad.net/account/wireguard-config) and log in with your account number.
2. Platform: **Linux**. Then **Generate key**.
3. Choose a **country**. If you can leave city and server at "All", do that: then the NAS can change the server by itself.
4. **Download file**. It ends with `.conf` or `.zip`.
5. Drop it on the page Downloads.

Use this key only for the NAS, not on another device as well. At Mullvad it counts as one of 5 devices. The steps are from Mullvad's guides of
December 2026. The account number never gets to the NAS.

**What the NAS reads in it:** the private key, address, name server, size of packets, and the servers with their keys. Commands (`PostUp` and so on) are
never run.
**Refused** are a server in the home network, also if a name leads there, files with different keys, and a file that sends only a part through the
VPN. If a server has a name, that name is the only one that is ever looked up outside of the tunnel.
**A zip** is opened by the browser. The NAS keeps up to 32 servers of one country and takes another one by itself when one does not answer.
**On its way to the NAS** the content is sealed, because the page is not encrypted: the NAS makes a key for this one time, and the page closes the file with
it. That helps against somebody who only listens in the Wi-Fi, not against somebody who changes the page on its way.

featherNAS is not made by Mullvad and has nothing to do with them. Their terms allow another WireGuard program together with their files.

## "Is it safe right now?"
The page shows what the NAS knows itself: what is in the room, whether the torrent program is in it, and the last handshake. To say which
address others see, the NAS asks `am.i.mullvad.net` **through the tunnel**: after a new server, at most once an hour, and when you press "Check now". So
Mullvad hears what it knows already. With another provider it is asked only when you press the button.

That question needs TLS. It is done by `ask`, a small C program on mbedTLS in the torrents part. It gets one open connection and one question, becomes
a user of its own, and from then on the kernel ends it if it does more than read, write and compute. It only accepts certificates from
Let's Encrypt. Without it everything works, and only the address is not shown.

## The clock
A WireGuard server refuses a client whose clock is behind its last visit, and certificates have a date. So the tunnel waits until a time server has
set the clock. If none answers for a minute, the clock chip is enough, as long as it is later than the day this system was built.

## Speed
WireGuard uses ChaCha20-Poly1305, and this processor has nothing that helps with it.
**Calculated** from the kernel's assembly: about 850 cycles for 64 bytes of ChaCha20 and 140 for 16 bytes of Poly1305. That is 22 cycles per
byte, so 70 MB/s if the processor did nothing else. The rest of the work, twice through the network code, comes on top.
Encryption and the thread that hands the packets over have the lowest priority, so file copies go first (`kernel/patches/vpn`).

## What it does not hide
- **The VPN provider** sees the address of the home and could see where the traffic goes. Mullvad says that it writes nothing down. It also knows
  how the account was paid.
- **The internet provider** sees that a VPN is used, when, and how much.
- **Whoever watches both ends** can compare times and amounts.
- **The browser** in which you look for torrents is not in this VPN. That web page sees your address, unless the PC has a VPN of its own.
- **A private tracker** knows its members by their login, behind every address.
- **A file** can be dangerous, wherever it comes from.

"Untraceable" would be a promise that nobody can keep.

## Tests
```sh
tests/vpn/run.sh build            # once, on Ubuntu 24.04 or Debian 13. What it needs stands in its head
tests/vpn/run.sh test             # every case. run.sh test server_dies restart: only these
tests/vpn/run.sh broken           # the counter-check
tests/vpn/run.sh cost             # what the tunnel takes away from file copies
tests/vpn/machine.sh test 3        # all of it on a new and empty computer: installs, builds, and runs three times
```

`leaks.py`: the emulated NAS hangs on one cable, and at its other end is a second emulated computer (`world.py`) that plays router, a PC at
home, the internet, a VPN provider with three servers, a tracker and a partner. Four things have to agree that nothing has leaked:
1. **The cable.** QEMU records every frame on it, outside of the NAS. `wire.py` has a short list of what may leave the NAS; everything else
   is a leak, also what nobody has thought of. Its own test is `test_wire.py`.
2. **A counter in the firewall** of the normal network, for every packet of the torrent user.
3. **The world:** neither the tracker nor the partner nor the PC has ever got anything from the address of the home.
4. **The far end of the tunnel:** nobody there was asked for a private address.

**The counter-check.** A test that cannot fail proves nothing. `run.sh broken` takes away what each case is about, and the case has to find
the leak in the recording:

| Taken away | Cases |
|---|---|
| the door: the program starts in the normal network | nothing chosen, a torrent, every way out, the way without VPN |
| the door, from the second start on | program and service killed |
| the only way out: the room gets a second one, a cable into the normal network | room or tunnel deleted |
| the same, and the route of the tunnel goes away as soon as it is not up. So behaves a VPN program without a kill switch | server gone, key refused, cable and address, restart and power cut, update and back, another server, files of others |
| the same, with the router's name server | a silent name server |
| the same, with a way into the home and to every private address, also that of the name server | partners at home, wrong clock, another file or none |
| the unreachable private addresses | private addresses in the tunnel |
| the tunnel is not in the room but in the normal network | the file server |
| a kernel without IPv6 | IPv6 |
| the way can be changed only while Downloads is off, and is read once for each start | the way while the program is unpacked, the way in the last step |
| before another server, address or key the program ends, and the next one has new numbers | other numbers, another address or key, another address after a silence, another server during a start |

`tests/vpn/escape.c` is a torrent program that was taken over: it tries every way out that we could think of.
`parts/torrents/ask/test_ask.py`: good and bad certificates. `tests/test_tool.py`: the seal of the page. `tests/vpn/test_page.py`: files and zips in
the page.

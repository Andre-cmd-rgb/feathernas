# Decisions, and why

Short answers to "why did you not simply ...". Decisions about single programs are in
[rootfs/README.md](../rootfs/README.md#decisions), about signing in [bench/crypto/README.md](../bench/crypto/README.md).

## The project
**Only one model.** Fan, lights, buttons, start program and flash memory differ from box to box, and only this one can
be tested. A system for one model is also small.

**No number without a measurement.** Speeds are only given if they were measured on the real NAS. Results from the
emulator and estimates say what they are.

## Installing and starting
**featherNAS replaces QNAP's system, all of it.** The owner of the project decided this on 25 December 2026. It is a system of its own and not something
beside QTS, so it has to work always: stable, fast, reliable and efficient come before new features. At the end of the installation it lies in the flash
memory, twice, and QTS is gone. The gain: the NAS starts without a disk, and no old system without a password is left on it. The price: QTS only comes
back from the owner's own backup.

**First the disks, then the flash memory.** The installation begins in QTS and puts featherNAS onto the disks. So everything can be tried while QTS is
still the way back, without a serial cable. The flash memory comes [last](roadmap.md#the-last-step-into-the-flash-memory). No real NAS has done that yet.

**U-Boot stays.** Only its settings change. A damaged start program could not be repaired without a serial cable.

**One try per start.** Without a serial cable nobody can see why a system does not start. So a start that is not
confirmed is never repeated by itself: the other version comes first.

**As long as QTS is there, it does not come by itself on a NAS that has worked.** It asks for no password before it erases disks. So
once a version of ours was confirmed, crashes and power cuts only lead from one version to the other. Whoever stands next to the
NAS gets QTS by pulling out both disks. The price: if both versions are broken, somebody has to do that.

**The same system on both disks.** The NAS starts with either of them.

## The system
**One image instead of a normal Linux.** It has to fit into the flash memory twice, so it may have 6.5 MB. That rules out Debian and its relatives. One read-only file is also easier to test, to sign and to undo than a list of packages.

**Everything runs from memory.** So the disks hold only your files and can sleep.

**Updates replace everything, and only after a click.** Nothing changes behind your back, and the version before is
always there. The price: security fixes in any part need a new release of ours. The page shows how old the system is.

**Updates are signed.** The NAS trusts the signature, not the server. A changed download or a server in the wrong hands
cannot put another system on the NAS.

## Disks
**The mirror is the recommended choice.** Most people would rather lose space than files.

**USB and eSATA disks never join the mirror.** A loose cable would break it.

**You type ERASE.** A click is too easy for something that cannot be undone. After the setup you also need your password.

**USB sticks: one folder for each, and what is replaced moves to "Older versions".** Not a folder with a date for each copy, joined by hard links:
all names of such a file are one file, so a change in one folder would change them all. [More](../rootfs/INTERFACES.md#copy-button-and-usb-sticks).

## Sharing files
**ksmbd instead of Samba.** It runs inside the kernel, so data takes fewer detours, and it can use the chip's crypto
engine. On a processor this slow that matters. This comes from reading the code. The two have not been compared
on the NAS yet. The price: a mistake in ksmbd is a mistake in the kernel, so its fixes have to be watched closely.

**Only SMB3, and no guests.** Everything since Windows 8 can do SMB3. Older versions would only be more to attack.

**Folder names are visible to everybody with a login, their content is not.** That is simple and does no harm at home.

**All files belong to one account.** Who may do what is decided for each folder, not for each file.

**The rules of a folder are only on the folder itself.** With an access list on every file, as Windows does it, a file that is moved would
keep its old rights, and new rules for a large folder would take long and could stop half-way. With a list in our settings, an older version
or a lost setting would leave private folders open. This way they are closed then.

## From outside
**No open port.** The page has no encryption and the file server is a part of the kernel. Neither may be where the whole internet can try it.

**Tailscale instead of WireGuard by hand.** The kernel of the NAS has WireGuard, for the torrents. To come in from outside with it, you need an address that the internet can reach, which many homes
do not have any more, and an open port in the router. And a key has to be carried to every phone by hand. Tailscale finds the way through two routers by itself, and adding a phone is a sign-in.
**The price:** a company knows which devices you have and when they are connected, and decides who belongs to your network. Its server never gets your files. Who does not want that company can
run [their own server](guide.md#your-own-server). And the encryption is done by the processor of the NAS, in a program and not in the kernel, which is most likely more work for it. Nobody has measured it yet.

**Tailscale's own code, not one of ours.** How its server and its devices talk changes with each version, and a mistake in it lets strangers in. We only write what is around it.

**In a part without rights, and not in the image.** It is the largest program of all and has the most to do with strangers. So nobody has it who does not want it, it does not take room in the flash
memory, and it can do little if somebody takes it over: no rights and no files. Tailscale's usual program runs as root and changes the firewall, the routes and the
name servers of the system by itself.

**What it does not do.** It is no way through the NAS to the other devices in your home (subnet router) and none into the internet (exit node). It has no SSH of Tailscale, does not put the page on the internet
(Serve, Funnel), takes no files from Tailscale's app (Taildrop), does not open a port in the router, sends no log to Tailscale, and has no IPv6. Each of these would be one more way in or out that
somebody has to understand, and for the page and the folders none is needed.

## The web page
**The button on the front makes you the owner.** A default password would be the same everywhere, and without any
proof, the first one in your network to open the page would own the NAS.

**No encryption for the page.** Browsers do not trust a certificate that a device at home makes for itself, and a real one
needs help from outside. A warning that people learn to click away helps little. If you need a safe way,
use SSH, see [web/README.md](../web/README.md#security), or [Tailscale](guide.md#from-anywhere-with-tailscale), which encrypts all that goes through it.

**No frameworks, nothing from other servers.** The page loads fast, works without the internet, and there
is less that can break or be attacked. The font comes from the NAS itself: two files of 28 KB together, with only the letters of
Western and Central Europe. A browser keeps them, and shows other letters in the font of the device.

**IPv4 only.** Every home network has it. Leaving out IPv6 saves space and half of the attack surface.

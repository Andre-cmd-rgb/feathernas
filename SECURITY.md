# Security

## Report a hole
Please do not open a public issue. Use the private form on GitHub:
**[Report a vulnerability](https://github.com/Andre-cmd-rgb/feathernas/security/advisories/new)**.

Say what you did, what happened, and which version it was (web page, Settings). A short example helps most.
Leave out anything private: passwords, serial numbers, and copies of your flash memory.

There is no promised time for an answer, and no reward.

## What gets fixes
Only the **newest release**. An update always replaces the whole system, so there are no fixes for older versions.
Some parts come from others, such as Linux, ksmbd and BusyBox. If the hole is in one of them, please tell its authors as
well.

## What it is made for
A home network behind a router, with people you mostly trust. **Do not open ports 80 or 445 to the internet.** The NAS
refuses visitors from public addresses, but that is only a safety net. The way in from outside is
[Tailscale](docs/guide.md#from-anywhere-with-tailscale), off until you switch it on.

How the web page defends itself is in [web/README.md](web/README.md#security).

## Known limits
You do not need to report these:

- **While QNAP's system runs, anybody in the same network can erase the disks, without a password.** It is an old
  system with QNAP's default login, and its setup page asks for nothing. The [last step of the installation](docs/install.md#14-into-the-flash-memory)
  removes it, but no real NAS has done that yet. Until then it runs if you start it yourself, if no disk
  with featherNAS is there, if the start program cannot read one (a dying disk: pull it out, or the system comes back at every start), and after a start that nobody confirms on a NAS where featherNAS has never been confirmed. With start settings
  from before v1.0.0 it can also come up after failed starts or a power cut in the middle of a start. So install and repair featherNAS only with a
  cable straight from the PC to the NAS or in a network where you trust everybody. **If a QNAP page appears and you did
  not ask for it, pull the plug** and plug the NAS in again.
- **A disk with a QNAP system next to a featherNAS disk is dangerous.** If QNAP's system starts from it, it erases the
  featherNAS disk without asking.
  [Wipe such a disk on another computer first](docs/install.md#wipe-a-qnap-disk-on-another-computer).
- **The web page is not encrypted.** Whoever can listen in on the network can read the password while you sign in,
  and use your session. Through Tailscale all of it is encrypted on its way.
- **File transfers are signed**, so nobody in the network can change files on the way. A device that cannot sign cannot open the shared
  folders. The owner can switch that off for more speed: Settings, "Sign copies". Then only a device that asks for signatures gets them. The
  files of the others could be changed on their way by somebody who is already in your network. Such a person could also misuse the sign-in of
  **any** device, also of one that still signs, and do on the NAS what its user may do. Leave signatures on in a network that you share with
  people you do not know.
- **Transfers are signed, but not encrypted** unless the PC asks for it. A kernel of your own without the `dataplane` patches never encrypts.
- **The files on the disks are not encrypted.** Whoever has a disk can read it.
- **The first gigabyte of each disk holds password hashes and keys.** Erase the whole disk before you sell it or send
  it back.
- **Passwords for file sharing are stored as NT hashes**, because SMB needs them. Only root can read them, but whoever
  gets them can use them.
- **A taken-over web server can do what you can do on the page**, except erase disks, which needs your password. That includes reading,
  changing and deleting all files in the shared folders, also in folders that you have closed for others.
- **More rights for a whole shared folder count from the next connection.** Less rights count at once: the page ends the connections of whoever
  loses something. If `ksmbd.conf` is changed by hand, whoever is connected keeps the old rights for a whole shared folder
  until they connect again. With the rules of a folder inside it is about one second.
- **A folder that is closed for somebody still shows its name** in the folder above, and a file that got a second name (hard link)
  elsewhere over SSH or with an older version can still be reached through that name.
- **The file server is part of the kernel.** A bad hole in it would open the whole system.
- **The processor is old.** It cannot forbid running data as code, a protection that newer ones have.
- **The file of your VPN crosses your home network once**, when you drop it on the page. The page seals it first, so somebody who only listens
  cannot read the key in it. Somebody who can change the page on its way can take the seal out.
- **The key of the VPN is on the disks**, not encrypted. Whoever has a disk can use the VPN as this NAS, until you remove the device at the provider.
- **A VPN does not make anybody untraceable.** What it hides and what not: [docs/vpn.md](docs/vpn.md#what-it-does-not-hide).
- **Torrents without a VPN** show the internet address of your home to everybody who loads the same thing. A torrent program that was
  taken over cannot reach your PCs or the NAS itself, but that depends on firewall rules, not on a network of its own.
- **With Tailscale, every device that your Tailscale network lets through reaches the sign-in of the NAS:** of the page and of the shared folders, and SSH if there is a
  key for it. A name and a password of the NAS are needed as at home, and the first setup is not possible from there. Who else may come as far as that, you say in the rules at Tailscale.
- **Whoever steals your Tailscale account** can put a device of their own into your network and is then at the same place: before the sign-in, not at the files. They can also throw the NAS out.
  Protect that account with a second factor or a passkey, and give everybody on the NAS a good password.
- **Tailscale's server** knows your account, your devices, their names and addresses, also the internet address of your home, and when they are connected. It does not see what goes between them: that is encrypted from
  device to device, also when a server of Tailscale has to pass it on. But it says which devices belong to your network. In the wrong hands it could add one, which is then before the sign-in of the NAS as well.
- **The link for the sign-in at Tailscale** works for whoever opens it first, and the page that shows it is not encrypted in your home. Somebody who listens there and is faster has the NAS in their own network, before its
  sign-in. The page shows which account it is.
- **The key of the NAS for Tailscale is on the disks**, not encrypted. Whoever has a disk can be this NAS in your Tailscale network, until you remove it from the list of your devices there.
- **A taken-over Tailscale program** has no rights on the NAS: it reaches the sign-in like a device from outside, but no files and no settings. Of the devices in your home it reaches the name server, and the others only by UDP from one port and not at the usual ports of routers, printers and computers: it needs that for a direct connection to one that has Tailscale too. That depends on firewall rules.
  It holds the key of the NAS, though, so it can speak in its name to your other devices in the Tailscale network, as far as your rules there allow.
- **An attacker who controls the update server** cannot install anything, because of the signature. But they can hide new
  versions from you. The page always shows how old your version is.

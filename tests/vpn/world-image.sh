#!/bin/bash
# SPDX-License-Identifier: GPL-2.0-or-later
# Makes the second computer of the leak test: a small Debian 13 with world.py as its first program, all in one archive that the
# kernel unpacks into memory. Needs root, mmdebstrap, debian-archive-keyring, openssl.
#   world-image.sh OUT      makes OUT/vmlinuz, OUT/world.cpio and OUT/tls (certificates and keys of the test, new each time)
set -euo pipefail
here=$(cd "$(dirname "$0")" && pwd) out=$1
mkdir -p "$out"
stamp=$out/packages.done
keys=/usr/share/keyrings/debian-archive-keyring.gpg # apt does not know Debian's keys by itself on Ubuntu
[ -s "$keys" ] || { echo "$keys is missing: apt install debian-archive-keyring" >&2; exit 1; }
if [ ! -e "$stamp" ]; then
	rm -rf "$out/root" "$out/kernel"
	mmdebstrap --keyring="$keys" --variant=minbase --include=python3-minimal,python3,wireguard-tools,iproute2,nftables,dnsmasq-base,openssl,transmission-daemon,kmod,procps,tcpdump,mount \
		--dpkgopt='path-exclude=/usr/share/doc/*' --dpkgopt='path-exclude=/usr/share/man/*' --dpkgopt='path-exclude=/usr/share/locale/*' trixie "$out/root" http://deb.debian.org/debian
	mkdir "$out/kernel"
	chroot "$out/root" apt-get -qq update
	k=$(chroot "$out/root" apt-cache depends linux-image-amd64 | sed -n 's/.*Depends: \(linux-image-[0-9].*\)/\1/p' | head -n 1)
	(cd "$out/kernel" && chroot "$out/root" sh -c "cd /tmp && apt-get -qq download $k" && dpkg-deb -x "$out"/root/tmp/linux-image-*.deb . && rm "$out"/root/tmp/*.deb)
	cp "$out"/kernel/boot/vmlinuz-* "$out/vmlinuz"
	# Only the modules that are needed, and what they need themselves
	m=$(ls "$out"/kernel/usr/lib/modules 2> /dev/null || ls "$out"/kernel/lib/modules)
	from=$out/kernel/usr/lib/modules/$m
	[ -d "$from" ] || from=$out/kernel/lib/modules/$m
	mkdir -p "$out/root/usr/lib/modules/$m"
	cp "$from"/modules.{builtin,builtin.modinfo,order} "$out/root/usr/lib/modules/$m/"
	(cd "$from" && find kernel -path '*net/*' -o -path '*crypto*' -o -path '*virtio*' -o -path '*/lib/*' | grep -E '\.ko' | grep -vE 'drivers/net/(ethernet|wireless|usb|can)|sound|/net/(mac80211|bluetooth|wireless)' |
		cpio -pdm --quiet "$out/root/usr/lib/modules/$m")
	chroot "$out/root" depmod "$m"
	rm -rf "$out"/root/var/lib/apt/lists/* "$out"/root/var/cache/apt/*
	touch "$stamp"
fi

# An authority of the test, and another one that nobody knows
t=$out/tls
rm -rf "$t"; mkdir -p "$t"
for ca in ca foreign; do
	openssl req -x509 -newkey ec -pkeyopt ec_paramgen_curve:secp384r1 -nodes -keyout "$t/$ca.key" -out "$t/$ca.pem" -days 3650 -subj "/CN=test $ca" -addext basicConstraints=critical,CA:TRUE -addext keyUsage=critical,keyCertSign,cRLSign 2> /dev/null
done
cert() { # name, authority, name in it
	openssl req -newkey ec -pkeyopt ec_paramgen_curve:prime256v1 -nodes -keyout "$t/$1.key" -out "$t/csr" -subj "/CN=$3" 2> /dev/null
	openssl x509 -req -in "$t/csr" -CA "$t/$2.pem" -CAkey "$t/$2.key" -days 400 -out "$t/$1.pem" -extfile <(printf 'subjectAltName=DNS:%s\n' "$3") 2> /dev/null
}
cert check ca am.i.mullvad.net
cert strange foreign am.i.mullvad.net

rm -rf "$out/root/tls"; cp -r "$t" "$out/root/tls"
install -m 755 "$here/world.py" "$out/root/world.py"
ln -sf /world.py "$out/root/init"
(cd "$out/root" && find . -xdev ! -path './proc/*' ! -path './sys/*' ! -path './dev/*' | cpio -o -H newc --quiet -R 0:0) > "$out/world.cpio"
ls -l "$out/vmlinuz" "$out/world.cpio"

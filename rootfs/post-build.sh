#!/bin/sh
# SPDX-License-Identifier: GPL-2.0-or-later
# shellcheck disable=SC2044,SC2211 # no spaces in these names, and there is one readelf
# Last changes to the root file system. $1 = target directory. Called by Buildroot
set -eu
t=$1
cd "$t"

cat > etc/feather-release <<X
VERSION=$VERSION
BUILT=$SOURCE_DATE_EPOCH
KERNEL=$KERNEL
BUILDROOT=$BUILDROOT
X
[ -z "$RELEASE" ] || echo "RELEASE=$RELEASE" >> etc/feather-release
if [ -n "$UPDATE_KEY" ]; then echo "$UPDATE_KEY" > etc/feather-update.pub
elif [ -s "$BR2_EXTERNAL_FEATHER_PATH/update.pub" ]; then cp "$BR2_EXTERNAL_FEATHER_PATH/update.pub" etc/feather-update.pub
else rm -f etc/feather-update.pub; echo "WARNING: no update key, this image cannot be updated" >&2; fi
echo "$UPDATE_URL" > etc/feather-update.url

# A way in for whoever builds the image. Published images have none
rm -f usr/share/feather/authorized_keys
if [ -n "$FEATHER_SSH_KEY" ]; then
	case $FEATHER_SSH_KEY in
	ssh-* | ecdsa-* | sk-*) echo "$FEATHER_SSH_KEY" ;;
	*) cat "$FEATHER_SSH_KEY" ;;
	esac > usr/share/feather/authorized_keys
	! grep -q PRIVATE usr/share/feather/authorized_keys || { echo "FEATHER_SSH_KEY is a private key" >&2; exit 1; }
fi

# No account has a password, not even an unusable default one
! cut -d: -f2 etc/shadow | grep -qv '^[*!]*$' || { echo "etc/shadow has a password" >&2; exit 1; }

# Web page and boot tools come from other parts of the project
mkdir -p usr/lib/feather
[ ! -s "$WEB_DIST/featherd" ] || install -m 755 "$WEB_DIST/featherd" usr/bin/featherd
[ ! -s "$WEB_DIST/feather-ctl" ] || install -m 755 "$WEB_DIST/feather-ctl" usr/lib/feather/feather-ctl
# Their configuration. "install" sets the mode, a copy would keep the one of an earlier build
[ ! -d "$WEB_DIST/usr" ] || (cd "$WEB_DIST" && find usr -type f) | while read -r f; do install -D -m 644 "$WEB_DIST/$f" "$f"; done
install -m 644 "$BOOT_DIR/layout.conf" "$BOOT_DIR/uboot-flash.txt" usr/lib/feather/
install -m 755 "$BOOT_DIR/boot-ctl" "$BOOT_DIR/flash-ctl" "$BOOT_DIR/image/rescue-once" "$BOOT_DIR/image/start-guard" usr/lib/feather/

# Which kind of each part this system understands. The part itself is a file of its own, see /usr/lib/feather/part
mkdir -p usr/lib/feather/parts
for f in "$PARTS_DIR"/*/kind; do [ ! -s "$f" ] || { n=${f%/kind}; install -m 644 "$f" "usr/lib/feather/parts/${n##*/}"; }; done

# Only programs that something here calls
for f in mdmon e4crypt e2freefrag filefrag mklost+found logsave uuidd e2undo e4defrag dumpe2fs e2label badblocks e2mmpstatus \
	fsck tune2fs findfs blkid.e2fsprogs mkfs.ext2 mkfs.ext3 mkfs.ext4 fsck.ext2 fsck.ext3 fsck.ext4 chattr.e2fsprogs lsattr.e2fsprogs \
	uuidgen compile_et mk_cmds dbclient gapplication gresource gsettings gobject-query; do
	for d in sbin bin usr/sbin usr/bin; do
		rm -f "$d/$f"
	done
done
rm -f usr/bin/pcre2* usr/bin/gdbus* usr/bin/gio* usr/bin/gi-* usr/bin/glib-* usr/bin/gtester* usr/bin/nl-* usr/bin/genl-* usr/sbin/nl-* usr/sbin/genl-*
# ksmbd-tools installs its example, with /tmp as a share, also as the real configuration
rm -f etc/ksmbd/ksmbd.conf etc/ksmbd/ksmbd.conf.example
rm -rf usr/share/glib-2.0 usr/share/gdb usr/share/nftables usr/share/et usr/share/ss usr/share/bash-completion \
	usr/lib/libnl usr/lib/gio usr/lib/glib-2.0 usr/libexec/gio-launch-desktop usr/share/locale usr/share/udhcpc \
	etc/libnl etc/nftables etc/mdns.d/http.service.example etc/network etc/init.d/S* usr/lib/modules media opt mnt \
	etc/dropbear etc/mke2fs.conf.d
ln -sf ../run/feather/resolv.conf etc/resolv.conf # not in /tmp, where every account may write
mkdir -p etc/dropbear etc/feather srv/data srv/data2 run tmp var root/.ssh
chmod 700 root/.ssh etc/dropbear
chmod 755 var srv etc

# Libraries that no remaining program uses
while :; do
	needed=$(find . -type f -size +0 -exec "$HOST_DIR/bin/"*-buildroot-*-readelf -d {} + 2> /dev/null | sed -n 's/.*(NEEDED).*\[\(.*\)\]/\1/p' | sort -u)
	gone=
	for l in $(find lib usr/lib -name '*.so*' \( -type f -o -type l \)); do
		case ${l##*/} in ld-musl-* | libc.so) continue ;; esac
		so=$("$HOST_DIR/bin/"*-buildroot-*-readelf -d "$l" 2> /dev/null | sed -n 's/.*(SONAME).*\[\(.*\)\]/\1/p')
		echo "$needed" | grep -qxF "${so:-${l##*/}}" && continue
		rm -f "$l"
		gone=1
	done
	[ -n "$gone" ] || break
done

if [ -n "$KERNEL_OUT" ] && [ -s "$KERNEL_OUT/modules.order" ]; then
	make -s -C "$KERNEL_OUT" ARCH=arm INSTALL_MOD_PATH="$t" INSTALL_MOD_STRIP=1 CROSS_COMPILE="${CROSS_COMPILE:-arm-linux-gnueabi-}" modules_install
	rm -f lib/modules/*/build lib/modules/*/source
fi

#!/bin/sh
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
if [ -n "$UPDATE_KEY" ]; then echo "$UPDATE_KEY" > etc/feather-update.pub
elif [ -s "$BR2_EXTERNAL_FEATHER_PATH/update.pub" ]; then cp "$BR2_EXTERNAL_FEATHER_PATH/update.pub" etc/feather-update.pub
else rm -f etc/feather-update.pub; echo "WARNING: no update key, this image cannot be updated" >&2; fi
echo "$UPDATE_URL" > etc/feather-update.url

# Web page and boot tools come from other parts of the project
mkdir -p usr/lib/feather
[ ! -s "$WEB_DIST/featherd" ] || install -m 755 "$WEB_DIST/featherd" usr/bin/featherd
[ ! -s "$WEB_DIST/feather-ctl" ] || install -m 755 "$WEB_DIST/feather-ctl" usr/lib/feather/feather-ctl
install -m 644 "$BOOT_DIR/layout.conf" usr/lib/feather/layout.conf
[ ! -s "$BOOT_CTL" ] || install -m 755 "$BOOT_CTL" usr/lib/feather/boot-ctl

# Only programs that something here calls
rm -f usr/sbin/mdmon sbin/mdmon usr/sbin/e4crypt usr/sbin/e2freefrag usr/sbin/filefrag usr/sbin/mklost+found \
	usr/sbin/logsave usr/sbin/uuidd usr/sbin/e2undo usr/sbin/e4defrag usr/sbin/dumpe2fs usr/sbin/e2label \
	usr/bin/chattr.e2fsprogs usr/bin/uuidgen usr/bin/compile_et usr/bin/mk_cmds usr/bin/dbclient usr/bin/pcre2* \
	usr/bin/gapplication usr/bin/gdbus* usr/bin/gio* usr/bin/glib-* usr/bin/gobject-query usr/bin/gresource \
	usr/bin/gsettings usr/bin/gtester* usr/bin/nl-* usr/bin/genl-* usr/sbin/nl-* usr/sbin/genl-* \
	usr/sbin/mkfs.ext2 usr/sbin/mkfs.ext3 usr/sbin/mkfs.ext4 usr/sbin/fsck.ext2 usr/sbin/fsck.ext3 usr/sbin/fsck.ext4
rm -rf usr/share/glib-2.0 usr/share/gdb usr/share/nftables usr/share/et usr/share/ss usr/share/bash-completion \
	usr/lib/libnl usr/lib/gio usr/lib/glib-2.0 usr/libexec/gio-launch-desktop usr/share/locale usr/share/udhcpc \
	etc/libnl etc/nftables etc/mdns.d/http.service.example etc/network etc/init.d/S* usr/lib/modules media opt mnt \
	etc/dropbear etc/mke2fs.conf.d
mkdir -p etc/dropbear etc/feather srv/data srv/data2 run tmp root/.ssh
chmod 700 root/.ssh etc/dropbear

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

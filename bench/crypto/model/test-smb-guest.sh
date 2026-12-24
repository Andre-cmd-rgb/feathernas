# SPDX-License-Identifier: GPL-2.0-or-later
# shellcheck shell=sh
# Runs ksmbd until the client puts a file called "stop" on the share. Commands for the
# engine model can be sent as files called "poke-<offset>-<value>".
. /test/stats.sh
# Stock ksmbd truncates responses that take longer than 5 s to send, and the emulator is slow
maxio=1MB signing=mandatory encryption=no
for a in $(cat /proc/cmdline); do
	case $a in
	feather.maxio=*) maxio=${a#*=} ;;
	feather.signing=*) signing=${a#*=} ;;
	feather.encryption=*) encryption=${a#*=} ;;
	esac
done
mkdir -p /srv/share /etc/ksmbd /run/ksmbd
chmod 777 /srv/share
cat > /etc/ksmbd/ksmbd.conf <<CONF
[global]
	netbios name = FEATHER
	server signing = $signing
	map to guest = never
	smb2 max read = $maxio
	smb2 max write = $maxio
	smb3 encryption = $encryption
[share]
	path = /srv/share
	read only = no
	valid users = tester
CONF
useradd -M tester 2>/dev/null
ksmbd.adduser -a -p secret tester
ip link set eth0 up
ip addr add 10.0.2.15/24 dev eth0
ip route add default via 10.0.2.2
[ -d /sys/class/ksmbd-control ] || modprobe ksmbd
ksmbd.mountd -n > /tmp/mountd.log 2>&1 &
sleep 3
echo "=== ksmbd ready"
stats
i=0
while [ ! -e /srv/share/stop ] && [ $i -lt 3000 ]; do
	for f in /srv/share/poke-*; do
		[ -e "$f" ] || continue
		IFS=- read -r _ off val <<P
$(basename "$f")
P
		rm -f "$f"
		/test/cesamem "$off" "$val"
		echo "=== poked $off = $val"
		stats
	done
	sleep 1; i=$((i + 1))
done
stats
cat /tmp/mountd.log | tail -5
echo "--- kernel messages"
dmesg | grep -iE "ksmbd|cesa|cmac|WARNING|BUG|DMA-API|INFO:|possible|hung" | grep -v "deferred probe" | tail -40

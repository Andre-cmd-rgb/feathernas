#!/bin/bash
# Runs the finished programs against each other in a made-up system below a temporary folder: the ones for the NAS in the
# emulator, or the ones for this computer as they are. The file list needs qemu 9.2 or newer: older ones do not know the
# call `openat2`, and then that part is left out.
# Needs Linux with qemu-arm-static, curl, python3 and the program of ksmbd-tools. Touches no disk and no service.
#   tests/e2e.sh [FOLDER WITH featherd AND feather-ctl] [ksmbd.tools]
set -eu
# In a mount namespace of our own, the made-up accounts can stand in for the real ones
[ "${1:-}" != inside ] && exec unshare -m --propagation private "$0" inside "$@"
shift
bin=$(realpath "${1:-$(dirname "$0")/../target/armv5te-unknown-linux-musleabi/release}")
tools=${2:-/usr/libexec/ksmbd.tools}
R=$(mktemp -d /tmp/feather-e2e.XXXXXX)
port=18080 url=http://127.0.0.1:18080
pids=
fail() { echo "FAILED: $*"; for l in "$R"/*.log; do echo "== $l"; tail -n 8 "$l"; done; exit 1; }
finish() { for p in $pids; do kill "$p" 2> /dev/null || true; done; rm -rf "$R"; }
trap finish EXIT
chmod 755 "$R"
mkdir -p "$R"/{etc/feather,etc/ksmbd,run/feather/alerts,srv/data,usr/lib/feather,usr/sbin,proc/self,proc/net,sbin,sys/block}
cp "$bin/featherd" "$bin/feather-ctl" "$R/"
cp "$tools" "$R/usr/sbin/ksmbd.adduser"
chmod 755 "$R/featherd" "$R/feather-ctl"
cat > "$R/etc/passwd" <<X
root:x:0:0::/root:/bin/sh
feather:x:990:990::/:/bin/false
feather-files:x:1000:1000::/:/bin/false
nobody:x:65534:65534::/:/bin/false
X
printf 'root:x:0:\nfeather:x:990:\nfeather-files:x:1000:\nfeather-owner:x:1001:\nnogroup:x:65534:\n' > "$R/etc/group"
mount --bind "$R/etc/passwd" /etc/passwd
mount --bind "$R/etc/group" /etc/group
echo feathernas > "$R/etc/hostname"
printf '[global]\n\tforce user = feather-files\n\tforce group = feather-files\n' > "$R/etc/ksmbd/ksmbd.conf"
: > "$R/etc/ksmbd/ksmbdpwd.db"
for f in uptime stat meminfo net/dev; do cat /proc/$f > "$R/proc/$f"; done
: > "$R/proc/self/mountinfo"
mkdir -p "$R/sys/module/ksmbd/parameters"; echo Y > "$R/sys/module/ksmbd/parameters/folder_rules" # as a kernel that knows them
for d in sda sdb; do
	mkdir -p "$R/sys/block/$d/device"
	echo 1953525168 > "$R/sys/block/$d/size"; echo 7 > "$R/sys/block/$d/diskseq"; echo TEST > "$R/sys/block/$d/device/model"
done
script() { { echo '#!/bin/sh'; echo "R=$R"; cat; } > "$R/$1"; chmod 755 "$R/$1"; }
script usr/lib/feather/disks <<'X'
case $1 in
list) echo '{"data":"'$([ -e $R/done ] && echo ok || echo none)'","mode":"","modes":["mirror","single"],"disks":[{"name":"sda","serial":"A","state":"blank","detail":""},{"name":"sdb","serial":"B","state":"foreign","detail":"ntfs"}]}' ;;
setup) echo "$@" >> $R/erased; sleep 1; touch $R/done; echo "20 1 9:1 / /srv/data rw - ext4 /dev/md1 rw" > $R/proc/self/mountinfo ;;
esac
X
for s in settings name network; do echo "echo $s \$* >> \$R/calls" | script usr/lib/feather/$s; done
echo 'echo reboot >> $R/calls' | script sbin/reboot

emu='' files=1
if [ "$(head -c 20 "$bin/featherd" | od -An -tx1 | tr -d ' \n' | tail -c 4)" = 2800 ]; then
	emu='qemu-arm-static -B 0x40000000'
	read -r major minor <<< "$(qemu-arm-static --version | sed -n '1s/.*version \([0-9]*\)\.\([0-9]*\).*/\1 \2/p')"
	[ $((major * 100 + minor)) -ge 902 ] || files=
fi
# shellcheck disable=SC2086 # two words
run() { exec $emu "$R/$1" --root "$R" "${@:2}"; }
run feather-ctl serve > "$R/ctl.log" 2>&1 & ctl=$!
for _ in $(seq 100); do [ -s "$R/run/feather/state.json" ] && break; sleep .1; done
run feather-ctl files > "$R/files.log" 2>&1 & helper=$!
run featherd --listen 127.0.0.1:$port > "$R/web.log" 2>&1 & web=$!
pids="$ctl $web $helper"
jar=$R/jar token=
get() { curl -s -m 60 -b "$jar" -c "$jar" "$url$1"; }
post() {
	local p=$1 a=(); shift
	for x; do a+=(--data-urlencode "$x"); done
	curl -s -m 60 -b "$jar" -c "$jar" -H "Origin: $url" -H "X-Feather-Token: $token" "${a[@]}" "$url$p"
}
is() { case $2 in *"$1"*) echo "ok   $3" ;; *) fail "$3: $2" ;; esac; }
for _ in $(seq 100); do get /api/hello > /dev/null && break; sleep .1; done

[ "$(awk '/^Uid/{print $2 $3 $4}' /proc/$web/status)" = 990990990 ] || fail "featherd still has rights"
echo "ok   featherd runs as user 990, $(awk '/^CapEff/{print "rights " $2}' /proc/$web/status)"
[ "$(stat -c '%a %g' "$R/run/feather/ctl.sock")" = "660 990" ] || fail "socket rights"
[ "$(stat -c '%a %g' "$R/run/feather/files.sock")" = "660 990" ] || fail "rights of the socket for files"
is '"phase":"claim"' "$(get /api/hello)" "first start"
is 'Press the button' "$(post /api/claim name=robin 'password=long enough')" "no login without proof"
is 'not right' "$(post /api/claim name=robin 'password=long enough' code=aaaabbbbccccdddd)" "wrong setup code"
code=$(sed -n 's/^Setup code.*: //p' "$R/ctl.log")
r=$(post /api/claim name=robin 'password=pä$$ w"ord 1' "code=$code")
is '"phase":"setup"' "$r" "setup code from the console"
token=$(echo "$r" | sed 's/.*"token":"\([0-9a-f]*\)".*/\1/')
want=$(printf 'pä$$ w"ord 1' | iconv -t UTF-16LE | openssl dgst -provider legacy -provider default -md4 -binary 2> /dev/null | base64)
is "robin:$want" "$(cat "$R/etc/ksmbd/ksmbdpwd.db")" "real ksmbd.adduser stored exactly this password"
[ "$(stat -c '%a %g' "$R/etc/feather/admin")" = "640 990" ] || fail "rights of the password file"
is '"ok":true' "$(post /api/do a=name a=my-nas)" "name"
is 'data-look="sunset"' "$(curl -s $url/ | gunzip)" "the page has its look from the first line"
is '"ok":true' "$(post /api/do a=look a=midnight)" "another look"
is 'midnight' "$(cat "$R/etc/feather/look")" "it is a setting of the NAS"
is 'data-look="midnight"' "$(curl -s $url/ | gunzip)" "everybody gets it, also without a login"
is '"ok":false' "$(post /api/do a=look a=purple)" "no look that does not exist"
r=$(post /api/do a=disks a=plan a=safe a=sda a=sdb)
is 'ntfs' "$r" "plan lists what is on the disks"
plan=$(echo "$r" | sed 's/.*token\\":\\"\([0-9a-f]*\).*/\1/')
is 'ERASE' "$(post /api/do a=disks a=create a=$plan a=erase s=)" "wrong word"
[ ! -e "$R/erased" ] || fail "erased too early"
is '"ok":true' "$(post /api/do a=disks a=create a=$plan a=ERASE s=)" "erase after confirmation"
is '"state":"run"' "$(get /api/live)" "progress is visible"
sleep 3
is 'setup mirror sda:7 sdb:7' "$(cat "$R/erased")" "the script got exactly the shown disks, with the kernel's number of each"
is '"ok":true' "$(post /api/do a=user a=add a=dad s=12345678)" "second person"
is '"ok":true' "$(post /api/do a=share a=add 'a=Our photos' a=robin=write a=dad=read)" "first folder"
[ "$(stat -c '%a %u %g' "$R/srv/data/Our photos")" = "770 1000 1000" ] || fail "owner of the folder"
if [ "$files" ]; then
	session=$(awk '$6 == "feather" { print $6 "=" $7 }' "$jar")
	python3 "$(dirname "$0")/e2e_files.py" $port "$session" "$token" "$R/srv/data/Our photos" $helper $web || fail "files"
	if setpriv --reuid 65534 --regid 65534 --clear-groups python3 -c 'import socket, sys; socket.socket(socket.AF_UNIX).connect(sys.argv[1])' "$R/run/feather/files.sock" 2> /dev/null; then fail "a stranger can ask for files"; fi
	echo "ok   nobody but the page can ask the helper"
else echo "NOT TESTED: the file list, qemu $major.$minor is too old for it"; fi
is '"ok":true' "$(post /api/do a=setup a=finish)" "end of setup"
if [ "$files" ]; then
	browser=${BROWSER:-}
	for b in chromium-headless-shell chromium google-chrome; do [ -n "$browser" ] || ! command -v $b > /dev/null || browser=$b; done
	if [ -n "$browser" ]; then
		is '"ok":true' "$(post /api/do a=share a=add a=Pictures a=robin=write a=dad=read)" "a folder for the test in the browser"
		python3 "$(dirname "$0")/ui_real.py" "$browser" $url robin 'pä$$ w"ord 1' "$R/srv/data/Pictures" || fail "the page in a browser"
	else echo "NOT TESTED: the page in a browser, there is none"; fi
fi
is 'name apply' "$(cat "$R/calls")" "name is applied"
is 'settings save' "$(cat "$R/calls")" "settings are stored"
is '"ok":true' "$(post /api/do a=network a=fixed a=192.168.7.7/24 a=- a=-)" "fixed address"
sleep 2
is 'network apply' "$(cat "$R/calls")" "the address changes after the answer"
is '192.168.7.7' "$(cat "$R/etc/feather/network")" "the script gets the new address"
is 'out of date' "$(token=0 post /api/do a=power a=off)" "no change without the token"
is 'another page' "$(curl -s -b "$jar" -H 'Origin: http://evil.example' -H "X-Feather-Token: $token" -d a=power -d a=off $url/api/do)" "no change from another page"
is 'name or the address' "$(curl -s -H 'Host: evil.example' $url/)" "no page under a foreign name"
is '"ok":true' "$(post /api/do a=user a=remove a=dad)" "remove a person"
grep -q dad "$R/etc/ksmbd/ksmbdpwd.db" "$R/etc/ksmbd/ksmbd.conf" && fail "dad is still there"
is '"ok":true' "$(post /api/do a=power a=restart)" "restart"
is 'reboot' "$(cat "$R/calls")" "restart reached the system"
is '"ok":true' "$(post /api/login name=robin 'password=pä$$ w"ord 1')" "sign in with the password"
is 'feather-known' "$(cat "$jar")" "the browser is known from now on"
if grep -rq 'long enough\|w"ord\|12345678' "$R"/*.log; then fail "a password is in a log"; fi
echo "ok   no password in a log"
# The numbers for the graphs are written down all the time. What does that cost?
is '"step":2000' "$(get /api/past)" "the last 10 minutes"
[ "$(get /api/past | sed 's/.*"data":"\([^"]*\).*/\1/' | wc -c)" -gt 60 ] || fail "nothing was written down for the graphs: $(get /api/past)"
is '"step":60000' "$(get /api/past/day)" "the last 24 hours"
busy() { awk '{ s += $1 } END { printf "%d", s / 1000 }' /proc/$web/task/*/schedstat; }
sleep 2; graphs=$(busy); sleep 20; graphs=$(($(busy) - graphs))
echo "ok   processor time for the graphs: $graphs us in 20 s, $((graphs / 200000)).$(printf %02d $((graphs % 200000 / 2000))) %, emulator"
[ "$graphs" -lt 200000 ] || fail "the graphs need too much"

if [ "${MEASURE:-}" ]; then
	# Memory of the ARM program itself: qemu puts it at the fixed base given with -B
	mem() {
		local on= rss=0 own=0 a b _
		while read -r a b _; do
			if [[ $a =~ ^([0-9a-f]+)-[0-9a-f]+$ ]]; then
				on=; ((16#${BASH_REMATCH[1]} >= 0x40000000 && 16#${BASH_REMATCH[1]} < 0x140000000)) && on=1
			elif [ "$on" ]; then
				case $a in Rss:) rss=$((rss + b)) ;; Private_*) own=$((own + b)) ;; esac
			fi
		done < "/proc/$1/smaps"
		echo "$rss KB resident, $own KB of it its own"
	}
	for _ in $(seq 200); do get /api/live > /dev/null; done
	echo "memory featherd: $(mem $web)"
	echo "memory feather-ctl: $(mem $ctl)"
	echo "memory feather-ctl files: $(mem $helper)"
	cpu() { awk '{print $14 + $15}' "/proc/$1/stat"; }
	a=$(cpu $web) b=$(cpu $ctl); sleep 10
	echo "processor time in 10 idle seconds: featherd $(($(cpu $web) - a)) ticks, feather-ctl $(($(cpu $ctl) - b)) ticks"
	for p in / /api/hello /api/live /api/state; do
		urls=$(for _ in $(seq 200); do printf '%s ' "$url$p"; done)
		a=$(cpu $web)
		# shellcheck disable=SC2046,SC2086 # many words
		curl -s -b "$jar" -w '%{time_total} %{size_download}\n' $(printf -- '-o /dev/null %s ' $urls) | sort -n | awk -v p="$p" '{t[NR]=$1; s=$2} END{printf "%-11s %5d bytes, median %.2f ms\n", p, s, t[int(NR/2)+1]*1000}'
	done
	echo "page on the wire: $(curl -s -D - -o /dev/null $url/ | wc -c) bytes of header, $(get / | wc -c) of content"
fi
echo "all good"

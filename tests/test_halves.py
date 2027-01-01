#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Every order of events that two halves of a mirror and a new disk can go through, up to a number of steps.

  test_halves.py [STEPS]      default 4: less than a minute. 5: some minutes with 4 processors. Two disks that were just set up, and two from a
                              version without notes, get one step less.
                              Env: ALL=1 these as well get all steps, before a change of the decisions is merged. JOBS, SECONDS (0 = no limit),
                              VERBOSE=1 goes on after a fault, SIDES=both also tries what only has the two bays the other way round,
                              DISKS=FILE another version of the script, to see whether it is found out

The decisions are those of rootfs/overlay/usr/lib/feather/disks itself, run by BusyBox as on the NAS: "start", "changed", "confirmed", "clock" and
"replace". Only md and the disks are made up: small files that behave as md does (number and time in its papers, "AA" or ".", what re-add and
--add do). The clock, the power cuts and what is saved come from here. States that differ only in the size of their numbers count as one.

What must hold after each step, whatever came before:
  erase    a half is only offered for erasing, and "Replace" only takes it, if everything that is on it is also on the disk in use
  mix      two halves only become one again if the one that gets the content has nothing of its own
  same     the same two halves: the same one is in use, as long as neither was used without the other
  newest   if only one of them had a confirmed start since they were together, that one is in use. With a clock that was always right: the one
           that had the last confirmed start
  together a new disk that was filled is still in use after a restart
  free     a half that was never used without the disk in use can come back or be replaced
  stays    a half that must stay does so until a person decides, or until the disk in use has everything
"""
import hashlib
import multiprocessing
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
OVERLAY = os.path.join(HERE, "..", "rootfs", "overlay", "usr", "lib", "feather")
RIGHT, HOUR = 1_900_000_000, 3600

STUBS = r'''
# Some filters without a program of their own, in the ways that the script uses most: starting programs is what takes the time
tr() { [ "$*" = '-d \0' ] || { command tr "$@"; return; }; while read -r l; do echo "$l"; done; }
head() { [ "$*" = '-n 1' ] || { command head "$@"; return; }; read -r l && echo "$l"; }
sed() { [ "$*" = '-n 2p' ] || { command sed "$@"; return; }; read -r l && read -r l && echo "$l"; }
cat() {
	[ $# -gt 0 ] || { while IFS= read -r l; do echo "$l"; done; return 0; }
	for f; do [ -e "$f" ] || return 1; while IFS= read -r l; do echo "$l"; done < "$f"; done
}
wc() {
	[ "$1" = -w ] || { command wc "$@"; return; }
	n=0
	while read -r l; do for w in $l; do n=$((n + 1)); done; done
	echo $n
}
grep() {
	case $# in
	2) case $1 in -c | -qx) ;; *) command grep "$@"; return ;; esac ;;
	3) case $1 in -q | -qx) ;; *) command grep "$@"; return ;; esac
		[ -e "$3" ] || return 2
		[ "$1" = -q ] || { grep "$1" "$2" < "$3"; return; }
		while IFS= read -r l; do
			case $2:$l in in_sync:*in_sync*) return 0 ;; esac
			case $l in "${2#^}"*) return 0 ;; esac
		done < "$3"
		return 1 ;;
	*) command grep "$@"; return ;;
	esac
	n=0
	while IFS= read -r l; do
		case $1$2 in
		-c.) [ -z "$l" ] || n=$((n + 1)) ;;
		-qx*) [ "$l" != "$2" ] || return 0 ;;
		esac
	done
	[ "$1" = -c ] || return 1
	echo $n
	[ $n -gt 0 ]
}
half() { read -r h_name; read -r h_state; read -r h_events; read -r h_time; read -r h_filled; read -r h_numbers; }
examine() {
	[ -e "$T/dev/${1##*/}" ] || return 0
	half < "$T/dev/${1##*/}"
	case $2 in
	'Array UUID') echo M ;; 'Device UUID') echo "$h_name" ;; 'Array State') echo "$h_state" ;; Events) echo "$h_events" ;;
	State) echo clean ;; 'Raid Devices') echo 2 ;; 'Raid Level') echo raid1 ;;
	'Device Role') [ "$h_filled" = -1 ] && echo spare || echo Active ;; 'Recovery Offset') [ "$h_filled" = 1 ] || echo 5 ;;
	esac
}
photo() { # what is on the disks at this moment: that is what a power cut leaves
	{
		for x in "$T"/dev/*2; do [ -e "$x" ] || continue; half < "$x"; echo "half ${x##*/} $h_name $h_state $h_events $h_time $h_filled $h_numbers"; done
		while read -r l; do echo "log $l"; done < "$T/log"
		for x in "$T"/dev/sd?; do while read -r l; do echo "note ${x##*/} $l"; done < "$x"; done
	} > "$T/photo$1"
}
last_used() { half < "$T/dev/$1" && echo "$h_time"; }
put() { printf '%s\n' "$h_name" "$h_state" "$h_events" "$h_time" "$h_filled" "$h_numbers" > "$T/dev/$1"; } # half
date() { case $1 in +%s) echo "$NOW" ;; *) echo then ;; esac; }
stamp() { echo then; }
check_sum() { echo sum; }
disk_name() { [ "$1" != serial ] || { cat "$T/serial.$2"; return; }; echo "Disk $1 (serial number ending in $1)"; }
dd() { # only the notes about the partner are read and written with it, and those of md
	for x; do case $x in if=*) from=${x#if=} ;; of=*) to=${x#of=} ;; esac; done
	case "$*" in
	*of=*)
		read -r writes < "$T/writes"
		writes=$((writes + 1))
		echo $writes > "$T/writes"
		photo "$writes-"
		cat > "$to"
		photo "$writes+" ;;
	*) cat "$from" ;;
	esac
}
member() { mkdir -p "$T/sys/block/md0/md/dev-$1" "$T/sys/block/md0/slaves/$1"; echo "$2" > "$T/sys/block/md0/md/dev-$1/state"; : > "$T/sys/block/md0/md/dev-$1/bad_blocks"; }
mdadm() {
	case "$*" in
	--assemble*)
		n=0 all='' most=0
		for x; do case $x in *sd??) all="$all ${x##*/}" n=$((n + 1)) ;; esac; done
		for x in $all; do half < "$T/dev/$x"; [ "$h_events" -le $most ] || most=$h_events; done
		echo "together$all" >> "$T/log"
		rm -rf "$T/sys/block/md0"
		mkdir -p "$T/sys/block/md0/md" "$T/sys/block/md0/slaves"
		for x in $all; do
			half < "$T/dev/$x"
			[ $n = 2 ] || h_state=. h_numbers="${h_numbers%% *} ${h_numbers%% *}"
			h_events=$((most + 4)) h_time=$NOW
			put "$x"; member "$x" in_sync
		done
		echo clean > "$T/sys/block/md0/md/array_state"
		echo $((2 - n)) > "$T/sys/block/md0/md/degraded"
		echo 2 > "$T/sys/block/md0/md/raid_disks"; echo idle > "$T/sys/block/md0/md/sync_action"; echo raid1 > "$T/sys/block/md0/md/level" ;;
	*--re-add* | *--add*)
		for x; do case $x in *sd??) new=${x##*/} ;; esac; done
		old=$(in_mirror)
		case "$*" in *--re-add*) echo "copy $old $new" >> "$T/log" ;; *) echo "fill $old $new" >> "$T/log" ;; esac
		case "$*" in *--add*) h_name=$NEW h_state=AA h_events=0 h_time=$NOW h_filled=$place h_numbers=2 && put "$new" ;; esac
		half < "$T/dev/$new"; both=${h_numbers%% *}
		half < "$T/dev/$old"; both="$both ${h_numbers%% *}"
		case $both in "0 "*) ;; *" 0") both="0 ${both% *}" ;; *) both="1 2" ;; esac # in the order of the numbers
		h_state=AA h_events=$((h_events + 4)) h_time=$NOW h_numbers="${h_numbers%% *} $both"; put "$old"; most=$h_events
		half < "$T/dev/$new"; h_state=AA h_events=$most h_time=$NOW h_numbers="${h_numbers%% *} $both"
		case "$*" in *--re-add*) h_filled=1; member "$new" in_sync; echo 0 > "$T/sys/block/md0/md/degraded" ;; *) h_filled=$place; member "$new" spare ;; esac
		put "$new" ;;
	esac
}
in_use() { [ -e "$T/sys/block/md0/slaves/${1}2" ]; }
partition() { rm -f "$T/dev/${1}2"; }
clear_front() { rm -f "$T/dev/$1"; }
md_numbers() { half < "$T/dev/$1" && echo "$h_numbers"; }
plan() { n2=100; }
look() { [ ! -e "$T/bays" ] || bays=$(cat "$T/bays"); }
parts() { echo "${1}2"; }
running() { [ "$1" = md0 ] && [ -e "$T/sys/block/md0/md/array_state" ]; }
mount_data() { opened=1; }
gave_up() { :; }
note_failed() { :; }
say_failed() { :; }
say_kept() { :; }
let_go() { :; }
keeps() { return 1; }
source_reads() { return 0; }
remember_kept() { :; }
forget_kept() { :; }
note_catching() { :; }
unfinished() { return 1; }
kept_since() { return 1; }
forget_failed() { :; }
flock() { :; }
sleep() { :; }
main() { # NOW NEW what...: each command, then what is in use and what must stay
	NOW=$1 NEW=$2
	shift 2
	mode=mirror uuid=M uuid2='' place=0
	look
	for what; do
		c=${what%%:*}
		case $c in
		result) result "${what#*:}" ;;
		healthy) : > "$run/healthy" ;;
		late) NOW=${what#*:} ;;
		slow) place=-1 ;; # md gives a new disk its place only after the script has stopped waiting for it
		replace) (replace "${what#*:}") 2> "$T/refused" && echo replaced >> "$T/log" ;;
		*) command_"$c" ;;
		esac
	done
}
result() { # name: what is there now
	photo ".$1"
	inside=$(in_sync)
	echo used $inside >> "$T/log"
	for d in $bays; do in_use "$d" || for x in $(must_stay "$d"); do echo "stays $x" >> "$T/log"; done; done
	echo "result $1" >> "$T/log"
	for x in disks-before counted newer-half alerts/mirror; do [ ! -e "$run/$x" ] || cat "$run/$x" > "$T/run.$1.${x##*/}"; done
}
'''


def script():
    """The functions of "disks" with other paths, and its commands as functions"""
    with open(os.environ.get("DISKS") or os.path.join(OVERLAY, "disks"), encoding="utf-8") as f:
        text = f.read()
    cut = text.index("\nc=${1:-}\n")
    commands = {m[1]: m[2] for m in re.finditer(r"^(start|changed|confirmed|clock|whole)\) *(?:#[^\n]*\n)?(.*?) ;;", text[cut:], re.M | re.S)}
    assert {"start", "changed", "confirmed"} <= set(commands), f"the commands at its end look different than expected: {commands}"
    commands = {"clock": ":", "whole": ":", **commands}
    body = text[text.index("fail() {"):cut].replace("\nlook\n", "\n")
    head = "set -u\nT=/nowhere\nlib=/nowhere run=$T/run conf=$T/etc/data.conf alerts=$T/run/alerts\n. " + os.path.join(HERE, "..", "boot", "layout.conf") + "\nfailed=/nowhere\n"
    for a, b in (("$lib/disk-name", "disk_name"), ("$lib/settings", ":"), ("$lib/looking", "false"), ("/run/feather", "$T/run"), ("/etc/feather", "$T/etc"),
                 ("/sys/class/block", "$T/sys/class"), ("/sys/block", "$T/sys/block"), ("/dev/$", "$T/dev/$"), ('[ -b "$to" ]', '[ -e "$to" ]'), ('[ ! -f "$to" ]', "true"), ("/dev/kmsg", "/dev/null")):
        body = body.replace(a, b)
    commands = "".join(f"command_{name}() {{\n{x}\n}}\n" for name, x in commands.items())
    return head + body + "\n" + STUBS + commands + r'''
while read -r T line; do
	run=$T/run conf=$T/etc/data.conf alerts=$T/run/alerts
	kept=$T/etc/kept catching=$T/etc/catching read_already=$T/run/read
	(main $line) > "$T/out" 2>&1
	echo done
done
'''


# "numbers": md's own number of it, and those of all that were in use together with it when its papers were written
FIELDS = ("name", "state", "events", "time", "filled", "numbers")


class Shell:
    """One BusyBox that has read the script, and does one order after the other, each in a copy of itself"""

    def __init__(self):
        self.dir = tempfile.mkdtemp(dir=ROOM)
        path = os.path.join(self.dir, "script")
        with open(path, "w", encoding="utf-8") as f:
            f.write(script())
        self.p = subprocess.Popen(["busybox", "sh", path], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)

    def ask(self, bays, line, run, used):
        """bays: ((bay, half or None, its notes), ...). run: what is in /run/feather. used: the bays that md uses. Returns {result: ...}, and "1-", "1+"
        ... for what is left if the power fails before or after the first note"""
        t = os.path.join(self.dir, "t")
        shutil.rmtree(t, ignore_errors=True)
        for d in ("dev", "run/alerts", "run/notes", "etc", "sys/block", "sys/class"):
            os.makedirs(os.path.join(t, d))

        def write(name, text):
            with open(os.path.join(t, name), "w", encoding="utf-8") as f:
                f.write(text)

        def read(name):
            try:
                with open(os.path.join(t, name), encoding="utf-8") as f:
                    return f.read()
            except FileNotFoundError:
                return ""
        for d, h, notes in bays:
            os.makedirs(os.path.join(t, "sys/block", d))
            write(f"sys/block/{d}/size", "9000000\n")
            os.makedirs(os.path.join(t, "sys/class", d + "2"))
            write(f"sys/class/{d}2/size", "100\n")
            write("dev/" + d, notes)
            write("serial." + d, f"S{h[0] if h else 'C'}\n")
            if h:
                write(f"dev/{d}2", "".join(f"{x}\n" for x in h))
        write("bays", "".join(d + "\n" for d, _, _ in bays))
        write("writes", "0\n")
        write("log", "")
        for name, text in run:
            write("run/" + name, text)
        if used:
            for d in used:
                os.makedirs(os.path.join(t, f"sys/block/md0/md/dev-{d}2"))
                os.makedirs(os.path.join(t, f"sys/block/md0/slaves/{d}2"))
                write(f"sys/block/md0/md/dev-{d}2/state", "in_sync\n")
                write(f"sys/block/md0/md/dev-{d}2/bad_blocks", "")
            for name, text in (("array_state", "clean"), ("degraded", 2 - len(used)), ("raid_disks", 2), ("sync_action", "idle"), ("level", "raid1")):
                write("sys/block/md0/md/" + name, f"{text}\n")
        self.p.stdin.write(f"{t} {line}\n")
        self.p.stdin.flush()
        assert self.p.stdout.readline() == "done\n", "the script has ended"

        def photo(name):
            halves, notes, log = {}, {}, []
            for x in read("photo" + name).splitlines():
                if x.startswith("log "):
                    log.append(x.split()[1:])
                    continue
                kind, d, text = x.split(" ", 2)
                if kind == "half":
                    w = text.split()
                    halves[d[:-1]] = (w[0], w[1], int(w[2]), int(w[3]), int(w[4]), " ".join(w[5:]))
                else:
                    notes[d] = notes.get(d, "") + text + "\n"
            return halves, notes, [x for x in log if x[0] in ("together", "copy", "fill")]
        out, log = {"out": read("out"), "refused": read("refused"), "replaced": "replaced\n" in read("log")}, []
        for x in read("log").splitlines():
            w = x.split()
            if w[0] != "result":
                log.append(w)
                continue
            out[w[1]] = {"used": next(x[1:] for x in log if x[0] == "used"), "stays": [x[1] for x in log if x[0] == "stays"],
                         "photo": photo("." + w[1]), "said": read(f"run.{w[1]}.mirror"), "run": {n: read(f"run.{w[1]}.{n}") for n in ("disks-before", "counted")}}
            log = []
        for i in range(1, 9):
            for x in "-+":
                if os.path.exists(os.path.join(t, f"photo{i}{x}")):
                    out[f"{i}{x}"] = photo(f"{i}{x}")
        return out


# --- The world: the disks, what is on them, and what the NAS is doing ---

def begin(kind="used"):
    """Two halves that were running together. used: for a while. new: just set up. updated: by a version that wrote no notes. disks: label -> half as in FIELDS. notes: name of the half -> text. on: the NAS, if it
    runs. last: the last confirmed start with each one. choice and stays: what the rules have to remember"""
    text = {"used": "partner M {0} {1} {2} sum\nlast {0} 7 {2} - {1} 7 7 sum\n", "new": "partner M {0} {1} {2} sum\nlast {0} 0 - - {1} 0 0 sum\n", "updated": ""}[kind]
    return {"disks": {x: (x, "AA", 100, RIGHT, 1, f"{n} 0 1") for n, x in enumerate("AB")}, "notes": {"A": text.format("A", "B", RIGHT), "B": text.format("B", "A", RIGHT)},
            "files": {"A": frozenset([0]), "B": frozenset([0])}, "next_file": 1, "clock": "", "wrong": False, "on": None,
            "last": {"A": RIGHT, "B": RIGHT}, "since": {"AB": frozenset()}, "choice": {}, "stays": frozenset()}


NOW = {"": RIGHT + 40 * HOUR, "2000": 946_684_800, "ahead": RIGHT + 200_000_000}
CUTS = ("1-", "1+", "2-", "2+", "3-", "3+", "4+")
STEPS = [("start", x, silent, cut, good) for x in ("A", "B", "C", "AB", "AC", "BC") for silent in ("", *(x if len(x) == 2 else "")) for cut, good in
         [("", True), ("", False), *((c, True) for c in CUTS if not silent and len(x) == 2)]]
STEPS += [("late",), ("file",), ("empty",), ("ahead",), ("right",), ("confirm",), *(("replace", x) for x in ("", "slow", *CUTS))]


# As the last step only what the rules can say something about: two halves that can be read. Everything else is only of use before others
LAST = [x for x in STEPS if x[0] == "start" and len(x[1]) == 2 and not x[2] and not x[3] or x[0] == "late" or x == ("replace", "")]


def name_of(step):
    if step[0] == "begin":
        return {"used": "Two disks that were used together", "new": "Two disks that were just set up", "updated": "Two disks from a version without notes"}[step[1]]
    if step[0] == "start":
        _, x, silent, cut, good = step
        return " and ".join(x) + (" alone" if len(x) == 1 else "") + (f", {silent} silent" if silent else "") + (f", power cut at note {cut}" if cut else "") + ("" if good else ", not confirmed")
    return {"late": "the other one is put in", "file": "a file is saved", "empty": "the battery is empty: every start begins in 2000", "ahead": "the clock is years ahead",
            "right": "the clock is put right", "confirm": "and now confirmed", "replace": "Replace with a new disk" + {"": "", "slow": ", and md is slow"}.get("".join(step[1:]), f", power cut at note {''.join(step[1:])}")}[step[0]]


class Wrong(Exception):
    pass


class Asked(Exception):
    """A question that nobody has answered yet"""


def bay_of(x, labels):
    """A left, B right, the new one where there is room"""
    return {"A": "sda", "B": "sdb", "C": "sda" if "B" in labels else "sdb"}[x]


def step(s, what, known):
    """The next state, or None if this cannot happen now. Raises Wrong, and Asked if the script has to say what it does"""
    kind, on = what[0], s["on"]
    if kind in ("empty", "ahead"):
        clock = {"empty": "2000", "ahead": "ahead"}[kind]
        return None if s["clock"] == clock else {**s, "clock": clock, "wrong": True, "on": None}
    if kind == "file":
        if not on:
            return None
        return {**s, "files": {x: f | {s["next_file"]} if x in on["used"] else f for x, f in s["files"].items()}, "next_file": s["next_file"] + 1}
    s = {**s, "disks": dict(s["disks"]), "notes": dict(s["notes"]), "files": dict(s["files"]), "last": dict(s["last"]), "choice": dict(s["choice"]), "since": dict(s["since"])}
    cut, silent, good, clock, run, used = "", "", True, s["clock"], {}, ()
    if kind == "start":
        _, labels, silent, cut, good = what
        if any(x not in s["disks"] for x in labels):
            return None
        if silent:
            run["silent"] = "sdx 1\n"
        # Confirmed or not, or ended by a power cut: the script does the same until then. So that is one question
        line, result = f"start result:start healthy late:{NOW[clock] + 90} confirmed result:end", "end" if good else "start"
    elif not on:
        return None
    else:
        labels, silent, good, used, result = on["labels"], on["silent"], on["good"], tuple(on["used"]), "end"
        run = dict(on["run"])
        if good:
            run["healthy"] = ""
        if kind == "confirm":
            if good:
                return None
            good, line = True, "healthy confirmed result:end"
        elif kind == "right":
            if not clock:
                return None
            clock = s["clock"] = ""
            line = "clock result:end"
        elif kind == "late":
            other = {"A": "B", "B": "A", "C": "A" if s["choice"].get("AC") or "AC" in s["since"] else "B"}.get(labels)
            if not other:
                return None
            labels, line = "".join(sorted(labels + other)), "changed result:end"
        else:
            if "C" in s["disks"] or len(used) != 1:
                return None
            cut, labels = what[1], used[0] + "C"
            silent, line = "", f"replace:{bay_of('C', labels)} result:end"
            if cut == "slow":
                cut, line = "", "slow " + line
            run.pop("silent", None)
            s["disks"]["C"], s["files"]["C"], s["notes"]["C"] = None, frozenset(), ""
    bays = {x: bay_of(x, labels) for x in labels}
    back = {b: x for x, b in bays.items()}
    question = (tuple((bays[x], s["disks"][x], s["notes"][x]) for x in labels if x != silent), f"{NOW[clock]} C {line}", tuple(sorted(run.items())), tuple(bays[x] for x in used))
    if question not in known:
        raise Asked(question)
    r = known[question]
    if cut and cut not in r:
        return None  # there is no such note
    if "end" not in r:
        raise Wrong(f"nothing: the script has not come to its end: {r['out']}")
    halves, notes, log = r[cut] if cut else r[result]["photo"]
    for op, *who in log:
        who = [back[h[:-1]] for h in who]
        if op == "together" and len(who) == 2 and s["files"][who[0]] != s["files"][who[1]]:
            raise Wrong(f"mix: {who} are started together, but they have different files")
        if op == "copy" and not s["files"][who[1]] <= s["files"][who[0]]:
            raise Wrong(f"mix: {who[1]} is filled from {who[0]}, but it has files of its own")
        if op in ("copy", "fill"):
            s["files"][who[1]] = s["files"][who[0]]
            if s["last"]:
                s["last"][who[1]] = s["last"][who[0]]
            for x in s["disks"]:  # it is another content now: what was known about it and a third one does not count any more
                if x not in who:
                    s["since"].pop("".join(sorted(x + who[1])), None)
                    s["choice"].pop("".join(sorted(x + who[1])), None)
                    s["stays"] = frozenset(p for p in s["stays"] if who[1] not in p)
            s["since"]["".join(sorted(who))] = frozenset()
    for b, h in halves.items():
        s["disks"][back[b]] = h
        s["notes"][back[b]] = notes.get(b, "")
    if s["disks"].get("C", 1) is None:  # the power failed before anything was on it
        for k in ("disks", "files", "notes"):
            del s[k]["C"]
    if cut:  # it may count as used, or not
        s["on"], s["since"] = None, {"".join(sorted(who)): frozenset() for x in log if len(x) == 3 for who in [[back[h[:-1]] for h in x[1:]]]}
        s["choice"] = {}
        s["last"], s["wrong"] = {}, True
        return s
    r_ = r[result]
    used = sorted(back[h[:-1]] for h in r_["used"])
    if not used:
        raise Wrong(f"nothing: nothing is in use: {r['out']}")
    if kind == "replace" and not r["replaced"]:
        raise Wrong(f"replace: a new disk is refused: {r['refused']}")
    if any(x[0] == "fill" for x in log):  # also at a start, if the power had failed in "Replace"
        s["disks"]["C"] = (*s["disks"]["C"][:4], 1, s["disks"]["C"][5])  # it is filled to its end while nobody looks
        used = sorted({*used, "C"})
        run = {**run, **r_["run"], **({"healthy": ""} if good else {})}
        run.pop("mirror", None)
        question = (tuple((bays[x], s["disks"][x], s["notes"][x]) for x in used), f"{NOW[clock]} C whole result:end", tuple(sorted((k, v) for k, v in run.items() if v or k == "healthy")), tuple(bays[x] for x in used))
        if question not in known:
            raise Asked(question)
        r_ = {**known[question]["end"], "stays": []}
        for b, h in r_["photo"][0].items():
            s["disks"][back[b]], s["notes"][back[b]] = h, r_["photo"][1].get(b, "")
    s["on"] = {"labels": labels, "silent": silent, "good": good, "used": used, "run": {k: v for k, v in {**run, **r_["run"]}.items() if v and k != "healthy"}}
    rules(s, what, used, r_, back)
    return s


def rules(s, what, used, r, back):
    on, good = s["on"], s["on"]["good"] or what[0] == "replace"  # a person has chosen the disk in use
    stays = {back[x[:-1]] for x in r["stays"]}
    readable = "".join(x for x in on["labels"] if x != on["silent"])
    out = [x for x in readable if x not in used and s["disks"][x][4]]
    for x in out:
        offered = "erases it" in r["said"]
        if s["files"][x] - s["files"][used[0]] and (x not in stays or offered):
            raise Wrong(f"erase: {x} has files that {used[0]} does not have, and is offered for erasing: {r['said']}")
        if x in stays and offered:
            raise Wrong(f"erase: {x} must stay, but the message says something else: {r['said']}")
        if x in stays and s["disks"][x][1] == "AA" and "C" not in s["disks"]:
            raise Wrong(f"free: {x} was never used without {used[0]}, but can neither come back nor be replaced: {r['said']}")
        if (used[0], x) in s["stays"] and x not in stays:
            raise Wrong(f"stays: {x} had to stay beside {used[0]}, and nobody has decided anything")
        if not r["said"] and what[0] in ("start", "late"):
            raise Wrong(f"message: nobody says anything about {x}, which is left out")
    s["stays"] = frozenset([p for p in s["stays"] if len(used) == 1 or p[0] not in used and p[1] not in used] + [(used[0], x) for x in out if x in stays])
    # Which of two is in use? since: who had a confirmed start without the other one since they were together or have met
    if len(readable) == 2 and out and what[0] == "start":
        x, since, before = out[0], s["since"].get(readable), s["choice"].get(readable)
        # Not the two from a version without notes: after one start alone nobody can know it
        if since == frozenset() and not before and not s["wrong"] and s["disks"][x][1] == "AA" and "C" in readable:
            raise Wrong(f"together: {readable} were in use together until the end, and now {x} is left out: {r['said']}")
        if since in (None, frozenset()) and before and before != used[0]:
            raise Wrong(f"same: {before} was in use the last time, now it is {used[0]}, and nothing has happened in between")
        if since and len(since) == 1 and used[0] not in since:
            raise Wrong(f"newest: only {set(since)} was used since the two have met, but {used[0]} is in use")
        if since and len(since) == 2 and not s["wrong"] and s["last"][used[0]] < s["last"][x]:
            raise Wrong(f"newest: {x} had the last confirmed start, but {used[0]} is in use")
    if good and what[0] in ("start", "confirm", "replace"):
        for x in used:
            if s["last"]:
                s["last"][x] = max(s["last"].values()) + HOUR if x == used[0] else s["last"][used[0]]
    if good:
        for a, b in ("AB", "AC", "BC"):
            if (a in used) != (b in used) and not (a in readable and b in readable) and b in s["disks"]:
                if a + b in s["since"]:  # else the power had failed, and nobody knows
                    s["since"][a + b] |= {x for x in used if x in a + b}
    if len(readable) == 2:
        if r["said"] or readable not in s["choice"]:
            s["choice"][readable] = out[0] if "Restart the NAS, then it uses" in r["said"] else used[0]
        if len(used) == 2:
            s["choice"].pop(readable)
        s["since"][readable] = frozenset()


def words(line):
    """The numbers in a line about a half: its words, [(place, "time" | "events" | ("count", half))]. A note on the disk, or papers from before the start"""
    w = line.split()
    if not w or w[0] == "partner":
        return w, [(4, "message")] if len(w) > 4 else []
    if w[0] == "last":
        first, own, end, out = 2, w[1], len(w) - 1, []
    elif len(w) >= 7:
        first, own, end, out = 4, w[0], len(w), [(2, "events")]
    else:
        return w, []
    out += [(first, ("count", own)), (first + 1, "time")]
    for i in range(first + 3, end - 2, 3):
        out += [(i + 1, ("count", w[i])), (i + 2, ("count", own))]
    return w, [(i, k) for i, k in out if w[i] != "-"]


def small(s):
    """The same state with the smallest numbers, so that equal ones are equal. Only the order counts, and for md's number whether two are one apart.
    What is only for the messages is always the same"""
    before = s["on"]["run"].get("disks-before", "") if s["on"] else ""
    values = {"events": {d[2] for d in s["disks"].values()}, "time": set()}
    for text in (*s["notes"].values(), before):
        for line in text.splitlines():
            w, places = words(line)
            for i, k in places:
                values.setdefault(k, set()).add(int(w[i]))
    new = {"message": {x: RIGHT for x in values.pop("message", ())}}
    for k, v in values.items():
        new[k] = m = {}
        if k == "time":
            for base, part in ((RIGHT, sorted(x for x in v if x < NOW["ahead"] - HOUR)), (NOW["ahead"] - 40 * HOUR, sorted(x for x in v if x >= NOW["ahead"] - HOUR))):
                for i, x in enumerate(part):  # an hour apart at most
                    base += min(x - part[i - 1], HOUR) if i else 0
                    m[x] = base
            continue
        last = at = None
        for x in sorted(v):
            at = (0 if x == 0 else 1) if last is None else at + min(x - last, 6 if k == "events" else 2)
            m[x], last = at, x

    def text(old):
        lines = []
        for line in old.splitlines():
            w, places = words(line)
            for i, k in places:
                w[i] = str(new[k][int(w[i])])
            lines.append(" ".join(w))
        return "".join(x + "\n" for x in lines)
    # What is on them: only which one has something that another one does not have
    kinds = sorted({tuple(sorted(x for x, f in s["files"].items() if n in f)) for n in range(s["next_file"])} - {(), tuple(sorted(s["files"]))})
    order = {x: i for i, x in enumerate(sorted(set(s["last"].values())))}
    return {**s, "disks": {k: (d[0], d[1], new["events"][d[2]], RIGHT, *d[4:]) for k, d in s["disks"].items()}, "notes": {k: text(v) for k, v in s["notes"].items()},
            "files": {x: frozenset([0, *(i + 1 for i, k in enumerate(kinds) if x in k)]) for x in s["files"]}, "next_file": len(kinds) + 1,
            "last": {} if s["wrong"] else {k: order[v] for k, v in s["last"].items()},
            "on": s["on"] and {**s["on"], "run": {**s["on"]["run"], **({"disks-before": text(before)} if before else {})}}}


def key(s):
    def flat(x):
        if isinstance(x, dict):
            return tuple(sorted((k, flat(v)) for k, v in x.items()))
        return tuple(sorted(x)) if isinstance(x, frozenset) else tuple(map(flat, x)) if isinstance(x, (list, tuple)) else x
    k = hashlib.sha1(repr(flat(s)).encode()).digest()
    return k if BOTH else min(k, hashlib.sha1(repr(flat(other_way(s))).encode()).digest())


BOTH = os.environ.get("SIDES") == "both"
SWAP = str.maketrans("AB", "BA")


def other_numbers(text):
    own, *all_ = text.translate(str.maketrans("01", "10")).split()
    return " ".join([own, *sorted(all_)])


def other_way(s):
    """The same, with A and B in each other's place: what was found out for one of the two holds for the other one"""
    def name(x):
        return "".join(sorted(x.translate(SWAP)))

    def text(old):  # the names stand alone, only "AA" is something else. What it has met is a list without an order
        lines = []
        for line in old.splitlines():
            lines.append(" ".join(w.translate(SWAP) if len(w) == 1 else w for w in line.split()))
        return "".join(x + "\n" for x in lines)

    def named(d, value=lambda v: v):
        return {name(k): value(v) for k, v in d.items()}
    on = s["on"]
    return {**s, "disks": named(s["disks"], lambda h: h and (h[0].translate(SWAP), *h[1:5], other_numbers(h[5]))), "notes": named(s["notes"], text), "files": named(s["files"]), "last": named(s["last"]),
            "since": named(s["since"], lambda v: frozenset(map(name, v))), "choice": named(s["choice"], name), "stays": frozenset((name(a), name(b)) for a, b in s["stays"]),
            "on": on and {**on, "labels": name(on["labels"]), "silent": name(on["silent"]), "used": sorted(map(name, on["used"])), "run": {k: text(v) if k != "silent" else v for k, v in on["run"].items()}}}


SHELL = ROOM = None


def answer(question):
    """In a process of its own, with a BusyBox that has read the script"""
    global SHELL
    SHELL = SHELL or Shell()
    return question, SHELL.ask(*question)


def main():
    """In a folder of its own, in memory if there is room, that is gone afterwards"""
    global ROOM
    with tempfile.TemporaryDirectory(prefix="halves-", dir="/dev/shm" if os.access("/dev/shm", os.W_OK) else None, ignore_cleanup_errors=True) as ROOM:
        code = every_order()
    sys.exit(code)


def every_order():
    depth = int(sys.argv[1]) if len(sys.argv) > 1 else 4
    limit = float(os.environ.get("SECONDS", "0"))
    if not shutil.which("busybox"):
        print("SKIPPED: no busybox")
        return 0
    t = time.time()
    first = [(small(begin(x)), (("begin", x),)) for x in ("used", "new", "updated")]
    if not os.environ.get("ALL"):
        first, others = first[:1], first[1:]
    else:
        others = []
    seen, level, wrong, tried, known, late = {key(s) for s, _ in first}, first, {}, 0, {}, False
    with multiprocessing.Pool(int(os.environ.get("JOBS", os.cpu_count()))) as pool:
        for n in range(1, depth + 1):
            following, waiting = [], {}
            if n == 2:  # one step less for these
                level += [x for x in others if key(x[0]) not in seen]
                seen |= {key(s) for s, _ in others}

            def one(s, path, what):
                try:
                    new = step(s, what, known)
                except Wrong as e:
                    wrong.setdefault(str(e).split(":")[0], []).append(((*path, what), str(e)))
                    return
                if new is not None:
                    new = small(new)
                    k = key(new)
                    if k not in seen:
                        seen.add(k)
                        following.append((new, (*path, what)))
            def ask(*x):
                try:
                    one(*x)
                except Asked as e:
                    waiting.setdefault(e.args[0], []).append(x)
            for s, path in level:
                for what in LAST if n == depth else STEPS:
                    tried += 1
                    ask(s, path, what)
            asked = 0
            while waiting and not late:  # an answer can lead to one more question
                now, waiting = waiting, {}
                asked += len(now)
                for q, r in pool.imap_unordered(answer, now, chunksize=4):
                    known[q] = r
                    for x in now[q]:
                        ask(*x)
                    late = limit and time.time() - t > limit
                    if late:
                        pool.terminate()
                        break
            print(f"{n} steps: {len(level)} states, {asked} new questions to the script, {len(following)} new states, {time.time() - t:.0f} s" + (", not finished" if late else ""), flush=True)
            level = following
            if wrong and not os.environ.get("VERBOSE") or late:
                break
    for rule, all_ in wrong.items():
        for path, s in all_[:3]:
            print("FAILED after:\n" + "\n".join(f"  {i}. {name_of(x)}" for i, x in enumerate(path)) + f"\n  {s.strip()}")
        print(f"  {rule}: {len(all_)} orders of events")
    print(f"{tried} orders of events, {len(seen)} different states, {len(known)} runs of the script" + ("" if wrong else ": all rules hold"))
    return bool(wrong)


if __name__ == "__main__":
    main()

#!/bin/bash
# SPDX-License-Identifier: GPL-2.0-or-later
# Builds the program of the part "tailscale": one static file. Without root, and without any compiler but the one that it fetches.
#   parts/tailscale/build.sh            makes $OUT/tailscale and $OUT/cacert.pem
#   parts/tailscale/build.sh world      $OUT/tailscale-world-x86_64 and -aarch64, for the computers that run the tests: their tailnet, see README.md
#   parts/tailscale/build.sh test       the unit tests
#   parts/tailscale/build.sh modules    lists what is linked in, as: name version folder
#   parts/tailscale/build.sh fetch      builds nothing, only fetches all that the sources consist of
# Env: VERSION, WORK, OUT, JOBS, BR2_DL_DIR as for rootfs/build.sh. GOARCH: 386 for the twin in tests/twin, amd64 for walk.py
set -euo pipefail
here=$(cd "$(dirname "$0")" && pwd)
GO=1.27.5 # from https://go.dev/dl/, change all four together, and the line "go" in go.mod
case $(uname -m) in # the computer that builds
x86_64) host=amd64 GO_SHA256=174b28eaedab04ef98bf14ee72d24122d14f66fcde618c76028b61d9f88fff91 ;;
aarch64) host=arm64 GO_SHA256=6646f0fca41f88090aef3ebbfc2b93a80b33c329f16f8a140302809eea0ebbdb ;;
*) echo "There is no compiler for this computer" >&2; exit 1 ;;
esac
GO_SRC_SHA256=72b8bac669666b1a72706f0703babf8936f316183afd4cdc479adb2a59b34779
# What stays of Tailscale, next to what cannot be left out: direct connections without the relay, knowing what is wrong, and Tailnet Lock.
# Its own tool knows everything else by name, also what a new version brings
features=nattraversal,health,tailnetlock
# The authorities that sign certificates, the same as in the part "torrents"
eval "$(grep '^CACERT=[0-9-]* CACERT_SHA256=[0-9a-f]* ' "$here/../torrents/build.sh")"
WORK=${WORK:-$HOME/.cache/feathernas}
OUT=${OUT:-$WORK/out}
dl=${BR2_DL_DIR:-$WORK/dl}
mkdir -p "$WORK" "$OUT" "$dl"
fetch() { # URL FILE SHA256
	[ -s "$dl/$2" ] || { wget -q -O "$dl/$2.new" "$1" && mv "$dl/$2.new" "$dl/$2"; }
	echo "$3  $dl/$2" | sha256sum -c --quiet
}
go=$WORK/go-$GO-$host
if [ ! -x "$go/bin/go" ]; then
	fetch "https://go.dev/dl/go$GO.linux-$host.tar.gz" "go$GO.linux-$host.tar.gz" "$GO_SHA256"
	rm -rf "$go.new"
	mkdir "$go.new"
	tar -C "$go.new" --strip-components=1 -xzf "$dl/go$GO.linux-$host.tar.gz"
	mv "$go.new" "$go"
fi
# Nothing from this computer decides what comes out: no settings, no other compiler, and only modules that go.sum knows
for v in $(env | sed -n 's/^\(GO[A-Z0-9]*\|CGO_[A-Z_]*\)=.*/\1/p'); do [ "$v" = GOARCH ] || [ "$v" = GOPROXY ] || unset "$v"; done
arch=${GOARCH:-arm}
unset GOARCH
export GOROOT=$go GOENV=off GOTOOLCHAIN=local GOWORK=off GOFLAGS="-mod=readonly -modcacherw -trimpath -buildvcs=false" GOSUMDB=off GOTELEMETRY=off CGO_ENABLED=0
export GOPATH=$WORK/go-path GOMODCACHE=$dl/go-modules GOCACHE=$WORK/go-cache GOMAXPROCS=${JOBS:-$(nproc)}
go() { "$GOROOT/bin/go" "$@"; }
cd "$here"
tags=$(go run tailscale.com/cmd/featuretags --min --add=$features)
version=$(go list -m -f '{{.Version}}' tailscale.com)
version=${version#v}
linked() { GOARCH=$arch GOARM=5 go list -deps -tags "$tags" -f '{{with .Module}}{{if not .Main}}{{.Path}} {{.Version}} {{.Dir}}{{end}}{{end}}' . | LC_ALL=C sort -u; }
case ${1:-} in
'')
	# What the owner sees in Tailscale's list of devices, and the server gets to know
	name="-X tailscale.com/version.shortStamp=$version -X tailscale.com/version.longStamp=$version-feathernas"
	GOARCH=$arch GOARM=5 go build -tags "$tags" -ldflags "-s -w -buildid= $name" -o "$OUT/tailscale" .
	fetch "https://curl.se/ca/cacert-$CACERT.pem" "cacert-$CACERT.pem" "$CACERT_SHA256"
	grep -v "^#" "$dl/cacert-$CACERT.pem" > "$OUT/cacert.pem"
	;;
# GitHub builds on PCs and starts the emulator on computers with ARM. The names are those of "uname -m"
world)
	GOARCH=amd64 go build -ldflags "-s -w -buildid=" -o "$OUT/tailscale-world-x86_64" ./world
	GOARCH=arm64 go build -ldflags "-s -w -buildid=" -o "$OUT/tailscale-world-aarch64" ./world
	;;
test)
	go vet -tags "$tags" .
	go vet ./world
	go test -tags "$tags" .
	;;
modules) linked ;;
fetch)
	linked > /dev/null # not "go mod download all": that also fetches what nobody needs, and writes into go.sum
	fetch "https://go.dev/dl/go$GO.src.tar.gz" "go$GO.src.tar.gz" "$GO_SRC_SHA256"
	fetch "https://curl.se/ca/cacert-$CACERT.pem" "cacert-$CACERT.pem" "$CACERT_SHA256"
	;;
*) sed -n '3,9s/^# *//p' "$0"; exit 2 ;;
esac

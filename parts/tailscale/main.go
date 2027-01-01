// Tailscale for featherNAS: brings the NAS into the owner's tailnet. See README.md.
//
// Started by "feather-ctl tailscale run", the supervisor, as a user without rights, in a world that has nothing but this program.
// Descriptor 3 is the interface tailscale0, which root has opened. Descriptor 4 is a socket to the supervisor, see talk.go.
// There is no command line. Variables: GOGC and GOMEMLIMIT of Go, and SSL_CERT_FILE.
//
// SPDX-License-Identifier: GPL-2.0-or-later
package main

import (
	"errors"
	"io"
	"log"
	"net"
	"os"
	"runtime/debug"
	"syscall"

	"golang.org/x/sys/unix"
)

// What the program itself has to say, for the kernel's log
var stderr = os.Stderr

func main() {
	quiet()
	file := os.NewFile(4, "supervisor")
	conn, err := net.FileConn(file)
	if err != nil {
		die("There is no supervisor", err)
	}
	file.Close()
	w := newWire(conn)
	first, err := w.hear()
	if err != nil || first.Start == nil {
		leave(err)
	}
	keep := newStore(first.Start.State, w.say)
	// Each does the same however often it is asked for, so one that waits is enough
	todo := map[string]chan bool{"login": make(chan bool, 1), "logout": make(chan bool, 1)}
	// From here on, this is the only one that reads. It never waits for anything else: Tailscale's code waits for answers about the store
	go func() {
		for {
			o, err := w.hear()
			if err != nil || o.Start != nil || o.Stored != nil && !keep.stored(*o.Stored, o.Error) {
				leave(err)
			}
			if o.Do != nil {
				select {
				case todo[*o.Do] <- true:
				default:
				}
			}
		}
	}()
	n, err := newNode(first.Start, keep, 3)
	if err != nil && keep.lost() {
		die("The supervisor could not store the first key", nil)
	} else if err != nil {
		die("Tailscale could not be started", err)
	}
	n.run(todo, w.say)
}

// leave: the supervisor is gone, which is the normal end, or it has said something else than agreed
func leave(err error) {
	if err == nil || !errors.Is(err, io.EOF) {
		die("The supervisor said something that is not understood", nil)
	}
	os.Exit(0)
}

// die: of errors from elsewhere only the kernel's part is shown. Their texts have addresses in them
func die(what string, err error) {
	if e, ok := errors.AsType[syscall.Errno](err); ok {
		what += ": " + e.Error()
	}
	stderr.WriteString("tailscale: " + what + "\n")
	os.Exit(1)
}

// quiet: what this program writes to descriptor 2 is in the log of the kernel, and people send that log to others. So only `stderr` leads there,
// and for everybody else it is a pipe that nobody reads. Neither waits if it is full. When Go itself ends the program, it also writes to `stderr`:
// the supervisor shows why, without names and addresses, and leaves out the rest
func quiet() {
	log.SetOutput(io.Discard)
	real, err := unix.FcntlInt(2, unix.F_DUPFD_CLOEXEC, 10)
	if err != nil {
		os.Exit(1)
	}
	stderr = os.NewFile(uintptr(real), "stderr")
	debug.SetCrashOutput(stderr, debug.CrashOptions{})
	var p [2]int
	if err := unix.Pipe2(p[:], unix.O_NONBLOCK|unix.O_CLOEXEC); err != nil {
		die("There is no pipe", err)
	}
	for _, fd := range []int{1, 2} {
		if err := unix.Dup3(p[1], fd, 0); err != nil {
			die("There is no pipe", err)
		}
	}
}

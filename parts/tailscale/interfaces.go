// SPDX-License-Identifier: GPL-2.0-or-later

package main

import (
	"bytes"
	"net"
	"net/netip"
	"strings"
	"unsafe"

	"golang.org/x/sys/unix"
	"tailscale.com/net/netmon"
)

// The interfaces with an IPv4 address, asked the old way, over an ordinary socket. Tailscale's code would use netlink, but the sandbox has none:
// it is a large piece of the kernel, and nothing else in this program needs it. Without netlink Tailscale looks every 10 seconds whether
// something has changed, and this is what it then asks

// One line of the kernel's table: a name of 16 bytes, then the address. How long it is depends on the processor
const (
	lineSize  = int(unsafe.Sizeof(unix.Ifreq{}))
	addressAt = unix.IFNAMSIZ + 4 // behind the family and the port
)

// named is one address, and the label it has. An interface with two addresses comes twice
type named struct {
	label string
	ip    netip.Addr
}

func readTable(b []byte) (all []named) {
	for ; len(b) >= lineSize; b = b[lineSize:] {
		label, _, _ := bytes.Cut(b[:unix.IFNAMSIZ], []byte{0})
		all = append(all, named{string(label), netip.AddrFrom4([4]byte(b[addressAt : addressAt+4]))})
	}
	return all
}

// interfaces leaves out `own`, the one of the tunnel: no way to the outside, and that it gets its address is no change of the network
func interfaces(own string) ([]netmon.Interface, error) {
	s, err := unix.Socket(unix.AF_INET, unix.SOCK_DGRAM|unix.SOCK_CLOEXEC, 0)
	if err != nil {
		return nil, err
	}
	defer unix.Close(s)
	// The NAS has one port. 64 is for computers that run the tests
	table := make([]byte, 64*lineSize)
	ask := struct {
		size int32
		to   *byte
	}{int32(len(table)), &table[0]}
	if _, _, e := unix.Syscall(unix.SYS_IOCTL, uintptr(s), unix.SIOCGIFCONF, uintptr(unsafe.Pointer(&ask))); e != 0 {
		return nil, e
	}
	var found []netmon.Interface
	at := map[string]int{}
	for _, n := range readTable(table[:ask.size]) {
		name, _, _ := strings.Cut(n.label, ":") // eth0:1 is a second address of eth0
		if name == own {
			continue
		}
		get := func(what uint) (*unix.Ifreq, error) {
			r, err := unix.NewIfreq(n.label)
			if err == nil {
				err = unix.IoctlIfreq(s, what, r)
			}
			return r, err
		}
		// What fails here has gone in the meantime
		mask, err := get(unix.SIOCGIFNETMASK)
		if err != nil {
			continue
		}
		bits, err := mask.Inet4Addr()
		if err != nil {
			continue
		}
		address := &net.IPNet{IP: n.ip.AsSlice(), Mask: net.IPMask(bits)}
		if i, ok := at[name]; ok {
			found[i].AltAddrs = append(found[i].AltAddrs, address)
			continue
		}
		flags, e1 := get(unix.SIOCGIFFLAGS)
		index, e2 := get(unix.SIOCGIFINDEX)
		mtu, e3 := get(unix.SIOCGIFMTU)
		if e1 != nil || e2 != nil || e3 != nil {
			continue
		}
		at[name] = len(found)
		found = append(found, netmon.Interface{
			Interface: &net.Interface{Index: int(index.Uint32()), MTU: int(mtu.Uint32()), Name: name, Flags: flagsOf(flags.Uint16())},
			AltAddrs:  []net.Addr{address},
		})
	}
	return found, nil
}

func flagsOf(f uint16) (out net.Flags) {
	for _, x := range []struct {
		kernel uint16
		flag   net.Flags
	}{{unix.IFF_UP, net.FlagUp}, {unix.IFF_RUNNING, net.FlagRunning}, {unix.IFF_LOOPBACK, net.FlagLoopback}, {unix.IFF_POINTOPOINT, net.FlagPointToPoint}, {unix.IFF_BROADCAST, net.FlagBroadcast}, {unix.IFF_MULTICAST, net.FlagMulticast}} {
		if f&x.kernel != 0 {
			out |= x.flag
		}
	}
	return out
}

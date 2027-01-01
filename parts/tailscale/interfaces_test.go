// SPDX-License-Identifier: GPL-2.0-or-later

package main

import (
	"net"
	"testing"
)

// The same as Go finds out over netlink
func TestInterfaces(t *testing.T) {
	want, err := net.Interfaces()
	if err != nil {
		t.Skip(err)
	}
	got, err := interfaces("")
	if err != nil {
		t.Fatal(err)
	}
	found := map[string]int{}
	for i, x := range got {
		found[x.Name] = i
	}
	n := 0
	for _, w := range want {
		var v4 []string
		all, _ := w.Addrs()
		for _, a := range all {
			if p, ok := a.(*net.IPNet); ok && p.IP.To4() != nil {
				v4 = append(v4, a.String())
			}
		}
		if len(v4) == 0 {
			continue
		}
		n++
		i, ok := found[w.Name]
		if !ok {
			t.Errorf("%s is missing", w.Name)
			continue
		}
		g := got[i]
		if g.Index != w.Index || g.MTU != w.MTU || g.Flags != w.Flags || len(g.AltAddrs) != len(v4) {
			t.Errorf("%s: %+v, not %+v %v", w.Name, g, w, v4)
			continue
		}
		for j, a := range g.AltAddrs {
			if a.String() != v4[j] {
				t.Errorf("%s: %s, not %s", w.Name, a, v4[j])
			}
		}
	}
	if len(got) != n {
		t.Error("too many:", len(got))
	}
	if left, err := interfaces("lo"); err != nil || len(left) != len(got)-1 {
		t.Error("our own interface is not left out", err)
	}
}

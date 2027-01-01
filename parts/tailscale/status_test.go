// SPDX-License-Identifier: GPL-2.0-or-later

package main

import (
	"net/netip"
	"strings"
	"testing"
	"time"

	"tailscale.com/ipn"
)

func TestStatus(t *testing.T) {
	const url = "https://login.tailscale.com/a/1"
	on := view{state: ipn.Running, known: true, online: true, address: netip.MustParseAddr("100.64.0.2"), name: "nas.tail1234.ts.net.", account: "me@example.org", expires: time.Unix(1900000000, 0)}
	with := func(f func(*view)) view { v := on; f(&v); return v }
	for _, c := range []struct {
		name    string
		v       view
		state   string
		url     bool
		problem string // a part of it
	}{
		{"start", view{}, "starting", false, ""},
		{"start without internet", view{state: ipn.Starting, known: true, away: longAway}, "starting", false, "cannot be reached"},
		{"start without others", view{state: ipn.Starting, known: true, online: true, same: longAway}, "starting", false, "no connection to other devices"},
		{"start takes a moment", view{state: ipn.Starting, known: true, online: true, same: 5 * time.Second}, "starting", false, ""},
		{"first link", view{state: ipn.NeedsLogin, url: url, away: 0}, "login", true, ""},
		{"no link for a long time", view{state: ipn.NeedsLogin, away: time.Hour}, "login", false, "Tailscale's server cannot be reached"},
		{"own server", view{state: ipn.NeedsLogin, away: time.Hour, own: true}, "login", false, "The server cannot be reached"},
		{"refused", view{state: ipn.NeedsLogin, url: url, refused: "too many\ndevices"}, "login", true, "refused the sign-in: too many devices"},
		{"approval", with(func(v *view) { v.state = ipn.NeedsMachineAuth }), "approval", false, ""},
		{"connected", on, "connected", false, ""},
		{"connected, and a link that nobody asked for", with(func(v *view) { v.url = url }), "connected", false, ""},
		{"renewing", with(func(v *view) { v.url, v.renewing = url, true }), "connected", true, ""},
		{"server gone for a short time", with(func(v *view) { v.online, v.away = false, 20*time.Second }), "connected", false, ""},
		{"server gone", with(func(v *view) { v.online, v.away = false, time.Hour }), "connected", false, "cannot be reached"},
		{"key ended", with(func(v *view) { v.state, v.url = ipn.NeedsLogin, url }), "expired", true, "has ended"},
		{"removed", with(func(v *view) { v.state, v.removed = ipn.NeedsLogin, true }), "expired", false, "removed"},
		{"locked", with(func(v *view) { v.locked = true }), "connected", false, "Tailnet Lock"},
		{"not stored", with(func(v *view) { v.lost = true }), "connected", false, "could not store"},
		{"wants logs", with(func(v *view) { v.state, v.mustLog = ipn.Stopped, true }), "stopped", false, "logs"},
		{"out", with(func(v *view) { v.out = true }), "stopped", false, ""},
		{"a link that is none", with(func(v *view) { v.state, v.url = ipn.NeedsLogin, "https://x/\n" }), "expired", false, ""},
		{"a link without end", with(func(v *view) { v.state, v.url = ipn.NeedsLogin, "https://x/"+strings.Repeat("a", 2048) }), "expired", false, ""},
	} {
		s := c.v.status()
		if s.State != c.state || (s.URL != "") != c.url || !strings.Contains(s.Problem, c.problem) || c.problem == "" && s.Problem != "" && s.State != "expired" {
			t.Errorf("%s: %+v", c.name, s)
		}
	}
	if s := on.status(); s != (status{State: "connected", Address: "100.64.0.2", Name: "nas.tail1234.ts.net", Account: "me@example.org", Expires: 1900000000, Online: true}) {
		t.Errorf("%+v", s)
	}
	on.expires = time.Time{}
	if s := on.status(); s.Expires != 0 {
		t.Error("a key without an end has one")
	}
}

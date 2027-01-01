// SPDX-License-Identifier: GPL-2.0-or-later

package main

import (
	"net/netip"
	"strings"
	"time"

	"tailscale.com/ipn"
)

// status is what the page shows
type status struct {
	State   string `json:"state"`   // starting, login, approval, connected, expired, stopped
	URL     string `json:"url"`     // where the owner signs in
	Address string `json:"address"` // of the NAS in the tailnet
	Name    string `json:"name"`
	Account string `json:"account"`
	Expires int64  `json:"expires"` // when the owner has to sign in again, in seconds since 1970. 0: never
	Online  bool   `json:"online"`  // there is a connection to the server now
	Problem string `json:"problem"`
}

// view is what Tailscale's code knows, as far as the page needs it
type view struct {
	state    ipn.State
	known    bool // the NAS has been signed in, and has a key from then
	removed  bool // the server does not know that key any more
	locked   bool // the tailnet has Tailnet Lock, and nobody has signed the key of the NAS
	mustLog  bool // the tailnet takes only devices that send logs to Tailscale
	address  netip.Addr
	name     string
	account  string
	expires  time.Time
	url      string
	renewing bool // the owner has asked for a link although the NAS is connected
	online   bool
	away     time.Duration // since when there is no connection to the server
	same     time.Duration // since when the state is the same
	own      bool          // the owner has a server of their own
	refused  string        // what the server said against the sign-in
	lost     bool          // the supervisor could not store the newest state
	out      bool          // signed out. Nothing will come after that
}

// After that the page says that the server cannot be reached. Shorter gaps are normal
const longAway = time.Minute

func (v view) status() status {
	if v.out {
		return status{State: "stopped"}
	}
	s := status{State: "starting", Account: printable(v.account, 128), Online: v.online}
	switch v.state {
	case ipn.NeedsLogin:
		// Who was in once has to be told that the NAS is not reachable any more. Also after a restart, when nobody knows what was before
		s.State = "login"
		if v.known {
			s.State = "expired"
		}
		s.URL = v.url
	case ipn.NeedsMachineAuth:
		s.State = "approval"
	case ipn.Stopped:
		s.State = "stopped"
	case ipn.Running:
		s.State = "connected"
		if v.renewing {
			s.URL = v.url
		}
	}
	if len(s.URL) > 2048 || printable(s.URL, 2048) != s.URL {
		s.URL = ""
	}
	if s.State != "login" {
		if v.address.Is4() {
			s.Address = v.address.String()
		}
		s.Name = printable(strings.TrimSuffix(v.name, "."), 253)
		if !v.expires.IsZero() {
			s.Expires = max(v.expires.Unix(), 1)
		}
	}
	s.Problem = v.problem(s.State)
	return s
}

// problem: one sentence, the most important one
func (v view) problem(state string) string {
	server := "Tailscale's server"
	if v.own {
		server = "The server"
	}
	switch {
	case v.mustLog:
		return "This tailnet only takes devices that send logs to Tailscale. featherNAS does not do that."
	case v.refused != "" && (state == "login" || state == "expired"):
		return server + " has refused the sign-in: " + printable(v.refused, 200)
	case v.lost:
		return "The NAS could not store its sign-in. After a restart it may have to be signed in again."
	case !v.online && v.away >= longAway:
		return server + " cannot be reached. The NAS keeps trying."
	case state == "expired" && v.removed:
		return "This NAS has been removed from the tailnet."
	case state == "expired":
		return "The sign-in of this NAS has ended."
	case v.locked:
		return "This tailnet uses Tailnet Lock. Sign this NAS on one of the devices that may do that."
	case state == "starting" && v.online && v.same >= longAway:
		return "The NAS has no connection to other devices yet."
	}
	return ""
}

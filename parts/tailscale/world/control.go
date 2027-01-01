// SPDX-License-Identifier: GPL-2.0-or-later

package main

import (
	"bytes"
	"context"
	"encoding/json"
	"fmt"
	"io"
	"net"
	"net/http"
	"net/netip"
	"slices"
	"strings"
	"sync"
	"time"

	"tailscale.com/tailcfg"
	"tailscale.com/tsnet"
	"tailscale.com/tstest/integration/testcontrol"
	"tailscale.com/types/key"
)

// The name of the other device. It never needs an admin
const phone = "phone"

// world is the control server around testcontrol, which knows how devices sign in, but not that one is thrown out, signs out, or has to wait. And it
// tells all others of a new key as soon as somebody asks for a link. So who is in the tailnet is decided here, and each device is told by stream()
type world struct {
	control *testcontrol.Server
	address string                           // where it listens
	relay   func(ip string) *tailcfg.DERPMap // the relay, under this address
	own     string                           // the address of this computer for the phone
	nas     string                           // and for all others
	peer    *tsnet.Server

	mu       sync.Mutex
	approval bool                      // new devices need one
	seen     map[key.NodePublic]string // what has become of each key that has signed in
	changed  chan struct{}             // closed at each change, and then there is a new one
	line     *line                     // nil: switched off
}

const (
	here    = "here"
	deleted = "deleted" // by an admin
	out     = "out"     // signed out by itself
)

// line is the listener of the control server. Switching it off also cuts the connections that are there
type line struct {
	net.Listener
	mu    sync.Mutex
	conns map[net.Conn]bool
}

func (l *line) Accept() (net.Conn, error) {
	c, err := l.Listener.Accept()
	if err == nil {
		l.mu.Lock()
		l.conns[c] = true
		l.mu.Unlock()
	}
	return c, err
}

func (w *world) serve(on bool) error {
	w.mu.Lock()
	defer w.mu.Unlock()
	if !on {
		if w.line != nil {
			w.line.Close()
			w.line.mu.Lock()
			for c := range w.line.conns {
				c.Close()
			}
			w.line.mu.Unlock()
			w.line = nil
		}
		return nil
	}
	if w.line != nil {
		return nil
	}
	l, err := net.Listen("tcp", w.address)
	if err != nil {
		return err
	}
	w.address = l.Addr().String() // the same port the next time
	w.line = &line{Listener: l, conns: map[net.Conn]bool{}}
	go http.Serve(w.line, w.control)
	return nil
}

// update stores a device and wakes all streams. With w.mu held, like everything here that changes one
func (w *world) update(n *tailcfg.Node) {
	w.control.UpdateNode(n)
	w.wake()
}

func (w *world) wake() {
	close(w.changed)
	w.changed = make(chan struct{})
}

// before sees each request of a device before testcontrol does
func (w *world) before(r *http.Request) (int, string, string) {
	if r.URL.Path != "/machine/map" && r.URL.Path != "/machine/register" {
		return 0, "", ""
	}
	body, err := io.ReadAll(r.Body)
	if err != nil {
		return 400, "", "unreadable"
	}
	r.Body = io.NopCloser(bytes.NewReader(body))
	var q struct {
		NodeKey key.NodePublic
		Expiry  time.Time // only when registering. In the past: signs out
	}
	if json.Unmarshal(body, &q) != nil || q.NodeKey.IsZero() {
		return 400, "", "not understood"
	}
	w.mu.Lock()
	defer w.mu.Unlock()
	n := w.control.Node(q.NodeKey)
	switch {
	case r.URL.Path == "/machine/register":
		if n != nil && !q.Expiry.IsZero() && q.Expiry.Before(time.Now()) {
			w.seen[q.NodeKey] = out
			n.KeyExpiry = time.Now().Add(-time.Hour)
			w.update(n)
		}
	case w.seen[q.NodeKey] == deleted:
		return 404, "", "node not found" // this is how a device learns of it
	case w.seen[q.NodeKey] == "" && n != nil:
		// A new key, and somebody has signed in. If it follows another one, testcontrol has copied everything from there
		w.seen[q.NodeKey] = here
		n.KeyExpiry = time.Now().Add(180 * 24 * time.Hour).Truncate(time.Second)
		n.MachineAuthorized = !w.approval || first(n.Name) == phone
		w.update(n)
	}
	return 0, "", ""
}

// stream tells a device about itself and the others, at once and after each change
func (w *world) stream(ctx context.Context, to testcontrol.MapStreamWriter, q *tailcfg.MapRequest) {
	if !q.Stream {
		// It only tells us something about itself
		w.mu.Lock()
		defer w.mu.Unlock()
		if n := w.control.Node(q.NodeKey); n != nil && !q.ReadOnly {
			n.DiscoKey, n.Endpoints, n.Cap = q.DiscoKey, slices.DeleteFunc(q.Endpoints, func(e netip.AddrPort) bool { return e.Addr().Is6() }), q.Version
			if h := q.Hostinfo; h != nil {
				n.Hostinfo = h.View()
				if h.NetInfo != nil && h.NetInfo.PreferredDERP != 0 {
					n.HomeDERP = h.NetInfo.PreferredDERP
				}
			}
			w.update(n)
		}
		to.SendMapMessage(&tailcfg.MapResponse{})
		return
	}
	alive := time.NewTicker(50 * time.Second)
	defer alive.Stop()
	for {
		w.mu.Lock()
		changed, state := w.changed, w.seen[q.NodeKey]
		w.mu.Unlock()
		m, err := w.control.MapResponse(q)
		if state != here || err != nil || m == nil {
			return // it asks again, and then it gets to know why
		}
		w.mu.Lock()
		m.Peers = slices.DeleteFunc(m.Peers, func(p *tailcfg.Node) bool { return w.seen[p.Key] != here })
		w.mu.Unlock()
		m.DERPMap = w.relay(w.nas)
		if first(m.Node.Name) == phone {
			m.DERPMap = w.relay(w.own)
		}
		m.ControlTime = new(time.Now())
		if to.SendMapMessage(m) != nil {
			return
		}
	wait:
		for {
			select {
			case <-ctx.Done():
				return
			case <-changed:
				break wait
			case <-alive.C:
				if to.SendMapMessage(&tailcfg.MapResponse{KeepAlive: true}) != nil {
					return
				}
			}
		}
	}
}

func first(name string) string { s, _, _ := strings.Cut(name, "."); return s }

// node finds the newest device with this name, except those that are gone. With w.mu held
func (w *world) node(name string) (*tailcfg.Node, error) {
	var found *tailcfg.Node
	for _, n := range w.control.AllNodes() {
		if w.seen[n.Key] == here && first(n.Name) == name && (found == nil || n.ID > found.ID) {
			found = n
		}
	}
	if found == nil {
		return nil, fmt.Errorf("there is no device %q", name)
	}
	return found, nil
}

// change does something with a device
func (w *world) change(name string, f func(*tailcfg.Node)) (any, error) {
	w.mu.Lock()
	defer w.mu.Unlock()
	n, err := w.node(name)
	if err != nil {
		return nil, err
	}
	f(n)
	w.update(n)
	return map[string]any{"ok": true}, nil
}

func (w *world) ip(name string) (netip.Addr, error) {
	w.mu.Lock()
	defer w.mu.Unlock()
	n, err := w.node(name)
	if err != nil {
		return netip.Addr{}, err
	}
	return n.Addresses[0].Addr(), nil
}

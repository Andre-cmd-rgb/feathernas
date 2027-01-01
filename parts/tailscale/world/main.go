// A tailnet on one computer, for the tests: a control server, a relay, and another device. Never part of what is shipped. See ../README.md.
//
//	world [-listen 127.0.0.1] [-nas 10.0.2.2] [-relay] [-log]
//
// Prints one line of JSON as soon as everything runs: {"server":"http://10.0.2.2:PORT","api":"http://127.0.0.1:PORT","peer":"100.64.0.1"}.
// Ends when its standard input ends, so never later than who started it.
//
// SPDX-License-Identifier: GPL-2.0-or-later
package main

import (
	"context"
	"crypto/tls"
	"encoding/json"
	"errors"
	"flag"
	"fmt"
	"io"
	"log"
	"net"
	"net/http"
	"net/http/httptest"
	"net/netip"
	"os"
	"slices"
	"strings"
	"syscall"
	"time"

	"tailscale.com/derp/derpserver"
	"tailscale.com/envknob"
	"tailscale.com/ipn"
	"tailscale.com/tailcfg"
	"tailscale.com/tsnet"
	"tailscale.com/tstest/integration/testcontrol"
	"tailscale.com/types/key"
	"tailscale.com/types/logger"
)

const domain = "tail1234.ts.net"

// What the tests can ask for. Everything is a POST with one object, and gives one
type ask struct {
	URL     string `json:"url"`
	Name    string `json:"name"`
	On      bool   `json:"on"`
	Seconds int64  `json:"seconds"`
	Proto   string `json:"proto"`
	Port    uint16 `json:"port"`
}

type device struct {
	Name       string `json:"name"`
	Address    string `json:"address"`
	Expires    int64  `json:"expires"`
	Authorized bool   `json:"authorized"`
	State      string `json:"state"`
}

func (w *world) answers() map[string]func(context.Context, ask) (any, error) {
	type m = map[string]any
	return map[string]func(context.Context, ask) (any, error){
		// Opens a link and signs in, as the owner does in the browser
		"/open": func(_ context.Context, a ask) (any, error) { return m{"ok": w.control.CompleteAuth(a.URL)}, nil },
		"/nodes": func(context.Context, ask) (any, error) {
			all := []device{}
			w.mu.Lock()
			defer w.mu.Unlock()
			for _, n := range w.control.AllNodes() {
				if s := w.seen[n.Key]; s != "" {
					all = append(all, device{n.Name, n.Addresses[0].Addr().String(), n.KeyExpiry.Unix(), n.MachineAuthorized, s})
				}
			}
			return m{"nodes": all}, nil
		},
		// From now on, an admin has to allow new devices, or not any more
		"/approval": func(_ context.Context, a ask) (any, error) {
			w.mu.Lock()
			defer w.mu.Unlock()
			w.approval = a.On
			return m{"ok": true}, nil
		},
		"/approve": func(_ context.Context, a ask) (any, error) {
			return w.change(a.Name, func(n *tailcfg.Node) { n.MachineAuthorized = true })
		},
		// The key of a device ends in so many seconds. 0: now
		"/expire": func(_ context.Context, a ask) (any, error) {
			at := time.Now().Add(time.Duration(a.Seconds) * time.Second).Truncate(time.Second)
			if a.Seconds == 0 {
				at = at.Add(-time.Minute)
			}
			return w.change(a.Name, func(n *tailcfg.Node) { n.KeyExpiry = at })
		},
		"/delete": func(_ context.Context, a ask) (any, error) {
			return w.change(a.Name, func(n *tailcfg.Node) { w.seen[n.Key] = deleted })
		},
		// Switches the control server off or on. The relay stays
		"/server": func(_ context.Context, a ask) (any, error) { return m{"ok": true}, w.serve(a.On) },
		// A port of this computer that leads to one of a device
		"/forward": func(_ context.Context, a ask) (any, error) {
			l, err := net.Listen("tcp", "127.0.0.1:0")
			if err != nil {
				return nil, err
			}
			go func() {
				for {
					c, err := l.Accept()
					if err != nil {
						return
					}
					go w.forward(c, a.Name, a.Port)
				}
			}()
			return m{"port": l.Addr().(*net.TCPAddr).Port}, nil
		},
		"/try": func(ctx context.Context, a ask) (any, error) {
			ip, err := w.ip(a.Name)
			if err != nil {
				return nil, err
			}
			r, err := w.try(ctx, ip, a.Proto, a.Port)
			return m{"result": r}, err
		},
		// How the other device reaches this one
		"/path": func(ctx context.Context, a ask) (any, error) {
			ip, err := w.ip(a.Name)
			if err != nil {
				return nil, err
			}
			lc, err := w.peer.LocalClient()
			if err != nil {
				return nil, err
			}
			st, err := lc.Status(ctx)
			if err != nil {
				return nil, err
			}
			for _, p := range st.Peer {
				if slices.Contains(p.TailscaleIPs, ip) {
					return m{"direct": p.CurAddr != "", "address": p.CurAddr, "active": p.Active}, nil
				}
			}
			return nil, errors.New("the other device does not know it")
		},
	}
}

func (w *world) forward(c net.Conn, name string, port uint16) {
	defer c.Close()
	ip, err := w.ip(name)
	if err != nil {
		return
	}
	ctx, cancel := context.WithTimeout(context.Background(), 30*time.Second)
	defer cancel()
	far, err := w.peer.Dial(ctx, "tcp", netip.AddrPortFrom(ip, port).String())
	if err != nil {
		return
	}
	defer far.Close()
	ended := make(chan struct{})
	half := func(to, from net.Conn) {
		io.Copy(to, from)
		if x, ok := to.(interface{ CloseWrite() error }); ok {
			x.CloseWrite()
		}
		ended <- struct{}{}
	}
	go half(far, c)
	go half(c, far)
	<-ended
	<-ended
}

// try: open (there was an answer), refused (by the other side), or silent
func (w *world) try(ctx context.Context, ip netip.Addr, proto string, port uint16) (string, error) {
	ctx, cancel := context.WithTimeout(ctx, 5*time.Second)
	defer cancel()
	verdict := func(err error) (string, error) {
		var timeout net.Error
		switch {
		case err == nil:
			return "open", nil
		case errors.Is(err, syscall.ECONNREFUSED), strings.Contains(err.Error(), "connection refused"), strings.Contains(err.Error(), "connection was refused"):
			return "refused", nil
		case errors.Is(err, context.DeadlineExceeded), errors.As(err, &timeout) && timeout.Timeout(), strings.Contains(err.Error(), "deadline exceeded"):
			return "silent", nil
		}
		return "", err
	}
	switch proto {
	case "tcp":
		c, err := w.peer.Dial(ctx, "tcp", netip.AddrPortFrom(ip, port).String())
		if err == nil {
			c.Close()
		}
		return verdict(err)
	case "udp":
		c, err := w.peer.Dial(ctx, "udp", netip.AddrPortFrom(ip, port).String())
		if err != nil {
			return verdict(err)
		}
		defer c.Close()
		c.SetDeadline(time.Now().Add(3 * time.Second))
		if _, err := c.Write([]byte("?")); err != nil {
			return verdict(err)
		}
		_, err = c.Read(make([]byte, 1500))
		return verdict(err)
	case "icmp":
		lc, err := w.peer.LocalClient()
		if err != nil {
			return "", err
		}
		r, err := lc.Ping(ctx, ip, tailcfg.PingICMP)
		if err == nil && r.Err != "" {
			err = errors.New(r.Err)
		}
		return verdict(err)
	}
	return "", fmt.Errorf("unknown: %q", proto)
}

func main() {
	listen := flag.String("listen", "127.0.0.1", "address of this computer on which the control server and the relay listen")
	nas := flag.String("nas", "10.0.2.2", "address under which the NAS reaches them. This is the one in QEMU's own network")
	relay := flag.Bool("relay", false, "never connect directly, only over the relay")
	talk := flag.Bool("log", false, "the log of the other device to the error output")
	flag.Parse()
	log.SetFlags(0)
	logf := logger.Discard
	if *talk {
		logf = func(f string, a ...any) { log.Printf(time.Now().Format("15:04:05 ")+f, a...) }
	}
	// Nothing here has anything to do with the internet
	for _, v := range []string{"HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy"} {
		os.Unsetenv(v)
	}
	envknob.SetNoLogsNoSupport()
	if *relay {
		envknob.Setenv("TS_DEBUG_ALWAYS_USE_DERP", "true")
	}
	must := func(err error) {
		if err != nil {
			log.Fatal("world: ", err)
		}
	}

	l, err := net.Listen("tcp", *listen+":0")
	must(err)
	station := httptest.NewUnstartedServer(derpserver.Handler(derpserver.New(key.NewNode(), logger.Discard)))
	station.Listener.Close()
	station.Listener = l
	station.Config.TLSNextProto = map[string]func(*http.Server, *tls.Conn, http.Handler){} // no HTTP/2, the relay takes over the connection
	station.Config.ErrorLog = log.New(io.Discard, "", 0)
	station.StartTLS()
	relayPort := l.Addr().(*net.TCPAddr).Port
	w := &world{address: *listen + ":0", own: *listen, nas: *nas, seen: map[key.NodePublic]string{}, changed: make(chan struct{})}
	// The same relay has one address for the NAS and another for the device here: in the emulator this computer is 10.0.2.2, and nobody here knows that
	// address. In a real tailnet, all get the same map. But the control server is ours, so nothing on this computer has to change, and nobody needs root
	w.relay = func(ip string) *tailcfg.DERPMap {
		n := &tailcfg.DERPNode{Name: "1a", RegionID: 1, HostName: ip, IPv4: ip, IPv6: "none", STUNPort: -1, DERPPort: relayPort, InsecureForTests: true}
		return &tailcfg.DERPMap{OmitDefaultRegions: true, Regions: map[tailcfg.DERPRegionID]*tailcfg.DERPRegion{1: {RegionID: 1, RegionCode: "test", RegionName: "test", Nodes: []*tailcfg.DERPNode{n}}}}
	}
	w.control = &testcontrol.Server{Logf: logger.Discard, RequireAuth: true, AllNodesSameUser: true, AllOnline: true, MagicDNSDomain: domain, ExplicitBaseURL: "http://unknown",
		MaybeRejectRequest: w.before, AltMapStream: w.stream}
	must(w.serve(true))
	_, port, err := net.SplitHostPort(w.address)
	must(err)
	w.control.ExplicitBaseURL = "http://" + net.JoinHostPort(*nas, port)

	dir, err := os.MkdirTemp("", "feather-world-")
	must(err)
	defer os.RemoveAll(dir)
	w.peer = &tsnet.Server{Dir: dir, Hostname: phone, ControlURL: "http://" + w.address, Logf: logf, UserLogf: logger.Discard}
	must(w.peer.Start())
	address := w.signIn()

	api, err := net.Listen("tcp", "127.0.0.1:0")
	must(err)
	mux := http.NewServeMux()
	for path, f := range w.answers() {
		mux.HandleFunc("POST "+path, func(rw http.ResponseWriter, r *http.Request) {
			var a ask
			d := json.NewDecoder(io.LimitReader(r.Body, 64<<10))
			d.DisallowUnknownFields()
			if err := d.Decode(&a); err != nil {
				http.Error(rw, err.Error(), 400)
				return
			}
			v, err := f(r.Context(), a)
			if err != nil {
				http.Error(rw, err.Error(), 500)
				return
			}
			rw.Header().Set("Content-Type", "application/json")
			json.NewEncoder(rw).Encode(v)
		})
	}
	go http.Serve(api, mux)
	b, _ := json.Marshal(map[string]string{"server": w.control.ExplicitBaseURL, "api": "http://" + api.Addr().String(), "peer": address})
	fmt.Println(string(b))
	io.Copy(io.Discard, os.Stdin)
}

// signIn waits until the other device is in the tailnet, and gives its address
func (w *world) signIn() string {
	ctx, cancel := context.WithTimeout(context.Background(), 2*time.Minute)
	defer cancel()
	for ; ctx.Err() == nil; time.Sleep(200 * time.Millisecond) {
		lc, err := w.peer.LocalClient()
		if err != nil {
			continue
		}
		st, err := lc.Status(ctx)
		if err != nil {
			continue
		}
		if st.AuthURL != "" {
			w.control.CompleteAuth(st.AuthURL)
		}
		if st.BackendState == ipn.Running.String() && len(st.TailscaleIPs) > 0 {
			return st.TailscaleIPs[0].String()
		}
	}
	log.Fatal("world: the other device does not get into the tailnet")
	return ""
}

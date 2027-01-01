// SPDX-License-Identifier: GPL-2.0-or-later

package main

import (
	"context"
	"errors"
	"net/netip"
	"os"
	"sync"
	"time"

	"github.com/tailscale/wireguard-go/tun"
	"tailscale.com/control/controlclient"
	"tailscale.com/envknob"
	"tailscale.com/health"
	"tailscale.com/health/healthmsg"
	"tailscale.com/ipn"
	"tailscale.com/ipn/ipnauth"
	"tailscale.com/ipn/ipnlocal"
	"tailscale.com/net/netmon"
	"tailscale.com/net/netns"
	"tailscale.com/net/tsdial"
	"tailscale.com/tsconst"
	"tailscale.com/tsd"
	"tailscale.com/types/logger"
	"tailscale.com/types/logid"
	"tailscale.com/types/opt"
	"tailscale.com/types/preftype"
	"tailscale.com/wgengine"
)

const (
	beat = 10 * time.Second
	// So long the last status is repeated although Tailscale's code does not answer. It may wait for the store, several times in a row.
	// After that the program is silent, and the supervisor starts it again
	patience = 3 * time.Minute
	// Tailscale's links are good for 7 days
	linkAge = 6 * 24 * time.Hour
	// Tailscale's code asks for a link until it gets one. If there is none after that time, it may have forgotten it
	askAge = 15 * time.Minute
	// So long a link to renew is shown while the NAS is connected. Nobody is waiting behind it any more then
	renewAge = time.Hour
	// The supervisor waits 20 seconds and then forgets the identity in any case
	logoutTime = 15 * time.Second
)

// node is the NAS in its tailnet. The parts of Tailscale are put together here as in its own tailscaled, without all that featherNAS does not use
type node struct {
	backend *ipnlocal.LocalBackend
	health  *health.Tracker
	keep    *store
	own     bool          // another server than Tailscale's
	poke    chan struct{} // something has changed
	gone    <-chan struct{}

	mu       sync.Mutex
	refused  string
	out      bool
	tidy     bool      // somebody has just signed in
	asked    time.Time // when the server was asked for a link. Zero: nobody has to sign in
	link     string    // the newest one
	linked   time.Time // when it came
	renew    time.Time // when the owner asked for a link while connected
	lastSeen time.Time // the server
	state    ipn.State
	stated   time.Time // when this state began
}

// fixed puts what this program never does any other way into the settings of Tailscale's code. Whatever else is in the stored ones stays
func fixed(p *ipn.Prefs, s *start) {
	p.ControlURL = s.Server
	if s.Server == "" {
		p.ControlURL = ipn.DefaultControlURL
	}
	p.Hostname = s.Name
	p.WantRunning = true
	p.ShieldsUp = false // others may come in. What they reach is up to the firewall
	p.RouteAll = false
	p.ExitNodeID, p.ExitNodeIP, p.AutoExitNode = "", netip.Addr{}, ""
	p.CorpDNS = false
	p.RunSSH = false
	p.RunWebClient = false
	p.PostureChecking, p.RemoteConfig, p.RelayServerPort = false, false, nil
	p.AdvertiseRoutes, p.AdvertiseServices, p.AdvertiseTags = nil, nil, nil
	p.NetfilterMode = preftype.NetfilterOff
	p.AutoUpdate = ipn.AutoUpdatePrefs{Check: false, Apply: opt.NewBool(false)}
}

func newNode(s *start, keep *store, fd int) (*node, error) {
	envknob.SetNoLogsNoSupport() // and the server gets to know it
	device, name, err := tun.CreateUnmonitoredTUNFromFD(fd)
	if err != nil {
		return nil, err
	}
	// Sockets need no mark and no interface: the only route into the tunnel is that of the tailnet, and nobody here sends there
	netns.SetEnabled(false)
	netmon.RegisterInterfaceGetter(func() ([]netmon.Interface, error) { return interfaces(name) })
	logf := logger.Discard
	sys := tsd.NewSystem()
	monitor, err := netmon.New(sys.Bus.Get(), logf)
	if err != nil {
		return nil, err
	}
	sys.Set(monitor)
	dialer := &tsdial.Dialer{Logf: logf}
	dialer.SetBus(sys.Bus.Get())
	sys.Set(dialer)
	engine, err := wgengine.NewUserspaceEngine(logf, wgengine.Config{
		Tun:           device,
		EventBus:      sys.Bus.Get(),
		ListenPort:    s.Port,
		NetMon:        monitor,
		Dialer:        dialer,
		SetSubsystem:  sys.Set,
		ControlKnobs:  sys.ControlKnobs(),
		HealthTracker: sys.HealthTracker.Get(),
		Metrics:       sys.UserMetricsRegistry(),
	})
	if err != nil {
		return nil, err
	}
	sys.Set(engine)
	sys.Set(ipn.StateStore(keep))
	sys.Tun.Get().Start()
	backend, err := ipnlocal.NewLocalBackend(logf, logid.PublicID{}, sys, controlclient.LoginDefault)
	if err != nil {
		return nil, err
	}
	n := &node{backend: backend, health: sys.HealthTracker.Get(), keep: keep, own: s.Server != "", poke: make(chan struct{}, 1), gone: engine.Done(), lastSeen: time.Now(), stated: time.Now()}
	backend.SetNotifyCallback(n.notice)
	// Tailscale's code stores new settings in two steps, also if they are the same as before. That would wear out the flash memory at each start
	var o ipn.Options
	old := backend.Prefs().AsStruct()
	want := old.Clone()
	if fixed(want, s); !want.Equals(old) {
		o.UpdatePrefs = want
	}
	if err := backend.Start(o); err != nil {
		return nil, err
	}
	return n, nil
}

// notice comes from Tailscale's code at each change, and must not ask it anything
func (n *node) notice(news ipn.Notify) {
	n.mu.Lock()
	if news.ErrMessage != nil {
		n.refused = *news.ErrMessage
	}
	if news.LoginFinished != nil {
		n.refused, n.renew, n.tidy = "", time.Time{}, true
	}
	n.mu.Unlock()
	select {
	case n.poke <- struct{}{}:
	default:
	}
}

// look asks Tailscale's code how things are. It can take as long as the store takes
func (n *node) look() view {
	st := n.backend.StatusWithoutPeers()
	v := view{known: st.HaveNodeKey, url: st.AuthURL, own: n.own, lost: n.keep.lost()}
	v.state = n.backend.State()
	warnings := n.health.CurrentState().Warnings
	_, v.removed = warnings[tsconst.HealthWarnableNodeRemoved]
	_, v.mustLog = warnings[tsconst.HealthWarnableLocalLogConfigError]
	v.locked = warnings["tailnet-lock"].Text == healthmsg.LockedOut
	for _, ip := range st.TailscaleIPs {
		if ip.Is4() {
			v.address = ip
		}
	}
	v.account = n.backend.CurrentProfile().UserProfile().LoginName()
	if me := st.Self; me != nil {
		v.name, v.online = me.DNSName, me.Online
		if u, ok := st.User[me.UserID]; ok {
			v.account = u.LoginName
		}
		if me.KeyExpiry != nil {
			v.expires = *me.KeyExpiry
		}
	}
	now := time.Now()
	n.mu.Lock()
	defer n.mu.Unlock()
	// While there is a link, nothing else is expected from the server than that somebody opens it
	if v.online || v.url != "" {
		n.lastSeen = now
	}
	if v.url != n.link {
		n.link, n.linked = v.url, now
	}
	if v.state != n.state {
		n.state, n.stated = v.state, now
	}
	v.away, v.same = now.Sub(n.lastSeen), now.Sub(n.stated)
	v.refused, v.out = n.refused, n.out
	v.renewing = !n.renew.IsZero() && now.Sub(n.renew) < renewAge
	return v
}

// run speaks with the supervisor until the process ends
func (n *node) run(todo map[string]chan bool, say func(any) error) {
	tell := func(v any) {
		if err := say(v); errors.Is(err, os.ErrDeadlineExceeded) {
			die("The supervisor does not listen", nil)
		} else if err != nil {
			os.Exit(0) // it is gone
		}
	}
	views := make(chan view)
	go func() {
		tick := time.NewTicker(beat)
		for {
			v := n.look()
			n.follow(v)
			views <- v
			select {
			case <-n.poke:
				time.Sleep(200 * time.Millisecond) // changes come in groups
			case <-tick.C:
			}
		}
	}()
	go func() {
		for range todo["login"] {
			n.login()
			n.notice(ipn.Notify{})
		}
	}()
	go func() {
		for range todo["logout"] {
			tell(n.logout())
			n.notice(ipn.Notify{})
		}
	}()
	go func() {
		for range time.Tick(5 * time.Minute) {
			n.keep.again()
		}
	}()
	repeat(views, n.gone, tell)
}

// repeat sends each change, and the last status as a sign of life every 10 seconds
func repeat(views <-chan view, gone <-chan struct{}, tell func(any)) {
	tick := time.NewTicker(beat)
	last, seen := status{State: "starting"}, time.Now()
	tell(statusLine{last})
	for {
		select {
		case v := <-views:
			seen = time.Now()
			if s := v.status(); s != last {
				last = s
				tell(statusLine{s})
			}
		case <-tick.C:
			if time.Since(seen) < patience {
				tell(statusLine{last})
			}
		case <-gone:
			die("The tunnel is gone", nil)
		}
	}
}

// follow does what has to follow from a view.
// There is a link whenever the owner has to sign in, without being asked: after the first start, after the end of the key, after somebody has
// removed the NAS, and when a link has become too old
func (n *node) follow(v view) {
	n.mu.Lock()
	tidy := n.tidy
	n.tidy = false
	need := v.state == ipn.NeedsLogin && !n.out
	old := need && n.link != "" && time.Since(n.linked) > linkAge
	ask := need && n.link == "" && (n.asked.IsZero() || time.Since(n.asked) > askAge)
	if ask {
		n.asked = time.Now()
	} else if !need {
		n.asked = time.Time{}
	}
	n.mu.Unlock()
	switch {
	case old:
		n.fresh()
	case ask:
		n.backend.StartLoginInteractive(context.Background())
	case tidy:
		// Who signs in with another account leaves the old one behind, with its keys. Nobody can go back to it here
		now := n.backend.CurrentProfile().ID()
		for _, p := range n.backend.ListProfiles() {
			if p.ID() != now {
				n.backend.DeleteProfile(p.ID())
			}
		}
	}
}

// fresh forgets a link and asks for another. Only a new start makes Tailscale's code do that
func (n *node) fresh() {
	if n.backend.Start(ipn.Options{}) == nil {
		n.backend.StartLoginInteractive(context.Background())
	}
}

// login: the owner wants a new link. While the NAS is connected it stays so, with the old key, until the owner has signed in
func (n *node) login() {
	connected := n.backend.State() == ipn.Running
	n.mu.Lock()
	n.refused, n.out = "", false
	if connected {
		n.renew = time.Now()
	}
	n.mu.Unlock()
	if connected {
		n.backend.StartLoginInteractive(context.Background())
	} else {
		n.fresh()
	}
}

func (n *node) logout() outLine {
	n.mu.Lock()
	n.out = true
	n.mu.Unlock()
	ctx, cancel := context.WithTimeout(context.Background(), logoutTime)
	defer cancel()
	if n.backend.Logout(ctx, ipnauth.Self) != nil {
		return outLine{Problem: "The server could not be told. Remove this NAS there by hand, in the list of devices."}
	}
	return outLine{Out: true}
}

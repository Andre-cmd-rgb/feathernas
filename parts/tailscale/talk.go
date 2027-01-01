// SPDX-License-Identifier: GPL-2.0-or-later

package main

import (
	"bufio"
	"bytes"
	"encoding/json/v2"
	"errors"
	"io"
	"net"
	"net/url"
	"regexp"
	"strings"
	"sync"
	"time"
	"unicode/utf8"
)

// The supervisor is at the other end of a socket: one JSON object in each line, no line longer than this
const longest = 64 << 10

// What the supervisor says. Exactly one of Start, Stored and Do is there
type order struct {
	Start  *start  `json:"start"`
	Stored *uint64 `json:"stored"`
	Error  *string `json:"error"` // only with Stored: it could not be kept
	Do     *string `json:"do"`    // login or logout
}

// The first line, and only the first
type start struct {
	Name   string            `json:"name"`
	Server string            `json:"server"` // empty: Tailscale's own
	Port   uint16            `json:"port"`   // UDP, for connections without a relay
	State  map[string][]byte `json:"state"`
}

var (
	errNotUnderstood = errors.New("not understood")
	goodName         = regexp.MustCompile(`^[A-Za-z0-9]([A-Za-z0-9-]{0,61}[A-Za-z0-9])?$`)
	goodKey          = regexp.MustCompile(`^[!-~]{1,200}$`)
)

// understand reads one line. Whatever is not exactly as agreed is an error, and then the program ends: both sides come from the same
// release, so it is never a newer version that means well. The package for JSON refuses names that come twice and wrong UTF-8 by itself
func understand(line []byte) (order, error) {
	var o order
	if json.Unmarshal(line, &o, json.RejectUnknownMembers(true)) != nil {
		return order{}, errNotUnderstood
	}
	said := 0
	for _, there := range []bool{o.Start != nil, o.Stored != nil, o.Do != nil} {
		if there {
			said++
		}
	}
	if said != 1 || o.Error != nil && o.Stored == nil || o.Do != nil && *o.Do != "login" && *o.Do != "logout" {
		return order{}, errNotUnderstood
	}
	if s := o.Start; s != nil {
		if !goodName.MatchString(s.Name) || s.Port == 0 || !goodState(s.State) || !goodServer(s.Server) {
			return order{}, errNotUnderstood
		}
		s.Server = strings.TrimSuffix(s.Server, "/")
	}
	return o, nil
}

// goodState: what both sides take, see is_state() in web/feather-ctl/src/tailscale/talk.rs. The supervisor ends a program that sends anything else
func goodState(state map[string][]byte) bool {
	for k, v := range state {
		if !goodKey.MatchString(k) || v == nil {
			return false
		}
	}
	b, err := encode(state)
	return err == nil && state != nil && len(state) <= 100 && len(b)-1 <= mostState // without the end of the line
}

func goodServer(s string) bool {
	if s == "" {
		return true
	}
	u, err := url.Parse(s)
	return err == nil && (u.Scheme == "https" || u.Scheme == "http") && u.Hostname() != "" && u.User == nil && (u.Path == "" || u.Path == "/") && !strings.ContainsAny(s, "?#")
}

// What the program says. Each has one of these
type (
	storeLine struct {
		Store uint64            `json:"store"`
		State map[string][]byte `json:"state"`
	}
	statusLine struct {
		Status status `json:"status"`
	}
	outLine struct {
		Out     bool   `json:"out"`
		Problem string `json:"problem,omitempty"`
	}
)

type wire struct {
	conn net.Conn
	in   *bufio.Reader
	mu   sync.Mutex // one line after the other
}

func newWire(c net.Conn) *wire { return &wire{conn: c, in: bufio.NewReaderSize(c, longest)} }

// hear waits for the next line. io.EOF: the supervisor is gone
func (w *wire) hear() (order, error) {
	line, err := w.in.ReadSlice('\n')
	if len(line) > 0 && err != nil {
		return order{}, errNotUnderstood // too long, or half a line
	} else if err != nil {
		return order{}, io.EOF
	}
	return understand(bytes.TrimSuffix(line, []byte("\n")))
}

// encode makes one line. Names in a fixed order: the same state is the same text, and whoever compares two of them sees no change
func encode(v any) ([]byte, error) {
	b, err := json.Marshal(v, json.Deterministic(true))
	return append(b, '\n'), err
}

// say sends one line. A supervisor that reads nothing for a minute is as good as gone
func (w *wire) say(v any) error {
	b, err := encode(v)
	if err != nil || len(b) > longest {
		return errors.New("this line cannot be sent")
	}
	w.mu.Lock()
	defer w.mu.Unlock()
	w.conn.SetWriteDeadline(time.Now().Add(time.Minute))
	_, err = w.conn.Write(b)
	return err
}

// printable cuts a text from elsewhere down to what may stand in one line of a page
func printable(s string, most int) string {
	var b strings.Builder
	for _, r := range s {
		if r < ' ' || r == utf8.RuneError || r >= 0x7f && r < 0xa0 {
			r = ' '
		}
		if b.Len()+utf8.RuneLen(r) > most {
			break
		}
		b.WriteRune(r)
	}
	return strings.TrimSpace(b.String())
}

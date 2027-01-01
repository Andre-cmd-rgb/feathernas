// SPDX-License-Identifier: GPL-2.0-or-later

package main

import (
	"errors"
	"fmt"
	"io"
	"net"
	"strings"
	"testing"
)

func TestUnderstand(t *testing.T) {
	first := func(s string) string { return `{"start":{` + s + `}}` }
	keys := func(n int) string { // so many
		var all []string
		for i := range n {
			all = append(all, fmt.Sprintf(`"k%d":""`, i))
		}
		return strings.Join(all, ",")
	}
	for _, good := range []string{
		first(`"name":"nas","server":"","port":41641,"state":{}`),
		first(`"name":"My-NAS-2","server":"https://head.example.org/","port":1,"state":{"_machinekey":"cHJpdmtleTo=","profile-1a2b":""}`),
		first(`"name":"n","server":"http://192.0.2.7:8080","port":65535,"state":{}`),
		// The longest name that the NAS allows, see host() in web/common/src/names.rs
		first(`"name":"my-nas-in-home1","server":"","port":41641,"state":{}`),
		first(`"name":"nas","server":"","port":41641,"state":{"` + strings.Repeat("k", 200) + `":"YQ=="}`),
		first(`"name":"nas","server":"","port":41641,"state":{` + keys(100) + `}`),
		`{"stored":1}`, `{"stored":18446744073709551615,"error":"no space"}`, `{"do":"login"}`, ` { "do" : "logout" } `,
	} {
		if _, err := understand([]byte(good)); err != nil {
			t.Errorf("refused: %s", good)
		}
	}
	for _, bad := range []string{
		``, `{}`, `null`, `[]`, `1`, `"do"`, `{"do":"login"}{"do":"login"}`, `{"do":"login"} x`, `{"do":"login","do":"logout"}`, `{"do":"reboot"}`, `{"do":1}`, `{"Do":"login"}`,
		`{"do":"login","stored":1}`, `{"do":"login","error":"x"}`, `{"error":"x"}`, `{"stored":-1}`, `{"stored":1.5}`, `{"stored":"1"}`, `{"stored":18446744073709551616}`,
		`{"do":"login","more":1}`, "{\"do\":\"login\xff\"}", `{"start":{}}`,
		first(`"name":"","server":"","port":41641,"state":{}`),
		first(`"name":"-nas","server":"","port":41641,"state":{}`),
		first(`"name":"nas.home","server":"","port":41641,"state":{}`),
		first(`"name":"` + strings.Repeat("n", 64) + `","server":"","port":41641,"state":{}`),
		first(`"name":"nas","server":"","port":0,"state":{}`),
		first(`"name":"nas","server":"","port":65536,"state":{}`),
		first(`"name":"nas","server":"","port":41641`),
		first(`"name":"nas","server":"","port":41641,"state":null`),
		first(`"name":"nas","server":"","port":41641,"state":{"k":null}`),
		first(`"name":"nas","server":"","port":41641,"state":{"k":"%%%"}`),
		first(`"name":"nas","server":"","port":41641,"state":{"k":"YQ"}`),
		first(`"name":"nas","server":"","port":41641,"state":{"":"YQ=="}`),
		first(`"name":"nas","server":"","port":41641,"state":{"a b":"YQ=="}`),
		first(`"name":"nas","server":"","port":41641,"state":{"` + strings.Repeat("k", 201) + `":"YQ=="}`),
		first(`"name":"nas","server":"","port":41641,"state":{` + keys(101) + `}`),
		first(`"name":"nas","server":"","port":41641,"state":{"k":"` + strings.Repeat("YWFh", mostState/4) + `"}`),
		first(`"name":"nas","server":"","port":41641,"state":{},"more":1`),
		first(`"name":"nas","server":"head.example.org","port":41641,"state":{}`),
		first(`"name":"nas","server":"ftp://head.example.org","port":41641,"state":{}`),
		first(`"name":"nas","server":"https://","port":41641,"state":{}`),
		first(`"name":"nas","server":"https://me:secret@head.example.org","port":41641,"state":{}`),
		first(`"name":"nas","server":"https://head.example.org/x","port":41641,"state":{}`),
		first(`"name":"nas","server":"https://head.example.org?x","port":41641,"state":{}`),
		first(`"name":"nas","server":"https://head.example.org#","port":41641,"state":{}`),
	} {
		if _, err := understand([]byte(bad)); err == nil {
			t.Errorf("accepted: %s", bad)
		}
	}
	o, err := understand([]byte(first(`"name":"nas","server":"https://head.example.org/","port":7,"state":{"k":"YWI="}`)))
	if err != nil || o.Start.Server != "https://head.example.org" || o.Start.Port != 7 || string(o.Start.State["k"]) != "ab" {
		t.Error(o.Start, err)
	}
}

func TestHear(t *testing.T) {
	// A line of exactly so many bytes, with its end
	line := func(size int) string {
		const head, tail = `{"stored":1,"error":"`, "\"}\n"
		return head + strings.Repeat("x", size-len(head)-len(tail)) + tail
	}
	for _, c := range []struct {
		name, in string
		lines    int
		end      error
	}{
		{"nothing", "", 0, io.EOF},
		{"two", "{\"do\":\"login\"}\n{\"do\":\"logout\"}\n", 2, io.EOF},
		{"the longest", line(longest), 1, io.EOF},
		{"too long", line(longest + 1), 0, errNotUnderstood},
		{"half a line", "{\"do\":\"login\"}\n{\"do\":\"login\"}", 1, errNotUnderstood},
		{"an empty line", "\n", 0, errNotUnderstood},
	} {
		here, there := net.Pipe()
		go func() { there.Write([]byte(c.in)); there.Close() }()
		w, n := newWire(here), 0
		_, err := w.hear()
		for ; err == nil; _, err = w.hear() {
			n++
		}
		if n != c.lines || !errors.Is(err, c.end) {
			t.Errorf("%s: %d lines, then %v", c.name, n, err)
		}
		here.Close()
	}
}

func TestSay(t *testing.T) {
	here, there := net.Pipe()
	got := make(chan string)
	go func() { b, _ := io.ReadAll(there); got <- string(b) }()
	w := newWire(here)
	for _, v := range []any{
		storeLine{2, map[string][]byte{"b": []byte("x"), "a": {}}},
		statusLine{status{State: "login", URL: "https://login.tailscale.com/a/1?x=<&>"}},
		outLine{Out: true},
		outLine{Problem: "No."},
	} {
		if err := w.say(v); err != nil {
			t.Error(err)
		}
	}
	if w.say(outLine{Problem: strings.Repeat("x", longest)}) == nil {
		t.Error("a line that is too long was sent")
	}
	here.Close()
	want := `{"store":2,"state":{"a":"","b":"eA=="}}
{"status":{"state":"login","url":"https://login.tailscale.com/a/1?x=<&>","address":"","name":"","account":"","expires":0,"online":false,"problem":""}}
{"out":true}
{"out":false,"problem":"No."}
`
	if s := <-got; s != want {
		t.Errorf("sent:\n%s", s)
	}
}

func TestPrintable(t *testing.T) {
	for in, want := range map[string]string{
		"me@example.org": "me@example.org", "a\nb\x1b[31m\x00": "a b [31m", "J\xc3\xbcrgen \xff": "Jürgen", "  ": "", "1234567890123456789": "1234567890123456", "123456789012345ü": "123456789012345",
	} {
		if got := printable(in, 16); got != want {
			t.Errorf("%q: %q", in, got)
		}
	}
}

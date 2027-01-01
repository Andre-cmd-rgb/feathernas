// SPDX-License-Identifier: GPL-2.0-or-later

package main

import (
	"errors"
	"strings"
	"testing"
	"testing/synctest"
	"time"

	"tailscale.com/ipn"
)

// said collects what the store sends. answer: what the supervisor does with number n
func testStore(state map[string][]byte, answer func(s *store, n uint64)) (*store, *[]storeLine) {
	var said []storeLine
	var s *store
	s = newStore(state, func(v any) error {
		said = append(said, v.(storeLine))
		go answer(s, v.(storeLine).Store)
		return nil
	})
	return s, &said
}

func good(s *store, n uint64)   { s.stored(n, nil) }
func bad(s *store, n uint64)    { s.stored(n, new("no space")) }
func silent(_ *store, _ uint64) {}

func TestStore(t *testing.T) {
	s, said := testStore(map[string][]byte{"a": []byte("1")}, good)
	if b, err := s.ReadState("a"); err != nil || string(b) != "1" {
		t.Error(b, err)
	}
	if _, err := s.ReadState("b"); !errors.Is(err, ipn.ErrStateNotExist) {
		t.Error(err)
	}
	write := func(k ipn.StateKey, b []byte, lines int) {
		t.Helper()
		if err := s.WriteState(k, b); err != nil || len(*said) != lines || s.lost() {
			t.Fatal(k, err, len(*said), s.lost())
		}
	}
	write("a", []byte("1"), 0) // nothing new
	write("b", nil, 0)         // was not there
	write("b", []byte{}, 1)    // empty is something
	write("a", []byte("2"), 2)
	write("a", nil, 3)
	write("a", nil, 3)
	if last := (*said)[2]; last.Store != 3 || len(last.State) != 1 || last.State["b"] == nil {
		t.Error("not the whole state:", last)
	}
	if s.stored(4, nil) || s.stored(0, nil) {
		t.Error("an answer to something that was never sent")
	}
	if !s.stored(1, nil) || !s.stored(3, nil) {
		t.Error("an old answer is no fault")
	}
}

func TestStoreRefused(t *testing.T) {
	synctest.Test(t, func(t *testing.T) {
		answer := bad
		s, said := testStore(map[string][]byte{}, func(s *store, n uint64) { answer(s, n) })
		again := func() {
			s.again()
			synctest.Wait()
		}
		if s.WriteState("a", []byte("1")) == nil || !s.lost() {
			t.Fatal("a refused state counts as stored")
		}
		if again(); len(*said) != 2 || !s.lost() {
			t.Fatal(len(*said), s.lost())
		}
		answer = good
		if s.WriteState("a", []byte("1")) != nil || s.lost() || len(*said) != 3 {
			t.Fatal("the same once more has to be sent if it is not safe yet")
		}
		if again(); len(*said) != 3 {
			t.Error("sent although it was safe")
		}
	})
}

func TestStoreSilence(t *testing.T) {
	synctest.Test(t, func(t *testing.T) {
		s, said := testStore(map[string][]byte{}, silent)
		began := time.Now()
		if err := s.WriteState("a", []byte("1")); err != nil || time.Since(began) != most || s.lost() {
			t.Fatal(err, "waited", time.Since(began), s.lost())
		}
		if time.Sleep(answerTime - most + time.Second); !s.lost() {
			t.Fatal("nobody says that it is not stored")
		}
		// The answer comes after all
		if !s.stored(1, nil) || s.lost() || len(*said) != 1 {
			t.Error("a late answer does not count")
		}
	})
}

// Tailscale's code holds its locks meanwhile, and ends the program after 35 seconds
func TestStoreSlow(t *testing.T) {
	synctest.Test(t, func(t *testing.T) {
		s, said := testStore(map[string][]byte{}, func(s *store, n uint64) {
			time.Sleep(20 * time.Second)
			s.stored(n, nil)
		})
		write := func(k ipn.StateKey, b string, wait time.Duration) {
			t.Helper()
			began := time.Now()
			if err := s.WriteState(k, []byte(b)); err != nil || time.Since(began) != wait || s.lost() {
				t.Fatal(k, b, err, "waited", time.Since(began), s.lost())
			}
		}
		write("a", "1", most)
		for i := range 10 {
			write("a", string(rune('b'+i)), 0)
			write("b", "1", 0)
			time.Sleep(pause / 10)
		}
		if time.Sleep(time.Minute); s.lost() || len(*said) != 2 {
			t.Fatal("not stored, or too often:", len(*said))
		}
		if last := (*said)[1]; string(last.State["a"]) != "k" || string(last.State["b"]) != "1" {
			t.Error("not the newest state:", last)
		}
		write("b", "2", most) // another piece of work
		if time.Sleep(time.Minute); s.lost() || len(*said) != 3 {
			t.Error(len(*said))
		}
	})
}

// The supervisor has an old state, and refuses the newest
func TestStoreRefusedLater(t *testing.T) {
	synctest.Test(t, func(t *testing.T) {
		s, said := testStore(map[string][]byte{}, func(s *store, n uint64) {
			time.Sleep(20 * time.Second)
			if n == 1 {
				good(s, n)
			} else {
				bad(s, n)
			}
		})
		s.WriteState("a", []byte("1"))
		s.WriteState("a", []byte("2"))
		if time.Sleep(time.Minute); !s.lost() || len(*said) != 2 {
			t.Error("the newest state counts as stored", len(*said))
		}
	})
}

func TestStoreTooLarge(t *testing.T) {
	s, said := testStore(map[string][]byte{}, good)
	if s.WriteState("a", make([]byte, mostState)) == nil || len(*said) != 0 || !s.lost() {
		t.Error("sent", len(*said))
	}
	if s.WriteState("a", make([]byte, mostState/2)) != nil || s.lost() {
		t.Error("does not recover")
	}
	if s.WriteState(ipn.StateKey(strings.Repeat("k", 201)), []byte("1")) == nil || len(*said) != 1 {
		t.Error("sent a name that the supervisor does not take")
	}
}

// SPDX-License-Identifier: GPL-2.0-or-later

package main

import (
	"bytes"
	"errors"
	"maps"
	"slices"
	"sync"
	"time"

	"tailscale.com/ipn"
)

// The whole state has to fit into the settings of the NAS, which live in one block of 64 KB. A usual one has 2 to 4 KB
const mostState = 32 << 10

const (
	// So long the supervisor has for an answer. After that the state counts as not stored
	answerTime = 30 * time.Second
	// Tailscale's code stores several things in a row while it holds its locks, and ends the whole program if it cannot get them back within
	// 35 seconds. So changes with less than `pause` between them are one piece of work, and all of them together wait no longer than `most`
	most  = 12 * time.Second
	pause = 5 * time.Second
)

// store keeps the identity of the NAS in the tailnet. The program itself can write nowhere: after each change the supervisor gets everything,
// and the change counts as written when the supervisor says so. Tailscale's code waits for it, so a new key is only used once it is safe.
// Only if that takes very long, for example because the disks have to wake up, it goes on, and the state is stored behind it
type store struct {
	say func(any) error

	mu      sync.Mutex
	state   map[string][]byte
	changes uint64   // how many there were
	waiting []waiter // for the answer to them
	saving  bool     // somebody sends the state and waits for the answer, until the supervisor has the newest one
	unsaved bool     // the supervisor does not have the newest one
	sent    uint64
	holds   uint64     // so many changes are in what was sent last
	answer  chan error // for what the supervisor says to number `sent`

	left  time.Duration // so long this piece of work may still wait
	ended time.Time     // when the last one has waited
}

// waiter wants to know what became of everything up to this change
type waiter struct {
	change uint64
	done   chan<- error
}

func newStore(state map[string][]byte, say func(any) error) *store {
	return &store{say: say, state: maps.Clone(state)}
}

func (s *store) ReadState(id ipn.StateKey) ([]byte, error) {
	s.mu.Lock()
	defer s.mu.Unlock()
	if b, ok := s.state[string(id)]; ok {
		return bytes.Clone(b), nil
	}
	return nil, ipn.ErrStateNotExist
}

// WriteState: nil deletes, as Tailscale wants it
func (s *store) WriteState(id ipn.StateKey, b []byte) error {
	s.mu.Lock()
	defer s.mu.Unlock()
	if old, had := s.state[string(id)]; had != (b != nil) || !bytes.Equal(old, b) {
		if b == nil {
			delete(s.state, string(id))
		} else {
			s.state[string(id)] = bytes.Clone(b)
		}
		s.changes++
		s.unsaved = true
	} else if !s.unsaved {
		return nil
	}
	done := make(chan error, 1)
	s.waiting = append(s.waiting, waiter{s.changes, done})
	s.save()
	began := time.Now()
	if began.Sub(s.ended) > pause {
		s.left = most
	}
	t := time.NewTimer(s.left)
	defer t.Stop()
	s.mu.Unlock()
	var err error
	select {
	case err = <-done:
	case <-t.C: // it is on its way
	}
	s.mu.Lock()
	s.ended = time.Now()
	s.left = max(0, s.left-s.ended.Sub(began))
	return err
}

// save sees to it that the supervisor gets the newest state. Only with `mu` held
func (s *store) save() {
	if s.saving {
		return
	}
	s.saving = true
	go func() {
		s.mu.Lock()
		defer s.mu.Unlock()
		for first := true; first || s.holds < s.changes; first = false {
			s.sent++
			s.holds = s.changes
			line := storeLine{Store: s.sent, State: maps.Clone(s.state)}
			answer := make(chan error, 1)
			s.answer = answer
			s.mu.Unlock()
			err := s.send(line, answer)
			s.mu.Lock()
			if err == nil && s.holds == s.changes {
				s.unsaved = false
			}
			s.waiting = slices.DeleteFunc(s.waiting, func(w waiter) bool {
				if w.change <= s.holds {
					w.done <- err
					return true
				}
				return false
			})
		}
		s.saving = false
	}()
}

func (s *store) send(line storeLine, answer <-chan error) error {
	if !goodState(line.State) {
		return errors.New("the state is too large, or has an odd name in it")
	}
	if err := s.say(line); err != nil {
		return err
	}
	t := time.NewTimer(answerTime)
	defer t.Stop()
	select {
	case err := <-answer:
		return err
	case <-t.C:
		return errors.New("the supervisor did not say that the state is stored")
	}
}

// stored is the answer of the supervisor. False: it speaks of something that was never sent
func (s *store) stored(n uint64, problem *string) bool {
	s.mu.Lock()
	defer s.mu.Unlock()
	if n == 0 || n > s.sent {
		return false
	}
	// An answer to an older state says nothing about the newest one. One that is only late counts
	if n < s.sent || s.answer == nil {
		return true
	}
	var err error
	if problem != nil {
		err = errors.New("the supervisor could not store the state")
	} else if s.holds == s.changes {
		s.unsaved = false
	}
	s.answer <- err
	s.answer = nil
	return true
}

// again sends what the supervisor could not keep the last time. Tailscale's code tries each change only once
func (s *store) again() {
	s.mu.Lock()
	defer s.mu.Unlock()
	if s.unsaved {
		s.save()
	}
}

// lost: after a restart, the NAS would not be who it is now
func (s *store) lost() bool {
	s.mu.Lock()
	defer s.mu.Unlock()
	return s.unsaved && !s.saving
}

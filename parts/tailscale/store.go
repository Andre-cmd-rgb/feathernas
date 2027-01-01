// SPDX-License-Identifier: GPL-2.0-or-later

package main

import (
	"bytes"
	"errors"
	"maps"
	"sync"
	"time"

	"tailscale.com/ipn"
)

// The whole state has to fit into the settings of the NAS, which live in one block of 64 KB. A usual one has 2 to 4 KB
const mostState = 32 << 10

// store keeps the identity of the NAS in the tailnet. The program itself can write nowhere: after each change the supervisor gets everything,
// and the change counts as written when the supervisor says so. Tailscale's code waits for it, so a new key is only used once it is safe
type store struct {
	say  func(any) error
	wait time.Duration // for an answer

	turn sync.Mutex // one change after the other, in the order in which they reach the supervisor

	mu      sync.Mutex
	state   map[string][]byte
	sent    uint64
	answer  chan error // for what the supervisor says to number `sent`
	waiting bool       // for that answer
	unsaved bool       // the supervisor does not have the newest state
}

func newStore(state map[string][]byte, say func(any) error) *store {
	return &store{say: say, wait: 30 * time.Second, state: maps.Clone(state)}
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
	s.turn.Lock()
	defer s.turn.Unlock()
	s.mu.Lock()
	old, had := s.state[string(id)]
	same := had == (b != nil) && bytes.Equal(old, b)
	if same && !s.unsaved {
		s.mu.Unlock()
		return nil
	}
	if b == nil {
		delete(s.state, string(id))
	} else {
		s.state[string(id)] = bytes.Clone(b)
	}
	s.unsaved = true
	s.mu.Unlock()
	return s.save()
}

// save sends everything and waits. Only with `turn` held
func (s *store) save() error {
	s.mu.Lock()
	s.sent++
	line := storeLine{Store: s.sent, State: maps.Clone(s.state)}
	answer := make(chan error, 1)
	s.answer, s.waiting = answer, true
	s.mu.Unlock()
	defer func() {
		s.mu.Lock()
		s.waiting = false
		s.mu.Unlock()
	}()
	if b, err := encode(line.State); err != nil || len(b) > mostState {
		return errors.New("the state is too large")
	}
	if err := s.say(line); err != nil {
		return err
	}
	t := time.NewTimer(s.wait)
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
	}
	s.unsaved = err != nil
	s.answer <- err
	s.answer = nil
	return true
}

// again sends what the supervisor could not keep the last time. Tailscale's code tries each change only once
func (s *store) again() {
	if s.lost() && s.turn.TryLock() {
		defer s.turn.Unlock()
		s.save()
	}
}

// lost: after a restart, the NAS would not be who it is now
func (s *store) lost() bool {
	s.mu.Lock()
	defer s.mu.Unlock()
	return s.unsaved && !s.waiting
}

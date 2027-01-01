// SPDX-License-Identifier: GPL-2.0-or-later

package main

import (
	"runtime"
	"testing"
	"testing/synctest"
	"time"

	"tailscale.com/ipn"
)

// Tailscale's code hangs: nothing new comes any more. The last status is still said for a while, in case that it only waits for the store, and
// then there is silence. The supervisor counts its 120 seconds from the last one that it has heard
func TestRepeat(t *testing.T) {
	synctest.Test(t, func(t *testing.T) {
		began := time.Now()
		var at []time.Duration
		views, end := make(chan view), false
		go repeat(views, nil, func(any) {
			if end {
				runtime.Goexit()
			}
			at = append(at, time.Since(began))
		})
		time.Sleep(time.Minute)
		views <- view{state: ipn.NeedsLogin}
		views <- view{state: ipn.NeedsLogin} // the same again is no news
		time.Sleep(time.Hour)
		end = true
		views <- view{state: ipn.Running}
		for i := 1; i < len(at); i++ {
			if at[i]-at[i-1] > beat {
				t.Error("silent between", at[i-1], at[i])
			}
		}
		if last := at[len(at)-1] - time.Minute; last > patience || last < patience-2*beat {
			t.Error("the last one after", last)
		}
		if len(at) > int((time.Minute+patience)/beat)+2 {
			t.Error("said", len(at))
		}
	})
}

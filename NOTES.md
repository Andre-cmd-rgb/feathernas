# Notes of the lead
Shift 1 began 2026-12-25 01:10 UTC and has not ended.

## Tools and how to start sessions
- In the cloud lead: ListAgents (shows no worker), SendMessage (so it reaches none), Monitor (can wait for a pull request). RemoteTrigger: no.
- Instead (rule on main since 5c6aab7, "How sessions speak with each other" in CLAUDE.md): the labels `review`, `review-data`, `rework`
  on a pull request each start a session for it:
  `gh api -X POST repos/Andre-cmd-rgb/feathernas/issues/N/labels -f 'labels[]=review'`
- One label at a time. The next one only when the comment `Started: ...` of the first is there and its label is gone, or both start twice.
- Before `rework`: a comment `Lead: ...` with everything that the session needs.
- A new job without a pull request: new branch with an empty commit, draft pull request with the job in the description, then `rework`.
- Workers see no messages, only comments at their pull request. Those that began before 01:12 UTC do not know that rule.
- `review` on 3 was set by the PC lead as a trial and works: started 01:13 UTC. Do not repeat it.

## Merged
- 1 folder view: 068d59b2 on main, 01:13 UTC. CI and Image of main for it were still queued.

## Jobs
- 3 page-tests: ready, green (201768e1), review runs. Next: read the verdict. The lead has read the change and saw no fault.
- 9 long-tests, 7 disks, 6 settings, 12 install: drafts, workers on them.
- 8 look: draft. Asked in a comment to rebase on main, now that 1 is there.
- 4 downloads, 10 leak-test, 5 signed-writes, 11 copy-speed: drafts. The lead never merges these.
- address, others-keep-copying, faster-build: no pull request seen yet at 01:14.
- security: report of security waits for the PC lead.

## FOR THE NAS
Nothing yet.

## Questions for the owner
None.

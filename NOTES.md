# Notes of the lead
Shift 1 began 2026-12-25 01:10 UTC and ENDED 01:16 UTC. The PC lead manages everything again. No further cloud shift will start.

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
- 1 folder view: 068d59b2 on main, 01:13 UTC. Green before the merge (Image run 51698093795).
  **Not checked:** main after it. CI 51699970089 and Image 51699970077 were still queued at 01:15. If they get red: take 1 back first.

## Jobs, as of 01:15 UTC (nearly all runs wait for a free computer at GitHub)
- 3 page-tests: ready, CI and Image green for 201768e1. The review began 01:13 and waits for its verdict. The lead has read the change and
  saw no fault. It was tested on main before 1.
- 9 long-tests: draft, waits for its runs and the trial with a second push. The commits "Trial only" must go.
- 7 disks: draft, waits for the Image run. Then `review` and `review-data`.
- 6 settings: draft, CI green, waits for Image and the author's own tests. Then `review` and `review-data`.
- 12 install: draft, guide, tests of the whole way and changelog are open.
- 8 look: draft, built on 1. Asked in a comment to rebase on main, no answer yet; its worker may be too old to know such comments.
- 4 downloads and 10 leak-test: drafts. Wait for the leak test to pass and be reviewed, then to be joined. PC lead decides.
- 5 signed-writes and 11 copy-speed: drafts. Wait for a measurement on the real NAS.
- address, others-keep-copying, faster-build: no pull request seen.
- security: report of security waits for the PC lead.

## FOR THE NAS
Nothing yet: main 068d59b2 has no finished Image run.

## Questions for the owner
None.

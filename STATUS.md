# Status

waldo-join trains a model with others through a relay, with one command. The soak on py-hello-live
proved the plumbing; next, a training ladder whose rung 0 is a 20M code base (plans/ladder.md).

## main
Goal: the Mac's own work: soaking alice, bob and carol, review, merges, pushes, the relay.
Next: a branch in the container answers plans/ladder.md's open questions and writes ADR 0006.
Needs me: none.
Found:
- The merged line's "loss" is the units' held-out loss before and after training, not the merged
  model's (`announce`, waldo-join): live-31 round 2 read +550% from one unit (py-b, both replicas
  0.008). Label it, or score the merge itself.
- The relay logs only to its terminal, so a restart loses its history (the herdr scrollback keeps
  about 3,200 lines). It needs a log file.
- A roll commit's "The plan: series/<s>.yaml at <hash>" names the runs repo's tip, not the plan's
  own commit (live-8's ca85a3f named f3fab9f9bd88, not adcf226).
- No client tests for the relay's 409 and 422 replies to a join request.
- "<segment> ends after round N, for dave" shows even when round N was the segment's last anyway
  (live-31, 2026-12-06 20:28).
- bob's, carol's and dave's homes are in the session scratchpad
  (`/private/tmp/claude-501/.../scratchpad/<name>`), which macOS cleans; move them under
  `~/.waldo/join/` like alice's after the soak.

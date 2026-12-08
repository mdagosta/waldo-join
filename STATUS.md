# Status

waldo-join trains a model with others through a relay, with one command. The soak on py-hello-live
proved the plumbing; next, a training ladder whose rung 0 is a 20M code base (plans/ladder.md).

## main
Goal: the Mac's own work: soaking alice, bob and carol, review, merges, pushes, the relay.
Next: code-1 soaks (ladder 0871026). After round 1 merges, restart alice, bob and carol on
  `~/.waldo/join/bin/waldo-0345d61` (pruning), commands in `~/.waldo/join/code-1-launch.txt`; then
  `du -sh` of each identity's `models/` and `work/` and of the store stays flat over a day.
Later: the relay in epiphyte, on the managed Postgres (plans/relay-in-epiphyte.md).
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
- Nothing prunes a joiner's packages: each identity's `models/` and `work/` and the store keep every
  round forever (the soak left 175 GB per identity and 51 GB in `/var/tmp/waldo-join`, deleted
  2026-12-07). Plan: plans/prune-as-it-goes.md.
- A fresh home run with `--waldo` asks for provider details at startup (`main`, waldo-join): the
  fallback to waldo's example needs a waldo source checkout, and the check runs before the segment's
  `provider:` is read. carol was asked on code-1 (2026-12-07). Fix: the code plan names a provider
  file in the runs repo (series/code/provider.json, plan version 2), and startup doesn't ask when the
  segment names one.

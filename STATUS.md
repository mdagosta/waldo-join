# Status

waldo-join trains a model with others through a relay, with one command. The soak on py-hello-live
proved the plumbing; next, a training ladder whose rung 0 is a 20M code base (plans/ladder.md).

## main
Goal: the Mac's own work: soaking alice, bob and carol, review, merges, pushes, the relay.
Next: the prune leak, for waldo-join dev on a new branch (plans/prune-as-it-goes.md, "The leak"):
  join never prunes an ended segment whole, so each leaves ~1 GB in each identity's `models/` and
  1-2.5 GB in `work/` (`du` 2026-12-15 22:43 to 2026-12-16 21:49 in `~/.waldo/join/code-1-du.txt`).
  ladder merged 2026-12-16 on that reading. code-7 trains on main's checkout and `waldo-8ffc1fb`
  (`~/.waldo/join/launch.txt`), in the alice, bob, carol and relay tabs of "waldo-join mac". Then
  diloco-2 (arm C, stop at 3.119), and the 64-record check when the GPU is idle.
  A scoring pass timed (plans/slices-results.md): ~0.31 s a record, ~14 s fixed; the cache saves
  ~29 s of 122. b measured (2026-12-12): a round keeps ~32% of lockstep's drop, as language
  units did (33%); idle fell to 1-15%. Plan c (ladder plans/outer-step-experiment.md): the round-0
  sweep was flat from 1x to 1.6x (direction, not length); diloco-1 (DiLoCo, waldo-a26c4e4) went
  3.185 to 3.129, 3.067, 2.995, 2.904, its drops growing each round; code-5, the plain mean from
  the same start, went 3.139, 3.109, 3.060, 3.012 (2026-12-14): DiLoCo ahead by 0.108, ten times
  the seed noise. The units alone each scored worse than their base (3.28-3.33). Merges to measure are copied
  by hand into `~/.waldo/baseline/models` before join prunes them; `make yardstick` scores them.
Then: many slices (plans/many-slices.md): 500 contributors means merging many corpus slices, some
  heavy in one language. The offline pools ran 2026-12-15 (plans/slices-results.md). Mixed slices merge
  well, with diminishing returns: 3.153, 3.135 and 3.130 at 4, 8 and 12. Balanced language-heavy slices
  don't get back to the base: 3.210 at 12, 0.08 behind the mixed 12. The one-round outer step at 1.33 helps
  mixed and hurts language. So deal each unit a mixed share. Closing takes 2-6 min a unit, nearly all
  of it scoring; merging is 1.5 s a unit.
Order (the user, 2026-12-12): still experimenting. join-utils and join-diloco stay off waldo's main
  for now; experiments run on `--waldo` builds. A Slack update to openwaldo comes first. Production
  waits on the epiphyte incubator: finish building it and port the apps, then the relay in epiphyte,
  on the managed Postgres (plans/relay-in-epiphyte.md); only once the relay runs reliably there do
  the waldo branches go to main for real training.
Needs me: none.
Found:
- "<segment> ends after round N, for dave" shows even when round N was the segment's last anyway
  (live-31, 2026-12-06 20:28).
- Rung 0's gate (held-out loss at most 0.5) can't pass: code-6's units ended at 2.72-3.17, so the
  series rolls code-N forever and a climb to the next rung has run only in tests. A plan setting,
  not a code bug.
From ladder (merged 2026-12-16), as it left them, to sort in the move to status.md and plans.md:
- Found: waldo-join's `decided()` is still looser than join's reading of a round in two checks: a
  merge's stage and its gate (`gated`), which need join's schedule. A quorum of closers would have
  to sign such merges for the relay to prune or roll on one join doesn't take.
- Found: one full `make test` run of four failed on 2026-12-13 and the output wasn't kept; three
  reruns passed. Likely the timing-sensitive test noted under 58ce0e7. To catch it: `make test >
  log 2>&1` until it fails, then `grep -A25 '^FAIL' log`.
- Found: three identities on one Mac run three thermostats on one GPU's heat (ADR 0005 assumes one
  per machine), each throttling its own process low; a minute's 1.5 s macmon sample often lands
  between steps, reading under 20°C ("---"), and the thermostat skips that minute. To check: `grep
  "thermostat: idle, no reading" ~/.waldo/join/logs/alice.log`.
- Parked: plan version 2 (gate, provider, replicas), until the series opens up (plans/ladder.md,
  "Plan version 2, for later"); series/code/provider.json is staged. Splitting the stack-v2-edu
  index (plans/split-stack-v2-edu.md).
- Later: a round waits on its slowest identity (plans/slowest-identity.md), judged by the user's
  goal of 500 joiners of mixed speed.
- Next experiments: diloco-2 (arm C) with B's merge and `learning_rate: 0.0003` by hand in its run
  file, stopped after round 0 unless it scores 3.119 or lower (plans/outer-step-experiment.md, "Arm
  C as decided again"); compare its closing minutes with code-5's 2-6 a unit. When the GPU is idle,
  score code-5's and diloco-1's round merges at 64 records against the 256-record gaps
  (plans/dealing-at-500.md, Steps).

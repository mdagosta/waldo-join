# Status

waldo-join trains a model with others through a relay, with one command. The soak on py-hello-live
proved the plumbing; next, a training ladder whose rung 0 is a 20M code base (plans/ladder.md).

## main
Goal: the Mac's own work: soaking alice, bob and carol, review, merges, pushes, the relay.
Next: code-5 (arm A, the plain mean) resumed 2026-12-13 on /runs/code, the three on
  `~/.waldo/join/bin/waldo-8ffc1fb`, commands in `~/.waldo/join/launch.txt`; its rounds 1-3 are the
  control for diloco-1. b measured (2026-12-12): a round keeps ~32% of lockstep's drop, as language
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
